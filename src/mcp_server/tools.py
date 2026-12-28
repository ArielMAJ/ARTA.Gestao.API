"""
The tools of the system, written once. Claude, Gemini and other apps use them through
MCP, and so does the assistant inside of the app.

Who is asking never comes from the model: it is in the login of the connection. None of
the ones that write saves at once: in the app they become drafts, and in the others the
person has to agree with what is shown first.
"""

from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager
from contextvars import ContextVar
from datetime import date
from decimal import Decimal
from typing import Annotated, Any, Literal
from uuid import UUID

from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import BaseModel, Field, ValidationError

from src.ai import capture, proposals
from src.ai.capture import find_named, find_partner, office_of
from src.ai.office import Draft
from src.ai.reading import ReadField
from src.config.env import Config
from src.exceptions.errors import ApiError, Forbidden
from src.schemas.business import (
    ExpenseIn,
    Extra,
    PriceOut,
    ServiceIn,
)
from src.services import business, companies, credits, features, plans, support
from src.services.access import Member, member_of
from src.utils.enums import Role, ServiceStatus, Source

READ = "gestao:read"
WRITE = "gestao:write"
DRAFTED = ("create_service", "create_expense")
"""What the assistant checks as what is read in a photo"""

_inside: ContextVar[Member | None] = ContextVar("member", default=None)
"""Set by the assistant, which already knows who is asking"""
_drafts: ContextVar[list[Draft] | None] = ContextVar("drafts", default=None)
"""Where the changes that the assistant proposes go, for the person to confirm"""

MAX_DRAFTS = 40
NOT_YET = (
    "Nothing was saved. Show this to the person, and call it again with the same "
    "values and `confirmed` only if they agree."
)

LOOKS = ToolAnnotations(read_only_hint=True, open_world_hint=False)
ADDS = ToolAnnotations(
    read_only_hint=False,
    destructive_hint=False,
    idempotent_hint=False,
    open_world_hint=False,
)
CHANGES = ToolAnnotations(
    read_only_hint=False,
    destructive_hint=True,
    idempotent_hint=True,
    open_world_hint=False,
)

SUPPORT = {"open_ticket", "list_tickets"}
"""Only while the support is on"""
_MANAGERS = {"save_partner", "list_team", "invite_person", "remove_person"}
_ADMINS = {
    "save_service_type",
    "save_category",
    "save_glossary",
    "change_company",
    "list_deleted",
    "restore_item",
    "change_access",
}


def is_for(member: Member, tool: str) -> bool:
    """Not offering what they can't do saves an answer that says so. Each tool checks it
    again."""
    if tool in _ADMINS:
        return member.role is Role.ADMIN
    return tool not in _MANAGERS or member.role.sees_everything


Day = Annotated[date, Field(description="YYYY-MM-DD")]
Form = Annotated[
    str, Field(max_length=40, description="Name of the form, as in describe_company")
]
Partner = Annotated[
    str, Field(max_length=80, description="Name of who pays, if it is registered")
]
Category = Annotated[
    str, Field(max_length=40, description="Key of the category, as in describe_company")
]


class FieldValue(BaseModel):
    field: Annotated[str, Field(max_length=40, description="Key of the field")]
    value: Annotated[str, Field(max_length=2000, description="Numbers as 1234.56")]


Values = Annotated[list[FieldValue], Field(max_length=80)]
Confirmed = Annotated[
    bool,
    Field(
        description="Only true after the person saw exactly this and agreed. Without "
        "it nothing is saved, and it answers what would be"
    ),
]


@contextmanager
def acting_as(member: Member, drafts: list[Draft]) -> Iterator[None]:
    token, other = _inside.set(member), _drafts.set(drafts)
    try:
        yield
    finally:
        _inside.reset(token)
        _drafts.reset(other)


@asynccontextmanager
async def _member(scope: str = READ) -> AsyncIterator[tuple[Member, Source]]:
    """Who is asking, checked again in every call: they can have left the company."""
    try:
        if member := _inside.get():
            yield member, Source.ASSISTANT
            return
        token = get_access_token()
        if not token or not token.claims or not token.subject:
            raise ToolError("This connection isn't logged in.")
        if scope not in token.scopes:
            raise ToolError("This connection can only read. Connect again to write.")
        member = await member_of(UUID(token.claims["company"]), int(token.subject))
        await features.require(member.email, features.MCP)
        await plans.require_open(member)
        await plans.require_connections(member)
        await credits.pay_call(member)
        yield member, Source.MCP
    except ApiError as error:
        fields = error.details.get("fields")
        detail = f" {fields}" if fields else ""
        if error.code == "NO_CREDITS":
            detail = f" The person can see the balance in {Config.APP_URL}/usage"
        if error.code in ("PLAN_LIMIT", "PLAN_ENDED", "COMPANY_NEEDS_PLAN"):
            detail = f" The person can see the plans in {Config.APP_URL}/plans"
        raise ToolError(f"{error.message} ({error.code}){detail}") from None
    except ValidationError as error:
        wrong = "; ".join(
            f"{'.'.join(map(str, one['loc']))}: {one['msg']}" for one in error.errors()
        )
        raise ToolError(f"Check these fields: {wrong}") from None


async def _settle(
    member: Member, source: Source, draft: Draft, confirmed: bool
) -> dict[str, Any]:
    """Into the drafts of the assistant, or shown first and saved after a yes."""
    shown = {
        "kind": draft.kind,
        "name": draft.name,
        "fields": draft.fields,
        "changes": [
            {k: one[k] for k in ("field", "label", "before", "after") if one[k] != ""}
            for one in draft.changes
        ],
    }
    if draft.fields.get("id") and not draft.changes and draft.kind in _CHANGES:
        raise ToolError("It is already like this. Nothing would change.")
    drafts = _drafts.get()
    if drafts is not None:
        if len(drafts) >= MAX_DRAFTS:
            raise ToolError("Too many drafts. The person has to confirm these first.")
        drafts.append(draft)
        return {"saved": False, "for_the_person_to_confirm": shown}
    if draft.kind in proposals.IN_THE_APP:
        kept = await capture.keep(member, [draft])
        return {
            "saved": False,
            "next": "Access is only decided in the app. Give this link to the person, "
            "who confirms it there.",
            "link": f"{Config.APP_URL}/confirm/{kept.id}",
            **shown,
        }
    if not confirmed:
        return {"saved": False, "next": NOT_YET, **shown}
    saved = await proposals.apply(member, draft, source)
    return {"saved": True, "id": saved, **shown}


_CHANGES = ("service", "expense", "partner", "category", "field", "company", "role")


def add_tools(mcp: MCPServer) -> None:
    add_changes(mcp)

    @mcp.tool(title="Resumo do mês", annotations=LOOKS)
    async def get_overview(
        month: Annotated[str, Field(pattern=r"^20\d\d-(0[1-9]|1[0-2])$")],
    ) -> dict[str, Any]:
        """Money in and out in one month (YYYY-MM), the last 6 months, the totals by
        partner, form and category, and what still has to be billed, received and paid."""
        async with _member() as (member, _):
            first = date.fromisoformat(f"{month}-01")
            return (await business.overview(member, first)).model_dump(mode="json")

    @mcp.tool(title="Consultar serviços", annotations=LOOKS)
    async def search_services(
        search: Annotated[str, Field(max_length=100)] = "",
        start: Day | None = None,
        end: Day | None = None,
        status: ServiceStatus | None = None,
        partner: Partner = "",
        min_total: float | None = None,
        max_total: float | None = None,
        offset: Annotated[int, Field(ge=0)] = 0,
    ) -> dict[str, Any]:
        """Services, newest first, 50 at a time, with how many there are, their total and
        the link of each one. `search` finds the ones that have all of its words, in any
        order and without accents: customer, vehicle, colour, plate, places, type, who
        pays, notes or the total. To find one that someone describes, use the words that
        tell it from the others, and fewer of them if nothing comes. Status `done` still
        has to be billed, and `billed` waits for payment."""
        async with _member() as (member, _):
            partner_id = await _partner(member, partner) if partner else None
            page = await business.services(
                member,
                offset,
                search=search.strip(),
                start=start,
                end=end,
                status=status,
                partner_id=partner_id,
                low=None if min_total is None else _decimal(min_total),
                high=None if max_total is None else _decimal(max_total),
            )
            return _with_links("services", page)

    @mcp.tool(title="Tipos de serviço da empresa", annotations=LOOKS)
    async def describe_company() -> dict[str, Any]:
        """What this company writes about each type of service: the fields of each form,
        how its price is made, the categories of expenses, and what the words it uses
        mean. Read it before the first time you write something down."""
        async with _member() as (member, _):
            office = await office_of(member)
            return {
                "company": office.company,
                "currency": member.currency,
                "about": office.about,
                "forms": [
                    {
                        "name": form.name,
                        "fields": [
                            field.model_dump(
                                mode="json",
                                include={"key", "label", "type", "unit", "help"}
                                | {"options", "default", "required"},
                                exclude_defaults=True,
                            )
                            for field in form.active
                        ],
                    }
                    for form in office.forms
                ],
            }

    @mcp.tool(title="Pagadores e preços", annotations=LOOKS)
    async def list_partners() -> list[dict[str, Any]]:
        """Who pays for services, and the prices agreed with each one, by form."""
        async with _member() as (member, _):
            office = await office_of(member)
            names = {form.id: form.name for form in office.forms}
            return [
                {
                    "name": partner.name,
                    "link": _link("partners", partner.id),
                    "contact": partner.contact,
                    "notes": partner.notes,
                    "rates": {
                        names[form_id]: rates
                        for form_id, rates in partner.rates.items()
                        if form_id in names
                    },
                }
                for partner in office.partners
            ]

    @mcp.tool(title="Calcular valor", annotations=LOOKS)
    async def quote_service(
        form: Form,
        values: Values = [],  # noqa: B006
        partner: Partner = "",
        extras: list[Extra] = [],  # noqa: B006
    ) -> dict[str, Any]:
        """How much a service costs, without saving it. Use it for every calculation.
        Prices that aren't given come from what was agreed with the partner."""
        async with _member() as (member, _):
            new = await _new_service(
                member, form, date.today(), values, partner, extras
            )
            bill = PriceOut.model_validate(await business.quote(member, new))
            return bill.model_dump(mode="json", exclude_none=True)

    @mcp.tool(title="Registrar serviço", annotations=ADDS)
    async def create_service(
        form: Form,
        date: Day,
        values: Values = [],  # noqa: B006
        partner: Partner = "",
        status: ServiceStatus = ServiceStatus.DONE,
        extras: list[Extra] = [],  # noqa: B006
        agreed_total: Annotated[
            float | None,
            Field(description="A closed price, instead of what the form calculates"),
        ] = None,
        notes: str = "",
        confirmed: Confirmed = False,
    ) -> dict[str, Any]:
        """Writes down one service. The system calculates the total, by the rules of the
        form. Leave out what isn't known, and never guess it. Prices that aren't given
        come from what was agreed with the partner."""
        async with _member(WRITE) as (member, source):
            new = await _new_service(
                member,
                form,
                date,
                values,
                partner,
                extras,
                status=status,
                agreed_total=None if agreed_total is None else _decimal(agreed_total),
                notes=notes,
            )
            if not confirmed:
                shown = await business.preview_new(member, new)
                return {
                    "saved": False,
                    "next": NOT_YET,
                    "total": str(shown["total"]),
                    **new.model_dump(mode="json", exclude={"capture"}),
                }
            saved = await business.create_service(member, new, source)
            return {
                **saved.model_dump(mode="json"),
                "link": _link("services", saved.id),
            }

    @mcp.tool(title="Consultar despesas", annotations=LOOKS)
    async def search_expenses(
        search: Annotated[str, Field(max_length=100)] = "",
        start: Day | None = None,
        end: Day | None = None,
        category: Category | None = None,
        paid: bool | None = None,
        min_amount: float | None = None,
        max_amount: float | None = None,
        offset: Annotated[int, Field(ge=0)] = 0,
    ) -> dict[str, Any]:
        """What the company spent, newest first, 50 at a time, with the total and the link
        of each one. `search` finds the ones that have all of its words, in any order: the
        supplier, what it was, the category or the amount."""
        async with _member() as (member, _):
            page = await business.expenses(
                member,
                offset,
                search=search.strip(),
                start=start,
                end=end,
                category=category,
                paid=paid,
                low=None if min_amount is None else _decimal(min_amount),
                high=None if max_amount is None else _decimal(max_amount),
            )
            return _with_links("expenses", page)

    @mcp.tool(title="Registrar despesa", annotations=ADDS)
    async def create_expense(
        date: Day,
        amount: float,
        category: Category,
        description: str = "",
        supplier: str = "",
        paid: bool = True,
        confirmed: Confirmed = False,
    ) -> dict[str, Any]:
        """Writes down one expense."""
        async with _member(WRITE) as (member, source):
            new = ExpenseIn(
                date=date,
                amount=_decimal(amount),
                category=category,
                description=description,
                supplier=supplier,
                paid=paid,
            )
            if not confirmed:
                shown = new.model_dump(mode="json", exclude={"capture"})
                return {"saved": False, "next": NOT_YET, **shown}
            saved = await business.save_expense(member, new, source=source)
            return {
                **saved.model_dump(mode="json"),
                "link": _link("expenses", saved.id),
            }

    @mcp.prompt(title="Ler anotações")
    def ler_anotacoes() -> str:
        """Turns photos of a notebook, or WhatsApp messages, into services."""
        return (
            "Comece por `describe_company`, para saber o que esta empresa anota e o que "
            "as palavras dela querem dizer. Leia a foto, o áudio ou a mensagem que eu "
            "mandar. Separe cada serviço e cada despesa, e me mostre uma tabela com o "
            "que entendeu, marcando o que estiver difícil de ler. Confira cada total "
            "com `quote_service`: se não bater com o escrito, algum número foi lido "
            "errado. Procure antes com `search_services` para não anotar de novo o que "
            "já existe. Só use `create_service` e `create_expense` depois que eu "
            "confirmar."
        )


def _with_links(kind: str, page: BaseModel) -> dict[str, Any]:
    """Without what only the app needs, so that a page fits in what a model reads."""
    found = page.model_dump(mode="json", exclude={"next"})
    for one in found["items"]:
        one["link"] = _link(kind, one["id"])
        for name in ("lines", "created_by", "can_edit", "created_at"):
            one.pop(name, None)
    return found


def _link(page: str, item_id: UUID | str) -> str:
    return f"{Config.APP_URL}/{page}/{item_id}"


def _decimal(value: float) -> Decimal:
    return Decimal(str(value))


Changed = dict[str, Any]


def add_changes(mcp: MCPServer) -> None:
    """Of what exists already, and of how the company works."""

    @mcp.tool(title="Alterar serviço", annotations=CHANGES)
    async def change_service(
        service_id: UUID,
        status: ServiceStatus | None = None,
        date: Day | None = None,
        form: str = "",
        values: Values = [],  # noqa: B006
        partner: Annotated[
            str | None, Field(max_length=80, description="Empty to leave without one")
        ] = None,
        extras: list[Extra] | None = None,
        agreed_total: float | None = None,
        remove_agreed_total: bool = False,
        notes: str | None = None,
        confirmed: Confirmed = False,
    ) -> Changed:
        """Changes one service, such as its status to `billed` when it was sent to who
        pays, or to `paid`. Give only what changes. A value that is empty is erased, and
        `extras` replaces all of them. Find its id with search_services."""
        async with _member(WRITE) as (member, source):
            given = {
                "status": status,
                "date": date,
                "extras": extras,
                "agreed_total": None
                if agreed_total is None
                else _decimal(agreed_total),
                "notes": notes,
            }
            draft = await proposals.service(
                member,
                service_id,
                {name: value for name, value in given.items() if value is not None},
                {one.field: one.value for one in values},
                form,
                partner,
                has_own_price=not remove_agreed_total,
            )
            return await _settle(member, source, draft, confirmed)

    @mcp.tool(title="Alterar despesa", annotations=CHANGES)
    async def change_expense(
        expense_id: UUID,
        date: Day | None = None,
        amount: float | None = None,
        category: str | None = None,
        description: str | None = None,
        supplier: str | None = None,
        paid: bool | None = None,
        confirmed: Confirmed = False,
    ) -> Changed:
        """Changes one expense, such as marking it as paid. Give only what changes. Find
        its id with search_expenses."""
        async with _member(WRITE) as (member, source):
            given = {
                "date": date,
                "amount": None if amount is None else _decimal(amount),
                "category": category,
                "description": description,
                "supplier": supplier,
                "paid": paid,
            }
            draft = await proposals.expense(
                member,
                expense_id,
                {name: value for name, value in given.items() if value is not None},
            )
            return await _settle(member, source, draft, confirmed)

    @mcp.tool(title="Cadastrar ou alterar pagador", annotations=CHANGES)
    async def save_partner(
        name: Annotated[str, Field(max_length=80)],
        new_name: str = "",
        contact: str | None = None,
        notes: str | None = None,
        prices: Annotated[list[proposals.Price], Field(max_length=60)] = [],  # noqa: B006
        confirmed: Confirmed = False,
    ) -> Changed:
        """Registers who pays for services, or changes one that exists: its name, contact
        and the prices agreed with it. Give only what changes."""
        async with _member(WRITE) as (member, source):
            draft = await proposals.partner(
                member, name, new_name, contact, notes, prices
            )
            return await _settle(member, source, draft, confirmed)

    @mcp.tool(title="Cadastrar ou alterar tipo de serviço", annotations=CHANGES)
    async def save_service_type(
        name: Annotated[str, Field(max_length=40)],
        new_name: str = "",
        copy_from: Annotated[
            str, Field(description="For a new one, a type that is similar to it")
        ] = "",
        add_fields: Annotated[list[ReadField], Field(max_length=30)] = [],  # noqa: B006
        rename_fields: Annotated[list[proposals.Renamed], Field(max_length=30)] = [],  # noqa: B006
        remove_fields: Annotated[list[str], Field(max_length=30)] = [],  # noqa: B006
        add_price: Annotated[list[proposals.NewLine], Field(max_length=20)] = [],  # noqa: B006
        remove_price: Annotated[
            list[str], Field(max_length=20, description="Labels of parts of the price")
        ] = [],  # noqa: B006
        confirmed: Confirmed = False,
    ) -> Changed:
        """Creates a type of service, or changes one that exists: its name, its fields and
        how its price is made. A new field of type money is added to the price by itself.
        When it is a price for each unit (km, hour), say how in `add_price`, with a number
        field for the quantity."""
        async with _member(WRITE) as (member, source):
            draft = await proposals.form(
                member,
                name,
                new_name,
                copy_from,
                add_fields,
                rename_fields,
                remove_fields,
                add_price,
                remove_price,
            )
            return await _settle(member, source, draft, confirmed)

    @mcp.tool(title="Cadastrar ou renomear categoria", annotations=CHANGES)
    async def save_category(
        name: str, new_name: str = "", confirmed: Confirmed = False
    ) -> Changed:
        """Adds a category of expenses, or renames one with `new_name`."""
        async with _member(WRITE) as (member, source):
            draft = await proposals.category(member, name, new_name)
            return await _settle(member, source, draft, confirmed)

    @mcp.tool(title="Alterar glossário", annotations=CHANGES)
    async def save_glossary(
        text: Annotated[str, Field(max_length=500)],
        replaces: Annotated[str, Field(max_length=500)] = "",
        confirmed: Confirmed = False,
    ) -> Changed:
        """Adds a line to how the company writes ("ME is the number of the
        authorization"), or replaces one line. An empty `text` erases it."""
        async with _member(WRITE) as (member, source):
            draft = await proposals.glossary(member, text, replaces)
            return await _settle(member, source, draft, confirmed)

    @mcp.tool(title="Abrir chamado de suporte", annotations=ADDS)
    async def open_ticket(
        title: Annotated[
            str,
            Field(min_length=3, max_length=120, description="The problem, in short"),
        ],
        description: Annotated[
            str,
            Field(
                min_length=3,
                max_length=5000,
                description="What they were doing, what happened and what they expected",
            ),
        ],
        confirmed: Confirmed = False,
    ) -> Changed:
        """Asks the team of the system for help, when the person complains about it, says
        that a part of it doesn't work, or wants to talk to someone. Not for questions
        about their own services and expenses. Write it in the language of the person."""
        async with _member(WRITE) as (member, source):
            draft = await proposals.ticket(member, title, description)
            return await _settle(member, source, draft, confirmed)

    @mcp.tool(title="Consultar chamados de suporte", annotations=LOOKS)
    async def list_tickets() -> list[dict[str, Any]]:
        """The tickets that this person opened, newest first, with their status (open,
        working or solved) and the last answer of the team."""
        async with _member() as (member, _):
            found = (await support.of_person(member)).tickets
            return [
                one.model_dump(mode="json", exclude={"has_news", "is_closed"})
                | {"link": _link("support", one.id)}
                for one in found
            ]

    @mcp.tool(title="Alterar dados da empresa", annotations=CHANGES)
    async def change_company(
        name: str | None = None,
        phone: str | None = None,
        city: str | None = None,
        confirmed: Confirmed = False,
    ) -> Changed:
        """The name, the phone and the city of the company."""
        async with _member(WRITE) as (member, source):
            given = {"name": name, "phone": phone, "city": city}
            draft = await proposals.company(
                member, {key: one for key, one in given.items() if one is not None}
            )
            return await _settle(member, source, draft, confirmed)

    @mcp.tool(title="Excluir", annotations=CHANGES)
    async def remove_item(
        kind: Literal["service", "expense", "partner", "service_type", "category"],
        which: Annotated[
            str,
            Field(max_length=80, description="Id of a service or expense, or the name"),
        ],
        confirmed: Confirmed = False,
    ) -> Changed:
        """Takes one thing out of the lists and totals. It can be restored later."""
        async with _member(WRITE) as (member, source):
            draft = await proposals.removal(member, kind, which)
            return await _settle(member, source, draft, confirmed)

    @mcp.tool(title="Itens excluídos", annotations=LOOKS)
    async def list_deleted() -> list[dict[str, Any]]:
        """What was deleted lately and can still be restored."""
        async with _member() as (member, _):
            return await proposals.deleted(member)

    @mcp.tool(title="Restaurar", annotations=CHANGES)
    async def restore_item(event: str, confirmed: Confirmed = False) -> Changed:
        """Brings back something that was deleted, by its `event` in list_deleted."""
        async with _member(WRITE) as (member, source):
            draft = await proposals.return_of(member, event)
            return await _settle(member, source, draft, confirmed)

    @mcp.tool(title="Equipe", annotations=LOOKS)
    async def list_team() -> dict[str, Any]:
        """Who has access to the company, and the invitations that weren't accepted."""
        async with _member() as (member, _):
            if not member.role.sees_everything:
                raise Forbidden()
            return (await companies.team(member)).model_dump(mode="json")

    @mcp.tool(title="Convidar para a equipe", annotations=CHANGES)
    async def invite_person(
        email: str, role: Literal["admin", "manager", "staff"] = "staff"
    ) -> Changed:
        """Prepares an invitation. staff: only what they write. manager: every service
        and expense. admin: also the settings and the team."""
        async with _member(WRITE) as (member, source):
            draft = await proposals.invitation(member, email, Role(role))
            return await _settle(member, source, draft, False)

    @mcp.tool(title="Alterar nível de acesso", annotations=CHANGES)
    async def change_access(
        person: str, role: Literal["admin", "manager", "staff"]
    ) -> Changed:
        """Prepares another level of access for someone of the team, by name or email."""
        async with _member(WRITE) as (member, source):
            draft = await proposals.access(member, person, Role(role))
            return await _settle(member, source, draft, False)

    @mcp.tool(title="Remover da equipe", annotations=CHANGES)
    async def remove_person(person: str) -> Changed:
        """Prepares taking someone out of the team, or cancelling an invitation, by name
        or email."""
        async with _member(WRITE) as (member, source):
            draft = await proposals.leaving(member, person)
            return await _settle(member, source, draft, False)


async def _partner(member: Member, name: str) -> UUID:
    office = await office_of(member)
    return _found(find_partner(name, office.partners), name, office.partners).id


def _found(one, name: str, options: list):
    if one:
        return one
    known = ", ".join(option.name for option in options) or "none"
    raise ToolError(f"There is no {name}. The ones that exist: {known}.")


async def _new_service(
    member: Member,
    form_name: str,
    day: date,
    given: list[FieldValue],
    partner_name: str,
    extras: list[Extra],
    **more: object,
) -> ServiceIn:
    office = await office_of(member)
    form = _found(
        find_named(form_name, office.forms, lambda one: one.name),
        form_name,
        office.forms,
    )
    values: dict[str, str] = {}
    if partner_name:
        partner = find_partner(partner_name, office.partners)
        partner = _found(partner, partner_name, office.partners)
        more["partner_id"] = partner.id
        values = dict(partner.rates.get(form.id, {}))
    values |= {one.field: one.value for one in given}
    return ServiceIn(form_id=form.id, date=day, values=values, extras=extras, **more)
