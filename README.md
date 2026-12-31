# ARTA.Gestao.API

Services and expenses of small companies. Each company chooses what it writes down and how its prices are made, and AI
reads its notebook, its voice messages and what it gets on WhatsApp.

It is made with FastAPI, Postgres (SQLAlchemy and Alembic) and Redis, and reads with Gemini. The app is
[ARTA.Gestao.WEB](https://github.com/ArielMAJ/ARTA.Gestao.WEB).

- How the parts fit together: [docs/architecture.md](docs/architecture.md)
- The AI: how it reads, what it can do and how it is measured: [docs/ai.md](docs/ai.md)

## Start

The whole system, with logins, emails and the app, starts with one command in
[ARTA.Gestao.Sys](https://github.com/ArielMAJ/ARTA.Gestao.Sys). Begin there.

Only this API, its database and Redis:

```bash
make up          # http://localhost:5001/health
```

To change the code, with [uv](https://docs.astral.sh/uv/):

```bash
make install
make test-database   # only the first time
make check           # format, lint and tests
make run
```

`make` shows the other commands.

## What it does

| | |
|---|---|
| Companies | For a company or for personal use, with an optional tax ID of any country, which only its administrators see. Each one only sees its own data, and the database enforces it |
| People | Administrator, full access, or only their own services and the ones that were shared with them |
| History | Its admins see who did what, for as long as the plan says. What was deleted can come back for 30 days in every plan |
| Forms | Each company makes its own: the fields, and the lines of the price. Towing and taxi is the suggestion to begin with |
| Prices | What was agreed with each insurer or customer comes filled in, and can be changed in each service |
| AI | Photos, audios and texts become drafts to confirm. An assistant answers with the data of the company |
| MCP | Claude, Gemini and other assistants use the data of the company, with what the person allows |
| Support | People open tickets by hand or by the assistant, and follow them. ARTA.Support takes them to Jira |
| Plans | Each company has a plan, which is paid through ARTA.Billing and says how much it can have of each thing. Each person has one space and one company for free, and the next ones begin with a plan |
| Platform | ARTA.Backoffice takes care of the companies and of the limits of the AI, with a key of its own |

## Settings

They are in [.env.example](.env.example), with what each one does. Without `ARTA_SSO_URL` nobody can log in, and without
`ARTA_FLAGS_URL` everything that can be turned off is off.

| Feature flag | What stops when it is off |
|---|---|
| `emails` | Every email. Nobody has to confirm the address, choosing another password disappears, and invitations go by link |
| `ai-assistant` | The assistant in the app, which also reads photos and audios |
| `mcp` | The connections of other assistants, also the ones that already exist |
| `devices` | The page with where the account is open, to log out of there |
| `glass-bar` | The new menu of a phone: a glass bar over the pages |
| `glass-menu` | The new menu of a computer: a glass panel that can have only the icons |
| `passkeys` | Logging in with Face ID, a finger or the code of a device, the page with them, and changing the password inside the app after confirming who is there |
| `plans` | The plans and their limits, the bars of what was used, and choosing if the credits are used |

## Releases

Branches go to `dev`, and `release/x.y.z` goes from `dev` to `main`, which is production, on Vercel. The version is in
`pyproject.toml` and in `src/config/env.py`. After changing `uv.lock`, run `make requirements`.
