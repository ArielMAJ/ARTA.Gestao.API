"""What someone is filling in by hand is completed with words, and still waits."""

import json

import pytest

from tests.e2e.test_ai import SERVICE, tell


@pytest.fixture(autouse=True)
def turned_on(world):
    world.turn_on("ai-assistant")


async def fill_in(who, office, draft, note, kind="service") -> dict:
    sent = json.dumps(draft)
    return await tell(who, office, note, (), about=f"new/{kind}", draft=sent)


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
    assert (await fill_in(office.admin, office, draft, "oi"))["status"] == 422
    assert not world.asked


async def test_strange_values_do_not_break_it(world, office):
    strange = {"form_id": [1], "values": "x", "extras": [3], "partner_id": {}}
    world.will_say({"records": [SERVICE]})
    sent = {"kind": "service", "fields": {**strange, "agreed_total": "NaN"}}
    assert (await fill_in(office.admin, office, sent, "oi"))["state"] == "done"


async def test_a_form_is_filled_in_from_what_was_said(world, office):
    world.will_say({"records": [SERVICE]})
    begun = {
        "form_id": office.forms["Guincho"],
        "status": "done",
        "values": {"km": "12"},
    }
    sent = {"kind": "service", "fields": begun, "by_hand": True}
    read = await fill_in(office.staff, office, sent, "o guincho de hoje")
    [draft] = read["drafts"]
    assert float(draft["fields"]["values"]["km"]) == 340
    # It isn't a change of something that was already read
    assert draft["changes"] == []
    said = json.dumps(world.asked[0], ensure_ascii=False)
    assert "preenchendo" in said and "o guincho de hoje" in said

    # Also with nothing written yet, and when there are two
    spent = {"kind": "expense", "category": "fuel", "written_total": 50}
    world.will_say({"records": [spent, {**spent, "written_total": 70}]})
    sent = {"kind": "expense", "fields": {}, "by_hand": True}
    read = await fill_in(office.staff, office, sent, "dois abastecimentos", "expense")
    amounts = [one["fields"]["amount"] for one in read["drafts"]]
    assert [float(one) for one in amounts] == [50, 70]


async def test_a_payer_is_filled_in(world, office):
    given = {"name": "Seguradora Sul", "contact": "75 99999-0000"}
    world.will_say("", calls=[("save_partner", given)])
    world.will_say("Pronto.")
    sent = {"kind": "partner", "fields": {"name": "Sul"}, "by_hand": True}
    read = await fill_in(
        office.admin, office, sent, "seguradora, 75 99999-0000", "partner"
    )
    [draft] = read["drafts"]
    assert draft["kind"] == "partner" and "id" not in draft["fields"]
    assert draft["fields"]["contact"] == "75 99999-0000"
    assert "cadastrar um pagador" in json.dumps(world.asked[0], ensure_ascii=False)
