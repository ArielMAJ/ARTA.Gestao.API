"""
Asking the team for help. ARTA.Support keeps the tickets and takes them to the team.
What is of this product is here: which plans have it, what is sent with a ticket, and
the name that the AI gives to one.
"""

import asyncio
import json
import re
from typing import Any
from urllib.parse import unquote
from uuid import UUID, uuid4

import httpx
from loguru import logger

from src.ai import calls, prompts
from src.ai.models import File, Message
from src.config.env import Config
from src.exceptions.errors import ApiError, NotFound, Unavailable
from src.schemas.support import (
    DeviceIn,
    SupportOut,
    TicketOut,
    WholeTicket,
)
from src.services import features, plans
from src.services.access import Member
from src.services.arta import ask
from src.utils.enums import Role, Source
from src.utils.visitors import visitor

NAMED_WITHIN = 15
"""Seconds. The name of a ticket isn't worth more than this"""
LONGEST = 5000
SHORT = 60
"""What fits in a title as it is"""


async def is_on(email: str) -> bool:
    return bool(Config.SUPPORT_API_URL) and await features.has(email, features.SUPPORT)


async def days_of(member: Member) -> int | None:
    """How many the plan promises. 0 when it has no support, and None when there are no
    plans to respect."""
    kept = await plans.known_plan(member)
    return kept.limits.get("support_days", 0) if kept else None


async def require_new(member: Member) -> None:
    await _require(member)


async def _require(member: Member, new: bool = True) -> None:
    if not await is_on(member.email):
        raise ApiError("This is turned off.", code="FEATURE_OFF", status=403)
    if new and await days_of(member) == 0:
        raise ApiError(
            "Support is only in the paid plans.", code="SUPPORT_NEEDS_PLAN", status=403
        )


def _whose(member: Member) -> dict[str, str]:
    return {"owner": str(member.company_id), "person": str(member.person_id)}


# What the person sees


async def of_person(member: Member) -> SupportOut:
    await _require(member, new=False)
    days = await days_of(member)
    found = await _support("GET", "/tickets", params=_whose(member))
    return SupportOut(
        is_allowed=days != 0,
        days=days or None,
        tickets=[TicketOut(**one) for one in found],
    )


async def read(member: Member, ticket_id: UUID) -> WholeTicket:
    await _require(member, new=False)
    found = await _support("GET", f"/tickets/{_part(ticket_id)}", params=_whose(member))
    return WholeTicket(**found)


# What the person does


async def keep_files(member: Member, files: list[File]) -> list[str]:
    """Until the ticket is sent, which can wait for a yes."""
    if not files:
        return []
    sent = [("files", ("file", one.data, one.mime)) for one in files]
    found = await _support("POST", "/files", data=_whose(member), files=sent)
    return [one["id"] for one in found]


async def open_ticket(
    member: Member,
    *,
    title: str = "",
    text: str = "",
    files: list[File] | None = None,
    file_ids: list[str] | None = None,
    source: Source = Source.MANUAL,
    device: DeviceIn | None = None,
    ticket_id: UUID | None = None,
) -> WholeTicket:
    await _require(member)
    if not title:
        title, heard = await _name(member, text, files or [])
        text = "\n\n".join(filter(None, (text, heard)))[:LONGEST]
    ids = [*(file_ids or []), *await keep_files(member, files or [])]
    device = device or DeviceIn()
    body = {
        **_whose(member),
        "title": title[:120],
        "text": text,
        "files": ids,
        "name": member.name,
        "email": member.email,
        "rows": await _rows(member, source, device),
        "logs": _logs(device),
    }
    found = await _support("PUT", f"/tickets/{_part(ticket_id or uuid4())}", json=body)
    return WholeTicket(**found)


async def say(
    member: Member, ticket_id: UUID, message_id: UUID, text: str, files: list[File]
) -> WholeTicket:
    """Also in a plan without support, when the ticket is from before."""
    await _require(member, new=False)
    if not text and files:
        text = (await _name(member, "", files))[1]
    body = {**_whose(member), "text": text[:LONGEST]}
    body["files"] = await keep_files(member, files)
    path = f"/tickets/{_part(ticket_id)}/messages/{_part(message_id)}"
    return WholeTicket(**await _support("PUT", path, json=body))


async def reopen(member: Member, ticket_id: UUID) -> WholeTicket:
    await _require(member, new=False)
    path = f"/tickets/{_part(ticket_id)}/reopen"
    return WholeTicket(**await _support("POST", path, json=_whose(member)))


async def close(member: Member, ticket_id: UUID) -> None:
    await _require(member, new=False)
    await _support("POST", f"/tickets/{_part(ticket_id)}/close", json=_whose(member))


# What goes with a ticket

ROLES = {
    Role.ADMIN: "Administrador",
    Role.MANAGER: "Gerente",
    Role.STAFF: "Equipe",
}
SOURCES = {
    Source.MANUAL: "Formulário",
    Source.ASSISTANT: "Assistente do app",
    Source.MCP: "Outro assistente (MCP)",
}


async def _rows(
    member: Member, source: Source, device: DeviceIn
) -> list[tuple[str, str]]:
    kept = await plans.known_plan(member)
    known = visitor.get() or {}
    agent = unquote(known.get("X-Person-Device", ""))
    rows = [
        ("Empresa", member.company_name),
        ("Nível de acesso", ROLES.get(member.role, "")),
        ("Plano", kept.plan if kept else ""),
        ("Enviado por", SOURCES.get(source, "")),
        ("Página", device.page),
        ("Aparelho", "" if source is Source.MCP else device_name(agent)),
        ("Navegador", "" if source is Source.MCP else browser_name(agent)),
        ("Instalado na tela inicial", "Sim" if device.is_installed else ""),
        ("Tela", device.screen),
        ("Rede", device.network),
        ("IP", unquote(known.get("X-Person-IP", ""))),
        ("Local aproximado", unquote(known.get("X-Person-Location", ""))),
        ("Idioma", device.language),
        ("Fuso horário", device.time_zone),
        ("Tema", device.theme),
        ("Versão do app", device.version),
        ("Versão da API", Config.VERSION),
        ("User agent", agent),
    ]
    return [(name, value[:500]) for name, value in rows if value]


def _logs(device: DeviceIn) -> list[dict[str, str]]:
    asked = [
        f"{one.at} {one.method} {one.path} {one.status or 'sem resposta'} {one.ms}ms"
        for one in device.requests
    ]
    logs = {"Requisições": asked, "Erros do navegador": device.errors}
    return [
        {"title": title, "text": "\n".join(lines)}
        for title, lines in logs.items()
        if lines
    ]


_DEVICES = (
    (r"iPhone", "iPhone"),
    (r"iPad", "iPad"),
    (r"Android.*?; ([^;)]+?)(?: Build|\))", "Android"),
    (r"Android", "Android"),
    (r"Windows", "Windows"),
    (r"Macintosh", "Mac"),
    (r"Linux", "Linux"),
)
_BROWSERS = (
    (r"CriOS/(\d+)", "Chrome"),
    (r"FxiOS/(\d+)", "Firefox"),
    (r"EdgA?(?:iOS)?/(\d+)", "Edge"),
    (r"SamsungBrowser/(\d+)", "Samsung Internet"),
    (r"OPR/(\d+)", "Opera"),
    (r"Firefox/(\d+)", "Firefox"),
    (r"Chrome/(\d+)", "Chrome"),
    (r"Version/(\d+)[.\d]* .*Safari", "Safari"),
)


def _match(agent: str, known: tuple[tuple[str, str], ...]) -> str:
    for pattern, name in known:
        if found := re.search(pattern, agent):
            return " ".join([name, *filter(None, found.groups())])
    return ""


def device_name(agent: str) -> str:
    name = _match(agent, _DEVICES)
    version = re.search(r"OS (\d+(?:_\d+)*) like Mac", agent)
    return f"{name}, iOS {version[1].replace('_', '.')}" if version else name


def browser_name(agent: str) -> str:
    return _match(agent, _BROWSERS)


# The name of one


async def _name(member: Member, text: str, files: list[File]) -> tuple[str, str]:
    """Its title, and what was said in the audios. Asking for help isn't charged, and
    never stops because of the AI."""
    sounds = [one for one in files if one.mime.startswith("audio/")]
    plain = " ".join(text.split())
    if not sounds and len(plain) <= SHORT:
        return plain or "Foto enviada", ""
    first = plain[: SHORT * 2].rsplit(" ", 1)[0] if plain else "Áudio enviado"
    if not await features.has(member.email, features.ASSISTANT):
        return first, ""
    try:
        asked = Message("user", plain or "Está no áudio.", tuple(sounds))
        reply = await asyncio.wait_for(
            calls.generate(member, "ticket", prompts.TICKET, [asked]), NAMED_WITHIN
        )
        found = re.search(r"\{.*\}", reply.text, re.S)
        said = json.loads(found[0] if found else "{}")
        title = _clean(said.get("title"))[:120]
        return title or first, _clean(said.get("heard")) if sounds else ""
    except (ApiError, TimeoutError, ValueError, AttributeError) as error:
        logger.warning(f"No name for a ticket: {type(error).__name__}")
        return first, ""


def _clean(value: Any) -> str:
    return re.sub(r"[\0\ud800-\udfff]", "", str(value or "")).strip()


# ARTA.Support


def _part(id: UUID) -> str:
    """Of an address. Only letters and numbers, so nothing in it leads elsewhere."""
    part = id.hex
    if not part.isalnum():
        raise NotFound()
    return part


async def _support(method: str, path: str, **more: Any) -> Any:
    try:
        response = await ask(
            method,
            Config.SUPPORT_API_URL + path,
            Config.SUPPORT_API_KEY,
            Config.SUPPORT_BYPASS_SECRET,
            # It also waits for Jira and for the email
            timeout=15 if method == "GET" else 50,
            **more,
        )
    except httpx.HTTPError as error:
        logger.error(f"ARTA.Support failed: {type(error).__name__}")
        raise Unavailable(code="SUPPORT_UNAVAILABLE") from None
    if response.is_success:
        return response.json() if response.content else None
    match response.status_code:
        case 404:
            raise NotFound()
        case 409:
            raise ApiError("This ticket ended.", code="SUPPORT_CLOSED", status=409)
        case 429:
            raise ApiError("Too many for one day.", code="SUPPORT_LIMIT", status=429)
        case 413 | 415 as status:
            code = "TOO_LARGE" if status == 413 else "BAD_FILE"
            raise ApiError(code=code, status=status)
    logger.error(f"ARTA.Support answered {response.status_code} to {method}")
    raise Unavailable(code="SUPPORT_UNAVAILABLE")
