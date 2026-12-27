"""What each person talked about with the assistant. Nobody else reads it."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import ForeignKey, ForeignKeyConstraint, Index, String, Text, func
from sqlalchemy import UniqueConstraint as Unique
from sqlalchemy.orm import Mapped, mapped_column

from src.database.models.base import Base, OfCompany, WithId
from src.database.models.business import Json


class Chat(Base, WithId, OfCompany):
    __tablename__ = "chats"
    __table_args__ = (
        # Who leaves the company takes their conversations with them
        ForeignKeyConstraint(
            ["company_id", "person_id"],
            ["memberships.company_id", "memberships.person_id"],
            ondelete="CASCADE",
        ),
        Index("ix_chats_of_person", "company_id", "person_id", "updated_at"),
    )

    person_id: Mapped[int]
    title: Mapped[str] = mapped_column(String(80))
    about: Mapped[str] = mapped_column(String(60), default="", server_default="")
    """The page where it began, such as `expenses/{id}`. It never changes"""
    about_name: Mapped[str] = mapped_column(String(120), default="", server_default="")
    """What was open there, as the person saw it"""
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now())
    """Of its last message, and not of a new name"""


class ChatMessage(Base, WithId, OfCompany):
    """The files aren't kept, only how many there were."""

    __tablename__ = "chat_messages"
    __table_args__ = (Unique("chat_id", "position"),)

    chat_id: Mapped[UUID] = mapped_column(ForeignKey("chats.id", ondelete="CASCADE"))
    position: Mapped[int]
    role: Mapped[str] = mapped_column(String(5))
    text: Mapped[str] = mapped_column(Text, default="")
    files: Mapped[int] = mapped_column(default=0)
    state: Mapped[str] = mapped_column(String(7), default="done")
    """writing, done or failed"""
    problem: Mapped[str | None] = mapped_column(String(40))
    used: Mapped[list] = mapped_column(Json, default=list)
    capture_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("captures.id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now())
    """While it is being written, the last time that someone was writing it"""
