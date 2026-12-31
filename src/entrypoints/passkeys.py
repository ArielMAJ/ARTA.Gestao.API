"""Face ID, a finger or the code of a device, and confirming who is there."""

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Path

from src.entrypoints.auth import Address, require_emails
from src.schemas.accounts import (
    ChangedPasswordIn,
    Confirmation,
    ConfirmationIn,
    PasskeyIn,
    PasskeyOut,
    TokenOut,
)
from src.services import features, passkeys
from src.services.access import AnyUser, Authorization, Language
from src.utils.rate_limits import consume

router = APIRouter(prefix="/auth", tags=["Login with a face or a finger"])


async def _when_on(user: AnyUser) -> None:
    await features.require(user.email, features.PASSKEYS)


WhenOn = Depends(_when_on)


@router.post("/passkeys/login/options")
async def begin_login(address: Address) -> dict[str, Any]:
    """What the device has to sign. It is the same for everyone who opens the page."""
    await features.require("", features.PASSKEYS)
    await consume("passkey", address)
    return await passkeys.begin_login()


@router.post("/passkeys/login")
async def log_in(given: PasskeyIn, address: Address) -> TokenOut:
    await features.require("", features.PASSKEYS)
    await consume("login-address", address)
    return await passkeys.log_in(given.passkey)


@router.get("/passkeys", dependencies=[WhenOn])
async def get_passkeys(authorization: Authorization) -> list[PasskeyOut]:
    return await passkeys.all_of(authorization)


@router.post("/passkeys/options", dependencies=[WhenOn])
async def begin_adding(authorization: Authorization) -> dict[str, Any]:
    return await passkeys.begin_adding(authorization)


@router.post("/passkeys", status_code=201, dependencies=[WhenOn])
async def add_passkey(given: PasskeyIn, authorization: Authorization) -> PasskeyOut:
    return await passkeys.add(given.passkey, authorization)


@router.delete("/passkeys/{passkey_id}", status_code=204, dependencies=[WhenOn])
async def remove_passkey(
    passkey_id: Annotated[int, Path(gt=0, lt=2**31)], authorization: Authorization
) -> None:
    await passkeys.remove(passkey_id, authorization)


@router.get("/confirmation", dependencies=[WhenOn])
async def get_confirmation(user: AnyUser, authorization: Authorization) -> Confirmation:
    """Before what would take the account from its owner."""
    return await passkeys.confirmation(user.email, authorization)


@router.post("/confirmation/options", dependencies=[WhenOn])
async def begin_confirming(authorization: Authorization) -> dict[str, Any]:
    return await passkeys.begin_confirming(authorization)


@router.post("/confirmation/code", status_code=204, dependencies=[WhenOn])
async def send_code(user: AnyUser, authorization: Authorization) -> None:
    await require_emails(user.email)
    await consume("emails", user.id)
    await passkeys.send_code(authorization)


@router.post("/confirmation", status_code=204, dependencies=[WhenOn])
async def confirm(given: ConfirmationIn, authorization: Authorization) -> None:
    await passkeys.confirm(given, authorization)


@router.post("/password", dependencies=[WhenOn])
async def change_password(
    given: ChangedPasswordIn, language: Language, authorization: Authorization
) -> TokenOut:
    """Without a link by email. Ends every login, and gives a new one to who is here."""
    return await passkeys.change_password(given.password, language, authorization)
