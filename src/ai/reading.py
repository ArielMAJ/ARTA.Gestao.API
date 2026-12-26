"""
What the model is asked to answer when it reads a page. The fields are the ones that the
company chose in its forms, so each company has its own schema.
"""

from collections.abc import Iterable
from typing import Any

from pydantic import BaseModel, Field, ValidationError

from src.ai.prompts import PREFIX
from src.schemas.forms import Category, FieldType, FormOut
from src.utils.enums import ServiceStatus


class ReadExtra(BaseModel):
    name: str
    amount: float


class ReadField(BaseModel):
    label: str
    type: FieldType = FieldType.TEXT
    unit: str = ""
    options: list[str] = []


SETUP_KINDS = ("partner", "category", "form", "field")
"""Not something that happened, but how the company works from now on"""


class Record(BaseModel):
    """One service, one expense or one setting, before any of it is trusted."""

    kind: str
    form: str = ""
    date: str = ""
    status: ServiceStatus | None = None
    partner: str = ""
    written_total: float | None = None
    extras: list[ReadExtra] = []
    unsure: list[str] = []
    notes: str = ""
    category: str = ""
    supplier: str = ""
    description: str = ""
    name: str = ""
    contact: str = ""
    fields: list[ReadField] = []
    values: dict[str, Any] = Field({}, exclude=True)
    """The fields of the form"""


_OWN = set(Record.model_fields) - {"values"}
_TYPES = {
    FieldType.NUMBER: "number",
    FieldType.MONEY: "number",
    FieldType.YES_NO: "boolean",
}


def to_record(raw: dict[str, Any]) -> Record | None:
    """None when it isn't a record at all."""
    own = {k: v for k, v in raw.items() if k in _OWN and v is not None}
    nested = raw.get("values")
    # Without the prefix, or inside of another one, it is still what was read
    all_of = {**raw, **(nested if isinstance(nested, dict) else {})}
    values = {
        key.removeprefix(PREFIX): value
        for key, value in all_of.items()
        if key not in _OWN and key != "values" and value not in (None, "")
    }
    while True:
        try:
            record = Record(**own, values=values)
            break
        except ValidationError as error:
            # One wrong field isn't a reason to lose the others
            wrong = {str(problem["loc"][0]) for problem in error.errors()}
            if not wrong & own.keys():
                return None
            own = {k: v for k, v in own.items() if k not in wrong}
    record.unsure = [name.removeprefix(PREFIX) for name in record.unsure]
    return record


def _one_of(names: Iterable[str]) -> dict[str, Any]:
    return {"type": "string", "enum": list(dict.fromkeys(names))}


def _text(description: str) -> dict[str, Any]:
    return {"type": "string", "description": description}


_SETUP: dict[str, Any] = {
    "name": _text("O nome do que é cadastrado: pagador, categoria ou tipo de serviço"),
    "contact": _text("Telefone ou email do pagador"),
    "fields": {
        "type": "array",
        "description": "Campos novos de um tipo de serviço",
        "items": {
            "type": "object",
            "properties": {
                "label": _text(""),
                "type": _one_of(FieldType),
                "unit": _text(""),
                "options": {"type": "array", "items": {"type": "string"}},
            },
            "required": ["label", "type"],
        },
    },
}


def answer_schema(
    forms: list[FormOut],
    categories: list[Category],
    setups: Iterable[str] = (),
) -> dict[str, Any]:
    """In the part of JSON Schema that every provider takes."""
    properties: dict[str, Any] = {
        "kind": _one_of(["service", "expense", *setups, "request"]),
        "form": _one_of(form.name for form in forms),
        "date": _text("AAAA-MM-DD"),
        "status": _one_of(ServiceStatus),
        "partner": _text("Quem paga pelo serviço"),
        "written_total": {
            "type": "number",
            "description": "O total como está escrito, sem calcular",
        },
        "extras": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"name": _text(""), "amount": {"type": "number"}},
                "required": ["name", "amount"],
            },
        },
        "unsure": {
            "type": "array",
            "items": {"type": "string"},
            "description": "Nomes dos campos difíceis de ler ou deduzidos",
        },
        "notes": _text("O que não coube nos outros campos"),
        "category": _one_of(category.key for category in categories),
        "supplier": _text("Onde foi a despesa"),
        "description": _text("O que é a despesa"),
    }
    if setups:
        properties |= _SETUP
    for form in forms:
        for field in form.active:
            known = properties.get(PREFIX + field.key)
            if known:
                known["description"] += f"; {form.name}: {field.label}"
                continue
            about = [f"{form.name}: {field.label}", field.unit, field.help]
            one: dict[str, Any] = {
                "type": _TYPES.get(field.type, "string"),
                "description": ". ".join(filter(None, about)),
            }
            if field.type is FieldType.CHOICE:
                one["enum"] = field.options
            if field.type is FieldType.DATE:
                one["description"] += ". AAAA-MM-DD"
            properties[PREFIX + field.key] = one
    return {
        "type": "object",
        "properties": {
            "records": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": properties,
                    "required": ["kind"],
                },
            }
        },
        "required": ["records"],
    }
