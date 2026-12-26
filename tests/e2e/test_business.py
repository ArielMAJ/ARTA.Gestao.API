from uuid import uuid4

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError, ProgrammingError

from src.database.engine import system, tenant
from src.database.models import Service


async def test_total_is_always_calculated_here(office):
    made = await office.service(km=340, exit_fee=200, km_rate=3.5)
    assert made["total"] == "1250.00"
    assert [line["kind"] for line in made["lines"]] == ["fixed", "per_unit"]
    lie = await office.admin.post(f"{office.url}/services", json=office.body(total=1))
    assert lie.status_code == 422


async def test_staff_only_sees_their_own_and_what_was_shared(office):
    hidden = await office.service(protocol="hidden")
    shown = await office.service(protocol="shown")
    mine = await office.service(office.staff, protocol="mine")
    staff_id = office.people["staff"]["id"]
    shared = await office.admin.put(
        f"{office.url}/services/{shown['id']}/shares", json={"people": [staff_id]}
    )
    assert shared.json()["shared_with"] == [staff_id]

    page = (await office.staff.get(f"{office.url}/services")).json()
    assert {item["values"]["protocol"] for item in page["items"]} == {"shown", "mine"}
    assert page["count"] == 2
    assert page["total"] == "496.00"
    path = f"{office.url}/services/"
    assert (await office.staff.get(path + hidden["id"])).status_code == 404

    # To look at, and not to change
    seen = await office.staff.get(path + shown["id"])
    assert not seen.json()["can_edit"]
    assert seen.json()["shared_with"] == []
    status = {"status": "paid"}
    for one, expected in ((shown, 403), (hidden, 404), (mine, 200)):
        changed = await office.staff.put(f"{path}{one['id']}/status", json=status)
        assert changed.status_code == expected
    assert (await office.staff.delete(path + shown["id"])).status_code == 403
    shares = await office.staff.put(f"{path}{mine['id']}/shares", json={"people": []})
    assert shares.status_code == 403

    overview = await office.staff.get(f"{office.url}/overview?month=2026-12")
    assert overview.json()["services"] == 2
    everything = await office.manager.get(f"{office.url}/overview?month=2026-12")
    assert everything.json()["services"] == 3

    # Leaving takes away what was shared
    await office.admin.delete(f"{office.url}/team/{staff_id}")
    after = await office.admin.get(path + shown["id"])
    assert after.json()["shared_with"] == []


async def test_expenses(office):
    path = f"{office.url}/expenses"
    salary = {"category": "salary", "date": "2026-12-05", "amount": 2500}
    fuel = {"category": "fuel", "date": "2026-12-06", "amount": 350.5, "paid": False}
    assert (await office.admin.post(path, json=salary)).status_code == 201
    mine = (await office.staff.post(path, json=fuel)).json()

    page = (await office.staff.get(path)).json()
    assert [item["category"] for item in page["items"]] == ["fuel"]
    assert (await office.manager.get(path)).json()["total"] == "2850.50"
    # The link of one opens only for who can see it
    one = await office.manager.get(f"{path}/{mine['id']}")
    assert (one.json()["amount"], one.json()["can_edit"]) == ("350.50", True)
    hidden = (await office.admin.get(path)).json()["items"][-1]
    assert hidden["category"] == "salary"
    assert (await office.staff.get(f"{path}/{hidden['id']}")).status_code == 404
    unknown = await office.admin.post(path, json={**fuel, "category": "nope"})
    assert unknown.status_code == 422

    await office.service(km=0)
    overview = await office.admin.get(f"{office.url}/overview?month=2026-12")
    month = overview.json()
    assert month["income"] == "180.00"
    assert month["expenses"] == "2850.50"
    assert month["to_pay"] == {"key": "", "amount": "350.50", "count": 1}
    assert month["by_form"][0]["key"] == "Guincho"
    assert month["by_partner"] == [{"key": "", "amount": "180.00", "count": 1}]
    assert len(month["history"]) == 6
    assert month["history"][-1]["month"] == "2026-12"

    assert (await office.staff.delete(f"{path}/{mine['id']}")).status_code == 204


async def test_partners_and_billing_everything(office):
    path = f"{office.url}/partners"
    rates = {office.forms["Guincho"]: {"exit_fee": "200.00", "km_rate": "3.50"}}
    new = {"name": "Seguradora", "rates": rates}
    assert (await office.staff.post(path, json=new)).status_code == 403
    partner = (await office.admin.post(path, json=new)).json()
    assert partner["rates"] == rates
    again = await office.admin.post(path, json=new)
    assert again.json()["error"]["code"] == "NAME_IN_USE"

    await office.service(partner_id=partner["id"])
    await office.service()
    query = f"before=done&after=billed&partner_id={partner['id']}"
    done = await office.admin.post(f"{office.url}/services/mark-all?{query}")
    assert done.json() == {"changed": 1}
    refused = await office.staff.post(f"{office.url}/services/mark-all?{query}")
    assert refused.status_code == 403


async def test_search_and_export(office):
    await office.service(vehicle_plate="abc-1d23", customer_name="=1+1", km=60.5)
    found = await office.admin.get(f"{office.url}/services?search=ABC1D23")
    assert found.json()["count"] == 1
    assert (await office.admin.get(f"{office.url}/services?search=%25")).json()[
        "count"
    ] == 0
    file = await office.admin.get(
        f"{office.url}/export/services.csv?start=2026-12-01&end=2026-12-31"
    )
    text = file.text
    assert "'=1+1" in text
    assert "249,70" in text


# Between companies


async def test_one_company_never_sees_another(make_office):
    one, other = await make_office(), await make_office()
    service = await one.service()
    partner = (
        await one.admin.post(f"{one.url}/partners", json={"name": "Seguradora"})
    ).json()

    assert (await other.admin.get(f"{one.url}/services")).status_code == 404
    path = f"{other.url}/services/{service['id']}"
    assert (await other.admin.get(path)).status_code == 404
    assert (await other.admin.delete(path)).status_code == 404
    body = other.body(partner_id=partner["id"])
    borrowed = {**other.body(), "form_id": one.forms["Guincho"]}
    assert (
        await other.admin.post(f"{other.url}/services", json=borrowed)
    ).status_code == 404
    assert (await other.admin.put(path, json=body)).status_code == 404
    assert (
        await other.admin.post(f"{other.url}/services", json=body)
    ).status_code == 404
    mine = await other.service()
    stranger = one.people["staff"]["id"]
    shared = await other.admin.put(
        f"{other.url}/services/{mine['id']}/shares", json={"people": [stranger]}
    )
    assert shared.status_code == 404


async def test_postgres_is_the_wall_even_without_a_where(make_office):
    one, other = await make_office(), await make_office()
    service = await one.service()
    await other.service()

    async with tenant(other.id) as db:
        companies = {str(s.company_id) for s in await db.scalars(select(Service))}
        assert companies == {other.id}
        gone = await db.execute(
            text("DELETE FROM services WHERE id = :id"), {"id": service["id"]}
        )
        assert gone.rowcount == 0
    with pytest.raises(DBAPIError):
        async with tenant(other.id) as db:
            await db.execute(
                text("UPDATE services SET company_id = :id"), {"id": one.id}
            )
    for forbidden in ("companies", "invitations", "connection_tokens", "memberships"):
        with pytest.raises(ProgrammingError):
            async with tenant(other.id) as db:
                await db.execute(text(f"SELECT * FROM {forbidden}"))  # noqa: S608
    with pytest.raises(ProgrammingError):
        async with tenant(other.id) as db:
            await db.execute(text("SELECT email FROM people"))
    async with system() as db:
        await db.execute(text("SET LOCAL ROLE gestao_tenant"))
        # Nobody said which company it is
        assert not (await db.scalars(select(Service))).all()


async def test_a_company_that_does_not_exist(office):
    assert (await office.admin.get(f"/companies/{uuid4()}/services")).status_code == 404
