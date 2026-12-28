from datetime import date
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, File, Form, Query, UploadFile
from pydantic import Field, TypeAdapter, ValidationError
from starlette.responses import StreamingResponse

from src.ai import assistant, capture, refine, sound
from src.ai import talk as talking
from src.ai.listen import adjust, listen
from src.ai.models import File as MediaFile
from src.ai.pages import ABOUT, WHERE
from src.database.models import Capture
from src.exceptions.errors import ApiError, NotFound
from src.mcp_server import oauth
from src.schemas.chats import ChatPage, SettledIn, TitleIn, WholeChat
from src.schemas.fields import Input, Output, text
from src.services import chats, features, limits
from src.services.access import CurrentMember, CurrentUser, Member, count_change
from src.utils.pages import After, Limit, Offset

router = APIRouter(tags=["AI"])
changes = [Depends(count_change)]

Said = text(capture.MAX_TEXT)
Words = text(100)
Name = text(120)
Files = Annotated[list[UploadFile], File(max_length=4)]


class CaptureOut(Output):
    capture_id: UUID
    drafts: list[dict]
    settled: dict[int, str] = {}
    """How each one ended, by its position"""
    heard: str = ""
    """What was said in an audio"""


def _capture_out(kept: Capture) -> CaptureOut:
    return CaptureOut(
        capture_id=kept.id,
        drafts=kept.drafts,
        settled=kept.settled,
        heard=kept.heard,
    )


class TurnIn(Input):
    role: Literal["user", "model"]
    text: Annotated[str, Field(max_length=capture.MAX_TEXT)]


Turns = TypeAdapter(
    Annotated[list[TurnIn], Field(min_length=1, max_length=30)],
)


async def _read_files(files: list[UploadFile]) -> list[MediaFile]:
    found = [await file.read(capture.MAX_BYTES + 1) for file in files]
    if sum(map(len, found)) > capture.MAX_BYTES:
        raise ApiError("This is too large.", code="TOO_LARGE", status=413)
    known = [capture.recognize(data) for data in found if data]
    allowed = await limits.current()
    if len(known) > allowed.files:
        raise ApiError("These are too many files.", code="TOO_LARGE", status=413)
    biggest = allowed.photo_mb * 1024 * 1024
    if any(len(one.data) > biggest for one in known if one.mime[:5] == "image"):
        raise ApiError("This photo is too large.", code="TOO_LARGE", status=413)
    return sound.within(known, allowed.longest_audio)


def _today(day: date | None) -> date:
    """Of the person, who can be in another day than the server."""
    today = date.today()
    return day if day and abs((day - today).days) <= 1 else today


def _waiting(draft: str | None) -> refine.DraftIn | None:
    try:
        return refine.DraftIn.model_validate_json(draft) if draft else None
    except ValidationError:
        raise ApiError(code="WRONG_INPUT", status=422) from None


@router.post("/companies/{company_id}/captures", dependencies=changes)
async def read(
    member: CurrentMember,
    files: Files = [],  # noqa: B006
    note: Annotated[str, Form(max_length=capture.MAX_TEXT)] = "",
    today: Annotated[date | None, Form()] = None,
    capture_id: Annotated[UUID | None, Form()] = None,
    draft: Annotated[str | None, Form(max_length=refine.MAX_DRAFT)] = None,
    about: Annotated[str | None, Form(pattern=ABOUT)] = None,
) -> CaptureOut:
    """Reads photos, an audio or a text, and answers with drafts to confirm. With an id
    chosen by the app, it can ask for them later, if it was closed meanwhile. With
    `about`, it is asked in the page that is open, and with `draft` it is about what
    waits for a yes or is still being filled in."""
    await features.require(member.email, features.CAPTURE)
    if capture_id and (known := await capture.find(member, capture_id)):
        return _capture_out(known)
    media = await _read_files(files)
    if not media and not note.strip():
        raise ApiError("There is nothing to read.", code="NOTHING_FOUND", status=422)
    said = note.strip().replace("\0", "")
    if draft:
        kept = await refine.refine(
            member, _waiting(draft), said, media, _today(today), capture_id
        )
    elif about:
        kept = await adjust(member, about, said, media, _today(today), capture_id)
    else:
        kept = await listen(member, said, media, _today(today), capture_id)
    return _capture_out(kept)


# The first one is for the versions of the app before the drafts
@router.get("/companies/{company_id}/captures/{capture_id}", deprecated=True)
@router.get("/companies/{company_id}/drafts/{capture_id}")
async def read_before(member: CurrentMember, capture_id: UUID) -> CaptureOut:
    found = await capture.find(member, capture_id)
    if not found:
        raise NotFound()
    return _capture_out(found)


@router.post("/companies/{company_id}/assistant", dependencies=changes)
async def talk(
    member: CurrentMember,
    turns: Annotated[str, Form(max_length=200_000)],
    files: Files = [],  # noqa: B006
    today: Annotated[date | None, Form()] = None,
) -> assistant.Answer:
    await features.require(member.email, features.ASSISTANT)
    try:
        known = Turns.validate_json(turns)
    except ValidationError:
        raise ApiError(code="WRONG_INPUT", status=422) from None
    if known[-1].role != "user":
        raise ApiError(code="WRONG_INPUT", status=422)
    conversation = [assistant.Turn(role=t.role, text=t.text) for t in known]
    media = await _read_files(files)
    return await assistant.talk(member, conversation, media, _today(today))


@router.put(
    "/companies/{company_id}/captures/{capture_id}/settled",
    status_code=204,
    dependencies=changes,
    deprecated=True,
)
@router.put(
    "/companies/{company_id}/drafts/{capture_id}/settled",
    status_code=204,
    dependencies=changes,
)
async def settle(member: CurrentMember, capture_id: UUID, done: SettledIn) -> None:
    await chats.settle(member, capture_id, done)


# Conversations with the assistant


@router.get("/companies/{company_id}/chats")
async def list_chats(
    member: CurrentMember,
    search: Annotated[Words, Query()] = "",
    limit: Limit = 30,
    offset: Offset = 0,
    after: After = "",
) -> ChatPage:
    return await chats.search(member, search, limit, offset, after)


@router.get("/companies/{company_id}/chats/{chat_id}")
async def read_chat(member: CurrentMember, chat_id: UUID) -> WholeChat:
    return await chats.read(member, chat_id)


@router.put(
    "/companies/{company_id}/chats/{chat_id}", status_code=204, dependencies=changes
)
async def rename_chat(member: CurrentMember, chat_id: UUID, new: TitleIn) -> None:
    await chats.rename(member, chat_id, new.title)


@router.delete(
    "/companies/{company_id}/chats/{chat_id}", status_code=204, dependencies=changes
)
async def delete_chat(member: CurrentMember, chat_id: UUID) -> None:
    await chats.remove(member, chat_id)


@router.post("/companies/{company_id}/chats/{chat_id}/messages", dependencies=changes)
async def say(
    member: CurrentMember,
    chat_id: UUID,
    text: Annotated[Said, Form()] = "",
    files: Files = [],  # noqa: B006
    today: Annotated[date | None, Form()] = None,
    about: Annotated[str, Form(pattern=rf"{WHERE}|^$")] = "",
    about_name: Annotated[Name, Form()] = "",
    draft: Annotated[str | None, Form(max_length=refine.MAX_DRAFT)] = None,
) -> StreamingResponse:
    """The answer comes while it is written, one event for each piece. The app chooses
    the id of a new conversation, to ask for it later if it was closed meanwhile."""
    await features.require(member.email, features.ASSISTANT)
    media = await _read_files(files)
    if not media and not text:
        raise ApiError(code="WRONG_INPUT", status=422)
    asked = talking.Asked(
        text, media, _today(today), about, about_name, _waiting(draft)
    )
    return await talking.answer(member, chat_id, asked)


# Apps connected by MCP


class ConnectionOut(Output):
    id: UUID
    name: str
    can_write: bool
    created_at: object
    used_at: object | None


class ConnectionsOut(Output):
    address: str
    connections: list[ConnectionOut]


class NewKeyIn(Input):
    name: text(80, 1)
    can_write: bool = False


class NewKeyOut(Output):
    key: str
    """Only shown once"""


class RequestIn(Input):
    request: Annotated[str, Field(min_length=20, max_length=100)]


class RequestOut(Output):
    name: str
    goes_to: str
    can_write: bool


class YesIn(RequestIn):
    can_write: bool


class RedirectOut(Output):
    redirect: str


async def _connected_member(member: CurrentMember) -> Member:
    await features.require(member.email, features.MCP)
    return member


McpMember = Annotated[Member, Depends(_connected_member)]


@router.get("/companies/{company_id}/connections")
async def connections(member: McpMember) -> ConnectionsOut:
    found = await oauth.connections_of(member)
    return ConnectionsOut(
        address=oauth.RESOURCE,
        connections=[
            ConnectionOut(
                id=one.id,
                name=one.name,
                can_write=oauth.WRITE in one.scopes,
                created_at=one.created_at,
                used_at=one.used_at,
            )
            for one in found
        ],
    )


@router.post(
    "/companies/{company_id}/connections", status_code=201, dependencies=changes
)
async def create_key(member: McpMember, new: NewKeyIn) -> NewKeyOut:
    _, key = await oauth.new_key(member, new.name, new.can_write)
    return NewKeyOut(key=key)


@router.delete(
    "/companies/{company_id}/connections/{connection_id}",
    status_code=204,
    dependencies=changes,
)
async def disconnect(member: CurrentMember, connection_id: UUID) -> None:
    await oauth.disconnect(member, connection_id)


@router.post("/connect")
async def about_request(user: CurrentUser, asked: RequestIn) -> RequestOut:
    await features.require(user.email, features.MCP)
    return RequestOut(**await oauth.waiting_request(asked.request))


@router.post("/companies/{company_id}/connect", dependencies=changes)
async def allow(member: McpMember, answer: YesIn) -> RedirectOut:
    address = await oauth.answer_request(member, answer.request, answer.can_write)
    return RedirectOut(redirect=address)


@router.post("/connect/refuse")
async def refuse(user: CurrentUser, asked: RequestIn) -> RedirectOut:
    return RedirectOut(redirect=await oauth.refuse_request(asked.request))
