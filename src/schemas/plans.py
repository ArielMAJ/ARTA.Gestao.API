"""The plans, as ARTA.Billing answers. What each limit means is known here."""

from datetime import datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import BeforeValidator, Field

from src.schemas.fields import Input, Output, text
from src.schemas.history import Module

LimitName = Literal["people", "forms", "payers", "records", "connections"]
"""The ones that are counted. `history_days` and `support_days` are only read"""
Plan = Annotated[str, Field(pattern=r"^[a-z][a-z0-9-]{0,39}$")]
Months = Literal[1, 6]
Code = Annotated[
    str,
    BeforeValidator(lambda value: value.strip().upper() if value else value),
    Field(pattern=r"^[A-Z0-9-]{3,24}$"),
]


PlanState = Literal["open", "unpaid", "ended"]
"""Of a company that isn't free. `unpaid` never had a plan"""


class PlanOut(Output):
    id: str
    name: str
    prices: dict[str, int]
    week: float
    session: float
    limits: dict[str, int]
    referral_percent: int
    is_highlighted: bool = False


class Pack(Output):
    id: str
    price: int
    credits: int


class RefusedTrial(Output):
    """It ended when it began, as the card or the person already had one"""

    plan: str
    reason: str
    at: datetime


class PlansOut(Output):
    mode: str
    currency: str
    plans: list[PlanOut]
    packs: list[Pack]
    most_referral_percent: int | None = None
    bought_days: int | None = None
    """How long the credits of a pack last"""


class Discount(Output):
    percent: int
    source: Literal["coupon", "referrals"]


class Invited(Output):
    since: datetime
    plan: str
    percent: int


class Use(Output):
    used: int
    allowed: int


class MyPlan(Output):
    """Without the money and the referrals for who isn't an admin"""

    mode: str
    plan: PlanOut
    status: Literal["free", "trial", "active", "late"]
    months: int | None = None
    price: int | None = None
    currency: str = "BRL"
    """Of the plan that it has, or of the one that it would begin from here"""
    trial_ends_at: datetime | None = None
    period_ends_at: datetime | None = None
    ends_at_period: bool = False
    trial_days: int = 0
    refused_trial: RefusedTrial | None = None
    discount: Discount | None = None
    code: str = ""
    invited: list[Invited] = []
    uses: dict[LimitName, Use] = {}


class Chosen(Input):
    plan: Plan
    months: Months


Language = Literal["pt-BR", "en", "es"]
"""Of the page where it is paid"""


class FromBrowser(Input):
    """To give one trial to each person. ARTA.Billing only keeps hashes of them"""

    browser: Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{16,80}$")] | None = None
    """What the app keeps in the browser, for whoever uses it"""
    screen: text(80) = ""
    """Its size, time zone and language"""


class CheckoutIn(Chosen, FromBrowser):
    coupon: Code | None = None
    trial: bool = False
    """If the person was told that there is one"""
    language: Language = "pt-BR"


class CouponIn(Chosen):
    coupon: Code


class PackIn(Input):
    pack: Plan
    language: Language = "pt-BR"


class GoTo(Output):
    url: str


class PaymentOut(Output):
    plan: str | None
    months: int
    credits: int
    amount: int
    currency: str = "BRL"
    paid_at: datetime
    refunded_at: datetime | None


class DeletedOut(Output):
    """Something that can still come back"""

    module: Module
    id: UUID
    name: str
    date: Any
    total: str
    deleted_at: datetime
    ends_at: datetime
    """Until when it can come back"""
