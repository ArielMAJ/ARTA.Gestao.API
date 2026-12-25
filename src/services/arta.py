"""Requests to the ARTA services, also when Vercel's protection is in front of them."""

import httpx

# One for each process, to use the same connections again
_client = httpx.AsyncClient(
    # Tries again only when it couldn't connect
    transport=httpx.AsyncHTTPTransport(retries=2),
    timeout=20,
)


async def ask(
    method: str,
    url: str,
    key: str,
    bypass: str,
    *,
    headers: dict[str, str] | None = None,
    timeout: float = 20,  # noqa: ASYNC109
    **body: object,
) -> httpx.Response:
    return await _client.request(
        method,
        url,
        headers={
            "API-KEY": key,
            **({"x-vercel-protection-bypass": bypass} if bypass else {}),
            **(headers or {}),
        },
        timeout=timeout,
        **body,  # type: ignore[arg-type]
    )
