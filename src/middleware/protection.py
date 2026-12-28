"""What every request goes through before anything else."""

import time
from uuid import uuid4

from loguru import logger
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from src.ai.capture import MAX_BYTES
from src.ai.models import oidc_token
from src.exceptions.errors import ApiError, answer, on_surprise
from src.utils.rate_limits import address_of, consume
from src.utils.visitors import country, country_of, headers_of, visitor

HEADERS = {
    "Content-Security-Policy": "default-src 'none'; frame-ancestors 'none'",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Permissions-Policy": "camera=(), geolocation=(), microphone=()",
    "Referrer-Policy": "no-referrer",
    "Strict-Transport-Security": "max-age=63072000; includeSubDomains",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
}
MAX_JSON = 256 * 1024
UPLOADS = "/messages"
SUPPORT = "/support/tickets/"


class Protection:
    """Limits, headers and a line in the log, without what people wrote in it."""

    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        request = Request(scope)
        began, status = time.monotonic(), 500
        size, has_answered = 0, False
        path = request.url.path
        has_files = path.endswith(UPLOADS) or SUPPORT in path
        allowed = MAX_BYTES + MAX_JSON if has_files else MAX_JSON

        async def count(maximum: int = allowed) -> Message:
            """Counts what arrives, as the size that a request says can be a lie."""
            nonlocal size
            message = await receive()
            size += len(message.get("body", b""))
            if size > maximum:
                # The one that FastAPI lets through while it reads
                raise HTTPException(413)
            return message

        async def protect(message: Message) -> None:
            nonlocal status, has_answered
            if message["type"] == "http.response.start":
                has_answered = True
                status = message["status"]
                headers = message.setdefault("headers", [])
                present = {name.lower() for name, _ in headers}
                extra = {**HEADERS, "Cache-Control": "no-store"}
                headers.extend(
                    (name.lower().encode(), value.encode())
                    for name, value in extra.items()
                    if name.lower().encode() not in present
                )
            await send(message)

        token = oidc_token.set(request.headers.get("x-vercel-oidc-token", ""))
        person = visitor.set(headers_of(request))
        place = country.set(country_of(request))
        try:
            if path != "/health":
                await consume("address", address_of(request))
            await self.app(scope, count, protect)
        except ApiError as error:
            if has_answered:
                raise
            await answer(error)(scope, receive, protect)
        except Exception as error:
            if has_answered:
                raise
            await on_surprise(request.method, error)(scope, receive, protect)
        finally:
            oidc_token.reset(token)
            visitor.reset(person)
            country.reset(place)
            spent = (time.monotonic() - began) * 1000
            route = scope.get("route")
            logger.info(
                f"{request.method} {getattr(route, 'path', '?')} {status} "
                f"{spent:.0f}ms {uuid4().hex[:8]}"
            )
