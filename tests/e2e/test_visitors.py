"""What ARTA.SSO is told about who creates an account."""

import httpx
import pytest

from src.config.env import Config

PERSON = {
    "x-real-ip": "2804:14c::1",
    "x-vercel-ip-city": "S%C3%A3o%20Paulo",
    "x-vercel-ip-country-region": "SP",
    "x-vercel-ip-country": "BR",
    "User-Agent": "Mozilla/5.0 (Android 16)",
}
NEW = {"name": "Ana Souza", "email": "ana@example.com", "password": "Right-pass1"}


@pytest.fixture
def heard(world, monkeypatch):
    """The headers that arrived in ARTA.SSO, by address."""
    found: dict[str, dict[str, str]] = {}
    login = {"access_token": "t", "expires_at": "2026-12-25T10:00:00Z"}

    def listen(request: httpx.Request) -> httpx.Response:
        found[request.url.path] = {
            name: value
            for name, value in request.headers.items()
            if name.startswith("x-person")
        }
        return httpx.Response(200, json=login)

    monkeypatch.setattr(world, "_sso", listen)
    return found


async def test_who_creates_an_account(client_of, heard, monkeypatch):
    monkeypatch.setattr(Config, "CLIENT_ADDRESS_HEADER", "x-real-ip")
    answer = await client_of(None).post("/auth/register", json=NEW, headers=PERSON)
    assert answer.status_code == 200
    assert heard["/user/register"] == {
        "x-person-ip": "2804%3A14c%3A%3A1",
        "x-person-location": "S%C3%A3o%20Paulo%2C%20SP%2C%20BR",
        "x-person-device": "Mozilla/5.0%20%28Android%2016%29",
    }
    # And who logs in, to recognize the device later. Nothing else has to know it
    assert heard["/auth/token"] == heard["/user/register"]
    others = heard.keys() - {"/user/register", "/auth/token"}
    assert not any(heard[path] for path in others)


async def test_without_a_proxy_nobody_can_lie(client_of, heard):
    await client_of(None).post("/auth/register", json=NEW, headers=PERSON)
    said = heard["/user/register"]
    assert "x-person-location" not in said
    assert said.get("x-person-ip") != "2804%3A14c%3A%3A1"
