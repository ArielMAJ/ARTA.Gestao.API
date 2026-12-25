"""
How much a service costs, by the rules that each company chose for its form.

A form has lines, which are added from the first to the last. There are no formulas to
type: each line is one of a few kinds, so nothing that a person writes is ever executed.

    fixed      an amount                                  the exit, 180.00
    per_unit   quantity x rate, after what is included    (60 km - 40) x 3.40 = 68.00
    percent    a part of what came before it              10% of 248.00 = 24.80
"""

from collections.abc import Mapping
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal

from src.schemas.forms import FormFields, Line

CENT = Decimal("0.01")
ZERO = Decimal(0)


@dataclass(frozen=True)
class Priced:
    """One line of the bill."""

    kind: str
    label: str
    amount: Decimal
    quantity: Decimal | None = None
    rate: Decimal | None = None
    included: Decimal | None = None


def _money(amount: Decimal) -> Decimal:
    return amount.quantize(CENT, ROUND_HALF_UP)


def price(
    form: FormFields,
    values: Mapping[str, object],
    extras: list[tuple[str, Decimal]],
    agreed: Decimal | None = None,
) -> list[Priced]:
    """A closed price replaces the lines of the form. The extras are always on top."""
    lines: list[Priced] = []
    if agreed is not None:
        lines.append(Priced("agreed", "", _money(agreed)))
    else:
        for line in form.lines:
            if priced := _price_line(line, values, total(lines)):
                lines.append(priced)
    return lines + [Priced("extra", name, _money(amount)) for name, amount in extras]


def _price_line(
    line: Line, values: Mapping[str, object], before: Decimal
) -> Priced | None:
    def number(key: str | None) -> Decimal:
        return Decimal(str(values.get(key) or 0)) if key else ZERO

    sign = -1 if line.subtract else 1
    if line.kind == "fixed":
        amount = number(line.amount)
        priced = Priced("fixed", line.label, _money(sign * amount))
    elif line.kind == "per_unit":
        included = number(line.included)
        quantity = max(ZERO, number(line.quantity) - included)
        rate = number(line.rate)
        amount = quantity * rate
        priced = Priced(
            "per_unit",
            line.label,
            _money(sign * amount),
            quantity,
            rate,
            included or None,
        )
    else:
        part = number(line.rate)
        amount = before * part / 100
        priced = Priced("percent", line.label, _money(sign * amount), rate=part)
    return priced if amount else None


def total(lines: list[Priced]) -> Decimal:
    return sum((line.amount for line in lines), ZERO).quantize(CENT)
