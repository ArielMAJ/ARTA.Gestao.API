"""
Logging in with the ARTA account, and connecting it to the account of this system, which
stays the same. ARTA.SSO does both: here only passes what the person did.
"""

import time

import httpx
from loguru import logger

from src.config.env import Config
from src.exceptions.errors import ApiError, Unavailable
from src.schemas.accounts import (
    ArtaAnswer,
    ArtaLogin,
    ConnectedLogins,
    LoginMethods,
    TokenOut,
)
from src.services.sso import _expect, _problem, _sso

REMEMBER_SECONDS = 60
RETURN_PAGE = "/login/arta"
"""Of the app. The same address is in the panel of ARTA.SSO"""

_methods: tuple[float, LoginMethods] | None = None


def forget_methods() -> None:
    """Only for the tests."""
    global _methods
    _methods = None


async def methods() -> LoginMethods:
    """An admin changes them in the panel of ARTA.SSO."""
    global _methods
    if _methods and _methods[0] > time.monotonic():
        return _methods[1]
    found = LoginMethods(password=True)
    try:
        response = await _sso("GET", "/auth/methods")
        answer = response.raise_for_status().json()
        arta = answer.get("arta")
        found = LoginMethods(
            password="password" in answer["methods"],
            arta=ArtaLogin(**arta) if arta else None,
        )
    except (Unavailable, httpx.HTTPError, KeyError, TypeError, ValueError) as error:
        # The page of the login opens anyway, and says what is wrong when it is used
        logger.error(f"The types of login: {type(error).__name__}")
    _methods = (time.monotonic() + REMEMBER_SECONDS, found)
    return found


async def open_with(code: str, verifier: str, authorization: str = "") -> ArtaAnswer:
    """
    With a login in `authorization`, connects both accounts. Without one, `missing` says
    what is needed before logging in.
    """
    body = {
        "code": code,
        "code_verifier": verifier,
        "redirect_uri": Config.APP_URL + RETURN_PAGE,
    }
    return ArtaAnswer(**await _ask("open", body, authorization))


async def create(ticket: str) -> TokenOut:
    return TokenOut(**await _ask("create", {"ticket": ticket}))


async def connect(ticket: str, password: str) -> TokenOut:
    """An email alone never opens an account that already exists."""
    return TokenOut(**await _ask("connect", {"ticket": ticket, "password": password}))


async def connected(authorization: str) -> ConnectedLogins:
    response = await _sso("GET", "/auth/external", authorization=authorization)
    _expect(response, "/auth/external")
    answer = response.json()
    return ConnectedLogins(
        arta="arta" in answer["providers"], has_password=answer["has_password"]
    )


async def disconnect(authorization: str) -> None:
    await _ask("disconnect", {"provider": "arta"}, authorization)


async def _ask(what: str, body: dict[str, str], authorization: str = "") -> dict:
    path = f"/auth/external/{what}"
    response = await _sso("POST", path, authorization=authorization, json=body)
    match response.status_code, _problem(response).get("type"):
        case 401, _ if what == "connect":
            raise ApiError("Wrong password.", code="WRONG_PASSWORD", status=401)
        case 409, "connected":
            raise ApiError("Already connected.", code="ARTA_CONNECTED", status=409)
        case 409, "only_login":
            raise ApiError("Choose a password.", code="ONLY_LOGIN", status=409)
        case 409, _:
            raise ApiError("There is an account.", code="EMAIL_IN_USE")
        case 400 | 422, _:
            raise ApiError("This login doesn't work anymore.", code="ARTA_EXPIRED")
        case 403, _:
            raise ApiError("This login is off.", code="ARTA_OFF", status=403)
    _expect(response, path)
    return response.json() if response.content else {}
