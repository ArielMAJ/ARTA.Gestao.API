"""One space and one company for free, for each person. The others begin with a plan."""

import asyncio

import pytest
from sqlalchemy import text

from src.database.engine import system
from src.services import plans
from tests.e2e.test_plans import billing  # noqa: F401


@pytest.fixture
def shop(billing):  # noqa: F811
    billing.free = True
    return billing


async def later() -> None:
    """The last answer of ARTA.Billing is old."""
    async with system() as db:
        await db.execute(
            text("UPDATE company_plans SET checked_at = now() - interval '1 hour'")
        )
    plans._known.clear()


def new(kind="company", **more) -> dict:
    return {"name": f"Uma {kind}", "kind": kind, **more}


async def free_kinds(client) -> list[str]:
    return (await client.get("/me")).json()["free_kinds"]


def code_of(response) -> str:
    return response.json()["error"]["code"]


@pytest.fixture
async def ana(shop, world, client_of):
    return client_of(world.add("Ana"))


async def test_one_of_each_is_free(shop, ana):
    assert await free_kinds(ana) == ["personal", "company"]
    for kind in ("company", "personal"):
        made = await ana.post("/companies", json=new(kind))
        assert made.json()["plan_state"] == "open"
        refused = await ana.post("/companies", json=new(kind))
        assert (refused.status_code, code_of(refused)) == (403, "COMPANY_NEEDS_PLAN")
    assert await free_kinds(ana) == []


async def test_without_plans_nobody_is_limited(world, client_of):
    ana = client_of(world.add("Ana"))
    for _ in range(3):
        made = await ana.post("/companies", json=new())
        assert made.json()["plan_state"] == "open"
    assert await free_kinds(ana) == ["personal", "company"]


async def test_two_at_once_are_not_both_free(shop, ana):
    made = await asyncio.gather(*(ana.post("/companies", json=new()) for _ in range(4)))
    assert sorted(one.status_code for one in made) == [201, 403, 403, 403]


async def test_who_was_invited_already_has_a_company(office, shop):
    """And it doesn't matter who pays for it."""
    assert await free_kinds(office.staff) == ["personal"]
    assert code_of(await office.staff.post("/companies", json=new())) == (
        "COMPANY_NEEDS_PLAN"
    )
    # Who left isn't in any
    me = office.people["staff"]["id"]
    gone = await office.staff.delete(f"{office.url}/team/{me}")
    assert gone.status_code == 204
    assert await free_kinds(office.staff) == ["personal", "company"]


async def test_the_space_of_someone_else_does_not_count(office, shop):
    async with system() as db:
        await db.execute(
            text("UPDATE companies SET kind = 'personal' WHERE id = :id"),
            {"id": office.id},
        )
    assert await free_kinds(office.staff) == ["personal", "company"]
    # Its creator had it
    assert await free_kinds(office.admin) == ["company"]


async def test_deleting_does_not_give_another_one(shop, ana):
    made = (await ana.post("/companies", json=new())).json()
    url, name = f"/companies/{made['id']}", {"name": made["name"]}
    assert (await ana.post(f"{url}/delete", json=name)).status_code == 204
    assert await free_kinds(ana) == ["personal"]
    assert (await ana.post(f"{url}/erase", json=name)).status_code == 204
    assert await free_kinds(ana) == ["personal"]


async def test_the_kind_only_changes_to_one_that_is_left(shop, ana):
    first = (await ana.post("/companies", json=new())).json()
    url = f"/companies/{first['id']}"
    # Nothing was used of the other one
    for kind in ("personal", "company"):
        changed = await ana.put(url, json=new(kind))
        assert changed.json()["kind"] == kind
    assert (await ana.post("/companies", json=new("personal"))).status_code == 201
    refused = await ana.put(url, json=new("personal"))
    assert (refused.status_code, code_of(refused)) == (409, "KIND_NEEDS_PLAN")
    # Without changing it, the others go on being saved
    assert (await ana.put(url, json={"name": "Outro"})).json()["name"] == "Outro"

    shop.free = False
    await later()
    changed = (await ana.put(url, json=new("personal"))).json()
    assert (changed["kind"], changed["plan_state"]) == ("personal", "open")
    shop.free = True
    await later()
    # It isn't the free one any more
    states = {one["id"]: one["plan_state"] for one in await companies_of(ana)}
    assert states[first["id"]] == "ended"


async def companies_of(client) -> list[dict]:
    return (await client.get("/me")).json()["companies"]


@pytest.fixture
async def second(shop, ana) -> dict:
    await ana.post("/companies", json=new())
    made = await ana.post("/companies", json=new(name="Norte", with_plan=True))
    assert made.status_code == 201, made.text
    return made.json()


async def test_another_one_only_opens_with_a_plan(shop, ana, second):
    url = f"/companies/{second['id']}"
    assert (second["needs_plan"], second["plan_state"]) == (True, "unpaid")
    forms = (await ana.get(f"{url}/forms")).json()
    # The first plan that is paid has room for all of them
    assert not any(form["archived"] for form in forms)
    said = {"data": {"text": "Oi"}}
    for method, path, body in (
        ("POST", "partners", {"json": {"name": "Norte"}}),
        ("POST", "expenses", {"json": {}}),
        ("PUT", "settings", {"json": {}}),
        ("POST", "chats/00000000-0000-4000-8000-000000000001/messages", said),
    ):
        refused = await ana.request(method, f"{url}/{path}", **body)
        assert (refused.status_code, code_of(refused)) == (403, "COMPANY_NEEDS_PLAN")
    mine = (await ana.get(f"{url}/plan")).json()
    assert mine["trial_days"] == 0

    wanted = {"plan": "team", "months": 1, "trial": True}
    paid = await ana.post(f"{url}/plan/checkout", json=wanted)
    assert paid.status_code == 200, paid.text
    _, _, asked = shop.asked[-1]
    assert (asked["pays_now"], asked["trial"]) == (True, False)
    assert asked["done_url"].endswith("/plan?paid=new")

    shop.free = False
    await ana.get(f"{url}/plan")
    assert [one["plan_state"] for one in await companies_of(ana)] == ["open", "open"]
    made = await ana.post(f"{url}/partners", json={"name": "Norte"})
    assert made.status_code == 201

    # It is only to look when the plan ends, and what is there stays
    shop.free = True
    await later()
    refused = await ana.post(f"{url}/partners", json={"name": "Sul"})
    assert (refused.status_code, code_of(refused)) == (403, "PLAN_ENDED")
    assert len((await ana.get(f"{url}/partners")).json()) == 1
    await ana.post(f"{url}/plan/checkout", json=wanted)
    assert shop.asked[-1][2]["done_url"].endswith("/plan?paid=yes")


async def test_what_was_paid_is_known_by_every_server(shop, ana, second):
    url = f"/companies/{second['id']}"
    await ana.get(f"{url}/partners")
    async with system() as db:
        await db.execute(
            text("UPDATE company_plans SET is_paid = true WHERE company_id = :id"),
            {"id": second["id"]},
        )
    made = await ana.post(f"{url}/partners", json={"name": "Norte"})
    assert made.status_code == 201


async def test_the_free_one_goes_on_without_a_plan(shop, ana):
    made = (await ana.post("/companies", json=new())).json()
    shop.free = False
    await later()
    await ana.get(f"/companies/{made['id']}/plan")
    shop.free = True
    await later()
    assert (await companies_of(ana))[0]["plan_state"] == "open"


async def test_one_that_never_opened_is_discarded(shop, ana, second):
    url = f"/companies/{second['id']}"
    shop.refuse = (409, "ALREADY_HAS_PLAN")
    refused = await ana.post(f"{url}/discard")
    # Someone paid meanwhile, and it stays
    assert (refused.status_code, code_of(refused)) == (409, "ALREADY_HAS_PLAN")
    assert len(await companies_of(ana)) == 2
    shop.refuse, shop.is_down = None, True
    assert (await ana.post(f"{url}/discard")).status_code == 503
    assert len(await companies_of(ana)) == 2
    shop.is_down = False
    assert (await ana.post(f"{url}/discard")).status_code == 204
    assert shop.asked[-1][1].endswith("/checkout/close")
    left = await companies_of(ana)
    assert [one["name"] for one in left] == ["Uma company"]
    # The free one isn't discarded like this
    refused = await ana.post(f"/companies/{left[0]['id']}/discard")
    assert refused.status_code == 409


async def test_only_an_admin_discards(office, shop, ana, second):
    refused = await office.admin.post(f"/companies/{second['id']}/discard")
    assert refused.status_code == 404
