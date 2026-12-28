"""
Who is asking, for ARTA.SSO to say in the email about a new account: it only sees this
service.
"""

import re
from base64 import urlsafe_b64encode
from contextvars import ContextVar
from hashlib import sha256
from ipaddress import ip_address, ip_network
from urllib.parse import quote, unquote

from fastapi import Request

from src.config.env import Config

LONGEST_DEVICE = 500
PLACES = ("city", "country-region", "country")

country: ContextVar[str | None] = ContextVar("country", default=None)
"""Of the connection, with two letters. None when it isn't known"""
visitor: ContextVar[dict[str, str] | None] = ContextVar("visitor", default=None)


def country_of(request: Request) -> str | None:
    """Only from the proxy, as anyone can write a header."""
    if not Config.CLIENT_ADDRESS_HEADER:
        return None
    found = request.headers.get("x-vercel-ip-country", "").upper()
    return found if re.fullmatch(r"[A-Z]{2}", found) else None


def looks_of(screen: str) -> str | None:
    """
    The same for the same device in the same network, and also for two that are equal.
    ARTA.Billing hashes it again with a key, so nobody can go back to an address.
    """
    who = visitor.get() or {}
    if not screen or "X-Person-IP" not in who:
        return None
    try:
        address = ip_address(unquote(who["X-Person-IP"]))
    except ValueError:
        return None
    # Phones and houses change the end of theirs all the time
    size = 24 if address.version == 4 else 48
    network = ip_network(f"{address}/{size}", strict=False)
    whole = "|".join([str(network), who.get("X-Person-Device", ""), screen])
    return urlsafe_b64encode(sha256(whole.encode()).digest()).decode().rstrip("=")


def headers_of(request: Request) -> dict[str, str]:
    """
    Only what the proxy in front of here says is trusted. They go as in an address, as a
    header can't have every letter.
    """
    proxy = Config.CLIENT_ADDRESS_HEADER
    address = request.client.host if request.client else ""
    places: list[str] = []
    if proxy:
        address = request.headers.get(proxy, "")
        found = (request.headers.get(f"x-vercel-ip-{name}", "") for name in PLACES)
        places = [unquote(place) for place in found if place]
    known = {
        "X-Person-IP": address,
        "X-Person-Location": ", ".join(places),
        "X-Person-Device": request.headers.get("user-agent", "")[:LONGEST_DEVICE],
    }
    return {name: quote(value) for name, value in known.items() if value}
