"""
What each company can spend with the AI, which ARTA.Credits keeps. A use is paid before
asking a model, and given back when it didn't work. Without ARTA.Credits in the settings
there is only the limit of each day.
"""

from collections.abc import AsyncIterator, Iterable
from contextlib import asynccontextmanager
from contextvars import ContextVar
from datetime import UTC, datetime
from typing import Any, get_args
from uuid import UUID, uuid4

import httpx
from loguru import logger
from sqlalchemy import select

from src.ai.models import File
from src.ai.sound import seconds_of
from src.config.env import Config
from src.database.engine import system
from src.database.models import Person
from src.exceptions.errors import ApiError, Unavailable
from src.schemas.credits import (
    Action,
    AdminCreditsOut,
    CreditLine,
    CreditRules,
    CreditRulesOut,
    CreditsOut,
    OwnRules,
    PersonShare,
    SpendingIn,
    Support,
    UsageOut,
    UsedByAction,
    UsedByDay,
)
from src.services import limits
from src.services.access import Member
from src.services.arta import ask
from src.utils.rate_limits import consume, give_back

ACTIONS: tuple[Action, ...] = get_args(Action)
CALLS_IN_A_BLOCK = 10
"""Of MCP, for the price of one `mcp`"""
MAX_TRIES = 300
"""
In a day, also the ones that were given back. Otherwise sending what nobody can read
would be free, and we would pay for it.
"""
REFUSALS = {
    "NO_CREDITS": (402, "NO_CREDITS"),
    "OWNER_DAILY_LIMIT": (429, "AI_LIMIT"),
    "PROJECT_DAILY_LIMIT": (429, "AI_BUSY"),
}

_spent: ContextVar[list[float] | None] = ContextVar("spent", default=None)


def is_on() -> bool:
    return bool(Config.CREDITS_URL)


async def action_of(files: list[File], alone: Action) -> Action:
    kinds = {file.mime.split("/")[0] for file in files}
    if "image" in kinds:
        return "photo"
    if "audio" not in kinds:
        return alone
    # The last second isn't counted, as in the clock of who is recording
    is_short = seconds_of(files) < (await limits.current()).short_audio + 1
    return "audio" if is_short else "audio_long"


def spend(cost_usd: float) -> None:
    """What a model cost, inside of `paid`."""
    costs = _spent.get()
    if costs is not None:
        costs.append(cost_usd)


@asynccontextmanager
async def paid(member: Member, action: Action) -> AsyncIterator[None]:
    """For what happens inside. If it fails, it costs nothing."""
    if not is_on():
        await consume("ai", member.company_id, member.ai_daily_limit)
        yield
        return
    await consume("ai", member.company_id, MAX_TRIES)
    reference = uuid4()
    await _charge(member, action, reference)
    costs: list[float] = []
    token = _spent.set(costs)
    try:
        yield
    except BaseException:
        await _refund(member.company_id, reference)
        raise
    finally:
        _spent.reset(token)
    await _write_cost(reference, sum(costs))


async def pay_call(member: Member) -> None:
    """
    A call of an app that is connected by MCP. It uses no model of ours, so it is cheap:
    the first of each block pays for all of it, and the others don't wait for
    ARTA.Credits.
    """
    allowed = (await limits.current()).mcp_daily
    used = await consume("mcp-day", member.company_id, allowed)
    if not is_on() or used % CALLS_IN_A_BLOCK != 1:
        return
    try:
        await _charge(member, "mcp", uuid4())
    except Unavailable:
        # The calls are only data that the person has. They don't stop with it
        return
    except ApiError:
        # So that the next one pays, instead of being the second of this block
        await give_back("mcp-day", member.company_id)
        raise


async def _charge(member: Member, action: Action, reference: UUID) -> None:
    body = {
        "owner": _owner(member.company_id, member.company_creator),
        "action": action,
        "by": str(member.person_id),
    }
    try:
        response = await _credits("POST", f"/uses/{reference}", json=body)
    except httpx.HTTPError as error:
        logger.error(f"ARTA.Credits failed: {type(error).__name__}")
        # It may have been charged
        await _refund(member.company_id, reference)
        raise Unavailable(code="AI_UNAVAILABLE") from None
    if response.is_success:
        return
    detail = _detail(response)
    if detail.get("code") in REFUSALS:
        status, code = REFUSALS[detail["code"]]
        raise ApiError(
            "There aren't enough credits for this.",
            code=code,
            status=status,
            resets_at=detail.get("resets_at"),
            limit=detail.get("limit"),
        )
    logger.error(f"ARTA.Credits answered {response.status_code} to a charge")
    if response.status_code >= 500:
        await _refund(member.company_id, reference)
    raise Unavailable(code="AI_UNAVAILABLE")


async def _refund(company_id: UUID, reference: UUID) -> None:
    """Repeating it is safe, so it insists before giving up."""
    for _ in range(2):
        try:
            response = await _credits(
                "POST", f"/uses/{reference}/refund", json={"owner": str(company_id)}
            )
            response.raise_for_status()
            return
        except httpx.HTTPError as error:
            problem = type(error).__name__
    logger.error(f"Use {reference} was not given back: {problem}")


async def _write_cost(reference: UUID, cost_usd: float) -> None:
    try:
        body = {"cost_usd": round(cost_usd, 6)}
        await _credits("PUT", f"/uses/{reference}/cost", json=body)
    except httpx.HTTPError as error:
        # Only to choose the prices. What the person asked for is ready
        logger.error(f"The cost was not written: {type(error).__name__}")


async def of_company(
    company_id: UUID, person_id: int, by: int | None = None
) -> CreditsOut:
    """The session is of `by`, who is looking."""
    return CreditsOut(**_for_the_app(await _owner_of(company_id, person_id, by)))


async def people(company_id: UUID) -> list[PersonShare]:
    """How much of the allowance each one used, also who already left the company."""
    found = await _manage("GET", f"/owners/{company_id}/people")
    ids = [int(one["person"]) for one in found if one["person"].isdecimal()]
    async with system() as db:
        rows = await db.execute(
            select(Person.id, Person.name).where(Person.id.in_(ids))
        )
        names = {str(id): name for id, name in rows}
    return [
        PersonShare(name=names.get(one["person"], ""), used=one["used"])
        for one in found
    ]


async def change_spending(member: Member, new: SpendingIn) -> None:
    body = {**new.model_dump(), "changed_by": str(member.person_id)}
    await _manage("PUT", f"/owners/{member.company_id}/spending", json=body)


async def history(
    company_id: UUID, limit: int = 30, offset: int = 0
) -> list[CreditLine]:
    lines = await _manage(
        "GET",
        f"/owners/{company_id}/history",
        params={"limit": limit, "offset": offset},
    )
    return [
        CreditLine(
            **{
                **line,
                "amount": line["amount"] - line["allowance"],
                # It is UTC, and doesn't say it
                "created_at": datetime.fromisoformat(line["created_at"]).replace(
                    tzinfo=UTC
                ),
            }
        )
        for line in lines
    ]


async def usage(company_id: UUID, month: str) -> UsageOut:
    lines = await _manage("GET", f"/owners/{company_id}/usage", params={"month": month})
    actions: dict[str, UsedByAction] = {}
    days: dict[str, UsedByDay] = {}
    whole = UsageOut(month=month, by_action=[], by_day=[])
    for line in lines:
        action = actions.setdefault(line["action"], UsedByAction(action=line["action"]))
        day = days.setdefault(line["day"], UsedByDay(day=line["day"]))
        for one in (whole, action, day):
            one.credits += line["credits"]
            one.uses += line["uses"]
    whole.by_action = sorted(actions.values(), key=lambda one: -one.credits)
    whole.by_day = sorted(days.values(), key=lambda one: one.day)
    return whole


async def for_admin(company_id: UUID, person_id: int) -> AdminCreditsOut:
    found = await _owner_of(company_id, person_id)
    return AdminCreditsOut(
        **_for_the_app(found),
        own_rules=OwnRules(**found["own_rules"]),
        history=await history(company_id),
    )


async def left_of(owners: Iterable[tuple[UUID, int]]) -> dict[UUID, int]:
    """For a list, which opens also when ARTA.Credits doesn't answer."""
    body = {"owners": [_owner(*owner) for owner in owners]}
    if not is_on() or not body["owners"]:
        return {}
    try:
        found = await _manage("POST", "/owners/search", json=body)
    except Unavailable:
        return {}
    return {UUID(one["id"]): one["credits"] + one["allowance_left"] for one in found}


async def give(company_id: UUID, amount: int, given_by: int) -> None:
    body = {"amount": amount, "given_by": str(given_by)}
    await _manage("POST", f"/owners/{company_id}/gifts", json=body)


async def change_company(company_id: UUID, new: OwnRules, changed_by: int) -> None:
    body = {**new.model_dump(), "changed_by": str(changed_by)}
    if "session_allowance" not in new.model_fields_set:
        del body["session_allowance"]
    await _manage("PUT", f"/owners/{company_id}/rules", json=body)


async def rules() -> CreditRulesOut:
    return _rules(await _manage("GET", "/rules"))


async def change_rules(new: CreditRules, changed_by: int) -> CreditRulesOut:
    body = {**new.model_dump(), "changed_by": str(changed_by)}
    if not new.metered:
        # ARTA.Credits keeps the one that it has
        del body["metered"]
    if "session_allowance" not in new.model_fields_set:
        del body["session_allowance"]
    return _rules(await _manage("PUT", "/rules", json=body))


def _rules(found: dict[str, Any]) -> CreditRulesOut:
    values = {key: found.get(key) for key in CreditRules.model_fields}
    values["prices"] = _prices(found["prices"])
    return CreditRulesOut(rules=CreditRules(**values), used_today=found["used_today"])


def _prices(prices: dict[str, int]) -> dict[str, int]:
    """Of everything, as what has no price costs one."""
    return {action: prices.get(action, 1) for action in ACTIONS}


def _for_the_app(found: dict[str, Any]) -> dict[str, Any]:
    return {
        **{key: found[key] for key in CreditsOut.model_fields if key in found},
        "prices": _prices(found["prices"]),
        "support": Support(
            name=Config.OWNER_CONTACT,
            email=Config.OWNER_EMAIL,
            link=Config.SUPPORT_URL,
        ),
    }


def _owner(company_id: UUID, person_id: int) -> dict[str, str]:
    # Who creates many companies gets the first credits only once
    return {"id": str(company_id), "person": str(person_id)}


async def _owner_of(
    company_id: UUID, person_id: int, by: int | None = None
) -> dict[str, Any]:
    params = {"person": str(person_id), "by": str(by or person_id)}
    return await _manage("GET", f"/owners/{company_id}", params=params)


async def _credits(method: str, path: str, **body: object) -> httpx.Response:
    return await ask(
        method,
        Config.CREDITS_URL + path,
        Config.CREDITS_API_KEY,
        Config.CREDITS_BYPASS_SECRET,
        timeout=10,
        **body,
    )


async def _manage(method: str, path: str, **body: object) -> Any:
    """For who is looking at the credits, and has to know when it isn't working."""
    if not is_on():
        raise Unavailable(code="CREDITS_UNAVAILABLE")
    try:
        response = await _credits(method, path, **body)
    except httpx.HTTPError as error:
        logger.error(f"ARTA.Credits failed: {type(error).__name__}")
        raise Unavailable(code="CREDITS_UNAVAILABLE") from None
    if response.status_code == 409:
        raise ApiError("There aren't that many.", code="CREDITS_BELOW_ZERO", status=409)
    if response.status_code == 422:
        raise ApiError("Check the fields.", code="WRONG_INPUT", status=422)
    if not response.is_success:
        logger.error(f"ARTA.Credits answered {response.status_code} to {method}")
        raise Unavailable(code="CREDITS_UNAVAILABLE")
    return response.json() if response.content else None


def _detail(response: httpx.Response) -> dict[str, Any]:
    try:
        detail = response.json()["detail"]
    except (ValueError, KeyError, TypeError):
        return {}
    return detail if isinstance(detail, dict) else {}
