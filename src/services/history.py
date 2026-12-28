"""
What the people of a company did in it: who, when and what changed. It is written in the
same transaction as the change, so one never exists without the other.
"""

from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import date, timedelta
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from src.database.engine import tenant
from src.database.models import Event, Expense, Form, Partner, Person, Service
from src.schemas.history import Action, EventOut, HistoryPage, Module
from src.services import plans
from src.services.access import Member
from src.services.visits import BY_SUPPORT, is_visit
from src.utils import cursor
from src.utils.enums import Role, Source

PAGE = 50
ORDER = (Event.created_at, Event.id)
LONGEST = 200

_CAN_BE_BACK = {
    Module.SERVICES: Service.deleted_at,
    Module.EXPENSES: Expense.deleted_at,
    Module.PARTNERS: Partner.archived_at,
}


_said_by: ContextVar[Source] = ContextVar("source", default=Source.MANUAL)


@contextmanager
def said_by(source: Source) -> Iterator[None]:
    """All that is recorded inside came from this place."""
    token = _said_by.set(source)
    try:
        yield
    finally:
        _said_by.reset(token)


def _short(value: Any) -> Any:
    if value is None or isinstance(value, bool):
        return value
    return str(value)[:LONGEST]


def change(field: str, before: Any, after: Any, label: str = "", kind: str = "text"):
    """`label` is for the fields that the company made. The app names the others."""
    return {
        "field": field,
        "label": label,
        "type": kind,
        "before": _short(before),
        "after": _short(after),
    }


def changes(before: dict[str, Any], after: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        change(name, before.get(name), value)
        for name, value in after.items()
        if before.get(name) != value
    ]


def record(
    db: AsyncSession,
    member: Member,
    module: Module,
    action: Action,
    target_id: object = "",
    target: str = "",
    source: Source = Source.MANUAL,
    **details: Any,
) -> None:
    # Who takes care of the platform isn't of the company. Its visits are kept apart
    if member.role is not Role.PLATFORM:
        write(
            db,
            member.company_id,
            member.person_id,
            module,
            action,
            target_id,
            target,
            source,
            **details,
        )


def write(
    db: AsyncSession,
    company_id: UUID,
    person_id: int,
    module: Module,
    action: Action,
    target_id: object = "",
    target: str = "",
    source: Source = Source.MANUAL,
    **details: Any,
) -> None:
    db.add(
        Event(
            id=uuid4(),
            company_id=company_id,
            person_id=person_id,
            module=module,
            action=action,
            target_id=str(target_id),
            target=target[:LONGEST],
            source=_said_by.get() if source is Source.MANUAL else source,
            details={k: v for k, v in details.items() if v not in (None, "", [])}
            | ({BY_SUPPORT: True} if is_visit.get() else {}),
        )
    )


async def events(
    member: Member,
    offset: int = 0,
    *,
    after: str = "",
    limit: int = PAGE,
    module: Module | None = None,
    action: Action | None = None,
    person_id: int | None = None,
    start: date | None = None,
    end: date | None = None,
) -> HistoryPage:
    where = []
    if module:
        where.append(Event.module == module)
    if action:
        where.append(Event.action == action)
    if person_id:
        where.append(Event.person_id == person_id)
    day = func.date(func.timezone("America/Sao_Paulo", Event.created_at))
    if start:
        where.append(day >= start)
    if end:
        where.append(day <= end)
    # The older ones are also taken away little by little, by the database
    if (days := await plans.history_days(member)) is not None:
        where.append(Event.created_at > func.now() - timedelta(days=days))
    async with tenant(member.company_id) as db:
        rows = list(
            await db.execute(
                select(Event, Person.name)
                .join(Person, Person.id == Event.person_id)
                .where(*where, *(cursor.after(ORDER, after) if after else []))
                .order_by(*(column.desc() for column in ORDER))
                .limit(limit + 1)
                .offset(offset)
            )
        )
        has_more = len(rows) > limit
        items = []
        for event, name in rows[:limit]:
            out = EventOut.model_validate(event)
            out.person_name = name
            out.by_support = bool(out.details.pop(BY_SUPPORT, False))
            items.append(out)
        away = await _away(db, items)
        for item in items:
            item.can_restore = (
                member.can_write
                and item.action is Action.DELETED
                and (item.module, item.target_id) in away
            )
        following = (
            cursor.make(items[-1].created_at, items[-1].id) if has_more else None
        )
        if after:
            return HistoryPage(items=items, count=None, next=following)
        count = await db.scalar(select(func.count()).select_from(Event).where(*where))
        return HistoryPage(items=items, count=count or 0, next=following)


async def _away(db: AsyncSession, items: Iterable[EventOut]) -> set[tuple[Module, str]]:
    """Of the ones that were deleted, the ones that still are."""
    found: set[tuple[Module, str]] = set()
    deleted = [item for item in items if item.action is Action.DELETED]
    for module, column in _CAN_BE_BACK.items():
        ids = {UUID(item.target_id) for item in deleted if item.module is module}
        if ids:
            model = column.class_
            still = await db.scalars(
                select(model.id).where(model.id.in_(ids), column.is_not(None))
            )
            found |= {(module, str(one)) for one in still}
    ids = {UUID(item.target_id) for item in deleted if item.module is Module.FORMS}
    if ids:
        still = await db.scalars(select(Form.id).where(Form.id.in_(ids), Form.archived))
        found |= {(Module.FORMS, str(one)) for one in still}
    return found
