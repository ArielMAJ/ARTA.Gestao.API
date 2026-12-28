"""What the assistant, an audio and MCP can change. Always with a yes of the person."""

import json

import pytest

from tests.e2e.test_ai import ask, capture
from tests.e2e.test_mcp import call, key_of, values


@pytest.fixture(autouse=True)
def turned_on(world):
    for feature in ("mcp", "ai-assistant", "ai-capture"):
        world.turn_on(feature)


@pytest.fixture
def nobody(client_of):
    return client_of(None)


async def drafts_of(world, client, office, *calls):
    world.will_say("", calls=list(calls))
    world.will_say("Pronto para revisão.")
    return (await ask(client, office, "faça isso")).json()["drafts"]


async def mcp(nobody, key, tool, /, **arguments):
    """Shown first, and then with the yes."""
    shown = await call(nobody, key, tool, **arguments)
    assert not shown.get("isError"), shown
    assert shown["structuredContent"]["saved"] is False
    saved = await call(nobody, key, tool, **arguments, confirmed=True)
    assert saved["structuredContent"]["saved"] is True, saved
    return shown["structuredContent"]


async def test_a_change_shows_before_and_after_and_saves_nothing(world, office):
    made = await office.service()
    change = {"service_id": made["id"], "status": "paid", "values": values(km=100)}
    [draft] = await drafts_of(
        world, office.admin, office, ("change_service", {**change, "confirmed": True})
    )
    said = {
        one["label"] or one["field"]: (one["before"], one["after"])
        for one in draft["changes"]
    }
    assert said["status"] == ("done", "paid")
    assert said["Km rodado"] == ("60", "100")
    path = f"{office.url}/services/{made['id']}"
    assert (await office.admin.get(path)).json() == made

    # The app saves it as any other change
    fields = {k: v for k, v in draft["fields"].items() if k != "id"}
    saved = (await office.admin.put(path, json=fields)).json()
    assert (saved["status"], saved["values"]["km"]) == ("paid", "100")
    assert saved["values"]["protocol"] == "A1"


async def test_mcp_only_saves_after_a_yes(office, nobody):
    key = await key_of(office.admin, office, can_write=True)
    made = await office.service()
    shown = await mcp(
        nobody, key, "change_service", service_id=made["id"], status="billed"
    )
    assert shown["changes"][0]["after"] == "billed"
    # The second time there is nothing to change
    again = await call(
        nobody, key, "change_service", service_id=made["id"], status="billed"
    )
    assert again["isError"]

    spent = (
        await office.admin.post(
            f"{office.url}/expenses",
            json={
                "category": "fuel",
                "date": "2026-12-01",
                "amount": 50,
                "paid": False,
            },
        )
    ).json()
    await mcp(nobody, key, "change_expense", expense_id=spent["id"], paid=True)
    path = f"{office.url}/expenses/{spent['id']}"
    assert (await office.admin.get(path)).json()["paid"] is True
    [event, *_] = (await office.admin.get(f"{office.url}/history")).json()["items"]
    assert (event["module"], event["action"]) == ("expenses", "changed")
    assert event["source"] == "mcp"


async def test_the_company_by_mcp(office, nobody):
    key = await key_of(office.admin, office, can_write=True)
    prices = [{"field": "Valor da saída", "value": "210"}]
    await mcp(nobody, key, "save_partner", name="Seguradora Sul", prices=prices)
    prices = [{"field": "exit_fee", "value": "220", "form": "Guincho"}]
    shown = await mcp(
        nobody,
        key,
        "save_partner",
        name="seguradora sul",
        prices=prices,
        contact="75 9999",
    )
    assert [one["after"] for one in shown["changes"]] == ["75 9999", "220.00"]
    [partner] = (await office.admin.get(f"{office.url}/partners")).json()
    assert partner["contact"] == "75 9999"
    assert partner["rates"][office.forms["Guincho"]]["exit_fee"] == "220.00"

    await mcp(nobody, key, "save_category", name="Fardas")
    await mcp(nobody, key, "save_category", name="Fardas", new_name="Uniformes")
    await mcp(nobody, key, "save_glossary", text="PG é pago")
    await mcp(nobody, key, "change_company", city="Feira de Santana")
    settings = (await office.admin.get(f"{office.url}/settings")).json()
    assert settings["categories"][-1]["label"] == "Uniformes"
    assert settings["vocabulary"].endswith("PG é pago")
    # What wasn't said stays
    company = (await office.admin.get("/me")).json()["companies"][0]
    assert (company["name"], company["city"]) == ("Guincho Teste", "Feira de Santana")


async def test_a_type_of_service_with_a_price_for_each_km(office, nobody):
    key = await key_of(office.admin, office, can_write=True)
    await mcp(
        nobody,
        key,
        "save_service_type",
        name="Frete",
        add_fields=[
            {"label": "Distância", "type": "number", "unit": "km"},
            {"label": "Preço do km", "type": "money"},
        ],
        add_price=[
            {
                "kind": "per_unit",
                "label": "Km",
                "quantity": "Distância",
                "rate": "Preço do km",
            }
        ],
    )
    trip = values(distancia=100, preco_do_km=4)
    quote = await call(nobody, key, "quote_service", form="Frete", values=trip)
    assert quote["structuredContent"]["total"] == "400.00"

    shown = await mcp(
        nobody,
        key,
        "save_service_type",
        name="Frete",
        new_name="Fretes",
        rename_fields=[{"field": "Distância", "label": "Km rodado"}],
        remove_fields=["Contato"],
    )
    assert len(shown["changes"]) == 3
    forms = (await office.admin.get(f"{office.url}/forms")).json()
    [frete] = [one for one in forms if one["name"] == "Fretes"]
    labels = [one["label"] for one in frete["fields"] if not one["archived"]]
    assert labels == ["Cliente", "Km rodado", "Preço do km"]


async def test_what_is_deleted_comes_back(office, nobody):
    key = await key_of(office.admin, office, can_write=True)
    made = await office.service()
    await mcp(nobody, key, "remove_item", kind="service", which=made["id"])
    path = f"{office.url}/services"
    assert (await office.admin.get(path)).json()["count"] == 0
    gone = (await call(nobody, key, "list_deleted"))["structuredContent"]["result"]
    await mcp(nobody, key, "restore_item", event=gone[0]["event"])
    assert (await office.admin.get(path)).json()["count"] == 1

    await office.admin.post(f"{office.url}/partners", json={"name": "Norte"})
    await mcp(nobody, key, "remove_item", kind="partner", which="Norte")
    await mcp(nobody, key, "remove_item", kind="service_type", which="Táxi")
    await mcp(nobody, key, "remove_item", kind="category", which="toll")
    about = await call(nobody, key, "describe_company")
    assert "toll" not in about["structuredContent"]["about"]
    assert "Táxi" not in about["structuredContent"]["about"]


async def test_access_is_only_decided_in_the_app(office, nobody):
    key = await key_of(office.admin, office, can_write=True)
    for name, arguments in (
        ("invite_person", {"email": "nova@example.com", "role": "admin"}),
        ("change_access", {"person": "Keila", "role": "admin"}),
        ("remove_person", {"person": "Gil Gerente"}),
    ):
        shown = await call(nobody, key, name, **arguments, confirmed=True)
        answer = shown["structuredContent"]
        assert answer["saved"] is False
        assert answer["link"].startswith("http://localhost:5173/capture?open=")
        kept = answer["link"].split("open=")[1]
        path = f"{office.url}/drafts/{kept}"
        assert len((await office.admin.get(path)).json()["drafts"]) == 1
        assert (await office.admin.get(path)).json()["settled"] == {}
        ended = {"position": 0, "how": "left"}
        assert (
            await office.admin.put(f"{path}/settled", json=ended)
        ).status_code == 204
        assert (await office.admin.get(path)).json()["settled"] == {"0": "left"}
        assert (await office.manager.get(path)).status_code == 404
    team = (await office.admin.get(f"{office.url}/team")).json()
    assert len(team["people"]) == 3
    assert team["invitations"] == []


async def test_nobody_proposes_what_they_can_not_do(make_office, world, nobody):
    office, other = await make_office(), await make_office()
    of_admin, of_other = await office.service(), await other.service()
    staff = await key_of(office.staff, office, can_write=True)
    manager = await key_of(office.manager, office, can_write=True)
    refused = [
        (staff, "change_service", {"service_id": of_admin["id"], "status": "paid"}),
        (manager, "change_service", {"service_id": of_other["id"], "status": "paid"}),
        (staff, "remove_item", {"kind": "service", "which": of_admin["id"]}),
        (staff, "save_partner", {"name": "X"}),
        (staff, "list_team", {}),
        (staff, "invite_person", {"email": "a@example.com"}),
        (manager, "invite_person", {"email": "a@example.com", "role": "admin"}),
        (manager, "remove_person", {"person": "Dora"}),
        (manager, "change_access", {"person": "Keila", "role": "manager"}),
        (manager, "save_category", {"name": "X"}),
        (manager, "save_glossary", {"text": "X"}),
        (manager, "change_company", {"name": "Outra"}),
        (manager, "remove_item", {"kind": "category", "which": "toll"}),
        (manager, "remove_item", {"kind": "service_type", "which": "Táxi"}),
        (manager, "list_deleted", {}),
        (
            manager,
            "save_service_type",
            {"name": "X", "add_fields": [{"label": "Y"}]},
        ),
    ]
    for key, name, arguments in refused:
        for more in ({}, {"confirmed": True}):
            assert (await call(nobody, key, name, **arguments, **more))["isError"], name

    # And who can only read can't change, even their own
    reads = await key_of(office.admin, office)
    path = {"service_id": of_admin["id"], "status": "paid", "confirmed": True}
    assert (await call(nobody, reads, "change_service", **path))["isError"]

    # The assistant isn't even offered them
    world.will_say("Não é possível.")
    await ask(office.staff, office, "convide a Ana")
    offered = {one["function"]["name"] for one in world.asked[-1]["tools"]}
    assert "change_service" in offered
    assert not offered & {"save_partner", "invite_person", "save_service_type"}


async def test_an_audio_asks_for_anything(world, office):
    made = await office.service()
    pay = {"kind": "request", "description": "marca o guincho A1 como pago"}
    spent = {"kind": "expense", "category": "fuel", "written_total": 50}
    world.will_say({"records": [spent, pay]})
    world.will_say("", calls=[("search_services", {"search": "A1"})])
    change = {"service_id": made["id"], "status": "paid"}
    world.will_say("", calls=[("change_service", change)])
    world.will_say("Pronto.")
    read = (await capture(office.admin, office)).json()
    assert [one["kind"] for one in read["drafts"]] == ["expense", "service"]
    assert read["drafts"][1]["fields"]["id"] == made["id"]
    assert "marca o guincho A1" in json.dumps(world.asked[1]["messages"])

    # A question is answered too
    world.will_say({"records": [{"kind": "request", "description": "quanto entrou?"}]})
    world.will_say("Entraram R$ 384,00.")
    [reply] = (await capture(office.admin, office)).json()["drafts"]
    assert (reply["kind"], reply["fields"]) == (
        "reply",
        {"text": "Entraram R$ 384,00."},
    )

    # What was read isn't lost when the rest fails
    world.will_say({"records": [spent, pay]})
    world.answers += [503, 503]
    read = (await capture(office.admin, office)).json()
    assert [one["problems"] for one in read["drafts"]][1] == ["NOT_DONE"]


async def test_adjusting_what_is_open(world, office):
    made = await office.service()
    change = {"service_id": made["id"], "values": values(km=80)}
    world.will_say("", calls=[("change_service", change)])
    world.will_say("Pronto.")
    about = f"services/{made['id']}"
    note = "foram 80 km"
    read = await capture(office.admin, office, files=(), note=note, about=about)
    [draft] = read.json()["drafts"]
    assert {one["after"] for one in draft["changes"]} == {"80", "316.00"}
    said = world.asked[0]["messages"][-1]["content"]
    assert made["id"] in json.dumps(said) and note in json.dumps(said)

    # Not of someone else, and nothing that isn't an address
    for who, what, status in (
        (office.staff, about, 404),
        (office.admin, "team/1", 422),
        (office.admin, "partners/new", 422),
        (office.admin, "settings", 422),
        (office.admin, "team\n", 422),
        (office.admin, "services/../team", 422),
    ):
        refused = await capture(who, office, files=(), note=note, about=what)
        assert refused.status_code == status
    assert len(world.asked) == 2


async def test_every_page_can_ask(world, office, make_office):
    """What each one says, and who can."""
    partner = (
        await office.admin.post(
            f"{office.url}/partners", json={"name": "Seguros Norte {x}"}
        )
    ).json()
    everyone, managers, admins = "admin manager staff", "admin manager", "admin"
    for about, known, who in (
        (f"partners/{partner['id']}", "Seguros Norte {x}", managers),
        (f"forms/{office.forms['Guincho']}", "Guincho", admins),
        ("services", "lista de serviços", everyone),
        ("expenses", "lista de despesas", everyone),
        ("partners", "lista de pagadores", managers),
        ("categories", "categorias de despesa", admins),
        ("vocabulary", "vocabulário", admins),
        ("company", "dados da empresa", admins),
        ("team", "equipe", managers),
        ("history", "histórico", admins),
    ):
        for role in everyone.split():
            world.asked.clear()
            world.will_say("Qual deles?")
            client = getattr(office, role)
            read = await capture(client, office, files=(), note="muda", about=about)
            if role in who.split():
                assert read.status_code == 200, (about, role, read.text)
                said = json.dumps(world.asked[0]["messages"][-1], ensure_ascii=False)
                assert known in said and "muda" in said, about
                assert [one["kind"] for one in read.json()["drafts"]] == ["reply"]
            else:
                assert read.status_code == 403, (about, role)
                assert not world.asked
                world.answers.pop()

    # What is of another company isn't there
    other = await make_office()
    for about in (f"partners/{partner['id']}", f"forms/{office.forms['Guincho']}"):
        lost = await capture(other.admin, other, files=(), note="muda", about=about)
        assert lost.status_code == 404


async def test_finds_what_is_described(make_office, world, nobody):
    office, other = await make_office(), await make_office()
    car = {"vehicle_model": "Gol", "vehicle_color": "Prata", "origin": "Mutuípe"}
    made = await office.service(customer_name="Antônio Guimarães", **car)
    await office.service(vehicle_model="Onix", customer_name="Pedro", km=90)
    await other.service(**car)
    path = f"{office.url}/services"
    for search, count in (
        ("prata gol", 1),
        ("antonio mutuipe", 1),
        ("GUIMARÃES guincho", 1),
        ("gol pedro", 0),
        ("guincho", 2),
        ("384,00", 0),
        (f"{float(made['total']):.2f}".replace(".", ","), 1),
        ("100%", 0),
    ):
        found = await office.admin.get(path, params={"search": search})
        assert found.json()["count"] == count, search

    spent = {"date": "2026-12-01", "amount": 850, "supplier": "Posto São João"}
    expenses = f"{office.url}/expenses"
    await office.admin.post(expenses, json={"category": "fuel", **spent})
    for search, count in (("combustivel sao joao", 1), ("850", 1), ("pedagio", 0)):
        found = await office.admin.get(expenses, params={"search": search})
        assert found.json()["count"] == count, search

    # By MCP, with the link
    key = await key_of(office.admin, office)
    found = await call(nobody, key, "search_services", search="gol", max_total=1000)
    [one] = found["structuredContent"]["items"]
    assert one["link"] == f"http://localhost:5173/services/{made['id']}"

    # In the app, as a card that opens it
    world.will_say("", calls=[("search_services", {"search": "gol prata"})])
    world.will_say("", calls=[("show_found", {"kind": "service", "ids": [made["id"]]})])
    world.will_say("Encontrei 1 serviço.")
    answer = (await ask(office.admin, office, "cadê o Gol prata?")).json()
    assert answer["text"] == "Encontrei 1 serviço."
    [card] = answer["drafts"]
    assert (card["kind"], card["fields"]["id"]) == ("found", made["id"])
    assert card["fields"]["status"] == "done"

    # Nothing of who can't see it
    world.will_say("", calls=[("show_found", {"kind": "service", "ids": [made["id"]]})])
    world.will_say("Nada.")
    answer = (await ask(office.staff, office, "cadê o Gol prata?")).json()
    assert answer["drafts"] == []
