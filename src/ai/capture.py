"""
From a photo, an audio or a text to services and expenses ready to confirm.

1. The model reads, with the fields that this company chose, and says what it isn't sure
   of.
2. The code checks what it read. The price rule works like the check digit of a number:
   when the prices, the quantities and the total are all written, they have to agree, so
   most of the misread digits show up.
3. Only when something doesn't agree, the model looks again, told exactly where.
4. What passes becomes a draft with the limits of the API. Nothing is saved until a
   person confirms it.
"""

import json
import re
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import select

from src.ai import calls, prompts, setup
from src.ai.models import File, Message, Reply
from src.ai.office import Draft, Office, Read, find_named, find_partner, short, simple
from src.ai.reading import SETUP_KINDS, Record, answer_schema, to_record
from src.database.engine import tenant
from src.database.models import Capture
from src.exceptions.errors import ApiError
from src.schemas.fields import reasonable_date
from src.schemas.forms import FieldType, FormOut, LineKind, read_value
from src.services import business, credits, forms, pricing
from src.services.access import Member
from src.utils.enums import Role, ServiceStatus

MAX_BYTES = 4 * 1024 * 1024
"""What a request can have on Vercel, with some room"""
MAX_TEXT = 20_000
MAX_RECORDS = 40

_SIGNATURES = (
    (re.compile(rb"\xff\xd8\xff"), "image/jpeg"),
    (re.compile(rb"\x89PNG\r\n\x1a\n"), "image/png"),
    (re.compile(rb"RIFF....WEBP", re.S), "image/webp"),
    (re.compile(rb"....ftyp(heic|heix|mif1|hevc)", re.S), "image/heic"),
    (re.compile(rb"RIFF....WAVE", re.S), "audio/wav"),
    (re.compile(rb"....ftyp", re.S), "audio/mp4"),
    (re.compile(rb"OggS"), "audio/ogg"),
    (re.compile(rb"ID3|\xff[\xfb\xf3\xf2]"), "audio/mpeg"),
    (re.compile(rb"\xff[\xf1\xf9]"), "audio/aac"),
)


def recognize(data: bytes) -> File:
    """By what is inside, as the name and the type that arrive can be anything."""
    for signature, mime in _SIGNATURES:
        if signature.match(data):
            return File(mime, data)
    raise ApiError("This kind of file can't be read.", code="BAD_FILE", status=415)


async def office_of(member: Member) -> Office:
    settings = await forms.settings(member)
    return Office(
        company=member.company_name,
        forms=[form for form in await forms.forms(member) if not form.archived],
        categories=[one for one in settings.categories if not one.archived],
        vocabulary=settings.vocabulary,
        partners=[p for p in await business.partners(member) if not p.archived_at],
        setups=_setups_of(member),
    )


def _setups_of(member: Member) -> tuple[str, ...]:
    if member.role is Role.ADMIN:
        return SETUP_KINDS
    return ("partner",) if member.role is Role.MANAGER else ()


def _money(value: float | None) -> str | None:
    if value is None:
        return None
    try:
        rounded = Decimal(str(value)).quantize(Decimal("0.01"))
    except InvalidOperation:
        return None
    return str(rounded) if 0 <= rounded <= 1_000_000 else None


def to_draft(record: Record, office: Office, today: date) -> Draft:
    """Checks one record, and fills in what the agreed rates already say."""
    if record.kind in office.setups:
        return setup.to_draft(Draft(record.kind, {}), record, office)
    draft = Draft("expense" if record.kind == "expense" else "service", {})
    draft.unsure = list(record.unsure)
    try:
        day = reasonable_date(date.fromisoformat(record.date))
        draft.fields["date"] = day.isoformat()
        if abs((today - day).days) > 366:
            draft.problems.append("DATE_FAR")
    except ValueError:
        draft.fields["date"] = today.isoformat()
        draft.problems.append("NO_DATE")
    if draft.kind == "expense":
        _fill_expense(draft, record, office)
    else:
        _fill_service(draft, record, office)
    draft.unsure = sorted(
        {"total" if name == "written_total" else name for name in draft.unsure}
    )
    return draft


def _fill_expense(draft: Draft, record: Record, office: Office) -> None:
    amount = _money(record.written_total)
    draft.written_total = amount
    keys = [category.key for category in office.categories]
    category = record.category if record.category in keys else keys[-1]
    if category != record.category:
        draft.unsure.append("category")
    draft.fields |= {
        "category": category,
        "amount": amount or "0",
        "description": short(record.description or record.notes, 200),
        "supplier": short(record.supplier, 120),
        "paid": record.status in (None, ServiceStatus.PAID, ServiceStatus.DONE),
    }
    if not amount or amount == "0.00":
        draft.problems.append("NO_AMOUNT")


def _fill_service(draft: Draft, record: Record, office: Office) -> None:
    form = find_named(record.form, office.forms, lambda f: f.name) or office.forms[0]
    if record.form and simple(record.form) != simple(form.name):
        draft.unsure.append("form_id")
    values: dict[str, Any] = {}
    notes = [short(record.notes, 1500)]
    known = {one.key for one in form.fields}
    # By its label, when the model didn't use the name
    by_label = {
        simple(key): value for key, value in record.values.items() if key not in known
    }
    for one in form.active:
        written = record.values.get(one.key, by_label.get(simple(one.label)))
        if written is None:
            continue
        try:
            value = read_value(one, _rounded(one.type, written))
            if value is not None:
                values[one.key] = value
        except ValueError as problem:
            # Kept where it can be seen, since the field doesn't take it
            notes.append(f"{one.label}: {short(str(written), 100)}")
            is_plate = str(problem) == "BAD_PLATE"
            draft.problems.append("BAD_PLATE" if is_plate else "PART_LEFT_OUT")
            draft.unsure.append(one.key)
    draft.fields |= {
        "form_id": str(form.id),
        "status": (record.status or ServiceStatus.DONE).value,
        "values": values,
        "extras": [
            {"name": short(extra.name, 60) or "?", "amount": amount}
            for extra in record.extras[:20]
            if (amount := _money(extra.amount))
        ],
        "notes": "\n".join(filter(None, notes))[:2000],
    }
    draft.is_bare = not values and not record.partner
    _use_rates(draft, record, office, form)
    # Zero is what comes when there isn't one
    _check_total(draft, form, _money(record.written_total or None))


def _rounded(kind: FieldType, value: Any) -> Any:
    """Models write 3.4000000001 sometimes."""
    if isinstance(value, float):
        return round(value, 2 if kind is FieldType.MONEY else 3)
    if kind.is_number or isinstance(value, bool):
        return value
    return str(value)


def _use_rates(draft: Draft, record: Record, office: Office, form: FormOut) -> None:
    values = draft.fields["values"]
    partner = find_partner(record.partner, office.partners)
    if partner:
        draft.fields["partner_id"] = str(partner.id)
        # What is written wins over what was agreed
        for key, value in partner.rates.get(form.id, {}).items():
            values.setdefault(key, value)
    elif record.partner and "particular" not in record.partner.casefold():
        draft.partner_name = short(record.partner, 80)
    for one in form.active:
        if one.default:
            values.setdefault(one.key, one.default)


def _calculate(draft: Draft, form: FormOut) -> Decimal:
    extras = [(one["name"], Decimal(one["amount"])) for one in draft.fields["extras"]]
    return pricing.total(pricing.price(form, draft.fields["values"], extras))


def _check_total(draft: Draft, form: FormOut, written: str | None) -> None:
    """The written total is the proof of the numbers around it."""
    draft.written_total = written
    calculated = _calculate(draft, form)
    if written is None:
        if not calculated:
            draft.problems.append("NO_AMOUNT")
        return
    if calculated == Decimal(written) or _find_quantity(draft, form, written):
        return
    values = draft.fields["values"]
    has_quantity = any(
        line.quantity in values and line.rate in values
        for line in form.lines
        if line.kind is LineKind.PER_UNIT
    )
    if has_quantity:
        draft.problems.append("TOTAL_DIFFERENT")
        return
    # Only a price was written, so it is a closed one. The extras are on top of it
    extras = sum((Decimal(one["amount"]) for one in draft.fields["extras"]), Decimal(0))
    agreed = Decimal(written) - extras
    draft.fields["agreed_total"] = str(agreed if agreed >= 0 else Decimal(written))


def _find_quantity(draft: Draft, form: FormOut, written: str) -> bool:
    """When only one quantity is missing, the total says which one it was."""
    values = draft.fields["values"]
    missing = [
        line
        for line in form.lines
        if line.kind is LineKind.PER_UNIT
        and line.quantity not in values
        and Decimal(str(values.get(line.rate or "", 0)))
    ]
    # With another one written, the difference can be a misread digit of that one
    if any(
        line.kind is LineKind.PER_UNIT and line.quantity in values
        for line in form.lines
    ):
        return False
    has_base = any(
        line.kind is LineKind.FIXED and line.amount in values for line in form.lines
    )
    if len(missing) != 1 or not has_base:
        return False
    [line] = missing
    left = Decimal(written) - _calculate(draft, form)
    quantity = left / Decimal(str(values[line.rate]))
    if left <= 0 or quantity != quantity.quantize(Decimal("0.1")):
        return False
    quantity += Decimal(str(values.get(line.included or "", 0)))
    before = dict(values)
    values[line.quantity] = f"{quantity.normalize():f}"
    if _calculate(draft, form) != Decimal(written):
        draft.fields["values"] = before
        return False
    draft.unsure.append(str(line.quantity))
    return True


def _explain(drafts: list[Draft], office: Office) -> str:
    """For the model to look again, with the numbers that don't agree."""
    by_id = {str(form.id): form for form in office.forms}
    problems = []
    for index, draft in enumerate(drafts, 1):
        if "TOTAL_DIFFERENT" in draft.problems:
            form = by_id[draft.fields["form_id"]]
            values = draft.fields["values"]
            used = [
                f"{one.label} {values[one.key]}"
                for one in form.active
                if one.key in values and any(one.key in x.uses for x in form.lines)
            ]
            problems.append(
                f"- Registro {index}: {', '.join(used)} dão "
                f"{_calculate(draft, form)}, mas o total escrito é "
                f"{draft.written_total}. Algum desses números foi lido errado."
            )
        if draft.is_bare:
            problems.append(
                f"- Registro {index}: só veio o valor. Falta quem pagou, o cliente, o "
                "veículo, o trajeto, as quantidades e os preços, se apareceram."
            )
        if "BAD_PLATE" in draft.problems:
            problems.append(f"- Registro {index}: a placa não tem o formato de uma.")
        if "DATE_FAR" in draft.problems:
            date_read = draft.fields["date"]
            problems.append(f"- Registro {index}: a data {date_read} é estranha.")
    return "\n".join(problems)


def _parse(reply: Reply) -> tuple[list[Record], str]:
    # Some answers come inside of a block of code
    found = re.search(r"\{.*\}", reply.text, re.S)
    try:
        answer = json.loads(found[0] if found else "")
        read = [to_record(one) for one in answer["records"] if isinstance(one, dict)]
        records = [record for record in read if record][:MAX_RECORDS]
        return records, short(str(answer.get("heard") or ""), MAX_TEXT)
    except (ValueError, KeyError, TypeError):
        raise ApiError(
            "It wasn't possible to read this.", code="UNREADABLE", status=422
        ) from None


async def read(ask, text: str, files: list[File], office: Office, today: date) -> Read:
    """Without the database, so that the evaluations use exactly this."""
    system = prompts.read_prompt(
        today,
        office.company,
        office.about,
        [one.name for one in office.partners],
        office.setups,
        office.shape,
    )
    question = Message("user", text or "Leia tudo o que está aqui.", tuple(files))
    # The names are in the prompt. With only a schema, what isn't required was left out
    reply = await ask(system, [question])
    try:
        records, heard = _parse(reply)
    except ApiError:
        schema = answer_schema(office.forms, office.categories, office.setups)
        records, heard = _parse(await ask(system, [question], schema=schema))
        return Read([to_draft(one, office, today) for one in records], heard, 2)
    drafts = [to_draft(one, office, today) for one in records]
    problems = _explain(drafts, office)
    if not problems:
        return Read(drafts, heard)

    repair = Message("user", prompts.REPAIR.format(problems=problems))
    try:
        again = await ask(system, [question, Message("model", reply.text), repair])
        second = [to_draft(one, office, today) for one in _parse(again)[0]]
    except ApiError:
        # The first one is still useful, and says what is wrong with it
        return Read(drafts, heard, 2)
    # It can also get worse, or forget some of them
    is_better = len(second) >= len(drafts) and _count(second) <= _count(drafts)
    return Read(second if is_better else drafts, heard, 2)


def _count(drafts: list[Draft]) -> int:
    return sum(len(draft.problems) + draft.is_bare for draft in drafts)


async def capture(
    member: Member,
    text: str,
    files: list[File],
    today: date,
    capture_id: UUID | None = None,
) -> Capture:
    async def ask(*args, **options) -> Reply:
        return await calls.generate(member, "capture", *args, **options)

    async with credits.paid(member, credits.action_of(files, alone="text")):
        found = await read(ask, text, files, await office_of(member), today)
        drafts = [draft for draft in found.drafts if draft.fields]
        if not drafts:
            raise ApiError(
                "There is no service or expense here.", code="NOTHING_FOUND", status=422
            )
        kind = files[0].mime.split("/")[0] if files else "text"
        return await keep(member, kind, drafts, found.heard, capture_id)


async def keep(
    member: Member,
    kind: str,
    drafts: list[Draft],
    heard: str = "",
    capture_id: UUID | None = None,
) -> Capture:
    """Remembers what was read, to compare with what the person saves."""
    # As the database will give them back
    values = json.loads(json.dumps([draft.as_json() for draft in drafts]))
    kept = Capture(
        id=capture_id or uuid4(),
        company_id=member.company_id,
        created_by=member.person_id,
        kind=kind,
        drafts=values,
        heard=heard,
    )
    async with tenant(member.company_id) as db:
        db.add(kept)
    return kept


async def find(member: Member, capture_id: UUID) -> Capture | None:
    """Only what this person sent."""
    async with tenant(member.company_id) as db:
        return await db.scalar(
            select(Capture).where(
                Capture.id == capture_id,
                Capture.company_id == member.company_id,
                Capture.created_by == member.person_id,
            )
        )
