"""What takes care of the platform sees. It counts, and never opens what a company
wrote."""

import re
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import UUID

from sqlalchemy import Float, case, false, func, select

from src.database.engine import system
from src.database.models import (
    AiCall,
    Company,
    CompanyPlan,
    DraftReview,
    Membership,
    Person,
    Service,
)
from src.exceptions.errors import NotFound
from src.schemas.accounts import (
    AdminCompany,
    AdminCompanyChange,
    CompanyOfPerson,
    PersonOfCompany,
    WholeCompany,
)
from src.services import credits
from src.utils.enums import Role

DAYS = 30


def _since() -> datetime:
    return datetime.now(UTC) - timedelta(days=DAYS)


def _query():
    people = (
        select(func.count())
        .where(Membership.company_id == Company.id)
        .scalar_subquery()
    )
    recent = [AiCall.company_id == Company.id, AiCall.created_at >= _since()]
    uses = select(func.count()).where(*recent).scalar_subquery()
    cost = select(func.sum(AiCall.cost_usd)).where(*recent).scalar_subquery()
    return (
        select(Company, CompanyPlan.plan, people, uses, cost)
        .outerjoin(CompanyPlan, CompanyPlan.company_id == Company.id)
        .where(Company.deleted_at.is_(None))
    )


def _tax_id_has(search: str):
    """However each one was written: with its marks, or only the letters and numbers."""
    plain = re.sub(r"[^a-z0-9]", "", search.lower())
    kept = func.regexp_replace(func.lower(Company.tax_id), "[^a-z0-9]", "", "g")
    return kept.contains(plain, autoescape=True) if plain else false()


async def companies(search: str, offset: int) -> list[AdminCompany]:
    query = _query().order_by(Company.created_at.desc(), Company.id)
    if search:
        query = query.where(
            Company.name.icontains(search, autoescape=True) | _tax_id_has(search)
        )
    async with system() as db:
        rows = list(await db.execute(query.limit(50).offset(offset)))
    left = await credits.left_of((row[0].id, row[0].created_by) for row in rows)
    return [_company(*row, left.get(row[0].id)) for row in rows]


async def company(company_id: UUID) -> WholeCompany:
    month = func.date_trunc("month", func.now(), "America/Sao_Paulo")
    async with system() as db:
        row = (await db.execute(_query().where(Company.id == company_id))).first()
        if not row:
            raise NotFound()
        team = await db.execute(
            select(Person, Membership.role)
            .join(Membership, Membership.person_id == Person.id)
            .where(Membership.company_id == company_id)
            .order_by(Person.name)
        )
        services = await db.scalar(
            select(func.count()).where(
                Service.company_id == company_id,
                Service.deleted_at.is_(None),
                Service.created_at >= month,
            )
        )
    found = row[0]
    left = await credits.left_of([(found.id, found.created_by)])
    return WholeCompany(
        **_company(*row, left.get(found.id)).model_dump(),
        phone=found.phone,
        city=found.city,
        services_of_the_month=services or 0,
        team=[
            PersonOfCompany(
                id=person.id,
                name=person.name,
                email=person.email,
                role=Role(role),
                seen_at=person.seen_at,
            )
            for person, role in team
        ],
    )


async def companies_of(person_id: int) -> list[CompanyOfPerson]:
    async with system() as db:
        rows = await db.execute(
            select(Company, Membership.role, CompanyPlan.plan)
            .join(Membership, Membership.company_id == Company.id)
            .outerjoin(CompanyPlan, CompanyPlan.company_id == Company.id)
            .where(Membership.person_id == person_id, Company.deleted_at.is_(None))
            .order_by(Company.name)
        )
        return [
            CompanyOfPerson(
                id=one.id,
                name=one.name,
                role=Role(role),
                plan=plan,
                suspended=one.suspended_at is not None,
            )
            for one, role, plan in rows
        ]


def _company(
    company: Company,
    plan: str | None,
    people: int,
    uses: int,
    cost: Decimal | None,
    left: int | None,
) -> AdminCompany:
    return AdminCompany(
        id=company.id,
        kind=company.kind,
        tax_id=company.tax_id,
        cnpj=company.tax_id,
        name=company.name,
        currency=company.currency,
        people=people,
        created_at=company.created_at,
        suspended=company.suspended_at is not None,
        ai_daily_limit=company.ai_daily_limit,
        credits=left,
        plan=plan,
        ai_calls=uses,
        ai_cost_usd=float(cost or 0),
    )


async def change_company(company_id: UUID, new: AdminCompanyChange) -> None:
    async with system() as db:
        company = await db.get(Company, company_id)
        if not company:
            raise NotFound()
        if new.suspended != (company.suspended_at is not None):
            company.suspended_at = datetime.now(UTC) if new.suspended else None
        company.ai_daily_limit = new.ai_daily_limit


async def totals() -> dict:
    async with system() as db:

        async def count(table, *where) -> int:
            return await db.scalar(
                select(func.count()).select_from(table).where(*where)
            )

        return {
            "companies": await count(Company, Company.deleted_at.is_(None)),
            "people": await count(Person),
            "active_people": await count(Person, Person.seen_at >= _since()),
            "services": await count(Service, Service.deleted_at.is_(None)),
            "services_by_ai": await count(
                Service, Service.source.in_(["capture", "assistant", "mcp"])
            ),
        }


async def ai_quality() -> dict:
    """The last 30 days: what the models cost, how fast they are, and how much of what
    they read people had to correct."""
    slow = [
        func.percentile_cont(part).within_group(AiCall.milliseconds)
        for part in (0.5, 0.95)
    ]
    seconds = func.nullif(func.sum(AiCall.milliseconds), 0) / 1000.0
    async with system() as db:
        by_model = await db.execute(
            select(
                AiCall.task,
                AiCall.model,
                func.count().label("calls"),
                func.avg(case((AiCall.ok, 0.0), else_=1.0)).label("failed"),
                func.avg(case((AiCall.used_fallback, 1.0), else_=0.0)).label(
                    "fallback"
                ),
                func.sum(AiCall.cost_usd).cast(Float).label("cost_usd"),
                func.avg(AiCall.cost_usd).cast(Float).label("cost_per_call"),
                func.sum(AiCall.input_tokens).label("input_tokens"),
                func.sum(AiCall.output_tokens).label("output_tokens"),
                (func.sum(AiCall.output_tokens) / seconds)
                .cast(Float)
                .label("tokens_per_second"),
                slow[0].label("p50_ms"),
                slow[1].label("p95_ms"),
            )
            .where(AiCall.created_at >= _since())
            .group_by(AiCall.task, AiCall.model)
            .order_by(func.count().desc())
        )
        models = [dict(row._mapping) for row in by_model]

        recent = DraftReview.created_at >= _since()
        reviewed = await db.scalar(
            select(func.count()).select_from(DraftReview).where(recent)
        )
        untouched = await db.scalar(
            select(func.count())
            .select_from(DraftReview)
            .where(recent, func.jsonb_array_length(DraftReview.corrected) == 0)
        )

        async def by_field(column) -> dict[str, int]:
            name = func.jsonb_array_elements_text(column).label("name")
            names = select(name).where(recent).subquery()
            rows = await db.execute(
                select(names.c.name, func.count()).group_by(names.c.name)
            )
            return dict(rows.all())  # type: ignore[arg-type]

        read = await by_field(DraftReview.read)
        corrected = await by_field(DraftReview.corrected)
    return {
        "days": DAYS,
        "models": models,
        "reviewed": reviewed,
        "untouched": untouched,
        "fields": sorted(
            (
                {"name": name, "read": times, "corrected": corrected.get(name, 0)}
                for name, times in read.items()
            ),
            key=lambda field: -field["corrected"] / field["read"],
        ),
    }
