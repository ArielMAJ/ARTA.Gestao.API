"""Logins, passwords and confirmations, which are all of ARTA.SSO."""

import asyncio
import hashlib
from dataclasses import dataclass

import httpx
from loguru import logger

from src.config.env import Config
from src.exceptions.errors import ApiError, Forbidden, NotLoggedIn, TooMany, Unavailable
from src.schemas.accounts import OpenLogin, TokenOut
from src.schemas.visits import Visit
from src.services.arta import ask
from src.utils.visitors import visitor

# What ARTA.SSO tells the owner about, or shows in the list of where an account is open.
# Nothing else needs to know who is asking.
WITH_VISITOR = {
    "/auth/token",
    "/user/register",
    "/auth/external/open",
    "/auth/external/create",
    "/auth/external/connect",
    "/auth/passkeys",
    "/auth/passkeys/login",
    "/auth/password",
}


@dataclass(frozen=True)
class Account:
    id: int
    name: str
    email: str
    is_email_confirmed: bool
    visit: Visit | None = None
    """When it is who takes care of the platform, looking as this person"""


_asking: dict[str, asyncio.Task[Account]] = {}


async def who_is(authorization: str, language: str = "") -> Account:
    """
    Asked in every request, as a login can end at any moment. Many requests at the same
    time wait for the same answer.
    """
    key = hashlib.sha256(f"{language} {authorization}".encode()).hexdigest()
    task = _asking.get(key)
    if not task:
        task = asyncio.create_task(_identify(authorization, language))
        _asking[key] = task
        task.add_done_callback(lambda _: _asking.pop(key, None))
    return await asyncio.shield(task)


async def _identify(authorization: str, language: str) -> Account:
    response = await _sso("GET", "/user/me", language, authorization)
    if response.status_code in (401, 403):
        replaced = _problem(response).get("type") == "replaced"
        raise NotLoggedIn(code="REPLACED" if replaced else None)
    _expect(response, "/user/me")
    person = response.json()
    return Account(
        id=person["id"],
        name=person["name"],
        email=person["email"],
        is_email_confirmed=person["is_email_confirmed"],
        visit=Visit(**said) if (said := person.get("visit")) else None,
    )


async def log_in(email: str, password: str) -> TokenOut:
    response = await _sso(
        "POST", "/auth/token", data={"username": email, "password": password}
    )
    if response.status_code in (401, 422):
        raise ApiError("Wrong email or password.", code="WRONG_LOGIN", status=401)
    _expect(response, "/auth/token")
    return TokenOut(**response.json())


async def open_visit(code: str) -> TokenOut:
    """The code is of the backoffice, and works once."""
    response = await _sso("POST", "/auth/visit", json={"code": code})
    if response.status_code == 400:
        raise ApiError("This link doesn't work anymore.", code="INVALID_LINK")
    _expect(response, "/auth/visit")
    return TokenOut(**response.json())


async def log_out(authorization: str) -> None:
    response = await _sso("POST", "/auth/logout", authorization=authorization)
    # 401 is one that had already ended
    if response.status_code != 401:
        _expect(response, "/auth/logout")


async def logins(authorization: str) -> list[OpenLogin]:
    """Where the account is open."""
    response = await _sso("GET", "/auth/logins", authorization=authorization)
    _expect(response, "/auth/logins")
    return [OpenLogin(**login) for login in response.json()]


async def end_login(login_id: str, authorization: str) -> None:
    # It becomes a part of an address
    if not login_id.isalnum():
        raise ValueError("That isn't the id of a login")
    path = f"/auth/logins/{login_id}"
    _expect(await _sso("DELETE", path, authorization=authorization), "/auth/logins/id")


async def end_logins(this_too: bool, authorization: str) -> None:
    path, body = "/auth/logins/end", {"this_too": this_too}
    _expect(await _sso("POST", path, authorization=authorization, json=body), path)


async def register(
    name: str, email: str, password: str, language: str, send_email: bool
) -> bool | None:
    """If the email to confirm it went out, or None when there was none to send."""
    response = await _sso(
        "POST",
        "/user/register",
        language,
        json={
            "name": name,
            "email": email,
            "password": password,
            "send_email": send_email,
        },
    )
    if response.status_code in (400, 409):
        raise ApiError("There is an account with this email.", code="EMAIL_IN_USE")
    _refuse_password(response)
    _expect(response, "/user/register")
    return response.json().get("is_email_sent")


async def send_confirmation(authorization: str, language: str) -> None:
    response = await _sso("POST", "/auth/email-confirmation", language, authorization)
    _expect(response, "/auth/email-confirmation")


async def confirm_email(token: str) -> None:
    await _use_link("/auth/email-confirmation/confirm", {"token": token})


async def ask_new_password(email: str, language: str) -> None:
    response = await _sso(
        "POST", "/auth/password-reset", language, json={"email": email}
    )
    _expect(response, "/auth/password-reset")


async def choose_password(token: str, password: str, language: str) -> None:
    body = {"token": token, "password": password}
    await _use_link("/auth/password-reset/confirm", body, language)


async def languages_of(emails: list[str], authorization: str) -> dict[str, str | None]:
    """To write to each person in theirs. Without an answer, in the usual one."""
    try:
        response = await _sso(
            "POST",
            "/user/languages",
            authorization=authorization,
            json={"emails": emails},
        )
        return response.raise_for_status().json()["languages"]
    except (httpx.HTTPError, ApiError, KeyError):
        return {}


async def _use_link(path: str, body: dict[str, str], language: str = "") -> None:
    response = await _sso("POST", path, language, json=body)
    if response.status_code == 400:
        raise ApiError("This link doesn't work anymore.", code="INVALID_LINK")
    _refuse_password(response)
    _expect(response, path)


def _refuse_password(response: httpx.Response) -> None:
    if response.status_code != 422:
        return
    problem = _problem(response)
    message = str(problem.get("msg", ""))
    code = (
        "COMMON_PASSWORD"
        if "too common" in message
        else "BAD_NAME"
        if "Name" in message
        else "BAD_PASSWORD"
        if "Password" in message
        else "WRONG_INPUT"
    )
    raise ApiError("Check the fields.", code=code, status=422)


def _problem(response: httpx.Response) -> dict:
    try:
        detail = response.json()["detail"]
        return detail[0] if isinstance(detail, list) else {"msg": detail}
    except (ValueError, KeyError, IndexError, TypeError):
        return {}


# The rules that an admin chooses in the backoffice, and that ARTA.SSO checks
_REFUSALS = {
    "registration_closed": ("REGISTRATION_CLOSED", "New accounts are closed."),
    "not_invited": ("NOT_INVITED", "New accounts are only for some emails."),
    "accounts_full": ("ACCOUNTS_FULL", "All the accounts are taken."),
    "not_allowed": ("NOT_ALLOWED", "This account can't log in here."),
    "too_many_people": ("TOO_MANY_PEOPLE", "Too many people are logged in."),
}


def explain_refusal(response: httpx.Response) -> None:
    """Says why someone can't have an account here, or can't log in now."""
    known = _REFUSALS.get(str(_problem(response).get("type")))
    if response.status_code == 403 and known:
        code, message = known
        raise ApiError(message, code=code, status=403)


def _expect(response: httpx.Response, path: str) -> None:
    if response.is_success:
        return
    explain_refusal(response)
    if response.status_code == 403 and _problem(response).get("type") == "visit":
        raise Forbidden("Only the user can do this.", code="ONLY_THE_USER")
    if response.status_code == 401:
        raise NotLoggedIn()
    if response.status_code == 429:
        raise TooMany(int(response.headers.get("Retry-After", 60)))
    logger.error(f"ARTA.SSO {path} answered {response.status_code}")
    if _problem(response).get("type") == "email_not_sent":
        raise Unavailable(code="EMAIL_NOT_SENT")
    raise Unavailable(code="SSO_UNAVAILABLE")


async def _sso(
    method: str,
    path: str,
    language: str = "",
    authorization: str = "",
    **body: object,
) -> httpx.Response:
    headers = dict(visitor.get() or {}) if path in WITH_VISITOR else {}
    if language:
        headers["Accept-Language"] = language
    if authorization:
        headers["Authorization"] = authorization
    try:
        return await ask(
            method,
            Config.SSO_URL + path,
            Config.SSO_API_KEY,
            Config.SSO_BYPASS_SECRET,
            headers=headers,
            # It can send an email before answering
            timeout=45,
            **body,
        )
    except httpx.HTTPError as error:
        # Without the original, which has the password
        logger.error(f"ARTA.SSO {path} failed: {type(error).__name__}")
        raise Unavailable(code="SSO_UNAVAILABLE") from None
