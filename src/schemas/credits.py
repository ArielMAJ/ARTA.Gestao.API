from datetime import datetime
from typing import Annotated, Literal

from pydantic import Field

from src.schemas.fields import Input, Output

Amount = Annotated[int, Field(ge=0, le=1_000_000)]
Price = Annotated[int, Field(ge=0, le=1_000)]
Action = Literal["photo", "audio", "audio_long", "text", "question"]
"""What the AI does here"""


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
    allowance_period: Literal["day", "month"]
    allowance_resets_at: datetime
    daily_limit: int | None
    used_today: int
    day_resets_at: datetime
    unlimited: bool
    prices: dict[Action, int]
    support: Support


class CreditLine(Output):
    id: int
    amount: int
    """Of the credits and of the free ones together"""
    reason: Literal["welcome", "gift", "use", "refund"]
    action: str | None
    created_at: datetime


class OwnRules(Input):
    """Of one company. Empty for the ones of everyone"""

    allowance: Amount | None = None
    daily_limit: Amount | None = None
    unlimited: bool = False


class AdminCreditsOut(CreditsOut):
    own_rules: OwnRules
    history: list[CreditLine]


class GiftIn(Input):
    amount: Annotated[int, Field(ge=-1_000_000, le=1_000_000)]
    """Negative takes them back"""


class CreditRules(Input):
    starting_credits: Amount = 0
    allowance: Amount = 0
    allowance_period: Literal["day", "month"] = "day"
    owner_daily_limit: Amount | None = None
    project_daily_limit: Amount | None = None
    prices: dict[Action, Price] = {}


class CreditRulesOut(Output):
    rules: CreditRules
    used_today: int
