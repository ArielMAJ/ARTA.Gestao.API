import pytest
from sqlalchemy import text
from sqlalchemy.exc import ProgrammingError

from src.database.engine import tenant
from src.services import access


async def history(who, office, query: str = "") -> list[dict]:
    response = await who.get(f"{office.url}/history{query}")
    assert response.status_code == 200, response.text
    return response.json()["items"]


def about(events: list[dict]) -> list[tuple[str, str, str]]:
    return [(e["module"], e["action"], e["person_name"]) for e in events]


async def test_begins_with_who_came_in(office):
    events = await history(office.admin, office)
    assert about(events) == [
        ("team", "joined", "Keila Ajuda"),
        ("team", "invited", "Dora Dona"),
        ("team", "joined", "Gil Gerente"),
        ("team", "invited", "Dora Dona"),
        ("settings", "created", "Dora Dona"),
    ]
    assert events[0]["details"] == {"role": "staff", "invited_by": "Dora Dona"}
    people = (await office.admin.get(f"{office.url}/team")).json()["people"]
    assert all(person["joined_at"] and person["seen_at"] for person in people)


async def test_only_for_the_admins(office):
    for who in (office.manager, office.staff):
        assert (await who.get(f"{office.url}/history")).status_code == 403


async def test_what_changed_in_a_service(office):
    service = await office.service(office.staff, customer_name="Seu Zé")
    path = f"{office.url}/services/{service['id']}"
    values = {**service["values"], "km": 100}
    await office.manager.put(path, json=office.body(values=values, notes="Longe"))
    # The same again isn't a change
    await office.manager.put(path, json=office.body(values=values, notes="Longe"))
    await office.admin.put(f"{path}/status", json={"status": "billed"})
    await office.admin.put(f"{path}/status", json={"status": "billed"})
    events = await history(office.admin, office, "?module=services")
    assert about(events) == [
        ("services", "changed", "Dora Dona"),
        ("services", "changed", "Gil Gerente"),
        ("services", "created", "Keila Ajuda"),
    ]
    status, edited, made = events
    assert made["target"].startswith("Guincho · ")
    [change] = status["details"]["changes"]
    assert (change["before"], change["after"]) == ("done", "billed")
    by_field = {one["field"]: one for one in edited["details"]["changes"]}
    assert set(by_field) == {"notes", "total", "f_km"}
    assert by_field["f_km"]["label"]
    assert (by_field["f_km"]["before"], by_field["f_km"]["after"]) == ("60", "100")


async def test_what_is_deleted_comes_back(office):
    service = await office.service()
    fuel = {"category": "fuel", "date": "2026-12-06", "amount": 350.5}
    expense = (await office.admin.post(f"{office.url}/expenses", json=fuel)).json()
    for kind, one, total in (
        ("services", service, "income"),
        ("expenses", expense, "expenses"),
    ):
        path = f"{office.url}/{kind}/{one['id']}"
        gone = await office.admin.delete(path)
        assert gone.status_code == 204
        assert (await office.admin.get(f"{office.url}/{kind}")).json()["count"] == 0
        again = await office.admin.delete(path)
        assert again.status_code == 404
        month = await office.admin.get(f"{office.url}/overview?month=2026-12")
        assert month.json()[total] == "0.00"

        [gone] = await history(office.admin, office, f"?module={kind}&action=deleted")
        assert gone["can_restore"]
        # Who can't see it can't bring it back
        assert (await office.staff.post(f"{path}/restore")).status_code == 404
        assert (await office.admin.post(f"{path}/restore")).status_code == 200
        assert (await office.admin.post(f"{path}/restore")).status_code == 404
        assert (await office.admin.get(f"{office.url}/{kind}")).json()["count"] == 1
        [gone] = await history(office.admin, office, f"?module={kind}&action=deleted")
        assert not gone["can_restore"]
    back = await history(office.admin, office, "?action=restored")
    assert {event["module"] for event in back} == {"services", "expenses"}


async def test_the_rest_of_what_people_do(office):
    partners = f"{office.url}/partners"
    partner = (await office.admin.post(partners, json={"name": "Seguradora"})).json()
    path = f"{partners}/{partner['id']}"
    rates = {office.forms["Guincho"]: {"exit_fee": "200.00"}}
    await office.admin.put(path, json={"name": "Seguradora X", "rates": rates})
    await office.admin.post(f"{path}/archive")
    [archived, edited, made] = await history(office.admin, office, "?module=partners")
    assert archived["can_restore"] and archived["target"] == "Seguradora X"
    fields = [one["field"] for one in edited["details"]["changes"]]
    assert fields == ["name", "rates"]
    assert made["target"] == "Seguradora"

    staff_id = office.people["staff"]["id"]
    await office.admin.put(f"{office.url}/team/{staff_id}", json={"role": "manager"})
    await office.admin.delete(f"{office.url}/team/{staff_id}")
    manager_id = office.people["manager"]["id"]
    await office.manager.delete(f"{office.url}/team/{manager_id}")
    team = await history(office.admin, office, "?module=team")
    assert [event["action"] for event in team[:3]] == ["left", "removed", "changed"]
    await office.admin.put(office.url, json={"name": "Guincho Novo"})
    [renamed, *_] = await history(office.admin, office, "?module=settings")
    assert renamed["details"]["changes"][0]["after"] == "Guincho Novo"
    of_one = await history(office.admin, office, f"?person_id={manager_id}")
    assert {event["person_id"] for event in of_one} == {manager_id}


async def test_a_new_login(world, office, client_of):
    staff = office.people["staff"]
    world.people["token-again"] = staff
    office.staff.headers["Authorization"] = "Bearer token-again"
    await office.staff.get("/me")
    access._seen.clear()
    await office.staff.get("/me")
    events = await history(office.admin, office, "?module=logins")
    assert about(events) == [("logins", "logged_in", "Keila Ajuda")]


async def test_nobody_changes_what_was_written(office, make_office):
    other = await make_office()
    assert not {e["id"] for e in await history(office.admin, office)} & {
        e["id"] for e in await history(other.admin, other)
    }
    for order in ("UPDATE events SET target = ''", "DELETE FROM events"):
        with pytest.raises(ProgrammingError):
            async with tenant(office.id) as db:
                await db.execute(text(order))


@pytest.mark.parametrize(
    ("body", "code"),
    [
        ({"values": {"exit_fee": 180}}, "NO_LABEL"),
        ({"values": {}}, "NO_LABEL"),
        ({"values": {"customer_name": "Seu Zé"}}, "NO_PRICE"),
        ({"notes": "Seu Zé", "values": {}}, "NO_PRICE"),
        ({"values": {"customer_name": "Seu Zé"}, "agreed_total": 0}, None),
        ({"values": {"customer_name": "Seu Zé"}, "status": "scheduled"}, None),
        ({"values": {"customer_name": "Seu Zé"}, "agreed_total": 150}, None),
    ],
)
async def test_a_service_is_never_empty(office, body, code):
    path = f"{office.url}/services"
    response = await office.staff.post(path, json=office.body(**body))
    if code:
        assert response.json()["error"]["code"] == code
        assert response.status_code == 422
    else:
        assert response.status_code == 201, response.text


async def test_a_scheduled_one_needs_a_price_to_be_done(office):
    body = office.body(values={"customer_name": "Seu Zé"}, status="scheduled")
    service = (await office.admin.post(f"{office.url}/services", json=body)).json()
    path = f"{office.url}/services/{service['id']}/status"
    done = await office.admin.put(path, json={"status": "done"})
    assert done.json()["error"]["code"] == "NO_PRICE"
