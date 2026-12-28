from datetime import datetime
from enum import StrEnum
from typing import Any
from uuid import UUID

from src.schemas.fields import Output


class Module(StrEnum):
    """The parts of the app, to filter by"""

    SERVICES = "services"
    EXPENSES = "expenses"
    PARTNERS = "partners"
    TEAM = "team"
    FORMS = "forms"
    SETTINGS = "settings"
    CONNECTIONS = "connections"
    LOGINS = "logins"


class Action(StrEnum):
    CREATED = "created"
    CHANGED = "changed"
    DELETED = "deleted"
    """Put away. It can come back"""
    RESTORED = "restored"
    INVITED = "invited"
    CANCELLED = "cancelled"
    """An invitation"""
    JOINED = "joined"
    REMOVED = "removed"
    LEFT = "left"
    LOGGED_IN = "logged_in"
    SHARED = "shared"
    EXPORTED = "exported"
    VISITED = "visited"
    """Who takes care of the platform opened the app as this person"""


class EventOut(Output):
    id: UUID
    person_id: int
    person_name: str = ""
    module: Module
    action: Action
    target_id: str
    target: str
    details: dict[str, Any]
    source: str
    created_at: datetime
    can_restore: bool = False
    by_support: bool = False
    """It was who takes care of the platform, in the name of the person"""


class HistoryPage(Output):
    items: list[EventOut]
    count: int | None
    next: str | None = None
