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
from src.database.models import Company, Event, Membership, Person, PlatformVisit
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
    is_admin: bool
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

    @property
    def can_write(self) -> bool:
        return self.role is not Role.PLATFORM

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
        is_admin=not account.visit and str(account.id) in Config.ADMIN_USER_IDS,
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


async def admin_user(user: CurrentUser) -> User:
    if not user.is_admin:
        # The same as for an address that doesn't exist
        raise NotFound()
    return user


Admin = Annotated[User, Depends(admin_user)]


async def backoffice(
    request: Request,
    language: Language,
    authorization: Authorization = "",
    key: Annotated[str, Header(alias="API-KEY", max_length=200)] = "",
    by: Annotated[str, Header(alias="X-BY", pattern=r"^[A-Za-z0-9:-]{0,60}$")] = "",
) -> str:
    """Who is changing something. ARTA.Backoffice.API has a key that no app has."""
    if not key:
        user = await current_user(request, language, authorization)
        return f"person:{(await admin_user(await confirmed_user(user))).id}"
    given = hashlib.sha256(key.encode()).hexdigest()
    # Always all of them, so the time it takes says nothing
    if not any([compare_digest(given, one) for one in Config.ADMIN_KEYS_SHA256]):
        await consume("wrong-key", address_of(request))
        raise NotFound()
    return by


Office = Annotated[str, Depends(backoffice)]


async def current_member(
    user: CurrentUser, company_id: UUID, request: Request
) -> Member:
    member = await member_of(
        company_id, user.id, visitor=user if user.is_admin else None
    )
    if not member.can_write and request.method != "GET":
        raise Forbidden()
    return member


async def member_of(
    company_id: UUID, person_id: int, visitor: User | None = None
) -> Member:
    """`visitor` takes care of the platform, and can look at the company of others."""
    async with system() as db:
        company = await db.get(Company, company_id)
        membership = await db.get(Membership, (company_id, person_id))
        person = await db.get(Person, person_id)
        if not company or company.deleted_at or not person:
            raise NotFound()
        if not (membership or visitor):
            raise NotFound()
        if not membership:
            await db.execute(
                insert(PlatformVisit)
                .values(
                    company_id=company_id, person_id=person_id, day=func.current_date()
                )
                .on_conflict_do_nothing()
            )
    if company.suspended_at and membership:
        raise ApiError(
            "This company is suspended.", code="COMPANY_SUSPENDED", status=403
        )
    return Member(
        person_id=person.id,
        name=person.name,
        email=person.email,
        company_id=company.id,
        company_name=company.name,
        role=Role(membership.role) if membership else Role.PLATFORM,
        company_creator=company.created_by,
        currency=company.currency,
        ai_daily_limit=company.ai_daily_limit,
    )


CurrentMember = Annotated[Member, Depends(current_member)]


async def full_member(member: CurrentMember) -> Member:
    if not member.role.sees_everything:
        raise Forbidden()
    return member


FullMember = Annotated[Member, Depends(full_member)]


async def company_admin(member: CurrentMember) -> Member:
    """The settings are only for them. Who takes care of the platform can look."""
    if member.role not in (Role.ADMIN, Role.PLATFORM):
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
