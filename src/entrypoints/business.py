import asyncio
from datetime import date
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, Depends, Query
from fastapi.responses import StreamingResponse

from src.database.engine import system
from src.database.models import Person
from src.schemas.business import (
    ExpenseIn,
    ExpenseOut,
    ExpensePage,
    Overview,
    PartnerIn,
    PartnerOut,
    PriceIn,
    PriceOut,
    ServiceDetails,
    ServiceIn,
    ServicePage,
    SharesIn,
    StatusIn,
)
from src.services import business, features, notifications, sso
from src.services.access import (
    Authorization,
    CurrentMember,
    FullMember,
    Member,
    count_change,
)
from src.utils.enums import ServiceStatus
from src.utils.pages import After, Limit, Offset

router = APIRouter(prefix="/companies/{company_id}", tags=["Business"])
changes = [Depends(count_change)]

Search = Annotated[str, Query(max_length=100, pattern=r"^[^\x00]*$")]
Month = Annotated[str, Query(pattern=r"^20\d\d-(0[1-9]|1[0-2])$")]


@router.get("/overview")
async def overview(member: CurrentMember, month: Month) -> Overview:
    return await business.overview(member, date.fromisoformat(f"{month}-01"))


@router.get("/partners")
async def partners(member: CurrentMember) -> list[PartnerOut]:
    return await business.partners(member)


@router.post("/partners", status_code=201, dependencies=changes)
async def create_partner(member: FullMember, new: PartnerIn) -> PartnerOut:
    return await business.save_partner(member, new)


@router.put("/partners/{partner_id}", dependencies=changes)
async def change_partner(
    member: FullMember, partner_id: UUID, new: PartnerIn
) -> PartnerOut:
    return await business.save_partner(member, new, partner_id)


@router.post("/partners/{partner_id}/archive", status_code=204, dependencies=changes)
async def archive(member: FullMember, partner_id: UUID, archived: bool = True) -> None:
    await business.archive_partner(member, partner_id, archived)


@router.post("/price")
async def price(member: CurrentMember, values: PriceIn) -> PriceOut:
    """How much it would cost, without saving anything."""
    return PriceOut.model_validate(await business.quote(member, values))


@router.get("/services")
async def services(
    member: CurrentMember,
    offset: Offset = 0,
    after: After = "",
    limit: Limit = business.PAGE,
    start: date | None = None,
    end: date | None = None,
    status: ServiceStatus | None = None,
    partner_id: UUID | None = None,
    form_id: UUID | None = None,
    search: Search = "",
) -> ServicePage:
    return await business.services(
        member,
        offset,
        after=after,
        limit=limit,
        start=start,
        end=end,
        status=status,
        partner_id=partner_id,
        form_id=form_id,
        search=search.strip(),
    )


@router.post("/services", status_code=201, dependencies=changes)
async def create_service(member: CurrentMember, new: ServiceIn) -> ServiceDetails:
    return await business.create_service(member, new)


@router.post("/services/mark-all", dependencies=changes)
async def mark_all(
    member: FullMember,
    before: ServiceStatus,
    after: ServiceStatus,
    partner_id: UUID | None = None,
) -> dict[str, int]:
    return {"changed": await business.mark_all(member, before, after, partner_id)}


@router.get("/services/{service_id}")
async def service(member: CurrentMember, service_id: UUID) -> ServiceDetails:
    return await business.service(member, service_id)


@router.put("/services/{service_id}", dependencies=changes)
async def change_service(
    member: CurrentMember, service_id: UUID, new: ServiceIn
) -> ServiceDetails:
    return await business.change_service(member, service_id, new)


@router.put("/services/{service_id}/status", dependencies=changes)
async def change_status(
    member: CurrentMember, service_id: UUID, new: StatusIn
) -> ServiceDetails:
    return await business.change_status(member, service_id, new.status)


@router.delete("/services/{service_id}", status_code=204, dependencies=changes)
async def delete_service(member: CurrentMember, service_id: UUID) -> None:
    await business.delete_service(member, service_id)


@router.post("/services/{service_id}/restore", dependencies=changes)
async def restore_service(member: CurrentMember, service_id: UUID) -> ServiceDetails:
    return await business.restore_service(member, service_id)


@router.put("/services/{service_id}/shares", dependencies=changes)
async def share_service(
    member: CurrentMember,
    service_id: UUID,
    shares: SharesIn,
    later: BackgroundTasks,
    authorization: Authorization,
) -> ServiceDetails:
    member.require_everything()
    details, new = await business.share_service(member, service_id, set(shares.people))
    if new:
        later.add_task(_tell_shared, member, details, new, authorization)
    return details


async def _tell_shared(
    member: Member, service: ServiceDetails, people: set[int], authorization: str
) -> None:
    async with system() as db:
        found = [await db.get_one(Person, person) for person in people]
    reachable = [
        person for person in found if await features.has(person.email, features.EMAILS)
    ]
    if not reachable:
        return
    emails = [person.email for person in reachable]
    languages = await sso.languages_of(emails, authorization)
    await asyncio.gather(
        *(
            notifications.tell_shared(
                to=person.email,
                from_name=member.name,
                kind="service",
                name=service.form_name,
                path=f"/services/{service.id}",
                key=f"service-{service.id}-{person.id}",
                language=languages.get(person.email) or "",
            )
            for person in reachable
        )
    )


@router.get("/expenses")
async def expenses(
    member: CurrentMember,
    offset: Offset = 0,
    after: After = "",
    limit: Limit = business.PAGE,
    start: date | None = None,
    end: date | None = None,
    category: Annotated[str, Query(max_length=40)] | None = None,
    paid: bool | None = None,
    search: Search = "",
) -> ExpensePage:
    return await business.expenses(
        member,
        offset,
        after=after,
        limit=limit,
        start=start,
        end=end,
        category=category,
        paid=paid,
        search=search.strip(),
    )


@router.post("/expenses", status_code=201, dependencies=changes)
async def create_expense(member: CurrentMember, new: ExpenseIn) -> ExpenseOut:
    return await business.save_expense(member, new)


@router.get("/expenses/{expense_id}")
async def expense(member: CurrentMember, expense_id: UUID) -> ExpenseOut:
    return await business.expense(member, expense_id)


@router.put("/expenses/{expense_id}", dependencies=changes)
async def change_expense(
    member: CurrentMember, expense_id: UUID, new: ExpenseIn
) -> ExpenseOut:
    return await business.save_expense(member, new, expense_id)


@router.delete("/expenses/{expense_id}", status_code=204, dependencies=changes)
async def delete_expense(member: CurrentMember, expense_id: UUID) -> None:
    await business.delete_expense(member, expense_id)


@router.post("/expenses/{expense_id}/restore", dependencies=changes)
async def restore_expense(member: CurrentMember, expense_id: UUID) -> ExpenseOut:
    return await business.restore_expense(member, expense_id)


@router.get("/export/{kind}.csv")
async def export(
    member: CurrentMember,
    kind: Literal["services", "expenses"],
    start: date,
    end: date,
) -> StreamingResponse:
    return StreamingResponse(
        business.export(member, kind, start, end),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{kind}.csv"'},
    )
