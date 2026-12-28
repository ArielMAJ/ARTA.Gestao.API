"""Asking the team for help. ARTA.Support is played by the fake here."""

import json
from uuid import uuid4

import httpx
import pytest

from src.config.env import Config
from src.services import arta, plans
from src.services.support import browser_name, device_name
from tests.e2e.test_chats import read, say
from tests.e2e.test_mcp import call, key_of
from tests.e2e.test_plans import FREE, billing  # noqa: F401
from tests.unit.test_sound import wav

IPHONE = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 26_2 like Mac OS X) AppleWebKit/605.1.15 "
    "(KHTML, like Gecko) CriOS/152.0.7 Mobile/15E148 Safari/604.1"
)
JPEG = b"\xff\xd8\xff" + b"0" * 60
NOW = "2026-12-27T20:00:00Z"
DEVICE = {
    "page": "/services/new",
    "version": "0.40.0",
    "is_installed": True,
    "errors": ["TypeError: x"],
    "requests": [
        {"at": NOW, "method": "POST", "path": "/services", "status": 500, "ms": 812}
    ],
}
BROKEN = {"title": "Serviço não salva", "description": "Fica carregando."}


class FakeSupport:
    def __init__(self) -> None:
        self.asked: list[tuple[str, str, dict]] = []
        self.status = 200

    @property
    def opened(self) -> dict:
        [body] = [b for m, p, b in self.asked if m == "PUT" and "messages" not in p]
        return body

    def answer(self, request: httpx.Request) -> httpx.Response:
        path, is_json = (
            request.url.path,
            "json" in request.headers.get("content-type", ""),
        )
        body = json.loads(request.content) if is_json else dict(request.url.params)
        assert request.headers["api-key"] == "s"
        self.asked.append((request.method, path, body))
        if self.status != 200:
            return httpx.Response(self.status, json={})
        if path == "/files":
            return httpx.Response(201, json=[{"id": str(uuid4()), "kind": "audio"}])
        if path.endswith("/close"):
            return httpx.Response(204)
        one = {
            **{"id": str(uuid4()), "title": "x", "status": "open", "created_at": NOW},
            **{"working_at": None, "solved_at": None, "updated_at": NOW},
            **{"has_news": False, "is_closed": False, "answer": ""},
        }
        if path == "/tickets":
            return httpx.Response(200, json=[one])
        return httpx.Response(200, json={**one, "messages": []})


def put_behind(fake: FakeSupport, monkeypatch) -> None:
    """The other services go on answering as before."""
    others = arta._client._transport

    async def answer(request: httpx.Request) -> httpx.Response:
        if request.url.host == "support":
            return fake.answer(request)
        return await others.handle_async_request(request)

    client = httpx.AsyncClient(transport=httpx.MockTransport(answer))
    monkeypatch.setattr(arta, "_client", client)


@pytest.fixture(autouse=True)
def support(world, monkeypatch):
    fake = FakeSupport()
    put_behind(fake, monkeypatch)
    monkeypatch.setattr(Config, "SUPPORT_API_URL", "http://support")
    monkeypatch.setattr(Config, "SUPPORT_API_KEY", "s")
    world.turn_on("support")
    return fake


async def send(client, office, *files, **data):
    return await client.put(
        f"{office.url}/support/tickets/{uuid4()}",
        data=data,
        files=[("files", ("a", one)) for one in files] or None,
        headers={"user-agent": IPHONE},
    )


async def test_goes_with_what_helps_to_find_the_problem(world, office, support):
    sent = await send(office.staff, office, text="Não salva", device=json.dumps(DEVICE))
    assert sent.status_code == 200, sent.text
    body = support.opened
    keila = office.people["staff"]
    assert (body["owner"], body["person"]) == (office.id, str(keila["id"]))
    assert (body["title"], body["text"]) == ("Não salva", "Não salva")
    assert (body["name"], body["email"]) == (keila["name"], keila["email"])
    rows = dict(body["rows"])
    assert rows["Aparelho"] == "iPhone, iOS 26.2"
    assert rows["Navegador"] == "Chrome 152"
    assert (rows["Página"], rows["Empresa"]) == ("/services/new", "Guincho Teste")
    assert (rows["Nível de acesso"], rows["Enviado por"]) == ("Equipe", "Formulário")
    assert rows["IP"] and rows["Versão da API"] == Config.VERSION
    logs = {one["title"]: one["text"] for one in body["logs"]}
    assert "POST /services 500 812ms" in logs["Requisições"]
    assert logs["Erros do navegador"] == "TypeError: x"
    assert not world.asked


@pytest.mark.parametrize("device", ["{", '{"other": 1}', '{"errors": [1]}'])
async def test_what_the_app_knows_never_stops_anyone(office, support, device):
    assert (
        await send(office.admin, office, text="x", device=device)
    ).status_code == 200
    assert support.opened["logs"] == []


async def test_an_audio_becomes_a_title_and_a_text(world, office, support):
    world.turn_on("ai-assistant")
    world.will_say({"heard": "O relatório sai em branco.", "title": "Relatório vazio"})
    assert (await send(office.admin, office, wav(2))).status_code == 200
    body = support.opened
    assert (body["title"], body["text"]) == (
        "Relatório vazio",
        "O relatório sai em branco.",
    )
    assert len(body["files"]) == 1


@pytest.mark.parametrize("answer", [500, {"title": 3}, "nada"])
async def test_without_the_ai_it_goes_anyway(world, office, support, answer):
    world.turn_on("ai-assistant")
    if answer == 500:
        world.answers += [500] * 6
    else:
        world.will_say(answer)
    long = "O relatório de novembro baixa em branco. " * 5
    assert (await send(office.admin, office, text=long)).status_code == 200
    assert support.opened["title"] and support.opened["text"] == long.strip()


async def test_only_in_the_paid_plans(
    office,
    support,
    billing,  # noqa: F811
    monkeypatch,
):
    put_behind(support, monkeypatch)
    await billing.allow(support_days=2)
    url = f"{office.url}/support"
    found = (await office.admin.get(url)).json()
    assert (found["is_allowed"], found["days"], len(found["tickets"])) == (True, 2, 1)
    billing.plan["limits"] = dict(FREE)
    await billing.allow()
    found = (await office.admin.get(url)).json()
    # What was opened before is still there, and can go on
    assert (found["is_allowed"], found["days"], len(found["tickets"])) == (
        False,
        None,
        1,
    )
    refused = await send(office.admin, office, text="x")
    assert refused.json()["error"]["code"] == "SUPPORT_NEEDS_PLAN"
    path = f"{url}/tickets/{uuid4()}/replies/{uuid4()}"
    assert (await office.admin.put(path, data={"text": "oi"})).status_code == 200
    plans._known.clear()


async def test_off_nobody_has_it(world, office):
    world.turn_off("support")
    assert (await office.admin.get(f"{office.url}/support")).status_code == 403
    refused = await send(office.admin, office, text="x")
    assert refused.json()["error"]["code"] == "FEATURE_OFF"


async def test_going_on_with_one(office, support):
    path = f"{office.url}/support/tickets/{uuid4()}"
    assert (await office.admin.get(path)).status_code == 200
    said = await office.admin.put(
        f"{path}/replies/{uuid4()}",
        data={"text": "Veja"},
        files=[("files", ("a", JPEG))],
    )
    assert said.status_code == 200
    assert (await office.admin.post(f"{path}/reopen")).status_code == 200
    assert (await office.admin.post(f"{path}/close")).status_code == 204
    owner = {"owner": office.id, "person": str(office.people["admin"]["id"])}
    for _, where, body in support.asked:
        if where != "/files":
            assert owner.items() <= body.items()
    empty = await office.admin.put(f"{path}/replies/{uuid4()}", data={})
    assert empty.status_code == 422


@pytest.mark.parametrize(
    ("answer", "status", "code"),
    [
        (404, 404, "NOT_FOUND"),
        (409, 409, "SUPPORT_CLOSED"),
        (429, 429, "SUPPORT_LIMIT"),
        (500, 503, "SUPPORT_UNAVAILABLE"),
    ],
)
async def test_what_the_service_refuses(office, support, answer, status, code):
    support.status = answer
    refused = await send(office.admin, office, text="x")
    assert (refused.status_code, refused.json()["error"]["code"]) == (status, code)


async def test_a_stranger_sees_nothing(office, make_office, support):
    other = await make_office()
    assert (await other.admin.get(f"{office.url}/support")).status_code == 404
    assert (await send(other.admin, office, text="x")).status_code == 404
    assert not support.asked


async def test_the_assistant_only_prepares_it(world, office, support):
    world.turn_on("ai-assistant")
    chat = str(uuid4())
    world.will_say({"records": [{"kind": "request", "description": "Não salva"}]})
    world.will_say("Preparei.", calls=[("open_ticket", BROKEN)])
    world.will_say("Confira o chamado.")
    world.will_say("Falha ao salvar")
    sound = [("files", ("a.wav", wav(2)))]
    await say(office.admin, office, chat, "", files=sound)
    answer = (await read(office.admin, office, chat))["messages"][-1]
    [draft] = answer["drafts"]
    assert draft["kind"] == "ticket"
    assert draft["fields"]["title"] == BROKEN["title"]
    assert draft["fields"]["kinds"] == ["audio"]
    # Only the audio left, and it waits
    assert [path for _, path, _ in support.asked] == ["/files"]

    ids = draft["fields"]["file_ids"]
    sent = await office.admin.put(
        f"{office.url}/support/tickets/{uuid4()}",
        data={"title": "Corrigido", "text": "Outro", "file_ids": ids},
    )
    assert sent.status_code == 200
    assert (support.opened["title"], support.opened["files"]) == ("Corrigido", ids)
    assert dict(support.opened["rows"])["Enviado por"] == "Assistente do app"
    ended = {"position": 0, "how": "saved"}
    ended["draft"] = {"kind": "ticket", "fields": {"title": "Corrigido"}}
    path = f"{office.url}/drafts/{answer['capture_id']}/settled"
    assert (await office.admin.put(path, json=ended)).status_code == 204


@pytest.mark.parametrize("is_on", [True, False])
async def test_the_assistant_knows_when_there_is_support(world, office, is_on):
    world.turn_on("ai-assistant")
    if not is_on:
        world.turn_off("support")
    world.will_say("Oi")
    world.will_say("Oi")
    await say(office.admin, office, str(uuid4()), "oi")
    tools = {one["function"]["name"] for one in world.asked[0]["tools"]}
    assert ({"open_ticket", "list_tickets"} <= tools) is is_on


async def test_another_assistant_asks_before(world, office, support, client_of):
    world.turn_on("mcp")
    key = await key_of(office.staff, office, can_write=True)
    nobody = client_of(None)
    shown = await call(nobody, key, "open_ticket", **BROKEN)
    assert shown["structuredContent"]["saved"] is False and not support.asked
    made = await call(nobody, key, "open_ticket", **BROKEN, confirmed=True)
    assert made["structuredContent"]["saved"] is True
    assert dict(support.opened["rows"])["Enviado por"] == "Outro assistente (MCP)"
    found = await call(nobody, key, "list_tickets")
    [one] = found["structuredContent"]["result"]
    assert one["status"] == "open" and "/support/" in one["link"]


@pytest.mark.parametrize(
    ("agent", "device", "browser"),
    [
        (IPHONE, "iPhone, iOS 26.2", "Chrome 152"),
        (
            "Mozilla/5.0 (Linux; Android 16; SM-S938B) AppleWebKit/537.36 (KHTML, like Gecko) SamsungBrowser/29.0 Chrome/136.0 Mobile Safari/537.36",
            "Android SM-S938B",
            "Samsung Internet 29",
        ),
        (
            "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/26.1 Safari/605.1.15",
            "Mac",
            "Safari 26",
        ),
        ("curl/8", "", ""),
    ],
)
def test_the_names_of_devices(agent, device, browser):
    assert (device_name(agent), browser_name(agent)) == (device, browser)
