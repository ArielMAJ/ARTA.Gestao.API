from datetime import date, datetime
from typing import Annotated, Literal

from pydantic import Field

from src.schemas.fields import Input, Output

Amount = Annotated[int, Field(ge=0, le=1_000_000)]
Price = Annotated[int, Field(ge=0, le=1_000)]
Action = Literal["photo", "audio", "audio_long", "text", "question", "mcp"]
"""What the AI does here. `mcp` is a block of calls of the apps that are connected"""


Period = Literal["day", "week", "month"]


class Session(Output):
    """The most of the allowance that one person uses in some hours in a row"""

    allowance: int
    left: int
    resets_at: datetime | None
    """Empty when it only begins with the next use"""


class Grant(Output):
    """Credits that end on a date"""

    kind: str
    amount: int
    left: int
    expires_at: datetime


class SpendingIn(Input):
    """If the credits are used when the allowance ends, which the company chooses"""

    enabled: bool
    monthly_limit: Amount | None = None


class Spending(Output):
    enabled: bool = True
    monthly_limit: int | None = None
    used_this_month: int = 0


class PersonShare(Output):
    name: str
    used: int
    """Of the allowance that is running"""


class Support(Output):
    """How to get more"""

    name: str
    email: str
    link: str


class CreditsOut(Output):
    credits: int
    allowance: int
    """Free, and again and again. It is used first"""
    allowance_left: int
    allowance_period: Period
    allowance_resets_at: datetime
    daily_limit: int | None
    used_today: int
    day_resets_at: datetime
    unlimited: bool
    prices: dict[Action, int]
    """With a `currency`, about how much each one is. The right one is of each use"""
    currency: str | None = None
    """When each credit is a cent of it"""
    session: Session | None = None
    """Of who is looking"""
    grants: list[Grant] = []
    """The first to end is used first"""
    spending: Spending = Spending()
    support: Support


class Used(Output):
    credits: int = 0
    uses: int = 0


class UsedByAction(Used):
    action: str


class UsedByDay(Used):
    day: date


class UsageOut(Used):
    """Of a company in a month"""

    month: str
    by_action: list[UsedByAction]
    """The largest first"""
    by_day: list[UsedByDay]
    """Only the ones with something"""


class CreditLine(Output):
    id: int
    amount: int
    """Of the credits and of the free ones together"""
    reason: Literal["welcome", "gift", "grant", "use", "refund"]
    action: str | None
    created_at: datetime


class OwnRules(Input):
    """Of one company. Empty for the ones of everyone"""

    allowance: Amount | None = None
    session_allowance: Amount | None = None
    daily_limit: Amount | None = None
    unlimited: bool = False


class AdminCreditsOut(CreditsOut):
    own_rules: OwnRules
    history: list[CreditLine]


class GiftIn(Input):
    amount: Annotated[int, Field(ge=-1_000_000, le=1_000_000)]
    """Negative takes them back"""


class Metered(Input):
    """How a price comes from what the use cost. Only for admins of the platform"""

    currency: Annotated[str, Field(pattern=r"^[A-Z]{3}$")]
    rate: Annotated[float, Field(gt=0, le=10_000, allow_inf_nan=False)]
    """How much one dollar is"""
    times: Annotated[float, Field(ge=1, le=1_000, allow_inf_nan=False)] = 1
    minimum: Amount = 0
    step: Annotated[int, Field(ge=1, le=1_000)] = 1
    most: Annotated[int, Field(ge=1, le=1_000_000)] = 1_000_000


class CreditRules(Input):
    starting_credits: Amount = 0
    allowance: Amount = 0
    allowance_period: Period = "day"
    session_allowance: Amount | None = None
    """Who doesn't send it doesn't change it, as with `metered`"""
    owner_daily_limit: Amount | None = None
    project_daily_limit: Amount | None = None
    prices: dict[Action, Price] = {}
    metered: Metered | None = None
    """Begins in ARTA.Credits, as what each company has changes with it"""


class CreditRulesOut(Output):
    rules: CreditRules
    used_today: int
