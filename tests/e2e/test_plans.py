import asyncio
import json
from datetime import UTC, date, datetime, timedelta
from uuid import UUID, uuid4

import httpx
import pytest
from sqlalchemy import text

from src.config.env import Config
from src.database.engine import system, tenant
from src.database.models import Partner
from src.services import arta, plans
from tests.e2e.test_forms import HOUSE
from tests.e2e.test_mcp import call, key_of

LARGE = {
    "people": 3,
    "forms": 5,
    "payers": 15,
    "records": 500,
    "history_days": 15,
    "connections": 1,
    "support_days": 3,
}
FREE = {
    "people": 1,
    "forms": 1,
    "payers": 1,
    "records": 30,
    "history_days": 3,
    "connections": 0,
}


def plan(name: str, limits: dict) -> dict:
    return {
        "id": name,
        "name": name.title(),
        "prices": {} if name == "free" else {"1": 14900, "6": 74500},
        "week": 4,
        "session": 1,
        "limits": limits,
        "referral_percent": 5,
    }


class FakeBilling:
    """What ARTA.Billing answers, and what was asked of it."""

    def __init__(self):
        self.asked: list[tuple[str, str, dict]] = []
        self.plan = plan("team", dict(LARGE))
        self.refuse: tuple[int, str] | None = None
        self.is_down = False
        self.free = False
        """Nobody has a plan that is paid"""

    async def allow(self, **limits: int) -> None:
        """Changes the plan, some minutes after the last answer."""
        self.plan["limits"] |= limits
        async with system() as db:
            await db.execute(
                text("UPDATE company_plans SET checked_at = now() - interval '1 hour'")
            )
        plans._known.clear()

    def answer(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        body = json.loads(request.content) if request.content else {}
        self.asked.append((request.method, path, body))
        self.query = dict(request.url.params)
        if self.is_down:
            raise httpx.ConnectError("down")
        if self.refuse and request.method == "POST":
            status, code = self.refuse
            return httpx.Response(status, json={"error": {"code": code}})
        if path == "/plans":
            free = plan("free", dict(FREE))
            packs = [{"id": "p20", "price": 2000, "credits": 2000}]
            offer = {"mode": "test", "currency": "brl", "packs": packs}
            offer["bought_days"] = 180
            return httpx.Response(200, json={**offer, "plans": [free, self.plan]})
        if path.endswith(("/checkout", "/credits", "/portal")):
            return httpx.Response(200, json={"url": "https://pay.example/1"})
        if path.endswith("/checkout/close"):
            return httpx.Response(204)
        if path.endswith("/coupon"):
            return httpx.Response(200, json={"percent": 20, "source": "coupon"})
        if path.endswith("/payments"):
            paid = {"plan": "team", "months": 1, "credits": 0, "amount": 14900}
            when = {"paid_at": "2026-12-01T10:00:00Z", "refunded_at": None}
            return httpx.Response(200, json=[{**paid, **when}])
        mine = {
            "mode": "test",
            "plan": self.plan,
            "status": "active",
            "months": 1,
            "price": 14900,
            "discount": {"percent": 5, "source": "referrals"},
            "code": "DORA10",
            "invited": [
                {"since": "2026-12-01T10:00:00Z", "plan": "Equipe", "percent": 5}
            ],
        }
        if self.free:
            free = {"plan": plan("free", dict(FREE)), "status": "free"}
            mine |= {**free, "months": None, "price": None, "trial_days": 3}
        return httpx.Response(200, json=mine)


@pytest.fixture
async def billing(world, monkeypatch):
    fake = FakeBilling()
    others = world.answer

    def answer(request: httpx.Request) -> httpx.Response:
        return (fake.answer if request.url.host == "billing" else others)(request)

    client = httpx.AsyncClient(transport=httpx.MockTransport(answer))
    monkeypatch.setattr(arta, "_client", client)
    monkeypatch.setattr(Config, "BILLING_URL", "http://billing")
    plans._known.clear()
    async with system() as db:
        await db.execute(text("TRUNCATE company_plans"))
    world.turn_on("plans")
    yield fake
    plans._known.clear()


def refused(response, name: str, allowed: int) -> bool:
    error = response.json()["error"]
    return (response.status_code, error["code"], error["limit"], error["allowed"]) == (
        403,
        "PLAN_LIMIT",
        name,
        allowed,
    )


async def test_each_limit_stops_the_next_one(billing, office):
    admin, url = office.admin, office.url
    await billing.allow(payers=1, records=2, forms=1, connections=1, people=3)

    assert (
        await admin.post(f"{url}/partners", json={"name": "Norte"})
    ).status_code == 201
    again = await admin.post(f"{url}/partners", json={"name": "Sul"})
    assert refused(again, "payers", 1)

    service = await office.service()
    fuel = {"category": "fuel", "date": "2026-12-06", "amount": 350.5}
    assert (await admin.post(f"{url}/expenses", json=fuel)).status_code == 201
    assert refused(await admin.post(f"{url}/expenses", json=fuel), "records", 2)
    assert refused(
        await admin.post(f"{url}/services", json=office.body()), "records", 2
    )
    # What is there is still changed, and one that is deleted leaves room for another
    path = f"{url}/services/{service['id']}"
    assert (await admin.put(path, json=office.body())).status_code == 200
    gone = await admin.delete(path)
    assert gone.status_code == 204
    assert (await admin.post(f"{url}/expenses", json=fuel)).status_code == 201
    assert refused(await admin.post(f"{path}/restore"), "records", 2)

    assert refused(await admin.post(f"{url}/forms", json=HOUSE), "forms", 1)
    asked = {"email": "new@example.com", "role": "staff"}
    assert refused(await admin.post(f"{url}/invitations", json=asked), "people", 3)


async def test_what_was_put_away_only_comes_back_with_room(billing, office):
    partners = f"{office.url}/partners"
    first = (await office.admin.post(partners, json={"name": "Norte"})).json()["id"]
    await office.admin.post(f"{partners}/{first}/archive")
    await billing.allow(payers=1, forms=1)
    assert (await office.admin.post(partners, json={"name": "Sul"})).status_code == 201
    back = await office.admin.post(f"{partners}/{first}/archive?archived=false")
    assert refused(back, "payers", 1)

    taxi = f"{office.url}/forms/{office.forms['Táxi']}"
    # It was put away when the company began, with the free plan
    back = f"{taxi}/archive?archived=false"
    assert refused(await office.admin.post(back), "forms", 1)
    await billing.allow(forms=2)
    assert (await office.admin.post(back)).status_code == 204
    # Changing one is not one more
    assert (
        await office.admin.put(f"{partners}/{first}", json={"name": "N"})
    ).is_success


async def test_two_at_once_do_not_pass_together(billing, office):
    await billing.allow(payers=1)
    path = f"{office.url}/partners"
    async with tenant(UUID(office.id)) as db:
        await plans.make_room(db, UUID(office.id), "payers", 1)
        second = asyncio.create_task(office.admin.post(path, json={"name": "B"}))
        await asyncio.sleep(0.5)
        # It waits for the first one, to count it too
        assert not second.done()
        db.add(Partner(id=uuid4(), company_id=UUID(office.id), name="A", rates={}))
    assert refused(await second, "payers", 1)


async def test_an_invitation_also_takes_a_place(billing, world, office, client_of):
    await billing.allow(people=4)
    path = f"{office.url}/invitations"
    zeca = world.add("Zeca")
    asked = {"email": zeca["email"], "role": "staff"}
    assert (await office.admin.post(path, json=asked)).status_code == 201
    # The same person again is not one more
    invited = await office.admin.post(path, json=asked)
    assert invited.status_code == 201, invited.text
    other = {"email": "other@example.com", "role": "staff"}
    assert refused(await office.admin.post(path, json=other), "people", 4)
    # The plan became smaller before the answer
    await billing.allow(people=3)
    token = {"token": invited.json()["link"].split("#token=")[1]}
    late = await client_of(zeca).post("/invitations/accept", json=token)
    assert refused(late, "people", 3)
    await billing.allow(people=4)
    assert (
        await client_of(zeca).post("/invitations/accept", json=token)
    ).status_code == 200


async def test_integrations(billing, world, office, client_of):
    world.turn_on("mcp")
    nobody = client_of(None)
    key = await key_of(office.admin, office)
    more = {"name": "Outra", "can_write": False}
    assert refused(
        await office.admin.post(f"{office.url}/connections", json=more),
        "connections",
        1,
    )
    assert not (await call(nobody, key, "describe_company")).get("isError")
    # The ones that exist stop with a plan that has none
    await billing.allow(connections=0)
    stopped = await call(nobody, key, "describe_company")
    assert stopped["isError"] and "PLAN_LIMIT" in stopped["content"][0]["text"]
    assert (await office.admin.get(f"{office.url}/connections")).status_code == 200


async def test_nothing_is_limited_without_the_flag(billing, world, office):
    await billing.allow(payers=0, records=0)
    world.turn_off("plans")
    billing.asked.clear()
    await office.service()
    made = await office.admin.post(f"{office.url}/partners", json={"name": "Norte"})
    assert made.status_code == 201
    assert not [one for one in billing.asked if office.id in one[1]]
    for path in ("/plans", f"{office.url}/plan", f"{office.url}/plan/payments"):
        assert (await office.admin.get(path)).status_code in (403, 404)
    buying = await office.admin.post(
        f"{office.url}/plan/checkout", json={"plan": "team", "months": 1}
    )
    assert buying.status_code in (403, 404)


async def test_without_an_answer_the_limits_go_on_as_they_were(billing, office):
    await billing.allow(payers=0)
    path = f"{office.url}/partners"
    assert refused(await office.admin.post(path, json={"name": "A"}), "payers", 0)
    async with system() as db:
        await db.execute(
            text("UPDATE company_plans SET checked_at = now() - interval '2 days'")
        )
    billing.is_down = True
    plans._known.clear()
    assert refused(await office.admin.post(path, json={"name": "A"}), "payers", 0)
    # Nobody is stopped by what was never known
    async with system() as db:
        await db.execute(text("TRUNCATE company_plans"))
    plans._known.clear()
    assert (await office.admin.post(path, json={"name": "A"})).status_code == 201
    page = await office.admin.get(f"{office.url}/plan")
    assert page.json()["error"]["code"] == "PLANS_UNAVAILABLE"


async def test_a_new_company_begins_with_one_type(billing, world, client_of):
    dora = client_of(world.add("Dora"))
    new = {"tax_id": "11.222.333/0001-81", "name": "Nova", "first_form": "Táxi"}
    made = await dora.post("/companies", json={**new, "invite_code": " ana-7 "})
    assert made.status_code == 201, made.text
    company = f"/companies/{made.json()['id']}"
    found = (await dora.get(f"{company}/forms")).json()
    assert [one["name"] for one in found if not one["archived"]] == ["Táxi"]
    assert len(found) == 3
    [(_, path, body)] = [one for one in billing.asked if one[0] == "PUT"]
    assert path == f"/owners/{made.json()['id']}"
    assert (body["code"], body["document"]) == ("ANA-7", "11222333000181")
    # It is created also when the plans don't answer
    billing.is_down = True
    other = {"name": "Dora", "kind": "personal"}
    assert (await dora.post("/companies", json=other)).status_code == 201


async def test_the_plan_of_the_company(billing, office):
    await office.service()
    found = (await office.admin.get(f"{office.url}/plan")).json()
    assert found["uses"]["people"] == {"used": 3, "allowed": 3}
    assert found["uses"]["records"] == {"used": 1, "allowed": 500}
    assert (found["price"], found["code"]) == (14900, "DORA10")
    assert found["invited"][0]["percent"] == 5
    # Who isn't an admin sees the limits, and nothing about money
    for who in (office.manager, office.staff):
        seen = (await who.get(f"{office.url}/plan")).json()
        assert seen["uses"] == found["uses"]
        assert not (seen["price"] or seen["code"] or seen["invited"])
        assert seen["discount"] is None
    offered = (await office.staff.get("/plans")).json()
    assert [one["id"] for one in offered["plans"]]
    assert offered["bought_days"] == 180


async def test_only_admins_buy(billing, office, make_office):
    chosen = {"plan": "team", "months": 6}
    actions = {
        "checkout": {**chosen, "coupon": "natal20"},
        "coupon": {**chosen, "coupon": "natal20"},
        "credits": {"pack": "p20"},
        "change": chosen,
        "portal": None,
        "cancel": None,
        "resume": None,
        "start": None,
    }
    stranger = (await make_office()).admin
    billing.asked.clear()
    for name, body in actions.items():
        path = f"{office.url}/plan/{name}"
        for who in (office.manager, office.staff):
            assert (await who.post(path, json=body)).status_code == 403
        assert (await stranger.post(path, json=body)).status_code == 404
    assert not [one for one in billing.asked if one[0] == "POST"]
    for name, body in actions.items():
        done = await office.admin.post(f"{office.url}/plan/{name}", json=body)
        assert done.status_code == 200, (name, done.text)
    sent = {path.rsplit("/", 1)[1]: body for kind, path, body in billing.asked if body}
    assert sent["checkout"]["coupon"] == "NATAL20"
    assert sent["checkout"]["person"] == str(office.people["admin"]["id"])
    assert sent["checkout"]["done_url"].startswith(Config.APP_URL)
    # Where the email about a trial says that it can be cancelled
    assert sent["checkout"]["plan_url"] == f"{Config.APP_URL}/plan"
    assert sent["checkout"]["app"] == "ARTA Gestão"
    assert sent["credits"]["pack"] == "p20"
    paid = await office.admin.get(f"{office.url}/plan/payments")
    assert paid.json()[0]["amount"] == 14900
    assert (await office.staff.get(f"{office.url}/plan/payments")).status_code == 403


@pytest.mark.parametrize(
    ("status", "code", "answer", "said"),
    [
        (403, "COUPON_REFUSED", 422, "COUPON_REFUSED"),
        (402, "PAYMENT_REFUSED", 402, "PAYMENT_REFUSED"),
        (409, "ALREADY_HAS_PLAN", 409, "ALREADY_HAS_PLAN"),
        (409, "TRIAL_USED", 409, "TRIAL_USED"),
        (401, "SECRET_REASON", 503, "PLANS_UNAVAILABLE"),
        (500, "UNEXPECTED", 503, "PLANS_UNAVAILABLE"),
    ],
)
async def test_what_is_refused(billing, office, status, code, answer, said):
    billing.refuse = (status, code)
    chosen = {"plan": "team", "months": 1}
    refusal = await office.admin.post(f"{office.url}/plan/checkout", json=chosen)
    assert refusal.status_code == answer
    assert refusal.json()["error"]["code"] == said


@pytest.mark.parametrize(
    "body",
    [
        {"plan": "../x", "months": 1},
        {"plan": "team", "months": 12},
        {"plan": "team", "months": 1, "coupon": "a b"},
        {"plan": "team", "months": 1, "done_url": "https://evil.example"},
    ],
)
async def test_wrong_requests(billing, office, body):
    sent = await office.admin.post(f"{office.url}/plan/checkout", json=body)
    asked = [one for one in billing.asked if one[1].endswith("/checkout")]
    # What isn't of the person to choose never leaves
    assert sent.status_code == 422 or "evil" not in json.dumps(asked)


# The history


async def age(office, days: float) -> None:
    async with system() as db:
        await db.execute(
            text(
                "UPDATE events SET created_at = now() - make_interval(hours => :hours)"
                " WHERE company_id = :company"
            ),
            {"hours": int(days * 24), "company": office.id},
        )


async def count_events(office) -> int:
    async with system() as db:
        found = await db.execute(
            text("SELECT count(*) FROM events WHERE company_id = :id"),
            {"id": office.id},
        )
        return found.scalar_one()


async def test_the_history_ends_with_the_plan(billing, office, make_office):
    await office.service()

    async def seen() -> int:
        found = await office.admin.get(f"{office.url}/history")
        return len(found.json()["items"])

    assert await seen() > 1
    await age(office, 14.5)
    assert await seen() > 1
    await age(office, 15.5)
    assert await seen() == 0
    assert await count_events(office) > 1
    # What someone writes, also of another company, takes the old ones away
    other = await make_office()
    await other.service()
    assert await count_events(office) == 0
    assert await count_events(other) > 1


async def test_fewer_days_wait_two_weeks(billing, office):
    await office.service()
    await office.admin.get(f"{office.url}/plan")
    await age(office, 10)
    await billing.allow(history_days=3)
    await office.admin.get(f"{office.url}/plan")

    async def seen() -> int:
        found = await office.admin.get(f"{office.url}/history")
        return len(found.json()["items"])

    # Who goes back to the plan in these days finds everything
    await office.service()
    assert await seen() > 2
    async with system() as db:
        await db.execute(
            text("UPDATE company_plans SET lowered_at = now() - interval '15 days'")
        )
    plans._known.clear()
    assert await seen() == 1
    await office.service()
    assert await count_events(office) == 2


async def test_no_company_can_delete_its_history(billing, office):
    with pytest.raises(Exception, match="permission denied"):
        async with tenant(office.id) as db:
            await db.execute(text("DELETE FROM events"))
    with pytest.raises(Exception, match="permission denied"):
        async with tenant(office.id) as db:
            await db.execute(text("UPDATE company_plans SET history_days = 900"))


# What was deleted


async def test_deleted_items_have_their_page(office):
    mine = await office.service(office.staff)
    other = await office.service()
    fuel = {"category": "fuel", "date": "2026-12-06", "amount": 350.5}
    spent = (await office.admin.post(f"{office.url}/expenses", json=fuel)).json()
    for path in (
        f"services/{mine['id']}",
        f"services/{other['id']}",
        f"expenses/{spent['id']}",
    ):
        gone = await office.admin.delete(f"{office.url}/{path}")
        assert gone.status_code == 204
    path = f"{office.url}/deleted"
    found = (await office.admin.get(path)).json()
    assert [one["id"] for one in found] == [spent["id"], other["id"], mine["id"]]
    assert found[0]["total"] == "350.50" and "Guincho" in found[1]["name"]
    ends = datetime.fromisoformat(found[0]["ends_at"]) - datetime.now(UTC)
    assert timedelta(days=29) < ends <= timedelta(days=30)
    assert date.fromisoformat(found[0]["date"]) == date(2026, 12, 6)
    assert [one["id"] for one in (await office.staff.get(path)).json()] == [mine["id"]]

    # After 30 days it doesn't come back
    async with system() as db:
        await db.execute(
            text("UPDATE services SET deleted_at = now() - interval '31 days'")
        )
    left = (await office.admin.get(path)).json()
    assert [one["id"] for one in left] == [spent["id"]]
    late = await office.admin.post(f"{office.url}/services/{mine['id']}/restore")
    assert late.status_code == 404


ABROAD = {"x-real-ip": "81.2.69.160", "x-vercel-ip-country": "PT"}
FROM = {"browser": "b" * 32, "screen": "390x844x3|Europe/Lisbon|pt-PT"}


async def test_the_place_of_the_person_goes_to_billing(billing, office, monkeypatch):
    # Without a proxy anyone could say where they are
    await office.admin.get("/plans", headers=ABROAD)
    assert "country" not in billing.query
    monkeypatch.setattr(Config, "CLIENT_ADDRESS_HEADER", "x-real-ip")
    await office.admin.get("/plans", headers=ABROAD)
    assert billing.query == {"country": "PT"}
    await office.admin.get(f"{office.url}/plans", headers=ABROAD)
    assert billing.query == {"country": "PT", "owner": office.id}
    await office.admin.get(f"{office.url}/plan", headers=ABROAD)
    assert billing.query == {"country": "PT"}
    wrong = {**ABROAD, "x-vercel-ip-country": "../"}
    await office.admin.get("/plans", headers=wrong)
    assert "country" not in billing.query


async def test_only_its_company_sees_its_plans(billing, office, make_office):
    stranger = (await make_office()).admin
    assert (await stranger.get(f"{office.url}/plans")).status_code == 404


async def test_what_recognizes_who_already_had_a_trial(billing, office, monkeypatch):
    monkeypatch.setattr(Config, "CLIENT_ADDRESS_HEADER", "x-real-ip")
    path = f"{office.url}/plan/checkout"

    async def looks(address: str, **changes) -> str:
        body = {"plan": "team", "months": 1, **FROM, **changes}
        head = {**ABROAD, "x-real-ip": address}
        done = await office.admin.post(path, json=body, headers=head)
        assert done.status_code == 200, done.text
        sent = billing.asked[-1][2]
        assert (sent["browser"], sent["country"]) == (FROM["browser"], "PT")
        assert "screen" not in sent and address not in json.dumps(sent)
        return sent["looks"]

    first = await looks("81.2.69.160")
    # The end of the address changes by itself, and the rest is another place
    assert await looks("81.2.69.7") == first
    assert await looks("81.2.70.160") != first
    assert await looks("81.2.69.160", screen="1440x900x2|x|en") != first
    assert await looks("2804:14c:1::1") == await looks("2804:14c:1:9::2")
    assert await looks("81.2.69.160", screen="") is None


async def test_a_new_company_says_who_makes_it(billing, world, client_of):
    who = world.add("Dora")
    dora = client_of(who)
    made = await dora.post("/companies", json={"name": "Nova", **FROM})
    assert made.status_code == 201, made.text
    [body] = [one[2] for one in billing.asked if one[0] == "PUT"]
    assert (body["email"], body["browser"]) == (who["email"], FROM["browser"])
    wrong = {"name": "Nova", "browser": "a b"}
    assert (await dora.post("/companies", json=wrong)).status_code == 422
