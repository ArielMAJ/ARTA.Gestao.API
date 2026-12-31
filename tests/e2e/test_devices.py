"""Where the account is open, which ARTA.SSO keeps."""

import httpx
import pytest

LOGIN = {
    "id": "a" * 32,
    "device": "Safari, iPhone",
    "location": "Recife, PE",
    "started_at": 1_798_000_000,
    "used_at": 1_798_000_100,
    "is_this": True,
}
ONE = f"/auth/logins/{LOGIN['id']}"
WAYS = [("GET", "/auth/logins"), ("DELETE", ONE), ("POST", "/auth/logins/end")]


@pytest.fixture
def sso(world):
    world.turn_on("devices")
    world.sso["/auth/logins"] = httpx.Response(200, json=[LOGIN])
    world.sso[ONE] = world.sso["/auth/logins/end"] = httpx.Response(204)
    return world


async def test_the_list_and_ending_them(office, sso):
    assert (await office.staff.get("/auth/logins")).json() == [LOGIN]
    ended = await office.staff.delete(ONE)
    assert ended.status_code == 204
    for given in ({}, {"this_too": True}):
        answer = await office.staff.post("/auth/logins/end", json=given)
        assert answer.status_code == 204
    sent = [(path, body) for path, body, _ in sso.sent_to_sso]
    assert sent == [
        ("/auth/logins", {}),
        (ONE, {}),
        ("/auth/logins/end", {"this_too": False}),
        ("/auth/logins/end", {"this_too": True}),
    ]
    # Each person only with their own login
    mine = office.staff.headers["Authorization"].removeprefix("Bearer ")
    assert {token for *_, token in sso.sent_to_sso} == {mine}


async def test_only_with_a_login_and_when_it_is_on(office, sso, client_of):
    for method, path in WAYS:
        body = {"json": {}} if method == "POST" else {}
        nobody = await client_of(None).request(method, path, **body)
        assert nobody.status_code == 401
    sso.turn_off("devices")
    for method, path in WAYS:
        body = {"json": {}} if method == "POST" else {}
        off = await office.staff.request(method, path, **body)
        assert off.json()["error"]["code"] == "FEATURE_OFF"
    assert not sso.sent_to_sso


async def test_what_is_not_an_id_goes_nowhere(office, sso):
    for wrong in ("end", "..%2Fuser", "A" * 32, "a" * 33):
        answer = await office.staff.delete(f"/auth/logins/{wrong}")
        assert answer.status_code in (404, 405, 422)
    assert not sso.sent_to_sso


async def test_who_looks_as_the_person_cant(office, sso):
    problem = {"detail": [{"type": "visit", "msg": "x"}]}
    sso.sso["/auth/logins"] = httpx.Response(403, json=problem)
    answer = await office.staff.get("/auth/logins")
    assert answer.status_code == 403
    assert answer.json()["error"]["code"] == "ONLY_THE_USER"


async def test_the_login_says_which_device_it_is(client_of, world, monkeypatch):
    seen = {}
    token = {"access_token": "t", "expires_at": "2027-01-01T00:00:00Z"}

    def answer(request: httpx.Request) -> httpx.Response:
        seen[request.url.path] = request.headers.get("X-Person-Device")
        return httpx.Response(200, json=token)

    monkeypatch.setattr(world, "_sso", answer)
    client = client_of(None)
    body = {"email": "ana@example.com", "password": "Secret#123"}
    headers = {"User-Agent": "Chrome Android"}
    answer_of_api = await client.post("/auth/login", json=body, headers=headers)
    assert answer_of_api.is_success
    assert seen == {"/auth/token": "Chrome%20Android"}
