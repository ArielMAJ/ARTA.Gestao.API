from fastapi import APIRouter
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from src.config.env import Config
from src.database.engine import system
from src.exceptions.errors import Unavailable
from src.utils.rate_limits import redis_works

router = APIRouter(tags=["Monitoring"])


@router.get("/health")
async def health() -> dict[str, str]:
    """It is running."""
    return {"status": "ok", "version": Config.VERSION}


@router.get("/ready")
async def ready() -> dict[str, str]:
    """What it needs works."""
    try:
        async with system() as db:
            await db.execute(text("SELECT 1"))
    except (SQLAlchemyError, OSError):
        raise Unavailable() from None
    if not await redis_works() or not Config.SSO_URL:
        raise Unavailable()
    return {"status": "ok"}
