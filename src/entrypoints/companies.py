from uuid import UUID

from fastapi import APIRouter, Depends

from src.schemas.accounts import (
    CompanyDeletion,
    CompanyDetails,
    CompanyIn,
    InvitationIn,
    Me,
    MyCompany,
    NewInvitation,
    RoleIn,
    TeamOut,
    TokenIn,
)
from src.schemas.forms import Category, FormIn, FormOut, SettingsIn, SettingsOut
from src.services import companies, features, forms
from src.services.access import (
    AnyUser,
    Authorization,
    CompanyAdmin,
    CurrentMember,
    CurrentUser,
    FullMember,
    count_change,
)

router = APIRouter(tags=["Companies"])
changes = [Depends(count_change)]


@router.get("/features")
async def get_features() -> list[str]:
    """For who didn't log in: the ones that at least some people have."""
    return sorted(await features.active())


@router.get("/me")
async def me(user: AnyUser) -> Me:
    return await companies.about(user)


@router.post("/companies", status_code=201, dependencies=changes)
async def create_company(user: CurrentUser, new: CompanyIn) -> MyCompany:
    return await companies.create(user, new)


@router.put("/companies/{company_id}", dependencies=changes)
async def change_company(member: CompanyAdmin, new: CompanyDetails) -> MyCompany:
    return await companies.change(member, new)


@router.post("/companies/{company_id}/delete", status_code=204, dependencies=changes)
async def delete_company(member: CompanyAdmin, confirmation: CompanyDeletion) -> None:
    await companies.remove(member, confirmation.name)


@router.post("/companies/{company_id}/discard", status_code=204, dependencies=changes)
async def discard_company(member: CompanyAdmin) -> None:
    """One that was waiting for a plan, and never had it."""
    await companies.discard(member)


@router.post("/companies/{company_id}/restore", dependencies=changes)
async def restore_company(user: CurrentUser, company_id: UUID) -> MyCompany:
    return await companies.restore(user, company_id)


@router.post("/companies/{company_id}/erase", status_code=204, dependencies=changes)
async def erase_company(
    user: CurrentUser, company_id: UUID, confirmation: CompanyDeletion
) -> None:
    """One that was already deleted, for good."""
    await companies.erase(user, company_id, confirmation.name)


@router.get("/companies/{company_id}/team")
async def get_team(member: FullMember) -> TeamOut:
    return await companies.team(member)


@router.post(
    "/companies/{company_id}/invitations", status_code=201, dependencies=changes
)
async def invite(
    member: FullMember, new: InvitationIn, authorization: Authorization
) -> NewInvitation:
    return await companies.invite(member, new, authorization)


@router.delete(
    "/companies/{company_id}/invitations/{invitation_id}",
    status_code=204,
    dependencies=changes,
)
async def cancel_invitation(member: FullMember, invitation_id: UUID) -> None:
    await companies.cancel_invitation(member, invitation_id)


@router.put(
    "/companies/{company_id}/team/{person_id}", status_code=204, dependencies=changes
)
async def change_role(member: CompanyAdmin, person_id: int, new: RoleIn) -> None:
    await companies.change_role(member, person_id, new.role)


@router.delete(
    "/companies/{company_id}/team/{person_id}", status_code=204, dependencies=changes
)
async def remove_person(member: CurrentMember, person_id: int) -> None:
    await companies.remove_person(member, person_id)


@router.post("/invitations/accept", dependencies=changes)
async def accept_link(user: CurrentUser, link: TokenIn) -> dict[str, UUID]:
    return {"company_id": await companies.accept_link(user, link.token)}


@router.post("/invitations/{invitation_id}/accept", dependencies=changes)
async def accept(user: CurrentUser, invitation_id: UUID) -> dict[str, UUID]:
    return {"company_id": await companies.accept(user, invitation_id)}


# What each company chose to write down


@router.get("/companies/{company_id}/forms")
async def get_forms(member: CurrentMember) -> list[FormOut]:
    return await forms.forms(member)


@router.post("/companies/{company_id}/forms", status_code=201, dependencies=changes)
async def create_form(member: CompanyAdmin, new: FormIn) -> FormOut:
    return await forms.save(member, new)


@router.put("/companies/{company_id}/forms/{form_id}", dependencies=changes)
async def change_form(member: CompanyAdmin, form_id: UUID, new: FormIn) -> FormOut:
    return await forms.save(member, new, form_id)


@router.post(
    "/companies/{company_id}/forms/{form_id}/archive",
    status_code=204,
    dependencies=changes,
)
async def archive_form(
    member: CompanyAdmin, form_id: UUID, archived: bool = True
) -> None:
    await forms.archive(member, form_id, archived)


@router.get("/companies/{company_id}/categories")
async def categories(member: CurrentMember) -> list[Category]:
    """Of the expenses. Everyone needs them, to write one down."""
    return (await forms.settings(member)).categories


@router.get("/companies/{company_id}/settings")
async def get_settings(member: CompanyAdmin) -> SettingsOut:
    return await forms.settings(member)


@router.put("/companies/{company_id}/settings", dependencies=changes)
async def change_settings(member: CompanyAdmin, new: SettingsIn) -> SettingsOut:
    return await forms.change_settings(member, new)
