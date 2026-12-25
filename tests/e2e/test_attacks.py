"""Each of these is something that would do harm if it worked."""

import pytest

from src.config.env import Config
from src.utils import rate_limits


async def test_without_a_login(client_of, office):
    nobody = client_of(None)
    for path in ("/me", f"{office.url}/services", f"{office.url}/team", "/admin/ai"):
        assert (await nobody.get(path)).status_code == 401
    old = await nobody.get("/me", headers={"Authorization": "Bearer old"})
    assert old.json()["error"]["code"] == "REPLACED"


@pytest.mark.parametrize(
    "fields",
    [
        {"values": {"km": "NaN"}},
        {"values": {"km": "Infinity"}},
        {"values": {"km": 1e308}},
        {"values": {"km": -1}},
        {"values": {"km": True}},
        {"values": {"exit_fee": -200}},
        {"values": {"km_rate": 0.001}},
        {"values": {"nope": 1}},
        {"values": {"protocol": "a\0b"}},
        {"values": {"protocol": "x" * 301}},
        {"values": {"protocol": {"a": 1}}},
        {"values": {f"a{i}": 1 for i in range(81)}},
        {"values": {"vehicle_plate": "<script>"}},
        {"agreed_total": 1e12},
        {"date": "0001-01-01"},
        {"date": "9999-12-31"},
        {"notes": "a\0b"},
        {"notes": "x" * 2001},
        {"extras": [{"name": "x", "amount": 1}] * 21},
        {"company_id": "8a6e0804-2bd0-4672-b79d-d97027f9071a"},
        {"created_by": 1},
        {"status": "free"},
        {"partner_id": "../../x"},
    ],
)
async def test_impossible_values(office, fields):
    body = {**office.body(), **fields}
    answer = await office.admin.post(f"{office.url}/services", json=body)
    assert answer.status_code == 422, answer.text
    # Without repeating what was sent, or saying how it is made
    assert "script" not in answer.text and "pydantic" not in answer.text


async def test_broken_text(office):
    raw = b'{"date": "2026-12-13", "notes": "\\ud800"}'
    answer = await office.admin.post(
        f"{office.url}/services",
        content=raw,
        headers={"Content-Type": "application/json"},
    )
    assert answer.status_code == 422
    search = await office.admin.get(f"{office.url}/services?search=%00")
    assert search.status_code == 422
    url = f"{office.url}/services?search=' OR 1=1 --"
    assert (await office.admin.get(url)).json()["count"] == 0


async def test_huge_bodies(office):
    async def pieces():
        # Without saying the size
        for _ in range(400):
            yield b"x" * 1024

    path = f"{office.url}/services"
    assert (await office.admin.post(path, content=pieces())).status_code == 413


async def test_headers(client_of, office):
    answer = await office.admin.get(f"{office.url}/services")
    assert answer.headers["cache-control"] == "no-store"
    assert answer.headers["x-content-type-options"] == "nosniff"
    nobody = client_of(None)
    stranger = await nobody.get("/features", headers={"Origin": "https://evil.com"})
    assert "access-control-allow-origin" not in stranger.headers
    ours = await nobody.get("/features", headers={"Origin": Config.APP_URL})
    assert ours.headers["access-control-allow-origin"] == Config.APP_URL
    for path in ("/docs", "/openapi.json", "/redoc"):
        assert (await nobody.get(path)).status_code == 404


async def test_a_false_address_does_not_pass_the_limit(client_of, monkeypatch):
    monkeypatch.setitem(rate_limits.LIMITS, "login-address", (3, 60))
    nobody = client_of(None)
    codes = []
    for index in range(5):
        answer = await nobody.post(
            "/auth/login",
            json={"email": f"a{index}@example.com", "password": "x"},
            headers={
                "X-Forwarded-For": f"1.1.1.{index}",
                "X-Real-IP": f"2.2.2.{index}",
            },
        )
        codes.append(answer.status_code)
    assert codes[-1] == 429


async def test_errors_say_nothing(office, monkeypatch):
    from src.services import business

    async def explode(*_, **__):
        raise RuntimeError("secret of the house")

    monkeypatch.setattr(business, "partners", explode)
    answer = await office.admin.get(
        f"{office.url}/partners", headers={"Origin": Config.APP_URL}
    )
    assert answer.status_code == 500
    # The app has to be able to read it
    assert answer.headers["access-control-allow-origin"] == Config.APP_URL
    assert "secret" not in answer.text
