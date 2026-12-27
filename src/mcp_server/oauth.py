"""
Lets Claude, Gemini and other apps ask for access, as the MCP specification says: they
register themselves, the person logs in to our app, chooses the company and what they
can do, and they get a token that only works here. Only hashes are kept.
"""

import time
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urlsplit
from uuid import UUID, uuid4

from mcp.server.auth.provider import (
    AccessToken,
    AuthorizationCode,
    AuthorizationParams,
    AuthorizeError,
    OAuthAuthorizationServerProvider,
    RefreshToken,
    RegistrationError,
    TokenError,
    construct_redirect_uri,
)
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken
from pydantic import AnyUrl
from sqlalchemy import delete, func, select, update

from src.config.env import Config
from src.database.engine import system
from src.database.models import (
    Connection,
    ConnectionToken,
    OAuthClient,
    OAuthRequest,
)
from src.exceptions.errors import NotFound
from src.mcp_server.tools import READ, WRITE
from src.schemas.history import Action, Module
from src.services import history, plans
from src.services.access import Member
from src.utils.secrets import hash_of, new_secret

RESOURCE = f"{Config.PUBLIC_URL}/mcp"
ACCESS_SECONDS = 3600
REFRESH_DAYS = 60
KEY_DAYS = 365
REQUEST_MINUTES = 15
MAX_REDIRECTS = 5


def _is_safe(address: AnyUrl) -> bool:
    """HTTPS, or an app in the computer or phone of the person."""
    if address.scheme == "http":
        return address.host in ("localhost", "127.0.0.1", "[::1]")
    return address.scheme not in ("javascript", "data", "file", "vbscript", "blob")


def _in(**time_from_now: float) -> datetime:
    return datetime.now(UTC) + timedelta(**time_from_now)


class Provider(
    OAuthAuthorizationServerProvider[AuthorizationCode, RefreshToken, AccessToken]
):
    async def get_client(self, client_id: str) -> OAuthClientInformationFull | None:
        async with system() as db:
            found = await db.get(OAuthClient, client_id[:100])
        return OAuthClientInformationFull(**found.info) if found else None

    async def register_client(self, client_info: OAuthClientInformationFull) -> None:
        addresses = client_info.redirect_uris or []
        if not 0 < len(addresses) <= MAX_REDIRECTS or not all(map(_is_safe, addresses)):
            raise RegistrationError("invalid_redirect_uri")
        client_info.scope = f"{READ} {WRITE}"
        async with system() as db:
            db.add(
                OAuthClient(
                    id=client_info.client_id,
                    info=client_info.model_dump(mode="json", exclude_none=True),
                )
            )

    async def authorize(
        self, client: OAuthClientInformationFull, params: AuthorizationParams
    ) -> str:
        """The rest happens in the app, where the person logs in and says yes."""
        if params.resource and params.resource.rstrip("/") != RESOURCE:
            raise AuthorizeError("invalid_target")
        secret, secret_hash = new_secret()
        async with system() as db:
            await db.execute(
                delete(OAuthRequest).where(OAuthRequest.expires_at < func.now())
            )
            db.add(
                OAuthRequest(
                    id_hash=secret_hash,
                    client_id=client.client_id,
                    params=params.model_dump(mode="json"),
                    expires_at=_in(minutes=REQUEST_MINUTES),
                )
            )
        return f"{Config.APP_URL}/connect#request={secret}"

    async def load_authorization_code(
        self, client: OAuthClientInformationFull, authorization_code: str
    ) -> AuthorizationCode | None:
        async with system() as db:
            found = await db.scalar(
                select(OAuthRequest).where(
                    OAuthRequest.code_hash == hash_of(authorization_code),
                    OAuthRequest.client_id == client.client_id,
                )
            )
        if not found:
            return None
        params = AuthorizationParams(**found.params)
        return AuthorizationCode(
            code=authorization_code,
            scopes=params.scopes or [READ],
            expires_at=found.expires_at.timestamp(),
            client_id=found.client_id,
            code_challenge=params.code_challenge,
            redirect_uri=params.redirect_uri,
            redirect_uri_provided_explicitly=params.redirect_uri_provided_explicitly,
            resource=params.resource,
            subject=str(found.person_id),
        )

    async def exchange_authorization_code(
        self, client: OAuthClientInformationFull, authorization_code: AuthorizationCode
    ) -> OAuthToken:
        async with system() as db:
            # Deleting is what uses it, so that it only works once
            used = await db.scalar(
                delete(OAuthRequest)
                .where(OAuthRequest.code_hash == hash_of(authorization_code.code))
                .returning(OAuthRequest)
            )
            if not used:
                raise TokenError("invalid_grant")
            connection = Connection(
                id=uuid4(),
                company_id=used.company_id,
                person_id=used.person_id,
                client_id=client.client_id,
                name=name_of(client),
                scopes=authorization_code.scopes,
            )
            db.add(connection)
            await db.flush()
            return _new_tokens(db, connection)

    async def load_refresh_token(
        self, client: OAuthClientInformationFull, refresh_token: str
    ) -> RefreshToken | None:
        found = await _find_token(refresh_token, "refresh")
        if not found or found[1].client_id != client.client_id:
            return None
        token, connection = found
        return RefreshToken(
            token=refresh_token,
            client_id=client.client_id,
            scopes=connection.scopes,
            expires_at=int(token.expires_at.timestamp()),
            resource=RESOURCE,
            subject=str(connection.person_id),
        )

    async def exchange_refresh_token(
        self,
        client: OAuthClientInformationFull,
        refresh_token: RefreshToken,
        scopes: list[str],
    ) -> OAuthToken:
        async with system() as db:
            connection_id = await db.scalar(
                delete(ConnectionToken)
                .where(ConnectionToken.hash == hash_of(refresh_token.token))
                .returning(ConnectionToken.connection_id)
            )
            if not connection_id:
                raise TokenError("invalid_grant")
            await db.execute(
                delete(ConnectionToken).where(
                    ConnectionToken.connection_id == connection_id
                )
            )
            return _new_tokens(db, await db.get_one(Connection, connection_id))

    async def load_access_token(self, token: str) -> AccessToken | None:
        found = await _find_token(token, "access")
        if not found:
            return None
        saved, connection = found
        await _remember_use(connection)
        return AccessToken(
            token=token,
            client_id=connection.client_id or f"key:{connection.id}",
            scopes=connection.scopes,
            expires_at=int(saved.expires_at.timestamp()),
            resource=RESOURCE,
            subject=str(connection.person_id),
            claims={
                "company": str(connection.company_id),
                "connection": str(connection.id),
            },
        )

    async def revoke_token(self, token: AccessToken | RefreshToken) -> None:
        async with system() as db:
            connection_id = await db.scalar(
                select(ConnectionToken.connection_id).where(
                    ConnectionToken.hash == hash_of(token.token)
                )
            )
            await db.execute(delete(Connection).where(Connection.id == connection_id))


async def _find_token(token: str, kind: str):
    async with system() as db:
        return (
            await db.execute(
                select(ConnectionToken, Connection)
                .join(Connection, Connection.id == ConnectionToken.connection_id)
                .where(
                    ConnectionToken.hash == hash_of(token),
                    ConnectionToken.kind == kind,
                    ConnectionToken.expires_at > func.now(),
                )
            )
        ).one_or_none()


async def _remember_use(connection: Connection) -> None:
    """At most once a minute, to not write in every request."""
    if connection.used_at and time.time() - connection.used_at.timestamp() < 60:
        return
    async with system() as db:
        await db.execute(
            update(Connection)
            .where(Connection.id == connection.id)
            .values(used_at=func.now())
        )


def _new_tokens(db, connection: Connection) -> OAuthToken:
    access, access_hash = new_secret("gestao_at_")
    refresh, refresh_hash = new_secret("gestao_rt_")
    for token_hash, kind, expires_at in (
        (access_hash, "access", _in(seconds=ACCESS_SECONDS)),
        (refresh_hash, "refresh", _in(days=REFRESH_DAYS)),
    ):
        db.add(
            ConnectionToken(
                hash=token_hash,
                connection_id=connection.id,
                kind=kind,
                expires_at=expires_at,
            )
        )
    return OAuthToken(
        access_token=access,
        refresh_token=refresh,
        expires_in=ACCESS_SECONDS,
        scope=" ".join(connection.scopes),
    )


def name_of(client: OAuthClientInformationFull) -> str:
    return (client.client_name or "App").strip()[:80]


# What the app asks, for the person who is logged in


async def waiting_request(secret: str) -> dict[str, Any]:
    async with system() as db:
        found = await _waiting(db, secret)
        client = await db.get_one(OAuthClient, found.client_id)
    params = AuthorizationParams(**found.params)
    return {
        "name": name_of(OAuthClientInformationFull(**client.info)),
        # The name is what the app says about itself. This is where the access goes
        "goes_to": urlsplit(str(params.redirect_uri)).netloc
        or f"{params.redirect_uri.scheme}:",
        "can_write": WRITE in (params.scopes or []),
    }


async def answer_request(member: Member, secret: str, can_write: bool) -> str:
    """Yes. Returns the address of the app that asked, with the code."""
    code, code_hash = new_secret()
    allowed = await plans.limit(member, "connections")
    async with system() as db:
        await plans.make_room(db, member.company_id, "connections", allowed)
        found = await _waiting(db, secret)
        params = AuthorizationParams(**found.params)
        scopes = [READ, WRITE] if can_write else [READ]
        found.params = {**found.params, "scopes": scopes}
        found.code_hash = code_hash
        found.person_id = member.person_id
        found.company_id = member.company_id
        found.expires_at = _in(minutes=5)
        client = await db.get(OAuthClient, found.client_id)
        name = (client.info.get("client_name") if client else "") or ""
        _tell(db, member, Action.CREATED, name, can_write)
    return construct_redirect_uri(
        str(params.redirect_uri),
        code=code,
        state=params.state,
        iss=Config.PUBLIC_URL,
    )


async def refuse_request(secret: str) -> str:
    async with system() as db:
        found = await _waiting(db, secret)
        params = AuthorizationParams(**found.params)
        await db.delete(found)
    return construct_redirect_uri(
        str(params.redirect_uri), error="access_denied", state=params.state
    )


async def _waiting(db, secret: str) -> OAuthRequest:
    found = await db.scalar(
        select(OAuthRequest)
        .where(
            OAuthRequest.id_hash == hash_of(secret),
            OAuthRequest.code_hash.is_(None),
            OAuthRequest.expires_at > func.now(),
        )
        .with_for_update()
    )
    if not found:
        raise NotFound(code="REQUEST_EXPIRED")
    return found


async def new_key(member: Member, name: str, can_write: bool) -> tuple[Connection, str]:
    """For apps that take a key and don't open a page to log in."""
    key, key_hash = new_secret("gestao_key_")
    allowed = await plans.limit(member, "connections")
    async with system() as db:
        await plans.make_room(db, member.company_id, "connections", allowed)
        connection = Connection(
            id=uuid4(),
            company_id=member.company_id,
            person_id=member.person_id,
            name=name,
            scopes=[READ, WRITE] if can_write else [READ],
        )
        db.add(connection)
        await db.flush()
        db.add(
            ConnectionToken(
                hash=key_hash,
                connection_id=connection.id,
                kind="access",
                expires_at=_in(days=KEY_DAYS),
            )
        )
        await db.refresh(connection)
        _tell(db, member, Action.CREATED, name, can_write)
    return connection, key


def _tell(db, member: Member, action: Action, name: str, can_write: bool) -> None:
    history.record(
        db, member, Module.CONNECTIONS, action, target=name, can_write=can_write
    )


async def connections_of(member: Member) -> list[Connection]:
    async with system() as db:
        return list(
            await db.scalars(
                select(Connection)
                .where(
                    Connection.company_id == member.company_id,
                    Connection.person_id == member.person_id,
                )
                .order_by(Connection.created_at.desc())
            )
        )


async def disconnect(member: Member, connection_id: UUID) -> None:
    async with system() as db:
        gone = await db.scalar(
            delete(Connection)
            .where(
                Connection.id == connection_id,
                Connection.company_id == member.company_id,
                Connection.person_id == member.person_id,
            )
            .returning(Connection)
        )
        if not gone:
            raise NotFound()
        _tell(db, member, Action.REMOVED, gone.name, WRITE in gone.scopes)
