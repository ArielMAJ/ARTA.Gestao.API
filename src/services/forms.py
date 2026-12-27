"""The forms and settings of each company. Everyone inside reads them, to fill them in.
Only its admins change them."""

from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from src.database.engine import tenant
from src.database.models import Form, Settings
from src.exceptions.errors import ApiError, Conflict, NotFound
from src.schemas.forms import (
    Category,
    FormField,
    FormFields,
    FormIn,
    FormOut,
    SettingsIn,
    SettingsOut,
)
from src.schemas.history import Action, Module
from src.services import history, plans
from src.services.access import Member
from src.services.templates import TEMPLATES

MAX_FORMS = 30
"""Also in the largest plan"""


def fields_of(form: Form) -> FormFields:
    return FormFields(fields=form.fields, lines=form.lines)


def add_template(
    db: AsyncSession,
    company_id: UUID,
    name: str,
    first: str = "",
    allowed: int | None = None,
) -> None:
    """When the plan doesn't allow all of its forms, `first` is the one that stays, and
    the others are put away, to come back with another plan."""
    template = TEMPLATES[name]
    names = sorted((form.name for form in template.forms), key=lambda one: one != first)
    in_use = names if allowed is None else names[: max(1, allowed)]
    for position, form in enumerate(template.forms):
        db.add(
            Form(
                id=uuid4(),
                company_id=company_id,
                position=position,
                archived=form.name not in in_use,
                **form.model_dump(mode="json"),
            )
        )
    db.add(
        Settings(
            company_id=company_id,
            vocabulary=template.vocabulary,
            categories=[one.model_dump() for one in template.categories],
        )
    )


async def forms(member: Member) -> list[FormOut]:
    async with tenant(member.company_id) as db:
        found = await db.scalars(select(Form).order_by(Form.position, Form.created_at))
        return [FormOut.model_validate(form) for form in found]


async def find(db: AsyncSession, form_id: UUID) -> Form:
    form = await db.scalar(select(Form).where(Form.id == form_id))
    if not form:
        raise NotFound()
    return form


async def save(member: Member, new: FormIn, form_id: UUID | None = None) -> FormOut:
    values = new.model_dump(mode="json")
    allowed = None if form_id else await plans.limit(member, "forms")
    try:
        async with tenant(member.company_id) as db:
            if form_id:
                form = await find(db, form_id)
                values["fields"] = _keep_what_was_used(form, new)
                changed = _changes(form, values)
                for name, value in values.items():
                    setattr(form, name, value)
                if changed is not None:
                    history.record(
                        db,
                        member,
                        Module.FORMS,
                        Action.CHANGED,
                        form.id,
                        form.name,
                        changes=changed,
                    )
            else:
                await plans.make_room(db, member.company_id, "forms", allowed)
                count = len((await db.scalars(select(Form.id))).all())
                if count >= MAX_FORMS:
                    raise ApiError("There are too many forms.", code="TOO_MANY_FORMS")
                form = Form(
                    id=uuid4(),
                    company_id=member.company_id,
                    position=count,
                    archived=False,
                    **values,
                )
                db.add(form)
                history.record(
                    db, member, Module.FORMS, Action.CREATED, form.id, form.name
                )
            await db.flush()
            return FormOut.model_validate(form)
    except IntegrityError:
        raise Conflict("There is one with this name.", code="NAME_IN_USE") from None


def _keep_what_was_used(form: Form, new: FormIn) -> list[dict]:
    """
    A field that leaves the form is only put away, so that the services that have it
    still show it with its name. One that stays can't become of another type, as what is
    written in it could stop making sense.
    """
    before = {field["key"]: FormField(**field) for field in form.fields}
    now = {field.key: field for field in new.fields}
    for key, field in now.items():
        if key in before and before[key].type != field.type:
            raise ApiError(
                "Make another field to change its type.",
                code="FIELD_TYPE_CHANGED",
                fields={key: "FIELD_TYPE_CHANGED"},
            )
    gone = [
        field.model_copy(update={"archived": True, "required": False})
        for key, field in before.items()
        if key not in now
    ]
    return [field.model_dump(mode="json") for field in [*new.fields, *gone]]


def _changes(form: Form, values: dict) -> list[dict] | None:
    """Which fields came, left or have another name. None when nothing changed."""
    if all(getattr(form, name) == value for name, value in values.items()):
        return None
    old = {one["key"]: one["label"] for one in form.fields if not one.get("archived")}
    new = {
        one["key"]: one["label"] for one in values["fields"] if not one.get("archived")
    }
    changed = [
        history.change("field", old.get(key), new.get(key))
        for key in dict.fromkeys([*old, *new])
        if old.get(key) != new.get(key)
    ]
    if form.name != values["name"]:
        changed.insert(0, history.change("name", form.name, values["name"]))
    return changed


async def archive(member: Member, form_id: UUID, archived: bool) -> None:
    """It can't be used for new services, and the old ones stay as they are."""
    allowed = None if archived else await plans.limit(member, "forms")
    async with tenant(member.company_id) as db:
        form = await find(db, form_id)
        if form.archived and not archived:
            await plans.make_room(db, member.company_id, "forms", allowed)
        if archived:
            in_use = await db.scalars(
                select(Form.id).where(Form.id != form_id, ~Form.archived)
            )
            if not in_use.first():
                raise ApiError("One form has to stay.", code="LAST_FORM")
        if form.archived is not archived:
            form.archived = archived
            action = Action.DELETED if archived else Action.RESTORED
            history.record(db, member, Module.FORMS, action, form.id, form.name)


async def settings(member: Member) -> SettingsOut:
    async with tenant(member.company_id) as db:
        return SettingsOut.model_validate(await _settings(db))


async def _settings(db: AsyncSession) -> Settings:
    found = await db.scalar(select(Settings))
    if not found:
        raise NotFound()
    return found


async def change_settings(member: Member, new: SettingsIn) -> SettingsOut:
    async with tenant(member.company_id) as db:
        found = await _settings(db)
        keys = {category.key for category in new.categories}
        gone = [
            {**category, "archived": True}
            for category in found.categories
            if category["key"] not in keys
        ]
        before = found.categories, found.vocabulary
        found.categories = [one.model_dump() for one in new.categories] + gone
        found.vocabulary = new.vocabulary
        changed = _settings_changes(before, (found.categories, found.vocabulary))
        if changed:
            history.record(db, member, Module.SETTINGS, Action.CHANGED, changes=changed)
        return SettingsOut.model_validate(found)


def _settings_changes(before: tuple, after: tuple) -> list[dict]:
    old, new = (
        {one["key"]: one["label"] for one in categories if not one.get("archived")}
        for categories in (before[0], after[0])
    )
    changed = [
        history.change("category", old.get(key), new.get(key))
        for key in dict.fromkeys([*old, *new])
        if old.get(key) != new.get(key)
    ]
    if before[1] != after[1]:
        changed.append(history.change("vocabulary", None, None))
    return changed


async def category_labels(db: AsyncSession) -> dict[str, str]:
    return {one["key"]: one["label"] for one in (await _settings(db)).categories}


async def category_name(db: AsyncSession, key: str) -> str:
    for category in (await _settings(db)).categories:
        if category["key"] == key:
            return category["label"]
    return key


async def require_category(db: AsyncSession, key: str) -> None:
    categories = [Category(**one) for one in (await _settings(db)).categories]
    if key not in {category.key for category in categories}:
        raise ApiError(
            "There is no such category.",
            code="WRONG_INPUT",
            status=422,
            fields={"category": "BAD_CHOICE"},
        )
