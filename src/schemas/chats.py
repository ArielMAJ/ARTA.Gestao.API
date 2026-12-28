import json
from datetime import datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import Field, model_validator

from src.schemas.fields import Input, Output, clean_text, text


class ChatOut(Output):
    id: UUID
    title: str
    about: str = ""
    about_name: str = ""
    updated_at: datetime
    is_writing: bool = False


class ChatPage(Output):
    items: list[ChatOut]
    count: int | None
    next: str | None = None


class MessageOut(Output):
    id: UUID
    role: Literal["user", "model"]
    text: str
    files: int
    state: Literal["writing", "done", "failed"]
    problem: str | None
    used: list[str]
    capture_id: UUID | None
    drafts: list[dict] = []
    settled: dict[int, str] = {}
    """What was already done with each draft, by its position"""
    created_at: datetime


class WholeChat(ChatOut):
    messages: list[MessageOut]


class TitleIn(Input):
    title: text(80, 1)


LONGEST_DRAFT = 30_000


def check_texts(value: Any) -> None:
    """Null characters and halves of emojis stop the database, wherever they are."""
    if isinstance(value, dict):
        check_texts([*value.keys(), *value.values()])
    elif isinstance(value, list):
        for one in value:
            check_texts(one)
    else:
        clean_text(value)


class SettledDraft(Input):
    """How a draft was when it was saved or left out, after what the person corrected.
    It is only for them to see again: nothing is saved from it."""

    kind: Literal[
        "service",
        "expense",
        "partner",
        "category",
        "form",
        "field",
        "glossary",
        "company",
        "remove",
        "restore",
        "invite",
        "uninvite",
        "role",
        "leave",
        "ticket",
    ]
    """The AI can have changed it to another one"""
    fields: Annotated[dict[str, Any], Field(max_length=60)]
    changes: Annotated[list[dict[str, Any]], Field(max_length=200)] = []
    name: text(200) = ""
    partner_name: text(200) = ""
    saved_id: UUID | None = None
    """What was made or changed with it, to open it"""

    @model_validator(mode="after")
    def is_short(self) -> "SettledDraft":
        written = json.dumps([self.fields, self.changes], allow_nan=False)
        if len(written) > LONGEST_DRAFT:
            raise ValueError("too long")
        check_texts([self.fields, self.changes])
        return self


class SettledIn(Input):
    position: Annotated[int, Field(ge=0, lt=100)]
    how: Literal["saved", "left"]
    draft: SettledDraft | None = None
