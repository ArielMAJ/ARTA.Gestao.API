from typing import Annotated

from fastapi import APIRouter, Depends, Path, Request

from src.exceptions.errors import ApiError, NotLoggedIn, Unavailable
from src.schemas.accounts import (
    ArtaAnswer,
    ArtaCodeIn,
    ArtaProofIn,
    ArtaTicketIn,
    CodeIn,
    ConnectedLogins,
    EmailIn,
    LoginIn,
    LoginMethods,
    LoginsToEnd,
    NewPasswordIn,
    OpenLogin,
    ProviderIn,
    RegisterIn,
    TokenIn,
    TokenOut,
)
from src.services import arta_login, features, sso, visits
from src.services.access import AnyUser, Authorization, Language, current_user
from src.utils.rate_limits import address_of, consume

router = APIRouter(prefix="/auth", tags=["Login"])

Address = Annotated[str, Depends(address_of)]


async def require_emails(email: str = "") -> None:
    if not await features.has(email, features.EMAILS):
        raise Unavailable(code="EMAILS_UNAVAILABLE")


@router.post("/login")
async def log_in(login: LoginIn, address: Address) -> TokenOut:
    await consume("login-address", address)
    await consume("login", f"{address}:{login.email.lower()}")
    return await sso.log_in(login.email, login.password)


@router.post("/visit")
async def open_visit(given: CodeIn, address: Address) -> TokenOut:
    """Who takes care of the platform opens the app as one of its users."""
    await consume("login-address", address)
    login = await sso.open_visit(given.code)
    account = await sso.who_is(f"Bearer {login.access_token}")
    if not account.visit:
        raise NotLoggedIn()
    await visits.begin(account.id, account.name, account.email, account.visit)
    return login


@router.post("/logout", status_code=204)
async def log_out(authorization: Authorization = "") -> None:
    """The token stops working, wherever there is a copy of it."""
    if authorization.startswith("Bearer "):
        await sso.log_out(authorization)


async def _own_devices(user: AnyUser) -> None:
    await features.require(user.email, features.DEVICES)


OwnDevices = Depends(_own_devices)


@router.get("/logins", dependencies=[OwnDevices])
async def get_logins(authorization: Authorization) -> list[OpenLogin]:
    """Where the account is open."""
    return await sso.logins(authorization)


@router.delete("/logins/{login_id}", status_code=204, dependencies=[OwnDevices])
async def end_login(
    login_id: Annotated[str, Path(pattern=r"^[0-9a-f]{32}$")],
    authorization: Authorization,
) -> None:
    await sso.end_login(login_id, authorization)


@router.post("/logins/end", status_code=204, dependencies=[OwnDevices])
async def end_logins(which: LoginsToEnd, authorization: Authorization) -> None:
    """Every one except the one in use, or this one too."""
    await sso.end_logins(which.this_too, authorization)


@router.post("/register")
async def register(
    new: RegisterIn, address: Address, language: Language, request: Request
) -> TokenOut:
    await consume("register", address)
    send_email = await features.has(new.email, features.EMAILS)
    is_sent = await sso.register(
        new.name, new.email, new.password, language, send_email
    )
    try:
        login = await sso.log_in(new.email, new.password)
    except ApiError as error:
        # Creating it again would only say that there is already one with this email
        raise ApiError(
            "The account was created. Log in to it.",
            code="ACCOUNT_CREATED",
            status=503,
        ) from error
    return login.model_copy(update={"is_email_sent": is_sent})


@router.post("/email-confirmation", status_code=204)
async def send_confirmation(
    user: AnyUser, language: Language, authorization: Authorization
) -> None:
    await require_emails(user.email)
    await consume("emails", user.id)
    await sso.send_confirmation(authorization, language)


@router.post("/email-confirmation/confirm", status_code=204)
async def confirm_email(link: TokenIn, address: Address) -> None:
    await require_emails()
    await consume("links", address)
    await sso.confirm_email(link.token)


@router.post("/password-reset", status_code=204)
async def ask_new_password(
    request: EmailIn, address: Address, language: Language
) -> None:
    """Ends the same way whether or not there is an account with this email."""
    await require_emails()
    await consume("emails", address)
    if await features.has(request.email, features.EMAILS):
        await sso.ask_new_password(request.email, language)


@router.post("/password-reset/confirm", status_code=204)
async def choose_password(
    new: NewPasswordIn, address: Address, language: Language
) -> None:
    await require_emails()
    await consume("links", address)
    await sso.choose_password(new.token, new.password, language)


@router.get("/methods")
async def get_methods() -> LoginMethods:
    found = await arta_login.methods()
    reach = await features.reach(features.PASSKEYS)
    return found.model_copy(update={"passkey": reach})


@router.post("/arta")
async def open_with_arta(
    given: ArtaCodeIn,
    address: Address,
    language: Language,
    request: Request,
    authorization: Authorization = "",
) -> ArtaAnswer:
    """
    Logs in with ARTA, Google, Apple or GitHub, and creates the account of here in the
    first time. With a login, connects the other account to it.
    """
    await consume("login-address", address)
    if authorization:
        await current_user(request, language, authorization)
    answer = await arta_login.open_with(given.code, given.verifier, authorization)
    if answer.missing != "account" or not answer.ticket:
        return answer
    await consume("register", address)
    send_email = await features.has(answer.email or "", features.EMAILS)
    login = await arta_login.create(answer.ticket, send_email)
    return ArtaAnswer(**login.model_dump())


@router.post("/arta/connect")
async def connect_arta(given: ArtaProofIn, address: Address) -> TokenOut:
    """
    With one proof that the account that is here is theirs: its password, the code sent
    to its email, or another login that already opens it.
    """
    await consume("login-address", address)
    return await arta_login.connect(given)


@router.post("/arta/code", status_code=204)
async def send_code(given: ArtaTicketIn, address: Address) -> None:
    await require_emails()
    await consume("emails", address)
    await arta_login.send_code(given.ticket)


@router.get("/arta")
async def get_connected(_: AnyUser, authorization: Authorization) -> ConnectedLogins:
    return await arta_login.connected(authorization)


@router.post("/arta/disconnect", status_code=204)
async def disconnect_arta(
    _: AnyUser, authorization: Authorization, given: ProviderIn | None = None
) -> None:
    """That account doesn't open this one anymore. Without saying which, it is ARTA."""
    await arta_login.disconnect((given or ProviderIn()).provider, authorization)
