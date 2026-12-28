"""What ARTA.Backoffice.API asks, with its own key."""

import hashlib
from uuid import uuid4

import pytest
from sqlalchemy import select

from src.config.env import Config
from src.database.engine import system
from src.database.models import PlatformLimits
from src.services import limits

KEY = "a-key-of-the-backoffice"


@pytest.fixture
def backoffice(client_of, monkeypatch):
    digest = hashlib.sha256(KEY.encode()).hexdigest()
    monkeypatch.setattr(Config, "ADMIN_KEYS_SHA256", ["0" * 64, digest])
    client = client_of(None)
    client.headers.update({"API-KEY": KEY, "X-BY": "arta:7"})
    return client


async def test_the_key_opens_what_is_of_the_platform(backoffice, office):
    await office.service()
    for path in ("totals", "ai", "companies", "limits"):
        assert (await backoffice.get(f"/admin/{path}")).status_code == 200
    whole = (await backoffice.get(f"/admin/companies/{office.id}")).json()
    assert whole["services_of_the_month"] == 1 and whole["people"] == 3
    assert [(one["name"], one["role"]) for one in whole["team"]] == [
        ("Dora Dona", "admin"),
        ("Gil Gerente", "manager"),
        ("Keila Ajuda", "staff"),
    ]
    person = office.people["manager"]["id"]
    path = f"/admin/people/{person}/companies"
    [mine] = (await backoffice.get(path)).json()
    assert (mine["id"], mine["role"]) == (office.id, "manager")
    assert not mine["suspended"]
    assert (await backoffice.get("/admin/people/999999/companies")).json() == []
    missing = "/admin/companies/00000000-0000-4000-8000-000000000000"
    assert (await backoffice.get(missing)).status_code == 404


async def test_a_company_is_found_by_its_document(backoffice, office):
    number = f"{uuid4().int % 10**12:012d}"
    tax_id = f"B-{number[:5]}.{number[5:]}"
    details = {"name": "Guincho Teste", "tax_id": tax_id}
    assert (await office.admin.put(office.url, json=details)).status_code == 200
    whole = (await backoffice.get(f"/admin/companies/{office.id}")).json()
    assert (whole["kind"], whole["tax_id"]) == ("company", tax_id)
    for search in (tax_id, f"b{number}", number):
        found = await backoffice.get("/admin/companies", params={"search": search})
        assert [one["id"] for one in found.json()] == [office.id]
    # Only punctuation isn't a document that every company has
    assert (await backoffice.get("/admin/companies?search=%25")).json() == []


async def test_a_wrong_key_opens_nothing(backoffice, office, client_of, world):
    for key in ("wrong", "0" * 64):
        backoffice.headers["API-KEY"] = key
        for path in ("totals", "companies", f"companies/{office.id}", "limits"):
            assert (await backoffice.get(f"/admin/{path}")).status_code == 404
    # Neither together with the login of someone
    office.admin.headers["API-KEY"] = "wrong"
    assert (await office.admin.get("/admin/totals")).status_code == 404
    # And the key isn't the login of anyone
    backoffice.headers["API-KEY"] = KEY
    assert (await backoffice.get("/me")).status_code == 401
    assert (await backoffice.get(f"{office.url}/services")).status_code == 401


async def test_who_changed_the_limits_is_kept(backoffice):
    limits._known = None
    before = (await backoffice.get("/admin/limits")).json()
    try:
        changed = await backoffice.put("/admin/limits", json={**before, "files": 2})
        assert changed.json()["files"] == 2
        async with system() as db:
            query = select(PlatformLimits).order_by(PlatformLimits.id.desc()).limit(1)
            last = await db.scalar(query)
        assert (last.by, last.changed_by) == ("arta:7", None)
    finally:
        await backoffice.put("/admin/limits", json=before)
