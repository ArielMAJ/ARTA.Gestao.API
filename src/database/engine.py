"""
Two ways of using the database.

`system()` sees everything, and is only for people, companies, invitations and what
admins need. `tenant()` is for what belongs to a company: it changes to a role without
privileges and says which company it is, and Postgres (row level security) hides every
other row. Forgetting a `WHERE` shows nothing of someone else.
"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from src.config.env import Config

TENANT_ROLE = "gestao_tenant"

engine = create_async_engine(Config.DATABASE_URL, **Config.ENGINE_ARGS)
_sessions = async_sessionmaker(engine, expire_on_commit=False)


@asynccontextmanager
async def system() -> AsyncIterator[AsyncSession]:
    async with _sessions() as session, session.begin():
        yield session


@asynccontextmanager
async def tenant(company_id: UUID) -> AsyncIterator[AsyncSession]:
    async with _sessions() as session, session.begin():
        # Both end with the transaction, so they never reach whoever comes next
        await session.execute(text(f"SET LOCAL ROLE {TENANT_ROLE}"))
        await session.execute(
            text("SELECT set_config('app.company_id', :company, true)"),
            {"company": str(company_id)},
        )
        yield session
