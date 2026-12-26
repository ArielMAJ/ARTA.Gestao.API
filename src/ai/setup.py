"""
When what was said isn't a service or an expense, but how the company works from now on:
who pays, a type of service, one of its fields or a category of expense. It becomes a
draft too, in the shape that the API takes, and nothing changes until it is confirmed.
"""

import re
import unicodedata
from typing import TYPE_CHECKING

from pydantic import ValidationError

from src.ai.reading import ReadField, Record
from src.schemas.forms import (
    FieldType,
    FormField,
    FormIn,
    FormOut,
    Line,
    LineKind,
    read_value,
)

if TYPE_CHECKING:
    from src.ai.capture import Draft, Office

_BASIC = (
    ReadField(label="Cliente"),
    ReadField(label="Contato", type=FieldType.PHONE),
)
_PRICE = ReadField(label="Valor", type=FieldType.MONEY)


def to_draft(draft: "Draft", record: Record, office: "Office") -> "Draft":
    """Without fields when there is nothing in it that can be used."""
    fill = {
        "partner": _partner,
        "category": _category,
        "form": _new_form,
        "field": _new_field,
    }
    try:
        fill[draft.kind](draft, record, office)
    except ValidationError:
        draft.fields = {}
    return draft


def _clean(text: str, longest: int) -> str:
    return re.sub(r"[\0\ud800-\udfff]", "", text).strip()[:longest].strip()


def _key(label: str, used: set[str]) -> str:
    plain = unicodedata.normalize("NFKD", label).encode("ascii", "ignore").decode()
    base = re.sub(r"[^a-z0-9]+", "_", plain.lower()).strip("_")[:34]
    if not base[:1].isalpha():
        base = f"f_{base}".strip("_")
    key, number = base, 2
    while key in used:
        key, number = f"{base}_{number}", number + 1
    used.add(key)
    return key


def _partner(draft: "Draft", record: Record, office: "Office") -> None:
    from src.ai.capture import find_named, find_partner

    name = _clean(record.name or record.partner, 80)
    if not name:
        return
    known = find_partner(name, office.partners)
    rates = {
        str(form): dict(prices)
        for form, prices in (known.rates if known else {}).items()
    }
    form = find_named(record.form, office.forms, lambda one: one.name)
    # What wasn't said is of every type that has the same field
    for one in [form] if form else office.forms:
        for field in one.active:
            if field.from_partner and field.key in record.values:
                try:
                    value = read_value(field, record.values[field.key])
                except ValueError:
                    draft.unsure.append(field.key)
                    continue
                if value is not None:
                    rates.setdefault(str(one.id), {})[field.key] = str(value)
    draft.fields = {
        "name": known.name if known else name,
        "contact": _clean(record.contact, 120) or (known.contact if known else ""),
        "notes": _clean(record.notes, 500) or (known.notes if known else ""),
        "rates": rates,
    }
    if known:
        draft.fields["id"] = str(known.id)


def _category(draft: "Draft", record: Record, office: "Office") -> None:
    name = _clean(record.name, 40)
    if name:
        draft.fields = {"label": name}


def _new_form(draft: "Draft", record: Record, office: "Office") -> None:
    from src.ai.capture import find_named

    name = _clean(record.name, 40)
    if not name:
        return
    base = find_named(record.form, office.forms, lambda one: one.name)
    asked = list(record.fields)
    if not base:
        labels = {field.label.casefold() for field in asked}
        asked = [one for one in _BASIC if one.label.casefold() not in labels] + asked
        if not any(field.type is FieldType.MONEY for field in asked):
            asked.append(_PRICE)
    draft.fields = {"form": _with(base, asked, name)}


def _new_field(draft: "Draft", record: Record, office: "Office") -> None:
    from src.ai.capture import find_named

    form = find_named(record.form, office.forms, lambda one: one.name)
    if not form or not record.fields:
        return
    draft.fields = {
        "id": str(form.id),
        "form": _with(form, record.fields, form.name),
        "new": [_clean(field.label, 60) for field in record.fields],
    }


def _with(base: FormOut | None, asked: list[ReadField], name: str) -> dict:
    fields = list(base.active) if base else []
    lines = list(base.lines) if base else []
    known = {field.label.casefold() for field in fields}
    used = {field.key for field in base.fields} if base else set()
    for one in asked[:30]:
        label = _clean(one.label, 60)
        if not label or label.casefold() in known:
            continue
        known.add(label.casefold())
        options = [text for text in (_clean(o, 60) for o in one.options[:50]) if text]
        kind = one.type
        if kind is FieldType.CHOICE and not options:
            kind = FieldType.TEXT
        field = FormField(
            key=_key(label, used),
            label=label,
            type=kind,
            unit=_clean(one.unit, 10),
            options=options if kind is FieldType.CHOICE else [],
        )
        fields.append(field)
        # Money that is written is part of the price
        if kind is FieldType.MONEY:
            lines.append(Line(kind=LineKind.FIXED, label=label, amount=field.key))
    icon = base.icon if base else "clipboard"
    form = FormIn(name=name, icon=icon, fields=fields, lines=lines)
    return form.model_dump(mode="json")
