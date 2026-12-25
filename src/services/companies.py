from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError

from src.database.engine import system
from src.database.models import Company, Invitation, Membership, Person, PlatformVisit
from src.exceptions.errors import ApiError, Conflict, Forbidden, NotFound
from src.schemas.accounts import (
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
    Visit,
)
from src.services import features, forms, notifications, sso
from src.services.access import Member, User
from src.utils.enums import Role
from src.utils.rate_limits import consume
from src.utils.secrets import hash_of, new_secret

INVITATION_DAYS = 7


async def about(user: User) -> Me:
    companies, invitations = [], []
    if not user.must_confirm_email:
        async with system() as db:
            mine = await db.execute(
                select(Membership.role, Company)
                .join(Company, Company.id == Membership.company_id)
                .where(Membership.person_id == user.id)
                .order_by(Company.name)
            )
            companies = [_my_company(company, role) for role, company in mine]
            # Without emails nobody proved to have this address, so an invitation only
            # opens by its link
            if await features.has(user.email, features.EMAILS):
                waiting = await db.execute(
                    select(Invitation, Company.name, Person.name)
                    .join(Company, Company.id == Invitation.company_id)
                    .join(Person, Person.id == Invitation.invited_by)
                    .where(Invitation.email == user.email, _still_works())
                )
                invitations = [
                    MyInvitation(
                        id=one.id, company_name=company, role=one.role, invited_by=who
                    )
                    for one, company, who in waiting
                ]
    return Me(
        id=user.id,
        name=user.name,
        email=user.email,
        is_admin=user.is_admin,
        must_confirm_email=user.must_confirm_email,
        features=sorted(await features.active(user.email)),
        companies=companies,
        invitations=invitations,
    )


def _my_company(company: Company, role: str) -> MyCompany:
    return MyCompany(
        id=company.id,
        cnpj=company.cnpj,
        name=company.name,
        phone=company.phone,
        city=company.city,
        color=company.color,
        role=Role(role),
        suspended=company.suspended_at is not None,
    )


async def create(user: User, new: CompanyIn) -> MyCompany:
    await consume("company", user.id)
    values = new.model_dump(exclude={"template"})
    company = Company(**values, id=uuid4(), created_by=user.id)
    try:
        async with system() as db:
            db.add(company)
            await db.flush()
            db.add(
                Membership(company_id=company.id, person_id=user.id, role=Role.ADMIN)
            )
            forms.add_template(db, company.id, new.template)
    except IntegrityError:
        raise Conflict(
            "This CNPJ is already registered. Ask who takes care of it to invite you.",
            code="CNPJ_IN_USE",
        ) from None
    return _my_company(company, Role.ADMIN)


async def change(member: Member, new: CompanyChange) -> MyCompany:
    async with system() as db:
        company = await db.get_one(Company, member.company_id)
        for field, value in new.model_dump().items():
            setattr(company, field, value)
    return _my_company(company, member.role)


async def remove(member: Member, cnpj: str) -> None:
    """With everything that is of it. The database deletes the rest."""
    async with system() as db:
        company = await db.get_one(Company, member.company_id)
        if company.cnpj != cnpj:
            raise ApiError("This is another CNPJ.", code="OTHER_CNPJ")
        await db.delete(company)


async def team(member: Member) -> TeamOut:
    async with system() as db:
        people = await db.execute(
            select(Person.id, Person.name, Person.email, Membership.role)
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


def _require_above(member: Member, role: Role) -> None:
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
    _require_above(member, new.role)
    await consume("invite", member.company_id)
    secret, token_hash = new_secret()
    expires_at = datetime.now(UTC) + timedelta(days=INVITATION_DAYS)
    values = {
        "role": new.role,
        "token_hash": token_hash,
        "invited_by": member.person_id,
        "expires_at": expires_at,
    }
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
            _require_above(member, Role(before))
        # Inviting again gives another link, and the one before stops working
        invitation = await db.scalar(
            insert(Invitation)
            .values(id=uuid4(), company_id=member.company_id, email=new.email, **values)
            .on_conflict_do_update(
                index_elements=[Invitation.company_id, Invitation.email], set_=values
            )
            .returning(Invitation)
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
        _require_above(member, Role(invitation.role))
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
        await db.execute(
            insert(Membership)
            .values(
                company_id=invitation.company_id,
                person_id=user.id,
                role=invitation.role,
            )
            .on_conflict_do_nothing()
        )
        return invitation.company_id


async def change_role(member: Member, person_id: int, role: Role) -> None:
    async with system() as db:
        one = await db.get(Membership, (member.company_id, person_id))
        if not one:
            raise NotFound()
        if role is not Role.ADMIN:
            await _require_another_admin(db, member, person_id)
        one.role = role


async def remove_person(member: Member, person_id: int) -> None:
    """What they wrote stays, as it is of the company. Anyone can leave."""
    async with system() as db:
        one = await db.get(Membership, (member.company_id, person_id))
        if not one:
            raise NotFound()
        if person_id != member.person_id:
            _require_above(member, Role(one.role))
        await _require_another_admin(db, member, person_id)
        await db.delete(one)


async def visits(member: Member) -> list[Visit]:
    """When someone who takes care of the platform looked at this company."""
    async with system() as db:
        rows = await db.execute(
            select(Person.name, PlatformVisit.day)
            .join(Person, Person.id == PlatformVisit.person_id)
            .where(PlatformVisit.company_id == member.company_id)
            .order_by(PlatformVisit.day.desc())
            .limit(50)
        )
        return [Visit(name=name, day=day) for name, day in rows]


def _still_works():
    return Invitation.expires_at > func.now()
