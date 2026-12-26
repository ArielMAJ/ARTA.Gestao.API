"""
The assistant of the app. It uses the same tools that MCP offers, and runs the ones that
only look. The ones that write become drafts: the person confirms them in the app.
"""

import json
import logging
from datetime import date
from typing import Any
from uuid import UUID

from mcp.server.mcpserver.exceptions import ToolError
from pydantic import BaseModel

from src.ai import calls, capture, prompts
from src.ai.models import File, Message, Tool, ToolCall
from src.ai.reading import PREFIX, to_record
from src.mcp_server.server import server
from src.mcp_server.tools import WRITES, acting_as
from src.services import credits
from src.services.access import Member

MAX_ROUNDS = 6
MAX_ANSWER = 12_000
"""Characters of the answer of a tool that go to the model"""


class Turn(BaseModel):
    role: str
    text: str


class Answer(BaseModel):
    text: str
    used: list[str]
    """Tools that it used, for the person to know where the numbers came from"""
    capture_id: UUID | None = None
    drafts: list[dict[str, Any]] = []


async def _tools() -> list[Tool]:
    return [
        Tool(tool.name, tool.description or "", _for_models(tool.input_schema))
        for tool in await server.list_tools()
        # Changing something that exists is done in its page
        if tool.name != "change_service"
    ]


def _for_models(schema: dict[str, Any]) -> dict[str, Any]:
    """Without the references, which not every model follows."""
    definitions = schema.get("$defs", {})

    def simple(node: Any) -> Any:
        if isinstance(node, list):
            return [simple(item) for item in node]
        if not isinstance(node, dict):
            return node
        if "$ref" in node:
            return simple(definitions[node["$ref"].split("/")[-1]])
        return {
            key: simple(value)
            for key, value in node.items()
            if key not in ("$defs", "title", "default")
            # A field can be called title too
            or isinstance(value, dict)
            and key != "$defs"
        }

    return simple(schema)


async def talk(
    member: Member, turns: list[Turn], files: list[File], today: date
) -> Answer:
    async with credits.paid(member, credits.action_of(files, alone="question")):
        return await _talk(member, turns, files, today)


async def _talk(
    member: Member, turns: list[Turn], files: list[File], today: date
) -> Answer:
    office = await capture.office_of(member)
    system = prompts.assist_prompt(
        today, member.name, office.company, office.about, member.currency
    )
    messages = [Message(turn.role, turn.text) for turn in turns]
    messages[-1] = Message("user", turns[-1].text, tuple(files))
    tools = await _tools()
    offered = {tool.name for tool in tools}
    drafts: list[capture.Draft] = []
    used: list[str] = []
    text = ""
    for round_number in range(MAX_ROUNDS):
        is_last = round_number == MAX_ROUNDS - 1
        reply = await calls.generate(
            member, "assistant", system, messages, tools=None if is_last else tools
        )
        text = reply.text or text
        if not reply.calls:
            break
        messages.append(Message("model", reply.text, calls=reply.calls))
        for call in reply.calls:
            if call.name not in offered:
                result = "Error: there is no tool with this name."
            elif call.name in WRITES:
                result = _draft(office, call, drafts, today)
            else:
                result = await _run(member, call)
            used.append(call.name)
            messages.append(Message("tool", result[:MAX_ANSWER], answers=call))
    answer = Answer(text=text.strip(), used=list(dict.fromkeys(used)))
    if drafts:
        kept = await capture.keep(member, "assistant", drafts)
        answer.capture_id, answer.drafts = kept.id, kept.drafts
    return answer


async def _run(member: Member, call: ToolCall) -> str:
    try:
        with acting_as(member):
            result = await server.call_tool(call.name, call.arguments)
        structured = getattr(result, "structured_content", None)
        return json.dumps(structured, ensure_ascii=False, default=str)
    except ToolError as error:
        # The model reads it and tries again
        return f"Error: {error}"
    except Exception as error:
        logging.getLogger(__name__).error("Tool failed: %s", type(error).__name__)
        return "Error: this didn't work. Don't try it again."


def _draft(
    office: capture.Office, call: ToolCall, drafts: list[capture.Draft], today: date
) -> str:
    """Goes through the same checks of what is read in a photo."""
    if len(drafts) >= capture.MAX_RECORDS:
        return "Error: too many drafts. Ask the person to confirm these first."
    given = dict(call.arguments)
    fields = given.pop("values", None) or []
    is_expense = call.name == "create_expense"
    given["kind"] = "expense" if is_expense else "service"
    given["written_total"] = given.pop("amount" if is_expense else "agreed_total", None)
    if is_expense and given.pop("paid", True) is False:
        given["status"] = "scheduled"
    if not isinstance(fields, list) or not all(isinstance(one, dict) for one in fields):
        return "Error: `values` is a list of field and value."
    given |= {f"{PREFIX}{one.get('field')}": one.get("value") for one in fields}
    record = to_record(given)
    if not record:
        return "Error: some fields are wrong. Check their types."
    draft = capture.to_draft(record, office, today)
    drafts.append(draft)
    return json.dumps(
        {"draft": draft.fields, "check": draft.problems, "saved": False},
        ensure_ascii=False,
    )
