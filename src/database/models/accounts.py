from datetime import date, datetime
from uuid import UUID

from sqlalchemy import (
    JSON,
    CheckConstraint,
    ForeignKey,
    Identity,
    String,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from src.database.models.base import Base, WithDates, WithId


class Person(Base):
    """Someone of ARTA.SSO who used this app. The password and the login stay there."""

    __tablename__ = "people"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=False)
    """The one of the SSO"""
    name: Mapped[str] = mapped_column(String(255))
    email: Mapped[str] = mapped_column(String(255), index=True)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    seen_at: Mapped[datetime] = mapped_column(server_default=func.now())
    login: Mapped[str | None] = mapped_column(String(64))
    """The hash of the last login, to know when there is a new one"""
    erased_kinds: Mapped[list[str]] = mapped_column(
        JSONB, default=list, server_default="[]"
    )
    """Of the free companies that this person created, and that don't exist any more"""


class Company(Base, WithId, WithDates):
    __tablename__ = "companies"

    kind: Mapped[str] = mapped_column(
        String(10), default="company", server_default="company"
    )
    """personal or company"""
    tax_id: Mapped[str] = mapped_column(String(40), default="", server_default="")
    """Of any country, only to identify it. More than one can have the same"""
    name: Mapped[str] = mapped_column(String(120))
    phone: Mapped[str] = mapped_column(String(30), default="")
    city: Mapped[str] = mapped_column(String(80), default="")
    color: Mapped[str] = mapped_column(String(10), default="blue")
    """The app takes the name and the color of the company"""
    currency: Mapped[str] = mapped_column(
        String(3), default="BRL", server_default="BRL"
    )
    created_by: Mapped[int] = mapped_column(ForeignKey("people.id"))
    suspended_at: Mapped[datetime | None]
    deleted_at: Mapped[datetime | None]
    """Its admins can still bring it back"""
    ai_daily_limit: Mapped[int | None]
    """Empty for the one of everybody"""
    needs_plan: Mapped[bool] = mapped_column(default=False, server_default="false")
    """It isn't the free one of who created it. Without a plan it is only to look"""


class CompanyPlan(Base):
    """
    The last answer of ARTA.Billing, so that the limits go on when it doesn't answer.
    The events that are older than its days end by themselves (migration 0008).
    """

    __tablename__ = "company_plans"

    company_id: Mapped[UUID] = mapped_column(
        ForeignKey("companies.id", ondelete="CASCADE"), primary_key=True
    )
    plan: Mapped[str] = mapped_column(String(40))
    limits: Mapped[dict] = mapped_column(JSONB)
    history_days: Mapped[int | None]
    before_days: Mapped[int | None]
    """The ones of the plan before, which go on for 14 days when they become fewer"""
    lowered_at: Mapped[datetime | None]
    checked_at: Mapped[datetime]
    is_paid: Mapped[bool] = mapped_column(default=False, server_default="false")
    """Also in a trial, or with a payment that is late"""
    began_at: Mapped[datetime | None]
    """The first time that it had a plan that is paid"""


class Membership(Base):
    __tablename__ = "memberships"
    __table_args__ = (CheckConstraint("role IN ('admin', 'manager', 'staff')"),)

    company_id: Mapped[UUID] = mapped_column(
        ForeignKey("companies.id", ondelete="CASCADE"), primary_key=True
    )
    person_id: Mapped[int] = mapped_column(
        ForeignKey("people.id", ondelete="CASCADE"), primary_key=True, index=True
    )
    role: Mapped[str] = mapped_column(String(10))
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class Invitation(Base, WithId):
    __tablename__ = "invitations"
    __table_args__ = (
        UniqueConstraint("company_id", "email"),
        CheckConstraint("role IN ('admin', 'manager', 'staff')"),
    )

    company_id: Mapped[UUID] = mapped_column(
        ForeignKey("companies.id", ondelete="CASCADE"), index=True
    )
    email: Mapped[str] = mapped_column(String(255), index=True)
    role: Mapped[str] = mapped_column(String(10))
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    invited_by: Mapped[int] = mapped_column(ForeignKey("people.id"))
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    expires_at: Mapped[datetime]


class PlatformVisit(Base):
    """Who took care of the platform looked at a company, when their own login opened
    them all. Now the visits come from the backoffice, and are in the history of the
    company. Nothing is written here anymore, and what there is stays as a record."""

    __tablename__ = "platform_visits"

    company_id: Mapped[UUID] = mapped_column(
        ForeignKey("companies.id", ondelete="CASCADE"), primary_key=True
    )
    person_id: Mapped[int] = mapped_column(ForeignKey("people.id"), primary_key=True)
    day: Mapped[date] = mapped_column(primary_key=True)


class PlatformLimits(Base):
    """The last line is the one that is used."""

    __tablename__ = "platform_limits"

    id: Mapped[int] = mapped_column(Identity(), primary_key=True)
    values: Mapped[dict] = mapped_column(JSON)
    changed_by: Mapped[int | None] = mapped_column(ForeignKey("people.id"))
    """Of when they were changed in the app"""
    by: Mapped[str | None] = mapped_column(String(60))
    """The ARTA account that changed them in the backoffice"""
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
