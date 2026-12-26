"""
Logging in with ARTA, Google, Apple or GitHub, and connecting them to the account of
this system, which stays the same. ARTA.SSO does it all: here only passes what the
person did, and nothing of the others ever comes here.
"""

import time
from typing import get_args

import httpx
from loguru import logger

from src.config.env import Config
from src.exceptions.errors import ApiError, Unavailable
from src.schemas.accounts import (
    ArtaAnswer,
    ArtaLogin,
    ArtaProofIn,
    ConnectedLogins,
    LoginMethods,
    Provider,
    TokenOut,
)
from src.services import features
from src.services.sso import _expect, _problem, _sso, explain_refusal

REMEMBER_SECONDS = 60
PROVIDERS: tuple[str, ...] = get_args(Provider)
RETURN_PAGE = "/login/arta"
"""Of the app. The same address is in the panel of ARTA.SSO"""

_methods: tuple[float, LoginMethods] | None = None


# A state that is not known yet is ignored
_CLOSED = ("list", "nobody", "full")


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
        places = {name: answer.get(name) for name in PROVIDERS}
        found = LoginMethods(
            password="password" in answer["methods"],
            registration=who
            if (who := answer.get("registration")) in _CLOSED
            else None,
            **{name: ArtaLogin(**place) for name, place in places.items() if place},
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
    body = _login_in(code, verifier)
    answer = ArtaAnswer(**await _ask("open", body, authorization))
    if answer.missing != "password":
        return answer
    return answer.model_copy(update={"ways": await _usable(answer)})


def _login_in(code: str, verifier: str) -> dict[str, str]:
    return {
        "code": code,
        "code_verifier": verifier,
        "redirect_uri": Config.APP_URL + RETURN_PAGE,
    }


async def _usable(answer: ArtaAnswer) -> list[str]:
    """An older ARTA.SSO only has the password."""
    ways = [
        way
        for way in answer.ways or ["password"]
        if way in (*PROVIDERS, "password", "email")
    ]
    if await features.has(answer.email or "", features.EMAILS):
        return ways
    return [way for way in ways if way != "email"]


async def create(ticket: str, send_email: bool) -> TokenOut:
    """The email is to confirm the address, when the other account doesn't prove it."""
    body = {"ticket": ticket, "send_email": send_email}
    return TokenOut(**await _ask("create", body))


async def connect(given: ArtaProofIn) -> TokenOut:
    """An email alone never opens an account that already exists."""
    if not given.is_one():
        raise ApiError("Send one proof.", code="WRONG_INPUT", status=422)
    body: dict[str, object] = {"ticket": given.ticket}
    if given.login:
        body["login"] = _login_in(given.login.code, given.login.verifier)
    elif given.email_code:
        body["email_code"] = given.email_code
    else:
        body["password"] = given.password
    return TokenOut(**await _ask("connect", body))


async def send_code(ticket: str) -> None:
    """To the email of the account that is here, for who has no other way."""
    await _ask("code", {"ticket": ticket})


async def connected(authorization: str) -> ConnectedLogins:
    response = await _sso("GET", "/auth/external", authorization=authorization)
    _expect(response, "/auth/external")
    answer = response.json()
    providers = [name for name in answer["providers"] if name in PROVIDERS]
    return ConnectedLogins(
        arta="arta" in providers,
        providers=providers,
        has_password=answer["has_password"],
    )


async def disconnect(provider: str, authorization: str) -> None:
    await _ask("disconnect", {"provider": provider}, authorization)


async def _ask(what: str, body: dict, authorization: str = "") -> dict:
    path = f"/auth/external/{what}"
    response = await _sso("POST", path, authorization=authorization, json=body)
    explain_refusal(response)
    match response.status_code, _problem(response).get("type"):
        case 401, _ if "email_code" in body:
            raise ApiError("Wrong code.", code="WRONG_CODE", status=401)
        case 401, _ if what == "connect":
            raise ApiError("Wrong password.", code="WRONG_PASSWORD", status=401)
        case 409, "connected":
            raise ApiError("Already connected.", code="ARTA_CONNECTED", status=409)
        case 409, "only_login":
            raise ApiError("Choose a password.", code="ONLY_LOGIN", status=409)
        case 409, _:
            raise ApiError("There is an account.", code="EMAIL_IN_USE")
        case 400, "no_email":
            raise ApiError("That account has no email.", code="NO_EMAIL_THERE")
        case 400, "code_over":
            raise ApiError("This code expired.", code="CODE_OVER")
        case 403, "another_account":
            raise ApiError("It doesn't open that account.", code="OTHER_ACCOUNT")
        case 400 | 422, _:
            raise ApiError("This login doesn't work anymore.", code="ARTA_EXPIRED")
        case 403, _:
            raise ApiError("This login is off.", code="ARTA_OFF", status=403)
    _expect(response, path)
    return response.json() if response.content else {}
