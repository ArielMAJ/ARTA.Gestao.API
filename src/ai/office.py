"""What is known about a company while something is read, and what comes out of it."""

import re
from dataclasses import dataclass, field
from typing import Any

from src.ai import prompts
from src.schemas.business import PartnerOut
from src.schemas.forms import Category, FormOut


@dataclass(frozen=True)
class Office:
    """What has to be known about a company to read what it writes."""

    company: str
    forms: list[FormOut]
    categories: list[Category]
    vocabulary: str
    partners: list[PartnerOut]
    setups: tuple[str, ...] = ()
    """What this person can change about how the company works"""

    @property
    def about(self) -> str:
        return prompts.about_business(self.forms, self.categories, self.vocabulary)

    @property
    def shape(self) -> str:
        return prompts.shape_of(self.forms, self.categories, self.setups)


@dataclass(frozen=True)
class Read:
    """All that came from one photo, audio or text."""

    drafts: list["Draft"]
    heard: str = ""
    """What was said, word by word, for the person to compare"""
    asked: int = 1
    """How many times the model was asked"""


_ONLY_HERE = ("is_bare", "replaces")


@dataclass
class Draft:
    kind: str
    fields: dict[str, Any]
    """Only what was read, in the names of the API"""
    unsure: list[str] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)
    """Codes, which the app says in the language of the person"""
    partner_name: str = ""
    """Written there and not registered yet"""
    written_total: str | None = None

    changes: list[dict[str, Any]] = field(default_factory=list)
    """Of something that exists: what it was and what it will be, as in the history"""
    name: str = ""
    """Of what changes, as people know it"""

    replaces: int | None = None
    """The number of the one that waited, in the conversation, and that this corrects"""
    is_bare: bool = False
    """A service of which only the price came"""

    def as_json(self) -> dict[str, Any]:
        return {k: v for k, v in self.__dict__.items() if k not in _ONLY_HERE}


def short(text: str, longest: int) -> str:
    return re.sub(r"[\0\ud800-\udfff]", "", text).strip()[:longest].strip()


def simple(name: str) -> str:
    return re.sub(r"[^a-z0-9à-ÿ]", "", name.casefold())


def find_named[T](name: str, options: list[T], name_of) -> T | None:
    """ "Seguros Norte Assistência" is the same as "seguros norte"."""
    wanted = simple(name)
    if not wanted:
        return None
    for option in options:
        if simple(name_of(option)) == wanted:
            return option
    close = [
        option
        for option in options
        if len(known := simple(name_of(option))) > 3
        and len(wanted) > 3
        and (known in wanted or wanted in known)
    ]
    return close[0] if len(close) == 1 else None


def find_partner(name: str, partners: list[PartnerOut]) -> PartnerOut | None:
    return find_named(name, partners, lambda partner: partner.name)
