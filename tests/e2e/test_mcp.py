import base64
import hashlib
import json
import secrets
from urllib.parse import parse_qs, urlsplit

import pytest

PROTOCOL = {
    "Accept": "application/json, text/event-stream",
    "MCP-Protocol-Version": "2025-11-25",
}
BACK = "http://127.0.0.1:9999/callback"


async def rpc(client, token, method, params=None):
    return await client.post(
        "/mcp",
        json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}},
        headers={**PROTOCOL, "Authorization": f"Bearer {token}"},
    )


async def call(client, token, tool, /, **arguments):
    answer = await rpc(
        client, token, "tools/call", {"name": tool, "arguments": arguments}
    )
    return answer.json()["result"]


def values(**fields):
    return [{"field": name, "value": str(value)} for name, value in fields.items()]


async def key_of(client, office, can_write=False):
    made = await client.post(
        f"{office.url}/connections", json={"name": "Teste", "can_write": can_write}
    )
    return made.json()["key"]


@pytest.fixture(autouse=True)
def turned_on(world):
    world.turn_on("mcp")


@pytest.fixture
def nobody(client_of):
    return client_of(None)


async def test_says_where_to_log_in(nobody):
    closed = await nobody.post("/mcp", json={}, headers=PROTOCOL)
    assert closed.status_code == 401
    assert "resource_metadata=" in closed.headers["www-authenticate"]
    about = await nobody.get("/.well-known/oauth-protected-resource/mcp")
    assert about.json()["resource"] == "http://localhost:3000/mcp"
    login = (await nobody.get("/.well-known/oauth-authorization-server")).json()
    assert login["code_challenge_methods_supported"] == ["S256"]


async def register(nobody, address=BACK):
    return await nobody.post(
        "/register", json={"client_name": "Claude", "redirect_uris": [address]}
    )


async def ask_to_connect(nobody, client_id, verifier, address=BACK):
    challenge = hashlib.sha256(verifier.encode()).digest()
    return await nobody.get(
        "/authorize",
        params={
            "response_type": "code",
            "client_id": client_id,
            "redirect_uri": address,
            "code_challenge": base64.urlsafe_b64encode(challenge).decode().rstrip("="),
            "code_challenge_method": "S256",
            "state": "abc",
            "scope": "gestao:read gestao:write",
            "resource": "http://localhost:3000/mcp",
        },
    )


async def test_whole_login_of_an_app(office, nobody):
    app = (await register(nobody)).json()
    verifier = secrets.token_urlsafe(48)
    asked = await ask_to_connect(nobody, app["client_id"], verifier)
    page = asked.headers["location"]
    assert page.startswith("http://localhost:5173/connect#request=")
    request = page.split("request=")[1]

    # Someone has to be logged in to see it, and to say yes
    assert (await nobody.post("/connect", json={"request": request})).status_code == 401
    about = (await office.staff.post("/connect", json={"request": request})).json()
    assert about == {"name": "Claude", "goes_to": "127.0.0.1:9999", "can_write": True}
    yes = {"request": request, "can_write": False}
    path = f"{office.url}/connect"
    address = (await office.staff.post(path, json=yes)).json()["redirect"]
    assert (await office.staff.post(path, json=yes)).status_code == 404
    back = parse_qs(urlsplit(address).query)
    assert back["state"] == ["abc"]

    exchange = {
        "grant_type": "authorization_code",
        "client_id": app["client_id"],
        "client_secret": app.get("client_secret", ""),
        "code": back["code"][0],
        "redirect_uri": BACK,
        "code_verifier": "x" * 60,
    }
    stolen = await nobody.post("/token", data=exchange)
    assert stolen.status_code == 400
    exchange["code_verifier"] = verifier
    tokens = (await nobody.post("/token", data=exchange)).json()
    assert tokens["scope"] == "gestao:read"
    assert (await nobody.post("/token", data=exchange)).status_code == 400

    tools = await rpc(nobody, tokens["access_token"], "tools/list")
    names = {tool["name"] for tool in tools.json()["result"]["tools"]}
    assert {"search_services", "create_service", "quote_service"} <= names

    # They said that it can only read
    refused = await call(
        nobody,
        tokens["access_token"],
        "create_service",
        form="Guincho",
        date="2026-12-13",
    )
    assert refused["isError"]

    refresh = {
        "grant_type": "refresh_token",
        "client_id": app["client_id"],
        "client_secret": app.get("client_secret", ""),
        "refresh_token": tokens["refresh_token"],
    }
    again = await nobody.post("/token", data=refresh)
    assert again.status_code == 200
    assert (await nobody.post("/token", data=refresh)).status_code == 400
    old = await rpc(nobody, tokens["access_token"], "tools/list")
    assert old.status_code == 401


@pytest.mark.parametrize(
    "address", ["javascript:alert(1)", "http://evil.com/x", "data:text/html,x"]
)
async def test_addresses_that_are_not_safe(nobody, address):
    assert (await register(nobody, address)).status_code == 400


async def test_code_only_goes_to_the_registered_address(nobody):
    app = (await register(nobody)).json()
    asked = await ask_to_connect(
        nobody, app["client_id"], "v" * 50, "https://evil.com/callback"
    )
    assert asked.status_code == 400


async def test_a_login_of_the_app_is_not_a_token_of_mcp(office, nobody):
    token = f"token-{office.people['admin']['id']}"
    assert (await rpc(nobody, token, "tools/list")).status_code == 401


async def test_tools_see_what_the_person_sees(make_office, nobody):
    office, other = await make_office(), await make_office()
    await office.service(protocol="of the owner")
    await other.service(protocol="of another company")
    key = await key_of(office.staff, office, can_write=True)
    found = await call(nobody, key, "search_services")
    assert found["structuredContent"]["count"] == 0

    new = {
        "form": "guincho",
        "date": "2026-12-13",
        "values": values(km=60, exit_fee=180, km_rate=3.4, protocol="A1"),
        "extras": [{"name": "Patins", "amount": 250}],
    }
    shown = await call(nobody, key, "create_service", **new)
    assert shown["structuredContent"]["total"] == "498.00"
    assert shown["structuredContent"]["saved"] is False
    created = await call(nobody, key, "create_service", **new, confirmed=True)
    saved = created["structuredContent"]
    assert saved["total"] == "498.00"
    assert saved["source"] == "mcp"
    assert saved["created_by"] == office.people["staff"]["id"]

    everything = await key_of(office.admin, office)
    found = await call(nobody, everything, "search_services")
    assert found["structuredContent"]["count"] == 2
    assert "next" not in found["structuredContent"]


async def test_prices_with_the_agreed_rates(office, nobody):
    rates = {office.forms["Guincho"]: {"exit_fee": "200.00", "km_rate": "3.50"}}
    await office.admin.post(
        f"{office.url}/partners", json={"name": "Seguradora", "rates": rates}
    )
    key = await key_of(office.admin, office)
    trip = {"form": "Guincho", "values": values(km=340)}
    quote = await call(nobody, key, "quote_service", **trip, partner="seguradora")
    assert quote["structuredContent"]["total"] == "1250.00"
    unknown = await call(nobody, key, "quote_service", **trip, partner="nobody")
    assert unknown["isError"]
    assert "Seguradora" in unknown["content"][0]["text"]


async def test_connection_ends_with_the_access(world, office, nobody):
    key = await key_of(office.staff, office)
    assert (await rpc(nobody, key, "tools/list")).status_code == 200
    # Turned off by an admin
    world.turn_off("mcp")
    assert (await call(nobody, key, "list_partners"))["isError"]
    # Out of the company
    staff = office.people["staff"]["id"]
    await office.admin.delete(f"{office.url}/team/{staff}")
    assert (await rpc(nobody, key, "tools/list")).status_code == 401


async def test_only_who_made_it_can_end_it(office, nobody):
    key = await key_of(office.admin, office)
    path = f"{office.url}/connections"
    [one] = (await office.admin.get(path)).json()["connections"]
    assert (await office.staff.get(path)).json()["connections"] == []
    assert (await office.staff.delete(f"{path}/{one['id']}")).status_code == 404
    assert (await office.admin.delete(f"{path}/{one['id']}")).status_code == 204
    assert (await rpc(nobody, key, "tools/list")).status_code == 401


async def test_says_how_the_company_works(office, nobody):
    key = await key_of(office.admin, office)
    about = (await call(nobody, key, "describe_company"))["structuredContent"]
    assert "ME é o número da autorização" in about["about"]
    assert [form["name"] for form in about["forms"]][0] == "Guincho"
    prompt = await rpc(nobody, key, "prompts/get", {"name": "ler_anotacoes"})
    assert "quote_service" in json.dumps(prompt.json())
