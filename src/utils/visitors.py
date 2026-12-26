"""
Who is asking, for ARTA.SSO to say in the email about a new account: it only sees this
service.
"""

from contextvars import ContextVar
from urllib.parse import quote, unquote

from fastapi import Request

from src.config.env import Config

LONGEST_DEVICE = 500
PLACES = ("city", "country-region", "country")

visitor: ContextVar[dict[str, str] | None] = ContextVar("visitor", default=None)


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
