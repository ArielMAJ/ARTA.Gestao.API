import httpx
import pytest

LOGIN = {"access_token": "token-new", "expires_at": "2026-12-25T10:00:00Z"}
GIVEN = {"code": "c" * 43, "verifier": "v" * 43}
TICKET = "t" * 43
OPEN, CREATE, CONNECT = (
    f"/auth/external/{what}" for what in ("open", "create", "connect")
)


def ok(**json) -> httpx.Response:
    return httpx.Response(200, json=json)


def refused(status: int, type: str = "x") -> httpx.Response:
    return httpx.Response(status, json={"detail": [{"type": type, "msg": "x"}]})


async def test_the_types_of_login(client_of, world):
    nobody = client_of(None)
    arta = {"authorize_url": "https://sso.test/oauth/authorize", "client_id": "gestao"}
    google = {"authorize_url": "https://sso.test/external/google", "client_id": "x"}
    github = {**google, "authorize_url": "https://sso.test/external/github"}
    world.sso["/auth/methods"] = ok(
        methods=["password", "arta", "google", "github"],
        arta=arta,
        google=google,
        github=github,
    )
    found = (await nobody.get("/auth/methods")).json()
    assert found == {
        "password": True,
        "arta": arta,
        "google": google,
        "apple": None,
        "github": github,
        "passkey": None,
        "registration": None,
    }
    # Everyone who opens the page asks for it, and ARTA.SSO only hears it once
    await nobody.get("/auth/methods")
    assert len(world.sent_to_sso) == 1


@pytest.mark.parametrize("answer", [httpx.Response(500), refused(404), ok()])
async def test_the_page_of_the_login_opens_without_arta(client_of, world, answer):
    world.sso["/auth/methods"] = answer
    found = await client_of(None).get("/auth/methods")
    assert found.json() == {
        "password": True,
        "arta": None,
        "google": None,
        "apple": None,
        "github": None,
        "passkey": None,
        "registration": None,
    }


async def test_logs_in_with_what_is_connected(client_of, world):
    world.sso[OPEN] = ok(**LOGIN, missing=None, ticket=None, email=None)
    answer = await client_of(None).post("/auth/arta", json=GIVEN)
    assert answer.json()["access_token"] == "token-new"
    [(_, sent, token)] = world.sent_to_sso
    # The address is always the one of the app, whatever the browser sends
    assert sent == {
        "code": GIVEN["code"],
        "code_verifier": GIVEN["verifier"],
        "redirect_uri": "http://localhost:5173/login/arta",
    }
    assert token == ""


@pytest.mark.parametrize("has_emails", [True, False])
async def test_the_first_time_creates_the_account(client_of, world, has_emails):
    if has_emails:
        world.turn_on("emails")
    world.sso[OPEN] = ok(missing="account", ticket=TICKET, email="ana@example.com")
    world.sso[CREATE] = ok(**LOGIN)
    answer = (await client_of(None).post("/auth/arta", json=GIVEN)).json()
    assert (answer["access_token"], answer["ticket"]) == ("token-new", None)
    sent = {"ticket": TICKET, "send_email": has_emails}
    assert world.sent_to_sso[1][:2] == (CREATE, sent)


async def test_an_account_that_exists_asks_for_its_password(client_of, world):
    nobody = client_of(None)
    world.sso[OPEN] = ok(missing="password", ticket=TICKET, email="ana@example.com")
    answer = (await nobody.post("/auth/arta", json=GIVEN)).json()
    assert answer["access_token"] is None
    assert (answer["ticket"], answer["email"]) == (TICKET, "ana@example.com")
    given = {"ticket": TICKET, "password": "wrong"}
    world.sso[CONNECT] = refused(401)
    wrong = await nobody.post("/auth/arta/connect", json=given)
    assert (wrong.status_code, wrong.json()["error"]["code"]) == (401, "WRONG_PASSWORD")
    world.sso[CONNECT] = ok(**LOGIN)
    right = await nobody.post("/auth/arta/connect", json=given)
    assert right.json()["access_token"] == "token-new"


@pytest.mark.parametrize("has_emails", [True, False])
async def test_says_how_to_show_that_the_account_is_theirs(
    client_of, world, has_emails
):
    if has_emails:
        world.turn_on("emails")
    ways = ["google", "facebook", "password", "email"]
    world.sso[OPEN] = ok(missing="password", ticket=TICKET, email="a@b.co", ways=ways)
    answer = (await client_of(None).post("/auth/arta", json=GIVEN)).json()
    assert answer["ways"] == ["google", "password", *(["email"] * has_emails)]
    # An older ARTA.SSO doesn't say
    world.sso[OPEN] = ok(missing="password", ticket=TICKET, email="a@b.co")
    answer = (await client_of(None).post("/auth/arta", json=GIVEN)).json()
    assert answer["ways"] == ["password"]


async def test_connects_with_a_code_sent_by_email(client_of, world):
    nobody = client_of(None)
    asked = {"ticket": TICKET}
    off = await nobody.post("/auth/arta/code", json=asked)
    assert off.json()["error"]["code"] == "EMAILS_UNAVAILABLE"
    assert not world.sent_to_sso
    world.turn_on("emails")
    world.sso["/auth/external/code"] = httpx.Response(204)
    assert (await nobody.post("/auth/arta/code", json=asked)).status_code == 204
    assert world.sent_to_sso[-1][:2] == ("/auth/external/code", asked)

    given = {**asked, "email_code": "123456"}
    for answer, code in (
        (refused(401), "WRONG_CODE"),
        (refused(400, "code_over"), "CODE_OVER"),
        (refused(400), "ARTA_EXPIRED"),
    ):
        world.sso[CONNECT] = answer
        failed = await nobody.post("/auth/arta/connect", json=given)
        assert failed.json()["error"]["code"] == code
    world.sso[CONNECT] = ok(**LOGIN)
    right = await nobody.post("/auth/arta/connect", json=given)
    assert right.json()["access_token"] == "token-new"
    assert world.sent_to_sso[-1][1] == given


async def test_connects_with_another_login_that_opens_it(client_of, world):
    nobody = client_of(None)
    given = {"ticket": TICKET, "login": GIVEN}
    world.sso[CONNECT] = refused(403, "another_account")
    other = await nobody.post("/auth/arta/connect", json=given)
    assert other.json()["error"]["code"] == "OTHER_ACCOUNT"
    world.sso[CONNECT] = ok(**LOGIN)
    right = await nobody.post("/auth/arta/connect", json=given)
    assert right.json()["access_token"] == "token-new"
    assert world.sent_to_sso[-1][1] == {
        "ticket": TICKET,
        "login": {
            "code": GIVEN["code"],
            "code_verifier": GIVEN["verifier"],
            "redirect_uri": "http://localhost:5173/login/arta",
        },
    }


@pytest.mark.parametrize(
    "proof",
    [
        {},
        {"password": "uma-Senha-9x", "email_code": "123456"},
        {"email_code": "1" * 21},
        {"email_code": "12 or 1"},
        {"login": {"code": "x"}},
        {"login": {**GIVEN, "redirect_uri": "https://evil.example"}},
    ],
)
async def test_wrong_proofs_are_refused_before_asking(client_of, world, proof):
    given = {"ticket": TICKET, **proof}
    answer = await client_of(None).post("/auth/arta/connect", json=given)
    assert answer.status_code == 422
    assert "uma-Senha-9x" not in answer.text
    assert not world.sent_to_sso


async def test_connects_only_the_account_that_is_logged_in(client_of, world):
    person = world.add()
    world.sso[OPEN] = ok(**LOGIN)
    assert (await client_of(person).post("/auth/arta", json=GIVEN)).status_code == 200
    assert world.sent_to_sso[0][2] == f"token-{person['id']}"
    stranger = await client_of(None).post(
        "/auth/arta", json=GIVEN, headers={"Authorization": "Bearer invented"}
    )
    assert stranger.status_code == 401
    assert len(world.sent_to_sso) == 1


async def test_what_is_connected(client_of, world):
    nobody, client = client_of(None), client_of(world.add())
    world.sso["/auth/external"] = ok(
        providers=["arta", "facebook", "google"], has_password=False
    )
    assert (await nobody.get("/auth/arta")).status_code == 401
    found = (await client.get("/auth/arta")).json()
    assert found == {
        "arta": True,
        "providers": ["arta", "google"],
        "has_password": False,
    }
    path = "/auth/external/disconnect"
    world.sso[path] = refused(409, "only_login")
    kept = await client.post("/auth/arta/disconnect")
    assert (kept.status_code, kept.json()["error"]["code"]) == (409, "ONLY_LOGIN")
    world.sso[path] = httpx.Response(204)
    assert (await client.post("/auth/arta/disconnect")).status_code == 204
    assert world.sent_to_sso[-1][1] == {"provider": "arta"}
    google = {"provider": "google"}
    gone = await client.post("/auth/arta/disconnect", json=google)
    assert gone.status_code == 204 and world.sent_to_sso[-1][1] == google
    wrong = await client.post("/auth/arta/disconnect", json={"provider": "password"})
    assert wrong.status_code == 422
    assert (await nobody.post("/auth/arta/disconnect")).status_code == 401


@pytest.mark.parametrize(
    ("answer", "status", "code"),
    [
        (refused(400), 400, "ARTA_EXPIRED"),
        (refused(422), 400, "ARTA_EXPIRED"),
        (refused(400, "no_email"), 400, "NO_EMAIL_THERE"),
        (refused(403, "method"), 403, "ARTA_OFF"),
        (refused(409, "connected"), 409, "ARTA_CONNECTED"),
        (refused(409), 400, "EMAIL_IN_USE"),
        (httpx.Response(500), 503, "SSO_UNAVAILABLE"),
        (httpx.Response(429), 429, "TOO_MANY_REQUESTS"),
    ],
)
async def test_what_can_go_wrong(client_of, world, answer, status, code):
    world.sso[OPEN] = answer
    found = await client_of(None).post("/auth/arta", json=GIVEN)
    assert (found.status_code, found.json()["error"]["code"]) == (status, code)


@pytest.mark.parametrize(
    "given",
    [
        {**GIVEN, "verifier": "short"},
        {**GIVEN, "code": "c" * 5000},
        {**GIVEN, "redirect_uri": "https://evil.example"},
        {"code": GIVEN["code"]},
    ],
)
async def test_what_is_refused_before_asking(client_of, world, given):
    assert (await client_of(None).post("/auth/arta", json=given)).status_code == 422
    assert not world.sent_to_sso


@pytest.mark.parametrize("is_sent", [True, False, None])
async def test_a_new_account_says_if_the_email_went(client_of, world, is_sent):
    nobody = client_of(None)
    world.sso["/user/register"] = ok(is_email_sent=is_sent)
    world.sso["/auth/token"] = ok(**LOGIN)
    new = {"name": "Ana Souza", "email": "ana@example.com", "password": "uma-Senha-9x"}
    answer = (await nobody.post("/auth/register", json=new)).json()
    assert (answer["access_token"], answer["is_email_sent"]) == ("token-new", is_sent)
    world.sso[OPEN] = ok(missing="account", ticket=TICKET, email="ana@example.com")
    world.sso[CREATE] = ok(**LOGIN, is_email_sent=is_sent)
    answer = (await nobody.post("/auth/arta", json=GIVEN)).json()
    assert (answer["access_token"], answer["is_email_sent"]) == ("token-new", is_sent)


@pytest.mark.parametrize(
    ("type", "code"),
    [("email_not_sent", "EMAIL_NOT_SENT"), ("x", "SSO_UNAVAILABLE")],
)
async def test_an_email_that_fails_isnt_a_problem_of_the_login(
    client_of, world, type, code
):
    world.turn_on("emails")
    person = world.add(confirmed=False)
    for path in ("/auth/email-confirmation", "/auth/password-reset"):
        world.sso[path] = refused(503, type)
        failed = await client_of(person).post(path, json={"email": person["email"]})
        assert failed.status_code == 503
        assert failed.json()["error"]["code"] == code


REFUSALS = [
    ("registration_closed", "REGISTRATION_CLOSED"),
    ("not_invited", "NOT_INVITED"),
    ("accounts_full", "ACCOUNTS_FULL"),
    ("not_allowed", "NOT_ALLOWED"),
    ("too_many_people", "TOO_MANY_PEOPLE"),
]
NEW = {"name": "Ana Souza", "email": "ana@example.com", "password": "uma-Senha-9x"}


@pytest.mark.parametrize(("why", "code"), REFUSALS)
async def test_says_why_someone_does_not_get_in(client_of, world, why, code):
    nobody = client_of(None)
    for path in ("/user/register", "/auth/token", OPEN, CONNECT):
        world.sso[path] = refused(403, why)
    login = {"email": NEW["email"], "password": NEW["password"]}
    proof = {"ticket": TICKET, "password": "x"}
    for path, given in (
        ("/auth/register", NEW),
        ("/auth/login", login),
        ("/auth/arta", GIVEN),
        ("/auth/arta/connect", proof),
    ):
        answer = await nobody.post(path, json=given)
        found = answer.status_code, answer.json()["error"]["code"]
        assert found == (403, code), path


@pytest.mark.parametrize("why", ["project", "x", None])
async def test_another_refusal_is_not_explained(client_of, world, why):
    """Such as a wrong key of this server, which is only for the log."""
    world.sso["/auth/token"] = refused(403, why)
    login = {"email": NEW["email"], "password": NEW["password"]}
    answer = await client_of(None).post("/auth/login", json=login)
    assert (answer.status_code, answer.json()["error"]["code"]) == (
        503,
        "SSO_UNAVAILABLE",
    )


@pytest.mark.parametrize("who", ["list", "nobody", "full"])
async def test_the_page_knows_who_can_create_an_account(client_of, world, who):
    world.sso["/auth/methods"] = ok(methods=["password"], registration=who)
    assert (await client_of(None).get("/auth/methods")).json()["registration"] == who


async def test_a_new_state_does_not_break_the_page(client_of, world):
    world.sso["/auth/methods"] = ok(methods=["password"], registration="new")
    answer = await client_of(None).get("/auth/methods")
    assert (answer.status_code, answer.json()["registration"]) == (200, None)


async def test_an_account_that_was_created_without_getting_in(client_of, world):
    world.sso["/user/register"] = ok(is_email_sent=None)
    world.sso["/auth/token"] = refused(403, "too_many_people")
    answer = await client_of(None).post("/auth/register", json=NEW)
    assert answer.json()["error"]["code"] == "ACCOUNT_CREATED"
