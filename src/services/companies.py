from datetime import UTC, datetime, timedelta
from unicodedata import normalize
from uuid import UUID, uuid4

from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from src.database.engine import system
from src.database.models import Company, Invitation, Membership, Person
from src.exceptions.errors import (
    ApiError,
    Conflict,
    Forbidden,
    NotFound,
    Unavailable,
)
from src.schemas.accounts import (
    KINDS,
    CompanyChange,
    CompanyIn,
    InvitationIn,
    InvitationOut,
    Me,
    MyCompany,
    MyInvitation,
    NewInvitation,
    PersonOut,
    TeamOut,
)
from src.schemas.history import Action, Module
from src.services import (
    features,
    forms,
    free_companies,
    history,
    limits,
    notifications,
    plans,
    sso,
)
from src.services.access import Member, User
from src.utils.enums import Role
from src.utils.rate_limits import consume
from src.utils.secrets import hash_of, new_secret

INVITATION_DAYS = 7


async def about(user: User) -> Me:
    companies, invitations, deleted = [], [], []
    free_kinds: list[str] = []
    open_ones: list[tuple[Company, Role]] = []
    if not user.must_confirm_email:
        async with system() as db:
            mine = await db.execute(
                select(Membership.role, Company)
                .join(Company, Company.id == Membership.company_id)
                .where(Membership.person_id == user.id)
                .order_by(Company.name)
            )
            free_kinds = await _free_kinds(db, user)
            for role, company in mine:
                if not company.deleted_at:
                    open_ones.append((company, role))
                elif role == Role.ADMIN:
                    deleted.append(_my_company(company, role))
            # Without emails nobody proved to have this address, so an invitation only
            # opens by its link
            if await features.has(user.email, features.EMAILS):
                waiting = await db.execute(
                    select(Invitation, Company.name, Person.name)
                    .join(Company, Company.id == Invitation.company_id)
                    .join(Person, Person.id == Invitation.invited_by)
                    .where(
                        Invitation.email == user.email,
                        Company.deleted_at.is_(None),
                        _still_works(),
                    )
                )
                invitations = [
                    MyInvitation(
                        id=one.id, company_name=company, role=one.role, invited_by=who
                    )
                    for one, company, who in waiting
                ]
    for company, role in open_ones:
        companies.append(await _with_state(company, role, user.email))
    return Me(
        id=user.id,
        name=user.name,
        email=user.email,
        must_confirm_email=user.must_confirm_email,
        features=sorted(await features.active(user.email)),
        companies=companies,
        invitations=invitations,
        deleted_companies=deleted,
        free_kinds=free_kinds,
        limits=await limits.current(),
        visit=user.visit,
    )


async def _free_kinds(db: AsyncSession, user: User) -> list[str]:
    if not await plans.is_on(user.email):
        return list(KINDS)
    return await free_companies.left(db, user.id)


def _my_company(company: Company, role: str) -> MyCompany:
    return MyCompany(
        id=company.id,
        kind=company.kind,
        tax_id=company.tax_id if role == Role.ADMIN else "",
        name=company.name,
        phone=company.phone,
        city=company.city,
        color=company.color,
        currency=company.currency,
        role=Role(role),
        suspended=company.suspended_at is not None,
        needs_plan=company.needs_plan,
    )


async def create(user: User, new: CompanyIn) -> MyCompany:
    await consume("company", user.id)
    values = new.model_dump(
        exclude={
            "template",
            "first_form",
            "invite_code",
            "browser",
            "screen",
            "with_plan",
        }
    )
    has_plans = await plans.is_on(user.email)
    allowed = None
    company = Company(**values, id=uuid4(), created_by=user.id)
    async with system() as db:
        if has_plans:
            await free_companies.wait_turn(db, user.id)
            is_free = await free_companies.is_left(db, user.id, new.kind)
            company.needs_plan = not is_free
            allowed = await plans.first_forms(company.needs_plan, new.with_plan)
        db.add(company)
        await db.flush()
        db.add(Membership(company_id=company.id, person_id=user.id, role=Role.ADMIN))
        forms.add_template(db, company.id, new.template, new.first_form, allowed)
        history.write(
            db,
            company.id,
            user.id,
            Module.SETTINGS,
            Action.CREATED,
            company.id,
            company.name,
        )
    if has_plans:
        await plans.register(company, user, new)
    return await _with_state(company, Role.ADMIN, user.email)


async def _with_state(company: Company, role: Role, email: str) -> MyCompany:
    one = _my_company(company, role)
    one.plan_state = await plans.state_of(company.id, company.needs_plan, email)
    return one


async def change(member: Member, new: CompanyChange) -> MyCompany:
    async with system() as db:
        company = await db.get_one(Company, member.company_id)
        values = new.model_dump(exclude_none=True)
        before = {name: getattr(company, name) for name in values}
        if values.get("kind", company.kind) != company.kind:
            await _change_kind(db, member, company, values["kind"])
        for field, value in values.items():
            setattr(company, field, value)
        for said in (before, values):
            # It can be of a person, and more people read the history
            if said.get("tax_id"):
                said["tax_id"] = _covered(said["tax_id"])
        if changed := history.changes(before, values):
            history.record(
                db,
                member,
                Module.SETTINGS,
                Action.CHANGED,
                company.id,
                company.name,
                changes=changed,
            )
    return await _with_state(company, member.role, member.email)


async def _change_kind(
    db: AsyncSession, member: Member, company: Company, kind: str
) -> None:
    """The same as creating one of this kind. Who already pays for it can always."""
    if company.needs_plan or not await plans.is_on(member.email):
        return
    await free_companies.wait_turn(db, company.created_by)
    if await free_companies.is_left(db, company.created_by, kind, besides=company.id):
        return
    now = await plans.known_plan(member)
    if not (now and now.is_paid):
        raise ApiError("This change needs a plan.", code="KIND_NEEDS_PLAN", status=409)
    company.needs_plan = True


def _covered(tax_id: str) -> str:
    """Only its end can be read."""
    return f"•••{tax_id[-2:]}"


def _require_name(company: Company, written: str) -> None:
    """Capitals and spaces don't matter: it is to be sure of which one it is."""
    if _plain(company.name) != _plain(written):
        raise ApiError("This is another name.", code="OTHER_NAME")


def _plain(name: str) -> str:
    return " ".join(normalize("NFKC", name).casefold().split())


async def remove(member: Member, name: str) -> None:
    """It stops opening for everyone, and its admins can still bring it back."""
    async with system() as db:
        company = await db.get_one(Company, member.company_id)
        _require_name(company, name)
        company.deleted_at = datetime.now(UTC)
        history.record(
            db,
            member,
            Module.SETTINGS,
            Action.DELETED,
            company.id,
            company.name,
        )


async def _deleted_of(db, user: User, company_id: UUID) -> Company:
    membership = await db.get(Membership, (company_id, user.id))
    company = await db.get(Company, company_id, with_for_update=True)
    is_admin = membership and membership.role == Role.ADMIN
    if not (company and company.deleted_at and is_admin):
        raise NotFound()
    return company


async def restore(user: User, company_id: UUID) -> MyCompany:
    async with system() as db:
        company = await _deleted_of(db, user, company_id)
        company.deleted_at = None
        history.write(
            db,
            company.id,
            user.id,
            Module.SETTINGS,
            Action.RESTORED,
            company.id,
            company.name,
        )
    return await _with_state(company, Role.ADMIN, user.email)


async def erase(user: User, company_id: UUID, name: str) -> None:
    """With everything that is of it, for good. The database deletes the rest."""
    async with system() as db:
        company = await _deleted_of(db, user, company_id)
        _require_name(company, name)
        await free_companies.remember_erased(db, company)
        await db.delete(company)


async def discard(member: Member) -> None:
    """It never opened, so there is nothing to bring back."""
    state = await plans.state_of(member.company_id, member.needs_plan, member.email)
    if state != "unpaid":
        raise Conflict("This one already began.", code="ALREADY_HAS_PLAN")

    async def close(at: datetime | None) -> None:
        async with system() as db:
            (await db.get_one(Company, member.company_id)).deleted_at = at

    # Closed first, so that no other page to pay can be opened meanwhile
    await close(datetime.now(UTC))
    try:
        await plans.close_checkout(member.company_id)
    except (ApiError, Unavailable):
        await close(None)
        raise
    async with system() as db:
        await db.delete(await db.get_one(Company, member.company_id))


async def current(member: Member) -> CompanyChange:
    async with system() as db:
        company = await db.get_one(Company, member.company_id)
        return CompanyChange(
            **{name: getattr(company, name) for name in CompanyChange.model_fields}
        )


async def team(member: Member) -> TeamOut:
    async with system() as db:
        people = await db.execute(
            select(
                Person.id,
                Person.name,
                Person.email,
                Person.seen_at,
                Membership.role,
                Membership.created_at.label("joined_at"),
            )
            .join(Membership, Membership.person_id == Person.id)
            .where(Membership.company_id == member.company_id)
            .order_by(Membership.created_at)
        )
        invitations = await db.scalars(
            select(Invitation)
            .where(Invitation.company_id == member.company_id, _still_works())
            .order_by(Invitation.created_at)
        )
        return TeamOut(
            people=[PersonOut.model_validate(person) for person in people],
            invitations=[InvitationOut.model_validate(one) for one in invitations],
        )


def require_above(member: Member, role: Role) -> None:
    """The admins take care of everyone, and managers only of the staff."""
    if member.role is Role.ADMIN:
        return
    if member.role is Role.MANAGER and role is Role.STAFF:
        return
    raise Forbidden()


async def _require_another_admin(db, member: Member, person_id: int) -> None:
    """A company always has someone to take care of it. The rows are locked, so two
    admins can't leave at the same time."""
    admins = await db.scalars(
        select(Membership.person_id)
        .where(
            Membership.company_id == member.company_id, Membership.role == Role.ADMIN
        )
        .with_for_update()
    )
    if set(admins) == {person_id}:
        raise ApiError("Someone has to stay as admin.", code="LAST_ADMIN")


async def invite(
    member: Member, new: InvitationIn, authorization: str
) -> NewInvitation:
    require_above(member, new.role)
    await consume("invite", member.company_id)
    secret, token_hash = new_secret()
    expires_at = datetime.now(UTC) + timedelta(days=INVITATION_DAYS)
    values = {
        "role": new.role,
        "token_hash": token_hash,
        "invited_by": member.person_id,
        "expires_at": expires_at,
    }
    allowed = await plans.limit(member, "people")
    async with system() as db:
        already = await db.scalar(
            select(Membership.role)
            .join(Person, Person.id == Membership.person_id)
            .where(
                Membership.company_id == member.company_id, Person.email == new.email
            )
        )
        if already:
            raise Conflict("They already have access.", code="ALREADY_IN")
        before = await db.scalar(
            select(Invitation.role).where(
                Invitation.company_id == member.company_id,
                Invitation.email == new.email,
            )
        )
        if before:
            require_above(member, Role(before))
        await plans.make_room(db, member.company_id, "people", allowed, email=new.email)
        # Inviting again gives another link, and the one before stops working
        invitation = await db.scalar(
            insert(Invitation)
            .values(id=uuid4(), company_id=member.company_id, email=new.email, **values)
            .on_conflict_do_update(
                index_elements=[Invitation.company_id, Invitation.email], set_=values
            )
            .returning(Invitation)
        )
        history.record(
            db,
            member,
            Module.TEAM,
            Action.INVITED,
            invitation.id,
            new.email,
            role=new.role,
        )
    path = f"/invite#token={secret}"
    emailed = False
    if await features.has(new.email, features.EMAILS):
        languages = await sso.languages_of([new.email], authorization)
        emailed = await notifications.tell_shared(
            to=new.email,
            from_name=member.name,
            kind="company",
            name=member.company_name,
            path=path,
            key=token_hash,
            language=languages.get(new.email) or "",
        )
    out = InvitationOut.model_validate(invitation)
    link = f"{notifications.Config.APP_URL}{path}"
    return NewInvitation(**out.model_dump(), link=link, emailed=emailed)


async def cancel_invitation(member: Member, invitation_id: UUID) -> None:
    async with system() as db:
        invitation = await db.get(Invitation, invitation_id)
        if not invitation or invitation.company_id != member.company_id:
            raise NotFound()
        require_above(member, Role(invitation.role))
        history.record(
            db,
            member,
            Module.TEAM,
            Action.CANCELLED,
            invitation.id,
            invitation.email,
            role=invitation.role,
        )
        await db.delete(invitation)


async def accept_link(user: User, token: str) -> UUID:
    return await _accept(user, Invitation.token_hash == hash_of(token))


async def accept(user: User, invitation_id: UUID) -> UUID:
    """The ones that `about` shows, without the link."""
    await features.require(user.email, features.EMAILS)
    return await _accept(user, Invitation.id == invitation_id)


async def _accept(user: User, which) -> UUID:
    async with system() as db:
        # Deleting is what uses it, so two at the same time can't both do it
        invitation = await db.scalar(
            delete(Invitation)
            .where(which, Invitation.email == user.email, _still_works())
            .returning(Invitation)
        )
        if not invitation:
            raise ApiError(
                "This invitation doesn't work with this account.",
                code="INVALID_INVITATION",
                status=404,
            )
        if not await db.get(Membership, (invitation.company_id, user.id)):
            # The plan can be another one since the invitation
            allowed = await plans.limit_of(invitation.company_id, user.email, "people")
            await plans.make_room(
                db, invitation.company_id, "people", allowed, with_invited=False
            )
        await db.execute(
            insert(Membership)
            .values(
                company_id=invitation.company_id,
                person_id=user.id,
                role=invitation.role,
            )
            .on_conflict_do_nothing()
        )
        inviter = await db.get_one(Person, invitation.invited_by)
        history.write(
            db,
            invitation.company_id,
            user.id,
            Module.TEAM,
            Action.JOINED,
            user.id,
            user.name,
            role=invitation.role,
            invited_by=inviter.name,
        )
        return invitation.company_id


async def change_role(member: Member, person_id: int, role: Role) -> None:
    async with system() as db:
        one = await db.get(Membership, (member.company_id, person_id))
        if not one:
            raise NotFound()
        if role is not Role.ADMIN:
            await _require_another_admin(db, member, person_id)
        if one.role != role:
            person = await db.get_one(Person, person_id)
            history.record(
                db,
                member,
                Module.TEAM,
                Action.CHANGED,
                person_id,
                person.name,
                changes=[history.change("role", one.role, role, kind="role")],
            )
        one.role = role


async def remove_person(member: Member, person_id: int) -> None:
    """What they wrote stays, as it is of the company. Anyone can leave."""
    async with system() as db:
        one = await db.get(Membership, (member.company_id, person_id))
        if not one:
            raise NotFound()
        if person_id != member.person_id:
            require_above(member, Role(one.role))
        await _require_another_admin(db, member, person_id)
        person = await db.get_one(Person, person_id)
        left = person_id == member.person_id
        history.record(
            db,
            member,
            Module.TEAM,
            Action.LEFT if left else Action.REMOVED,
            person_id,
            person.name,
            role=one.role,
        )
        await db.delete(one)


def _still_works():
    return Invitation.expires_at > func.now()
