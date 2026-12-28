from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Form
from pydantic import Field, ValidationError

from src.entrypoints.ai import Files, _read_files
from src.exceptions.errors import ApiError
from src.schemas.fields import text
from src.schemas.support import DeviceIn, SupportOut, WholeTicket
from src.services import support
from src.services.access import CurrentMember, count_change
from src.utils.enums import Source

router = APIRouter(prefix="/companies/{company_id}/support", tags=["Support"])
changes = [Depends(count_change)]

Said = text(support.LONGEST)
Title = text(120)
Device = Annotated[str, Form(max_length=40_000)]
FileIds = Annotated[list[UUID], Form(), Field(max_length=4)]


def _device(sent: str) -> DeviceIn:
    """It only helps to find the problem, so what is wrong in it never stops anyone."""
    try:
        return DeviceIn.model_validate_json(sent) if sent else DeviceIn()
    except ValidationError:
        return DeviceIn()


@router.get("")
async def get_support(member: CurrentMember) -> SupportOut:
    """The tickets of this person, and nobody else's."""
    return await support.of_person(member)


@router.put("/tickets/{ticket_id}", dependencies=changes)
async def open_ticket(
    member: CurrentMember,
    ticket_id: UUID,
    said: Annotated[Said, Form(alias="text")] = "",
    title: Annotated[Title, Form()] = "",
    device: Device = "",
    file_ids: FileIds = [],  # noqa: B006
    files: Files = [],  # noqa: B006
) -> WholeTicket:
    """With a title, it is one that the assistant prepared and the person agreed with.
    The app chooses the id, so that sending it again doesn't open another one."""
    media = await _read_files(files)
    if not (said or media or file_ids):
        raise ApiError(code="WRONG_INPUT", status=422)
    return await support.open_ticket(
        member,
        title=title,
        text=said,
        files=media,
        file_ids=[str(one) for one in file_ids],
        source=Source.ASSISTANT if title else Source.MANUAL,
        device=_device(device),
        ticket_id=ticket_id,
    )


@router.get("/tickets/{ticket_id}")
async def read_ticket(member: CurrentMember, ticket_id: UUID) -> WholeTicket:
    return await support.read(member, ticket_id)


@router.put("/tickets/{ticket_id}/replies/{message_id}", dependencies=changes)
async def say(
    member: CurrentMember,
    ticket_id: UUID,
    message_id: UUID,
    said: Annotated[Said, Form(alias="text")] = "",
    files: Files = [],  # noqa: B006
) -> WholeTicket:
    media = await _read_files(files)
    if not (said or media):
        raise ApiError(code="WRONG_INPUT", status=422)
    return await support.say(member, ticket_id, message_id, said, media)


@router.post("/tickets/{ticket_id}/reopen", dependencies=changes)
async def reopen(member: CurrentMember, ticket_id: UUID) -> WholeTicket:
    return await support.reopen(member, ticket_id)


@router.post("/tickets/{ticket_id}/close", status_code=204, dependencies=changes)
async def close(member: CurrentMember, ticket_id: UUID) -> None:
    """The person saw that it was solved."""
    await support.close(member, ticket_id)
