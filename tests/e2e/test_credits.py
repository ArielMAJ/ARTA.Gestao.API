import json
import time
from uuid import uuid4

import httpx
import pytest

from src.config.env import Config
from src.schemas.limits import Limits
from src.services import arta, limits
from tests.e2e.test_ai import SERVICE, capture
from tests.e2e.test_mcp import call, key_of
from tests.unit.test_sound import wav

HAS = {
    "credits": 10,
    "allowance": 3,
    "allowance_left": 2,
    "allowance_period": "day",
    "allowance_resets_at": "2026-12-26T03:00:00Z",
    "daily_limit": None,
    "used_today": 1,
    "day_resets_at": "2026-12-26T03:00:00Z",
    "unlimited": False,
    "prices": {"photo": 2},
    "own_rules": {"allowance": None, "daily_limit": None, "unlimited": False},
}
RULES = {
    "starting_credits": 30,
    "allowance": 0,
    "allowance_period": "day",
    "owner_daily_limit": None,
    "project_daily_limit": 200,
    "prices": {"photo": 2},
}


class FakeCredits:
    """What ARTA.Credits answers, and what was asked of it."""

    def __init__(self):
        self.asked: list[tuple[str, str, dict]] = []
        self.refuse: dict[str, tuple[int, dict] | Exception] = {}
        """By the end of the address"""
        self.people: list[dict] = []

    @property
    def steps(self):
        names = {"refund": "refund", "cost": "cost"}
        return [
            names.get(path.rsplit("/", 1)[-1], "charge")
            for _, path, _ in self.asked
            if path.startswith("/uses/")
        ]

    def answer(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        body = json.loads(request.content) if request.content else {}
        self.asked.append((request.method, path, body))
        for name, problem in self.refuse.items():
            is_it = path.count("/") == 2 if name == "charge" else path.endswith(name)
            if is_it and path.startswith(("/uses", "/owners")):
                if isinstance(problem, Exception):
                    raise problem
                return httpx.Response(problem[0], json=problem[1])
        if path == "/rules":
            return httpx.Response(200, json={**RULES, **body, "used_today": 7})
        if path.endswith("/people"):
            return httpx.Response(200, json=self.people)
        if path == "/owners/search":
            found = [{**HAS, "id": one["id"]} for one in body["owners"]]
            return httpx.Response(200, json=found)
        if path.endswith("/usage"):
            line = {"day": "2026-12-02", "action": "audio", "uses": 1, "credits": 40}
            photo = {**line, "action": "photo", "uses": 2, "credits": 165}
            return httpx.Response(
                200, json=[line, photo, {**line, "day": "2026-12-05"}]
            )
        if path.endswith("/history"):
            self.history_asked = dict(request.url.params)
            line = {"action": "photo", "created_at": "2026-12-25T12:00:00"}
            used = {"id": 2, "amount": -1, "allowance": 1, "reason": "use"}
            return httpx.Response(200, json=[{**line, **used}])
        if path.endswith(("/refund", "/cost", "/gifts", "/spending")) or (
            path.endswith("/rules") and request.method == "PUT"
        ):
            return httpx.Response(204)
        self.looked_by = request.url.params.get("by")
        return httpx.Response(200, json={**HAS, "id": "x"})


@pytest.fixture
def credits(world, monkeypatch):
    fake = FakeCredits()
    others = world.answer

    def answer(request: httpx.Request) -> httpx.Response:
        return (fake.answer if request.url.host == "credits" else others)(request)

    client = httpx.AsyncClient(transport=httpx.MockTransport(answer))
    monkeypatch.setattr(arta, "_client", client)
    monkeypatch.setattr(Config, "CREDITS_URL", "http://credits")
    monkeypatch.setattr(Config, "OWNER_EMAIL", "help@example.com")
    world.turn_on("ai-capture")
    world.turn_on("ai-assistant")
    return fake


async def test_a_photo_is_paid_before_and_its_cost_is_written(world, office, credits):
    world.will_say({"records": [SERVICE]})
    assert (await capture(office.staff, office)).status_code == 200
    assert credits.steps == ["charge", "cost"]
    _, _, charge = credits.asked[0]
    owner = {"id": office.id, "person": str(office.people["admin"]["id"])}
    by = str(office.people["staff"]["id"])
    assert charge == {"owner": owner, "action": "photo", "by": by}
    assert credits.asked[1][2]["cost_usd"] > 0


async def test_each_kind_of_use(world, office, credits):
    world.will_say({"records": [SERVICE]})
    await capture(office.staff, office, files=(), note="guincho 340 km")
    for seconds in (15, 16, 90):
        audio = ("a.wav", wav(seconds), "audio/wav")
        world.will_say({"records": [SERVICE]})
        await capture(office.staff, office, files=(audio,))
    world.will_say("Foram dois.")
    turns = json.dumps([{"role": "user", "text": "quantos?"}])
    await office.staff.post(f"{office.url}/assistant", data={"turns": turns})
    actions = [body["action"] for _, _, body in credits.asked if "action" in body]
    assert actions == ["text", "audio", "audio_long", "audio_long", "question"]


async def test_what_did_not_work_costs_nothing(world, office, credits):
    world.answers += [503, 503]
    assert (await capture(office.admin, office)).status_code == 503
    assert credits.steps == ["charge", "refund"]
    credits.asked.clear()
    world.will_say({"records": []})
    assert (await capture(office.admin, office, note="oi")).status_code == 422
    assert credits.steps == ["charge", "refund"]


@pytest.mark.parametrize(
    "status, theirs, ours",
    [
        (402, "NO_CREDITS", "NO_CREDITS"),
        (429, "OWNER_DAILY_LIMIT", "AI_LIMIT"),
        (429, "PROJECT_DAILY_LIMIT", "AI_BUSY"),
    ],
)
async def test_no_model_is_asked_without_credits(
    world, office, credits, status, theirs, ours
):
    detail = {"code": theirs, "resets_at": "2026-12-26T03:00:00+00:00"}
    detail["limit"] = "session"
    credits.refuse["charge"] = (status, {"detail": detail})
    refused = await capture(office.admin, office)
    assert refused.status_code == status
    error = refused.json()["error"]
    assert (error["code"], error["resets_at"]) == (ours, detail["resets_at"])
    assert error["limit"] == "session"
    assert credits.steps == ["charge"] and not world.asked


@pytest.mark.parametrize(
    "problem", [httpx.ReadTimeout("slow"), (500, {}), (401, {"detail": "no"})]
)
async def test_without_an_answer_no_model_is_asked(world, office, credits, problem):
    credits.refuse["charge"] = problem
    refused = await capture(office.admin, office)
    assert refused.json()["error"]["code"] == "AI_UNAVAILABLE"
    assert not world.asked
    # It may have been charged, unless it was refused
    was_refused = problem == (401, {"detail": "no"})
    assert credits.steps == (["charge"] if was_refused else ["charge", "refund"])


async def test_what_is_ready_is_not_lost_with_its_cost(world, office, credits):
    credits.refuse["cost"] = httpx.ReadTimeout("slow")
    world.will_say({"records": [SERVICE]})
    assert (await capture(office.admin, office)).status_code == 200


async def test_what_the_company_sees(office, credits, make_office):
    seen = (await office.staff.get(f"{office.url}/credits")).json()
    assert (seen["credits"], seen["allowance_left"]) == (10, 2)
    one = {"audio": 1, "audio_long": 1, "text": 1, "question": 1, "mcp": 1}
    assert seen["prices"] == {"photo": 2, **one}
    assert seen["support"]["email"] == "help@example.com"
    assert "own_rules" not in seen
    history = f"{office.url}/credits/history"
    assert (await office.staff.get(history)).status_code == 403
    [line] = (await office.admin.get(history)).json()
    assert (line["amount"], line["reason"]) == (-2, "use")
    assert line["created_at"] == "2026-12-25T12:00:00Z"
    await office.admin.get(history, params={"offset": 30})
    assert credits.history_asked == {"limit": "30", "offset": "30"}
    other = await make_office()
    assert (await other.admin.get(f"{office.url}/credits")).status_code == 404


async def test_only_who_takes_care_of_the_platform_changes_them(
    world, office, credits, client_of
):
    company = f"/admin/companies/{office.id}/credits"
    for method, path, body in (
        ("GET", "/admin/credits", None),
        ("PUT", "/admin/credits", RULES),
        ("GET", company, None),
        ("POST", company, {"amount": 1000}),
        ("PUT", company, {"unlimited": True}),
    ):
        answer = await office.admin.request(method, path, json=body)
        assert answer.status_code == 404
    assert not credits.asked

    root = client_of(world.add(id=1))
    rules = (await root.get("/admin/credits")).json()
    assert rules["used_today"] == 7
    assert rules["rules"]["prices"]["audio"] == 1
    new = {**RULES, "allowance": 5}
    changed = (await root.put("/admin/credits", json=new)).json()
    assert changed["rules"]["allowance"] == 5
    assert credits.asked[-1][2]["changed_by"] == "1"

    given = (await root.post(company, json={"amount": 50})).json()
    assert given["history"][0]["action"] == "photo"
    gift = {"amount": 50, "given_by": "1"}
    assert ("POST", f"/owners/{office.id}/gifts", gift) in credits.asked
    await root.put(company, json={"allowance": 20, "daily_limit": 40})
    own = {"allowance": 20, "daily_limit": 40, "unlimited": False, "changed_by": "1"}
    assert ("PUT", f"/owners/{office.id}/rules", own) in credits.asked
    [listed] = (await root.get("/admin/companies?search=Guincho%20Teste")).json()[:1]
    assert listed["credits"] == 12
    credits.refuse["search"] = (500, {})
    [listed] = (await root.get("/admin/companies")).json()[:1]
    assert listed["credits"] is None


async def test_taking_more_than_there_is(world, office, credits, client_of):
    credits.refuse["gifts"] = (409, {"detail": "no"})
    root = client_of(world.add(id=1))
    answer = await root.post(
        f"/admin/companies/{office.id}/credits", json={"amount": -99}
    )
    assert answer.json()["error"]["code"] == "CREDITS_BELOW_ZERO"


async def test_giving_back_does_not_let_anyone_try_for_ever(
    world, office, credits, monkeypatch
):
    monkeypatch.setattr("src.services.credits.MAX_TRIES", 1)
    world.will_say({"records": []})
    await capture(office.admin, office, note="oi")
    again = await capture(office.admin, office, note="oi")
    assert again.json()["error"]["code"] == "AI_LIMIT"


METERED = {
    "currency": "BRL",
    "rate": 5.5,
    "times": 10,
    "minimum": 10,
    "step": 5,
    "most": 1000,
}


async def test_in_money_the_company_sees_no_formula(
    world, office, credits, client_of, monkeypatch
):
    monkeypatch.setitem(HAS, "currency", "BRL")
    monkeypatch.setitem(RULES, "metered", METERED)
    seen = (await office.admin.get(f"{office.url}/credits")).json()
    assert seen["currency"] == "BRL"
    assert "metered" not in seen and "rate" not in json.dumps(seen)
    general = client_of(world.add("Geral", id=1))
    rules = (await general.get("/admin/credits")).json()["rules"]
    assert rules["metered"] == METERED
    # Who doesn't send it doesn't turn it off
    await general.put("/admin/credits", json={**rules, "metered": None})
    assert "metered" not in credits.asked[-1][2]
    new = {**METERED, "times": 8}
    await general.put("/admin/credits", json={**rules, "metered": new})
    assert credits.asked[-1][2]["metered"]["times"] == 8


async def test_what_is_sent_together_is_read_together(world, office, credits):
    photo = ("a.png", b"\x89PNG\r\n\x1a\n" + b"0" * 60, "image/png")
    world.will_say({"records": [SERVICE]})
    files = (photo, ("b.wav", wav(3), "audio/wav"))
    read = await capture(office.staff, office, files=files, note="foi ontem")
    assert read.status_code == 200
    # One request, and one charge
    assert credits.steps == ["charge", "cost"] and len(world.asked) == 1
    said = json.dumps(world.asked[0]["messages"][-1], ensure_ascii=False)
    assert "foi ontem" in said and "conjunto" in said


async def test_what_the_company_used_in_a_month(office, credits, make_office):
    path = f"{office.url}/credits/usage"
    seen = (await office.staff.get(path, params={"month": "2026-12"})).json()
    assert (seen["credits"], seen["uses"]) == (245, 4)
    assert [(one["action"], one["credits"]) for one in seen["by_action"]] == [
        ("photo", 165),
        ("audio", 80),
    ]
    assert [(one["day"], one["credits"], one["uses"]) for one in seen["by_day"]] == [
        ("2026-12-02", 205, 3),
        ("2026-12-05", 40, 1),
    ]
    assert (await office.staff.get(path, params={"month": "12"})).status_code == 422
    other = await make_office()
    refused = await other.admin.get(path, params={"month": "2026-12"})
    assert refused.status_code == 404


async def test_a_conversation_says_which_limit_ended(world, office, credits):
    world.turn_on("ai-assistant")
    until = "2026-12-27T20:00:00+00:00"
    detail = {"code": "NO_CREDITS", "limit": "session", "resets_at": until}
    credits.refuse["charge"] = (402, {"detail": detail})
    answer = await office.admin.post(
        f"{office.url}/chats/{uuid4()}/messages", data={"text": "oi"}
    )
    failed = json.loads(answer.text.strip().split("data: ")[-1])
    assert (failed["type"], failed["code"]) == ("failed", "NO_CREDITS")
    assert (failed["limit"], failed["resets_at"]) == ("session", until)


async def test_calls_by_mcp_are_paid_in_blocks(world, make_office, credits, client_of):
    office, second = await make_office(), await make_office()
    world.turn_on("mcp")
    nobody = client_of(None)
    key = await key_of(office.admin, office)
    for _ in range(11):
        assert not (await call(nobody, key, "describe_company"))["isError"]
    paid = [body["action"] for _, _, body in credits.asked if "action" in body]
    assert paid == ["mcp", "mcp"] and not world.asked

    # Without credits, not even the ones after the first of a block
    other = await key_of(second.admin, second)
    credits.refuse["charge"] = (402, {"detail": {"code": "NO_CREDITS"}})
    for _ in range(3):
        refused = await call(nobody, other, "describe_company")
        assert refused["isError"]
        assert "NO_CREDITS" in json.dumps(refused) and "/usage" in json.dumps(refused)
    # But they go on when it is ARTA.Credits that doesn't answer
    credits.refuse["charge"] = httpx.ConnectError("down")
    assert not (await call(nobody, other, "describe_company"))["isError"]


async def test_a_company_has_a_number_of_calls_in_a_day(
    world, office, client_of, monkeypatch
):
    world.turn_on("mcp")
    few = Limits(mcp_daily=10)
    monkeypatch.setattr(limits, "_known", (time.monotonic() + 60, few))
    nobody = client_of(None)
    key = await key_of(office.admin, office)
    found = [await call(nobody, key, "list_partners") for _ in range(11)]
    assert [one["isError"] for one in found] == [False] * 10 + [True]


async def test_the_week_and_the_session_of_who_is_looking(
    office, credits, monkeypatch, make_office
):
    plan = {
        "allowance_period": "week",
        "session": {"allowance": 5, "left": 1, "resets_at": None},
        "grants": [
            {
                "reference": "payment-1",
                "kind": "bonus",
                "amount": 9,
                "left": 4,
                "expires_at": "2027-01-26T03:00:00Z",
            }
        ],
        "spending": {"enabled": False, "monthly_limit": 50, "used_this_month": 3},
    }
    for key, value in plan.items():
        monkeypatch.setitem(HAS, key, value)
    seen = (await office.staff.get(f"{office.url}/credits")).json()
    assert credits.looked_by == str(office.people["staff"]["id"])
    assert (seen["allowance_period"], seen["session"]["left"]) == ("week", 1)
    assert seen["spending"] == plan["spending"]
    assert seen["grants"][0]["left"] == 4
    # What the payments call it stays between the services
    assert "reference" not in seen["grants"][0]


async def test_who_used_the_week(office, credits):
    staff = office.people["staff"]
    credits.people = [
        {"person": str(staff["id"]), "used": 7},
        {"person": "999999999", "used": 2},
    ]
    path = f"{office.url}/credits/people"
    assert (await office.admin.get(path)).json() == [
        {"name": staff["name"], "used": 7},
        {"name": "", "used": 2},
    ]
    assert (await office.staff.get(path)).status_code == 403


async def test_the_company_chooses_if_it_uses_credits(
    world, office, credits, make_office, client_of
):
    path = f"{office.url}/credits/spending"
    new = {"enabled": True, "monthly_limit": 50}
    off = await office.admin.put(path, json=new)
    assert off.json()["error"]["code"] == "FEATURE_OFF"
    world.turn_on("plans")
    for client in (office.staff, office.manager):
        assert (await client.put(path, json=new)).status_code == 403
    root = client_of(world.add(id=1))
    assert (await root.put(path, json=new)).status_code == 403
    other = await make_office()
    assert (await other.admin.put(path, json=new)).status_code == 404
    for wrong in ({}, {"enabled": True, "monthly_limit": -1}, {**new, "more": 1}):
        assert (await office.admin.put(path, json=wrong)).status_code == 422
    assert not credits.asked
    assert (await office.admin.put(path, json=new)).status_code == 200
    by = str(office.people["admin"]["id"])
    sent = {**new, "changed_by": by}
    assert ("PUT", f"/owners/{office.id}/spending", sent) in credits.asked


async def test_who_does_not_know_the_session_does_not_turn_it_off(
    world, office, credits, client_of
):
    root = client_of(world.add(id=1))
    company = f"/admin/companies/{office.id}/credits"
    for path, body in (("/admin/credits", RULES), (company, {"allowance": 5})):
        await root.put(path, json=body)
        sent = [one[2] for one in credits.asked if one[0] == "PUT"]
        assert "session_allowance" not in sent[-1]
        await root.put(path, json={**body, "session_allowance": 3})
        sent = [one[2] for one in credits.asked if one[0] == "PUT"]
        assert sent[-1]["session_allowance"] == 3
