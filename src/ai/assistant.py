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

from src.ai import calls, capture, prompts, proposals
from src.ai.models import File, Message, Tool, ToolCall
from src.ai.reading import PREFIX, to_record
from src.ai.writer import Writer
from src.exceptions.errors import ApiError
from src.mcp_server.server import server
from src.mcp_server.tools import DRAFTED, SUPPORT, acting_as, is_for
from src.services import credits, support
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


SHOW = Tool(
    "show_found",
    "Shows to the person, as cards that open each one, the services, expenses or "
    "payers that they were looking for. Use the ids of the searches, only of what "
    "answers them, at most 10. Then say in one sentence what was found.",
    {
        "type": "object",
        "properties": {
            "kind": {"type": "string", "enum": list(proposals.SHOWN)},
            "ids": {"type": "array", "items": {"type": "string"}},
        },
        "required": ["kind", "ids"],
    },
)
"""Only here: other apps have the links"""


async def _tools(member: Member) -> list[Tool]:
    has_support = await support.is_on(member.email)
    return [
        Tool(
            tool.name,
            tool.description or "",
            _for_models(tool.input_schema, can_replace=tool.name in DRAFTED),
        )
        for tool in await server.list_tools()
        if is_for(member, tool.name) and (has_support or tool.name not in SUPPORT)
    ] + [SHOW]


REPLACES = {
    "type": "integer",
    "description": "Only when the person corrects a draft of this conversation that "
    "still waits: its number. This one, complete, takes its place.",
}


def _for_models(schema: dict[str, Any], can_replace: bool = False) -> dict[str, Any]:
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

    made = simple(schema)
    # Here the person confirms in the app, and not by a word of the model
    made.get("properties", {}).pop("confirmed", None)
    if can_replace:
        made["properties"]["replaces"] = REPLACES
    return made


async def talk(
    member: Member, turns: list[Turn], files: list[File], today: date
) -> Answer:
    async with credits.paid(member, await credits.action_of(files, alone="question")):
        office = await capture.office_of(member)
        text, used, drafts = await work(member, office, turns, files, today)
    answer = Answer(text=text, used=used)
    if drafts:
        await with_files(member, drafts, files)
        kept = await capture.keep(member, "assistant", drafts)
        answer.capture_id, answer.drafts = kept.id, kept.drafts
    return answer


async def with_files(
    member: Member, drafts: list[capture.Draft], files: list[File]
) -> None:
    """The audio or the photo of who asks for help goes with the ticket, if they agree
    with it. Only that: the other files are never kept."""
    tickets = [one for one in drafts if one.kind == "ticket"]
    if not tickets or not files:
        return
    try:
        kept = await support.keep_files(member, files)
    except ApiError:
        # What was said is in the ticket anyway
        return
    tickets[0].fields["file_ids"] = kept
    tickets[0].fields["kinds"] = [one.mime.split("/")[0] for one in files]


async def work(
    member: Member,
    office: capture.Office,
    turns: list[Turn],
    files: list[File],
    today: date,
    writer: Writer | None = None,
) -> tuple[str, list[str], list[capture.Draft]]:
    """What it says, the tools that it used, and what it prepared. Saves nothing."""
    system = prompts.assist_prompt(
        today, member.name, office.company, office.about, member.currency
    )
    messages = [Message(turn.role, turn.text) for turn in turns]
    messages[-1] = Message("user", turns[-1].text, tuple(files))
    tools = await _tools(member)
    offered = {tool.name for tool in tools}
    drafts: list[capture.Draft] = []
    used: list[str] = []
    text = ""
    for round_number in range(MAX_ROUNDS):
        is_last = round_number == MAX_ROUNDS - 1
        if writer:
            writer.new_round()
        reply = await calls.generate(
            member,
            "assistant",
            system,
            messages,
            tools=None if is_last else tools,
            hear=writer.hear if writer else None,
        )
        text = reply.text or text
        if not reply.calls:
            break
        messages.append(Message("model", reply.text, calls=reply.calls))
        for call in reply.calls:
            if writer:
                writer.use(call.name)
            if call.name not in offered:
                result = "Error: there is no tool with this name."
            elif call.name == SHOW.name:
                result = await _show(member, call, drafts)
            elif call.name in DRAFTED:
                result = _draft(office, call, drafts, today)
            else:
                result = await _run(member, call, drafts)
            used.append(call.name)
            messages.append(Message("tool", result[:MAX_ANSWER], answers=call))
    return text.strip(), list(dict.fromkeys(used)), drafts


async def _show(member: Member, call: ToolCall, drafts: list[capture.Draft]) -> str:
    try:
        found = await proposals.found(
            member, call.arguments["kind"], call.arguments["ids"]
        )
    except (ApiError, KeyError, TypeError, ValueError):
        return "Error: use `kind` and the `ids` that a search gave."
    drafts += found
    return json.dumps({"shown": len(found)})


async def _run(member: Member, call: ToolCall, drafts: list[capture.Draft]) -> str:
    given = {k: v for k, v in call.arguments.items() if k != "confirmed"}
    try:
        with acting_as(member, drafts):
            result = await server.call_tool(call.name, given)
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
    given = {k: v for k, v in call.arguments.items() if k != "confirmed"}
    fields = given.pop("values", None) or []
    replaces = given.pop("replaces", None)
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
    draft.replaces = replaces if isinstance(replaces, int) else None
    drafts.append(draft)
    return json.dumps(
        {"draft": draft.fields, "check": draft.problems, "saved": False},
        ensure_ascii=False,
    )
