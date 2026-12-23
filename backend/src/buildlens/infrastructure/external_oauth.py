"""OAuth 2.1 authorization code with PKCE S256 for governed connections.

* Protected resource metadata (RFC 9728) and authorization server metadata (RFC 8414) are read
  through controlled egress with separate OAuth permits.
* Only pre-registered or trusted client metadata is used; open dynamic registration is disabled.
* State is single use and binds issuer, project, session, connection and canonical resource
  before browser consent. The callback URI is exact.
* The returned issuer is checked under RFC 9207 before the code is exchanged. A permitted legacy
  issuer without issuer identification must use its own distinct redirect URI.
* The canonical ``resource`` parameter is sent on authorization and token requests (RFC 8707).
* Confidential client secrets are injected beneath the permit as HTTP Basic credentials and never
  enter an envelope, log or receipt. Refresh is serialized per grant and never replays a mutation.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import secrets
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Final, Literal
from urllib.parse import urlencode, urlsplit
from uuid import UUID

from pydantic import JsonValue, SecretStr

from buildlens.application.external_permits import PermitAuthority
from buildlens.application.external_ports import (
    GuardedSender,
    OAuthGrant,
    OAuthStart,
    SecretStore,
    WireResponse,
)
from buildlens.domain.external import (
    ConnectionRecord,
    ExternalError,
    ExternalLimits,
    ExternalRequestEnvelope,
    Json,
    OAuthClientConfig,
    SecretMaterial,
    digest,
)

STATE_SECONDS: Final = 600
OAUTH_ORIGINS: Final[frozenset[str]] = frozenset(
    {
        "https://github.com",
        "https://accounts.google.com",
        "https://oauth2.googleapis.com",
        "https://auth.atlassian.com",
        "https://grafana.com",
    }
)


def pkce_pair() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(64)[:96]
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
    return verifier, challenge.rstrip(b"=").decode("ascii")


def _origin(url: str) -> tuple[str, str]:
    parts = urlsplit(url)
    if parts.scheme != "https" or not parts.hostname or parts.username or parts.password:
        raise ExternalError("denial", "OAUTH_ENDPOINT_NOT_HTTPS")
    if parts.port not in {None, 443} or parts.fragment:
        raise ExternalError("denial", "OAUTH_ENDPOINT_NOT_APPROVED")
    return f"https://{parts.hostname.lower()}", parts.path or "/"


@dataclass(frozen=True, slots=True)
class _Metadata:
    issuer: str
    authorization_endpoint: str
    token_endpoint: str
    issuer_identification: bool


@dataclass(slots=True)
class _Pending:
    connection: ConnectionRecord
    session_digest: str
    verifier: str
    redirect_uri: str
    metadata: _Metadata
    route: Literal["standard", "legacy"]
    expires: float


class OAuthFlows:
    def __init__(
        self,
        sender: GuardedSender,
        permits: PermitAuthority,
        secrets_store: SecretStore,
        limits: ExternalLimits,
        *,
        clock: Callable[[], float] = time.time,
        capacity: int = 32,
    ) -> None:
        self._sender = sender
        self._permits = permits
        self._secrets = secrets_store
        self._limits = limits
        self._clock = clock
        self._capacity = capacity
        self._pending: dict[str, _Pending] = {}
        self._refresh: dict[tuple[UUID, int], asyncio.Lock] = {}
        self._forgotten: set[UUID] = set()
        self._lock = asyncio.Lock()

    # ------------------------------------------------------------------ egress

    def _envelope(
        self,
        connection: ConnectionRecord,
        method: Literal["GET", "POST"],
        url: str,
        body: Json | None = None,
        *,
        client_auth: bool = False,
    ) -> ExternalRequestEnvelope:
        origin, path = _origin(url)
        if (
            origin not in OAUTH_ORIGINS
            and origin != connection.origin
            and not (connection.oauth is not None and origin == _origin(connection.oauth.issuer)[0])
        ):
            raise ExternalError("denial", "OAUTH_ENDPOINT_NOT_APPROVED")
        query = urlsplit(url).query
        if query:
            raise ExternalError("denial", "OAUTH_ENDPOINT_QUERY_REFUSED")
        headers: list[tuple[str, str]] = [("accept", "application/json")]
        if body is not None:
            headers.append(("content-type", "application/x-www-form-urlencoded"))
        return ExternalRequestEnvelope(
            project=connection.project,
            connection=connection.id,
            grant_generation=connection.grant_generation,
            provider=connection.provider,
            operation=f"{connection.provider}.oauth",
            effect="discovery",
            kind="oauth",
            method=method,
            origin=origin,
            path=path,
            headers=tuple(headers),
            credential_header="authorization" if client_auth else None,
            credential_scheme="basic",
            resource=connection.audience,
            body=dict(body) if body is not None else None,
            body_format="form",
        )

    async def _call(
        self,
        connection: ConnectionRecord,
        envelope: ExternalRequestEnvelope,
        credential: SecretMaterial | None = None,
    ) -> WireResponse:
        permit = self._permits.mint(
            envelope,
            attempt=None,
            credential_generation=connection.grant_generation,
            deadline_seconds=self._limits.deadline_seconds,
            max_response_bytes=min(self._limits.response_metadata_bytes, 256 * 1024),
        )
        return await self._sender.send(envelope, permit, credential, self._limits)

    def _client_credential(
        self, connection: ConnectionRecord, client: OAuthClientConfig
    ) -> SecretMaterial | None:
        if client.client_secret_ref is None:
            return None
        if not self._secrets.available() or client.client_secret_ref.store != self._secrets.name:
            raise ExternalError("unavailable", "EXTERNAL_SECRET_STORE_UNAVAILABLE")
        secret = self._secrets.read(client.client_secret_ref).get_secret_value()
        return SecretMaterial(
            ref=client.client_secret_ref,
            value=SecretStr(f"{client.client_id}:{secret}"),
            generation=connection.grant_generation,
        )

    # ----------------------------------------------------------------- metadata

    async def metadata(self, connection: ConnectionRecord) -> _Metadata:
        client = connection.oauth
        if client is None:
            raise ExternalError("denial", "EXTERNAL_OAUTH_NOT_CONFIGURED")
        resource_path = urlsplit(connection.audience).path.rstrip("/")
        resource_url = connection.origin + "/.well-known/oauth-protected-resource" + resource_path
        resource = await self._call(connection, self._envelope(connection, "GET", resource_url))
        body = resource.body
        if resource.status != 200 or not isinstance(body, dict):
            raise ExternalError("unsupported_contract", "OAUTH_RESOURCE_METADATA_UNAVAILABLE")
        servers = body.get("authorization_servers")
        if body.get("resource") not in {connection.audience, connection.audience.rstrip("/")}:
            raise ExternalError("denial", "OAUTH_RESOURCE_MISMATCH")
        if not isinstance(servers, list) or client.issuer not in servers:
            raise ExternalError("denial", "OAUTH_ISSUER_NOT_ADVERTISED")
        issuer_origin, issuer_path = _origin(client.issuer)
        well_known = (
            issuer_origin
            + "/.well-known/oauth-authorization-server"
            + (issuer_path.rstrip("/") if issuer_path != "/" else "")
        )
        server = await self._call(connection, self._envelope(connection, "GET", well_known))
        data = server.body
        if server.status != 200 or not isinstance(data, dict):
            raise ExternalError("unsupported_contract", "OAUTH_SERVER_METADATA_UNAVAILABLE")
        if data.get("issuer") != client.issuer:
            raise ExternalError("denial", "OAUTH_ISSUER_MISMATCH")
        methods = data.get("code_challenge_methods_supported")
        if not isinstance(methods, list) or "S256" not in methods:
            raise ExternalError("unsupported_contract", "OAUTH_PKCE_S256_UNSUPPORTED")
        identified = data.get("authorization_response_iss_parameter_supported") is True
        if client.issuer_identification and not identified:
            raise ExternalError("unsupported_contract", "OAUTH_ISSUER_IDENTIFICATION_UNSUPPORTED")
        authorization = data.get("authorization_endpoint")
        token = data.get("token_endpoint")
        if not isinstance(authorization, str) or not isinstance(token, str):
            raise ExternalError("unsupported_contract", "OAUTH_ENDPOINTS_MISSING")
        for endpoint in (authorization, token):
            origin, _ = _origin(endpoint)
            if origin not in OAUTH_ORIGINS and origin != issuer_origin:
                raise ExternalError("denial", "OAUTH_ENDPOINT_NOT_APPROVED")
        return _Metadata(client.issuer, authorization, token, client.issuer_identification)

    # --------------------------------------------------------------------- flow

    async def begin(self, connection: ConnectionRecord, session_digest: str) -> OAuthStart:
        client = connection.oauth
        if client is None:
            raise ExternalError("denial", "EXTERNAL_OAUTH_NOT_CONFIGURED")
        if connection.id in self._forgotten:
            raise ExternalError("stale_authority", "EXTERNAL_CONNECTION_REVOKED")
        metadata = await self.metadata(connection)
        verifier, challenge = pkce_pair()
        state = secrets.token_urlsafe(32)
        route: Literal["standard", "legacy"] = (
            "standard" if client.issuer_identification else "legacy"
        )
        async with self._lock:
            now = self._clock()
            self._pending = {k: v for k, v in self._pending.items() if v.expires > now}
            if len(self._pending) >= self._capacity:
                raise ExternalError("exhausted_budget", "OAUTH_PENDING_CAPACITY")
            self._pending[hashlib.sha256(state.encode()).hexdigest()] = _Pending(
                connection,
                session_digest,
                verifier,
                client.redirect_uri,
                metadata,
                route,
                now + STATE_SECONDS,
            )
        query = urlencode(
            {
                "response_type": "code",
                "client_id": client.client_id,
                "redirect_uri": client.redirect_uri,
                "scope": " ".join(connection.scopes),
                "state": state,
                "code_challenge": challenge,
                "code_challenge_method": "S256",
                "resource": connection.audience,
            }
        )
        return OAuthStart(
            authorization_url=metadata.authorization_endpoint + "?" + query,
            expires_in_seconds=STATE_SECONDS,
            state_digest=digest(hashlib.sha256(state.encode()).hexdigest(), domain="oauth-state"),
        )

    async def complete(
        self, state: str, code: str, issuer: str | None, route: Literal["standard", "legacy"]
    ) -> OAuthGrant:
        if not state or len(state) > 256 or not code or len(code) > 2048:
            raise ExternalError("invalid", "OAUTH_CALLBACK_INVALID")
        async with self._lock:
            pending = self._pending.pop(hashlib.sha256(state.encode()).hexdigest(), None)
        if pending is None or pending.expires <= self._clock():
            raise ExternalError("expired_pairing", "OAUTH_STATE_INVALID_OR_USED")
        if pending.connection.id in self._forgotten:
            raise ExternalError("stale_authority", "EXTERNAL_CONNECTION_REVOKED")
        if pending.route != route:
            raise ExternalError("denial", "OAUTH_REDIRECT_ROUTE_MISMATCH")
        # RFC 9207: compare the issuer before any code exchange.
        if pending.metadata.issuer_identification:
            if issuer != pending.metadata.issuer:
                raise ExternalError("denial", "OAUTH_ISSUER_MISMATCH")
        elif issuer is not None:
            raise ExternalError("denial", "OAUTH_UNEXPECTED_ISSUER_PARAMETER")
        connection = pending.connection
        client = connection.oauth
        assert client is not None
        credential = self._client_credential(connection, client)
        form: Json = {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": pending.redirect_uri,
            "code_verifier": pending.verifier,
            "resource": connection.audience,
        }
        if credential is None:
            form["client_id"] = client.client_id
        response = await self._call(
            connection,
            self._envelope(
                connection,
                "POST",
                pending.metadata.token_endpoint,
                form,
                client_auth=credential is not None,
            ),
            credential,
        )
        return self._grant(connection, pending.session_digest, pending.metadata.issuer, response)

    async def refresh(self, connection: ConnectionRecord, refresh_token: SecretStr) -> OAuthGrant:
        """Serialized per grant. A refresh never replays the request that needed it."""
        client = connection.oauth
        if client is None or connection.id in self._forgotten:
            raise ExternalError("stale_authority", "EXTERNAL_OAUTH_REFRESH_DISABLED")
        key = (connection.id, connection.grant_generation)
        lock = self._refresh.setdefault(key, asyncio.Lock())
        async with lock:
            if connection.id in self._forgotten:
                raise ExternalError("stale_authority", "EXTERNAL_OAUTH_REFRESH_DISABLED")
            metadata = await self.metadata(connection)
            credential = self._client_credential(connection, client)
            form: Json = {
                "grant_type": "refresh_token",
                "refresh_token": refresh_token.get_secret_value(),
                "resource": connection.audience,
            }
            if credential is None:
                form["client_id"] = client.client_id
            response = await self._call(
                connection,
                self._envelope(
                    connection,
                    "POST",
                    metadata.token_endpoint,
                    form,
                    client_auth=credential is not None,
                ),
                credential,
            )
            return self._grant(connection, "refresh", metadata.issuer, response)

    def _grant(
        self,
        connection: ConnectionRecord,
        session_digest: str,
        issuer: str,
        response: WireResponse,
    ) -> OAuthGrant:
        body = response.body
        if response.status != 200 or not isinstance(body, dict):
            raise ExternalError("denial", "OAUTH_TOKEN_REJECTED")
        access = body.get("access_token")
        kind = body.get("token_type")
        if (
            not isinstance(access, str)
            or not access
            or not isinstance(kind, str)
            or (kind.lower() != "bearer")
        ):
            raise ExternalError("unsupported_contract", "OAUTH_TOKEN_MALFORMED")
        refresh = body.get("refresh_token")
        scope = body.get("scope")
        scopes = tuple(sorted(scope.split())) if isinstance(scope, str) else connection.scopes
        expires_in: JsonValue = body.get("expires_in")
        expires_at = (
            datetime.now(UTC) + timedelta(seconds=int(expires_in))
            if isinstance(expires_in, int) and 0 < expires_in < 10**8
            else None
        )
        return OAuthGrant(
            project=connection.project,
            connection=connection.id,
            session_digest=session_digest,
            issuer=issuer,
            access_token=SecretStr(access),
            refresh_token=SecretStr(refresh) if isinstance(refresh, str) and refresh else None,
            scopes=scopes,
            expires_at=expires_at,
        )

    def forget(self, connection: UUID) -> None:
        self._forgotten.add(connection)
        self._pending = {
            key: value for key, value in self._pending.items() if value.connection.id != connection
        }
        for key in [key for key in self._refresh if key[0] == connection]:
            self._refresh.pop(key, None)
