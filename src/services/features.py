"""
What the backoffice turns on and off, kept by ARTA.Flags. All of them are off until
someone turns them on. To add one, write it here and ask `has` where it matters.
"""

import time
from typing import Literal

import httpx
from loguru import logger

from src.config.env import Config
from src.exceptions.errors import ApiError
from src.services.arta import ask

EMAILS = "emails"
ASSISTANT = "ai-assistant"
MCP = "mcp"
PLANS = "plans"
SUPPORT = "support"
DEVICES = "devices"
GLASS_BAR = "glass-bar"
GLASS_MENU = "glass-menu"
PASSKEYS = "passkeys"

# With what each one needs. Turning that off turns it off too
FEATURES: dict[str, str | None] = {
    EMAILS: None,
    ASSISTANT: None,
    MCP: None,
    PLANS: None,
    SUPPORT: None,
    DEVICES: None,
    GLASS_BAR: None,
    GLASS_MENU: None,
    PASSKEYS: None,
}

MAX_REMEMBERED = 1000
_VISITOR = ""
_answers: dict[str, tuple[float, frozenset[str]]] = {}
_everyone: set[str] = set()
"""The ones that are on whoever the person is"""


async def active(email: str = _VISITOR) -> frozenset[str]:
    """
    The features that someone has. Without an email, the ones that at least some people
    have, since a visitor can turn out to be one of them. It never fails: when
    ARTA.Flags doesn't answer it is like the last time, or off.
    """
    until, known = _answers.get(email, (0.0, frozenset[str]()))
    if until > time.monotonic() or not Config.FLAGS_URL:
        return known
    try:
        context = {"targetingKey": email} if email else {}
        response = await _flags(
            "POST", "/ofrep/v1/evaluate/flags", json={"context": context}
        )
        flags = response.json()["flags"]
        on = {
            flag["key"]
            for flag in flags
            if (flag["value"] if email else flag["reason"] != "DISABLED")
        }
        if not email:
            _everyone.clear()
            _everyone.update(flag["key"] for flag in flags if flag["value"])
        known = frozenset(
            key for key, needs in FEATURES.items() if {key, needs or key} <= on
        )
    except (httpx.HTTPError, KeyError, ValueError) as error:
        logger.error(f"ARTA.Flags failed: {type(error).__name__}")
    if len(_answers) >= MAX_REMEMBERED:
        _answers.clear()
    _answers[email] = (time.monotonic() + Config.FLAGS_REMEMBER_SECONDS, known)
    return known


async def has(email: str, key: str) -> bool:
    return key in await active(email)


async def reach(key: str) -> Literal["everyone", "some"] | None:
    """For a page that doesn't know yet who is there."""
    if not await has(_VISITOR, key):
        return None
    return "everyone" if key in _everyone else "some"


async def require(email: str, key: str) -> None:
    if not await has(email, key):
        raise ApiError("This is turned off.", code="FEATURE_OFF", status=403)


async def _flags(method: str, path: str, **body: object) -> httpx.Response:
    response = await ask(
        method,
        Config.FLAGS_URL + path,
        Config.FLAGS_API_KEY,
        Config.FLAGS_BYPASS_SECRET,
        timeout=10,
        **body,
    )
    return response.raise_for_status()
