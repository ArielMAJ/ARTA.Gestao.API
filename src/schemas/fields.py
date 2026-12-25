"""The limits of everything that arrives, in one place."""

from datetime import date, timedelta
from decimal import Decimal
from typing import Annotated

from pydantic import AfterValidator, BaseModel, BeforeValidator, ConfigDict, Field


class Input(BaseModel):
    """Refuses what it doesn't know, and doesn't repeat what was sent in an error."""

    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)


class Output(BaseModel):
    model_config = ConfigDict(from_attributes=True)


def clean_text(value: object) -> object:
    """Null characters and halves of emojis stop the database."""
    if not isinstance(value, str):
        return value
    if "\0" in value or any("\ud800" <= char <= "\udfff" for char in value):
        raise ValueError("BAD_TEXT")
    return value.strip()


def text(longest: int, shortest: int = 0) -> type[str]:
    return Annotated[  # type: ignore[return-value]
        str,
        BeforeValidator(clean_text),
        Field(max_length=longest, min_length=shortest),
    ]


def reasonable_date(value: date) -> date:
    today = date.today()
    if not date(2000, 1, 1) <= value <= today + timedelta(days=366):
        raise ValueError("BAD_DATE")
    return value


Day = Annotated[date, AfterValidator(reasonable_date)]
Money = Annotated[Decimal, Field(ge=0, le=1_000_000, decimal_places=2)]
