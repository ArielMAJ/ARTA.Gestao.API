"""
What the plan of each company allows. ARTA.Billing knows the plans and the payments, and
here is what each limit means. It only counts with the flag `plans`.

The last answer is kept in the database: if ARTA.Billing doesn't answer, the limits go
on as they were, and who is working isn't stopped by it.
"""

import re
import time
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import httpx
from loguru import logger
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from src.config.env import Config
from src.database.engine import system
from src.database.models import (
    Company,
    CompanyPlan,
    Connection,
    Expense,
    Form,
    Invitation,
    Membership,
    Partner,
    Service,
)
from src.exceptions.errors import ApiError, NotFound, Unavailable
from src.schemas.accounts import CompanyIn
from src.schemas.plans import (
    CheckoutIn,
    Chosen,
    CouponIn,
    Discount,
    FromBrowser,
    GoTo,
    LimitName,
    MyPlan,
    PackIn,
    PaymentOut,
    PlansOut,
    PlanState,
    Use,
)
from src.services import features
from src.services.access import Member, User
from src.services.arta import ask
from src.utils.enums import Role
from src.utils.visitors import country, looks_of

REMEMBER_FOR = 30
ASK_AGAIN_AFTER = timedelta(minutes=5)
KEEP_AFTER_LOWER = timedelta(days=14)
"""The same as in `forget_old_events`, in the database"""
MAX_REMEMBERED = 1000
COUNTED: tuple[LimitName, ...] = (
    "people",
    "forms",
    "payers",
    "records",
    "connections",
)
REFUSALS = {
    "ALREADY_HAS_PLAN": 409,
    "BILLING_OFF": 403,
    "COUPON_REFUSED": 422,
    "NEEDS_PLAN": 403,
    "NOT_A_TRIAL": 409,
    "PAYMENT_REFUSED": 402,
    "TRIAL_USED": 409,
}
"""What ARTA.Billing says that the person has to know"""

_known: dict[UUID, tuple[float, CompanyPlan | None]] = {}


async def is_on(email: str) -> bool:
    return bool(Config.BILLING_URL) and await features.has(email, features.PLANS)


# The limits


async def limit(member: Member, name: str) -> int | None:
    """How much the plan allows. None when there is no limit of a plan to respect."""
    return await limit_of(member.company_id, member.email, name)


async def limit_of(company_id: UUID, email: str, name: str) -> int | None:
    kept = await _kept(company_id, email)
    return kept.limits.get(name) if kept else None


async def free_limit(name: str) -> int | None:
    """Of who is just beginning. None when it isn't known now."""
    try:
        found = await offered()
    except (Unavailable, ApiError):
        return None
    free = next((plan for plan in found.plans if not plan.prices), None)
    return free.limits.get(name) if free else None


async def known_plan(member: Member) -> CompanyPlan | None:
    """The one of the last answer. None when there are no plans to respect."""
    return await _kept(member.company_id, member.email)


async def state_of(company_id: UUID, needs_plan: bool, email: str) -> PlanState:
    """Of a company that isn't free: if it can be used, or is only to look."""
    if not needs_plan or not await is_on(email):
        return "open"
    kept = await _kept(company_id, email)
    if not (kept and kept.is_paid):
        # It may have just been paid, and another server knows it
        async with system() as db:
            kept = await db.get(CompanyPlan, company_id) or kept
        if kept and kept.is_paid:
            _remember(company_id, kept)
    if kept and kept.is_paid:
        return "open"
    return "ended" if kept and kept.began_at else "unpaid"


async def require_open(member: Member) -> None:
    match await state_of(member.company_id, member.needs_plan, member.email):
        case "ended":
            raise ApiError("The plan ended.", code="PLAN_ENDED", status=403)
        case "unpaid":
            raise _needs_plan()


def _needs_plan() -> ApiError:
    return ApiError("This company needs a plan.", code="COMPANY_NEEDS_PLAN", status=403)


async def first_forms(needs_plan: bool, accepts: bool) -> int | None:
    """How many forms a new company begins with. One that isn't free only begins if the
    person accepted it, and if a plan can be bought now."""
    if not needs_plan:
        return await free_limit("forms")
    if not accepts:
        raise _needs_plan()
    found = await offered()
    if found.mode in ("off", "subscribers"):
        raise ApiError("Plans are closed.", code="BILLING_OFF", status=403)
    # The plan is only chosen after this
    return min((p.limits.get("forms", 1) for p in found.plans if p.prices), default=1)


async def history_days(member: Member) -> int | None:
    kept = await _kept(member.company_id, member.email)
    if not kept or kept.history_days is None:
        return None
    if kept.lowered_at and kept.lowered_at > datetime.now(UTC) - KEEP_AFTER_LOWER:
        return kept.before_days
    return kept.history_days


async def _kept(company_id: UUID, email: str) -> CompanyPlan | None:
    if not await is_on(email):
        return None
    until, known = _known.get(company_id, (0.0, None))
    if until > time.monotonic():
        return known
    async with system() as db:
        known = await db.get(CompanyPlan, company_id)
    if not known or known.checked_at < datetime.now(UTC) - ASK_AGAIN_AFTER:
        try:
            await _ask_plan(company_id)
            return _known[company_id][1]
        except (Unavailable, ApiError):
            # Without any answer until today, nobody is stopped
            logger.error("The limits are the ones of the last answer")
    _remember(company_id, known)
    return known


def _remember(company_id: UUID, kept: CompanyPlan | None) -> None:
    if len(_known) >= MAX_REMEMBERED:
        _known.clear()
    _known[company_id] = (time.monotonic() + REMEMBER_FOR, kept)


async def _keep(company_id: UUID, plan: MyPlan) -> None:
    now = datetime.now(UTC)
    days = plan.plan.limits.get("history_days")
    async with system() as db:
        one = await db.get(CompanyPlan, company_id, with_for_update=True)
        if not one:
            one = CompanyPlan(company_id=company_id, history_days=days)
            db.add(one)
        if one.history_days != days:
            fewer = one.history_days is None or (
                days is not None and days < one.history_days
            )
            if not fewer:
                one.before_days = one.lowered_at = None
            elif one.history_days is not None:
                one.before_days, one.lowered_at = one.history_days, now
            one.history_days = days
        one.plan, one.limits = plan.plan.id, plan.plan.limits
        one.checked_at = now
        one.is_paid = plan.status != "free"
        if one.is_paid and not one.began_at:
            one.began_at = now
    _remember(company_id, one)


def _over(name: LimitName, allowed: int) -> ApiError:
    return ApiError(
        "The plan of the company doesn't allow more of this.",
        code="PLAN_LIMIT",
        status=403,
        limit=name,
        allowed=allowed,
    )


async def make_room(
    db: AsyncSession,
    company_id: UUID,
    name: LimitName,
    allowed: int | None,
    **more: Any,
) -> None:
    """Call before adding one, in the same transaction. What was there before stays."""
    if allowed is None:
        return
    # One at a time, or two people at once would both be the last one
    await db.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:name, 0))"),
        {"name": f"plan:{company_id}:{name}"},
    )
    if await _count(db, company_id, name, **more) >= allowed:
        raise _over(name, allowed)


async def require_connections(member: Member) -> None:
    """The ones that already exist stop with the plan that had them."""
    if await limit(member, "connections") == 0:
        raise _over("connections", 0)


async def _count(
    db: AsyncSession,
    company_id: UUID,
    name: LimitName,
    *,
    email: str = "",
    with_invited: bool = True,
) -> int:
    match name:
        case "people":
            waiting = select(func.count()).where(
                Invitation.company_id == company_id,
                Invitation.expires_at > func.now(),
                # Inviting again isn't one more
                Invitation.email != email,
            )
            which = select(func.count()).where(Membership.company_id == company_id)
            inside = await db.scalar(which) or 0
            if not with_invited:
                return inside
            return inside + (await db.scalar(waiting) or 0)
        case "forms":
            which = select(func.count()).where(
                Form.company_id == company_id, ~Form.archived
            )
        case "payers":
            which = select(func.count()).where(
                Partner.company_id == company_id, Partner.archived_at.is_(None)
            )
        case "connections":
            which = select(func.count()).where(Connection.company_id == company_id)
        case "records":
            zone = "America/Sao_Paulo"
            month = func.date_trunc("month", func.now(), zone)
            total = 0
            for kind in (Service, Expense):
                total += (
                    await db.scalar(
                        select(func.count()).where(
                            kind.company_id == company_id,
                            kind.deleted_at.is_(None),
                            kind.created_at >= month,
                        )
                    )
                    or 0
                )
            return total
    return await db.scalar(which) or 0


# The plans and the payments


async def offered(company_id: UUID | None = None) -> PlansOut:
    """In the currency of the plan of the company, or of where the person is."""
    params = {"owner": str(company_id)} if company_id else {}
    return PlansOut(**await _billing("GET", "/plans", params=_here(params)))


def _here(params: dict[str, str] | None = None) -> dict[str, str]:
    where = country.get()
    return {**(params or {}), **({"country": where} if where else {})}


async def of_company(member: Member) -> MyPlan:
    return await _describe(member, await _ask_plan(member.company_id))


async def _ask_plan(company_id: UUID) -> MyPlan:
    found = MyPlan(**await _billing("GET", f"/owners/{company_id}", params=_here()))
    await _keep(company_id, found)
    return found


async def _describe(member: Member, found: MyPlan) -> MyPlan:
    async with system() as db:
        found.uses = {
            name: Use(
                used=await _count(db, member.company_id, name),
                allowed=found.plan.limits[name],
            )
            for name in COUNTED
            if name in found.plan.limits
        }
    if member.needs_plan:
        found.trial_days, found.refused_trial = 0, None
    if member.role is not Role.ADMIN:
        found = found.model_copy(
            update={
                "price": None,
                "discount": None,
                "code": "",
                "invited": [],
                "refused_trial": None,
            }
        )
    return found


def _document(company: Company) -> str | None:
    """The same however it was written. Only to know who already had a trial."""
    plain = re.sub(r"[^A-Z0-9]", "", company.tax_id.upper())
    return plain if 5 <= len(plain) <= 20 else None


async def register(company: Company, user: User, new: CompanyIn) -> None:
    """Who it is, and who invited it. Without an answer the company exists anyway."""
    body = {
        "person": str(user.id),
        "document": _document(company),
        "email": user.email,
        "code": new.invite_code,
        **_from(new),
    }
    try:
        found = MyPlan(**await _billing("PUT", f"/owners/{company.id}", body))
        await _keep(company.id, found)
    except (Unavailable, ApiError):
        logger.error("A company was not registered in ARTA.Billing")


async def checkout(member: Member, new: CheckoutIn) -> GoTo:
    async with system() as db:
        company = await db.get_one(Company, member.company_id)
    state = await state_of(member.company_id, member.needs_plan, member.email)
    paid = "new" if state == "unpaid" else "yes"
    body = {
        **new.model_dump(exclude={"browser", "screen"}),
        **_buyer(member),
        **_from(new),
        "person": str(member.company_creator),
        "document": _document(company),
        "done_url": f"{Config.APP_URL}/plan?paid={paid}",
        "back_url": f"{Config.APP_URL}/plans",
        # For the email that says what was agreed, when it begins with a trial
        "app": "ARTA Gestão",
        "plan_url": f"{Config.APP_URL}/plan",
        # Only the free company of each person can try one
        **({"pays_now": True, "trial": False} if member.needs_plan else {}),
    }
    return GoTo(**await _billing("POST", f"/owners/{member.company_id}/checkout", body))


async def close_checkout(company_id: UUID) -> None:
    """Nobody can pay any more for what is about to be deleted."""
    await _billing("POST", f"/owners/{company_id}/checkout/close")


async def buy(member: Member, new: PackIn) -> GoTo:
    body = {
        **new.model_dump(),
        **_buyer(member),
        "done_url": f"{Config.APP_URL}/usage?paid=yes",
        "back_url": f"{Config.APP_URL}/credits",
        **_here(),
    }
    return GoTo(**await _billing("POST", f"/owners/{member.company_id}/credits", body))


def _from(new: FromBrowser) -> dict[str, str | None]:
    """Where it comes from: the price, and if it already had a trial, depend on it."""
    return {"browser": new.browser, "looks": looks_of(new.screen), **_here()}


def _buyer(member: Member) -> dict[str, str]:
    return {
        "email": member.email,
        "name": member.company_name,
    }


async def portal(member: Member) -> GoTo:
    body = {"back_url": f"{Config.APP_URL}/plan"}
    return GoTo(**await _billing("POST", f"/owners/{member.company_id}/portal", body))


async def check_coupon(member: Member, new: CouponIn) -> Discount:
    path = f"/owners/{member.company_id}/coupon"
    return Discount(**await _billing("POST", path, new.model_dump()))


async def change(member: Member, what: str, new: Chosen | None = None) -> MyPlan:
    """`what` is change, cancel, resume or start"""
    path = f"/owners/{member.company_id}/{what}"
    found = MyPlan(**await _billing("POST", path, new.model_dump() if new else None))
    await _keep(member.company_id, found)
    return await _describe(member, found)


async def payments(member: Member) -> list[PaymentOut]:
    found = await _billing("GET", f"/owners/{member.company_id}/payments")
    return [PaymentOut(**one) for one in found]


async def _billing(
    method: str,
    path: str,
    body: dict[str, Any] | None = None,
    params: dict[str, str] | None = None,
) -> Any:
    if not Config.BILLING_URL:
        raise Unavailable(code="PLANS_UNAVAILABLE")
    try:
        response = await ask(
            method,
            Config.BILLING_URL + path,
            Config.BILLING_API_KEY,
            Config.BILLING_BYPASS_SECRET,
            timeout=25 if method == "POST" else 8,
            **({"json": body} if body is not None else {}),
            **({"params": params} if params else {}),
        )
    except httpx.HTTPError as error:
        logger.error(f"ARTA.Billing failed: {type(error).__name__}")
        raise Unavailable(code="PLANS_UNAVAILABLE") from None
    if response.is_success:
        return response.json() if response.content else None
    code = _code(response)
    if code in REFUSALS:
        raise ApiError("This is not possible now.", code=code, status=REFUSALS[code])
    if response.status_code == 404:
        raise NotFound()
    if response.status_code == 429:
        raise ApiError("Too many requests.", code="TOO_MANY_REQUESTS", status=429)
    logger.error(f"ARTA.Billing answered {response.status_code} to {method}")
    raise Unavailable(code="PLANS_UNAVAILABLE")


def _code(response: httpx.Response) -> str:
    try:
        return response.json()["error"]["code"]
    except (ValueError, KeyError, TypeError):
        return ""
