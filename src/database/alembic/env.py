import asyncio

from alembic import context
from sqlalchemy import Connection, NullPool, text
from sqlalchemy.ext.asyncio import create_async_engine

from src.config.env import Config
from src.database.models import Base


def migrate(connection: Connection) -> None:
    context.configure(connection=connection, target_metadata=Base.metadata)
    with context.begin_transaction():
        # Many instances can start at the same time, and only one can do it
        connection.execute(text("SELECT pg_advisory_xact_lock(5150040)"))
        context.run_migrations()


async def run() -> None:
    engine = create_async_engine(Config.DATABASE_URL, poolclass=NullPool)
    async with engine.connect() as connection:
        await connection.run_sync(migrate)
    await engine.dispose()


asyncio.run(run())
