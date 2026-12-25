"""What a company chose to write down about its services, and how they are priced."""

import re
from collections.abc import Mapping
from datetime import date
from decimal import Decimal, InvalidOperation
from enum import StrEnum
from typing import Annotated, Self
from uuid import UUID

from pydantic import Field, model_validator

from src.schemas.fields import Input, Output, clean_text, reasonable_date, text
from src.utils import plate

Key = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{0,39}$")]
MAX_NUMBER = Decimal(1_000_000)


class FieldType(StrEnum):
    TEXT = "text"
    LONG_TEXT = "long_text"
    PHONE = "phone"
    PLACE = "place"
    PLATE = "plate"
    DATE = "date"
    CHOICE = "choice"
    YES_NO = "yes_no"
    NUMBER = "number"
    MONEY = "money"

    @property
    def is_number(self) -> bool:
        return self in (FieldType.NUMBER, FieldType.MONEY)


class LineKind(StrEnum):
    FIXED = "fixed"
    PER_UNIT = "per_unit"
    PERCENT = "percent"


class FormField(Input):
    key: Key
    label: text(60, 1)
    type: FieldType = FieldType.TEXT
    unit: text(10) = ""
    help: text(200) = ""
    """Shown under the field, and told to the AI that reads the photos"""
    options: Annotated[list[text(60, 1)], Field(max_length=50)] = []
    default: text(300) = ""
    required: bool = False
    in_list: bool = False
    """Shown in the list of services too"""
    from_partner: bool = False
    """Each partner has its own, which fills it in: a table of prices"""
    archived: bool = False
    """Not used anymore, and still shown in the services that have it"""

    @model_validator(mode="after")
    def _makes_sense(self) -> Self:
        if self.type is FieldType.CHOICE and not self.options:
            raise ValueError("CHOICE_WITHOUT_OPTIONS")
        if self.from_partner and not self.type.is_number:
            raise ValueError("ONLY_NUMBERS_FROM_PARTNERS")
        if self.default:
            read_value(self, self.default)
        return self


class Line(Input):
    """One line of the price. The names point to fields that are numbers."""

    kind: LineKind
    label: text(60, 1)
    amount: Key | None = None
    """fixed: which field"""
    quantity: Key | None = None
    rate: Key | None = None
    """per_unit: the price of each one. percent: how many"""
    included: Key | None = None
    """per_unit: how many are already paid by the lines before"""
    subtract: bool = False

    @property
    def uses(self) -> list[str]:
        return [
            key for key in (self.amount, self.quantity, self.rate, self.included) if key
        ]

    @model_validator(mode="after")
    def _is_complete(self) -> Self:
        needed = {
            LineKind.FIXED: (self.amount,),
            LineKind.PER_UNIT: (self.quantity, self.rate),
            LineKind.PERCENT: (self.rate,),
        }[self.kind]
        if not all(needed):
            raise ValueError("INCOMPLETE_LINE")
        return self


class FormFields(Input):
    fields: Annotated[list[FormField], Field(max_length=80)] = []
    lines: Annotated[list[Line], Field(max_length=20)] = []

    @property
    def active(self) -> list[FormField]:
        return [field for field in self.fields if not field.archived]

    @model_validator(mode="after")
    def _agrees_with_itself(self) -> Self:
        keys = [field.key for field in self.fields]
        if len(set(keys)) != len(keys):
            raise ValueError("REPEATED_FIELD")
        numbers = {field.key for field in self.active if field.type.is_number}
        if any(key not in numbers for line in self.lines for key in line.uses):
            raise ValueError("LINE_WITHOUT_FIELD")
        return self


class FormIn(FormFields):
    name: text(40, 1)
    icon: Annotated[str, Field(pattern=r"^[a-z0-9-]{1,30}$")] = "clipboard"


class FormOut(Output, FormIn):
    id: UUID
    archived: bool = False


class Category(Input):
    key: Key
    label: text(40, 1)
    archived: bool = False


class SettingsIn(Input):
    categories: Annotated[list[Category], Field(max_length=60, min_length=1)]
    vocabulary: text(4000) = ""
    """How the company writes, for the AI: "ME is the number of the authorization" """

    @model_validator(mode="after")
    def _has_no_repeated(self) -> Self:
        keys = [category.key for category in self.categories]
        if len(set(keys)) != len(keys):
            raise ValueError("REPEATED_FIELD")
        if all(category.archived for category in self.categories):
            raise ValueError("NO_CATEGORY")
        return self


class SettingsOut(Output):
    categories: list[Category]
    vocabulary: str


# What is written in the fields

_LONGEST = {FieldType.LONG_TEXT: 2000, FieldType.PHONE: 30}
_PLACES = {FieldType.MONEY: 2, FieldType.NUMBER: 3}


def read_value(field: FormField, value: object) -> str | bool | None:
    """As it is kept, or None for nothing. Numbers are kept as text, to stay exact.
    Raises ValueError with a code."""
    if value is None or value == "":
        return None
    if field.type is FieldType.YES_NO:
        if value in (True, "true"):
            return True
        if value in (False, "false"):
            return None
        raise ValueError("BAD_VALUE")
    if field.type.is_number:
        return _read_number(field, value)
    if not isinstance(value, str):
        raise ValueError("BAD_VALUE")
    written = str(clean_text(value))
    if len(written) > _LONGEST.get(field.type, 300):
        raise ValueError("TOO_LONG")
    if field.type is FieldType.DATE:
        try:
            return reasonable_date(date.fromisoformat(written)).isoformat()
        except ValueError:
            raise ValueError("BAD_DATE") from None
    if field.type is FieldType.PLATE:
        written = plate.clean(written)
        if written and not plate.is_valid(written):
            raise ValueError("BAD_PLATE")
    if field.type is FieldType.CHOICE and written not in field.options:
        raise ValueError("BAD_CHOICE")
    return written or None


def _read_number(field: FormField, value: object) -> str:
    if isinstance(value, bool):
        raise ValueError("BAD_NUMBER")
    text_of = str(value).strip()
    if not re.fullmatch(r"[0-9.eE+-]{1,30}", text_of):
        raise ValueError("BAD_NUMBER")
    try:
        number = Decimal(text_of)
        if not (number.is_finite() and 0 <= number <= MAX_NUMBER):
            raise ValueError("BAD_NUMBER")
        rounded = number.quantize(Decimal(1).scaleb(-_PLACES[field.type]))
    except InvalidOperation:
        raise ValueError("BAD_NUMBER") from None
    if rounded != number:
        raise ValueError("BAD_NUMBER")
    if field.type is FieldType.MONEY:
        return str(rounded)
    return f"{rounded.normalize():f}"


def read_values(
    form: FormFields, sent: Mapping[str, object]
) -> tuple[dict[str, str | bool], dict[str, str]]:
    """What can be kept, and the code of the problem of each field that can't."""
    known = {field.key: field for field in form.fields}
    values: dict[str, str | bool] = {}
    problems = {key[:40]: "UNKNOWN_FIELD" for key in sent if key not in known}
    for key, field in known.items():
        try:
            value = read_value(field, sent.get(key))
        except ValueError as error:
            problems[key] = str(error)
            continue
        if value is not None:
            values[key] = value
        elif field.required and not field.archived:
            problems[key] = "MISSING"
    return values, problems
