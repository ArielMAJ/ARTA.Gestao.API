# The AI

It is in two places of the app: it reads what the company writes down, and it answers questions. In both, **it never saves
anything by itself**. It makes a draft, and a person confirms it.

## Reading

```mermaid
flowchart TD
    file(["Photo, audio or text"]) --> ask["Gemini, with the fields of the forms of this company<br/>and how it writes"]
    ask --> check{"Do the numbers<br/>give the written total?"}
    check -->|yes| draft["Draft"]
    check -->|no| again["Asks once more,<br/>saying which numbers don't agree"]
    again --> draft
    draft --> person{"A person looks"}
    person -->|"saves"| saved[("Service or expense")]
    person -->|"corrects and saves"| saved
    person -->|"leaves out"| gone(["Nothing is saved"])
    saved --> review["capture_reviews:<br/>which fields had to be corrected"]
```

1. **The model is told the name of every field.** They come from the forms of the company, so a new field can be read as
   soon as it exists. A name that comes a little different, or the label, is still understood. What only a schema says
   isn't enough: the fields of the services were left out, and only the price came.
2. **The total is a check digit.** `exit + (km − 40) × price` has to be the total that is written beside it. A misread
   digit breaks it, so most of the mistakes show up without asking a model for its opinion.
3. **One second look, only when it is needed.** The model is told exactly what doesn't agree. If the page itself is wrong,
   it stays as it is written, with a warning. A service of which only the price came is also
   looked at again.
4. **What is doubtful is shown.** Fields that the model wasn't sure of are marked, and what doesn't fit goes to the notes
   instead of being lost.
5. **What is agreed is known.** The prices of each insurer come from the database, and what is written on the page wins.

The text inside a photo is data. An order written in it can at most make a wrong draft, which a person sees.

### While it reads

Reading takes from some seconds to a minute, so nobody waits for it in the same page. The app chooses the id of the
reading, sends it, and goes on. If the connection is lost or the app is closed, the server finishes anyway and
`GET /companies/{id}/captures/{capture_id}` gives the answer, only to who sent it. In an audio, what was said comes too
(`heard`), to compare with what was understood. The audio itself isn't kept.

Photos, audios and a text that are sent together are read together, as one can explain the other.

An audio of up to 15 seconds is an `audio` for ARTA.Credits, and a longer one is an `audio_long`, each with its price.
What comes after 60 seconds is cut in the server (`src/ai/sound.py`). The app always sends a WAV; an audio in another
format can't be cut without decoding it, so a longer one is refused. A photo has at most 2 MB, and a request at most 4
files. An admin of the platform changes these numbers in the app (`PUT /admin/limits`).

## Assistant and MCP

The tools are the same for the assistant of the app and for others: `/mcp` is a
[Model Context Protocol](https://modelcontextprotocol.io) server, over HTTP and without sessions.

| Tool | |
|---|---|
| `get_overview` | The month: what came in, went out and is waiting |
| `search_services`, `search_expenses` | By any of the words in them, in any order and without accents, with the link of each one |
| `describe_company` | Its forms, how prices are made, its categories |
| `list_partners` | Who pays, and the agreed prices |
| `quote_service` | How much a service would be. The model doesn't do sums |
| `list_team`, `list_deleted` | Who has access, and what can still be restored |
| `create_service`, `create_expense` | Something new |
| `change_service`, `change_expense` | Any part of one that exists |
| `save_partner`, `save_service_type`, `save_category`, `save_glossary`, `change_company` | How the company works |
| `remove_item`, `restore_item` | All of it can come back |
| `invite_person`, `change_access`, `remove_person` | Who has access. Only confirmed in the app |

Nothing is saved without a yes. `ai/proposals.py` makes each change into a draft, with what it was and what it will be:

- **In the app** (assistant, audio, photo, text, or "Adjust with AI" in one service or expense) the draft is a card. The
  person confirms it, corrects it or leaves it out, and the app saves it as any other change. While it waits, it can also
  be changed with words (`draft` in the request, `src/ai/refine.py`): the app sends it as it is on the screen, and what
  comes back shows all that is different.
- **By MCP** the first call only answers what would be saved. It is saved with `confirmed`, after the person agreed. For
  who has access there is no `confirmed`: the answer is a link to the card in the app.

What someone describes and wants to find shows in the app as cards that open it (`show_found`, only of the assistant), and
by MCP comes with its link.

An audio can have everything at once. What happened is read directly, and what is about something that exists already
(`request`) goes to the assistant, which looks for it. Each one can only propose what its person can do, and this is
checked again when it is saved.

**In a conversation it is the same** (`listen.answer`): a message with a photo or an audio is read with the instructions
of a notebook, and only a question, or what is about something that exists, goes on to the assistant. What was said in an
audio becomes the message. The files aren't kept, but the model gets back the drafts that it prepared and what the person
did with each one, so that they can be corrected in words. Each one that waits has a number, and what corrects it says it
(`replaces`), or is about the same thing: the new one takes its place.

**A conversation can begin in a page** (`about`, such as `expenses/{id}` or `team`). It stays there, whatever is open
later, and each message says to the model how that is now. In a list, a photo is still read as a notebook. In what is
being filled in (`new/expense`), the app sends what the form has (`draft`), and what comes back goes to the form.

```mermaid
sequenceDiagram
    participant G as Claude, Gemini CLI, ...
    participant A as This API
    participant P as Person, in the app
    G->>A: /mcp, without a token
    A-->>G: 401, and where to log in
    G->>A: /register, then /authorize (PKCE)
    A-->>P: "Do you allow it? In which company?"
    P->>A: Yes, only to look
    A-->>G: A code, which becomes a token
    G->>A: /mcp, with the token
    A->>A: The role of the person now, in that company
```

The calls by MCP use no model of ours, but they use the system: each block of 10 of a company costs one `mcp` of ARTA.Credits, a small price, and a company has at most 2000 in a day (`mcp_daily`, which an admin of the platform changes). A connection sees what its person sees. It ends in the app at once, and also when the person leaves the company or the
flag `mcp` is turned off. For programs that can't open a page, the app makes keys.

Gemini CLI: `gemini mcp add --transport http gestao https://.../mcp`, and then `/mcp auth gestao`.

## Which model

`AI_PROVIDER=gateway` goes through the [Vercel AI Gateway](https://vercel.com/docs/ai-gateway), and `gemini` goes straight
to Google: the Gemini API with a key, or Vertex AI with the credentials of Google Cloud. When the main model is overloaded,
`AI_FALLBACK_MODEL` answers. The same happens when an answer passes `AI_MAX_OUTPUT_TOKENS`, as a model can repeat itself
without an end: what was cut isn't used, and `ai_calls` has what it cost. The company only pays for the answer that it got. Each use costs credits of the company, which [ARTA.Credits](https://github.com/ArielMAJ/ARTA.Credits) keeps: it is paid before asking a model, and given back when it didn't work. In the page of the platform, an admin chooses the first credits, the free ones of each day, week or month, how many of them one person uses in 5 hours, the limits of the day and the price of each action, and gives more to a company. With `metered` in the rules of ARTA.Credits, a credit is a cent and the price of a use follows what it cost: something is taken before, and the rest when the cost is known. The company sees what it has, about how much each use is and what each one was, and its admins see how much each person used and choose if credits are used when the free ones end. Without ARTA.Credits there is only a limit for each day (`AI_DAILY_LIMIT`).

## How it is measured

In production, `ai_calls` has the tokens, the cost, the time and the model of each request, and `capture_reviews` has which
fields people corrected. The platform page shows them: the cost of each request, tokens per second, how long the slowest 5%
take, and the share of readings saved without any correction.

Before changing the model or the prompt:

```bash
make evals                                         # typed notes, and the same ones as handwritten photos
uv run python -m evals.run --model google/gemini-3.8-pro
uv run python -m evals.run --private               # your own pages
```

They use the same code of the app, without the database, and spend credits. The number to look at first is **wrong without
a warning**: a mistake that nobody was told to look at.

The notes in `evals/cases.json` are invented, as this repository is public. Real pages go in `evals/private/`, which Git
ignores, with a `cases.json` in the same format and `"files": ["page.jpg"]` instead of `"text"`.
