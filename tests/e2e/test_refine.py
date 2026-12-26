"""What waits for a yes is changed with words, and still waits."""

import json

import pytest

from tests.e2e.test_ai import SERVICE, capture


@pytest.fixture(autouse=True)
def turned_on(world):
    world.turn_on("ai-capture")


async def refine(who, office, draft, note):
    return await capture(who, office, files=(), note=note, draft=json.dumps(draft))


async def test_a_new_service_changes_before_it_is_saved(world, office):
    world.will_say({"records": [SERVICE]})
    [first] = (await capture(office.staff, office)).json()["drafts"]
    world.asked.clear()
    world.will_say({"records": [{**SERVICE, "f_km": 80, "written_total": None}]})
    sent = {"kind": "service", "fields": first["fields"]}
    read = await refine(office.staff, office, sent, "foram 80 km")
    assert read.status_code == 200, read.text
    [draft] = read.json()["drafts"]
    assert float(draft["fields"]["values"]["km"]) == 80
    [km] = [one for one in draft["changes"] if one["field"] == "f_km"]
    assert (km["before"], km["after"], km["label"]) == ("340", "80", "Km rodado")
    said = json.dumps(world.asked[0], ensure_ascii=False)
    assert "foram 80 km" in said and first["fields"]["form_id"] not in said
    # Nothing was saved
    assert not (await office.admin.get(f"{office.url}/services")).json()["items"]


async def test_an_expense_and_what_was_lost_shows(world, office):
    fields = {"category": "fuel", "date": "2026-12-20", "amount": "850"}
    fields |= {"supplier": "Posto", "description": "Diesel", "paid": True}
    new = {"kind": "expense", "date": "2026-12-20", "category": "fuel"}
    new |= {"description": "Diesel", "written_total": 850, "status": "scheduled"}
    world.will_say({"records": [new]})
    sent = {"kind": "expense", "fields": fields}
    [draft] = (await refine(office.admin, office, sent, "falta pagar")).json()["drafts"]
    changed = {one["field"]: (one["before"], one["after"]) for one in draft["changes"]}
    assert changed == {"paid": (True, False), "supplier": ("Posto", None)}


async def test_a_change_goes_on_from_what_was_proposed(world, office):
    made = await office.service()
    given = {"service_id": made["id"], "status": "paid"}
    world.will_say("", calls=[("change_service", given)])
    world.will_say("Pronto.")
    sent = {"kind": "service", "fields": {"id": made["id"], "status": "billed"}}
    [draft] = (await refine(office.admin, office, sent, "já pagou")).json()["drafts"]
    assert draft["fields"]["status"] == "paid"
    # Not another one in its place: only what it says
    other = await office.service()
    given = {"service_id": other["id"], "status": "paid"}
    world.will_say("", calls=[("change_service", given)])
    world.will_say("Qual deles?")
    [draft] = (await refine(office.admin, office, sent, "o outro")).json()["drafts"]
    assert (draft["kind"], draft["fields"]["text"]) == ("reply", "Qual deles?")


@pytest.mark.parametrize(
    "draft",
    [
        "x",
        {"kind": "invite", "fields": {}},
        {"kind": "service", "fields": []},
        {"kind": "service", "fields": {}, "more": 1},
    ],
)
async def test_what_is_not_a_draft_is_refused(world, office, draft):
    assert (await refine(office.admin, office, draft, "oi")).status_code == 422
    assert not world.asked


async def test_strange_values_do_not_break_it(world, office):
    strange = {"form_id": [1], "values": "x", "extras": [3], "partner_id": {}}
    world.will_say({"records": [SERVICE]})
    sent = {"kind": "service", "fields": {**strange, "agreed_total": "NaN"}}
    assert (await refine(office.admin, office, sent, "oi")).status_code == 200


async def test_a_form_is_filled_in_from_what_was_said(world, office):
    world.will_say({"records": [SERVICE]})
    begun = {
        "form_id": office.forms["Guincho"],
        "status": "done",
        "values": {"km": "12"},
    }
    sent = {"kind": "service", "fields": begun, "by_hand": True}
    read = await refine(office.staff, office, sent, "o guincho de hoje")
    [draft] = read.json()["drafts"]
    assert float(draft["fields"]["values"]["km"]) == 340
    # It isn't a change of something that was already read
    assert draft["changes"] == []
    said = json.dumps(world.asked[0], ensure_ascii=False)
    assert "preenchendo" in said and "o guincho de hoje" in said

    # Also with nothing written yet, and when there are two
    spent = {"kind": "expense", "category": "fuel", "written_total": 50}
    world.will_say({"records": [spent, {**spent, "written_total": 70}]})
    sent = {"kind": "expense", "fields": {}, "by_hand": True}
    read = await refine(office.staff, office, sent, "dois abastecimentos")
    amounts = [one["fields"]["amount"] for one in read.json()["drafts"]]
    assert [float(one) for one in amounts] == [50, 70]


async def test_a_payer_is_filled_in(world, office):
    given = {"name": "Seguradora Sul", "contact": "75 99999-0000"}
    world.will_say("", calls=[("save_partner", given)])
    world.will_say("Pronto.")
    sent = {"kind": "partner", "fields": {"name": "Sul"}, "by_hand": True}
    read = await refine(office.admin, office, sent, "seguradora, 75 99999-0000")
    [draft] = read.json()["drafts"]
    assert draft["kind"] == "partner" and "id" not in draft["fields"]
    assert draft["fields"]["contact"] == "75 99999-0000"
    assert "cadastrar um pagador" in json.dumps(world.asked[0], ensure_ascii=False)
