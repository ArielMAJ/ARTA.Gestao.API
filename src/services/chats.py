"""
The conversations with the assistant. Each one is of a person inside of a company, so
the wall between companies holds here too, and nobody else in the company sees them.
"""

from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from src.database.engine import tenant
from src.database.models import Chat, ChatMessage, DraftReview, KeptDrafts
from src.exceptions.errors import ApiError, NotFound
from src.schemas.chats import ChatOut, ChatPage, MessageOut, SettledIn, WholeChat
from src.services.access import Member
from src.utils import cursor

REMEMBERED = 20
"""Messages that go back to the model. All of a long one would only cost more"""
LONGEST = 400
ORDER = (Chat.updated_at, Chat.id)
SILENCE = timedelta(seconds=40)
"""Who is writing says so more often than this. After it, nobody is"""
STOPPED = "ANSWER_STOPPED"


def _mine(member: Member):
    return Chat.company_id == member.company_id, Chat.person_id == member.person_id


def _is_alive(message: ChatMessage) -> bool:
    return datetime.now(UTC) - message.updated_at < SILENCE


async def search(
    member: Member, words: str, limit: int, offset: int = 0, after: str = ""
) -> ChatPage:
    where = [*_mine(member)]
    if words:
        said = select(ChatMessage.chat_id).where(
            ChatMessage.company_id == member.company_id,
            ChatMessage.text.icontains(words, autoescape=True),
        )
        where.append(
            or_(Chat.title.icontains(words, autoescape=True), Chat.id.in_(said))
        )
    writing = (
        select(ChatMessage.id)
        .where(
            ChatMessage.chat_id == Chat.id,
            ChatMessage.state == "writing",
            ChatMessage.updated_at > datetime.now(UTC) - SILENCE,
        )
        .exists()
    )
    async with tenant(member.company_id) as db:
        count = (
            None
            if after
            else await db.scalar(select(func.count()).select_from(Chat).where(*where))
        )
        rows = list(
            await db.execute(
                select(Chat, writing)
                .where(*where, *(cursor.after(ORDER, after) if after else []))
                .order_by(*(column.desc() for column in ORDER))
                .limit(limit + 1)
                .offset(offset)
            )
        )
        items = [
            ChatOut(
                id=chat.id,
                title=chat.title,
                about=chat.about,
                about_name=chat.about_name,
                updated_at=chat.updated_at,
                is_writing=is_writing,
            )
            for chat, is_writing in rows[:limit]
        ]
    has_more = len(rows) > limit
    following = cursor.make(items[-1].updated_at, items[-1].id) if has_more else None
    return ChatPage(items=items, count=count, next=following)


async def read(member: Member, chat_id: UUID) -> WholeChat:
    async with tenant(member.company_id) as db:
        chat = await db.scalar(select(Chat).where(Chat.id == chat_id, *_mine(member)))
        if not chat:
            raise NotFound()
        found = await db.scalars(
            select(ChatMessage)
            .where(ChatMessage.chat_id == chat_id)
            .order_by(ChatMessage.position)
        )
        messages = await _with_drafts(db, list(found))
    return WholeChat(
        id=chat.id,
        title=chat.title,
        about=chat.about,
        about_name=chat.about_name,
        updated_at=chat.updated_at,
        is_writing=any(one.state == "writing" for one in messages),
        messages=messages,
    )


async def message(member: Member, message_id: UUID) -> MessageOut | None:
    async with tenant(member.company_id) as db:
        found = await db.get(ChatMessage, message_id)
        return (await _with_drafts(db, [found]))[0] if found else None


async def _with_drafts(
    db: AsyncSession, messages: list[ChatMessage]
) -> list[MessageOut]:
    ids = [one.capture_id for one in messages if one.capture_id]
    captures: dict[UUID, KeptDrafts] = {}
    settled: dict[UUID, dict[int, str]] = defaultdict(dict)
    if ids:
        found = await db.scalars(select(KeptDrafts).where(KeptDrafts.id.in_(ids)))
        captures = {one.id: one for one in found}
        for one in captures.values():
            settled[one.id] = {int(key): how for key, how in one.settled.items()}
        # What was saved says it by itself, if the app closed before telling
        saved = await db.execute(
            select(DraftReview.capture_id, DraftReview.position).where(
                DraftReview.capture_id.in_(ids)
            )
        )
        for capture_id, position in saved:
            settled[capture_id][position] = "saved"
    answers = []
    for one in messages:
        kept = captures.get(one.capture_id) if one.capture_id else None
        shown = MessageOut.model_validate(one)
        if one.state == "writing" and not _is_alive(one):
            shown.state, shown.problem = "failed", STOPPED
        if kept:
            shown.drafts, shown.settled = kept.drafts, settled[kept.id]
        answers.append(shown)
    return answers


@dataclass(frozen=True)
class Begun:
    is_new: bool
    answer_id: UUID
    remembered: list[MessageOut]
    about: str
    """Where the conversation began"""


async def begin(
    member: Member,
    chat_id: UUID,
    text: str,
    files: int,
    about: str = "",
    about_name: str = "",
) -> Begun:
    """
    Keeps what the person said, and the place of the answer. Says if the conversation is
    new, which message will be the answer, and what the model has to remember.
    """
    now = datetime.now(UTC)
    async with tenant(member.company_id) as db:
        made = await db.scalar(
            insert(Chat)
            .values(
                id=chat_id,
                company_id=member.company_id,
                person_id=member.person_id,
                title=first_title(text),
                about=about,
                about_name=about_name,
            )
            .on_conflict_do_nothing()
            .returning(Chat.id)
        )
        # One message at a time in each conversation
        chat = await db.scalar(
            select(Chat).where(Chat.id == chat_id, *_mine(member)).with_for_update()
        )
        if not chat:
            raise NotFound()
        before = list(
            await db.scalars(
                select(ChatMessage)
                .where(ChatMessage.chat_id == chat_id)
                .order_by(ChatMessage.position.desc())
                .limit(REMEMBERED)
            )
        )[::-1]
        if before and before[-1].state != "done":
            if before[-1].state == "writing" and _is_alive(before[-1]):
                raise ApiError(
                    "The last answer isn't ready.", code="STILL_ANSWERING", status=409
                )
            # Asked again, instead of a question without an answer in the middle
            for failed in before[-2:]:
                await db.delete(failed)
            await db.flush()
            before = before[:-2]
        position = before[-1].position + 1 if before else 0
        if position >= LONGEST:
            raise ApiError(
                "This conversation is too long.", code="CHAT_TOO_LONG", status=409
            )
        chat.updated_at = now
        base = {"company_id": member.company_id, "chat_id": chat_id, "updated_at": now}
        said = ChatMessage(
            id=uuid4(), position=position, role="user", text=text, files=files, **base
        )
        answer = ChatMessage(
            id=uuid4(), position=position + 1, role="model", state="writing", **base
        )
        db.add_all([said, answer])
        remembered = [*before, said][-REMEMBERED:]
        # A conversation begins with the person
        while remembered[0].role != "user":
            remembered.pop(0)
        await db.flush()
        told = await _with_drafts(db, remembered)
    return Begun(bool(made) or not before, answer.id, told, chat.about)


async def hear(member: Member, answer_id: UUID, words: str) -> None:
    """What was said in an audio takes its place in the conversation."""
    async with tenant(member.company_id) as db:
        answer = await db.get(ChatMessage, answer_id)
        if answer:
            await db.execute(
                update(ChatMessage)
                .where(
                    ChatMessage.chat_id == answer.chat_id,
                    ChatMessage.position == answer.position - 1,
                )
                .values(text=words)
            )


async def write(member: Member, message_id: UUID, **fields: object) -> bool:
    """While it is being written. What is already over doesn't change, nor what was
    deleted meanwhile."""
    async with tenant(member.company_id) as db:
        changed = await db.execute(
            update(ChatMessage)
            .where(ChatMessage.id == message_id, ChatMessage.state == "writing")
            .values(updated_at=datetime.now(UTC), **fields)
        )
        return bool(changed.rowcount)


async def rename(member: Member, chat_id: UUID, title: str) -> None:
    async with tenant(member.company_id) as db:
        changed = await db.execute(
            update(Chat).where(Chat.id == chat_id, *_mine(member)).values(title=title)
        )
        if not changed.rowcount:
            raise NotFound()


async def give_title(
    member: Member, chat_id: UUID, title: str, instead_of: str
) -> bool:
    """The one that the person chose meanwhile stays."""
    async with tenant(member.company_id) as db:
        changed = await db.execute(
            update(Chat)
            .where(Chat.id == chat_id, Chat.title == instead_of, *_mine(member))
            .values(title=title)
        )
        return bool(changed.rowcount)


async def remove(member: Member, chat_id: UUID) -> None:
    async with tenant(member.company_id) as db:
        gone = await db.execute(delete(Chat).where(Chat.id == chat_id, *_mine(member)))
        if not gone.rowcount:
            raise NotFound()


async def replace(member: Member, waited: list[tuple[UUID, int]]) -> None:
    """The ones that another draft took the place of."""
    async with tenant(member.company_id) as db:
        for capture_id, position in waited:
            kept = await db.get(KeptDrafts, capture_id, with_for_update=True)
            if kept:
                kept.settled = {**kept.settled, str(position): "left"}


async def settle(member: Member, capture_id: UUID, done: SettledIn) -> None:
    """So that what was saved or left out isn't offered again when it is opened, and the
    conversation shows how it ended."""
    async with tenant(member.company_id) as db:
        kept = await db.scalar(
            select(KeptDrafts)
            .where(
                KeptDrafts.id == capture_id,
                KeptDrafts.company_id == member.company_id,
                KeptDrafts.created_by == member.person_id,
            )
            .with_for_update()
        )
        if not kept or done.position >= len(kept.drafts):
            raise NotFound()
        kept.settled = {**kept.settled, str(done.position): done.how}
        if done.draft:
            drafts = list(kept.drafts)
            drafts[done.position] = {
                **drafts[done.position],
                **done.draft.model_dump(mode="json"),
                "unsure": [],
                "problems": [],
            }
            kept.drafts = drafts


def first_title(text: str, longest: int = 60) -> str:
    """Until there is a better one."""
    line = " ".join(text.split())
    if len(line) <= longest:
        return line
    return line[:longest].rsplit(" ", 1)[0].rstrip(",.;:") + "…"
