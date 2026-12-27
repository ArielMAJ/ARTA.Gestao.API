"""
What an assistant can ask to change, besides writing down something new. Each one
becomes a draft, with what it was and what it will be. Nothing is saved here: the person
confirms it in the app, or `apply` saves it after they agreed in another one.

Who can do each thing is checked twice, when it is proposed and when it is saved.
"""

from typing import Any
from uuid import UUID

from pydantic import BaseModel, Field

from src.ai.capture import office_of
from src.ai.office import Draft, Office, find_named, find_partner, simple
from src.ai.reading import ReadField
from src.ai.setup import key_of, with_basics, with_fields
from src.exceptions.errors import ApiError, Forbidden, NotFound
from src.schemas.accounts import CompanyChange, InvitationIn
from src.schemas.business import ExpenseIn, PartnerIn, ServiceIn
from src.schemas.forms import Category, FormIn, Line, LineKind, SettingsIn, read_value
from src.schemas.history import Action, Module
from src.services import business, companies, forms, history, support
from src.services.access import Member
from src.utils.enums import Role, Source

IN_THE_APP = ("invite", "role", "leave", "uninvite")
"""Who has access is only decided in the app, by someone who is looking at it"""


class Unknown(ApiError):
    """Said to the model, which then asks or tries again."""

    def __init__(self, name: str, options: list[str]) -> None:
        known = ", ".join(options) or "none"
        super().__init__(
            f"There is no {name}. The ones that exist: {known}.",
            code="NOT_FOUND",
            status=404,
        )


def _wrong(message: str) -> ApiError:
    return ApiError(message, code="WRONG_INPUT", status=422)


def _require_admin(member: Member) -> None:
    if member.role is not Role.ADMIN:
        raise Forbidden()


def _partner_of(name: str, office: Office):
    found = find_partner(name, office.partners)
    if not found:
        raise Unknown(name, [one.name for one in office.partners])
    return found


def _form_of(name: str, office: Office):
    found = find_named(name, office.forms, lambda one: one.name)
    if not found:
        raise Unknown(name, [one.name for one in office.forms])
    return found


def _category_of(name: str, office: Office) -> Category:
    for one in office.categories:
        if one.key == name or simple(one.label) == simple(name):
            return one
    raise Unknown(name, [one.label for one in office.categories])


# Services and expenses


async def service(
    member: Member,
    service_id: UUID,
    given: dict[str, Any],
    values: dict[str, Any],
    form: str = "",
    partner: str | None = None,
    has_own_price: bool = True,
) -> Draft:
    """Only what was given changes."""
    now = await business.service(member, service_id)
    if not now.can_edit:
        raise Forbidden()
    whole = {
        name: value
        for name, value in now.model_dump(mode="json").items()
        if name in ServiceIn.model_fields
    }
    office = await office_of(member)
    if form:
        whole["form_id"] = str(_form_of(form, office).id)
    if partner is not None:
        whole["partner_id"] = str(_partner_of(partner, office).id) if partner else None
    if not has_own_price:
        whole["agreed_total"] = None
    whole["values"] = {
        key: value
        for key, value in {**whole["values"], **values}.items()
        if value not in ("", None)
    }
    new = ServiceIn(**{**whole, **given})
    changes = await business.preview_service(member, service_id, new)
    return Draft(
        "service",
        {"id": str(service_id), **new.model_dump(mode="json", exclude={"capture"})},
        changes=changes,
        name=await business.service_name(member, service_id),
    )


async def expense(member: Member, expense_id: UUID, given: dict[str, Any]) -> Draft:
    now = await business.expense(member, expense_id)
    if "category" in given:
        given["category"] = _category_of(given["category"], await office_of(member)).key
    whole = {
        name: value
        for name, value in now.model_dump(mode="json").items()
        if name in ExpenseIn.model_fields
    }
    new = ExpenseIn(**{**whole, **given})
    return Draft(
        "expense",
        {"id": str(expense_id), **new.model_dump(mode="json", exclude={"capture"})},
        changes=await business.preview_expense(member, expense_id, new),
        name=" · ".join(filter(None, [now.supplier, now.description])),
    )


# Asking the team for help


async def ticket(member: Member, title: str, description: str) -> Draft:
    # Said now, and not after the person agreed with it
    await support.require_new(member)
    return Draft("ticket", {"title": title.strip(), "text": description.strip()})


# How the company works


class Price(BaseModel):
    field: str = Field(max_length=60, description="Key or label of a price field")
    value: str = Field(max_length=30, description="1234.56, or empty to remove it")
    form: str = Field("", max_length=40, description="Empty for every type that has it")


async def partner(
    member: Member,
    name: str,
    new_name: str = "",
    contact: str | None = None,
    notes: str | None = None,
    prices: list[Price] = [],  # noqa: B006
) -> Draft:
    member.require_everything()
    office = await office_of(member)
    known = find_partner(name, office.partners)
    before = (
        PartnerIn(**known.model_dump(include=set(PartnerIn.model_fields)))
        if known
        else None
    )
    rates = {
        str(form): dict(own) for form, own in (before.rates if before else {}).items()
    }
    changes = []
    for price in prices:
        found = False
        for form in [_form_of(price.form, office)] if price.form else office.forms:
            for field in form.active:
                if not field.from_partner:
                    continue
                if price.field != field.key and simple(price.field) != simple(
                    field.label
                ):
                    continue
                found = True
                own = rates.setdefault(str(form.id), {})
                old = own.pop(field.key, None)
                value = read_value(field, price.value) if price.value else None
                if value is not None:
                    own[field.key] = str(value)
                if old != own.get(field.key):
                    changes.append(
                        history.change(
                            field.key,
                            old,
                            own.get(field.key),
                            label=f"{form.name}: {field.label}",
                            kind=field.type,
                        )
                    )
        if not found:
            asked = [
                f"{field.key} ({field.label})"
                for form in office.forms
                for field in form.active
                if field.from_partner
            ]
            raise Unknown(price.field, list(dict.fromkeys(asked)))
    new = PartnerIn(
        name=new_name or (before.name if before else name),
        contact=contact if contact is not None else before.contact if before else "",
        notes=notes if notes is not None else before.notes if before else "",
        rates=rates,  # type: ignore[arg-type]
    )
    fields = new.model_dump(mode="json")
    if not (known and before):
        return Draft("partner", fields)
    own = {"name", "contact", "notes"}
    changes = (
        history.changes(before.model_dump(include=own), new.model_dump(include=own))
        + changes
    )
    return Draft(
        "partner", {**fields, "id": str(known.id)}, changes=changes, name=known.name
    )


async def category(member: Member, name: str, new_name: str = "") -> Draft:
    _require_admin(member)
    office = await office_of(member)
    if not new_name:
        if any(simple(one.label) == simple(name) for one in office.categories):
            raise _wrong("There is one with this name.")
        return Draft("category", {"label": Category(key="new", label=name).label})
    known = _category_of(name, office)
    label = Category(key=known.key, label=new_name).label
    return Draft(
        "category",
        {"id": known.key, "label": label},
        changes=[history.change("name", known.label, label)],
        name=known.label,
    )


async def glossary(member: Member, text: str, replaces: str = "") -> Draft:
    _require_admin(member)
    now = (await office_of(member)).vocabulary
    lines = now.splitlines()
    if replaces:
        if replaces.strip() not in [line.strip() for line in lines]:
            raise _wrong("`replaces` has to be one whole line, as in describe_company.")
        lines = [text if line.strip() == replaces.strip() else line for line in lines]
    else:
        lines.append(text)
    whole = "\n".join(line for line in lines if line.strip())
    # The same limits of the page
    SettingsIn(categories=[Category(key="x", label="x")], vocabulary=whole)
    return Draft(
        "glossary",
        {"text": whole},
        changes=[history.change("vocabulary", replaces or None, text or None)],
    )


class NewLine(BaseModel):
    """One part of the price. Each name is the key or the label of a number field."""

    kind: LineKind = Field(
        description="fixed: `amount`. per_unit: `quantity` x `rate`, after `included`. "
        "percent: `rate` % of what came before"
    )
    label: str = Field(max_length=60)
    amount: str | None = None
    quantity: str | None = None
    rate: str | None = None
    included: str | None = None
    subtract: bool = False


class Renamed(BaseModel):
    field: str = Field(description="Its key or label now")
    label: str = Field(max_length=60, description="The new label")


async def form(
    member: Member,
    name: str,
    new_name: str = "",
    copy_from: str = "",
    add_fields: list[ReadField] = [],  # noqa: B006
    rename_fields: list[Renamed] = [],  # noqa: B006
    remove_fields: list[str] = [],  # noqa: B006
    add_price: list[NewLine] = [],  # noqa: B006
    remove_price: list[str] = [],  # noqa: B006
) -> Draft:
    _require_admin(member)
    office = await office_of(member)
    known = next(
        (one for one in office.forms if simple(one.name) == simple(name)), None
    )
    if not known and not add_fields and not copy_from:
        raise Unknown(name, [one.name for one in office.forms])
    base = known or (_form_of(copy_from, office) if copy_from else None)
    own = {line.model_dump_json() for line in base.lines} if base else set()
    asked = add_fields if base else with_basics(add_fields)
    new = FormIn(**with_fields(base, asked, new_name or name))

    def key(wanted: str | None) -> str | None:
        if not wanted:
            return None
        for field in new.fields:
            if field.key == wanted or simple(field.label) == simple(wanted):
                return field.key
        raise Unknown(wanted, [f"{one.key} ({one.label})" for one in new.fields])

    lines = list(new.lines)
    if add_price:
        added = [
            Line(
                kind=one.kind,
                label=one.label,
                amount=key(one.amount),
                quantity=key(one.quantity),
                rate=key(one.rate),
                included=key(one.included),
                subtract=one.subtract,
            )
            for one in add_price
        ]
        # What a new money field would be by itself, if nothing had been said
        used = {name for line in added for name in line.uses}
        lines = [
            line
            for line in lines
            if line.model_dump_json() in own or not used & set(line.uses)
        ] + added
    gone = {key(one) for one in remove_fields}
    no_more = {simple(one) for one in remove_price}
    labels = {key(one.field): one.label for one in rename_fields}
    new = FormIn(
        name=new.name,
        icon=new.icon,
        fields=[
            field.model_copy(update={"label": labels.get(field.key, field.label)})
            for field in new.fields
            if field.key not in gone
        ],
        lines=[
            line
            for line in lines
            if simple(line.label) not in no_more and not gone & set(line.uses)
        ],
    )
    if not new.fields:
        raise _wrong("A type of service needs a field.")
    fields = {"form": new.model_dump(mode="json")}
    if not known:
        return Draft("form", fields)
    was, now = (
        {field.key: field.label for field in one.active} for one in (known, new)
    )
    prices = [{line.label for line in one.lines} for one in (known, new)]
    changes = history.changes({"name": known.name}, {"name": new.name})
    changes += [
        history.change("field", was.get(one), now.get(one))
        for one in dict.fromkeys([*was, *now])
        if was.get(one) != now.get(one)
    ]
    changes += [history.change("price", one, None) for one in prices[0] - prices[1]]
    changes += [history.change("price", None, one) for one in prices[1] - prices[0]]
    return Draft(
        "field",
        {"id": str(known.id), "new": [], **fields},
        changes=changes,
        name=known.name,
    )


async def company(member: Member, given: dict[str, Any]) -> Draft:
    _require_admin(member)
    now = await companies.current(member)
    new = CompanyChange(**{**now.model_dump(), **given})
    return Draft(
        "company",
        new.model_dump(mode="json"),
        changes=history.changes(
            now.model_dump(mode="json"), new.model_dump(mode="json")
        ),
        name=now.name,
    )


# Showing what someone was looking for

SHOWN = ("service", "expense", "partner")
MOST_SHOWN = 10


async def found(member: Member, kind: str, ids: list[str]) -> list[Draft]:
    """Not a change: what to open. Only what this person can see."""
    office = await office_of(member)
    labels = {one.key: one.label for one in office.categories}
    shown = []
    for own in list(dict.fromkeys(ids))[:MOST_SHOWN]:
        fields: dict[str, Any] = {"id": str(UUID(own)), "module": f"{kind}s"}
        if kind == "service":
            one = await business.service(member, UUID(own))
            fields |= {
                "name": await business.service_name(member, one.id),
                "date": one.date.isoformat(),
                "total": str(one.total),
                "status": one.status.value,
            }
        elif kind == "expense":
            spent = await business.expense(member, UUID(own))
            about = [labels.get(spent.category), spent.supplier or spent.description]
            fields |= {
                "name": " · ".join(filter(None, about)),
                "date": spent.date.isoformat(),
                "total": str(spent.amount),
                "paid": spent.paid,
            }
        else:
            who = next((one for one in office.partners if str(one.id) == own), None)
            if not who:
                raise NotFound()
            fields |= {"name": who.name, "contact": who.contact}
        shown.append(Draft("found", fields))
    return shown


# Taking away and bringing back

REMOVABLE = {
    "service": Module.SERVICES,
    "expense": Module.EXPENSES,
    "partner": Module.PARTNERS,
    "service_type": Module.FORMS,
    "category": "categories",
}


async def removal(member: Member, kind: str, which: str) -> Draft:
    """All of it can come back, by the history."""
    office = await office_of(member)
    fields = {"module": str(REMOVABLE[kind])}
    match kind:
        case "service":
            found = await business.service(member, _uuid(which))
            if not found.can_edit:
                raise Forbidden()
            fields |= {
                "id": which,
                "name": await business.service_name(member, found.id),
                "date": found.date.isoformat(),
                "total": str(found.total),
            }
        case "expense":
            spent = await business.expense(member, _uuid(which))
            fields |= {
                "id": which,
                "name": spent.supplier or spent.description or spent.category,
                "date": spent.date.isoformat(),
                "total": str(spent.amount),
            }
        case "partner":
            member.require_everything()
            one = _partner_of(which, office)
            fields |= {"id": str(one.id), "name": one.name}
        case "service_type":
            _require_admin(member)
            of = _form_of(which, office)
            if len(office.forms) == 1:
                raise ApiError("One form has to stay.", code="LAST_FORM")
            fields |= {"id": str(of.id), "name": of.name}
        case "category":
            _require_admin(member)
            label = _category_of(which, office)
            if len(office.categories) == 1:
                raise ApiError(code="NO_CATEGORY")
            fields |= {"id": label.key, "name": label.label}
    return Draft("remove", fields)


RECORDS = (Module.SERVICES, Module.EXPENSES)
"""They have a list of their own, longer than the history of some plans"""


async def deleted(member: Member) -> list[dict[str, Any]]:
    _require_admin(member)
    page = await history.events(member, action=Action.DELETED)
    own = [
        {
            "event": str(one.id),
            "module": one.module,
            "name": one.name,
            "date": str(one.date),
            "total": one.total,
            "deleted_at": one.deleted_at.isoformat(),
        }
        for one in await business.deleted(member)
    ]
    return own + [
        {
            "event": str(one.id),
            "module": one.module,
            "name": one.target,
            "date": one.details.get("date"),
            "total": one.details.get("total"),
            "deleted_by": one.person_name,
            "deleted_at": one.created_at.isoformat(),
        }
        for one in page.items
        if one.can_restore and one.module not in RECORDS
    ]


async def return_of(member: Member, event_id: str) -> Draft:
    _require_admin(member)
    for one in await business.deleted(member):
        if str(one.id) == event_id:
            return Draft(
                "restore",
                {
                    "module": str(one.module),
                    "id": event_id,
                    "name": one.name,
                    "date": str(one.date),
                    "total": one.total,
                },
            )
    page = await history.events(member, action=Action.DELETED)
    for one in page.items:
        if str(one.id) == event_id and one.can_restore:
            return Draft(
                "restore",
                {
                    "module": str(one.module),
                    "id": one.target_id,
                    "name": one.target,
                    "date": one.details.get("date"),
                    "total": one.details.get("total"),
                },
            )
    raise NotFound()


# People


async def invitation(member: Member, email: str, role: Role) -> Draft:
    companies.require_above(member, role)
    new = InvitationIn(email=email, role=role)  # type: ignore[arg-type]
    return Draft("invite", new.model_dump(mode="json"))


async def access(member: Member, person: str, role: Role) -> Draft:
    _require_admin(member)
    one = await _person_of(member, person)
    return Draft(
        "role",
        {"id": str(one.id), "name": one.name, "role": role.value},
        changes=[history.change("role", one.role, role, kind="role")],
        name=one.name,
    )


async def leaving(member: Member, person: str) -> Draft:
    """Someone of the team, or an invitation that wasn't accepted yet."""
    member.require_everything()
    waiting = [
        one
        for one in (await companies.team(member)).invitations
        if one.email == person.strip().lower()
    ]
    if waiting:
        companies.require_above(member, waiting[0].role)
        return Draft("uninvite", {"id": str(waiting[0].id), "name": waiting[0].email})
    one = await _person_of(member, person)
    companies.require_above(member, one.role)
    return Draft("leave", {"id": str(one.id), "name": one.name})


async def _person_of(member: Member, wanted: str):
    people = (await companies.team(member)).people
    for one in people:
        if one.email == wanted.strip().lower():
            return one
    found = find_named(wanted, people, lambda one: one.name)
    if not found:
        raise Unknown(wanted, [f"{one.name} ({one.email})" for one in people])
    return found


def _uuid(text: str) -> UUID:
    try:
        return UUID(text)
    except ValueError:
        raise _wrong("Services and expenses are removed by their id.") from None


# Saving, for who agreed outside of the app


async def apply(member: Member, draft: Draft, source: Source) -> str:
    """Returns the id of what was saved. The same functions of the app save it."""
    with history.said_by(source):
        return str(await _apply(member, draft, source) or "")


async def _apply(member: Member, draft: Draft, source: Source) -> object:
    fields = dict(draft.fields)
    own = fields.pop("id", None)
    match draft.kind:
        case "ticket":
            return (await support.open_ticket(member, **fields, source=source)).id
        case "service":
            new = ServiceIn(**fields)
            return (await business.change_service(member, UUID(own), new)).id
        case "expense":
            spent = ExpenseIn(**fields)
            return (await business.save_expense(member, spent, UUID(own))).id
        case "partner":
            member.require_everything()
            who = PartnerIn(**fields)
            return (
                await business.save_partner(member, who, UUID(own) if own else None)
            ).id
        case "form" | "field":
            _require_admin(member)
            kind = FormIn(**fields["form"])
            return (await forms.save(member, kind, UUID(own) if own else None)).id
        case "category" | "glossary":
            return await _settings(member, draft)
        case "company":
            _require_admin(member)
            return (await companies.change(member, CompanyChange(**fields))).id
        case "remove" | "restore":
            return await _move(member, draft)
    raise Forbidden()


async def _settings(member: Member, draft: Draft) -> str:
    _require_admin(member)
    now = await forms.settings(member)
    categories, vocabulary = list(now.categories), now.vocabulary
    if draft.kind == "glossary":
        vocabulary = draft.fields["text"]
    else:
        label, key = draft.fields["label"], draft.fields.get("id")
        # One that was put away comes back
        old = key or next((c.key for c in categories if c.label == label), None)
        if old:
            categories = [
                one.model_copy(update={"label": label, "archived": False})
                if one.key == old
                else one
                for one in categories
            ]
        else:
            new = key_of(label, {one.key for one in categories})
            categories.append(Category(key=new, label=label))
    await forms.change_settings(
        member, SettingsIn(categories=categories, vocabulary=vocabulary)
    )
    return ""


async def _move(member: Member, draft: Draft) -> str:
    module, own = draft.fields["module"], draft.fields["id"]
    goes = draft.kind == "remove"
    match module:
        case Module.SERVICES:
            act = business.delete_service if goes else business.restore_service
            await act(member, UUID(own))
        case Module.EXPENSES:
            do = business.delete_expense if goes else business.restore_expense
            await do(member, UUID(own))
        case Module.PARTNERS:
            member.require_everything()
            await business.archive_partner(member, UUID(own), goes)
        case Module.FORMS:
            _require_admin(member)
            await forms.archive(member, UUID(own), goes)
        case "categories":
            _require_admin(member)
            now = await forms.settings(member)
            await forms.change_settings(
                member,
                SettingsIn(
                    categories=[
                        one.model_copy(update={"archived": True})
                        if one.key == own
                        else one
                        for one in now.categories
                    ],
                    vocabulary=now.vocabulary,
                ),
            )
        case _:
            raise Forbidden()
    return own
