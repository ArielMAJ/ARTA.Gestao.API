"""What ARTA.Backoffice.API asks, with its own key."""

from uuid import uuid4

from sqlalchemy import select

from src.database.engine import system
from src.database.models import PlatformLimits
from src.services import limits
from tests.conftest import BACKOFFICE_KEY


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
    backoffice.headers["API-KEY"] = BACKOFFICE_KEY
    assert (await backoffice.get("/me")).status_code == 401
    assert (await backoffice.get(f"{office.url}/services")).status_code == 401


async def test_no_login_takes_care_of_the_platform(app, office, client_of, world):
    """Not even the first account, which did before the backoffice."""
    first = client_of(world.add("Ada", id=1))
    assert "is_admin" not in (await first.get("/me")).json()
    names = {"company_id": office.id, "person_id": 1}
    tried = 0
    for path, methods in app.openapi()["paths"].items():
        if not path.startswith("/admin"):
            continue
        for method in methods:
            for who in (first, office.admin, client_of(None)):
                refused = await who.request(method, path.format(**names), json={})
                assert refused.status_code == 404, (method, path)
                tried += 1
    assert tried == 3 * 8
    # Nor sees the companies where it isn't
    for path in ("", "/services", "/team", "/settings", "/history", "/credits"):
        seen = await first.get(office.url + path)
        assert seen.status_code in (404, 405), path


async def test_what_other_services_have_is_not_here(backoffice, office):
    """The features and the credits, which the backoffice asks them for."""
    for path in ("features", "credits", f"companies/{office.id}/credits"):
        assert (await backoffice.get(f"/admin/{path}")).status_code == 404


async def test_a_suspended_company_is_closed(backoffice, office):
    path = f"/admin/companies/{office.id}"
    suspend = {"suspended": True, "ai_daily_limit": 5}
    await backoffice.put(path, json=suspend)
    closed = await office.admin.get(f"{office.url}/services")
    assert closed.json()["error"]["code"] == "COMPANY_SUSPENDED"
    await backoffice.put(path, json={**suspend, "suspended": False})
    assert (await office.admin.get(f"{office.url}/services")).status_code == 200
    missing = await backoffice.put(f"/admin/companies/{uuid4()}", json=suspend)
    assert missing.status_code == 404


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
