"""Compares what was read with what is really there, field by field."""

import re
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from src.ai.capture import Draft
from src.schemas.forms import FormOut
from src.services import pricing


@dataclass
class Score:
    right: dict[str, int] = field(default_factory=dict)
    all: dict[str, int] = field(default_factory=dict)
    mistakes: list[str] = field(default_factory=list)
    unnoticed: int = 0
    """Wrong and with no warning for who confirms it. The one that matters the most"""

    def add(self, name: str, is_right: bool, mistake: str = "", warned=False) -> None:
        self.all[name] = self.all.get(name, 0) + 1
        self.right[name] = self.right.get(name, 0) + is_right
        if not is_right:
            self.mistakes.append(f"{name}: {mistake}")
            self.unnoticed += not warned

    @property
    def share(self) -> float:
        return sum(self.right.values()) / max(1, sum(self.all.values()))


def _plain(value: Any) -> str:
    text = str(value).strip().casefold()
    try:
        return f"{Decimal(text).normalize():f}"
    except ArithmeticError:
        return re.sub(r"[^\w]", "", text)


def total_of(draft: Draft, forms: list[FormOut]) -> str:
    if draft.kind == "expense":
        return draft.fields["amount"]
    form = next(one for one in forms if str(one.id) == draft.fields["form_id"])
    extras = [(one["name"], Decimal(one["amount"])) for one in draft.fields["extras"]]
    agreed = draft.fields.get("agreed_total")
    lines = pricing.price(
        form, draft.fields["values"], extras, Decimal(agreed) if agreed else None
    )
    return f"{pricing.total(lines):.2f}"


def _facts(draft: Draft, forms: list[FormOut]) -> dict[str, Any]:
    names = {str(form.id): form.name for form in forms}
    fields = draft.fields
    return {
        "kind": draft.kind,
        "form": names.get(fields.get("form_id", "")),
        "date": fields["date"],
        "status": fields.get("status"),
        "category": fields.get("category"),
        "partner": "partner_id" in fields,
        "total": total_of(draft, forms),
        "extras": [one["amount"] for one in fields.get("extras", [])],
        "problems": draft.problems,
    }


def compare(
    score: Score, expected: list[dict[str, Any]], drafts: list[Draft], forms
) -> None:
    score.add(
        "records", len(expected) == len(drafts), f"{len(drafts)} of {len(expected)}"
    )
    for wanted, draft in zip(expected, drafts, strict=False):
        facts = _facts(draft, forms)
        warned = bool(draft.problems)
        for name, value in wanted.items():
            if name == "values":
                continue
            options = value if name == "category" and isinstance(value, list) else None
            is_right = facts[name] in options if options else facts[name] == value
            score.add(name, is_right, f"{facts[name]!r} is {value!r}", warned)
        for key, value in wanted.get("values", {}).items():
            read = draft.fields["values"].get(key, "")
            score.add(
                key,
                _plain(read) == _plain(value),
                f"{read!r} is {value!r}",
                warned or key in draft.unsure,
            )
