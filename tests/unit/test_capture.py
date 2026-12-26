import json
from datetime import date
from uuid import uuid4

import pytest

from src.ai.capture import Office, find_partner, read, recognize, to_draft
from src.ai.models import Reply
from src.ai.reading import answer_schema, to_record
from src.exceptions.errors import ApiError
from src.schemas.business import PartnerOut
from src.schemas.forms import FormOut
from src.services.templates import TEMPLATES

TODAY = date(2026, 12, 25)
TOWING = TEMPLATES["towing"]
FORMS = [FormOut(id=uuid4(), **form.model_dump()) for form in TOWING.forms]
INSURER = PartnerOut(
    id=uuid4(),
    name="Seguros Norte",
    contact="",
    notes="",
    rates={FORMS[0].id: {"exit_fee": "200.00", "km_rate": "3.50"}},
    archived_at=None,
)
OFFICE = Office("Teste", FORMS, TOWING.categories, TOWING.vocabulary, [INSURER])
TRIP = {"f_km": 340, "f_exit_fee": 200, "f_km_rate": 3.5}


def draft(**fields):
    raw = {"kind": "service", "form": "Guincho", "date": "2026-12-13", **fields}
    return to_draft(to_record(raw), OFFICE, TODAY)


def test_total_that_agrees():
    one = draft(**TRIP, written_total=1250)
    assert not one.problems
    assert "agreed_total" not in one.fields


def test_total_that_shows_a_misread_digit():
    assert draft(**{**TRIP, "f_km": 310}, written_total=1250).problems == [
        "TOTAL_DIFFERENT"
    ]


def test_only_a_price_is_a_closed_one():
    one = draft(written_total=600)
    assert one.fields["agreed_total"] == "600.00"
    assert not one.problems


def test_finds_the_distance_from_the_total():
    one = draft(f_exit_fee=200, f_km_rate=3.5, written_total=1250)
    assert one.fields["values"]["km"] == "340"
    assert "km" in one.unsure


def test_uses_the_agreed_rates_and_what_is_written_wins():
    one = draft(partner="seguros norte", f_km=100, f_km_rate=3.4)
    assert one.fields["partner_id"] == str(INSURER.id)
    assert one.fields["values"]["exit_fee"] == "200.00"
    assert one.fields["values"]["km_rate"] == "3.40"
    assert one.fields["values"]["included_km"] == "40"


def test_partner_not_registered_yet():
    assert draft(partner="Outra", written_total=100).partner_name == "Outra"
    assert draft(partner="Serviço particular", written_total=1).partner_name == ""


def test_what_does_not_fit_goes_to_the_notes():
    one = draft(f_vehicle_plate="AB12", f_km="muitos", written_total=100)
    assert "vehicle_plate" not in one.fields["values"]
    assert "AB12" in one.fields["notes"] and "muitos" in one.fields["notes"]
    assert one.problems == ["PART_LEFT_OUT", "BAD_PLATE"] or one.problems == [
        "BAD_PLATE",
        "PART_LEFT_OUT",
    ]


def test_wrong_parts_do_not_lose_the_rest():
    record = to_record({"kind": "service", "status": "lost", "written_total": "x"})
    assert record and record.status is None
    assert to_record({"date": "2026-12-13"}) is None


def test_expense():
    raw = {"kind": "expense", "date": "2026-12-20", "written_total": 350}
    one = to_draft(to_record({**raw, "category": "fuel"}), OFFICE, TODAY)
    assert one.fields["category"] == "fuel" and one.fields["amount"] == "350.00"
    unknown = to_draft(to_record({**raw, "category": "nope"}), OFFICE, TODAY)
    assert unknown.fields["category"] == "other"
    assert "category" in unknown.unsure


def test_find_partner_by_part_of_the_name():
    assert find_partner("Seguros Norte Assistência", [INSURER]) == INSURER
    assert find_partner("Nor", [INSURER]) is None
    assert find_partner("", [INSURER]) is None


def reply(*records) -> Reply:
    return Reply(json.dumps({"records": records}), (), "m", 1, 1, 0)


RIGHT = {"kind": "service", "form": "Guincho", "date": "2026-12-13", **TRIP}
RIGHT["written_total"] = 1250


async def ask_in_order(*replies):
    left = list(replies)
    asked = []

    async def ask(system, messages, schema=None):
        asked.append(messages)
        return left.pop(0)

    found = await read(ask, "x", [], OFFICE, TODAY)
    return found.drafts, found.asked, asked


async def test_looks_again_only_when_something_does_not_agree():
    _, times, _ = await ask_in_order(reply(RIGHT))
    assert times == 1
    drafts, times, asked = await ask_in_order(
        reply({**RIGHT, "f_km": 310}), reply(RIGHT)
    )
    assert times == 2
    assert not drafts[0].problems
    assert "1250" in asked[1][-1].text and "Km rodado 310" in asked[1][-1].text


async def test_keeps_the_first_when_the_second_is_worse():
    drafts, _, _ = await ask_in_order(reply({**RIGHT, "f_km": 310}), reply())
    assert drafts[0].fields["values"]["km"] == "310"
    assert drafts[0].problems == ["TOTAL_DIFFERENT"]


async def test_answer_that_is_not_json():
    for text in ("no", '{"records": 3}', "[]"):
        # The second time with the schema
        strange = Reply(text, (), "m", 1, 1, 0)
        with pytest.raises(ApiError) as error:
            await ask_in_order(strange, strange)
        assert error.value.code == "UNREADABLE"


async def test_a_service_with_only_its_price_is_looked_at_again():
    bare = {"kind": "service", "form": "Guincho", "written_total": 1250}
    drafts, times, asked = await ask_in_order(reply(bare), reply(RIGHT))
    assert times == 2
    assert "só veio o valor" in asked[1][-1].text
    assert drafts[0].fields["values"]["km"] == "340"


def test_names_that_are_almost_right():
    """The model doesn't always use the name that it was told."""
    trip = {"km": 340, "Valor da saída": 200, "values": {"f_km_rate": 3.5}}
    values = draft(**trip, written_total=0).fields["values"]
    assert (values["km"], values["exit_fee"]) == ("340", "200.00")
    assert values["km_rate"] == "3.50"


def test_the_model_knows_the_name_of_every_field():
    for form in FORMS:
        for field in form.active:
            assert f"`f_{field.key}`" in OFFICE.shape
            assert f": {field.label}" in OFFICE.shape


def test_files_by_what_is_inside():
    assert recognize(b"\xff\xd8\xff\xe0abc").mime == "image/jpeg"
    assert recognize(b"RIFF1234WAVEfmt").mime == "audio/wav"
    for data in (b"<svg onload=x>", b"%PDF-1.7", b"MZ\x90"):
        with pytest.raises(ApiError):
            recognize(data)


def test_schema_follows_the_forms():
    schema = answer_schema(FORMS, TOWING.categories)
    fields = schema["properties"]["records"]["items"]["properties"]
    assert fields["form"]["enum"] == ["Guincho", "Táxi", "Socorro e resgate"]
    assert fields["f_km"]["type"] == "number"
    assert "f_passengers" in fields


def test_another_rate_does_not_hide_a_misread_digit():
    """105.00 of difference is also 21 km of dirt, at 5.00 each."""
    one = draft(**{**TRIP, "f_km": 310}, f_dirt_km_rate=5, written_total=1250)
    assert one.problems == ["TOTAL_DIFFERENT"]
    assert "dirt_km" not in one.fields["values"]


# What the company does from now on


ADMIN = Office(
    "Teste",
    FORMS,
    TOWING.categories,
    TOWING.vocabulary,
    [INSURER],
    ("partner", "category", "form", "field"),
)


def setup(office=ADMIN, **raw):
    return to_draft(to_record(raw), office, TODAY)


def test_a_new_payer_with_its_prices():
    one = setup(kind="partner", name="Seguradora X", form="Guincho", f_exit_fee=210)
    assert one.fields["name"] == "Seguradora X"
    assert one.fields["rates"] == {str(FORMS[0].id): {"exit_fee": "210.00"}}


def test_prices_of_a_payer_that_exists():
    one = setup(kind="partner", name="seguros norte", form="Guincho", f_exit_fee=210)
    assert one.fields["id"] == str(INSURER.id)
    assert one.fields["rates"][str(FORMS[0].id)] == {
        "exit_fee": "210.00",
        "km_rate": "3.50",
    }


def test_a_new_type_of_service():
    one = setup(
        kind="form",
        name="Lavagem",
        fields=[{"label": "Preço", "type": "money"}, {"label": "Cor", "type": "text"}],
    )
    form = one.fields["form"]
    labels = [field["label"] for field in form["fields"]]
    assert labels == ["Cliente", "Contato", "Preço", "Cor"]
    assert [line["amount"] for line in form["lines"]] == ["preco"]


def test_a_new_field():
    asked = [{"label": "Seguradora do carro", "type": "text"}]
    one = setup(kind="field", form="guincho", fields=asked)
    assert one.fields["id"] == str(FORMS[0].id)
    assert one.fields["form"]["fields"][-1]["label"] == "Seguradora do carro"
    # Without saying where, there is nothing to do
    assert not setup(kind="field", fields=asked).fields


def test_who_cannot_change_the_company_only_writes_services():
    schema = answer_schema(FORMS, TOWING.categories)
    kinds = schema["properties"]["records"]["items"]["properties"]["kind"]["enum"]
    assert kinds == ["service", "expense", "request"]
    assert setup(OFFICE, kind="category", name="Fardas").kind == "service"


def test_a_bill_that_still_has_to_be_paid():
    bill = {"kind": "expense", "category": "electricity", "written_total": 350}
    for status, is_paid in (("scheduled", False), ("paid", True), ("done", True)):
        assert draft(**bill, status=status).fields["paid"] is is_paid
