"""
All that a message asks for. In a photo or an audio, what happened and what is new is
read at once. What is about something that exists already, or is a question, goes to the
assistant, which can look for it.
"""

from dataclasses import dataclass, field
from datetime import date

from src.ai import calls, capture, prompts
from src.ai.assistant import Turn, work
from src.ai.models import File, Reply
from src.ai.office import Draft, Office, Read
from src.ai.pages import GONE, is_about_one, what_is_open
from src.ai.writer import Writer
from src.exceptions.errors import ApiError, Forbidden, NotFound
from src.services.access import Member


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
    """The conversation can have begun in a page (`about`)."""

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
