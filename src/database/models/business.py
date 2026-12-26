from datetime import date, datetime
from decimal import Decimal
from uuid import UUID

from sqlalchemy import (
    JSON,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from src.database.models.base import Base, OfCompany, WithDates, WithId

Json = JSON().with_variant(JSONB(), "postgresql")
Money = Numeric(12, 2)


class Form(Base, WithId, WithDates, OfCompany):
    """A type of service: what is written about it, and how its price is made."""

    __tablename__ = "forms"
    __table_args__ = (
        UniqueConstraint("company_id", "name"),
        # Lets the services point at it together with the company
        UniqueConstraint("company_id", "id"),
    )

    name: Mapped[str] = mapped_column(String(40))
    icon: Mapped[str] = mapped_column(String(30))
    fields: Mapped[list] = mapped_column(Json)
    lines: Mapped[list] = mapped_column(Json)
    position: Mapped[int] = mapped_column(default=0)
    archived: Mapped[bool] = mapped_column(default=False)


class Settings(Base, OfCompany):
    __tablename__ = "settings"

    company_id: Mapped[UUID] = mapped_column(
        ForeignKey("companies.id", ondelete="CASCADE"), primary_key=True
    )
    categories: Mapped[list] = mapped_column(Json)
    vocabulary: Mapped[str] = mapped_column(String(4000), default="")


class Partner(Base, WithId, WithDates, OfCompany):
    """Who pays for the services: an insurer, a rental company, a garage. `rates` is the
    table that was agreed with it, by form and field."""

    __tablename__ = "partners"
    __table_args__ = (
        UniqueConstraint("company_id", "name"),
        # Lets the services point at it together with the company
        UniqueConstraint("company_id", "id"),
    )

    name: Mapped[str] = mapped_column(String(80))
    contact: Mapped[str] = mapped_column(String(120), default="")
    notes: Mapped[str] = mapped_column(String(500), default="")
    rates: Mapped[dict] = mapped_column(Json, default=dict)
    archived_at: Mapped[datetime | None]


class Service(Base, WithId, WithDates, OfCompany):
    __tablename__ = "services"
    __table_args__ = (
        UniqueConstraint("company_id", "id"),
        # A partner of another company can't be used, not even by mistake
        ForeignKeyConstraint(
            ["company_id", "partner_id"], ["partners.company_id", "partners.id"]
        ),
        Index("ix_services_company_date", "company_id", "date"),
        ForeignKeyConstraint(
            ["company_id", "form_id"], ["forms.company_id", "forms.id"]
        ),
    )

    created_by: Mapped[int] = mapped_column(ForeignKey("people.id"))
    form_id: Mapped[UUID] = mapped_column(index=True)
    partner_id: Mapped[UUID | None]
    status: Mapped[str] = mapped_column(String(12))
    date: Mapped[date]
    values: Mapped[dict] = mapped_column(Json, default=dict)
    """By the key of each field of the form"""
    extras: Mapped[list] = mapped_column(Json, default=list)
    """`[{"name": "Patins", "amount": "250.00"}]`"""
    agreed_total: Mapped[Decimal | None] = mapped_column(Money)
    """A closed price, in the place of the lines of the form"""
    lines: Mapped[list] = mapped_column(Json, default=list)
    """The bill as it was made. Changing the form later doesn't change it"""
    total: Mapped[Decimal] = mapped_column(Money)
    notes: Mapped[str] = mapped_column(String(2000), default="")
    search: Mapped[str] = mapped_column(Text, default="")
    """Everything written in it, to be found"""

    source: Mapped[str] = mapped_column(String(10), default="manual")
    deleted_at: Mapped[datetime | None]


class ServiceShare(Base, OfCompany):
    __tablename__ = "service_shares"
    __table_args__ = (
        ForeignKeyConstraint(
            ["company_id", "service_id"],
            ["services.company_id", "services.id"],
            ondelete="CASCADE",
        ),
        # Leaving the company takes away what was shared
        ForeignKeyConstraint(
            ["company_id", "person_id"],
            ["memberships.company_id", "memberships.person_id"],
            ondelete="CASCADE",
        ),
    )

    service_id: Mapped[UUID] = mapped_column(primary_key=True)
    person_id: Mapped[int] = mapped_column(primary_key=True)


class Expense(Base, WithId, WithDates, OfCompany):
    __tablename__ = "expenses"
    __table_args__ = (Index("ix_expenses_company_date", "company_id", "date"),)

    created_by: Mapped[int] = mapped_column(ForeignKey("people.id"))
    category: Mapped[str] = mapped_column(String(40))
    date: Mapped[date]
    amount: Mapped[Decimal] = mapped_column(Money)
    description: Mapped[str] = mapped_column(String(200), default="")
    supplier: Mapped[str] = mapped_column(String(120), default="")
    paid: Mapped[bool] = mapped_column(default=True)
    source: Mapped[str] = mapped_column(String(10), default="manual")
    deleted_at: Mapped[datetime | None]


class Event(Base, WithId, OfCompany):
    """What someone of the company did. Nobody can change or delete one: the role that
    writes them only has permission to add."""

    __tablename__ = "events"
    __table_args__ = (Index("ix_events_company_created", "company_id", "created_at"),)

    person_id: Mapped[int] = mapped_column(ForeignKey("people.id"))
    module: Mapped[str] = mapped_column(String(12))
    action: Mapped[str] = mapped_column(String(10))
    target_id: Mapped[str] = mapped_column(String(64), default="")
    target: Mapped[str] = mapped_column(String(200), default="")
    """Its name at that time"""
    details: Mapped[dict] = mapped_column(Json, default=dict)
    source: Mapped[str] = mapped_column(String(10), default="manual")
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class Capture(Base, WithId, OfCompany):
    """What the AI read in a photo, an audio or a text. The file itself isn't kept."""

    __tablename__ = "captures"

    created_by: Mapped[int] = mapped_column(ForeignKey("people.id"))
    kind: Mapped[str] = mapped_column(String(10))
    drafts: Mapped[list] = mapped_column(Json, default=list)
    heard: Mapped[str] = mapped_column(Text, server_default="", default="")
    settled: Mapped[dict] = mapped_column(Json, server_default="{}", default=dict)
    """What was done with each draft, by its position: saved or left"""
    created_at: Mapped[datetime] = mapped_column(server_default=func.now(), index=True)


class CaptureReview(Base, OfCompany):
    """Which fields someone had to correct. It is how the quality is measured in real
    use, and it has only their names, never what was written."""

    __tablename__ = "capture_reviews"

    capture_id: Mapped[UUID] = mapped_column(
        ForeignKey("captures.id", ondelete="CASCADE"), primary_key=True
    )
    position: Mapped[int] = mapped_column(primary_key=True)
    read: Mapped[list] = mapped_column(Json)
    corrected: Mapped[list] = mapped_column(Json)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class AiCall(Base, WithId, OfCompany):
    """One request to a model: what it cost, how long it took and how it ended."""

    __tablename__ = "ai_calls"

    person_id: Mapped[int] = mapped_column(ForeignKey("people.id"))
    task: Mapped[str] = mapped_column(String(12))
    model: Mapped[str] = mapped_column(String(80))
    ok: Mapped[bool]
    used_fallback: Mapped[bool] = mapped_column(default=False)
    input_tokens: Mapped[int] = mapped_column(default=0)
    output_tokens: Mapped[int] = mapped_column(default=0)
    cost_usd: Mapped[Decimal] = mapped_column(Numeric(10, 6), default=0)
    milliseconds: Mapped[int] = mapped_column(default=0)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now(), index=True)
