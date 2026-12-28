from typing import Annotated

from fastapi import APIRouter, Depends

from src.schemas.plans import (
    CheckoutIn,
    Chosen,
    CouponIn,
    DeletedOut,
    Discount,
    GoTo,
    MyPlan,
    PackIn,
    PaymentOut,
    PlansOut,
)
from src.services import business, features, plans
from src.services.access import (
    CompanyAdmin,
    CurrentMember,
    CurrentUser,
    Member,
    count_change,
)

router = APIRouter(tags=["Plans"])
changes = [Depends(count_change)]


async def _with_plans(member: CurrentMember) -> Member:
    await features.require(member.email, features.PLANS)
    return member


async def _admin(member: CompanyAdmin) -> Member:
    await features.require(member.email, features.PLANS)
    return member


PlanMember = Annotated[Member, Depends(_with_plans)]
PlanAdmin = Annotated[Member, Depends(_admin)]
PATH = "/companies/{company_id}/plan"


@router.get("/plans")
async def get_plans(user: CurrentUser) -> PlansOut:
    await features.require(user.email, features.PLANS)
    return await plans.offered()


@router.get("/companies/{company_id}/plans")
async def get_plans_for(member: PlanMember) -> PlansOut:
    """Who has a plan sees the others in the currency that it pays with."""
    return await plans.offered(member.company_id)


@router.get(PATH)
async def get_plan(member: PlanMember) -> MyPlan:
    """The one that the company has, and how much of each limit it uses."""
    return await plans.of_company(member)


@router.get(PATH + "/payments")
async def get_payments(member: PlanAdmin) -> list[PaymentOut]:
    return await plans.payments(member)


@router.post(PATH + "/coupon", dependencies=changes)
async def check_coupon(member: PlanAdmin, new: CouponIn) -> Discount:
    return await plans.check_coupon(member, new)


@router.post(PATH + "/checkout", dependencies=changes)
async def checkout(member: PlanAdmin, new: CheckoutIn) -> GoTo:
    """Where to pay. The plan only begins after that."""
    return await plans.checkout(member, new)


@router.post(PATH + "/credits", dependencies=changes)
async def buy(member: PlanAdmin, new: PackIn) -> GoTo:
    return await plans.buy(member, new)


@router.post(PATH + "/portal", dependencies=changes)
async def portal(member: PlanAdmin) -> GoTo:
    """Where to change the card and see the receipts."""
    return await plans.portal(member)


@router.post(PATH + "/change", dependencies=changes)
async def change(member: PlanAdmin, new: Chosen) -> MyPlan:
    return await plans.change(member, "change", new)


@router.post(PATH + "/cancel", dependencies=changes)
async def cancel(member: PlanAdmin) -> MyPlan:
    return await plans.change(member, "cancel")


@router.post(PATH + "/resume", dependencies=changes)
async def resume(member: PlanAdmin) -> MyPlan:
    return await plans.change(member, "resume")


@router.post(PATH + "/start", dependencies=changes)
async def start(member: PlanAdmin) -> MyPlan:
    """Pays now, instead of when the trial ends."""
    return await plans.change(member, "start")


@router.get("/companies/{company_id}/deleted")
async def get_deleted(member: CurrentMember) -> list[DeletedOut]:
    """Services and expenses that can still come back, in every plan."""
    return await business.deleted(member)
