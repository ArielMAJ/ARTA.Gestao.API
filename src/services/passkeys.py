"""
Logging in with Face ID, a finger or the code of a device, and confirming who is there
before what would take the account from its owner. ARTA.SSO keeps the keys and checks
what was signed: here only passes what the browser of the person said.
"""

from typing import Any

import httpx

from src.exceptions.errors import ApiError
from src.schemas.accounts import Confirmation, ConfirmationIn, PasskeyOut, TokenOut
from src.services import features, sso
from src.services.sso import _expect, _problem, _refuse_password, _sso

PASSKEYS, LOGIN = "/auth/passkeys", "/auth/passkeys/login"
CONFIRMATION = "/auth/confirmation"

# None of them is a 401, which would mean that the login of the person ended
_PROBLEMS = {
    "passkey": ("PASSKEY_REFUSED", "This doesn't open the account.", 400),
    "connected": ("PASSKEY_KNOWN", "This one is already here.", 409),
    "too_many": ("TOO_MANY_PASSKEYS", "Remove one before adding another.", 409),
    "confirm": ("CONFIRM_FIRST", "Confirm that it is you first.", 403),
    "wrong_code": ("WRONG_CODE", "Wrong code.", 403),
    "code_over": ("CODE_OVER", "This code expired.", 400),
}


async def begin_login() -> dict[str, Any]:
    return await _ask(f"{LOGIN}/options")


async def log_in(signed: dict[str, Any]) -> TokenOut:
    """Only the answer says whose it is, so only then it is known if they have this."""
    login = TokenOut(**await _ask(LOGIN, body=signed))
    authorization = f"Bearer {login.access_token}"
    account = await sso.who_is(authorization)
    if not await features.has(account.email, features.PASSKEYS):
        await sso.log_out(authorization)
        raise ApiError("This is turned off.", code="FEATURE_OFF", status=403)
    return login


async def all_of(authorization: str) -> list[PasskeyOut]:
    response = await _sso("GET", PASSKEYS, authorization=authorization)
    _expect(response, PASSKEYS)
    return [PasskeyOut(**one) for one in response.json()]


async def begin_adding(authorization: str) -> dict[str, Any]:
    return await _ask(f"{PASSKEYS}/options", authorization)


async def add(signed: dict[str, Any], authorization: str) -> PasskeyOut:
    return PasskeyOut(**await _ask(PASSKEYS, authorization, signed))


async def remove(passkey_id: int, authorization: str) -> None:
    # It becomes a part of an address
    one = str(passkey_id)
    if not one.isalnum():
        raise ValueError("That isn't the id of a passkey")
    path = f"{PASSKEYS}/{one}"
    response = await _sso("DELETE", path, authorization=authorization)
    _expect(response, f"{PASSKEYS}/id")


async def confirmation(email: str, authorization: str) -> Confirmation:
    response = await _sso("GET", CONFIRMATION, authorization=authorization)
    _expect(response, CONFIRMATION)
    found = Confirmation(**response.json())
    if await features.has(email, features.EMAILS):
        return found
    ways = [way for way in found.ways if way != "email"]
    return found.model_copy(update={"ways": ways})


async def begin_confirming(authorization: str) -> dict[str, Any]:
    return await _ask(f"{CONFIRMATION}/options", authorization)


async def send_code(authorization: str) -> None:
    await _ask(f"{CONFIRMATION}/code", authorization)


async def confirm(given: ConfirmationIn, authorization: str) -> None:
    if not given.is_one():
        raise ApiError("Send one proof.", code="WRONG_INPUT", status=422)
    body = given.model_dump(exclude_none=True)
    response = await _sso("POST", CONFIRMATION, authorization=authorization, json=body)
    if given.password and response.status_code == 403 and not _type_of(response):
        raise ApiError("Wrong password.", code="WRONG_PASSWORD", status=403)
    _explain(response)
    _expect(response, CONFIRMATION)


async def change_password(password: str, language: str, authorization: str) -> TokenOut:
    path = "/auth/password"
    response = await _sso(
        "POST", path, language, authorization, json={"password": password}
    )
    _explain(response)
    _refuse_password(response)
    _expect(response, path)
    return TokenOut(**response.json())


async def _ask(
    path: str, authorization: str = "", body: dict[str, Any] | None = None
) -> dict[str, Any]:
    response = await _sso("POST", path, authorization=authorization, json=body or {})
    _explain(response)
    if response.status_code == 422:
        # Nothing that a browser says
        raise ApiError("This doesn't open the account.", code="PASSKEY_REFUSED")
    _expect(response, path)
    return response.json() if response.content else {}


def _type_of(response: httpx.Response) -> str:
    return str(_problem(response).get("type") or "")


def _explain(response: httpx.Response) -> None:
    known = None if response.is_success else _PROBLEMS.get(_type_of(response))
    if known:
        code, message, status = known
        raise ApiError(message, code=code, status=status)
