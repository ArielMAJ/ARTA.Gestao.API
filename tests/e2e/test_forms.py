"""Each company chooses what it writes down, and how its prices are made."""

HOUSE = {
    "name": "Limpeza",
    "icon": "home",
    "fields": [
        {"key": "rooms", "label": "Quartos", "type": "number", "required": True},
        {"key": "room_rate", "label": "Por quarto", "type": "money", "default": "50"},
        {
            "key": "size",
            "label": "Tamanho",
            "type": "choice",
            "options": ["Casa", "Prédio"],
        },
        {"key": "tax", "label": "Imposto", "type": "number", "default": "10"},
    ],
    "lines": [
        {
            "kind": "per_unit",
            "label": "Quartos",
            "quantity": "rooms",
            "rate": "room_rate",
        },
        {"kind": "percent", "label": "Imposto", "rate": "tax"},
    ],
}


async def make(office, form=HOUSE):
    response = await office.admin.post(f"{office.url}/forms", json=form)
    assert response.status_code == 201, response.text
    return response.json()


async def write(office, form, status=201, **values):
    body = {"form_id": form["id"], "date": "2026-12-13", "values": values}
    body["notes"] = "Casa da praia"
    response = await office.staff.post(f"{office.url}/services", json=body)
    assert response.status_code == status, response.text
    return response.json()


async def test_a_company_that_is_not_of_towing(office):
    form = await make(office)
    service = await write(office, form, rooms=3, size="Casa")
    assert service["total"] == "165.00"
    assert service["form_name"] == "Limpeza"
    wrong = await write(office, form, 422, size="Barco")
    assert wrong["error"]["fields"] == {"rooms": "MISSING", "size": "BAD_CHOICE"}
    found = await office.admin.get(f"{office.url}/services?search=casa")
    assert found.json()["count"] == 1


async def test_only_admins_of_the_company_change_it(office):
    form = await make(office)
    settings = f"{office.url}/settings"
    body = (await office.admin.get(settings)).json()
    for client in (office.manager, office.staff):
        assert (await client.get(settings)).status_code == 403
        assert (await client.put(settings, json=body)).status_code == 403
        forms = f"{office.url}/forms"
        assert (await client.post(forms, json=HOUSE)).status_code == 403
        path = f"{forms}/{form['id']}"
        assert (await client.put(path, json=HOUSE)).status_code == 403
        assert (await client.post(f"{path}/archive")).status_code == 403
        # They need them to write something down
        assert (await client.get(forms)).status_code == 200
        assert (await client.get(f"{office.url}/categories")).status_code == 200


async def test_changing_a_form_does_not_change_the_past(office):
    form = await make(office)
    service = await write(office, form, rooms=2, size="Casa")
    path = f"{office.url}/forms/{form['id']}"
    without_size = [field for field in HOUSE["fields"] if field["key"] != "size"]
    new = {**HOUSE, "fields": without_size, "lines": HOUSE["lines"][:1]}
    saved = (await office.admin.put(path, json=new)).json()
    assert [f["key"] for f in saved["fields"] if f["archived"]] == ["size"]

    address = f"{office.url}/services/{service['id']}"
    before = (await office.admin.get(address)).json()
    assert before["total"] == "110.00"
    assert before["values"]["size"] == "Casa"

    # Until someone changes it, and what was put away stays
    body = {"form_id": form["id"], "date": "2026-12-13", "values": {"rooms": 2}}
    body["values"]["room_rate"] = 50
    after = (await office.admin.put(address, json=body)).json()
    assert after["total"] == "100.00"
    assert after["values"]["size"] == "Casa"

    other_type = [{**without_size[0], "type": "text"}, *without_size[1:]]
    refused = await office.admin.put(
        path, json={**new, "fields": other_type, "lines": []}
    )
    assert refused.json()["error"]["code"] == "FIELD_TYPE_CHANGED"


async def test_a_form_that_is_not_used_anymore(office):
    form = await make(office)
    service = await write(office, form, rooms=1, room_rate=90)
    archive = f"{office.url}/forms/{form['id']}/archive"
    assert (await office.admin.post(archive)).status_code == 204
    refused = await write(office, form, 400, rooms=1)
    assert refused["error"]["code"] == "FORM_ARCHIVED"
    body = {"form_id": form["id"], "date": "2026-12-14", "notes": "x"}
    body["values"] = {"rooms": 1, "room_rate": 90}
    changed = await office.staff.put(
        f"{office.url}/services/{service['id']}", json=body
    )
    assert changed.status_code == 200
    for name, form_id in office.forms.items():
        last = await office.admin.post(f"{office.url}/forms/{form_id}/archive")
        assert (last.status_code == 204) == (name != "Socorro e resgate")


async def test_categories_and_words_of_the_company(world, office):
    path = f"{office.url}/settings"
    assert "HT é hora trabalhada" in (await office.admin.get(path)).json()["vocabulary"]
    new = {
        "categories": [{"key": "uniforms", "label": "Fardas"}],
        "vocabulary": "XPTO é o nome do depósito.",
    }
    saved = (await office.admin.put(path, json=new)).json()
    # The old ones are only put away, since old expenses have them
    assert {c["key"] for c in saved["categories"] if c["archived"]} >= {"fuel", "other"}

    await make(office)
    world.turn_on("ai-capture")
    world.will_say(
        {
            "records": [
                {"kind": "service", "form": "Limpeza", "f_rooms": 2, "f_size": "Casa"}
            ]
        }
    )
    read = await office.staff.post(f"{office.url}/captures", data={"note": "2 quartos"})
    [draft] = read.json()["drafts"]
    assert draft["fields"]["values"]["rooms"] == "2"
    system = world.asked[0]["messages"][0]["content"]
    assert "XPTO é o nome do depósito." in system
    assert "Limpeza. Quartos: Quartos x Por quarto; Imposto: Imposto%" in system
    schema = world.asked[0]["response_format"]["json_schema"]["schema"]
    fields = schema["properties"]["records"]["items"]["properties"]
    assert fields["f_size"]["enum"] == ["Casa", "Prédio"]
    assert fields["category"]["enum"] == ["uniforms"]


async def test_forms_of_other_companies(make_office):
    one, other = await make_office(), await make_office()
    form = await make(one)
    path = f"{other.url}/forms/{form['id']}"
    assert (await other.admin.put(path, json=HOUSE)).status_code == 404
    assert (await other.admin.post(f"{path}/archive")).status_code == 404
    again = await one.admin.post(f"{one.url}/forms", json=HOUSE)
    assert again.json()["error"]["code"] == "NAME_IN_USE"


async def test_begins_with_the_chosen_template(world, client_of):
    from tests.conftest import new_cnpj

    person = client_of(world.add())
    body = {"cnpj": new_cnpj(), "name": "Consertos", "template": "general"}
    company = (await person.post("/companies", json=body)).json()
    forms = (await person.get(f"/companies/{company['id']}/forms")).json()
    assert [form["name"] for form in forms] == ["Serviço"]
