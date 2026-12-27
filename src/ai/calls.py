"""Writes down what each request to a model cost, how long it took and how it ended."""

import time
from uuid import uuid4

from src.ai import models
from src.config.env import Config
from src.database.engine import tenant
from src.database.models import AiCall
from src.exceptions.errors import ApiError
from src.services import credits
from src.services.access import Member


async def generate(member: Member, task: str, *args, **options) -> models.Reply:
    began = time.monotonic()
    try:
        reply = await models.generate(*args, **options)
    except ApiError as error:
        await _write(
            member,
            task,
            ok=False,
            model=Config.AI_MODEL,
            cost_usd=getattr(error, "wasted_usd", 0),
            milliseconds=round((time.monotonic() - began) * 1000),
        )
        raise
    await _write(
        member,
        task,
        ok=True,
        model=reply.model,
        used_fallback=reply.used_fallback,
        input_tokens=reply.input_tokens,
        output_tokens=reply.output_tokens,
        cost_usd=reply.cost_usd + reply.wasted_usd,
        milliseconds=reply.milliseconds,
    )
    # The company only pays for the answer that it got
    credits.spend(float(reply.cost_usd))
    return reply


async def _write(member: Member, task: str, **fields: object) -> None:
    async with tenant(member.company_id) as db:
        db.add(
            AiCall(
                id=uuid4(),
                company_id=member.company_id,
                person_id=member.person_id,
                task=task,
                **fields,
            )
        )
