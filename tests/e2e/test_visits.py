"""Who takes care of the platform opens the app as one of its users."""

import re
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import select

from src.database.engine import system
from src.database.models import Person
from src.services import visits

CODE = "c" * 40


@pytest.fixture
def visit(world, office, client_of):
    """Opens the app as someone of the company, with the code of the backoffice."""

    async def open_as(role: str = "admin", *, can_change: bool = False):
        person = office.people[role]
        ends_at = datetime.now(UTC) + timedelta(minutes=30)
        mark = {"by": "Ariel", "can_change": can_change, "ends_at": str(ends_at)}
        token = f"token-visit{person['id']}{can_change}"
        world.people[token] = {**person, "visit": mark}
        world.sso["/auth/visit"] = httpx.Response(
            200,
            json={
                "access_token": token,
                "token_type": "Bearer",
                "expires_at": str(ends_at),
            },
        )
        answer = await client_of(None).post("/auth/visit", json={"code": CODE})
        assert answer.status_code == 200, answer.text
        client = client_of(None)
        client.headers["Authorization"] = f"Bearer {answer.json()['access_token']}"
        return client

    return open_as


def code_of(answer: httpx.Response) -> str:
    return answer.json()["error"]["code"]


async def test_a_visit_sees_what_the_user_sees_and_only_looks(office, visit):
    service = await office.service(office.staff, protocol="seen")
    looking = await visit("staff")
    me = (await looking.get("/me")).json()
    assert (me["name"], me["visit"]["by"]) == ("Keila Ajuda", "Ariel")
    assert me["visit"]["can_change"] is False and me["is_admin"] is False
    assert (await office.staff.get("/me")).json()["visit"] is None
    # The same role as the user, neither more nor less
    path = f"{office.url}/services"
    [seen] = (await looking.get(path)).json()["items"]
    [own] = (await office.staff.get(path)).json()["items"]
    assert seen == own
    assert (await looking.get(f"{office.url}/history")).status_code == (
        await office.staff.get(f"{office.url}/history")
    ).status_code

    refused = await looking.post(path, json=office.body(values={"km": 1}))
    assert (refused.status_code, code_of(refused)) == (403, "VISIT_ONLY_LOOKS")
    refused = await looking.delete(f"{path}/{service['id']}")
    assert code_of(refused) == "VISIT_ONLY_LOOKS"
    # A preview of the price changes nothing
    body = {"form_id": office.forms["Guincho"], "values": {"exit_fee": 180}}
    price = await looking.post(f"{office.url}/price", json=body)
    assert price.status_code == 200, price.text


async def test_the_company_sees_who_was_there(office, visit):
    changing = await visit("admin", can_change=True)
    created = await changing.post(f"{office.url}/services", json=office.body())
    assert created.status_code == 201, created.text
    await office.service()
    history = (await office.admin.get(f"{office.url}/history")).json()["items"]
    own, by_support, opened = history[:3]
    assert (own["action"], own["by_support"]) == ("created", False)
    assert (by_support["action"], by_support["by_support"]) == ("created", True)
    assert by_support["person_name"] == "Dora Dona"
    assert (opened["module"], opened["action"]) == ("logins", "visited")
    assert opened["by_support"] and opened["details"] == {"can_change": True}


async def test_what_is_only_of_the_user_is_closed(office, visit):
    changing = await visit("admin", can_change=True)
    one = uuid4()
    closed = (
        ("POST", "/companies"),
        ("POST", f"{office.url}/delete"),
        ("POST", f"{office.url}/restore"),
        ("POST", f"{office.url}/erase"),
        ("POST", f"{office.url}/invitations"),
        ("PUT", f"{office.url}/team/{office.people['staff']['id']}"),
        ("DELETE", f"{office.url}/team/{office.people['staff']['id']}"),
        ("POST", "/invitations/accept"),
        ("POST", f"{office.url}/connections"),
        ("POST", f"{office.url}/connect"),
        ("POST", "/connect"),
        ("PUT", f"{office.url}/credits/spending"),
        ("POST", f"{office.url}/plan/checkout"),
        ("POST", f"{office.url}/plan/cancel"),
        ("PUT", f"{office.url}/support/tickets/{one}"),
        ("GET", f"{office.url}/support/tickets/{one}"),
        ("POST", "/auth/arta/disconnect"),
    )
    for method, path in closed:
        refused = await changing.request(method, path, json={})
        assert refused.status_code in (403, 422), (path, refused.text)
        if refused.status_code == 403:
            assert code_of(refused) == "ONLY_THE_USER", path
    assert (await office.staff.get("/me")).json()["companies"]


async def test_each_route_that_changes_something_was_thought_about(app):
    """A new one is closed to visits, and an old name here opens nothing."""
    routes = {
        f"{method.upper()} {path}"
        for path, methods in app.openapi()["paths"].items()
        for method in methods
    }
    assert routes >= visits.CAN_CHANGE
    assert routes >= visits.ONLY_LOOKS
    assert routes >= visits.CLOSED


PUBLIC = {
    "/auth/login",
    "/auth/logout",
    "/auth/register",
    "/auth/visit",
    "/auth/email-confirmation/confirm",
    "/auth/password-reset",
    "/auth/password-reset/confirm",
    "/auth/arta/connect",
    "/auth/arta/code",
}
"""They don't look at who is logged in"""


async def test_every_address_that_changes_something_refuses_who_only_looks(
    app, office, visit
):
    """One by one, as someone who writes the requests by hand."""
    looking = await visit("admin")
    names = {"company_id": office.id, "key": "emails", "person_id": 1}
    code = {"code": "x" * 43, "verifier": "y" * 43}
    tried = 0
    for path, methods in app.openapi()["paths"].items():
        address = re.sub(
            r"{(\w+)}", lambda name: str(names.get(name[1], uuid4())), path
        )
        for method in methods.keys() - {"get"}:
            what = f"{method.upper()} {path}"
            if path in PUBLIC or what in visits.ONLY_LOOKS:
                continue
            body = code if path == "/auth/arta" else {}
            refused = await looking.request(method, address, json=body)
            tried += 1
            if path.startswith("/admin"):
                # As for anyone who takes care of nothing
                assert refused.status_code in (403, 404), what
                continue
            assert refused.status_code == 403, (what, refused.text)
            is_open = what in visits.CAN_CHANGE
            wanted = "VISIT_ONLY_LOOKS" if is_open else "ONLY_THE_USER"
            assert code_of(refused) == wanted, what
    assert tried > 50


async def test_a_visit_isnt_a_login_of_the_user(office, visit):
    person_id = office.people["manager"]["id"]
    async with system() as db:
        before = await db.scalar(select(Person.seen_at).where(Person.id == person_id))
    looking = await visit("manager")
    await looking.get("/me")
    async with system() as db:
        after = await db.scalar(select(Person.seen_at).where(Person.id == person_id))
    assert before == after


async def test_a_code_that_doesnt_open(world, office, client_of):
    nobody = client_of(None)
    world.sso["/auth/visit"] = httpx.Response(400, json={"detail": [{"type": "x"}]})
    refused = await nobody.post("/auth/visit", json={"code": CODE})
    assert (refused.status_code, code_of(refused)) == (400, "INVALID_LINK")
    # An ordinary login isn't a visit
    token = f"token-{office.people['admin']['id']}"
    world.sso["/auth/visit"] = httpx.Response(
        200,
        json={
            "access_token": token,
            "token_type": "Bearer",
            "expires_at": str(datetime.now(UTC)),
        },
    )
    refused = await nobody.post("/auth/visit", json={"code": CODE})
    assert refused.status_code == 401


async def test_an_admin_of_the_app_isnt_one_in_a_visit(world, client_of):
    admin = world.add("Ada", id=1)
    ends_at = str(datetime.now(UTC) + timedelta(minutes=30))
    world.people["token-1"]["visit"] = {
        "by": "Ariel",
        "can_change": True,
        "ends_at": ends_at,
    }
    assert (await client_of(admin).get("/admin/totals")).status_code == 404
