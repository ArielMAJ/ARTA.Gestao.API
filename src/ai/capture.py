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
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any
from uuid import UUID, uuid4

from src.ai import calls, prompts, setup
from src.ai.models import File, Message, Reply
from src.ai.reading import SETUP_KINDS, Record, answer_schema, to_record
from src.database.engine import tenant
from src.database.models import Capture
from src.exceptions.errors import ApiError
from src.schemas.business import PartnerOut
from src.schemas.fields import reasonable_date
from src.schemas.forms import Category, FieldType, FormOut, LineKind, read_value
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


@dataclass(frozen=True)
class Office:
    """What has to be known about a company to read what it writes."""

    company: str
    forms: list[FormOut]
    categories: list[Category]
    vocabulary: str
    partners: list[PartnerOut]
    setups: tuple[str, ...] = ()
    """What this person can change about how the company works"""

    @property
    def about(self) -> str:
        return prompts.about_business(self.forms, self.categories, self.vocabulary)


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


@dataclass
class Draft:
    kind: str
    fields: dict[str, Any]
    """Only what was read, in the names of the API"""
    unsure: list[str] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)
    """Codes, which the app says in the language of the person"""
    partner_name: str = ""
    """Written there and not registered yet"""
    written_total: str | None = None

    def as_json(self) -> dict[str, Any]:
        return self.__dict__.copy()


def _money(value: float | None) -> str | None:
    if value is None:
        return None
    try:
        rounded = Decimal(str(value)).quantize(Decimal("0.01"))
    except InvalidOperation:
        return None
    return str(rounded) if 0 <= rounded <= 1_000_000 else None


def _short(text: str, longest: int) -> str:
    return re.sub(r"[\0\ud800-\udfff]", "", text).strip()[:longest].strip()


def simple(name: str) -> str:
    return re.sub(r"[^a-z0-9à-ÿ]", "", name.casefold())


def find_named[T](name: str, options: list[T], name_of) -> T | None:
    """ "Seguros Norte Assistência" is the same as "seguros norte"."""
    wanted = simple(name)
    if not wanted:
        return None
    for option in options:
        if simple(name_of(option)) == wanted:
            return option
    close = [
        option
        for option in options
        if len(known := simple(name_of(option))) > 3
        and len(wanted) > 3
        and (known in wanted or wanted in known)
    ]
    return close[0] if len(close) == 1 else None


def find_partner(name: str, partners: list[PartnerOut]) -> PartnerOut | None:
    return find_named(name, partners, lambda partner: partner.name)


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
        "description": _short(record.description or record.notes, 200),
        "supplier": _short(record.supplier, 120),
        "paid": record.status in (None, ServiceStatus.PAID, ServiceStatus.DONE),
    }
    if not amount or amount == "0.00":
        draft.problems.append("NO_AMOUNT")


def _fill_service(draft: Draft, record: Record, office: Office) -> None:
    form = find_named(record.form, office.forms, lambda f: f.name) or office.forms[0]
    if record.form and simple(record.form) != simple(form.name):
        draft.unsure.append("form_id")
    values: dict[str, Any] = {}
    notes = [_short(record.notes, 1500)]
    for one in form.active:
        if one.key not in record.values:
            continue
        written = record.values[one.key]
        try:
            value = read_value(one, _rounded(one.type, written))
            if value is not None:
                values[one.key] = value
        except ValueError as problem:
            # Kept where it can be seen, since the field doesn't take it
            notes.append(f"{one.label}: {_short(str(written), 100)}")
            is_plate = str(problem) == "BAD_PLATE"
            draft.problems.append("BAD_PLATE" if is_plate else "PART_LEFT_OUT")
            draft.unsure.append(one.key)
    draft.fields |= {
        "form_id": str(form.id),
        "status": (record.status or ServiceStatus.DONE).value,
        "values": values,
        "extras": [
            {"name": _short(extra.name, 60) or "?", "amount": amount}
            for extra in record.extras[:20]
            if (amount := _money(extra.amount))
        ],
        "notes": "\n".join(filter(None, notes))[:2000],
    }
    _use_rates(draft, record, office, form)
    _check_total(draft, form, _money(record.written_total))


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
        draft.partner_name = _short(record.partner, 80)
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
        if "BAD_PLATE" in draft.problems:
            problems.append(f"- Registro {index}: a placa não tem o formato de uma.")
        if "DATE_FAR" in draft.problems:
            date_read = draft.fields["date"]
            problems.append(f"- Registro {index}: a data {date_read} é estranha.")
    return "\n".join(problems)


def _parse(reply: Reply) -> list[Record]:
    # Some answers come inside of a block of code
    found = re.search(r"\{.*\}", reply.text, re.S)
    try:
        records = json.loads(found[0] if found else "")["records"]
        read = [to_record(one) for one in records if isinstance(one, dict)]
        return [record for record in read if record][:MAX_RECORDS]
    except (ValueError, KeyError, TypeError):
        raise ApiError(
            "It wasn't possible to read this.", code="UNREADABLE", status=422
        ) from None


async def read(
    ask, text: str, files: list[File], office: Office, today: date
) -> tuple[list[Draft], int]:
    """Without the database, so that the evaluations use exactly this. Also says how
    many times the model was asked."""
    system = prompts.read_prompt(
        today,
        office.company,
        office.about,
        [one.name for one in office.partners],
        office.setups,
    )
    schema = answer_schema(office.forms, office.categories, office.setups)
    question = Message("user", text or "Leia tudo o que está aqui.", tuple(files))
    reply = await ask(system, [question], schema=schema)
    drafts = [to_draft(one, office, today) for one in _parse(reply)]
    problems = _explain(drafts, office)
    if not problems:
        return drafts, 1

    repair = Message("user", prompts.REPAIR.format(problems=problems))
    try:
        again = await ask(
            system, [question, Message("model", reply.text), repair], schema=schema
        )
        second = [to_draft(one, office, today) for one in _parse(again)]
    except ApiError:
        # The first one is still useful, and says what is wrong with it
        return drafts, 2
    # It can also get worse, or forget some of them
    is_better = len(second) >= len(drafts) and _count(second) <= _count(drafts)
    return (second if is_better else drafts), 2


def _count(drafts: list[Draft]) -> int:
    return sum(len(draft.problems) for draft in drafts)


async def capture(
    member: Member, text: str, files: list[File], today: date
) -> tuple[UUID, list[dict[str, Any]]]:
    async def ask(*args, **options) -> Reply:
        return await calls.generate(member, "capture", *args, **options)

    async with credits.paid(member, credits.action_of(files, alone="text")):
        drafts, _ = await read(ask, text, files, await office_of(member), today)
        drafts = [draft for draft in drafts if draft.fields]
        if not drafts:
            raise ApiError(
                "There is no service or expense here.", code="NOTHING_FOUND", status=422
            )
        kind = files[0].mime.split("/")[0] if files else "text"
        return await keep(member, kind, drafts)


async def keep(
    member: Member, kind: str, drafts: list[Draft]
) -> tuple[UUID, list[dict[str, Any]]]:
    """Remembers what was read, to compare with what the person saves."""
    # As the database will give them back
    values = json.loads(json.dumps([draft.as_json() for draft in drafts]))
    capture_id = uuid4()
    async with tenant(member.company_id) as db:
        db.add(
            Capture(
                id=capture_id,
                company_id=member.company_id,
                created_by=member.person_id,
                kind=kind,
                drafts=values,
            )
        )
    return capture_id, values
