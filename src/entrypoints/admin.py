"""For who takes care of the whole platform."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Path, Query

from src.schemas.accounts import (
    AdminCompany,
    AdminCompanyChange,
    CompanyOfPerson,
    FeatureOut,
    RulesIn,
    WholeCompany,
)
from src.schemas.limits import Limits
from src.services import admin, features, limits
from src.services.access import Admin, Office
from src.utils.pages import Offset

router = APIRouter(prefix="/admin", tags=["Admin"])


@router.get("/totals")
async def totals(_: Office) -> dict:
    return await admin.totals()


@router.get("/ai")
async def ai(_: Office) -> dict:
    return await admin.ai_quality()


@router.get("/companies")
async def companies(
    _: Office,
    search: Annotated[str, Query(max_length=100, pattern=r"^[^\x00]*$")] = "",
    offset: Offset = 0,
) -> list[AdminCompany]:
    return await admin.companies(search.strip(), offset)


@router.get("/companies/{company_id}")
async def company(_: Office, company_id: UUID) -> WholeCompany:
    return await admin.company(company_id)


@router.get("/people/{person_id}/companies")
async def companies_of(
    _: Office, person_id: Annotated[int, Path(ge=1, le=2**31 - 1)]
) -> list[CompanyOfPerson]:
    return await admin.companies_of(person_id)


@router.put("/companies/{company_id}", status_code=204)
async def change_company(_: Office, company_id: UUID, new: AdminCompanyChange) -> None:
    await admin.change_company(company_id, new)


@router.get("/limits")
async def get_limits(_: Office) -> Limits:
    return await limits.current()


@router.put("/limits")
async def change_limits(by: Office, new: Limits) -> Limits:
    return await limits.change(new, by)


@router.get("/features")
async def get_features(_: Admin) -> list[FeatureOut]:
    return await features.rules()


@router.put("/features/{key}")
async def change_feature(user: Admin, key: str, new: RulesIn) -> FeatureOut:
    return await features.change(key, new, user.name)


@router.get("/features/{key}/changes")
async def feature_changes(_: Admin, key: str) -> list[FeatureOut]:
    return await features.changes(key)
