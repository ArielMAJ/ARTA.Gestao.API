from datetime import datetime
from decimal import Decimal
from typing import Annotated
from uuid import UUID

from pydantic import Field

from src.schemas.fields import Day, Input, Money, Output, text
from src.schemas.forms import Key
from src.utils.enums import ServiceStatus

Rates = dict[UUID, dict[Key, str]]
"""By form and field: what was agreed for the ones that come from the partner"""


class PartnerIn(Input):
    name: text(80, 1)
    contact: text(120) = ""
    notes: text(500) = ""
    rates: Annotated[Rates, Field(max_length=50)] = {}


class PartnerOut(Output):
    id: UUID
    name: str
    contact: str
    notes: str
    rates: Rates
    archived_at: datetime | None


class Extra(Input):
    name: text(60, 1)
    amount: Money


class CaptureRef(Input):
    """Which of the things that the AI read this one began as."""

    id: UUID
    position: int = Field(ge=0, lt=100)


Values = Annotated[dict[str, str | int | float | bool | None], Field(max_length=80)]
"""By the key of the field. What each one can have depends on the form"""


class PriceIn(Input):
    form_id: UUID
    values: Values = {}
    extras: Annotated[list[Extra], Field(max_length=20)] = []
    agreed_total: Money | None = None


class ServiceIn(PriceIn):
    status: ServiceStatus = ServiceStatus.DONE
    date: Day
    partner_id: UUID | None = None
    notes: text(2000) = ""
    capture: CaptureRef | None = None


class LineOut(Output):
    kind: str
    label: str
    amount: Decimal
    quantity: Decimal | None = None
    rate: Decimal | None = None
    included: Decimal | None = None


class PriceOut(Output):
    lines: list[LineOut]
    total: Decimal


class ServiceOut(Output):
    id: UUID
    form_id: UUID
    form_name: str = ""
    status: ServiceStatus
    date: Day
    partner_id: UUID | None
    partner_name: str = ""
    values: dict[str, str | bool]
    extras: list[Extra]
    agreed_total: Decimal | None
    lines: list[LineOut]
    total: Decimal
    notes: str
    source: str
    created_by: int
    created_by_name: str = ""
    created_at: datetime
    can_edit: bool = False


class ServiceDetails(ServiceOut):
    shared_with: list[int] = []


class ServicePage(Output):
    items: list[ServiceOut]
    count: int | None
    """Of all pages, as the total. Only in the first one"""
    total: Decimal | None
    next: str | None = None
    """What `after` takes to go on. None in the last page"""


class StatusIn(Input):
    status: ServiceStatus


class SharesIn(Input):
    people: Annotated[list[int], Field(max_length=100)]


class ExpenseIn(Input):
    category: Key
    date: Day
    amount: Annotated[Money, Field(gt=0)]
    description: text(200) = ""
    supplier: text(120) = ""
    paid: bool = True
    capture: CaptureRef | None = None


class ExpenseOut(Output):
    id: UUID
    category: str
    date: Day
    amount: Decimal
    description: str
    supplier: str
    paid: bool
    source: str
    created_by: int
    created_by_name: str = ""
    created_at: datetime
    can_edit: bool = False


class ExpensePage(Output):
    items: list[ExpenseOut]
    count: int | None
    total: Decimal | None
    next: str | None = None


class MonthTotal(Output):
    month: str
    income: Decimal
    expenses: Decimal


class Slice(Output):
    key: str
    amount: Decimal
    count: int


class Overview(Output):
    """How a month went. `to_bill` and `to_receive` are of any month: they are money
    that is still waiting for something."""

    month: str
    income: Decimal
    expenses: Decimal
    services: int
    to_bill: Slice
    to_receive: Slice
    to_pay: Slice
    history: list[MonthTotal]
    by_partner: list[Slice]
    by_form: list[Slice]
    by_category: list[Slice]
