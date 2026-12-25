"""The first cases are of a real notebook, with the totals that were written in it."""

from decimal import Decimal

import pytest
from pydantic import ValidationError

from src.schemas.forms import FormFields, read_values
from src.services.pricing import price, total
from src.services.templates import TEMPLATES

TOWING = TEMPLATES["towing"].forms[0]


def bill(form=TOWING, extras=(), agreed=None, **sent):
    sent.setdefault("included_km", 40)
    known = {field.key for field in form.fields}
    values, problems = read_values(form, {k: v for k, v in sent.items() if k in known})
    assert not problems
    return price(form, values, list(extras), agreed)


@pytest.mark.parametrize(
    ("km", "exit_fee", "km_rate", "expected"),
    [
        (100, 200, 3.5, "410.00"),
        (340, 200, 3.5, "1250.00"),
        (340, 100, 1.95, "685.00"),
        (60, 180, 3.4, "248.00"),
        (300, 180, 3.4, "1064.00"),
        (170, 200, 3.5, "655.00"),
        (190, 200, 3.5, "725.00"),
        # The exit pays for these
        (0, 200, 3.5, "200.00"),
        (39.9, 200, 3.5, "200.00"),
        (40, 200, 3.5, "200.00"),
        (40.1, 200, 3.5, "200.35"),
    ],
)
def test_exit_and_kilometres(km, exit_fee, km_rate, expected):
    assert total(bill(km=km, exit_fee=exit_fee, km_rate=km_rate)) == Decimal(expected)


TRIP = {"km": 100, "exit_fee": 200, "km_rate": 3.5}
HOURS = {
    "worked_hours": 1.5,
    "worked_hour_rate": 76.24,
    "idle_hours": 2,
    "idle_hour_rate": 55,
}


def test_kilometres_on_dirt_have_their_own_price():
    lines = bill(**TRIP, dirt_km=12, dirt_km_rate=5)
    assert total(lines) == Decimal("470.00")
    assert [line.label for line in lines] == ["Saída", "Km excedente", "Km de terra"]


def test_everything_together():
    lines = bill(**TRIP, **HOURS, extras=[("Patins", Decimal(250))])
    assert total(lines) == Decimal("884.36")
    assert [line.label for line in lines] == [
        "Saída",
        "Km excedente",
        "Hora trabalhada",
        "Hora parada",
        "Patins",
    ]


def test_agreed_price_replaces_the_trip_and_keeps_the_extras():
    lines = bill(**TRIP, agreed=Decimal(600), extras=[("Patins", Decimal(50))])
    assert total(lines) == Decimal("650.00")


def form_of(*lines) -> FormFields:
    keys = ("base", "part", "discount", "quantity", "rate")
    return FormFields(
        fields=[{"key": key, "label": key, "type": "number"} for key in keys],
        lines=list(lines),
    )


BASE = {"kind": "fixed", "label": "Base", "amount": "base"}


def test_percentages_are_of_what_comes_before():
    commission = {"kind": "percent", "label": "Taxa", "rate": "part"}
    values = {"base": 200, "part": 10, "discount": 5}
    assert total(price(form_of(BASE, commission), values, [])) == Decimal("220.00")
    off = {"kind": "percent", "label": "Desconto", "rate": "discount", "subtract": True}
    lines = price(form_of(BASE, commission, off), values, [])
    assert total(lines) == Decimal("209.00")
    # Before anything there is nothing to take a part of
    assert total(price(form_of(commission, BASE), values, [])) == Decimal("200.00")


@pytest.mark.parametrize(
    "line",
    [
        {"kind": "fixed", "label": "x"},
        {"kind": "fixed", "label": "x", "amount": "nope"},
        {"kind": "per_unit", "label": "x", "quantity": "quantity"},
        {"kind": "formula", "label": "x", "amount": "__import__('os')"},
    ],
)
def test_lines_that_make_no_sense(line):
    with pytest.raises(ValidationError):
        form_of(line)


def test_a_line_only_uses_numbers_that_are_in_use():
    for field in ({"type": "text"}, {"type": "number", "archived": True}):
        with pytest.raises(ValidationError, match="LINE_WITHOUT_FIELD"):
            FormFields(fields=[{"key": "base", "label": "b", **field}], lines=[BASE])


def test_every_template_works():
    for template in TEMPLATES.values():
        assert template.categories
        for form in template.forms:
            assert total(price(form, {}, [])) == 0
