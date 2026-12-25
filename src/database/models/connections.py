"""Claude, Gemini and other apps that use the data of a company through MCP."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import ForeignKey, ForeignKeyConstraint, String, func
from sqlalchemy.orm import Mapped, mapped_column

from src.database.models.base import Base, WithId
from src.database.models.business import Json


class OAuthClient(Base):
    """An app that registered itself, as the MCP specification asks."""

    __tablename__ = "oauth_clients"

    id: Mapped[str] = mapped_column(String(100), primary_key=True)
    info: Mapped[dict] = mapped_column(Json)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class OAuthRequest(Base):
    """An app asked to connect. After the person says yes it becomes a code, which is
    used once."""

    __tablename__ = "oauth_requests"

    id_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    client_id: Mapped[str] = mapped_column(
        ForeignKey("oauth_clients.id", ondelete="CASCADE")
    )
    params: Mapped[dict] = mapped_column(Json)
    code_hash: Mapped[str | None] = mapped_column(String(64), unique=True)
    person_id: Mapped[int | None]
    company_id: Mapped[UUID | None]
    expires_at: Mapped[datetime]


class Connection(Base, WithId):
    __tablename__ = "connections"
    __table_args__ = (
        # Who leaves the company takes their connections with them
        ForeignKeyConstraint(
            ["company_id", "person_id"],
            ["memberships.company_id", "memberships.person_id"],
            ondelete="CASCADE",
        ),
    )

    company_id: Mapped[UUID]
    person_id: Mapped[int] = mapped_column(index=True)
    client_id: Mapped[str | None] = mapped_column(
        ForeignKey("oauth_clients.id", ondelete="CASCADE")
    )
    name: Mapped[str] = mapped_column(String(80))
    scopes: Mapped[list] = mapped_column(Json)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    used_at: Mapped[datetime | None]


class ConnectionToken(Base):
    __tablename__ = "connection_tokens"

    hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    connection_id: Mapped[UUID] = mapped_column(
        ForeignKey("connections.id", ondelete="CASCADE"), index=True
    )
    kind: Mapped[str] = mapped_column(String(7))
    expires_at: Mapped[datetime]
