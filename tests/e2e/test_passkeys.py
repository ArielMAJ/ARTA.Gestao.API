"""Face ID and the others, which ARTA.SSO checks, and confirming who is there."""

import httpx
import pytest

SIGNED = {"id": "abc", "rawId": "abc", "type": "public-key", "response": {"x": "y"}}
ASKED = {"challenge": "c", "rpId": "gestao.test"}
LOGIN = {"access_token": "token-new", "expires_at": "2027-01-01T00:00:00Z"}
ONE = {
    "id": 7,
    "device": "Safari, iPhone",
    "is_synced": True,
    "created_at": "2026-12-31T10:00:00Z",
    "used_at": None,
}
PUBLIC = [
    ("POST", "/auth/passkeys/login/options", None),
    ("POST", "/auth/passkeys/login", {"passkey": SIGNED}),
]
INSIDE = [
    ("GET", "/auth/passkeys", None),
    ("POST", "/auth/passkeys/options", None),
    ("POST", "/auth/passkeys", {"passkey": SIGNED}),
    ("DELETE", "/auth/passkeys/7", None),
    ("GET", "/auth/confirmation", None),
    ("POST", "/auth/confirmation/options", None),
    ("POST", "/auth/confirmation/code", None),
    ("POST", "/auth/confirmation", {"password": "Secret#123"}),
    ("POST", "/auth/password", {"password": "Another#123"}),
]


def ok(json: object) -> httpx.Response:
    return httpx.Response(200, json=json)


def refused(status: int, type: str | None = None) -> httpx.Response:
    problem = {"type": type, "msg": "x"} if type else {"msg": "x"}
    return httpx.Response(status, json={"detail": [problem]})


async def ask(client, method, path, body):
    more = {"json": body} if body else {}
    return await client.request(method, path, **more)


def code_of(answer: httpx.Response) -> str:
    return answer.json()["error"]["code"]


@pytest.fixture
def on(world):
    world.turn_on("passkeys")
    world.turn_on("emails")
    return world


async def test_logging_in(on, client_of):
    nobody = client_of(None)
    on.sso["/auth/passkeys/login/options"] = ok(ASKED)
    assert (await nobody.post("/auth/passkeys/login/options")).json() == ASKED
    person = on.add()
    token = next(token for token, known in on.people.items() if known is person)
    on.sso["/auth/passkeys/login"] = ok({**LOGIN, "access_token": token})
    answer = await nobody.post("/auth/passkeys/login", json={"passkey": SIGNED})
    assert answer.json()["access_token"] == token
    # As the browser said it, without changing anything
    assert on.sent_to_sso[-1] == ("/auth/passkeys/login", SIGNED, "")


async def test_who_does_not_have_it_stays_out(on, client_of, monkeypatch):
    """Turned on for some people, and only after the face it is known who it is."""
    person = on.add()
    token = next(token for token, known in on.people.items() if known is person)
    on.sso["/auth/passkeys/login"] = ok({**LOGIN, "access_token": token})
    on.sso["/auth/logout"] = httpx.Response(204)
    real = on._flags

    def only_some(request: httpx.Request) -> httpx.Response:
        if person["email"].encode() in request.content:
            return ok({"flags": []})
        return real(request)

    monkeypatch.setattr(on, "_flags", only_some)
    answer = await client_of(None).post(
        "/auth/passkeys/login", json={"passkey": SIGNED}
    )
    assert (answer.status_code, code_of(answer)) == (403, "FEATURE_OFF")
    assert "token" not in answer.text
    # And the login that began ends
    assert on.sent_to_sso[-1] == ("/auth/logout", {}, token)


async def test_adding_seeing_and_removing(on, office):
    on.sso["/auth/passkeys/options"] = ok(ASKED)
    on.sso["/auth/passkeys"] = ok(ONE)
    on.sso["/auth/passkeys/7"] = httpx.Response(204)
    staff = office.staff
    assert (await staff.post("/auth/passkeys/options")).json() == ASKED
    added = await staff.post("/auth/passkeys", json={"passkey": SIGNED})
    assert (added.status_code, added.json()) == (201, ONE)
    on.sso["/auth/passkeys"] = ok([ONE])
    assert (await staff.get("/auth/passkeys")).json() == [ONE]
    removed = await staff.delete("/auth/passkeys/7")
    assert removed.status_code == 204
    mine = staff.headers["Authorization"].removeprefix("Bearer ")
    assert {token for *_, token in on.sent_to_sso} == {mine}


async def test_confirming(on, office):
    staff = office.staff
    every = ["passkey", "password", "email"]
    on.sso["/auth/confirmation"] = ok({"is_confirmed": False, "ways": every})
    found = (await staff.get("/auth/confirmation")).json()
    assert found == {"is_confirmed": False, "ways": every}
    on.turn_off("emails")
    found = (await staff.get("/auth/confirmation")).json()
    assert found["ways"] == ["passkey", "password"]
    assert code_of(await staff.post("/auth/confirmation/code")) == "EMAILS_UNAVAILABLE"
    on.turn_on("emails")
    on.sso["/auth/confirmation/code"] = httpx.Response(204)
    assert (await staff.post("/auth/confirmation/code")).status_code == 204
    on.sso["/auth/confirmation"] = httpx.Response(204)
    for proof in ({"passkey": SIGNED}, {"password": "a b"}, {"email_code": "123456"}):
        answer = await staff.post("/auth/confirmation", json=proof)
        assert answer.status_code == 204
        assert on.sent_to_sso[-1][1] == proof
    for wrong in ({}, {"password": "x", "email_code": "1"}, {"email_code": "abc"}):
        answer = await staff.post("/auth/confirmation", json=wrong)
        assert answer.status_code == 422


async def test_another_password(on, office):
    on.sso["/auth/password"] = ok(LOGIN)
    body = {"password": "Another#123"}
    answer = await office.staff.post("/auth/password", json=body)
    assert answer.json()["access_token"] == "token-new"
    problem = {"type": "value_error", "msg": "This password is too common."}
    on.sso["/auth/password"] = httpx.Response(422, json={"detail": [problem]})
    answer = await office.staff.post("/auth/password", json=body)
    assert code_of(answer) == "COMMON_PASSWORD"


@pytest.mark.parametrize(
    "path, body, answer, code",
    [
        ("/auth/passkeys/options", None, (403, "confirm"), "CONFIRM_FIRST"),
        ("/auth/passkeys/options", None, (409, "too_many"), "TOO_MANY_PASSKEYS"),
        ("/auth/passkeys", {"passkey": SIGNED}, (409, "connected"), "PASSKEY_KNOWN"),
        ("/auth/passkeys", {"passkey": SIGNED}, (400, "passkey"), "PASSKEY_REFUSED"),
        ("/auth/passkeys", {"passkey": {}}, (422, "missing"), "PASSKEY_REFUSED"),
        ("/auth/passkeys", {"passkey": SIGNED}, (403, "visit"), "ONLY_THE_USER"),
        ("/auth/passkeys", {"passkey": SIGNED}, (404, None), "SSO_UNAVAILABLE"),
        ("/auth/confirmation", {"password": "x"}, (403, None), "WRONG_PASSWORD"),
        ("/auth/confirmation", {"password": "x"}, (403, "visit"), "ONLY_THE_USER"),
        ("/auth/confirmation", {"email_code": "1"}, (403, "wrong_code"), "WRONG_CODE"),
        ("/auth/confirmation", {"email_code": "1"}, (400, "code_over"), "CODE_OVER"),
        (
            "/auth/password",
            {"password": "Other#123"},
            (403, "confirm"),
            "CONFIRM_FIRST",
        ),
    ],
)
async def test_what_goes_wrong(on, office, path, body, answer, code):
    on.sso[path] = refused(*answer)
    found = await ask(office.staff, "POST", path, body)
    assert code_of(found) == code
    # That would end the login of who only wrote something wrong
    assert found.status_code != 401


async def test_only_when_it_is_on(on, office, client_of):
    nobody = client_of(None)
    for method, path, body in INSIDE:
        assert (await ask(nobody, method, path, body)).status_code == 401
    # Also after someone used it
    on.turn_off("passkeys")
    for method, path, body in PUBLIC:
        assert code_of(await ask(nobody, method, path, body)) == "FEATURE_OFF"
    for method, path, body in INSIDE:
        assert code_of(await ask(office.staff, method, path, body)) == "FEATURE_OFF"
    assert not on.sent_to_sso


async def test_what_is_not_an_id_goes_nowhere(on, office):
    for wrong in ("0", "-1", "options%2F..", str(2**31), "x"):
        answer = await office.staff.delete(f"/auth/passkeys/{wrong}")
        assert answer.status_code in (404, 405, 422)
    assert not on.sent_to_sso


async def test_the_device_goes_with_it(on, office, monkeypatch):
    seen = {}

    def answer(request: httpx.Request) -> httpx.Response:
        seen[request.url.path] = request.headers.get("X-Person-Device")
        return ok(on.people[next(iter(on.people))] | ONE)

    monkeypatch.setattr(on, "_sso", answer)
    headers = {"User-Agent": "Safari iPhone"}
    body = {"passkey": SIGNED}
    await office.staff.post("/auth/passkeys", json=body, headers=headers)
    assert seen["/auth/passkeys"] == "Safari%20iPhone"


async def test_too_many_pages(on, client_of, monkeypatch):
    from src.utils import rate_limits

    monkeypatch.setitem(rate_limits.LIMITS, "passkey", (2, 60))
    monkeypatch.setattr(rate_limits.Config, "LIMITS_MULTIPLIER", 1)
    on.sso["/auth/passkeys/login/options"] = ok(ASKED)
    asked = [
        (await client_of(None).post("/auth/passkeys/login/options")).status_code
        for _ in range(3)
    ]
    assert asked == [200, 200, 429]


async def test_the_page_of_the_login_knows_who_has_it(world, client_of, monkeypatch):
    nobody = client_of(None)
    world.sso["/auth/methods"] = ok({"methods": ["password"]})

    async def reach():
        world.turn_off("nothing")  # Forgets what was answered
        return (await nobody.get("/auth/methods")).json()["passkey"]

    assert await reach() is None
    world.turn_on("passkeys")
    assert await reach() == "everyone"
    only_some = {"key": "passkeys", "value": False, "reason": "TARGETING_MATCH"}
    monkeypatch.setattr(world, "_flags", lambda _: ok({"flags": [only_some]}))
    assert await reach() == "some"
