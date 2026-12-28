from typing import Annotated

from fastapi import APIRouter, Depends, Query

from src.exceptions.errors import Forbidden
from src.schemas.credits import (
    CreditLine,
    CreditsOut,
    PersonShare,
    SpendingIn,
    UsageOut,
)
from src.services import credits, features
from src.services.access import (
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
