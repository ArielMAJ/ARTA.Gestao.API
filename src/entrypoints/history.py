from datetime import date
from typing import Annotated

from fastapi import APIRouter, Query

from src.schemas.history import Action, HistoryPage, Module
from src.services import history
from src.services.access import CompanyAdmin

router = APIRouter(prefix="/companies/{company_id}", tags=["History"])


@router.get("/history")
async def get_history(
    member: CompanyAdmin,
    offset: Annotated[int, Query(ge=0, le=1_000_000)] = 0,
    module: Module | None = None,
    action: Action | None = None,
    person_id: Annotated[int, Query(ge=1, le=2_147_483_647)] | None = None,
    start: date | None = None,
    end: date | None = None,
) -> HistoryPage:
    """What the people of the company did in it, for its admins."""
    return await history.events(
        member,
        offset,
        module=module,
        action=action,
        person_id=person_id,
        start=start,
        end=end,
    )
