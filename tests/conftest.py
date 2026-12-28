"""Tests need Postgres and use its `gestao_test` database: `make test-database check`.
The ARTA services are played by the fakes here, which answer what the real ones do."""

import hashlib
import json
import os
from collections.abc import Callable
from itertools import count

os.environ |= {
    "ENVIRONMENT": "TEST",
    "POSTGRES_DATABASE": os.getenv("POSTGRES_TEST_DATABASE", "gestao_test"),
    "DATABASE_ENABLE_CONNECTION_POOLING": "true",
    "DATABASE_URL": "",
    "REDIS_URL": "",
    "ARTA_SSO_URL": "http://sso",
    "ARTA_FLAGS_URL": "http://flags",
    "ARTA_SSO_API_KEY": "k",
    "ARTA_FLAGS_API_KEY": "k",
    "NOTIFICATIONS_URL": "http://notifications",
    "NOTIFICATIONS_API_KEY": "k",
    "AI_GATEWAY_URL": "http://gateway",
    "AI_GATEWAY_API_KEY": "k",
    "PUBLIC_URL": "http://localhost:3000",
    "APP_URL": "http://localhost:5173",
}

import httpx
import pytest
from sqlalchemy import text

from src.ai import models
from src.ai.prompts import TITLE
from src.app import get_app
from src.config.env import Config
from src.database.engine import engine
from src.services import access, arta, arta_login, features
from src.utils import rate_limits

ids = count(100)


def in_pieces(reply: dict) -> bytes:
    """The same answer, as the gateway writes it little by little."""
    message = reply["choices"][0]["message"]
    text = message["content"]
    deltas: list[dict] = [{"content": text[i : i + 5]} for i in range(0, len(text), 5)]
    for index, call in enumerate(message.get("tool_calls", ())):
        name, given = call["function"]["name"], call["function"]["arguments"]
        begins = {"index": index, "id": call["id"], "function": {"name": name}}
        if thought := call.get("extra_content"):
            begins["extra_content"] = thought
        deltas.append({"tool_calls": [begins]})
        for part in (given[:4], given[4:]):
            deltas.append(
                {"tool_calls": [{"index": index, "function": {"arguments": part}}]}
            )
    pieces = [{"choices": [{"delta": delta}]} for delta in deltas]
    reason = reply["choices"][0].get("finish_reason", "stop")
    pieces.append({"choices": [{"delta": {}, "finish_reason": reason}]})
    pieces.append({"model": reply["model"], "choices": [], "usage": reply["usage"]})
    lines = [f"data: {json.dumps(piece)}\n\n" for piece in pieces]
    return "".join([*lines, "data: [DONE]\n\n"]).encode()


class World:
    """The other services, and what was asked of them."""

    def __init__(self) -> None:
        self.on: set[str] = set()
        self.forms: dict[str, str] = {}
        self.people: dict[str, dict] = {}
        self.emails: list[dict] = []
        self.answers: list[dict | int] = []
        self.asked: list[dict] = []
        self.pieces = b""
        """What it writes when it stops in the middle: the answer 200"""
        self.sso: dict[str, httpx.Response] = {}
        """What ARTA.SSO answers in other addresses"""
        self.sent_to_sso: list[tuple[str, dict, str]] = []

    def turn_on(self, key: str) -> None:
        self.on.add(key)
        features._answers.clear()

    def turn_off(self, key: str) -> None:
        self.on.discard(key)
        features._answers.clear()

    def add(self, name: str = "Ana Souza", *, id: int = 0, confirmed: bool = True):
        person_id = id or next(ids)
        person = {
            "id": person_id,
            "name": name,
            "email": f"p{person_id}@example.com",
            "is_email_confirmed": confirmed,
        }
        self.people[f"token-{person_id}"] = person
        return person

    def answer(self, request: httpx.Request) -> httpx.Response:
        match request.url.host:
            case "sso":
                return self._sso(request)
            case "flags":
                return self._flags(request)
            case "notifications":
                self.emails.append(json.loads(request.content))
                return httpx.Response(200, json={"status": "sent"})
            case "gateway":
                body = json.loads(request.content)
                if not self.answers and body["messages"][0]["content"] == TITLE:
                    # The name of a conversation, for who isn't testing it
                    return httpx.Response(503)
                self.asked.append(body)
                reply = self.answers.pop(0)
                if reply == 200:
                    return httpx.Response(200, content=self.pieces)
                if isinstance(reply, int):
                    return httpx.Response(reply)
                if self.asked[-1].get("stream"):
                    return httpx.Response(200, content=in_pieces(reply))
                return httpx.Response(200, json=reply)
        raise AssertionError(request.url)

    def _sso(self, request: httpx.Request) -> httpx.Response:
        token = request.headers.get("authorization", "").removeprefix("Bearer ")
        if request.url.path == "/user/languages":
            return httpx.Response(200, json={"languages": {}})
        if found := self.sso.get(request.url.path):
            # The login is a form, and not JSON
            is_json = request.headers.get("content-type") == "application/json"
            body = json.loads(request.content) if is_json else {}
            self.sent_to_sso.append((request.url.path, body, token))
            return found
        person = self.people.get(token)
        if not person:
            problem = [{"type": "replaced" if token == "old" else "x", "msg": "x"}]
            return httpx.Response(401, json={"detail": problem})
        return httpx.Response(200, json=person)

    def _flags(self, request: httpx.Request) -> httpx.Response:
        if request.method == "PUT":
            key = request.url.path.split("/")[-1]
            body = json.loads(request.content)
            (self.on.add if body["enabled"] else self.on.discard)(key)
            return httpx.Response(
                200, json={**body, "key": key, "changed_at": "2026-12-25T10:00:00Z"}
            )
        if request.method == "GET":
            return httpx.Response(200, json=[])
        flags = [{"key": k, "value": True, "reason": "STATIC"} for k in self.on]
        return httpx.Response(200, json={"flags": flags})

    def will_say(self, content: dict | str, calls: list[tuple[str, dict]] = ()) -> None:
        """What the model answers next."""
        message: dict = {
            "content": content if isinstance(content, str) else json.dumps(content)
        }
        if calls:
            message["tool_calls"] = [
                {
                    "id": f"c{index}",
                    "function": {"name": name, "arguments": json.dumps(arguments)},
                }
                for index, (name, arguments) in enumerate(calls)
            ]
        self.answers.append(
            {
                "model": "google/test",
                "choices": [{"message": message}],
                "usage": {"prompt_tokens": 1000, "completion_tokens": 200},
            }
        )


@pytest.fixture
def world(monkeypatch) -> World:
    world = World()
    fake = httpx.AsyncClient(transport=httpx.MockTransport(world.answer))
    monkeypatch.setattr(arta, "_client", fake)
    gateway = models.Gateway()
    gateway._client = fake
    monkeypatch.setattr(models, "_provider", gateway)
    for memory in (features._answers, rate_limits._memory, access._seen):
        memory.clear()
    arta_login.forget_methods()
    return world


@pytest.fixture(scope="session")
def app():
    return get_app()


@pytest.fixture(autouse=True, scope="session")
async def clean_database():
    async with engine.begin() as db:
        await db.execute(
            text("TRUNCATE people, companies, platform_limits, oauth_clients CASCADE")
        )
    yield
    await engine.dispose()


Client = httpx.AsyncClient


@pytest.fixture
async def client_of(app, world) -> Callable[[dict | None], Client]:
    def make(person: dict | None) -> Client:
        headers = {"Authorization": f"Bearer token-{person['id']}"} if person else {}
        return Client(
            transport=httpx.ASGITransport(app, raise_app_exceptions=False),
            base_url="http://test",
            headers=headers,
        )

    return make


BACKOFFICE_KEY = "a-key-of-the-backoffice"


@pytest.fixture
def backoffice(client_of, monkeypatch) -> Client:
    """ARTA.Backoffice.API, which has a key and no login."""
    digest = hashlib.sha256(BACKOFFICE_KEY.encode()).hexdigest()
    monkeypatch.setattr(Config, "ADMIN_KEYS_SHA256", ["0" * 64, digest])
    client = client_of(None)
    client.headers.update({"API-KEY": BACKOFFICE_KEY, "X-BY": "arta:7"})
    return client


class Office:
    """A company, with one person of each role."""

    def __init__(self, company_id: str, admin, manager, staff, people) -> None:
        self.id = company_id
        self.url = f"/companies/{company_id}"
        self.admin: Client = admin
        self.manager: Client = manager
        self.staff: Client = staff
        self.forms: dict[str, str] = {}
        self.people: dict[str, dict] = people

    def body(self, **fields) -> dict:
        return {
            "form_id": self.forms["Guincho"],
            "date": "2026-12-13",
            "values": {"protocol": "A1", "exit_fee": 180},
            **fields,
        }

    async def service(self, who: Client | None = None, **fields) -> dict:
        """The names of the form go in its values, and the others in the service."""
        own = {
            k: fields.pop(k) for k in ("status", "partner_id", "extras") if k in fields
        }
        values = {"km": 60, "exit_fee": 180, "km_rate": 3.4, "protocol": "A1"}
        values |= fields
        response = await (who or self.admin).post(
            f"{self.url}/services", json=self.body(values=values, **own)
        )
        assert response.status_code == 201, response.text
        return response.json()


@pytest.fixture
def make_office(world, client_of):
    async def make() -> Office:
        people = {
            "admin": world.add("Dora Dona"),
            "manager": world.add("Gil Gerente"),
            "staff": world.add("Keila Ajuda"),
        }
        admin, manager, staff = (client_of(person) for person in people.values())
        response = await admin.post("/companies", json={"name": "Guincho Teste"})
        assert response.status_code == 201, response.text
        office = Office(response.json()["id"], admin, manager, staff, people)
        forms = (await admin.get(f"{office.url}/forms")).json()
        office.forms = {form["name"]: form["id"] for form in forms}
        for role, client in (("manager", manager), ("staff", staff)):
            invited = await admin.post(
                f"{office.url}/invitations",
                json={"email": people[role]["email"], "role": role},
            )
            token = invited.json()["link"].split("#token=")[1]
            accepted = await client.post("/invitations/accept", json={"token": token})
            assert accepted.status_code == 200, accepted.text
        return office

    return make


@pytest.fixture
async def office(make_office) -> Office:
    return await make_office()
