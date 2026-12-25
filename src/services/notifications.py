"""Emails, which ARTA.Notifications writes and sends."""

import httpx
from loguru import logger

from src.config.env import Config
from src.services.arta import ask

KINDS = {
    "company": {
        "en": "the access to a company",
        "pt-BR": "o acesso a uma empresa",
        "es": "el acceso a una empresa",
    },
    "service": {"en": "a service", "pt-BR": "um serviço", "es": "un servicio"},
}


async def tell_shared(
    *, to: str, from_name: str, kind: str, name: str, path: str, key: str, language: str
) -> bool:
    """Says that something was shared. False when the email didn't go out: what was
    shared stays shared."""
    if not (Config.NOTIFICATIONS_URL and Config.NOTIFICATIONS_API_KEY):
        return False
    body = {
        "template": "shared-with-you",
        "to": to,
        "from_name": from_name,
        "item": {"kind": KINDS[kind], "name": name},
        "link": f"{Config.APP_URL}{path}",
        "language": language or "pt-BR",
        "idempotency_key": key,
    }
    try:
        response = await ask(
            "POST",
            f"{Config.NOTIFICATIONS_URL}/emails",
            Config.NOTIFICATIONS_API_KEY,
            Config.NOTIFICATIONS_BYPASS_SECRET,
            timeout=40,
            json=body,
        )
    except httpx.HTTPError as error:
        logger.error(f"ARTA.Notifications failed: {type(error).__name__}")
        return False
    if not response.is_success:
        logger.error(f"ARTA.Notifications answered {response.status_code}")
    return response.is_success
