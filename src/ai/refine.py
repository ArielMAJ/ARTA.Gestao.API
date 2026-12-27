"""
What is waiting for a yes, and the person asks to change with words. Nothing was saved,
so everything about it comes from the app, and is checked again like what is read.
"""

import json
from datetime import date
from typing import Any, Literal
from uuid import UUID

from pydantic import Field

from src.ai import calls, capture
from src.ai.assistant import Turn, work
from src.ai.models import File, Reply
from src.ai.office import Draft, Office
from src.database.models import Capture
from src.exceptions.errors import ApiError
from src.schemas.fields import Input
from src.services import credits, history
from src.services.access import Member

MAX_DRAFT = 30_000

READ_AGAIN = """\
Este registro já foi lido e ainda não foi salvo. A pessoa pediu um ajuste nele.

Registro atual:
{now}

Responda com um só registro, do mesmo `kind` (nunca "request"), completo: aplique o \
ajuste e repita sem mudar tudo o que não foi citado. O que a pessoa mandar tirar fica \
de fora. Não ponha em `unsure` o que ela acabou de dizer.

O ajuste: {asked}"""

PROPOSE_AGAIN = """\
Esta proposta foi preparada e ainda não foi confirmada:
{now}

Prepare-a de novo, completa, com a mesma ferramenta: tudo o que ela já mudava e mais o \
ajuste pedido agora. Não prepare nada além dela.

O ajuste: {asked}"""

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
    kind: Literal[
        "service",
        "expense",
        "partner",
        "category",
        "form",
        "field",
        "glossary",
        "company",
    ]
    fields: dict[str, Any] = Field(max_length=60)
    changes: list[dict[str, Any]] = Field([], max_length=200)
    by_hand: bool = False
    """The person is filling it in, in its own page. The AI didn't prepare it"""


async def refine(
    member: Member,
    draft: DraftIn,
    text: str,
    files: list[File],
    today: date,
    capture_id: UUID | None = None,
) -> Capture:
    async with credits.paid(member, await credits.action_of(files, alone="text")):
        office = await capture.office_of(member)
        drafts, heard = await prepare(member, draft, text, files, office, today)
        if not drafts:
            raise ApiError(code="NOTHING_FOUND", status=422)
        kind = files[0].mime.split("/")[0] if files else "text"
        return await capture.keep(member, kind, drafts, heard, capture_id)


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
    is_new = draft.kind in ("service", "expense") and not draft.fields.get("id")
    again = _read_again if is_new else _propose_again
    return await again(member, draft, asked, files, office, today)


async def _read_again(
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
    said = (FILL_IN if draft.by_hand else READ_AGAIN).format(now=now, asked=asked)
    found = await capture.read(ask, said, files, office, today)
    if draft.by_hand:
        records = [one for one in found.drafts if one.kind in ("service", "expense")]
        return [one for one in records if one.fields], found.heard
    for one in found.drafts:
        # It can also have been the wrong kind: "isso foi uma despesa"
        if one.kind in ("service", "expense"):
            if one.kind == draft.kind:
                one.changes = _differences(draft, one, office)
            return [one], found.heard
    return [], found.heard


async def _propose_again(
    member: Member,
    draft: DraftIn,
    asked: str,
    files: list[File],
    office: Office,
    today: date,
) -> tuple[list[Draft], str]:
    now = draft.model_dump_json(exclude={"by_hand"})
    if draft.by_hand and draft.kind in WHAT_IS_NEW and not draft.fields.get("id"):
        what, tool = WHAT_IS_NEW[draft.kind]
        said = CREATE.format(what=what, tool=tool, now=now, asked=asked)
    else:
        said = PROPOSE_AGAIN.format(now=now, asked=asked)
    reply, _, drafts = await work(
        member, office, [Turn(role="user", text=said)], files, today
    )
    same = [one for one in drafts if one.kind == draft.kind]
    known = draft.fields.get("id")
    if known:
        # Never something else in the place of what the person is looking at
        same = [one for one in same if str(one.fields.get("id")) == str(known)]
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


def _differences(draft: DraftIn, new: Draft, office: Office) -> list[dict[str, Any]]:
    """For the person to see all that is different, also what was lost."""
    before, after = (
        _said(draft.kind, fields, office) for fields in (draft.fields, new.fields)
    )
    return [
        history.change(name, old, now, label, kind)
        for name in dict.fromkeys([*before, *after])
        if (old := before.get(name, _NOTHING)[0])
        != (now := after.get(name, _NOTHING)[0])
        for _, label, kind in [after.get(name) or before[name]]
    ]


_NOTHING = (None, "", "text")


def _said(kind: str, fields: dict[str, Any], office: Office) -> dict[str, tuple]:
    def text(value: object) -> str | None:
        return str(value) if value not in (None, "", []) else None

    def own(name: str, type: str = "text") -> tuple:
        value = fields.get(name)
        if type == "money" and _is_number(value):
            value = f"{float(value):.2f}"
        return text(value), "", type

    if kind == "expense":
        labels = {one.key: one.label for one in office.categories}
        return {
            "category": (labels.get(str(fields.get("category"))), "", "text"),
            "amount": own("amount", "money"),
            "date": own("date", "date"),
            "description": own("description"),
            "supplier": own("supplier"),
            "paid": (bool(fields.get("paid", True)), "", "yes_no"),
        }
    form = _by_id(office.forms, fields.get("form_id"))
    partner = _by_id(office.partners, fields.get("partner_id"))
    values, extras = fields.get("values"), fields.get("extras")
    said = {
        "form": (form.name if form else None, "", "text"),
        "status": own("status", "status"),
        "date": own("date", "date"),
        "partner": (partner.name if partner else None, "", "text"),
        "agreed_total": own("agreed_total", "money"),
        "extras": (
            text(
                ", ".join(
                    f"{one.get('name')} {one.get('amount')}"
                    for one in (extras if isinstance(extras, list) else [])
                    if isinstance(one, dict)
                )
            ),
            "",
            "text",
        ),
        "notes": own("notes"),
    }
    values = values if isinstance(values, dict) else {}
    for field in form.fields if form else []:
        value = values.get(field.key)
        # "3.5" and "3.50" are the same price
        if field.type.is_number and value not in (None, ""):
            value = f"{float(value):g}" if _is_number(value) else str(value)
        elif not isinstance(value, bool):
            value = text(value)
        said[f"f_{field.key}"] = (value, field.label, field.type.value)
    return said


def _is_number(value: object) -> bool:
    try:
        float(str(value))
    except ValueError:
        return False
    return True
