from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field

from src.schemas.fields import Input, Output, text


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


class SettledIn(Input):
    position: Annotated[int, Field(ge=0, lt=100)]
    how: Literal["saved", "left"]
