"""
All that a photo, an audio or a text asks for. What happened, and what is new, is read
at once. What is about something that exists already, or is a question, goes to the
assistant, which can look for it.
"""

from dataclasses import dataclass, field
from datetime import date
from uuid import UUID

from src.ai import calls, capture, prompts
from src.ai.assistant import Turn, with_files, work
from src.ai.models import File, Reply
from src.ai.office import Draft, Office, Read
from src.ai.pages import GONE, is_about_one, what_is_open
from src.ai.writer import Writer
from src.database.models import Capture
from src.exceptions.errors import ApiError, Forbidden, NotFound
from src.services import credits
from src.services.access import Member


async def listen(
    member: Member,
    text: str,
    files: list[File],
    today: date,
    capture_id: UUID | None = None,
) -> Capture:
    async def ask(*args, **options) -> Reply:
        return await calls.generate(member, "capture", *args, **options)

    async with credits.paid(member, await credits.action_of(files, alone="text")):
        office = await capture.office_of(member)
        found = await capture.read(ask, text, files, office, today)
        drafts = [draft for draft in found.drafts if draft.fields]
        asked = [one.fields["text"] for one in drafts if one.kind == "request"]
        drafts = [draft for draft in drafts if draft.kind != "request"]
        if asked:
            drafts += await _look_into(member, office, asked, today, bool(drafts))
        if not drafts:
            raise ApiError(
                "There is no service or expense here.", code="NOTHING_FOUND", status=422
            )
        await with_files(member, drafts, files)
        kind = files[0].mime.split("/")[0] if files else "text"
        return await capture.keep(member, kind, drafts, found.heard, capture_id)


async def adjust(
    member: Member,
    about: str,
    text: str,
    files: list[File],
    today: date,
    capture_id: UUID | None = None,
) -> Capture:
    """What someone asks in the page that is open, of which `about` is the address:
    `services/{id}`, `team`..."""
    said = await what_is_open(member, about)
    said += f"\n\nO pedido: {text or 'está no arquivo anexado.'}"
    async with credits.paid(member, await credits.action_of(files, alone="text")):
        office = await capture.office_of(member)
        reply, _, drafts = await work(
            member, office, [Turn(role="user", text=said)], files, today
        )
        drafts = _with_reply(drafts, reply, 1)
        if not drafts:
            raise ApiError(code="NOTHING_FOUND", status=422)
        await with_files(member, drafts, files)
        kind = files[0].mime.split("/")[0] if files else "text"
        return await capture.keep(member, kind, drafts, "", capture_id)


@dataclass
class Answered:
    """What comes out of one message of a conversation."""

    text: str = ""
    used: list[str] = field(default_factory=list)
    drafts: list[Draft] = field(default_factory=list)
    heard: str = ""


async def answer(
    member: Member,
    office: Office,
    turns: list[Turn],
    files: list[File],
    today: date,
    writer: Writer,
    about: str = "",
) -> Answered:
    """In a conversation, which can have begun in a page (`about`). A photo or an audio
    is read in the same way as outside of one. Only what is about something that exists,
    or a question, goes to the assistant."""

    async def ask(*args, **options) -> Reply:
        return await calls.generate(member, "capture", *args, **options)

    where = await _where(member, about)

    async def talk(words: str, files: list[File]) -> tuple[str, list[str], list[Draft]]:
        asked = f"{where}\n\nO pedido: {words}" if where else words
        last = Turn(role="user", text=asked)
        return await work(member, office, [*turns[:-1], last], files, today, writer)

    said = turns[-1].text
    if not files or is_about_one(about):
        return Answered(*await talk(said or ONLY_FILES, files))
    note = f"{said}\n\n{prompts.CONTINUES}".strip() if len(turns) > 1 else said
    try:
        found = await capture.read(ask, note, files, office, today)
    except ApiError as error:
        if error.code != "UNREADABLE":
            raise
        found = Read([])
    drafts = [one for one in found.drafts if one.fields and one.kind != "request"]
    asked = [one.fields["text"] for one in found.drafts if one.kind == "request"]
    asked = list(filter(None, asked))
    if drafts and not asked:
        return Answered(drafts=drafts, heard=found.heard)
    # Its own words, when there is nothing else in them
    words = "\n".join(asked if drafts else filter(None, (said, found.heard)))
    try:
        text, used, more = await talk(words or ONLY_FILES, [] if drafts else files)
    except ApiError:
        if not drafts:
            raise
        # What was read is still useful, and this one can be asked again
        undone = Draft("reply", {"text": words}, problems=["NOT_DONE"])
        return Answered(drafts=[undone, *drafts], heard=found.heard)
    return Answered(text, used, [*drafts, *more], found.heard)


ONLY_FILES = "Veja o que está no arquivo anexado."


async def _where(member: Member, about: str) -> str:
    """As it is now, and not when the conversation began."""
    if not about or about.startswith("new/"):
        return ""
    try:
        return await what_is_open(member, about)
    except (NotFound, Forbidden):
        return GONE


async def _look_into(
    member: Member, office: Office, asked: list[str], today: date, has_others: bool
) -> list[Draft]:
    said = "\n".join(filter(None, asked))
    if not said:
        return []
    try:
        text, _, drafts = await work(
            member, office, [Turn(role="user", text=said)], [], today
        )
    except ApiError:
        if not has_others:
            raise
        # What was read is still useful, and this one can be asked again
        return [Draft("reply", {"text": said}, problems=["NOT_DONE"])]
    return _with_reply(drafts, text, len(asked))


def _with_reply(drafts: list[Draft], text: str, asked: int) -> list[Draft]:
    """What it prepared speaks for itself. An answer or a question has to be read."""
    has_found = any(draft.kind == "found" for draft in drafts)
    if text and (len(drafts) < asked or "?" in text or has_found):
        return [Draft("reply", {"text": text}), *drafts]
    return drafts
