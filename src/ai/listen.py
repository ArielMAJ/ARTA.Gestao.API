"""
All that a photo, an audio or a text asks for. What happened, and what is new, is read
at once. What is about something that exists already, or is a question, goes to the
assistant, which can look for it.
"""

from datetime import date
from uuid import UUID

from src.ai import calls, capture
from src.ai.assistant import Turn, work
from src.ai.models import File, Reply
from src.ai.office import Draft, Office
from src.database.models import Capture
from src.exceptions.errors import ApiError, Forbidden
from src.schemas.history import Module
from src.services import business, credits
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
    """What someone asks to change in the service or expense that is open. `about` is
    its address: `services/{id}`."""
    module, own = about.split("/")
    if module == Module.SERVICES:
        found = await business.service(member, UUID(own))
    else:
        found = await business.expense(member, UUID(own))
    if not found.can_edit:
        raise Forbidden()
    whole = found.model_dump_json(exclude={"lines", "shared_with"})
    said = (
        f"Estou com este registro aberto ({module}), e o pedido é só sobre ele:\n"
        f"{whole}\n\nO pedido: {text or 'está no arquivo anexado.'}"
    )
    async with credits.paid(member, await credits.action_of(files, alone="text")):
        office = await capture.office_of(member)
        reply, _, drafts = await work(
            member, office, [Turn(role="user", text=said)], files, today
        )
        drafts = _with_reply(drafts, reply, 1)
        if not drafts:
            raise ApiError(code="NOTHING_FOUND", status=422)
        kind = files[0].mime.split("/")[0] if files else "text"
        return await capture.keep(member, kind, drafts, "", capture_id)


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
