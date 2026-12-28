import asyncio
from uuid import uuid4

from sqlalchemy import select

from src.database.engine import system
from src.database.models import PlatformVisit
from tests.conftest import new_cnpj


async def test_company_from_the_cnpj(world, client_of):
    person = client_of(world.add())
    wrong = await person.post("/companies", json={"cnpj": "123", "name": "Guincho"})
    assert wrong.status_code == 422
    assert wrong.json()["error"]["code"] == "BAD_CNPJ"

    cnpj = new_cnpj()
    made = await person.post("/companies", json={"cnpj": cnpj, "name": "Guincho"})
    assert made.json()["role"] == "admin"
    other = client_of(world.add())
    again = await other.post("/companies", json={"cnpj": cnpj, "name": "Outro"})
    assert again.json()["error"]["code"] == "CNPJ_IN_USE"

    me = (await person.get("/me")).json()
    assert [company["cnpj"] for company in me["companies"]] == [cnpj]


async def test_same_cnpj_written_in_another_way(world, client_of):
    n = new_cnpj()
    marked = f" {n[:2]}.{n[2:5]}.{n[5:8]}/{n[8:12]}-{n[12:]} "
    first, second = client_of(world.add()), client_of(world.add())
    made = await first.post("/companies", json={"cnpj": n, "name": "Guincho"})
    assert made.status_code == 201
    for client in (first, second):
        body = {"cnpj": marked, "name": "Outro"}
        again = await client.post("/companies", json=body)
        assert again.json()["error"]["code"] == "CNPJ_IN_USE"


async def test_colors(office):
    for color, status in (("sky", 200), ("stone", 200), ("#ff0000", 422)):
        body = {"name": "Guincho Teste", "color": color}
        changed = await office.admin.put(office.url, json=body)
        assert changed.status_code == status, color


async def test_same_cnpj_at_the_same_time(world, client_of):
    cnpj = new_cnpj()
    people = [client_of(world.add()) for _ in range(5)]
    answers = await asyncio.gather(
        *(p.post("/companies", json={"cnpj": cnpj, "name": "Guincho"}) for p in people)
    )
    assert sorted(a.status_code for a in answers) == [201, 409, 409, 409, 409]


async def test_nothing_opens_before_confirming_the_email(world, client_of):
    person = client_of(world.add(confirmed=False))
    body = {"cnpj": new_cnpj(), "name": "Guincho"}
    world.turn_on("emails")
    me = (await person.get("/me")).json()
    assert me["must_confirm_email"]
    refused = await person.post("/companies", json=body)
    assert refused.json()["error"]["code"] == "EMAIL_NOT_CONFIRMED"


async def test_without_emails_nobody_has_to_confirm(world, client_of):
    person = client_of(world.add(confirmed=False))
    assert not (await person.get("/me")).json()["must_confirm_email"]
    made = await person.post("/companies", json={"cnpj": new_cnpj(), "name": "Guincho"})
    assert made.status_code == 201
    for path in ("/auth/password-reset", "/auth/email-confirmation"):
        off = await person.post(path, json={"email": "a@example.com"})
        assert off.json()["error"]["code"] == "EMAILS_UNAVAILABLE"


async def test_invitation_only_works_for_its_email_and_once(world, office, client_of):
    guest, thief = world.add(), world.add()
    invited = await office.admin.post(
        f"{office.url}/invitations", json={"email": guest["email"], "role": "staff"}
    )
    assert not invited.json()["emailed"]
    body = {"token": invited.json()["link"].split("#token=")[1]}
    accept = "/invitations/accept"
    assert (await client_of(thief).post(accept, json=body)).status_code == 404
    assert (await client_of(guest).post(accept, json=body)).status_code == 200
    assert (await client_of(guest).post(accept, json=body)).status_code == 404


async def test_invitation_by_email(world, office, client_of):
    world.turn_on("emails")
    guest = world.add()
    invited = await office.admin.post(
        f"{office.url}/invitations", json={"email": guest["email"], "role": "manager"}
    )
    assert invited.json()["emailed"]
    assert world.emails[0]["to"] == guest["email"]
    assert world.emails[0]["item"]["name"] == "Guincho Teste"
    [waiting] = (await client_of(guest).get("/me")).json()["invitations"]
    accepted = await client_of(guest).post(f"/invitations/{waiting['id']}/accept")
    assert accepted.json()["company_id"] == office.id


async def test_who_takes_care_of_whom(world, office):
    admin_id = office.people["admin"]["id"]
    manager_id = office.people["manager"]["id"]
    staff_id = office.people["staff"]["id"]
    new = {"email": "novo@example.com", "role": "manager"}
    team, invitations = f"{office.url}/team", f"{office.url}/invitations"

    assert (await office.manager.post(invitations, json=new)).status_code == 403
    assert (await office.staff.get(team)).status_code == 403
    assert (await office.staff.post(invitations, json=new)).status_code == 403
    assert (await office.manager.delete(f"{team}/{admin_id}")).status_code == 403
    assert (await office.staff.delete(f"{team}/{manager_id}")).status_code == 403
    # Someone always stays to take care of it
    last = await office.admin.delete(f"{team}/{admin_id}")
    assert last.json()["error"]["code"] == "LAST_ADMIN"
    demoted = await office.admin.put(f"{team}/{admin_id}", json={"role": "staff"})
    assert demoted.json()["error"]["code"] == "LAST_ADMIN"
    changed = await office.manager.put(f"{team}/{staff_id}", json={"role": "manager"})
    assert changed.status_code == 403
    # Taking care of the platform isn't something that a company gives
    crown = await office.admin.put(f"{team}/{manager_id}", json={"role": "platform"})
    assert crown.status_code == 422

    assert (await office.manager.delete(f"{team}/{staff_id}")).status_code == 204
    assert (await office.staff.get(f"{office.url}/services")).status_code == 404


async def test_only_an_admin_deletes_and_writes_the_cnpj_again(office):
    [company] = (await office.admin.get("/me")).json()["companies"]
    path = f"{office.url}/delete"
    right = {"cnpj": company["cnpj"]}
    assert (await office.manager.post(path, json=right)).status_code == 403
    other = await office.admin.post(path, json={"cnpj": new_cnpj()})
    assert other.json()["error"]["code"] == "OTHER_CNPJ"
    await office.service()
    assert (await office.admin.post(path, json=right)).status_code == 204
    assert (await office.admin.get(f"{office.url}/services")).status_code == 404
    assert (await office.manager.get("/me")).json()["deleted_companies"] == []
    me = (await office.admin.get("/me")).json()
    assert me["companies"] == []
    assert [one["id"] for one in me["deleted_companies"]] == [office.id]

    # Only who was its admin brings it back, with everything
    back = f"{office.url}/restore"
    assert (await office.manager.post(back)).status_code == 404
    assert (await office.admin.post(back)).json()["id"] == office.id
    assert (await office.manager.get(f"{office.url}/services")).json()["count"] == 1
    assert (await office.admin.post(back)).status_code == 404

    # Erasing is for the ones that were already deleted
    erase = f"{office.url}/erase"
    assert (await office.admin.post(erase, json=right)).status_code == 404
    await office.admin.post(path, json=right)
    assert (await office.manager.post(erase, json=right)).status_code == 404
    again = {**right, "name": "Outra vez"}
    assert (await office.manager.post("/companies", json=again)).status_code == 201
    taken = await office.admin.post(back)
    assert taken.json()["error"]["code"] == "CNPJ_IN_USE"
    assert (await office.admin.post(erase, json=right)).status_code == 204
    assert (await office.admin.get("/me")).json()["deleted_companies"] == []


async def test_currency(office):
    [company] = (await office.admin.get("/me")).json()["companies"]
    assert company["currency"] == "BRL"
    change = {"name": "Guincho Teste", "currency": "ARS"}
    saved = await office.admin.put(office.url, json=change)
    assert saved.json()["currency"] == "ARS"
    # Without saying it, it stays
    kept = await office.admin.put(office.url, json={"name": "Guincho Teste"})
    assert kept.json()["currency"] == "ARS"
    wrong = await office.admin.put(office.url, json={**change, "currency": "XXX"})
    assert wrong.status_code == 422


async def test_admin(world, office, client_of):
    admin = client_of(world.add("Ada Admin", id=1))
    for path in ("totals", "ai", "companies", "features", "features/emails/changes"):
        assert (await office.admin.get(f"/admin/{path}")).status_code == 404
        assert (await admin.get(f"/admin/{path}")).status_code == 200

    rules = {"enabled": True}
    changed = await admin.put("/admin/features/emails", json=rules)
    assert changed.json()["enabled"]
    assert (await admin.put("/admin/features/nope", json=rules)).status_code == 404
    refused = await office.admin.put("/admin/features/emails", json=rules)
    assert refused.status_code == 404

    suspend = {"suspended": True, "ai_daily_limit": 5}
    await admin.put(f"/admin/companies/{office.id}", json=suspend)
    closed = await office.admin.get(f"{office.url}/services")
    assert closed.json()["error"]["code"] == "COMPANY_SUSPENDED"
    missing = await admin.put(f"/admin/companies/{uuid4()}", json=suspend)
    assert missing.status_code == 404


async def test_who_takes_care_of_the_platform_sees_all_and_changes_nothing(
    world, office, client_of
):
    platform = client_of(world.add("Ada Admin", id=1))
    service = await office.service(protocol="seen")
    seen = (await platform.get(f"{office.url}/services")).json()
    assert seen["items"][0]["values"]["protocol"] == "seen"
    assert not seen["items"][0]["can_edit"]
    for path in ("team", "settings", "forms", "partners", "expenses"):
        assert (await platform.get(f"{office.url}/{path}")).status_code == 200
    body = office.body(values={"km": 1})
    path = f"{office.url}/services"
    assert (await platform.post(path, json=body)).status_code == 403
    assert (await platform.delete(f"{path}/{service['id']}")).status_code == 403
    assert (
        await platform.post(f"{office.url}/chats/{uuid4()}/messages")
    ).status_code == 403

    # It is written down for the platform, and isn't something that the company did
    async with system() as db:
        visits = select(PlatformVisit).where(PlatformVisit.company_id == office.id)
        assert len((await db.scalars(visits)).all()) == 1
    history = (await office.admin.get(f"{office.url}/history")).json()
    assert "Ada Admin" not in {event["person_name"] for event in history["items"]}
