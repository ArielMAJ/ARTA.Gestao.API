"""
What an admin turns on and off, kept by ARTA.Flags. All of them are off until someone
turns them on. To add one, write it here and ask `has` where it matters.
"""

import time
from collections.abc import Collection

import httpx
from loguru import logger

from src.config.env import Config
from src.exceptions.errors import ApiError, NotFound, Unavailable
from src.schemas.accounts import FeatureOut, RulesIn
from src.services.arta import ask

EMAILS = "emails"
CAPTURE = "ai-capture"
ASSISTANT = "ai-assistant"
MCP = "mcp"
PLANS = "plans"
SUPPORT = "support"

# With what each one needs. Turning that off turns it off too
FEATURES: dict[str, str | None] = {
    EMAILS: None,
    CAPTURE: None,
    ASSISTANT: None,
    MCP: None,
    PLANS: None,
    SUPPORT: None,
}

REMEMBER_FOR = 15
MAX_REMEMBERED = 1000
_VISITOR = ""
_answers: dict[str, tuple[float, frozenset[str]]] = {}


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
        on = {
            flag["key"]
            for flag in response.json()["flags"]
            if (flag["value"] if email else flag["reason"] != "DISABLED")
        }
        known = frozenset(
            key for key, needs in FEATURES.items() if {key, needs or key} <= on
        )
    except (httpx.HTTPError, KeyError, ValueError) as error:
        logger.error(f"ARTA.Flags failed: {type(error).__name__}")
    if len(_answers) >= MAX_REMEMBERED:
        _answers.clear()
    _answers[email] = (time.monotonic() + REMEMBER_FOR, known)
    return known


async def has(email: str, key: str) -> bool:
    return key in await active(email)


async def require(email: str, key: str) -> None:
    if not await has(email, key):
        raise ApiError("This is turned off.", code="FEATURE_OFF", status=403)


async def rules() -> list[FeatureOut]:
    known = {flag["key"]: flag for flag in (await _manage("GET", "/flags")).json()}
    return [_feature(key, known.get(key)) for key in FEATURES]


async def change(key: str, new: RulesIn, changed_by: str) -> FeatureOut:
    _require_known(key)
    if set(new.users) & set(new.excluded_users):
        raise ApiError("Someone is in the two lists.", code="IN_BOTH_LISTS")
    body = {**new.model_dump(), "changed_by": changed_by}
    response = await _manage("PUT", f"/flags/{key}", json=body)
    # At once here, and in the other instances after what they remember
    _answers.clear()
    return _feature(key, response.json())


async def changes(key: str) -> list[FeatureOut]:
    _require_known(key)
    response = await _manage("GET", f"/flags/{key}/changes")
    return [_feature(key, flag) for flag in response.json()]


def _feature(key: str, flag: dict | None) -> FeatureOut:
    fields = {"enabled": False, "changed_by": None, "changed_at": None, **(flag or {})}
    return FeatureOut(**{**fields, "key": key, "needs": FEATURES[key]})


def _require_known(key: str, known: Collection[str] = FEATURES) -> None:
    if key not in known:
        raise NotFound()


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


async def _manage(method: str, path: str, **body: object) -> httpx.Response:
    """Admins have to know when it isn't working."""
    if Config.FLAGS_URL:
        try:
            return await _flags(method, path, **body)
        except httpx.HTTPError as error:
            logger.error(f"ARTA.Flags failed: {type(error).__name__}")
    raise Unavailable(code="FLAGS_UNAVAILABLE")
