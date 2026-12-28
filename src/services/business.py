"""
Services, expenses and partners. Postgres separates the companies. Here is what each
person sees inside of one: `visible_services` and `visible_expenses` are the only places
that say it.
"""

import csv
import io
import re
from collections.abc import AsyncIterator
from datetime import date, timedelta
from decimal import Decimal
from uuid import UUID, uuid4

from sqlalchemy import ColumnElement, Select, and_, delete, func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from src.database.engine import system, tenant
from src.database.models import (
    DraftReview,
    Expense,
    Form,
    KeptDrafts,
    Membership,
    Partner,
    Person,
    Service,
    ServiceShare,
)
from src.exceptions.errors import ApiError, Conflict, Forbidden, NotFound
from src.schemas.business import (
    ExpenseIn,
    ExpenseOut,
    ExpensePage,
    MonthTotal,
    Overview,
    PartnerIn,
    PartnerOut,
    PriceIn,
    ServiceDetails,
    ServiceIn,
    ServiceOut,
    ServicePage,
    Slice,
)
from src.schemas.forms import FieldType, read_values
from src.schemas.history import Action, Module
from src.schemas.plans import DeletedOut
from src.services import forms, history, plans, pricing
from src.services.access import Member
from src.utils import cursor, plate
from src.utils.enums import ServiceStatus, Source

PAGE = 50
MOST = 100
SERVICES_ORDER = (Service.date, Service.created_at, Service.id)
EXPENSES_ORDER = (Expense.date, Expense.created_at, Expense.id)
HISTORY_MONTHS = 6
NOTHING = Decimal("0.00")
MAX_TOTAL = Decimal(100_000_000)
RESTORABLE_FOR = timedelta(days=30)
"""What was deleted and can still come back"""


def visible_services(member: Member) -> ColumnElement[bool]:
    mine = and_(Service.company_id == member.company_id, Service.deleted_at.is_(None))
    if member.role.sees_everything:
        return mine
    shared = select(ServiceShare.service_id).where(
        ServiceShare.person_id == member.person_id
    )
    return and_(
        mine, or_(Service.created_by == member.person_id, Service.id.in_(shared))
    )


def visible_expenses(member: Member) -> ColumnElement[bool]:
    mine = and_(Expense.company_id == member.company_id, Expense.deleted_at.is_(None))
    if member.role.sees_everything:
        return mine
    return and_(mine, Expense.created_by == member.person_id)


def _can_edit(member: Member, created_by: int) -> bool:
    """What was only shared with someone is to look at."""
    if not member.can_write:
        return False
    return member.role.sees_everything or created_by == member.person_id


# Partners


async def partners(member: Member) -> list[PartnerOut]:
    async with tenant(member.company_id) as db:
        found = await db.scalars(select(Partner).order_by(func.lower(Partner.name)))
        return [PartnerOut.model_validate(partner) for partner in found]


async def save_partner(
    member: Member, new: PartnerIn, partner_id: UUID | None = None
) -> PartnerOut:
    values = new.model_dump(mode="json")
    allowed = None if partner_id else await plans.limit(member, "payers")
    try:
        async with tenant(member.company_id) as db:
            if partner_id:
                partner = await _find(db, Partner, Partner.id == partner_id)
                before = {name: getattr(partner, name) for name in values}
                for field, value in values.items():
                    setattr(partner, field, value)
                changed = history.changes(before, values)
                if any(before[name] != values[name] for name in values):
                    history.record(
                        db,
                        member,
                        Module.PARTNERS,
                        Action.CHANGED,
                        partner.id,
                        partner.name,
                        changes=[
                            # A table of prices is too much to show
                            {**one, "before": None, "after": None}
                            if one["field"] == "rates"
                            else one
                            for one in changed
                        ],
                    )
            else:
                await plans.make_room(db, member.company_id, "payers", allowed)
                partner = Partner(id=uuid4(), company_id=member.company_id, **values)
                db.add(partner)
                history.record(
                    db,
                    member,
                    Module.PARTNERS,
                    Action.CREATED,
                    partner.id,
                    partner.name,
                )
            await db.flush()
            await db.refresh(partner)
            return PartnerOut.model_validate(partner)
    except IntegrityError:
        raise Conflict("There is one with this name.", code="NAME_IN_USE") from None


async def archive_partner(member: Member, partner_id: UUID, archived: bool) -> None:
    """It leaves the lists, and its services stay as they are."""
    allowed = None if archived else await plans.limit(member, "payers")
    async with tenant(member.company_id) as db:
        partner = await _find(db, Partner, Partner.id == partner_id)
        if archived is (partner.archived_at is not None):
            return
        if not archived:
            await plans.make_room(db, member.company_id, "payers", allowed)
        partner.archived_at = func.now() if archived else None  # type: ignore
        action = Action.DELETED if archived else Action.RESTORED
        history.record(db, member, Module.PARTNERS, action, partner.id, partner.name)


# Services


def _service_rows() -> Select:
    return (
        select(Service, Partner.name, Person.name, Form.name)
        .join(Form, Form.id == Service.form_id)
        .outerjoin(Partner, Partner.id == Service.partner_id)
        .join(Person, Person.id == Service.created_by)
    )


def _service_out(member: Member, row, kind: type[ServiceOut] = ServiceOut):
    service, partner_name, person_name, form_name = row
    out = kind.model_validate(service)
    out.partner_name = partner_name or ""
    out.created_by_name = person_name
    out.form_name = form_name
    out.can_edit = _can_edit(member, service.created_by)
    return out


def _between(column, start: date | None, end: date | None) -> list:
    return [
        *([column >= start] if start else []),
        *([column <= end] if end else []),
    ]


_ACCENTS = "áàâãäéèêëíìîïóòôõöúùûüçñ"
_PLAIN = "aaaaaeeeeiiiiooooouuuucn"
_MOST_WORDS = 10


def _words(search: str) -> list[str]:
    """People describe things in any order, and without the accents."""
    plain = search.lower().translate(str.maketrans(_ACCENTS, _PLAIN))
    return plain.split()[:_MOST_WORDS]


def _contains(word: str, *columns) -> ColumnElement[bool]:
    return or_(
        *(
            func.translate(func.lower(column), _ACCENTS, _PLAIN).contains(
                word, autoescape=True
            )
            for column in columns
        )
    )


def _amount(word: str) -> Decimal | None:
    """ "1.250,00", "1250" and "1250.00" are the same."""
    text = word.removeprefix("r$")
    if "," in text or re.fullmatch(r"\d{1,3}(\.\d{3})+", text):
        text = text.replace(".", "").replace(",", ".")
    return Decimal(text) if re.fullmatch(r"\d{1,9}(\.\d{1,2})?", text) else None


def _costs(column, low: Decimal | None, high: Decimal | None) -> list:
    return [
        *([column >= low] if low is not None else []),
        *([column <= high] if high is not None else []),
    ]


def _service_filters(
    member: Member,
    *,
    start: date | None = None,
    end: date | None = None,
    status: ServiceStatus | None = None,
    partner_id: UUID | None = None,
    form_id: UUID | None = None,
    search: str = "",
    low: Decimal | None = None,
    high: Decimal | None = None,
) -> list:
    filters = [visible_services(member), *_between(Service.date, start, end)]
    if status:
        filters.append(Service.status == status)
    if partner_id:
        filters.append(Service.partner_id == partner_id)
    if form_id:
        filters.append(Service.form_id == form_id)
    filters += _costs(Service.total, low, high)
    # A plate can be written with or without a hyphen or a space
    cleaned = plate.clean(search)
    if search and plate.is_valid(cleaned):
        return [*filters, _contains(cleaned.lower(), Service.search)]
    for word in _words(search):
        either = [
            _contains(word, Service.search, Partner.name),
            Service.form_id.in_(select(Form.id).where(_contains(word, Form.name))),
        ]
        if plate.is_valid(own := plate.clean(word)):
            either.append(_contains(own.lower(), Service.search))
        if (amount := _amount(word)) is not None:
            either.append(Service.total == amount)
        filters.append(or_(*either))
    return filters


async def _page(
    db: AsyncSession, query: Select, order: tuple, offset: int, after: str, limit: int
) -> tuple[list, str | None]:
    """The newest first, and where to go on when there are more."""
    if after:
        query = query.where(*cursor.after(order, after))
    query = query.order_by(*(column.desc() for column in order))
    rows = list(await db.execute(query.limit(limit + 1).offset(offset)))
    if len(rows) <= limit:
        return rows, None
    last = rows[limit - 1][0]
    return rows[:limit], cursor.make(*(getattr(last, one.key) for one in order))


async def services(
    member: Member, offset: int = 0, *, after: str = "", limit: int = PAGE, **filters
) -> ServicePage:
    where = _service_filters(member, **filters)
    async with tenant(member.company_id) as db:
        rows, following = await _page(
            db, _service_rows().where(*where), SERVICES_ORDER, offset, after, limit
        )
        items = [_service_out(member, row) for row in rows]
        if after:
            return ServicePage(items=items, count=None, total=None, next=following)
        count, amount = (
            await db.execute(
                select(
                    func.count(),
                    func.sum(Service.total).filter(
                        Service.status != ServiceStatus.CANCELLED
                    ),
                )
                .select_from(Service)
                .outerjoin(Partner, Partner.id == Service.partner_id)
                .where(*where)
            )
        ).one()
        return ServicePage(
            items=items, count=count, total=amount or NOTHING, next=following
        )


async def service(member: Member, service_id: UUID) -> ServiceDetails:
    async with tenant(member.company_id) as db:
        return await _details(db, member, service_id)


async def _details(
    db: AsyncSession, member: Member, service_id: UUID
) -> ServiceDetails:
    row = (
        await db.execute(
            _service_rows().where(Service.id == service_id, visible_services(member))
        )
    ).one_or_none()
    if not row:
        raise NotFound()
    out = _service_out(member, row, ServiceDetails)
    if out.can_edit:
        shares = await db.scalars(
            select(ServiceShare.person_id).where(ServiceShare.service_id == service_id)
        )
        out.shared_with = list(shares)
    return out


async def price(
    db: AsyncSession, new: PriceIn, before: Service | None = None
) -> dict[str, object]:
    """Checks what was written against the form of the company, and makes the bill."""
    form = await forms.find(db, new.form_id)
    definition = forms.fields_of(form)
    is_same = before is not None and before.form_id == form.id
    if form.archived and not is_same:
        raise ApiError("This form isn't used anymore.", code="FORM_ARCHIVED")
    sent = dict(new.values)
    for field in definition.fields:
        if field.archived and is_same and field.key not in sent:
            sent[field.key] = before.values.get(field.key)  # type: ignore[union-attr]
        elif field.default and not field.archived and before is None:
            # Empty is a choice. Not saying anything isn't
            sent.setdefault(field.key, field.default)
    values, problems = read_values(definition, sent)
    if problems:
        raise ApiError(
            "Check the fields.", code="WRONG_INPUT", status=422, fields=problems
        )
    extras = [(extra.name, extra.amount) for extra in new.extras]
    lines = pricing.price(definition, values, extras, new.agreed_total)
    total = pricing.total(lines)
    if not 0 <= total <= MAX_TOTAL:
        raise ApiError("The total makes no sense.", code="BAD_TOTAL", status=422)
    return {
        "form_id": form.id,
        "values": values,
        "extras": [extra.model_dump(mode="json") for extra in new.extras],
        "agreed_total": new.agreed_total,
        "lines": [
            {k: None if v is None else str(v) for k, v in line.__dict__.items()}
            for line in lines
        ],
        "total": total,
    }


async def quote(member: Member, new: PriceIn) -> dict[str, object]:
    async with tenant(member.company_id) as db:
        return await price(db, new)


async def _columns(
    db: AsyncSession, new: ServiceIn, before: Service | None = None
) -> dict[str, object]:
    if new.partner_id:
        await _find(db, Partner, Partner.id == new.partner_id)
    priced = await price(db, new, before)
    await _refuse_empty(db, new, priced)
    written = [str(v) for v in priced["values"].values() if v is not True]  # type: ignore
    return {
        **priced,
        "status": new.status,
        "date": new.date,
        "partner_id": new.partner_id,
        "notes": new.notes,
        "search": " \n".join([*written, *(e.name for e in new.extras), new.notes]),
    }


async def _refuse_empty(
    db: AsyncSession, new: ServiceIn, priced: dict[str, object]
) -> None:
    """Something has to say which service it was, and how much it costs."""
    form = forms.fields_of(await forms.find(db, new.form_id))
    prices = {key for line in form.lines for key in line.uses}
    values: dict = priced["values"]  # type: ignore[assignment]
    says_which = any(
        field.key in values
        and field.key not in prices
        and not field.type.is_number
        and field.type is not FieldType.YES_NO
        and values[field.key] != field.default
        for field in form.fields
    )
    if not (new.partner_id or new.notes or says_which):
        raise ApiError(
            "Say who pays, the customer or what it was.", code="NO_LABEL", status=422
        )
    _require_price(new.status, priced["total"], new.agreed_total)


def _require_price(status: str, total: object, agreed: Decimal | None) -> None:
    """One that is scheduled can still not have it. Free is a closed price of zero."""
    if status in (ServiceStatus.SCHEDULED, ServiceStatus.CANCELLED):
        return
    if not total and agreed is None:
        raise ApiError("Fill in the price.", code="NO_PRICE", status=422)


async def _name_of(db: AsyncSession, service: Service) -> str:
    """As people recognize it in the history: "Guincho · Seguros Norte · ABC1D23"."""
    form = await forms.find(db, service.form_id)
    partner = (
        await db.scalar(select(Partner.name).where(Partner.id == service.partner_id))
        if service.partner_id
        else None
    )
    listed = [
        str(service.values[field["key"]])
        for field in form.fields
        if field.get("in_list") and isinstance(service.values.get(field["key"]), str)
    ]
    return " · ".join(filter(None, [form.name, partner, *listed[:2]]))


async def _snapshot(db: AsyncSession, service: Service) -> dict[str, dict]:
    """What the history compares, by field."""
    form = await forms.find(db, service.form_id)
    partner = await db.scalar(
        select(Partner.name).where(Partner.id == service.partner_id)
    )
    extras = ", ".join(f"{e['name']} {e['amount']}" for e in service.extras)
    own = {
        "form": (form.name, "text"),
        "status": (str(service.status), "status"),
        "date": (service.date.isoformat(), "date"),
        "partner": (partner, "text"),
        "agreed_total": (service.agreed_total, "money"),
        "extras": (extras or None, "text"),
        "notes": (service.notes or None, "text"),
        "total": (service.total, "money"),
    }
    found = {
        name: {"value": None if value is None else str(value), "kind": kind}
        for name, (value, kind) in own.items()
    }
    for field in form.fields:
        found[f"f_{field['key']}"] = {
            "value": service.values.get(field["key"]),
            "kind": field["type"],
            "label": field["label"],
        }
    return found


def _compare(before: dict[str, dict], after: dict[str, dict]) -> list[dict]:
    changed = []
    for name in dict.fromkeys([*before, *after]):
        old, new = before.get(name, {}), after.get(name, {})
        if old.get("value") != new.get("value"):
            about = new or old
            label, kind = about.get("label", ""), about["kind"]
            changed.append(
                history.change(name, old.get("value"), new.get("value"), label, kind)
            )
    return changed


async def create_service(
    member: Member, new: ServiceIn, source: Source = Source.MANUAL
) -> ServiceDetails:
    source = Source.CAPTURE if new.capture else source
    allowed = await plans.limit(member, "records")
    async with tenant(member.company_id) as db:
        await plans.make_room(db, member.company_id, "records", allowed)
        created = Service(
            id=uuid4(),
            company_id=member.company_id,
            created_by=member.person_id,
            source=source,
            **await _columns(db, new),
        )
        db.add(created)
        await db.flush()
        if new.capture:
            await _review(db, member, new.capture, _flat(new.model_dump(mode="json")))
        await _tell(db, member, created, Action.CREATED, source)
        return await _details(db, member, created.id)


async def _tell(
    db: AsyncSession,
    member: Member,
    service: Service,
    action: Action,
    source: Source = Source.MANUAL,
    **details: object,
) -> None:
    history.record(
        db,
        member,
        Module.SERVICES,
        action,
        service.id,
        await _name_of(db, service),
        source,
        total=str(service.total),
        date=service.date.isoformat(),
        **details,
    )


class _OnlyLooking(Exception):
    """Ends a transaction without keeping what it did."""

    def __init__(self, changes: list[dict]) -> None:
        self.changes = changes


async def _put_service(
    db: AsyncSession, member: Member, service_id: UUID, new: ServiceIn
) -> tuple[Service, list[dict]]:
    found = await _editable_service(db, member, service_id)
    before = await _snapshot(db, found)
    for field, value in (await _columns(db, new, found)).items():
        setattr(found, field, value)
    await db.flush()
    return found, _compare(before, await _snapshot(db, found))


async def preview_service(
    member: Member, service_id: UUID, new: ServiceIn
) -> list[dict]:
    """What would change, with every check of really changing it."""
    try:
        async with tenant(member.company_id) as db:
            _, changed = await _put_service(db, member, service_id, new)
            raise _OnlyLooking(changed)
    except _OnlyLooking as looked:
        return looked.changes


async def service_name(member: Member, service_id: UUID) -> str:
    async with tenant(member.company_id) as db:
        found = await _find(
            db, Service, Service.id == service_id, visible_services(member)
        )
        return await _name_of(db, found)


async def preview_new(member: Member, new: ServiceIn) -> dict[str, object]:
    async with tenant(member.company_id) as db:
        return await _columns(db, new)


async def change_service(
    member: Member, service_id: UUID, new: ServiceIn
) -> ServiceDetails:
    async with tenant(member.company_id) as db:
        found, changed = await _put_service(db, member, service_id, new)
        if changed:
            await _tell(db, member, found, Action.CHANGED, changes=changed)
        return await _details(db, member, service_id)


async def change_status(
    member: Member,
    service_id: UUID,
    status: ServiceStatus,
    source: Source = Source.MANUAL,
) -> ServiceDetails:
    async with tenant(member.company_id) as db:
        found = await _editable_service(db, member, service_id)
        if found.status != status:
            _require_price(status, found.total, found.agreed_total)
            changed = history.change("status", found.status, status, kind="status")
            found.status = status
            await db.flush()
            await _tell(db, member, found, Action.CHANGED, source, changes=[changed])
        return await _details(db, member, service_id)


async def delete_service(member: Member, service_id: UUID) -> None:
    """It leaves every list and total, and can come back."""
    async with tenant(member.company_id) as db:
        found = await _editable_service(db, member, service_id)
        found.deleted_at = func.now()  # type: ignore[assignment]
        await _tell(db, member, found, Action.DELETED)


async def restore_service(member: Member, service_id: UUID) -> ServiceDetails:
    allowed = await plans.limit(member, "records")
    async with tenant(member.company_id) as db:
        found = await _deleted(db, member, Service, service_id)
        await plans.make_room(db, member.company_id, "records", allowed)
        found.deleted_at = None
        await db.flush()
        await _tell(db, member, found, Action.RESTORED)
        return await _details(db, member, service_id)


async def deleted(member: Member) -> list[DeletedOut]:
    """The newest first. In every plan, as losing data isn't a limit."""
    found = []
    async with tenant(member.company_id) as db:
        for kind, module in (
            (Service, Module.SERVICES),
            (Expense, Module.EXPENSES),
        ):
            where = [
                kind.company_id == member.company_id,
                kind.deleted_at > func.now() - RESTORABLE_FOR,
            ]
            if not member.role.sees_everything:
                where.append(kind.created_by == member.person_id)
            rows = await db.scalars(
                select(kind).where(*where).order_by(kind.deleted_at.desc()).limit(MOST)
            )
            for one in rows.all():
                is_service = isinstance(one, Service)
                found.append(
                    DeletedOut(
                        module=module,
                        id=one.id,
                        name=await (_name_of if is_service else _expense_name)(db, one),
                        date=one.date,
                        total=str(one.total if is_service else one.amount),
                        deleted_at=one.deleted_at,
                        ends_at=one.deleted_at + RESTORABLE_FOR,
                    )
                )
    return sorted(found, key=lambda one: one.deleted_at, reverse=True)


async def _deleted(db: AsyncSession, member: Member, kind, item_id: UUID):
    found = await _find(
        db,
        kind,
        kind.id == item_id,
        kind.company_id == member.company_id,
        kind.deleted_at > func.now() - RESTORABLE_FOR,
    )
    if not _can_edit(member, found.created_by):
        # The same as for what doesn't exist, as they can't see it either
        raise NotFound()
    return found


async def share_service(
    member: Member, service_id: UUID, people: set[int]
) -> tuple[ServiceDetails, set[int]]:
    """Exactly with these people of the company. Also says who is new."""
    async with system() as db:
        inside = set(
            await db.scalars(
                select(Membership.person_id).where(
                    Membership.company_id == member.company_id,
                    Membership.person_id.in_(people),
                )
            )
        )
    if inside != people:
        raise NotFound()
    async with tenant(member.company_id) as db:
        await _editable_service(db, member, service_id)
        this = ServiceShare.service_id == service_id
        before = set(await db.scalars(select(ServiceShare.person_id).where(this)))
        await db.execute(
            delete(ServiceShare).where(this, ServiceShare.person_id.not_in(people))
        )
        db.add_all(
            ServiceShare(
                company_id=member.company_id, service_id=service_id, person_id=person
            )
            for person in people - before
        )
        await db.flush()
        if people != before:
            names = await db.scalars(
                select(Person.name).where(Person.id.in_(people)).order_by(Person.name)
            )
            shared = await _find(db, Service, Service.id == service_id)
            await _tell(db, member, shared, Action.SHARED, people=list(names))
        return await _details(db, member, service_id), people - before


async def _editable_service(
    db: AsyncSession, member: Member, service_id: UUID
) -> Service:
    found = await _find(db, Service, Service.id == service_id, visible_services(member))
    if not _can_edit(member, found.created_by):
        raise Forbidden()
    return found


async def _find(db: AsyncSession, kind, *where):
    found = await db.scalar(select(kind).where(*where))
    if not found:
        raise NotFound()
    return found


# Expenses


def _expense_out(member: Member, expense: Expense, person_name: str) -> ExpenseOut:
    out = ExpenseOut.model_validate(expense)
    out.created_by_name = person_name
    out.can_edit = _can_edit(member, expense.created_by)
    return out


async def expenses(
    member: Member,
    offset: int = 0,
    *,
    after: str = "",
    limit: int = PAGE,
    start: date | None = None,
    end: date | None = None,
    category: str | None = None,
    paid: bool | None = None,
    search: str = "",
    low: Decimal | None = None,
    high: Decimal | None = None,
) -> ExpensePage:
    where = [visible_expenses(member), *_between(Expense.date, start, end)]
    if category:
        where.append(Expense.category == category)
    if paid is not None:
        where.append(Expense.paid == paid)
    where += _costs(Expense.amount, low, high)
    async with tenant(member.company_id) as db:
        labels = await forms.category_labels(db) if search else {}
        for word in _words(search):
            keys = [
                key for key, label in labels.items() if word in " ".join(_words(label))
            ]
            either = [
                _contains(word, Expense.description, Expense.supplier),
                Expense.category.in_(keys),
            ]
            if (sum_of := _amount(word)) is not None:
                either.append(Expense.amount == sum_of)
            where.append(or_(*either))
        found = (
            select(Expense, Person.name)
            .join(Person, Person.id == Expense.created_by)
            .where(*where)
        )
        rows, following = await _page(db, found, EXPENSES_ORDER, offset, after, limit)
        items = [_expense_out(member, *row) for row in rows]
        if after:
            return ExpensePage(items=items, count=None, total=None, next=following)
        count, amount = (
            await db.execute(
                select(func.count(), func.sum(Expense.amount)).where(*where)
            )
        ).one()
        return ExpensePage(
            items=items, count=count, total=amount or NOTHING, next=following
        )


async def expense(member: Member, expense_id: UUID) -> ExpenseOut:
    async with tenant(member.company_id) as db:
        found = await _find(
            db, Expense, Expense.id == expense_id, visible_expenses(member)
        )
        name = await db.scalar(select(Person.name).where(Person.id == found.created_by))
        return _expense_out(member, found, name or "")


async def save_expense(
    member: Member,
    new: ExpenseIn,
    expense_id: UUID | None = None,
    source: Source = Source.MANUAL,
) -> ExpenseOut:
    values = new.model_dump(exclude={"capture"})
    source = Source.CAPTURE if new.capture else source
    allowed = None if expense_id else await plans.limit(member, "records")
    async with tenant(member.company_id) as db:
        await plans.make_room(db, member.company_id, "records", allowed)
        await forms.require_category(db, new.category)
        action, changed = Action.CREATED, []
        if expense_id:
            expense = await _editable_expense(db, member, expense_id)
            before = await _expense_snapshot(db, expense)
            for field, value in values.items():
                setattr(expense, field, value)
            action = Action.CHANGED
            changed = _compare(before, await _expense_snapshot(db, expense))
        else:
            expense = Expense(
                id=uuid4(),
                company_id=member.company_id,
                created_by=member.person_id,
                source=source,
                **values,
            )
            db.add(expense)
            if new.capture:
                await db.flush()
                await _review(db, member, new.capture, new.model_dump(mode="json"))
        await db.flush()
        if changed or not expense_id:
            await _tell_expense(db, member, expense, action, source, changes=changed)
        name = await db.scalar(
            select(Person.name).where(Person.id == expense.created_by)
        )
        return _expense_out(member, expense, name or "")


async def preview_expense(
    member: Member, expense_id: UUID, new: ExpenseIn
) -> list[dict]:
    try:
        async with tenant(member.company_id) as db:
            await forms.require_category(db, new.category)
            found = await _editable_expense(db, member, expense_id)
            before = await _expense_snapshot(db, found)
            for field, value in new.model_dump(exclude={"capture"}).items():
                setattr(found, field, value)
            await db.flush()
            raise _OnlyLooking(_compare(before, await _expense_snapshot(db, found)))
    except _OnlyLooking as looked:
        return looked.changes


async def delete_expense(member: Member, expense_id: UUID) -> None:
    async with tenant(member.company_id) as db:
        found = await _editable_expense(db, member, expense_id)
        found.deleted_at = func.now()  # type: ignore[assignment]
        await _tell_expense(db, member, found, Action.DELETED)


async def restore_expense(member: Member, expense_id: UUID) -> ExpenseOut:
    allowed = await plans.limit(member, "records")
    async with tenant(member.company_id) as db:
        found = await _deleted(db, member, Expense, expense_id)
        await plans.make_room(db, member.company_id, "records", allowed)
        found.deleted_at = None
        await db.flush()
        await _tell_expense(db, member, found, Action.RESTORED)
        name = await db.scalar(select(Person.name).where(Person.id == found.created_by))
        return _expense_out(member, found, name or "")


async def _expense_snapshot(db: AsyncSession, expense: Expense) -> dict[str, dict]:
    category = await forms.category_name(db, expense.category)
    return {
        "category": {"value": category, "kind": "text"},
        "amount": {"value": f"{expense.amount:.2f}", "kind": "money"},
        "date": {"value": expense.date.isoformat(), "kind": "date"},
        "description": {"value": expense.description or None, "kind": "text"},
        "supplier": {"value": expense.supplier or None, "kind": "text"},
        "paid": {"value": expense.paid, "kind": "yes_no"},
    }


async def _expense_name(db: AsyncSession, expense: Expense) -> str:
    category = await forms.category_name(db, expense.category)
    return " · ".join(filter(None, [category, expense.supplier or expense.description]))


async def _tell_expense(
    db: AsyncSession,
    member: Member,
    expense: Expense,
    action: Action,
    source: Source = Source.MANUAL,
    **details: object,
) -> None:
    history.record(
        db,
        member,
        Module.EXPENSES,
        action,
        expense.id,
        await _expense_name(db, expense),
        source,
        total=f"{expense.amount:.2f}",
        date=expense.date.isoformat(),
        **details,
    )


async def _editable_expense(
    db: AsyncSession, member: Member, expense_id: UUID
) -> Expense:
    # Who only sees their own can change all that they see
    return await _find(db, Expense, Expense.id == expense_id, visible_expenses(member))


# What the AI got right


async def _review(db: AsyncSession, member: Member, ref, saved: dict) -> None:
    """Compares what the AI read with what the person saved."""
    capture = await db.scalar(
        select(KeptDrafts).where(
            KeptDrafts.id == ref.id, KeptDrafts.created_by == member.person_id
        )
    )
    if not capture or ref.position >= len(capture.drafts):
        raise NotFound()
    draft = _flat(capture.drafts[ref.position]["fields"])
    read = [field for field in draft if field in saved]
    corrected = [field for field in read if not _same(draft[field], saved[field])]
    # Saving the same one twice doesn't count twice
    exists = await db.get(DraftReview, (capture.id, ref.position))
    if not exists:
        db.add(
            DraftReview(
                capture_id=capture.id,
                position=ref.position,
                company_id=member.company_id,
                read=read,
                corrected=corrected,
            )
        )


def _flat(fields: dict) -> dict:
    """The fields of the form together with the others."""
    values = fields.get("values") or {}
    return {k: v for k, v in fields.items() if k != "values"} | values


def _same(one: object, other: object) -> bool:
    if one == other:
        return True
    try:
        return Decimal(str(one)) == Decimal(str(other))
    except ArithmeticError:
        return False


# The month


def month_range(month: date) -> tuple[date, date]:
    first = month.replace(day=1)
    return first, _months_after(first, 1)


def _months_after(first: date, months: int) -> date:
    years, index = divmod(first.month - 1 + months, 12)
    return date(first.year + years, index + 1, 1)


async def overview(member: Member, month: date) -> Overview:
    """For the staff it is only about what they see."""
    start, end = month_range(month)
    counts = Service.status.not_in([ServiceStatus.CANCELLED, ServiceStatus.SCHEDULED])
    mine, my_expenses = visible_services(member), visible_expenses(member)
    in_month = and_(mine, counts, Service.date >= start, Service.date < end)
    spent = and_(my_expenses, Expense.date >= start, Expense.date < end)
    oldest = _months_after(start, 1 - HISTORY_MONTHS)

    async with tenant(member.company_id) as db:

        async def slices(key, amount, where, *joins) -> list[Slice]:
            query = select(key, func.sum(amount), func.count()).where(where)
            query = query.select_from(amount.class_)
            for join in joins:
                query = query.outerjoin(*join)
            rows = await db.execute(query.group_by(key).order_by(func.sum(amount)))
            return [
                Slice(key=str(name or ""), amount=total, count=count)
                for name, total, count in reversed(rows.all())
            ]

        async def waiting(amount, *where) -> Slice:
            total, count = (
                await db.execute(select(func.sum(amount), func.count()).where(*where))
            ).one()
            return Slice(key="", amount=total or NOTHING, count=count)

        async def by_month(column, amount, where) -> dict[str, Decimal]:
            month_of = func.to_char(column, "YYYY-MM")
            rows = await db.execute(
                select(month_of, func.sum(amount))
                .where(where, column >= oldest, column < end)
                .group_by(month_of)
            )
            return {name: total for name, total in rows}

        earned = await by_month(Service.date, Service.total, and_(mine, counts))
        spent_by = await by_month(Expense.date, Expense.amount, my_expenses)
        services_count = await db.scalar(select(func.count()).where(in_month))
        this = f"{start:%Y-%m}"
        return Overview(
            month=this,
            income=earned.get(this, NOTHING),
            expenses=spent_by.get(this, NOTHING),
            services=services_count,
            to_bill=await waiting(
                Service.total, mine, Service.status == ServiceStatus.DONE
            ),
            to_receive=await waiting(
                Service.total, mine, Service.status == ServiceStatus.BILLED
            ),
            to_pay=await waiting(Expense.amount, my_expenses, ~Expense.paid),
            history=[
                MonthTotal(
                    month=(name := f"{_months_after(oldest, index):%Y-%m}"),
                    income=earned.get(name, NOTHING),
                    expenses=spent_by.get(name, NOTHING),
                )
                for index in range(HISTORY_MONTHS)
            ],
            by_partner=await slices(
                Partner.name,
                Service.total,
                in_month,
                (Partner, Partner.id == Service.partner_id),
            ),
            by_form=await slices(
                Form.name, Service.total, in_month, (Form, Form.id == Service.form_id)
            ),
            by_category=await slices(Expense.category, Expense.amount, spent),
        )


# Taking everything out


_NOT_EXPORTED = (
    *("id", "form_id", "partner_id", "created_by"),
    *("can_edit", "values", "extras", "lines"),
)


def _cell(value: object) -> object:
    """Numbers with a comma, as Excel wants them in Brazil."""
    if isinstance(value, Decimal) or (
        isinstance(value, str) and re.fullmatch(r"[0-9]+\.[0-9]+", value)
    ):
        return str(value).replace(".", ",")
    return _safe_cell("" if value is None else value)


def _safe_cell(value: object) -> object:
    """A text that begins like a formula would run in a spreadsheet."""
    if isinstance(value, str) and value[:1] in ("=", "+", "-", "@", "\t", "\r"):
        return f"'{value}"
    return value


async def export(
    member: Member, kind: str, start: date, end: date
) -> AsyncIterator[str]:
    """A CSV that Excel opens with the right accents and columns, in Brazil."""
    async with tenant(member.company_id) as db:
        history.record(
            db,
            member,
            Module(kind),
            Action.EXPORTED,
            start=start.isoformat(),
            end=end.isoformat(),
        )
    out = io.StringIO()
    writer = csv.writer(out, delimiter=";")
    is_service = kind == "services"
    model = ServiceOut if is_service else ExpenseOut
    names = [name for name in model.model_fields if name not in _NOT_EXPORTED]
    # The fields of every form, side by side
    labels = {
        field.key: field.label
        for form in (await forms.forms(member) if is_service else [])
        for field in form.fields
    }
    writer.writerow([*names, *map(_safe_cell, labels.values())])
    yield "\ufeff" + out.getvalue()
    after = ""
    while True:
        get = services if is_service else expenses
        page = await get(member, after=after, limit=MOST, start=start, end=end)
        out.seek(0)
        out.truncate()
        for item in page.items:
            row = item.model_dump()
            values = row.pop("values", {})
            cells = [row[name] for name in names] + [values.get(key) for key in labels]
            writer.writerow(map(_cell, cells))
        yield out.getvalue()
        if not page.next:
            return
        after = page.next


async def mark_all(
    member: Member, before: ServiceStatus, after: ServiceStatus, partner_id: UUID | None
) -> int:
    """Such as when an insurer pays everything that was billed."""
    member.require_everything()
    if (before, after) not in (
        (ServiceStatus.DONE, ServiceStatus.BILLED),
        (ServiceStatus.BILLED, ServiceStatus.PAID),
    ):
        raise ApiError()
    where = [visible_services(member), Service.status == before]
    if partner_id:
        where.append(Service.partner_id == partner_id)
    async with tenant(member.company_id) as db:
        done = await db.execute(update(Service).where(*where).values(status=after))
        count = done.rowcount  # type: ignore[attr-defined]
        if count:
            history.record(
                db,
                member,
                Module.SERVICES,
                Action.CHANGED,
                count=count,
                changes=[history.change("status", before, after, kind="status")],
            )
        return count
