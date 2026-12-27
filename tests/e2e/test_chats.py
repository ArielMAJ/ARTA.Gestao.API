"""Conversations that are kept: written while someone looks, and finished without them."""

import asyncio
import json
from uuid import UUID, uuid4

import pytest
from sqlalchemy import text

from src.ai import talk
from src.ai.writer import Writer
from src.database.engine import engine

SERVICE = {
    "form": "guincho",
    "date": "2026-12-13",
    "values": [{"field": "km", "value": "60"}, {"field": "exit_fee", "value": "180"}],
    "notes": "Teste",
}


@pytest.fixture(autouse=True)
def on(world):
    world.turn_on("ai-assistant")


async def say(client, office, chat, words, **more):
    answer = await client.post(
        f"{office.url}/chats/{chat}/messages", data={"text": words}, **more
    )
    if answer.status_code != 200:
        return answer
    lines = answer.text.split("\n\n")
    return [json.loads(line[6:]) for line in lines if line.startswith("data: ")]


async def read(client, office, chat):
    return (await client.get(f"{office.url}/chats/{chat}")).json()


async def test_written_little_by_little_and_kept(world, office):
    chat = str(uuid4())
    world.will_say("Vou olhar.", calls=[("search_services", {"search": ""})])
    world.will_say("Foi 1 serviço este mês.")
    world.will_say('"Serviços do mês."')
    events = await say(office.admin, office, chat, "quantos serviços?")
    kinds = [event["type"] for event in events]
    assert kinds.index("tool") < kinds.index("clear") < kinds.index("done")
    after = events[kinds.index("clear") :]
    said = "".join(e["text"] for e in after if e["type"] == "text")
    assert said == "Foi 1 serviço este mês."
    assert events[-1] == {"type": "title", "title": "Serviços do mês"}

    kept = await read(office.admin, office, chat)
    assert kept["title"] == "Serviços do mês"
    mine, answer = kept["messages"]
    assert (mine["role"], mine["text"]) == ("user", "quantos serviços?")
    assert (answer["state"], answer["text"]) == ("done", said)
    assert answer["used"] == ["search_services"]

    # It remembers, and only names it once
    world.will_say("Em novembro foram 2.")
    await say(office.admin, office, chat, "e em novembro?")
    sent = [m["content"] for m in world.asked[-1]["messages"][1:]]
    assert sent == ["quantos serviços?", said, "e em novembro?"]
    [one] = (await office.admin.get(f"{office.url}/chats")).json()["items"]
    assert one["id"] == chat and not one["is_writing"]


async def test_what_gemini_thought_goes_back(world, office):
    thought = {"google": {"thought_signature": "abc"}}
    lost = {"google": {"thought_signature": "skip_thought_signature_validator"}}
    for sent, back in ((thought, thought), (None, lost)):
        world.will_say("", calls=[("list_partners", {})])
        call = world.answers[-1]["choices"][0]["message"]["tool_calls"][0]
        if sent:
            call["extra_content"] = sent
        world.will_say("Pronto.")
        world.will_say("Nome")
        await say(office.admin, office, str(uuid4()), "quem paga?")
        [again] = world.asked[-2]["messages"][-2]["tool_calls"]
        assert again["extra_content"] == back
        assert again["function"] == {"name": "list_partners", "arguments": "{}"}


async def test_name_search_and_delete(world, office):
    chats = [str(uuid4()) for _ in range(2)]
    for chat, words in zip(chats, ("Guinchos de Feira", "Gastos 100%"), strict=True):
        world.will_say("Pronto.")
        world.answers += [503, 503]
        await say(office.staff, office, chat, words)
    path = f"{office.url}/chats"

    async def titles(search=""):
        found = await office.staff.get(path, params={"search": search})
        return [one["title"] for one in found.json()["items"]]

    # Without a better name, its first words. The newest comes first
    assert await titles() == ["Gastos 100%", "Guinchos de Feira"]
    renamed = await office.staff.put(f"{path}/{chats[0]}", json={"title": "Reboques"})
    assert renamed.status_code == 204
    assert await titles("feira") == ["Reboques"]
    assert await titles("%") == ["Gastos 100%"]
    empty = await office.staff.put(f"{path}/{chats[0]}", json={"title": " "})
    assert empty.status_code == 422
    deleted = await office.staff.delete(f"{path}/{chats[0]}")
    assert deleted.status_code == 204
    assert (await office.staff.get(f"{path}/{chats[0]}")).status_code == 404
    assert await titles() == ["Gastos 100%"]


async def test_of_nobody_else(world, office, make_office):
    chat = str(uuid4())
    world.will_say("Pronto.")
    world.will_say("Nome")
    await say(office.staff, office, chat, "segredo")
    other = await make_office()
    path = f"/chats/{chat}"
    for client, url in (
        (office.admin, office.url),
        (other.admin, other.url),
        (other.admin, office.url),
    ):
        assert (await client.get(url + path)).status_code == 404
        renamed = await client.put(url + path, json={"title": "x"})
        assert renamed.status_code == 404
        deleted = await client.delete(url + path)
        assert deleted.status_code == 404
        sent = await client.post(f"{url}{path}/messages", data={"text": "oi"})
        assert sent.status_code == 404
    listed = await office.admin.get(f"{office.url}/chats", params={"search": "segredo"})
    assert listed.json() == {"items": [], "count": 0, "next": None}
    # Who leaves the company takes them
    staff = office.people["staff"]["id"]
    left = await office.admin.delete(f"{office.url}/team/{staff}")
    assert left.status_code == 204
    async with engine.begin() as db:
        found = await db.execute(
            text("SELECT id FROM chats WHERE id = :id"), {"id": UUID(chat)}
        )
    assert not found.all()


async def test_what_failed_can_be_asked_again(world, office):
    chat = str(uuid4())
    world.answers += [503, 503]
    [failed] = await say(office.admin, office, chat, "oi")
    assert (failed["type"], failed["code"]) == ("failed", "AI_UNAVAILABLE")
    _, answer = (await read(office.admin, office, chat))["messages"]
    assert (answer["state"], answer["problem"]) == ("failed", "AI_UNAVAILABLE")
    world.will_say("Olá.")
    world.will_say("Saudação")
    await say(office.admin, office, chat, "oi de novo")
    kept = await read(office.admin, office, chat)
    assert [m["text"] for m in kept["messages"]] == ["oi de novo", "Olá."]
    assert kept["title"] in ("oi", "Saudação")


async def test_the_other_model_begins_again(world, office):
    chat = str(uuid4())
    whole = {"choices": [{"delta": {"content": "Metade"}}]}
    world.pieces = f"data: {json.dumps(whole)}\n\n".encode()
    world.answers.append(200)
    world.will_say("Inteira.")
    world.will_say("Nome")
    events = await say(office.admin, office, chat, "oi")
    assert [e["type"] for e in events[:2]] == ["text", "clear"]
    assert events[-2]["message"]["text"] == "Inteira."


async def test_one_at_a_time_until_it_is_silent(world, office):
    chat = str(uuid4())
    world.will_say("Um.")
    world.will_say("Nome")
    await say(office.admin, office, chat, "oi")
    write = "UPDATE chat_messages SET state = 'writing', updated_at = now() - "
    where = " WHERE role = 'model' AND chat_id = :id"
    async with engine.begin() as db:
        await db.execute(text(write + "interval '0'" + where), {"id": UUID(chat)})
    assert (await read(office.admin, office, chat))["is_writing"]
    busy = await say(office.admin, office, chat, "oi?")
    assert (busy.status_code, busy.json()["error"]["code"]) == (409, "STILL_ANSWERING")
    async with engine.begin() as db:
        await db.execute(text(write + "interval '1 hour'" + where), {"id": UUID(chat)})
    kept = await read(office.admin, office, chat)
    assert (kept["is_writing"], kept["messages"][1]["problem"]) == (
        False,
        "ANSWER_STOPPED",
    )
    world.will_say("Dois.")
    world.will_say("Nome")
    await say(office.admin, office, chat, "oi!")
    kept = await read(office.admin, office, chat)
    assert [m["text"] for m in kept["messages"]] == ["oi!", "Dois."]


async def test_drafts_come_back_with_what_was_done(world, office):
    chat = str(uuid4())
    world.will_say("", calls=[("create_service", SERVICE), ("create_service", SERVICE)])
    world.will_say("Pronto para conferir.")
    world.will_say("Serviço novo")
    events = await say(office.admin, office, chat, "anota dois")
    message = next(e for e in events if e["type"] == "done")["message"]
    capture = message["capture_id"]
    assert len(message["drafts"]) == 2 and message["settled"] == {}
    # Saved, but the app closed before saying it
    fields = message["drafts"][0]["fields"]
    saved = await office.admin.post(
        f"{office.url}/services",
        json={**fields, "capture": {"id": capture, "position": 0}},
    )
    assert saved.status_code == 201, saved.text
    path = f"{office.url}/captures/{capture}/settled"
    left = {"position": 1, "how": "left"}
    told = await office.admin.put(path, json=left)
    assert told.status_code == 204
    stolen = await office.staff.put(path, json=left)
    assert stolen.status_code == 404
    wrong = await office.admin.put(path, json={"position": 2, "how": "left"})
    assert wrong.status_code == 404
    kept = await read(office.admin, office, chat)
    assert kept["messages"][1]["settled"] == {"0": "saved", "1": "left"}


async def test_the_conversation_keeps_how_each_draft_ended(world, office):
    chat = str(uuid4())
    world.will_say("", calls=[("create_service", SERVICE), ("create_service", SERVICE)])
    world.will_say("Pronto para revisão.")
    world.will_say("Título")
    events = await say(office.admin, office, chat, "anota dois")
    message = next(e for e in events if e["type"] == "done")["message"]
    path = f"{office.url}/captures/{message['capture_id']}/settled"
    fields = {**message["drafts"][0]["fields"], "notes": "Corrigido"}
    saved = await office.admin.post(f"{office.url}/services", json=fields)
    final = {"kind": "service", "fields": fields, "saved_id": saved.json()["id"]}
    done = {"position": 0, "how": "saved", "draft": final}
    assert (await office.admin.put(path, json=done)).status_code == 204

    answer = (await read(office.admin, office, chat))["messages"][1]
    assert answer["settled"] == {"0": "saved"}
    kept, other = answer["drafts"]
    assert kept["kind"] == "service"
    assert kept["fields"]["notes"] == "Corrigido"
    assert kept["saved_id"] == saved.json()["id"]
    assert (kept["unsure"], kept["problems"]) == ([], [])
    assert other == message["drafts"][1]


@pytest.mark.parametrize(
    "draft",
    [
        '{"kind": "service", "fields": {"notes": "' + "a" * 31_000 + '"}}',
        '{"kind": "service", "fields": {"notes": NaN}}',
        '{"kind": "service", "fields": {"notes": "\\u0000"}}',
        '{"kind": "found", "fields": {}}',
        '{"kind": "service", "fields": {}, "capture_id": 1}',
        '{"kind": "service", "fields": {}, "saved_id": "../x"}',
    ],
)
async def test_what_a_draft_was_is_checked(world, office, draft):
    world.will_say("", calls=[("create_service", SERVICE)])
    world.will_say("Pronto.")
    world.will_say("Título")
    events = await say(office.admin, office, str(uuid4()), "anota")
    message = next(e for e in events if e["type"] == "done")["message"]
    assert len(message["drafts"]) == 1
    answer = await office.admin.put(
        f"{office.url}/captures/{message['capture_id']}/settled",
        content=f'{{"position": 0, "how": "saved", "draft": {draft}}}',
        headers={"Content-Type": "application/json"},
    )
    assert 400 <= answer.status_code < 500


async def test_goes_on_without_anyone_looking():
    writer, ended = Writer(), []

    async def work():
        writer.hear("a")
        await asyncio.sleep(0.05)
        ended.append(True)
        writer.close()

    async def receive():
        await asyncio.sleep(0.01)
        return {"type": "http.disconnect"}

    async def send(message):
        if message["type"] == "http.response.body":
            raise OSError

    for version in ("2.0", "2.4"):
        ended.clear()
        live = talk.Live(writer, asyncio.create_task(work()))
        scope = {"type": "http", "asgi": {"spec_version": version}}
        await live(scope, receive, send)
        assert ended == [True]


JPEG = ("files", ("page.jpg", b"\xff\xd8\xff\xe0" + b"0" * 100, "image/jpeg"))
READ = {
    "kind": "service",
    "date": "2026-12-13",
    "form": "Guincho",
    "f_km": 60,
    "f_exit_fee": 180,
}


def done(events):
    return next(event for event in events if event["type"] == "done")


async def test_a_photo_is_read_as_outside_of_a_conversation(world, office):
    chat = str(uuid4())
    world.will_say({"records": [READ]})
    world.will_say("Guincho de dezembro")
    events = await say(office.admin, office, chat, "", files=[JPEG])
    message = done(events)["message"]
    assert (message["text"], done(events)["said"]) == ("", "")
    [draft] = message["drafts"]
    assert draft["fields"]["values"]["km"] == "60"
    # With the instructions of a notebook, and once
    read, name = world.asked
    assert "caderno" in read["messages"][0]["content"] and not read.get("tools")
    assert "km" in name["messages"][-1]["content"]
    assert events[-1] == {"type": "title", "title": "Guincho de dezembro"}

    # And it can be corrected in words, as the model knows what waits
    world.will_say("Quantos km?")
    await say(office.admin, office, chat, "não foram 60 km")
    before = [one["content"] for one in world.asked[-1]["messages"][1:]]
    assert before[0] == "(1 arquivo enviado)"
    assert "espera a confirmação" in before[1] and '"km": "60"' in before[1]
    path = f"{office.url}/captures/{message['capture_id']}/settled"
    await office.admin.put(path, json={"position": 0, "how": "left"})
    world.will_say("Certo.")
    await say(office.admin, office, chat, "deixa")
    assert "descartado pela pessoa" in world.asked[-1]["messages"][2]["content"]


async def test_what_was_said_in_an_audio_stays(world, office):
    chat = str(uuid4())
    question = {"kind": "request", "description": "quanto ganhei este mês"}
    world.will_say({"heard": "Quanto ganhei este mês?", "records": [question]})
    world.will_say("Foram R$ 180,00.")
    world.will_say("Ganhos do mês")
    events = await say(office.admin, office, chat, "", files=[JPEG])
    assert done(events)["said"] == "Quanto ganhei este mês?"
    mine, answer = (await read(office.admin, office, chat))["messages"]
    assert (mine["text"], mine["files"]) == ("Quanto ganhei este mês?", 1)
    assert answer["text"] == "Foram R$ 180,00."

    # What is new and what is asked, in the same one
    world.will_say({"heard": "Fiz um guincho. Quem deve?", "records": [READ, question]})
    world.will_say("Ninguém.")
    message = done(await say(office.admin, office, chat, "", files=[JPEG]))["message"]
    assert (message["text"], len(message["drafts"])) == ("Ninguém.", 1)
    assert "continua uma conversa" in str(world.asked[-2]["messages"][-1])

    # What was read isn't lost when the rest fails
    world.will_say({"heard": "Fiz um guincho. Quem deve?", "records": [READ, question]})
    world.answers += [503, 503]
    message = done(await say(office.admin, office, chat, "", files=[JPEG]))["message"]
    assert [one["kind"] for one in message["drafts"]] == ["reply", "service"]


async def test_a_photo_without_records_goes_to_the_assistant(world, office):
    for unreadable in (False, True):
        for _ in range(1 + unreadable):
            world.will_say("???" if unreadable else {"records": []})
        world.will_say("É a foto de um carro.")
        world.will_say("Foto")
        events = await say(office.admin, office, str(uuid4()), "o que é?", files=[JPEG])
        assert done(events)["message"]["text"] == "É a foto de um carro."
        assert "image_url" in str(world.asked[-2]["messages"][-1])


async def test_nothing_to_say(world, office):
    empty = await say(office.admin, office, str(uuid4()), " ")
    assert empty.status_code == 422


async def test_it_knows_the_page_where_it_began(world, office):
    made = await office.service()
    chat, about = str(uuid4()), f"services/{made['id']}"
    where = {"about": about, "about_name": "Guincho · 13/12"}

    async def send(who, words, **more):
        path = f"{office.url}/chats/{more.pop('chat', chat)}/messages"
        return await who.post(path, data={"text": words, **more})

    given = {"service_id": made["id"], "status": "paid"}
    for _ in range(2):
        world.will_say("", calls=[("change_service", given)])
        world.will_say("Pronto.")
        world.will_say("Pagamento")
    assert (await send(office.admin, "já pagou", **where)).status_code == 200
    said = world.asked[0]["messages"][-1]["content"]
    assert "registro aberto" in said and "O pedido: já pagou" in said
    kept = await read(office.admin, office, chat)
    assert (kept["about"], kept["about_name"]) == (about, "Guincho · 13/12")
    # What the person wrote stays as it was
    assert kept["messages"][0]["text"] == "já pagou"

    # It stays there, whatever is open later, and the new draft takes the old place
    first = kept["messages"][1]["capture_id"]
    answer = await send(office.admin, "pagou mesmo", about="team", about_name="Equipe")
    [done] = [
        json.loads(line[6:])
        for line in answer.text.split("\n\n")
        if line.startswith('data: {"type": "done"')
    ]
    assert done["replaced"] == [{"capture_id": first, "position": 0}]
    kept = await read(office.admin, office, chat)
    assert (kept["about"], kept["messages"][1]["settled"]) == (about, {"0": "left"})
    [listed] = (await office.admin.get(f"{office.url}/chats")).json()["items"]
    assert (listed["about"], listed["about_name"]) == (about, "Guincho · 13/12")

    # Not about what this person can't see, nor what doesn't exist
    for who, page, status in (
        (office.staff, about, 404),
        (office.staff, "company", 403),
        (office.admin, f"expenses/{uuid4()}", 404),
        (office.admin, "x", 422),
    ):
        refused = await send(who, "oi", chat=str(uuid4()), about=page)
        assert refused.status_code == status, page

    # And it goes on when it was deleted
    await office.admin.delete(f"{office.url}/{about}")
    world.answers.clear()
    world.will_say("Ele foi excluído.")
    await say(office.admin, office, chat, "e agora?")
    assert "não existe mais" in world.asked[-1]["messages"][-1]["content"]


async def test_a_photo_in_a_list_and_in_one_of_them(world, office):
    made = await office.service()
    for about, is_read in (("services", True), (f"services/{made['id']}", False)):
        world.asked.clear()
        world.will_say({"records": [READ]} if is_read else "É a nota dele.")
        world.will_say("Nome")
        path = f"{office.url}/chats/{uuid4()}/messages"
        await office.admin.post(path, data={"about": about}, files=[JPEG])
        assert bool(world.asked[0].get("tools")) is not is_read


async def test_what_corrects_a_new_draft_takes_its_place(world, office):
    chat = str(uuid4())
    world.will_say("", calls=[("create_service", SERVICE), ("create_service", SERVICE)])
    world.will_say("Prontos.")
    world.will_say("Dois serviços")
    first = done(await say(office.admin, office, chat, "anota dois"))["message"]
    other = {**SERVICE, "replaces": 2}
    world.will_say("", calls=[("create_service", other)])
    world.will_say("Corrigido.")
    events = await say(office.admin, office, chat, "o segundo foi hoje")
    told = world.asked[-2]["messages"][2]["content"]
    assert "número 1, espera" in told and "número 2, espera" in told
    place = {"capture_id": first["capture_id"], "position": 1}
    assert done(events)["replaced"] == [place]
    # Another one, and a number that doesn't exist, replace nothing
    for given in (SERVICE, {**SERVICE, "replaces": 9}):
        world.will_say("", calls=[("create_service", given)])
        world.will_say("Pronto.")
        events = await say(office.admin, office, chat, "mais um")
        assert done(events)["replaced"] == []


async def test_what_is_being_filled_in(world, office):
    now = {"kind": "expense", "fields": {"supplier": "Posto Sul", "amount": "0"}}
    now = json.dumps({**now, "by_hand": True})
    record = {"kind": "expense", "date": "2026-12-20", "category": "fuel"}
    record |= {"supplier": "Posto Sul", "written_total": 850}
    chat = str(uuid4())
    path = f"{office.url}/chats/{chat}/messages"
    world.will_say({"records": [record]})
    world.will_say("Diesel")
    given = {"text": "850 de diesel", "about": "new/expense", "draft": now}
    answer = await office.admin.post(path, data=given)
    assert answer.status_code == 200
    assert "Posto Sul" in str(world.asked[0]["messages"][-1])
    [draft] = (await read(office.admin, office, chat))["messages"][1]["drafts"]
    assert draft["fields"]["amount"] == "850.00"
    # A question there is only a question
    world.will_say({"records": []})
    world.will_say("Foram R$ 0,00.")
    answer = await office.admin.post(path, data={"text": "e novembro?", "draft": now})
    kept = await read(office.admin, office, chat)
    assert kept["messages"][-1]["text"] == "Foram R$ 0,00."
    wrong = await office.admin.post(path, data={"text": "x", "draft": "{"})
    assert wrong.status_code == 422
