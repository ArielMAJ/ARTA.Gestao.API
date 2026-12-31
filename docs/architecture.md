# Architecture

From the outside to the inside, in the levels of the [C4 model](https://c4model.com). A change that makes one of these
diagrams wrong also changes the diagram, in the same pull request. The other services and how they are deployed are in
[ARTA.Gestao.Sys](https://github.com/ArielMAJ/ARTA.Gestao.Sys/blob/main/docs/architecture.md).

## 1. Components

```mermaid
flowchart TD
    request(["Request"]) --> protection["middleware/protection<br/><i>size, headers, log, surprises</i>"]
    protection --> entrypoints["entrypoints<br/><i>auth, companies, business, ai, admin</i>"]
    protection --> mcp["mcp_server<br/><i>tools and OAuth</i>"]
    entrypoints --> access["services/access<br/><i>who is it, in which company, with which role</i>"]
    mcp --> access
    access --> services["services<br/><i>business, companies, forms, pricing</i>"]
    entrypoints --> talk["ai/talk<br/><i>one answer, while it is written</i>"]
    talk --> assistant["ai/assistant"]
    talk --> chats["services/chats<br/><i>the conversations of each person</i>"]
    chats --> engine
    talk --> capture["ai/capture"]
    assistant -->|"the same tools, in the process"| mcp
    capture --> models["ai/models<br/><i>AI Gateway, or Google</i>"]
    assistant --> models
    services --> engine["database/engine<br/><i>one company in each transaction</i>"]
    engine --> database[("PostgreSQL")]
    access --> sso["ARTA.SSO"]
    access --> flags["ARTA.Flags"]
    services --> plans["services/plans<br/><i>what each plan allows</i>"]
    plans -->|"plans and payments"| billing["ARTA.Billing"]
    services --> support["services/support<br/><i>who can ask for help, and what goes with it</i>"]
    support -->|"tickets"| tickets["ARTA.Support"]
    ai -->|"pays before, and asks it back when it fails"| credits["ARTA.Credits"]
```

### Logging in with ARTA, Google, Apple or GitHub

The account of here stays the same: its companies, roles and credits don't change. ARTA.SSO says which one it is.

```mermaid
sequenceDiagram
    actor P as Person
    participant W as App
    participant A as API
    participant S as ARTA.SSO
    W->>A: GET /auth/methods
    A-->>W: password, and the others that are on in the panel, and who can create an account
    W-->>P: goes to ARTA, which goes on to Google, Apple or GitHub, with state and PKCE kept in the tab
    P->>S: logs in, and agrees once
    S-->>W: /login/arta, with a code
    W->>A: POST /auth/arta: code and verifier
    A->>S: the same, with the key of the app
    alt Connected
        S-->>A: login
    else First time
        S-->>A: a ticket
        A->>S: creates the account
    else There is an account with this email
        S-->>A: a ticket
        A-->>W: how to show that it is theirs
        opt By email
            W->>A: POST /auth/arta/code
            A->>S: sends a code to the email of the account
        end
        W->>A: POST /auth/arta/connect, with the password, the code or another login that opens it
        A->>S: connects both
    end
    A-->>W: login, as the one of a password
```

Google, Apple and GitHub only know ARTA.SSO, and come back to the same address. This API never sees their keys, nor what they answer.

An email alone never opens an account that already exists. The address of the return is always `/login/arta` of `APP_URL`,
whatever the browser sends, and it has to be in the panel of ARTA.SSO.

When an account is created or connected, ARTA.SSO also gets the address, place and device of the person, for the email
about new accounts. They aren't kept here.

### Logging in with Face ID or a finger

With the flag `passkeys`. The device keeps the key, ARTA.SSO keeps its public half and checks everything, and this API
only passes what the browser said (`services/passkeys.py`).

```mermaid
sequenceDiagram
    actor P as Person
    participant W as App
    participant A as API
    participant S as ARTA.SSO
    W->>A: POST /auth/passkeys/login/options
    A->>S: the same, with the key of the app
    S-->>W: something random to sign, for 5 minutes
    W->>P: the window of the phone or of the browser
    P-->>W: the face or the finger
    W->>A: POST /auth/passkeys/login: what was signed
    A->>S: the same
    S-->>A: login, and only now it is known who it is
    A->>A: does this person have the flag? If not, ends the login
    A-->>W: login, as the one of a password
```

Adding a device and choosing another password (`/auth/password`) need the person to be there, as a login can last for
months: ARTA.SSO asks for a login or a confirmation of the last 10 minutes. `/auth/confirmation` says how to confirm, and
does it with a passkey, the password or a code by email. What goes wrong there is never a 401, which would end the login.

### What the backoffice does here

Who takes care of the platform works in ARTA.Backoffice, which asks `/admin/*` with a key that no app has. Only the
SHA-256 of the key is here (`ADMIN_KEYS_SHA256`), and without it these addresses don't exist. No login opens them. The
features and the credits aren't here either: the backoffice asks ARTA.Flags and ARTA.Credits for them. `X-BY` says which
ARTA account it was.

It can also open the app as one of its users, to see what they see. ARTA.SSO decides who can, asks for a reason and ends
it after 30 minutes. Here is what a visit can do (`services/visits.py`):

```mermaid
sequenceDiagram
    actor S as Who takes care of the platform
    participant B as Backoffice
    participant L as ARTA.SSO
    participant W as App, in a new tab
    participant A as API
    S->>B: opens as this user, with a reason
    B->>L: a visit, only to look or also to change
    L-->>B: a code that works once
    B-->>W: /visit, with the code after the #
    W->>A: POST /auth/visit
    A->>L: the code, with the key of the app
    L-->>A: a login with a mark: who it is, and until when
    A->>A: writes "visited" in the history of each company of the user
    loop Each request
        A->>L: whose login is this?
        L-->>A: the user, and the mark
        A->>A: can a visit do this?
    end
```

- **Only to look** refuses every change. **To change** opens what is in `CAN_CHANGE`, one by one: the work of the company.
  A new address stays closed until someone adds it there.
- Never in a visit: the login, the email, the team, deleting a company, the plan, credits, integrations and tickets.
- The company sees it: what was changed has `by_support` in the history, together with the name of the user.
- It isn't a login of the user: it doesn't count as the last time that they were here, nor ends their login.

### An answer of the assistant

The app chooses the id of a new conversation, so it can ask for it later even if it was closed before the first word.

```mermaid
sequenceDiagram
    actor P as Person
    participant W as App
    participant A as API
    participant D as PostgreSQL
    participant M as Model
    P->>W: asks something
    W->>A: POST /chats/{id}/messages
    A->>D: keeps the question, and the place of the answer: writing
    A->>M: the last 20 messages and the tools, as a stream
    loop While it writes
        M-->>A: a piece
        A-->>W: the same piece (server-sent events)
        A->>D: what is written, about once a second
    end
    opt The page was closed
        Note over A: goes on until the end
        W->>A: GET /chats/{id}, when it is opened again
        A-->>W: what is written until now
    end
    A->>D: the whole answer: done
    A->>M: a short name, in the first answer
```

- **It isn't a service of its own.** A conversation has data of the company and drafts that become services, and it is
  behind the same wall, saved in the same transactions. One team takes care of all of it, so a service would only add a
  network between them. `services/chats.py` has no knowledge of the AI, and it is where it could be cut one day.
- **The request that asked does the work until the end**, also without anyone listening. A queue would only be needed for
  answers longer than what a request can last.
- Who writes says it is alive at least every few seconds. After 40 seconds of silence the answer counts as stopped, and
  can be asked again. One that failed costs nothing.
- The model gets the messages and the drafts that it prepared, and not the results of old tools: they may have changed,
  so it looks again.
- What it wants to save is always a draft that waits for a yes, and `drafts.settled` remembers what was done with each
  one, so that opening an old conversation doesn't offer it twice. The draft is kept as it was when that happened, with
  what the person corrected and the id of what was made. It is only to be seen again: nothing is saved from it.

### Asking for help

ARTA.Support keeps the tickets and takes them to Jira. This API says who can open one (`support_days` of the plan), gives it
a name, and sends what helps to find the problem: who it is, the plan, the page, the device, the address and the place that
the proxy says, and the last requests and errors of the app. The app keeps those only in the memory of the page, and the
form says that they are sent. Behind the flag `support`.

```mermaid
sequenceDiagram
    participant W as App
    participant A as API
    participant S as ARTA.Support
    W->>A: a complaint, in a conversation
    A->>S: its photo or audio, which waits
    A-->>W: a draft of a ticket
    Note over W: The person corrects it, and agrees
    W->>A: PUT /support/tickets/{id}, with what the app knows about the problem
    A->>A: the plan has support?
    A->>S: the ticket, with the files that waited
    W->>A: GET /support, when the app opens
    A->>S: the tickets of this person
    S-->>W: one was solved
```

### The limits of a plan

ARTA.Billing knows the plans, the prices and the payments, and has no idea of what a limit means. This API knows what each
one counts (`services/plans.py`): people, service types, payers, services and expenses of the month, and integrations.

```mermaid
sequenceDiagram
    participant A as API
    participant D as PostgreSQL
    participant B as ARTA.Billing
    Note over A: someone adds a payer
    A->>D: the plan of the company, if it isn't in memory (30 seconds)
    opt Older than 5 minutes
        A->>B: GET /owners/{company}
        B-->>A: the plan and its limits
        A->>D: keeps them
    end
    A->>D: one at a time for each company: counts, and adds only if there is room
```

- When ARTA.Billing doesn't answer, the last answer goes on. If there was none, nobody is stopped.
- The country of the connection, which only Vercel can write, goes in each request: ARTA.Billing answers in reais in Brazil and in dollars elsewhere.
- To give one trial to each person, it also gets the tax ID, the email, what the app keeps in the browser, and a code of the device and its network, without the address. ARTA.Billing only keeps hashes of them.
- Only what is new is refused. With a smaller plan, what is there stays and can still be changed. The exception are the
  integrations: with a plan that has none, the ones that exist stop until there is one again.
- Each person has one space of their own and one company for free (`services/free_companies.py`). For the company, being
  in one by an invitation also counts. What was deleted counts too, and so does changing one kind into the other.
- The next ones (`needs_plan`) begin with a plan, without a trial. Without one, they are only to look: every change is
  refused before the route runs, besides the few in `WITHOUT_PLAN` (`services/access.py`). One that was never paid can be
  discarded, after ARTA.Billing closes its page of payment.
- Everything of it is behind the flag `plans`.

**The history ends by itself**, without any schedule. A trigger of the database takes up to 50 old events away, of any
company, each time that one is written. It is a function that runs as the owner of the table, so the role of the
companies still can't delete any. With fewer days than before, the ones of the last plan go on for 14 days, for who
changes their mind. What was deleted doesn't depend on it: it is in its own table, and can come back for 30 days.

## 2. A wall between companies

Every company is in the same tables, and the database keeps them apart, not only the code:

```mermaid
sequenceDiagram
    participant A as API
    participant S as ARTA.SSO
    participant D as PostgreSQL
    A->>S: Whose token is this?
    S-->>A: The person
    A->>D: The role of this person in this company
    Note over A: No role: "not found"
    A->>D: BEGIN, with the role gestao_tenant and<br/>app.company_id = this one
    A->>D: SELECT * FROM services
    Note over D: Row level security adds<br/>company_id = app.company_id
    D-->>A: Only the ones of this company
```

- `gestao_tenant` doesn't own the tables, so the rules also hold for a query that forgets the company.
- The foreign keys carry the company too: a service can't point to a customer of another one.
- No login opens a company where the person isn't. Who takes care of the platform sees one as one of its users (above).
  `platform_visits` is from before that: nothing is written in it anymore.

## 3. Forms and prices

A form has fields, and lines that make the price. A line is one of three kinds, so there is nothing to program and
nothing that someone writes is run as code:

| Line | What it adds |
|---|---|
| Fixed | One field: the exit |
| Quantity × price | `max(0, quantity − included) × price`: the kilometres after 40, the hours |
| Percentage | A part of the lines above: a fee or, taking away, a discount |

A closed price takes the place of the lines, and extras are added after them. The bill is saved with the service, line by
line, so changing the form or a price doesn't change what was already done. A field that was used is put away, not deleted.

`services/pricing.py` is the rule that counts. The app has the same one to show the total while someone writes, and both
have the same cases in their tests.

## 4. Data

```mermaid
erDiagram
    companies ||--o{ memberships : "has"
    people ||--o{ memberships : "is in, with a role"
    companies ||--o{ invitations : "sends"
    companies ||--|| settings : "categories, how it writes"
    companies ||--o{ forms : "makes"
    companies ||--o{ partners : "charges"
    companies ||--o{ expenses : "pays"
    forms ||--o{ services : "of this type"
    partners ||--o{ services : "pays for"
    services ||--o{ service_shares : "seen by"
    companies ||--o{ drafts : "what the AI prepared"
    drafts ||--o{ draft_reviews : "what the person corrected"
    people ||--o{ chats : "talks in"
    companies ||--o{ chats : "about"
    chats ||--o{ chat_messages : "has"
    drafts |o--o| chat_messages : "what the answer prepared"
    companies ||--o{ ai_calls : "tokens, cost, time"
    companies ||--o{ events : "who did what"
    companies ||--o{ platform_visits : "looked at by, until the backoffice"
```

The photos and the audios aren't kept: only what was read in them.

**Long lists come in pages** (`utils/cursor`), from the newest: services, expenses, the history and the conversations. Each page says where the
next one begins (`next`), which goes back in `after`. It is the last item that was seen and not a number of items, so
nothing repeats or is skipped when others are added or deleted meanwhile, and the last page is as fast as the first. Only
the first page counts all of them. `offset` still works, for the assistants and for older versions of the app.

**Nothing is lost by a wrong press.** Services, expenses and companies that are deleted only get a `deleted_at`, and
payers and types of service are put away. They leave every list and total, and can come back. A company that was deleted
can also be erased for good by its admin, which takes all of its data.

**`events` is the history of each company**: who logged in, was invited, came in, or created, changed, deleted, restored,
shared or downloaded something, with the values before and after. Each one is written in the same transaction as the
change, by `services/history.py`. The role that writes them can only add and read, so nobody rewrites the past. Only the
admins of the company see it.

A service needs something to say which one it was (who pays, a field or the notes) and a price. One that is scheduled can
still be without the price, and a free one is a closed price of zero.

## 5. From a change to production

```mermaid
flowchart LR
    branch["Branch"] -->|"pull request: tests,<br/>whole system, security"| dev
    dev -->|"release/x.y.z"| main
    main --> vercel["Vercel, São Paulo"]
    main --> tag["Tag and GitHub release"]
```

On Vercel, each new instance updates the database before its first request. Only one does it at a time.
