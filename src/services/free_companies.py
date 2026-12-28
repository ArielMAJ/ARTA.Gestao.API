"""
Each person has one space of their own and one company for free. For the company, being
in another one also counts, as its owner or by an invitation, whether it pays or not.
The next ones begin with a plan. It only counts with the flag `plans`.
"""

from uuid import UUID

from sqlalchemy import exists, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from src.database.models import Company, Membership, Person
from src.schemas.accounts import KINDS


async def wait_turn(db: AsyncSession, person_id: int) -> None:
    """Two at the same time would both be the first one."""
    await db.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:name, 0))"),
        {"name": f"companies:{person_id}"},
    )


async def is_left(
    db: AsyncSession, person_id: int, kind: str, besides: UUID | None = None
) -> bool:
    """`besides` is the one that is becoming this kind. One that was deleted counts, or
    deleting and creating again would give another one."""
    which = [Company.kind == kind]
    if besides:
        which.append(Company.id != besides)
    created = exists().where(Company.created_by == person_id, *which)
    taken = [created]
    if kind == "company":
        taken.append(
            exists().where(
                Membership.person_id == person_id,
                Membership.company_id == Company.id,
                Company.deleted_at.is_(None),
                *which,
            )
        )
    if await db.scalar(select(or_(*taken))):
        return False
    person = await db.get(Person, person_id)
    return not person or kind not in person.erased_kinds


async def left(db: AsyncSession, person_id: int) -> list[str]:
    return [kind for kind in KINDS if await is_left(db, person_id, kind)]


async def remember_erased(db: AsyncSession, company: Company) -> None:
    """Its row ends, and that it was the free one doesn't."""
    if company.needs_plan:
        return
    creator = await db.get_one(Person, company.created_by, with_for_update=True)
    creator.erased_kinds = sorted({*creator.erased_kinds, company.kind})
