"""
The tools of the system, written once. Claude, Gemini and other apps use them through
MCP, and so does the assistant inside of the app.

Who is asking never comes from the model: it is in the login of the connection. None of
them deletes anything.
"""

from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager
from contextvars import ContextVar
from datetime import date
from decimal import Decimal
from typing import Annotated, Any
from uuid import UUID

from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import BaseModel, Field, ValidationError

from src.ai.capture import find_named, find_partner, office_of
from src.config.env import Config
from src.exceptions.errors import ApiError
from src.schemas.business import (
    ExpenseIn,
    Extra,
    PriceOut,
    ServiceIn,
)
from src.services import business, features
from src.services.access import Member, member_of
from src.utils.enums import ServiceStatus, Source

READ = "gestao:read"
WRITE = "gestao:write"
WRITES = ("create_service", "change_service", "create_expense")

_inside: ContextVar[Member | None] = ContextVar("member", default=None)
"""Set by the assistant, which already knows who is asking"""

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


@contextmanager
def acting_as(member: Member) -> Iterator[None]:
    token = _inside.set(member)
    try:
        yield
    finally:
        _inside.reset(token)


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
        yield member, Source.MCP
    except ApiError as error:
        fields = error.details.get("fields")
        detail = f" {fields}" if fields else ""
        raise ToolError(f"{error.message} ({error.code}){detail}") from None
    except ValidationError as error:
        wrong = "; ".join(
            f"{'.'.join(map(str, one['loc']))}: {one['msg']}" for one in error.errors()
        )
        raise ToolError(f"Check these fields: {wrong}") from None


def add_tools(mcp: MCPServer) -> None:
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
        offset: Annotated[int, Field(ge=0)] = 0,
    ) -> dict[str, Any]:
        """Services, newest first, 50 at a time, with how many there are and their total.
        `search` looks in everything that was written in them. Status `done` still has to be billed, and `billed` waits for payment."""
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
            )
            return page.model_dump(mode="json")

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
            saved = await business.create_service(member, new, source)
            return {
                **saved.model_dump(mode="json"),
                "link": _link("services", saved.id),
            }

    @mcp.tool(title="Alterar situação do serviço", annotations=CHANGES)
    async def change_service(service_id: UUID, status: ServiceStatus) -> dict[str, Any]:
        """Changes the status of a service, such as from `done` to `billed` when it was
        sent to who pays, or to `paid`."""
        async with _member(WRITE) as (member, source):
            saved = await business.change_status(member, service_id, status, source)
            return saved.model_dump(mode="json")

    @mcp.tool(title="Consultar despesas", annotations=LOOKS)
    async def search_expenses(
        search: Annotated[str, Field(max_length=100)] = "",
        start: Day | None = None,
        end: Day | None = None,
        category: Category | None = None,
        paid: bool | None = None,
        offset: Annotated[int, Field(ge=0)] = 0,
    ) -> dict[str, Any]:
        """What the company spent, newest first, 50 at a time, with the total."""
        async with _member() as (member, _):
            page = await business.expenses(
                member,
                offset,
                search=search.strip(),
                start=start,
                end=end,
                category=category,
                paid=paid,
            )
            return page.model_dump(mode="json")

    @mcp.tool(title="Registrar despesa", annotations=ADDS)
    async def create_expense(
        date: Day,
        amount: float,
        category: Category,
        description: str = "",
        supplier: str = "",
        paid: bool = True,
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


def _link(page: str, item_id: UUID) -> str:
    return f"{Config.APP_URL}/{page}/{item_id}"


def _decimal(value: float) -> Decimal:
    return Decimal(str(value))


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
