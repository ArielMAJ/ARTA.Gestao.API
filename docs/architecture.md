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
    entrypoints --> assistant["ai/assistant"]
    entrypoints --> capture["ai/capture"]
    assistant -->|"the same tools, in the process"| mcp
    capture --> models["ai/models<br/><i>AI Gateway, or Google</i>"]
    assistant --> models
    services --> engine["database/engine<br/><i>one company in each transaction</i>"]
    engine --> database[("PostgreSQL")]
    access --> sso["ARTA.SSO"]
    access --> flags["ARTA.Flags"]
    ai -->|"pays before, and asks it back when it fails"| credits["ARTA.Credits"]
```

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
- Who takes care of the platform can look at any company. It only works for reading, and each day of a visit is written
  in `platform_visits`, which the company sees in its settings.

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
    companies ||--o{ captures : "what the AI read"
    captures ||--o{ capture_reviews : "what the person corrected"
    companies ||--o{ ai_calls : "tokens, cost, time"
    companies ||--o{ platform_visits : "looked at by"
```

The photos and the audios aren't kept: only what was read in them.

## 5. From a change to production

```mermaid
flowchart LR
    branch["Branch"] -->|"pull request: tests,<br/>whole system, security"| dev
    dev -->|"release/x.y.z"| main
    main --> vercel["Vercel, São Paulo"]
    main --> tag["Tag and GitHub release"]
```

On Vercel, each new instance updates the database before its first request. Only one does it at a time.
