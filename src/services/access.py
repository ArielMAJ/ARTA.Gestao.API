"""Who is asking, and what they can do. Every request goes through here."""

import hashlib
import time
from dataclasses import dataclass
from secrets import compare_digest
from typing import Annotated
from uuid import UUID

from fastapi import Depends, Header, Request
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.sql import func

from src.config.env import Config
from src.database.engine import system
from src.database.models import Company, Event, Membership, Person
from src.exceptions.errors import ApiError, Forbidden, NotFound, NotLoggedIn
from src.schemas.visits import Visit
from src.services import features, sso, visits
from src.utils.enums import Role
from src.utils.rate_limits import address_of, consume

SUPPORTED = ("en", "pt-BR", "es")


def language_of(accept_language: Annotated[str, Header()] = "") -> str:
    """Only the ones that exist, as it goes to other services."""
    wanted = accept_language.split(",")[0].split(";")[0].strip().lower()
    for language in SUPPORTED:
        if wanted[:2] == language[:2].lower():
            return language
    return ""


Language = Annotated[str, Depends(language_of)]
Authorization = Annotated[str, Header(max_length=4000)]


@dataclass(frozen=True)
class User:
    id: int
    name: str
    email: str
    must_confirm_email: bool
    """Until then nothing opens, while the emails are on"""
    visit: Visit | None = None


@dataclass(frozen=True)
class Member:
    """Someone inside one company."""

    person_id: int
    name: str
    email: str
    company_id: UUID
    company_name: str
    role: Role
    company_creator: int
    """Who created the company"""
    currency: str = "BRL"
    ai_daily_limit: int | None = None
    needs_plan: bool = False
    """It isn't the free company of who created it"""

    def require_everything(self) -> None:
        """To change what is of the whole company"""
        if self.role not in (Role.ADMIN, Role.MANAGER):
            raise Forbidden()


async def current_user(
    request: Request, language: Language, authorization: Authorization = ""
) -> User:
    if not authorization.startswith("Bearer "):
        raise NotLoggedIn()
    account = await sso.who_is(authorization, language)
    visits.is_visit.set(bool(account.visit))
    if account.visit:
        await consume("account", f"visit {account.id}")
        visits.require(account.visit, request.method, _route_of(request))
    else:
        await consume("account", account.id)
        await _remember(account, authorization)
    confirmed = account.is_email_confirmed or not await features.has(
        account.email, features.EMAILS
    )
    return User(
        id=account.id,
        name=account.name,
        email=account.email,
        must_confirm_email=not confirmed,
        visit=account.visit,
    )


def _route_of(request: Request) -> str:
    """As it was written, with the names of its parts."""
    return getattr(request.scope.get("route"), "path", "?")


AnyUser = Annotated[User, Depends(current_user)]


async def confirmed_user(user: AnyUser) -> User:
    if user.must_confirm_email:
        raise ApiError(
            "Confirm your email. Open the link we sent you.",
            code="EMAIL_NOT_CONFIRMED",
            status=403,
        )
    return user


CurrentUser = Annotated[User, Depends(confirmed_user)]


async def backoffice(
    request: Request,
    key: Annotated[str, Header(alias="API-KEY", max_length=200)] = "",
    by: Annotated[str, Header(alias="X-BY", pattern=r"^[A-Za-z0-9:-]{0,60}$")] = "",
) -> str:
    """Who is changing something. Only ARTA.Backoffice.API has a key, and no login opens
    this. For the others, it is the same as an address that doesn't exist."""
    if not key:
        raise NotFound()
    given = hashlib.sha256(key.encode()).hexdigest()
    # Always all of them, so the time it takes says nothing
    if not any([compare_digest(given, one) for one in Config.ADMIN_KEYS_SHA256]):
        await consume("wrong-key", address_of(request))
        raise NotFound()
    return by


Office = Annotated[str, Depends(backoffice)]


_COMPANY = "/companies/{company_id}"
WITHOUT_PLAN = {
    f"POST {_COMPANY}/plan/coupon",
    f"POST {_COMPANY}/plan/checkout",
    f"POST {_COMPANY}/plan/portal",
    f"POST {_COMPANY}/discard",
    f"POST {_COMPANY}/delete",
    f"DELETE {_COMPANY}/team/{{person_id}}",
    f"DELETE {_COMPANY}/invitations/{{invitation_id}}",
    f"DELETE {_COMPANY}/connections/{{connection_id}}",
    f"DELETE {_COMPANY}/chats/{{chat_id}}",
    f"PUT {_COMPANY}/support/tickets/{{ticket_id}}/replies/{{message_id}}",
    f"POST {_COMPANY}/support/tickets/{{ticket_id}}/close",
}
"""What still changes in a company that isn't free, while it has no plan. Written one by
one: what is new stays closed until someone thinks about it"""


async def current_member(
    request: Request, user: CurrentUser, company_id: UUID
) -> Member:
    member = await member_of(company_id, user.id)
    what = f"{request.method} {_route_of(request)}"
    is_change = request.method not in ("GET", "HEAD")
    if member.needs_plan and is_change and what not in WITHOUT_PLAN:
        # It needs what is in this file
        from src.services.plans import require_open

        await require_open(member)
    return member


async def member_of(company_id: UUID, person_id: int) -> Member:
    async with system() as db:
        company = await db.get(Company, company_id)
        membership = await db.get(Membership, (company_id, person_id))
        person = await db.get(Person, person_id)
        if not company or company.deleted_at or not person or not membership:
            raise NotFound()
    if company.suspended_at:
        raise ApiError(
            "This company is suspended.", code="COMPANY_SUSPENDED", status=403
        )
    return Member(
        person_id=person.id,
        name=person.name,
        email=person.email,
        company_id=company.id,
        company_name=company.name,
        role=Role(membership.role),
        company_creator=company.created_by,
        currency=company.currency,
        ai_daily_limit=company.ai_daily_limit,
        needs_plan=company.needs_plan,
    )


CurrentMember = Annotated[Member, Depends(current_member)]


async def full_member(member: CurrentMember) -> Member:
    if not member.role.sees_everything:
        raise Forbidden()
    return member


FullMember = Annotated[Member, Depends(full_member)]


async def company_admin(member: CurrentMember) -> Member:
    """The settings are only for them."""
    if member.role is not Role.ADMIN:
        raise Forbidden()
    return member


CompanyAdmin = Annotated[Member, Depends(company_admin)]


async def count_change(user: CurrentUser) -> None:
    await consume("change", user.id)


REMEMBER_FOR = 60
_seen: dict[tuple[int, str, str, str], float] = {}


async def _remember(account: sso.Account, authorization: str) -> None:
    """The name and the email as they are now, without writing them in every request.
    Also when it is a new login, for the history of the companies of this person."""
    login = hashlib.sha256(authorization.encode()).hexdigest()
    key = (account.id, account.name, account.email, login)
    if _seen.get(key, 0) > time.monotonic():
        return
    values = {
        "name": account.name,
        "email": account.email,
        "seen_at": func.now(),
        "login": login,
    }
    async with system() as db:
        # Locked, so that two requests of the same login don't count as two
        before = await db.scalar(
            select(Person.login).where(Person.id == account.id).with_for_update()
        )
        await db.execute(
            insert(Person)
            .values(id=account.id, **values)
            .on_conflict_do_update(index_elements=[Person.id], set_=values)
        )
        if before and before != login:
            companies = await db.scalars(
                select(Membership.company_id).where(Membership.person_id == account.id)
            )
            db.add_all(
                Event(
                    company_id=company_id,
                    person_id=account.id,
                    module="logins",
                    action="logged_in",
                )
                for company_id in companies
            )
    if len(_seen) >= 1000:
        _seen.clear()
    _seen[key] = time.monotonic() + REMEMBER_FOR
