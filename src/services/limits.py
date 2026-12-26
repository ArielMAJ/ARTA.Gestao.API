"""What can be sent to the AI. An admin of the platform changes it in the app."""

import time

from sqlalchemy import select

from src.database.engine import system
from src.database.models import PlatformLimits
from src.schemas.limits import Limits

REMEMBER_FOR = 15
_known: tuple[float, Limits] | None = None


async def current() -> Limits:
    global _known
    if _known and _known[0] > time.monotonic():
        return _known[1]
    async with system() as db:
        kept = await db.scalar(
            select(PlatformLimits.values).order_by(PlatformLimits.id.desc()).limit(1)
        )
    found = Limits(**(kept or {}))
    _known = (time.monotonic() + REMEMBER_FOR, found)
    return found


async def change(new: Limits, changed_by: int) -> Limits:
    """Each change is a new line, so that who made it isn't lost."""
    global _known
    async with system() as db:
        db.add(PlatformLimits(values=new.model_dump(), changed_by=changed_by))
    _known = None
    return new
