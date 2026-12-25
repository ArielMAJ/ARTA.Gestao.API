from uuid import UUID

from fastapi import APIRouter, Depends

from src.database.engine import system
from src.database.models import Company
from src.exceptions.errors import NotFound
from src.schemas.credits import (
    AdminCreditsOut,
    CreditLine,
    CreditRules,
    CreditRulesOut,
    CreditsOut,
    GiftIn,
    OwnRules,
)
from src.services import credits
from src.services.access import Admin, CompanyAdmin, CurrentMember, count_change

router = APIRouter(tags=["Credits"])
changes = [Depends(count_change)]


@router.get("/companies/{company_id}/credits")
async def get_credits(member: CurrentMember) -> CreditsOut:
    """What the company can still spend with the AI."""
    return await credits.of_company(member.company_id, member.company_creator)


@router.get("/companies/{company_id}/credits/history")
async def get_history(member: CompanyAdmin) -> list[CreditLine]:
    return await credits.history(member.company_id)


async def _creator_of(company_id: UUID) -> int:
    async with system() as db:
        company = await db.get(Company, company_id)
    if not company:
        raise NotFound()
    return company.created_by


@router.get("/admin/credits")
async def get_rules(_: Admin) -> CreditRulesOut:
    return await credits.rules()


@router.put("/admin/credits", dependencies=changes)
async def change_rules(admin: Admin, new: CreditRules) -> CreditRulesOut:
    return await credits.change_rules(new, admin.id)


@router.get("/admin/companies/{company_id}/credits")
async def get_company(_: Admin, company_id: UUID) -> AdminCreditsOut:
    return await credits.for_admin(company_id, await _creator_of(company_id))


@router.post("/admin/companies/{company_id}/credits", dependencies=changes)
async def give(admin: Admin, company_id: UUID, gift: GiftIn) -> AdminCreditsOut:
    creator = await _creator_of(company_id)
    # With its first credits, so that they can also be taken back
    await credits.of_company(company_id, creator)
    await credits.give(company_id, gift.amount, admin.id)
    return await credits.for_admin(company_id, creator)


@router.put("/admin/companies/{company_id}/credits", dependencies=changes)
async def change_company(
    admin: Admin, company_id: UUID, new: OwnRules
) -> AdminCreditsOut:
    creator = await _creator_of(company_id)
    await credits.change_company(company_id, new, admin.id)
    return await credits.for_admin(company_id, creator)
