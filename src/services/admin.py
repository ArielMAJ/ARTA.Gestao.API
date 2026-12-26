"""What takes care of the platform sees. It counts, and never opens what a company
wrote."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import UUID

from sqlalchemy import Float, case, func, select

from src.database.engine import system
from src.database.models import (
    AiCall,
    CaptureReview,
    Company,
    Membership,
    Person,
    Service,
)
from src.exceptions.errors import NotFound
from src.schemas.accounts import AdminCompany, AdminCompanyChange
from src.services import credits

DAYS = 30


def _since() -> datetime:
    return datetime.now(UTC) - timedelta(days=DAYS)


async def companies(search: str, offset: int) -> list[AdminCompany]:
    people = (
        select(func.count())
        .where(Membership.company_id == Company.id)
        .scalar_subquery()
    )
    recent = [AiCall.company_id == Company.id, AiCall.created_at >= _since()]
    uses = select(func.count()).where(*recent).scalar_subquery()
    cost = select(func.sum(AiCall.cost_usd)).where(*recent).scalar_subquery()
    query = (
        select(Company, people, uses, cost)
        .where(Company.deleted_at.is_(None))
        .order_by(Company.created_at.desc(), Company.id)
    )
    if search:
        query = query.where(
            Company.name.icontains(search, autoescape=True)
            | Company.cnpj.contains(search, autoescape=True)
        )
    async with system() as db:
        rows = list(await db.execute(query.limit(50).offset(offset)))
    left = await credits.left_of((row[0].id, row[0].created_by) for row in rows)
    return [_company(*row, left.get(row[0].id)) for row in rows]


def _company(
    company: Company, people: int, uses: int, cost: Decimal | None, left: int | None
) -> AdminCompany:
    return AdminCompany(
        id=company.id,
        cnpj=company.cnpj,
        name=company.name,
        currency=company.currency,
        people=people,
        created_at=company.created_at,
        suspended=company.suspended_at is not None,
        ai_daily_limit=company.ai_daily_limit,
        credits=left,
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

        recent = CaptureReview.created_at >= _since()
        reviewed = await db.scalar(
            select(func.count()).select_from(CaptureReview).where(recent)
        )
        untouched = await db.scalar(
            select(func.count())
            .select_from(CaptureReview)
            .where(recent, func.jsonb_array_length(CaptureReview.corrected) == 0)
        )

        async def by_field(column) -> dict[str, int]:
            name = func.jsonb_array_elements_text(column).label("name")
            names = select(name).where(recent).subquery()
            rows = await db.execute(
                select(names.c.name, func.count()).group_by(names.c.name)
            )
            return dict(rows.all())  # type: ignore[arg-type]

        read = await by_field(CaptureReview.read)
        corrected = await by_field(CaptureReview.corrected)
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
