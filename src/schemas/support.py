"""The tickets, as ARTA.Support answers, and what the app sends with one."""

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field

from src.schemas.fields import Input, Output, text

Kind = Literal["image", "audio"]


class TicketOut(Output):
    id: UUID
    title: str
    status: Literal["open", "working", "solved"]
    created_at: datetime
    working_at: datetime | None
    solved_at: datetime | None
    updated_at: datetime
    has_news: bool
    is_closed: bool
    answer: str = ""


class TicketMessage(Output):
    id: UUID
    author: Literal["person", "team"]
    text: str
    files: list[Kind]
    created_at: datetime


class WholeTicket(TicketOut):
    messages: list[TicketMessage]


class SupportOut(Output):
    is_allowed: bool
    """Whether the plan of the company has support. The tickets that exist stay"""
    days: int | None
    """Working days until an answer, as the plan says"""
    tickets: list[TicketOut]


class Request(Input):
    """One that the app made, without its address after the `?` nor what was in it."""

    at: text(40)
    method: text(10)
    path: text(200)
    status: Annotated[int, Field(ge=0, le=999)]
    ms: Annotated[int, Field(ge=0, le=3_600_000)]


class DeviceIn(Input):
    """What the app knows about where the problem happened. It isn't kept here: it goes
    with the ticket. The app says that it goes."""

    page: text(200) = ""
    version: text(40) = ""
    screen: text(40) = ""
    language: text(40) = ""
    time_zone: text(60) = ""
    theme: text(20) = ""
    network: text(40) = ""
    is_installed: bool = False
    is_touch: bool = False
    errors: Annotated[list[text(400)], Field(max_length=20)] = []
    requests: Annotated[list[Request], Field(max_length=30)] = []
