"""For who takes care of the whole platform."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query

from src.schemas.accounts import (
    AdminCompany,
    AdminCompanyChange,
    FeatureOut,
    RulesIn,
)
from src.schemas.limits import Limits
from src.services import admin, features, limits
from src.services.access import Admin, count_change

router = APIRouter(prefix="/admin", tags=["Admin"])


@router.get("/totals")
async def totals(_: Admin) -> dict:
    return await admin.totals()


@router.get("/ai")
async def ai(_: Admin) -> dict:
    return await admin.ai_quality()


@router.get("/companies")
async def companies(
    _: Admin,
    search: Annotated[str, Query(max_length=100, pattern=r"^[^\x00]*$")] = "",
    offset: Annotated[int, Query(ge=0, le=1_000_000)] = 0,
) -> list[AdminCompany]:
    return await admin.companies(search.strip(), offset)


@router.put("/companies/{company_id}", status_code=204)
async def change_company(_: Admin, company_id: UUID, new: AdminCompanyChange) -> None:
    await admin.change_company(company_id, new)


@router.get("/limits")
async def get_limits(_: Admin) -> Limits:
    return await limits.current()


@router.put("/limits", dependencies=[Depends(count_change)])
async def change_limits(user: Admin, new: Limits) -> Limits:
    return await limits.change(new, user.id)


@router.get("/features")
async def get_features(_: Admin) -> list[FeatureOut]:
    return await features.rules()


@router.put("/features/{key}")
async def change_feature(user: Admin, key: str, new: RulesIn) -> FeatureOut:
    return await features.change(key, new, user.name)


@router.get("/features/{key}/changes")
async def feature_changes(_: Admin, key: str) -> list[FeatureOut]:
    return await features.changes(key)
