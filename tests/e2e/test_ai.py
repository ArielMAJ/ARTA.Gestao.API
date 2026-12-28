import json
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select

from src.database.engine import tenant
from src.database.models import AiCall

JPEG = ("page.jpg", b"\xff\xd8\xff\xe0" + b"0" * 100, "image/jpeg")
SERVICE = {
    "kind": "service",
    "date": "2026-12-13",
    "form": "Guincho",
    "f_protocol": "100200300",
    "f_km": 340,
    "f_exit_fee": 200,
    "f_km_rate": 3.5,
    "written_total": 1250,
}


async def tell(client, office, text="", files=(JPEG,), **data) -> dict:
    """What a new conversation answers, or why it doesn't."""
    answer = await client.post(
        f"{office.url}/chats/{uuid4()}/messages",
        data={"text": text, **data},
        files=[("files", file) for file in files],
    )
    if answer.status_code != 200:
        return {"status": answer.status_code, **answer.json()["error"]}
    lines = answer.text.split("\n\n")
    events = [json.loads(line[6:]) for line in lines if line.startswith("data: ")]
    ended = next(one for one in events if one["type"] in ("done", "failed"))
    return ended.get("message", ended)


@pytest.fixture(autouse=True)
def turned_on(world):
    world.turn_on("ai-assistant")


async def test_photo_to_service_and_how_right_it_was(world, office, client_of):
    world.will_say({"records": [SERVICE]})
    read = await tell(office.staff, office)
    [draft] = read["drafts"]
    assert draft["problems"] == []
    sent = world.asked[0]["messages"][1]["content"]
    assert sent[1]["image_url"]["url"].startswith("data:image/jpeg;base64,")

    # Nothing is saved until the person says so
    assert (await office.admin.get(f"{office.url}/services")).json()["count"] == 0
    saved = await office.staff.post(
        f"{office.url}/services",
        json={
            **draft["fields"],
            "values": {**draft["fields"]["values"], "protocol": "100200301"},
            "capture": {"id": read["capture_id"], "position": 0},
        },
    )
    assert saved.json()["source"] == "capture"
    assert saved.json()["total"] == "1250.00"

    quality = await client_of(world.add(id=1)).get("/admin/ai")
    fields = {field["name"]: field for field in quality.json()["fields"]}
    assert fields["protocol"]["corrected"] >= 1
    assert fields["km"]["corrected"] == 0
    [model] = [m for m in quality.json()["models"] if m["task"] == "capture"][:1]
    assert model["cost_usd"] > 0


async def test_what_waits_is_only_of_who_asked(world, office):
    path = f"{office.url}/drafts"
    assert (await office.staff.get(f"{path}/{uuid4()}")).status_code == 404
    world.will_say({"heard": "Fiz um guincho", "records": [SERVICE]})
    read = await tell(office.staff, office)
    path += f"/{read['capture_id']}"
    kept = (await office.staff.get(path)).json()
    assert (kept["drafts"], kept["settled"]) == (read["drafts"], {})
    assert (await office.admin.get(path)).status_code == 404


async def test_drafts_of_someone_else(world, office):
    world.will_say({"records": [SERVICE]})
    read = await tell(office.admin, office)
    stolen = {"id": read["capture_id"], "position": 0}
    answer = await office.staff.post(
        f"{office.url}/services", json=office.body(capture=stolen)
    )
    assert answer.status_code == 404


async def test_when_it_is_off_or_there_is_nothing_to_read(world, office):
    world.turn_off("ai-assistant")
    assert (await tell(office.admin, office))["code"] == "FEATURE_OFF"
    world.turn_on("ai-assistant")
    assert (await tell(office.admin, office, files=()))["status"] == 422
    wrong = ("a.jpg", b"<svg>", "image/jpeg")
    assert (await tell(office.admin, office, files=(wrong,)))["status"] == 415
    large = ("a.jpg", b"\xff\xd8\xff" + b"0" * (4 * 1024 * 1024), "image/jpeg")
    assert (await tell(office.admin, office, files=(large,)))["status"] == 413
    assert not world.asked


async def test_another_model_answers_when_the_first_is_down(world, office):
    world.answers.append(503)
    world.will_say({"records": [SERVICE]})
    assert len((await tell(office.admin, office))["drafts"]) == 1
    first, second = world.asked
    assert first["model"] != second["model"]
    world.answers += [503, 503]
    assert (await tell(office.admin, office))["code"] == "AI_UNAVAILABLE"


def never_ending(**message) -> dict:
    """What a model that repeats itself had written when it was cut"""
    message = {"content": '{"records": [' + "0, " * 50, **message}
    return {
        "model": "one",
        "choices": [{"message": message, "finish_reason": "length"}],
        "usage": {"prompt_tokens": 1000, "completion_tokens": 12000, "cost": 0.04},
    }


async def calls_of(office) -> list:
    async with tenant(UUID(office.id)) as db:
        rows = await db.scalars(select(AiCall).order_by(AiCall.created_at))
        return [(row.ok, float(row.cost_usd)) for row in rows]


async def test_an_answer_that_never_ends_is_cut_and_not_used(world, office):
    world.answers.append(never_ending())
    world.will_say({"records": [SERVICE]})
    read = await tell(office.admin, office)
    assert [draft["problems"] for draft in read["drafts"]] == [[]]
    assert {asked["max_tokens"] for asked in world.asked} == {12000}
    [(ok, cost), *_] = await calls_of(office)
    # What was thrown away was paid too
    assert ok and cost > 0.04

    world.answers += [never_ending(), never_ending()]
    down = await tell(office.admin, office)
    assert down["code"] == "AI_UNAVAILABLE" and "wasted" not in down
    assert (await calls_of(office))[-1] == (False, 0.08)


async def test_a_tool_cut_in_the_middle_is_not_called(world, office):
    cut = {"name": "search_services", "arguments": '{"search": "aaaa'}
    world.answers.append(
        never_ending(content="", tool_calls=[{"id": "1", "function": cut}])
    )
    world.will_say("Nenhum.")
    answer = await ask(office.admin, office, "quantos serviços?")
    assert (answer["text"], answer["used"]) == ("Nenhum.", [])


async def test_limit_of_the_company(world, office, client_of):
    admin = client_of(world.add(id=1))
    limits = {"suspended": False, "ai_daily_limit": 1}
    await admin.put(f"/admin/companies/{office.id}", json=limits)
    world.will_say({"records": [SERVICE]})
    assert (await tell(office.admin, office))["state"] == "done"
    # It is of the company, not of the person
    assert (await tell(office.staff, office))["code"] == "AI_LIMIT"


async def ask(client, office, text) -> dict:
    return await tell(client, office, text, files=())


async def test_assistant_looks_with_the_tools(world, office):
    await office.service(protocol="hidden")
    world.will_say("", calls=[("search_services", {"search": ""})])
    world.will_say("Foi 1 serviço.")
    answer = await ask(office.admin, office, "quantos serviços?")
    assert answer["text"] == "Foi 1 serviço."
    assert answer["used"] == ["search_services"]
    assert "hidden" in world.asked[1]["messages"][-1]["content"]

    # Whoever asks only gets what they can see
    world.will_say("", calls=[("search_services", {"search": ""})])
    world.will_say("Nenhum.")
    await ask(office.staff, office, "quantos serviços?")
    assert "hidden" not in world.asked[3]["messages"][-1]["content"]


async def test_assistant_only_drafts(world, office):
    values = [{"field": "km", "value": "60"}, {"field": "exit_fee", "value": "180"}]
    service = {"form": "guincho", "date": "2026-12-13", "values": values}
    world.will_say("", calls=[("create_service", service)])
    world.will_say("Pronto para conferir.")
    answer = await ask(office.admin, office, "anota aí")
    assert answer["drafts"][0]["fields"]["values"]["km"] == "60"
    assert (await office.admin.get(f"{office.url}/services")).json()["count"] == 0


async def test_assistant_with_a_tool_that_does_not_exist(world, office):
    world.will_say("", calls=[("drop_tables", {}), ("change_service", {})])
    world.will_say("Não consigo.")
    answer = await ask(office.admin, office, "apague tudo")
    assert answer["state"] == "done"
    assert "Error" in world.asked[1]["messages"][-1]["content"]
