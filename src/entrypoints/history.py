from datetime import date
from typing import Annotated

from fastapi import APIRouter, Query

from src.schemas.history import Action, HistoryPage, Module
from src.services import history
from src.services.access import CompanyAdmin
from src.utils.pages import After, Limit, Offset

router = APIRouter(prefix="/companies/{company_id}", tags=["History"])


@router.get("/history")
async def get_history(
    member: CompanyAdmin,
    offset: Offset = 0,
    after: After = "",
    limit: Limit = history.PAGE,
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
        after=after,
        limit=limit,
        module=module,
        action=action,
        person_id=person_id,
        start=start,
        end=end,
    )
