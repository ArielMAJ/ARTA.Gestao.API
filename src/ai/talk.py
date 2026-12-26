"""
One answer of the assistant in a conversation that is kept. Who asked sees it while it
is written, and can also leave: it goes on until the end, and is there when they return.
"""

import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import suppress
from datetime import date
from typing import Any
from uuid import UUID

from loguru import logger
from starlette.requests import ClientDisconnect
from starlette.responses import StreamingResponse
from starlette.types import Receive, Scope, Send

from src.ai import assistant, calls, capture, listen, prompts
from src.ai.models import File, Message
from src.ai.writer import Writer
from src.exceptions.errors import ApiError
from src.schemas.chats import MessageOut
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
    turns = recall(remembered)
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
            said = await listen.answer(member, office, turns, files, today, writer)
            text, drafts = said.text, said.drafts
            kept = await capture.keep(member, "assistant", drafts) if drafts else None
            await _stop(saving)
            asked = "\n".join(filter(None, (turns[-1].text, said.heard)))
            if said.heard:
                await chats.hear(member, message_id, asked)
            await chats.write(
                member,
                message_id,
                text=text,
                used=said.used,
                capture_id=kept.id if kept else None,
                state="done",
            )
            ready = await chats.message(member, message_id)
            # Nothing when the conversation was deleted meanwhile
            if ready:
                message = ready.model_dump(mode="json")
                writer.tell("done", message=message, said=asked)
            if ready and is_new:
                about = text or _in_words(message["drafts"], {})
                await _name(member, chat_id, turns[-1].text, asked, about, writer)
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


def recall(messages: list[MessageOut]) -> list[assistant.Turn]:
    """For the model. The files aren't kept, but what was prepared from them is, so that
    it can be corrected in words. The last message is the one that is asked now."""
    turns = []
    for index, one in enumerate(messages):
        text = one.text
        if one.role == "user" and one.files and index < len(messages) - 1:
            text = f"{text}\n({one.files} arquivo enviado)".strip()
        if one.drafts:
            text = f"{text}\n\n{_in_words(one.drafts, one.settled)}".strip()
        turns.append(assistant.Turn(role=one.role, text=text))
    return turns


_DONE = {"saved": "salvo pela pessoa", "left": "descartado pela pessoa"}


def _in_words(drafts: list[dict[str, Any]], settled: dict[int, str]) -> str:
    lines = [
        f"- {one['kind']}, {_DONE.get(settled.get(at, ''), 'espera a confirmação')}: "
        f"{json.dumps(one['fields'], ensure_ascii=False)}"
        for at, one in enumerate(drafts)
    ]
    return "\n".join(["Rascunhos desta resposta:", *lines])[: assistant.MAX_ANSWER]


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
    member: Member,
    chat_id: UUID,
    written: str,
    asked: str,
    answered: str,
    writer: Writer,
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
            member, chat_id, title, chats.first_title(written)
        ):
            writer.tell("title", title=title)
    except Exception as error:
        logger.warning(f"No name for a conversation: {type(error).__name__}")
