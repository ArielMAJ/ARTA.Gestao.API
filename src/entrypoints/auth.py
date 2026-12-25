from typing import Annotated

from fastapi import APIRouter, Depends, Request

from src.exceptions.errors import Unavailable
from src.schemas.accounts import (
    EmailIn,
    LoginIn,
    NewPasswordIn,
    RegisterIn,
    TokenIn,
    TokenOut,
)
from src.services import features, sso
from src.services.access import AnyUser, Authorization, Language
from src.utils.rate_limits import address_of, consume

router = APIRouter(prefix="/auth", tags=["Login"])

Address = Annotated[str, Depends(address_of)]


async def _require_emails(email: str = "") -> None:
    if not await features.has(email, features.EMAILS):
        raise Unavailable(code="EMAILS_UNAVAILABLE")


@router.post("/login")
async def log_in(login: LoginIn, address: Address) -> TokenOut:
    await consume("login-address", address)
    await consume("login", f"{address}:{login.email.lower()}")
    return await sso.log_in(login.email, login.password)


@router.post("/logout", status_code=204)
async def log_out(authorization: Authorization = "") -> None:
    """The token stops working, wherever there is a copy of it."""
    if authorization.startswith("Bearer "):
        await sso.log_out(authorization)


@router.post("/register")
async def register(
    new: RegisterIn, address: Address, language: Language, request: Request
) -> TokenOut:
    await consume("register", address)
    send_email = await features.has(new.email, features.EMAILS)
    await sso.register(new.name, new.email, new.password, language, send_email)
    return await sso.log_in(new.email, new.password)


@router.post("/email-confirmation", status_code=204)
async def send_confirmation(
    user: AnyUser, language: Language, authorization: Authorization
) -> None:
    await _require_emails(user.email)
    await consume("emails", user.id)
    await sso.send_confirmation(authorization, language)


@router.post("/email-confirmation/confirm", status_code=204)
async def confirm_email(link: TokenIn, address: Address) -> None:
    await _require_emails()
    await consume("links", address)
    await sso.confirm_email(link.token)


@router.post("/password-reset", status_code=204)
async def ask_new_password(
    request: EmailIn, address: Address, language: Language
) -> None:
    """Ends the same way whether or not there is an account with this email."""
    await _require_emails()
    await consume("emails", address)
    if await features.has(request.email, features.EMAILS):
        await sso.ask_new_password(request.email, language)


@router.post("/password-reset/confirm", status_code=204)
async def choose_password(
    new: NewPasswordIn, address: Address, language: Language
) -> None:
    await _require_emails()
    await consume("links", address)
    await sso.choose_password(new.token, new.password, language)
