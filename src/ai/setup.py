"""
When what was said isn't a service or an expense, but how the company works from now on:
who pays, a type of service, one of its fields or a category of expense. It becomes a
draft too, in the shape that the API takes, and nothing changes until it is confirmed.
"""

import re
import unicodedata

from pydantic import ValidationError

from src.ai.office import Draft, Office, find_named, find_partner, short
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

_BASIC = (
    ReadField(label="Cliente"),
    ReadField(label="Contato", type=FieldType.PHONE),
)
_PRICE = ReadField(label="Valor", type=FieldType.MONEY)


def to_draft(draft: Draft, record: Record, office: Office) -> Draft:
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


def key_of(label: str, used: set[str]) -> str:
    plain = unicodedata.normalize("NFKD", label).encode("ascii", "ignore").decode()
    base = re.sub(r"[^a-z0-9]+", "_", plain.lower()).strip("_")[:34]
    if not base[:1].isalpha():
        base = f"f_{base}".strip("_")
    key, number = base, 2
    while key in used:
        key, number = f"{base}_{number}", number + 1
    used.add(key)
    return key


def _partner(draft: Draft, record: Record, office: Office) -> None:
    name = short(record.name or record.partner, 80)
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
        "contact": short(record.contact, 120) or (known.contact if known else ""),
        "notes": short(record.notes, 500) or (known.notes if known else ""),
        "rates": rates,
    }
    if known:
        draft.fields["id"] = str(known.id)


def _category(draft: Draft, record: Record, office: Office) -> None:
    name = short(record.name, 40)
    if name:
        draft.fields = {"label": name}


def _new_form(draft: Draft, record: Record, office: Office) -> None:
    name = short(record.name, 40)
    if not name:
        return
    base = find_named(record.form, office.forms, lambda one: one.name)
    asked = list(record.fields) if base else with_basics(record.fields)
    draft.fields = {"form": with_fields(base, asked, name)}


def with_basics(asked: list[ReadField]) -> list[ReadField]:
    """What every new type needs: who it was for, and a price."""
    labels = {field.label.casefold() for field in asked}
    fields = [one for one in _BASIC if one.label.casefold() not in labels] + asked
    has_price = any(field.type is FieldType.MONEY for field in asked)
    return fields if has_price else [*fields, _PRICE]


def _new_field(draft: Draft, record: Record, office: Office) -> None:
    form = find_named(record.form, office.forms, lambda one: one.name)
    if not form or not record.fields:
        return
    draft.fields = {
        "id": str(form.id),
        "form": with_fields(form, record.fields, form.name),
        "new": [short(field.label, 60) for field in record.fields],
    }


def with_fields(base: FormOut | None, asked: list[ReadField], name: str) -> dict:
    fields = list(base.active) if base else []
    lines = list(base.lines) if base else []
    known = {field.label.casefold() for field in fields}
    used = {field.key for field in base.fields} if base else set()
    for one in asked[:30]:
        label = short(one.label, 60)
        if not label or label.casefold() in known:
            continue
        known.add(label.casefold())
        options = [text for text in (short(o, 60) for o in one.options[:50]) if text]
        kind = one.type
        if kind is FieldType.CHOICE and not options:
            kind = FieldType.TEXT
        field = FormField(
            key=key_of(label, used),
            label=label,
            type=kind,
            unit=short(one.unit, 10),
            options=options if kind is FieldType.CHOICE else [],
        )
        fields.append(field)
        # Money that is written is part of the price
        if kind is FieldType.MONEY:
            lines.append(Line(kind=LineKind.FIXED, label=label, amount=field.key))
    icon = base.icon if base else "clipboard"
    form = FormIn(name=name, icon=icon, fields=fields, lines=lines)
    return form.model_dump(mode="json")
