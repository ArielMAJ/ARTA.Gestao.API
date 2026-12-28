"""
What someone is filling in by hand, and asks the AI to complete. Nothing was saved, so
everything about it comes from the app, and is checked again like what is read.
"""

import json
from datetime import date
from typing import Any, Literal

from pydantic import Field

from src.ai import calls, capture
from src.ai.assistant import Turn, work
from src.ai.models import File, Reply
from src.ai.office import Draft, Office
from src.schemas.fields import Input
from src.services.access import Member

MAX_DRAFT = 30_000

FILL_IN = """\
A pessoa está preenchendo este registro novo no formulário, e nada foi salvo. Isto é o \
que já está nele, com os valores iniciais do próprio formulário:
{now}

Responda com o registro completo, do mesmo `kind` (nunca "request"): o que ela disser \
ou mostrar agora vale mais do que o que já está lá, e o resto continua igual. O que \
ninguém disse fica de fora. Só responda com mais de um se ela falar claramente de mais \
de um.

O que ela disse: {asked}"""

CREATE = """\
A pessoa está na página de cadastrar {what}, e nada foi salvo. O que já preencheu:
{now}

Prepare o cadastro novo, completo, com a ferramenta {tool}: o que ela já preencheu e o \
que diz agora. Não invente o que falta, e não prepare nada além dele.

O que ela disse: {asked}"""
WHAT_IS_NEW = {
    "partner": ("um pagador", "save_partner"),
    "form": ("um tipo de serviço", "save_service_type"),
}


class DraftIn(Input):
    kind: Literal["service", "expense", "partner", "form"]
    fields: dict[str, Any] = Field(max_length=60)
    by_hand: Literal[True] = True


async def prepare(
    member: Member,
    draft: DraftIn,
    text: str,
    files: list[File],
    office: Office,
    today: date,
) -> tuple[list[Draft], str]:
    """What it becomes, and what was said in an audio. Keeps nothing."""
    asked = text or "está no arquivo anexado."
    fill_in = _record if draft.kind in ("service", "expense") else _setup
    return await fill_in(member, draft, asked, files, office, today)


async def _record(
    member: Member,
    draft: DraftIn,
    asked: str,
    files: list[File],
    office: Office,
    today: date,
) -> tuple[list[Draft], str]:
    async def ask(*args, **options) -> Reply:
        return await calls.generate(member, "capture", *args, **options)

    now = json.dumps(_as_read(draft, office), ensure_ascii=False)
    said = FILL_IN.format(now=now, asked=asked)
    found = await capture.read(ask, said, files, office, today)
    records = [one for one in found.drafts if one.kind in ("service", "expense")]
    return [one for one in records if one.fields], found.heard


async def _setup(
    member: Member,
    draft: DraftIn,
    asked: str,
    files: list[File],
    office: Office,
    today: date,
) -> tuple[list[Draft], str]:
    what, tool = WHAT_IS_NEW[draft.kind]
    now = draft.model_dump_json(exclude={"by_hand"})
    said = CREATE.format(what=what, tool=tool, now=now, asked=asked)
    reply, _, drafts = await work(
        member, office, [Turn(role="user", text=said)], files, today
    )
    same = [one for one in drafts if one.kind == draft.kind]
    if same:
        return same[-1:], ""
    return ([Draft("reply", {"text": reply})] if reply else []), ""


def _as_read(draft: DraftIn, office: Office) -> dict[str, Any]:
    """With names in the place of ids, as the model writes it."""
    fields = {k: v for k, v in draft.fields.items() if k != "capture"}
    if draft.kind == "expense":
        paid = fields.pop("paid", True)
        amount = fields.pop("amount", None)
        status = "paid" if paid else "scheduled"
        whole = {**fields, "written_total": amount, "status": status}
    else:
        form = _by_id(office.forms, fields.pop("form_id", None))
        partner = _by_id(office.partners, fields.pop("partner_id", None))
        values = fields.pop("values", None)
        whole = {
            "form": form.name if form else "",
            "partner": partner.name if partner else "",
            "written_total": fields.pop("agreed_total", None),
            **fields,
            **{
                f"{capture.prompts.PREFIX}{key}": value
                for key, value in (values if isinstance(values, dict) else {}).items()
            },
        }
    return {"kind": draft.kind} | {
        key: value for key, value in whole.items() if value not in (None, "", [])
    }


def _by_id(options: list[Any], wanted: object) -> Any:
    return next((one for one in options if str(one.id) == str(wanted)), None)
