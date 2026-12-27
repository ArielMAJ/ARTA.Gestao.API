from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query

from src.database.engine import system
from src.database.models import Company
from src.exceptions.errors import Forbidden, NotFound
from src.schemas.credits import (
    AdminCreditsOut,
    CreditLine,
    CreditRules,
    CreditRulesOut,
    CreditsOut,
    GiftIn,
    OwnRules,
    PersonShare,
    SpendingIn,
    UsageOut,
)
from src.services import credits, features
from src.services.access import (
    Admin,
    CompanyAdmin,
    CurrentMember,
    Role,
    count_change,
)
from src.utils.pages import Offset

router = APIRouter(tags=["Credits"])
changes = [Depends(count_change)]


@router.get("/companies/{company_id}/credits")
async def get_credits(member: CurrentMember) -> CreditsOut:
    """What the company can still spend with the AI."""
    return await credits.of_company(
        member.company_id, member.company_creator, member.person_id
    )


@router.get("/companies/{company_id}/credits/people")
async def get_people(member: CompanyAdmin) -> list[PersonShare]:
    """Who used what the company has for this week, the most first."""
    return await credits.people(member.company_id)


@router.put("/companies/{company_id}/credits/spending", dependencies=changes)
async def change_spending(member: CompanyAdmin, new: SpendingIn) -> CreditsOut:
    """If credits are used when the allowance ends, and how many in a month."""
    if member.role is not Role.ADMIN:
        raise Forbidden()
    await features.require(member.email, features.PLANS)
    await credits.change_spending(member, new)
    return await credits.of_company(
        member.company_id, member.company_creator, member.person_id
    )


@router.get("/companies/{company_id}/credits/usage")
async def get_usage(
    member: CurrentMember,
    month: Annotated[str, Query(pattern=r"^20\d{2}-(0[1-9]|1[0-2])$")],
) -> UsageOut:
    return await credits.usage(member.company_id, month)


@router.get("/companies/{company_id}/credits/history")
async def get_history(member: CompanyAdmin, offset: Offset = 0) -> list[CreditLine]:
    return await credits.history(member.company_id, offset=offset)


async def _known(company_id: UUID) -> Company:
    """What goes to ARTA.Credits comes from here, and never from the request."""
    async with system() as db:
        company = await db.get(Company, company_id)
    if not company:
        raise NotFound()
    return company


KnownCompany = Annotated[Company, Depends(_known)]


@router.get("/admin/credits")
async def get_rules(_: Admin) -> CreditRulesOut:
    return await credits.rules()


@router.put("/admin/credits", dependencies=changes)
async def change_rules(admin: Admin, new: CreditRules) -> CreditRulesOut:
    return await credits.change_rules(new, admin.id)


@router.get("/admin/companies/{company_id}/credits")
async def get_company(_: Admin, company: KnownCompany) -> AdminCreditsOut:
    return await credits.for_admin(company.id, company.created_by)


@router.post("/admin/companies/{company_id}/credits", dependencies=changes)
async def give(admin: Admin, company: KnownCompany, gift: GiftIn) -> AdminCreditsOut:
    # With its first credits, so that they can also be taken back
    await credits.of_company(company.id, company.created_by)
    await credits.give(company.id, gift.amount, admin.id)
    return await credits.for_admin(company.id, company.created_by)


@router.put("/admin/companies/{company_id}/credits", dependencies=changes)
async def change_company(
    admin: Admin, company: KnownCompany, new: OwnRules
) -> AdminCreditsOut:
    await credits.change_company(company.id, new, admin.id)
    return await credits.for_admin(company.id, company.created_by)
