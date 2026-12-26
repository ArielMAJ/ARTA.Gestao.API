"""
One answer of the assistant in a conversation that is kept. Who asked sees it while it
is written, and can also leave: it goes on until the end, and is there when they return.
"""

import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import suppress
from datetime import date
from uuid import UUID

from loguru import logger
from starlette.requests import ClientDisconnect
from starlette.responses import StreamingResponse
from starlette.types import Receive, Scope, Send

from src.ai import assistant, calls, capture, prompts
from src.ai.models import File, Message
from src.ai.writer import Writer
from src.exceptions.errors import ApiError
from src.services import chats, credits
from src.services.access import Member

SAVE_EVERY = 1.2
"""Seconds. For who opens the conversation in the middle of an answer"""
SILENT_FOR = 10
"""Seconds. What is quiet for too long is closed by what is in the way"""


async def answer(
    member: Member, chat_id: UUID, text: str, files: list[File], today: date
) -> "Live":
    is_new, message_id, remembered = await chats.begin(
        member, chat_id, text, len(files)
    )
    writer = Writer()
    turns = [assistant.Turn(role=one.role, text=one.text) for one in remembered]
    work = asyncio.create_task(
        _work(member, chat_id, message_id, turns, files, today, writer, is_new)
    )
    return Live(writer, work)


class Live(StreamingResponse):
    """Doesn't end before the work, as a server without requests can be turned off."""

    def __init__(self, writer: Writer, work: asyncio.Task):
        super().__init__(
            _events(writer),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-store, no-transform"},
        )
        self._work = work

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            await super().__call__(scope, receive, send)
        except (ClientDisconnect, OSError):
            logger.info("Someone left before the end of an answer")
        finally:
            await asyncio.shield(self._work)


async def _events(writer: Writer) -> AsyncIterator[str]:
    while True:
        try:
            event = await asyncio.wait_for(writer.next(), SILENT_FOR)
        except TimeoutError:
            yield ": still here\n\n"
            continue
        if event is None:
            return
        yield f"data: {json.dumps(event, ensure_ascii=False)}\n\n"


async def _work(
    member: Member,
    chat_id: UUID,
    message_id: UUID,
    turns: list[assistant.Turn],
    files: list[File],
    today: date,
    writer: Writer,
    is_new: bool,
) -> None:
    saving = asyncio.create_task(_keep_saving(member, message_id, writer))
    try:
        action = await credits.action_of(files, alone="question")
        async with credits.paid(member, action):
            office = await capture.office_of(member)
            text, used, drafts = await assistant.work(
                member, office, turns, files, today, writer
            )
            kept = await capture.keep(member, "assistant", drafts) if drafts else None
            await _stop(saving)
            await chats.write(
                member,
                message_id,
                text=text,
                used=used,
                capture_id=kept.id if kept else None,
                state="done",
            )
            ready = await chats.message(member, message_id)
            # Nothing when the conversation was deleted meanwhile
            if ready:
                writer.tell("done", message=ready.model_dump(mode="json"))
            if ready and is_new:
                await _name(member, chat_id, turns[-1].text, text, writer)
    except Exception as error:
        await _stop(saving)
        is_known = isinstance(error, ApiError)
        if not is_known:
            logger.error(f"An answer failed: {type(error).__name__}")
        code = error.code if is_known else "UNEXPECTED"
        with suppress(Exception):
            await chats.write(member, message_id, text="", state="failed", problem=code)
        details = error.details if is_known else {}
        writer.tell("failed", code=code, seconds=details.get("seconds", 0))
    finally:
        await _stop(saving)
        writer.close()


async def _keep_saving(member: Member, message_id: UUID, writer: Writer) -> None:
    while True:
        await asyncio.sleep(SAVE_EVERY)
        try:
            await chats.write(
                member, message_id, text=writer.text, used=list(writer.used)
            )
        except Exception as error:
            # The answer doesn't depend on this
            logger.warning(f"A piece was not saved: {type(error).__name__}")


async def _stop(task: asyncio.Task) -> None:
    task.cancel()
    with suppress(asyncio.CancelledError):
        await task


async def _name(
    member: Member, chat_id: UUID, asked: str, answered: str, writer: Writer
) -> None:
    """A short name for a new conversation. Without one, it keeps its first words."""
    try:
        reply = await calls.generate(
            member,
            "title",
            prompts.TITLE,
            [
                Message(
                    "user", f"Pessoa: {asked[:1000]}\n\nAssistente: {answered[:1000]}"
                )
            ],
        )
        lines = reply.text.strip().splitlines()
        title = chats.first_title(lines[0].strip(" \"'“”*#.")) if lines else ""
        if title and await chats.give_title(
            member, chat_id, title, chats.first_title(asked)
        ):
            writer.tell("title", title=title)
    except Exception as error:
        logger.warning(f"No name for a conversation: {type(error).__name__}")
