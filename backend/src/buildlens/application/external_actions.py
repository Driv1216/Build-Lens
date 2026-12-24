"""Stage 35 governed integrations: one approval, one attempt.

Prepare -> Preview -> Admit -> Dispatch (single-use transport permit) -> Settle -> Reconcile.

* The preview binds project, session, principal, resource, target revision, normalized payload,
  wire body digest, provider version, schema, policy, generation, evidence, expiry and maximum
  effect. Any change invalidates it.
* Admission atomically consumes the single approval and creates one attempt. Immediately
  before I/O the attempt moves ``admitted -> dispatching`` by compare-and-set; a crash after that
  transition leaves delivery unknown. A second permit is never minted for the same attempt.
* A provider's answer is settled before any later read, so losing that read cannot turn a known
  success into an unknown one.
* Attempts left behind by a crash are settled on the next read, approval or reconciliation once
  they are older than twice the send deadline. Nothing that may have been sent is sent again.
* Sends happen outside database transactions; no lock is held across a remote call.
* Every decision, including denials, is audited. An audit failure stops dispatch.
* No claim of distributed exactly-once delivery is made.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Awaitable, Callable, Mapping
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Literal, TypeVar
from urllib.parse import urlsplit
from uuid import UUID, uuid4

from pydantic import JsonValue

from buildlens.application.external_catalog import (
    SchemaValidator,
    approved_entry,
    build_entries,
    carry_reviews,
    entry_summary,
    review_blockers,
)
from buildlens.application.external_ci import (
    deployment_command_reasons,
    input_reasons,
    profile_reasons,
    run_reasons,
)
from buildlens.application.external_disclosure import outbound_disclosure, refuse_sensitive
from buildlens.application.external_permits import PermitAuthority, PermitRefusedError
from buildlens.application.external_ports import (
    Clock,
    DisclosureResolver,
    ExternalStore,
    GuardedSender,
    OAuthPort,
    Page,
    ProviderAdapter,
    SecretStore,
    TransportFailure,
    WireResponse,
)
from buildlens.application.external_trace import ExternalTrace, correlation
from buildlens.domain.external import (
    DEFAULT_LIMITS,
    MCP_PROTOCOL,
    OPERATOR_TRUST,
    POLICY_VERSION,
    TENANT_ORIGIN,
    ArgumentSpec,
    AttemptState,
    AuditDecision,
    AuthChannel,
    CatalogEntry,
    CatalogKind,
    CIExecutionProfile,
    ConnectionRecord,
    CredentialRef,
    ExternalApproval,
    ExternalAttempt,
    ExternalAuditEvent,
    ExternalEffectResult,
    ExternalError,
    ExternalLimits,
    ExternalPreview,
    ExternalReadResult,
    ExternalRequestEnvelope,
    Json,
    OAuthClientConfig,
    OperationSpec,
    PreviewRequest,
    Provider,
    ReconciliationEvent,
    SecretMaterial,
    StoredResponse,
    canonical,
    digest,
)

T = TypeVar("T")
SubjectKind = Literal[
    "connection", "catalog", "ci_profile", "preview", "approval", "attempt", "oauth", "read"
]
_RECOVERED = frozenset({"EXTERNAL_RECOVERED_BEFORE_SEND", "EXTERNAL_RECOVERED_AFTER_DISPATCH"})
_RESOURCE_PATTERNS: Mapping[Provider, re.Pattern[str]] = {
    "github": re.compile(r"^[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}$"),
    "github_actions": re.compile(r"^[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}$"),
    "jira": re.compile(r"^[A-Z][A-Z0-9_]{1,30}$"),
    "confluence": re.compile(r"^[A-Za-z0-9~_-]{1,64}$"),
    "grafana_cloud": re.compile(r"^[A-Za-z0-9_-]{1,40}$"),
    "google_cloud": re.compile(r"^[a-z][a-z0-9-]{4,28}[a-z0-9]/[a-z]+-[a-z]+[0-9]-[a-z]$"),
}


@dataclass(frozen=True, slots=True)
class Actor:
    """The local operator, resolved from the session (never asserted by a caller)."""

    channel: AuthChannel
    session_digest: str
    name: str = "local_operator"

    @property
    def terminal(self) -> bool:
        return self.channel == "terminal"


@dataclass(frozen=True, slots=True)
class ExternalSettings:
    connections_enabled: bool = False
    writes_enabled: bool = False
    ci_enabled: bool = False
    review_publication_enabled: bool = False
    limits: ExternalLimits = DEFAULT_LIMITS


@dataclass(frozen=True, slots=True)
class ConnectionRequest:
    request_id: UUID
    provider: Provider
    origin: str
    resource: str
    tenant: str
    credential_ref: CredentialRef | None = None
    installation_credential_ref: CredentialRef | None = None
    oauth: OAuthClientConfig | None = None
    scopes: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class CatalogDecision:
    entry: UUID
    entry_digest: str
    decision: Literal["approved", "rejected"]
    note: str | None = None


class SystemClock:
    def now(self) -> datetime:
        return datetime.now(UTC)

    def epoch(self) -> float:
        return datetime.now(UTC).timestamp()


def _validate_arguments(
    operation: OperationSpec, arguments: Json, injected: Json | None = None
) -> Json:
    specs = {spec.name: spec for spec in operation.arguments}
    unknown = sorted(set(arguments) - set(specs))
    if unknown:
        raise ExternalError("invalid", "EXTERNAL_ARGUMENT_UNKNOWN")
    if any(specs[name].injected for name in arguments):
        raise ExternalError("invalid", "EXTERNAL_ARGUMENT_RESERVED")
    arguments = arguments | (injected or {})
    clean: Json = {}
    for name, spec in specs.items():
        if name not in arguments or arguments[name] is None:
            if spec.required:
                raise ExternalError("invalid", "EXTERNAL_ARGUMENT_MISSING")
            continue
        clean[name] = _argument(spec, arguments[name])
    return clean


def _argument(spec: ArgumentSpec, value: JsonValue) -> JsonValue:
    if spec.kind == "object":
        if not isinstance(value, dict) or len(value) > 32:
            raise ExternalError("invalid", "EXTERNAL_ARGUMENT_TYPE")
        if any(not isinstance(item, str) or len(item) > 1024 for item in value.values()):
            raise ExternalError("invalid", "EXTERNAL_ARGUMENT_TYPE")
        if len(canonical(value)) > spec.max_length:
            raise ExternalError("invalid", "EXTERNAL_ARGUMENT_LENGTH")
        return value
    if spec.kind == "boolean":
        if not isinstance(value, bool):
            raise ExternalError("invalid", "EXTERNAL_ARGUMENT_TYPE")
        return value
    if spec.kind == "integer":
        if not isinstance(value, int) or isinstance(value, bool):
            raise ExternalError("invalid", "EXTERNAL_ARGUMENT_TYPE")
        if (spec.minimum is not None and value < spec.minimum) or (
            spec.maximum is not None and value > spec.maximum
        ):
            raise ExternalError("invalid", "EXTERNAL_ARGUMENT_RANGE")
        return value
    if not isinstance(value, str):
        raise ExternalError("invalid", "EXTERNAL_ARGUMENT_TYPE")
    if len(value) > spec.max_length or (spec.kind != "text" and not value):
        raise ExternalError("invalid", "EXTERNAL_ARGUMENT_LENGTH")
    if spec.kind == "enum" and value not in spec.choices:
        raise ExternalError("invalid", "EXTERNAL_ARGUMENT_CHOICE")
    if spec.kind == "sha" and not re.fullmatch(r"[0-9a-f]{40}", value):
        raise ExternalError("invalid", "EXTERNAL_ARGUMENT_SHA")
    if spec.kind == "path" and (
        value.startswith("/") or ".." in value.split("/") or "\\" in value or "\0" in value
    ):
        raise ExternalError("invalid", "EXTERNAL_ARGUMENT_PATH")
    if spec.kind in {"string", "path"} and any(ord(ch) < 32 for ch in value):
        raise ExternalError("invalid", "EXTERNAL_ARGUMENT_CONTROL")
    if spec.kind == "text" and any(ord(ch) < 32 and ch not in "\n\t" for ch in value):
        raise ExternalError("invalid", "EXTERNAL_ARGUMENT_CONTROL")
    if spec.pattern is not None and not re.fullmatch(spec.pattern, value):
        raise ExternalError("invalid", "EXTERNAL_ARGUMENT_PATTERN")
    return value


def canonical_origin(origin: str) -> str:
    match = re.fullmatch(r"https://([a-z0-9.-]{1,253})(?::([0-9]{1,5}))?", origin)
    if match is None:
        raise ExternalError("invalid", "EXTERNAL_ORIGIN_NOT_CANONICAL")
    host, port = match.group(1), match.group(2)
    if port is not None and port != "443":
        raise ExternalError("denial", "EXTERNAL_PORT_NOT_APPROVED")
    labels = host.split(".")
    if (
        len(labels) < 2
        or any(not label or label.startswith("-") or label.endswith("-") for label in labels)
        or re.fullmatch(r"[0-9.]+", host)
        or host.endswith((".local", ".internal", ".localhost", ".lan", ".home.arpa"))
        or host in {"localhost", "metadata.google.internal"}
    ):
        raise ExternalError("denial", "EXTERNAL_DESTINATION_NOT_PUBLIC")
    return f"https://{host}"


class ExternalService:
    def __init__(
        self,
        store: ExternalStore,
        adapters: Mapping[Provider, ProviderAdapter],
        sender: GuardedSender,
        permits: PermitAuthority,
        secrets: SecretStore,
        disclosure: DisclosureResolver,
        settings: ExternalSettings,
        *,
        schema: SchemaValidator | None = None,
        oauth: OAuthPort | None = None,
        clock: Clock | None = None,
        trace: ExternalTrace | None = None,
    ) -> None:
        self._store = store
        self._adapters = dict(adapters)
        self._sender = sender
        self._permits = permits
        self._secrets = secrets
        self._disclosure = disclosure
        self._settings = settings
        self._schema = schema
        self._oauth = oauth
        self._clock = clock or SystemClock()
        self._trace = trace or ExternalTrace(None)
        self._reads: dict[tuple[UUID, int], asyncio.Semaphore] = {}
        self._targets: set[str] = set()
        self._running: set[UUID] = set()
        self._guard = asyncio.Lock()

    # ------------------------------------------------------------------ helpers

    @property
    def limits(self) -> ExternalLimits:
        return self._settings.limits

    def _enabled(self) -> None:
        if not self._settings.connections_enabled:
            raise ExternalError("disabled", "EXTERNAL_CONNECTIONS_DISABLED")

    def _adapter(self, provider: Provider) -> ProviderAdapter:
        adapter = self._adapters.get(provider)
        if adapter is None:
            raise ExternalError("unsupported_contract", "EXTERNAL_PROVIDER_UNAVAILABLE")
        return adapter

    def _event(
        self,
        project: UUID,
        actor: Actor | None,
        action: str,
        kind: SubjectKind,
        subject: UUID | None,
        decision: AuditDecision,
        code: str,
        references: Json | None = None,
    ) -> ExternalAuditEvent:
        return ExternalAuditEvent(
            id=uuid4(),
            project=project,
            at=self._clock.now(),
            actor=actor.name if actor else "system",
            auth_channel=actor.channel if actor else "system",
            operator_trust=OPERATOR_TRUST,
            action=action,
            subject_kind=kind,
            subject_id=subject,
            decision=decision,
            code=code,
            policy_version=POLICY_VERSION,
            references=references or {},
        )

    async def _db(self, call: Callable[..., T], *args: object) -> T:
        return await asyncio.to_thread(call, *args)

    async def _deny(
        self,
        project: UUID,
        actor: Actor | None,
        action: str,
        kind: SubjectKind,
        subject: UUID | None,
        error: ExternalError,
    ) -> None:
        """Record a denial. If the audit store is unavailable the denial still stands."""
        try:
            await self._db(
                self._store.append_audit,
                self._event(project, actor, action, kind, subject, "denied", _code(error.code)),
            )
        except Exception:
            raise ExternalError("audit_unavailable", "EXTERNAL_AUDIT_UNAVAILABLE") from None

    async def _idempotent(
        self,
        project: UUID,
        request_id: UUID,
        operation: str,
        content: object,
        compute: Callable[[], Awaitable[Json]],
    ) -> Json:
        content_hash = digest(content, domain="external-request.v1")
        stored = await self._db(self._store.stored_response, project, request_id, operation)
        if stored is not None:
            if stored.content_hash != content_hash:
                raise ExternalError("revision_conflict", "EXTERNAL_REQUEST_ID_REUSED")
            return stored.response
        response = await compute()
        saved = await self._db(
            self._store.store_response,
            project,
            StoredResponse(
                request_id=request_id,
                operation=operation,
                content_hash=content_hash,
                response=response,
            ),
        )
        if saved.content_hash != content_hash:
            raise ExternalError("revision_conflict", "EXTERNAL_REQUEST_ID_REUSED")
        return saved.response

    async def _credential(
        self, connection: ConnectionRecord, role: Literal["primary", "installation"] = "primary"
    ) -> SecretMaterial | None:
        ref = (
            connection.credential_ref
            if role == "primary"
            else connection.installation_credential_ref
        )
        if ref is None:
            return None
        if ref.store != self._secrets.name or not self._secrets.available():
            raise ExternalError("unavailable", "EXTERNAL_SECRET_STORE_UNAVAILABLE")
        try:
            value = await asyncio.to_thread(self._secrets.read, ref)
        except ExternalError:
            raise
        except Exception:
            raise ExternalError("unavailable", "EXTERNAL_CREDENTIAL_UNAVAILABLE") from None
        return SecretMaterial(ref=ref, value=value, generation=connection.grant_generation)

    def _read_slot(self, connection: ConnectionRecord) -> asyncio.Semaphore:
        key = (connection.id, connection.grant_generation)
        slot = self._reads.get(key)
        if slot is None:
            slot = self._reads[key] = asyncio.Semaphore(self.limits.reads_in_flight)
        return slot

    async def _send(
        self,
        envelope: ExternalRequestEnvelope,
        connection: ConnectionRecord,
        credential: SecretMaterial | None,
        *,
        attempt: UUID | None = None,
        permit_hook: Callable[[str, str], Awaitable[None]] | None = None,
    ) -> WireResponse:
        """Mint exactly one permit and send once. ``permit_hook`` runs the durable CAS."""
        if self._permits.fenced(connection.id, connection.grant_generation):
            raise ExternalError("stale_authority", "EXTERNAL_CONNECTION_FENCED")
        refuse_sensitive(envelope.body)
        permit = self._permits.mint(
            envelope,
            attempt=attempt,
            credential_generation=connection.grant_generation,
            deadline_seconds=self.limits.deadline_seconds,
            max_response_bytes=self.limits.response_metadata_bytes,
        )
        if permit_hook is not None:
            try:
                await permit_hook(permit.digest, permit.nonce_digest)
            except BaseException:
                self._permits.discard(permit)
                raise
        return await self._sender.send(envelope, permit, credential, self.limits)

    async def _read(
        self,
        envelope: ExternalRequestEnvelope,
        connection: ConnectionRecord,
        credential: SecretMaterial | None,
        *,
        safe_retry: bool = False,
        before_send: Callable[[], Awaitable[None]] | None = None,
    ) -> WireResponse:
        """A governed read: bounded concurrency, one retry of a confirmed safe read under a
        fresh metered permit within the same deadline and consent. A retry follows only a
        failure before send or a definite throttling response, never an uncertain one."""
        slot = self._read_slot(connection)
        if slot.locked():
            raise ExternalError("exhausted_budget", "EXTERNAL_READS_IN_FLIGHT")
        async with slot:
            if before_send is not None:
                await before_send()
            deadline = self._clock.epoch() + self.limits.deadline_seconds
            tries = 1 + (self.limits.safe_read_retries if safe_retry else 0)
            for index in range(tries):
                last = index + 1 >= tries
                try:
                    response = await self._send(envelope, connection, credential)
                except TransportFailure as failure:
                    if last or failure.phase != "before_send" or self._clock.epoch() >= deadline:
                        raise
                    continue
                retry_after = _retry_after(response)
                if (
                    response.status in {429, 503}
                    and not last
                    and retry_after is not None
                    and self._clock.epoch() + retry_after < deadline
                ):
                    await asyncio.sleep(retry_after)
                    continue
                return response
        raise ExternalError("exhausted_budget", "EXTERNAL_READ_RETRY_EXHAUSTED")

    # -------------------------------------------------------------- connections

    def profiles(self) -> list[Json]:
        return [
            {
                "provider": adapter.profile.provider,
                "title": adapter.profile.title,
                "protocols": list(adapter.profile.protocols),
                "default_origins": list(adapter.profile.default_origins),
                "audience": adapter.profile.audience,
                "scopes": list(adapter.profile.scopes),
                "permission_groups": list(adapter.profile.permission_groups),
                "read_only": adapter.profile.read_only,
                "operations": [
                    {
                        "name": item.name,
                        "effect": item.effect,
                        "protocol": item.protocol,
                        "description": item.description,
                        "requires_ci_profile": item.requires_ci_profile,
                        "sends_project_data": item.sends_project_data,
                        "arguments": [spec.model_dump(mode="json") for spec in item.arguments],
                    }
                    for item in adapter.profile.operations
                ],
            }
            for adapter in self._adapters.values()
        ]

    async def create_connection(
        self, project: UUID, actor: Actor, request: ConnectionRequest
    ) -> Json:
        """Terminal-only: a connection grant is a privileged trust decision."""
        self._enabled()
        try:
            if not actor.terminal:
                raise ExternalError("terminal_auth_required", "EXTERNAL_TERMINAL_REQUIRED")
            adapter = self._adapter(request.provider)
            origin = canonical_origin(request.origin)
            profile = adapter.profile
            if origin not in profile.default_origins and not TENANT_ORIGIN.fullmatch(origin):
                raise ExternalError("denial", "EXTERNAL_ORIGIN_NOT_APPROVED")
            if not _RESOURCE_PATTERNS[request.provider].fullmatch(request.resource):
                raise ExternalError("invalid", "EXTERNAL_RESOURCE_INVALID")
            scopes = tuple(sorted(set(request.scopes or profile.scopes)))
            if not set(scopes) <= set(profile.scopes):
                raise ExternalError("denial", "EXTERNAL_SCOPE_NOT_APPROVED")
            if request.oauth is not None:
                callback = "/api/v1/integrations/oauth/callback" + (
                    "" if request.oauth.issuer_identification else "/legacy"
                )
                if urlsplit(request.oauth.redirect_uri).path != callback:
                    # Legacy issuers without issuer identification get a distinct redirect URI.
                    raise ExternalError("invalid", "EXTERNAL_OAUTH_REDIRECT_URI_INVALID")
            for ref in (request.credential_ref, request.installation_credential_ref):
                if ref is not None and ref.store != self._secrets.name:
                    raise ExternalError("unavailable", "EXTERNAL_SECRET_STORE_MISMATCH")
            if (
                request.provider == "github"
                and request.installation_credential_ref == (request.credential_ref)
                and request.credential_ref is not None
            ):
                raise ExternalError("denial", "EXTERNAL_CREDENTIAL_AUDIENCE_REUSE")
        except ExternalError as error:
            await self._deny(project, actor, "connection.create", "connection", None, error)
            raise
        now = self._clock.now()

        async def compute() -> Json:
            record = ConnectionRecord(
                id=uuid4(),
                project=project,
                provider=request.provider,
                protocol=profile.protocols[0],
                origin=origin,
                resource=request.resource,
                tenant=request.tenant,
                audience=profile.audience,
                scopes=scopes,
                credential_ref=request.credential_ref,
                installation_credential_ref=request.installation_credential_ref,
                oauth=request.oauth,
                status="pending_authorization",
                created_at=now,
            )
            event = self._event(
                project,
                actor,
                "connection.create",
                "connection",
                record.id,
                "allowed",
                "CONNECTION_CREATED",
                {"provider": record.provider, "generation": record.grant_generation},
            )
            saved = await self._db(self._store.insert_connection, record, event)
            return connection_view(saved)

        return await self._idempotent(
            project,
            request.request_id,
            "connection.create",
            [
                request.provider,
                origin,
                request.resource,
                request.tenant,
                scopes,
                request.credential_ref.model_dump() if request.credential_ref else None,
                request.installation_credential_ref.model_dump()
                if request.installation_credential_ref
                else None,
                request.oauth.model_dump() if request.oauth else None,
            ],
            compute,
        )

    async def connection(self, project: UUID, connection: UUID) -> Json:
        return connection_view(await self._db(self._store.connection, project, connection))

    async def connections(self, project: UUID, cursor: str | None, limit: int) -> Page:
        return await self._db(self._store.list_connections, project, cursor, limit)

    async def begin_oauth(
        self, project: UUID, actor: Actor, connection_id: UUID, expected_revision: int
    ) -> Json:
        """Terminal-only. Returns the authorization URL for the operator's own browser."""
        self._enabled()
        try:
            if not actor.terminal:
                raise ExternalError("terminal_auth_required", "EXTERNAL_TERMINAL_REQUIRED")
            if self._oauth is None:
                raise ExternalError("unavailable", "EXTERNAL_OAUTH_UNAVAILABLE")
            connection = await self._db(self._store.connection, project, connection_id)
            if connection.revision != expected_revision:
                raise ExternalError("revision_conflict", "EXTERNAL_CONNECTION_REVISION_CHANGED")
            if connection.status == "revoked" or connection.oauth is None:
                raise ExternalError("denial", "EXTERNAL_OAUTH_NOT_CONFIGURED")
            start = await self._oauth.begin(connection, actor.session_digest)
        except ExternalError as error:
            await self._deny(project, actor, "oauth.begin", "oauth", connection_id, error)
            raise
        await self._db(
            self._store.append_audit,
            self._event(
                project,
                actor,
                "oauth.begin",
                "oauth",
                connection_id,
                "allowed",
                "OAUTH_STARTED",
                {"state_digest": start.state_digest},
            ),
        )
        return {
            "authorization_url": start.authorization_url,
            "expires_in_seconds": start.expires_in_seconds,
        }

    async def complete_oauth(
        self, state: str, code: str, issuer: str | None, route: Literal["standard", "legacy"]
    ) -> Json:
        """Callback: validates single-use state and returns no private data."""
        if self._oauth is None:
            raise ExternalError("unavailable", "EXTERNAL_OAUTH_UNAVAILABLE")
        grant = await self._oauth.complete(state, code, issuer, route)
        connection = await self._db(self._store.connection, grant.project, grant.connection)
        if connection.status == "revoked":
            raise ExternalError("stale_authority", "EXTERNAL_CONNECTION_REVOKED")
        expanded = not set(grant.scopes) <= set(connection.scopes)
        if expanded:
            raise ExternalError("denial", "EXTERNAL_SCOPE_EXPANSION_REQUIRES_CONSENT")
        generation = connection.grant_generation + 1
        ref = CredentialRef(
            store=self._secrets.name,
            service="buildlens.external",
            account=f"{connection.id}.g{generation}",
        )
        await asyncio.to_thread(self._secrets.write, ref, grant.access_token)
        if grant.refresh_token is not None:
            await asyncio.to_thread(
                self._secrets.write,
                CredentialRef(
                    store=self._secrets.name,
                    service="buildlens.external.refresh",
                    account=f"{connection.id}.g{generation}",
                ),
                grant.refresh_token,
            )
        previous = connection.credential_ref
        updated = connection.model_copy(
            update={
                "credential_ref": ref,
                "grant_generation": generation,
                "scopes": tuple(sorted(grant.scopes)) or connection.scopes,
                "status": "pending_authorization",
                "subject": None,
                "revision": connection.revision + 1,
            }
        )
        try:
            await self._db(
                self._store.update_connection,
                updated,
                connection.revision,
                self._event(
                    connection.project,
                    None,
                    "oauth.complete",
                    "oauth",
                    connection.id,
                    "allowed",
                    "OAUTH_GRANTED",
                    {"generation": generation},
                ),
            )
        except ExternalError:
            # The connection moved on, for example by revocation: keep no token for it.
            current = await self._db(self._store.connection, connection.project, connection.id)
            if current.credential_ref != ref:
                await self._forget_credentials((ref,))
            raise
        # Fence only once the new grant is durable. Until then the old one is still in force.
        self._permits.fence(connection.id, connection.grant_generation)
        await self._db(
            self._store.expire_catalog, connection.project, connection.id, self._clock.now()
        )
        if previous is not None and previous.service == "buildlens.external":
            await self._forget_credentials((previous,))
        return {"status": "connected"}

    async def discover(
        self,
        project: UUID,
        actor: Actor,
        connection_id: UUID,
        expected_revision: int,
        request_id: UUID,
    ) -> Json:
        """Verify subjects, then list paginated catalogs under the actual grant."""
        self._enabled()

        async def compute() -> Json:
            try:
                connection = await self._db(self._store.connection, project, connection_id)
                if connection.revision != expected_revision:
                    raise ExternalError("revision_conflict", "EXTERNAL_CONNECTION_REVISION_CHANGED")
                if connection.status in {"revoked", "suspended"}:
                    raise ExternalError("stale_authority", "EXTERNAL_CONNECTION_NOT_ACTIVE")
                with self._trace.operation(project, "external.discover"):
                    result = await self._discover(project, actor, connection)
                    self._trace.record(
                        correlation=correlation(project, connection.id),
                        entries=len(result.get("catalog", []))
                        if isinstance(result.get("catalog"), list)
                        else 0,
                        code="DISCOVERY_COMPLETE",
                    )
                return result
            except ExternalError as error:
                await self._deny(
                    project, actor, "connection.discover", "connection", connection_id, error
                )
                raise

        return await self._idempotent(
            project,
            request_id,
            "connection.discover",
            [str(connection_id), expected_revision],
            compute,
        )

    async def _discover(self, project: UUID, actor: Actor, connection: ConnectionRecord) -> Json:
        adapter = self._adapter(connection.provider)
        profile = adapter.profile
        subjects: Json = {}
        gaps: list[str] = []
        updated = connection
        checks = adapter.subject_checks(connection)
        previous: list[CatalogEntry] = (
            await self._db(self._store.catalog, project, connection.id, connection.grant_generation)
            if connection.protocol == "mcp"
            else []
        )
        for check in checks:
            if (
                check.catalog_tool is not None
                and approved_entry(previous, connection, check.catalog_tool, self._clock.now())
                is None
            ):
                gaps.append("SUBJECT_PENDING_CATALOG_REVIEW")
                continue
            credential = await self._credential(connection, check.role)
            if credential is None:
                gaps.append(f"SUBJECT_{check.role.upper()}_CREDENTIAL_MISSING")
                continue
            response = await self._read(check.check.envelope, connection, credential)
            result = check.check.evaluate(response)
            if not result.ok:
                raise ExternalError("denial", _code(result.code))
            subject = result.observed.get("subject")
            if not isinstance(subject, str) or not subject:
                raise ExternalError("denial", "EXTERNAL_SUBJECT_UNVERIFIED")
            field = "subject" if check.role == "primary" else "installation_subject"
            existing = getattr(updated, field)
            if existing is not None and existing != subject:
                suspended = updated.model_copy(
                    update={"status": "suspended", "revision": updated.revision + 1}
                )
                self._permits.fence(connection.id, connection.grant_generation)
                await self._db(
                    self._store.update_connection,
                    suspended,
                    updated.revision,
                    self._event(
                        project,
                        actor,
                        "connection.suspend",
                        "connection",
                        connection.id,
                        "denied",
                        "SUBJECT_CHANGED",
                    ),
                )
                raise ExternalError("stale_authority", "EXTERNAL_SUBJECT_CHANGED")
            updated = updated.model_copy(update={field: subject})
            subjects[check.role] = subject
        protocol_version: str | None = None
        entries: list[CatalogEntry] = []
        diff: Json = {}
        if connection.protocol == "mcp":
            credential = await self._credential(connection)
            protocol_version, capabilities, raw, catalog_gaps = await self._mcp_catalog(
                adapter, updated, credential
            )
            gaps.extend(catalog_gaps)
            fresh = build_entries(
                updated.model_copy(update={"protocol_version": protocol_version}),
                protocol_version,
                raw,
                profile,
                self._schema,
                self._clock.now(),
                self.limits,
            )
            verified_from = (
                updated.model_copy(
                    update={"subject": None, "protocol_version": protocol_version}
                ).namespace
                if connection.subject is None and updated.subject is not None
                else None
            )
            entries, catalog_diff = carry_reviews(previous, fresh, verified_from)
            if len(raw) > len(fresh):
                gaps.append("CATALOG_ENTRY_CAP_REACHED")
            diff = catalog_diff.model_copy(
                update={"truncated": bool(catalog_gaps), "gaps": tuple(sorted(set(gaps)))}
            ).model_dump(mode="json")
            diff["capabilities"] = capabilities
        else:
            gaps.append("REST_PROFILE_NO_REMOTE_CATALOG")
        status = (
            "active"
            if updated.subject is not None or connection.protocol == "mcp"
            else ("pending_authorization")
        )
        if connection.protocol == "mcp" and updated.subject is None:
            gaps.append("SUBJECT_UNVERIFIED")
        final = updated.model_copy(
            update={
                "status": status,
                "protocol_version": protocol_version or updated.protocol_version,
                "revision": connection.revision + 1,
            }
        )
        event = self._event(
            project,
            actor,
            "connection.discover",
            "connection",
            connection.id,
            "allowed",
            "DISCOVERY_COMPLETE",
            {
                "entries": len(entries),
                "quarantined": sum(1 for item in entries if item.review_status == "quarantined"),
                "generation": final.grant_generation,
            },
        )
        saved = await self._db(self._store.update_connection, final, connection.revision, event)
        if connection.protocol == "mcp":
            await self._db(
                self._store.replace_catalog,
                project,
                connection.id,
                connection.grant_generation,
                entries,
                self._event(
                    project,
                    actor,
                    "catalog.replace",
                    "catalog",
                    connection.id,
                    "recorded",
                    "CATALOG_SCREENED",
                    {"entries": len(entries)},
                ),
            )
        return {
            "connection": connection_view(saved),
            "subjects": subjects,
            "diff": diff,
            "gaps": sorted(set(gaps)),
            "catalog": [entry_summary(entry) for entry in entries],
        }

    async def _mcp_catalog(
        self,
        adapter: ProviderAdapter,
        connection: ConnectionRecord,
        credential: SecretMaterial | None,
    ) -> tuple[str, Json, list[tuple[CatalogKind, Json]], list[str]]:
        """``server/discover`` is required; then bounded paginated catalogs."""
        envelope = adapter.discovery(connection, None, 0, "discover")
        if envelope is None:
            raise ExternalError("unsupported_contract", "MCP_DISCOVER_REQUIRED")
        response = await self._read(envelope, connection, credential)
        page = adapter.parse_discovery(response, "discover")
        if page.protocol_version != MCP_PROTOCOL:
            raise ExternalError("unsupported_contract", "MCP_PROTOCOL_DOWNGRADE_REFUSED")
        capabilities = page.entries[0] if page.entries else {}
        raw: list[tuple[CatalogKind, Json]] = []
        gaps: list[str] = list(page.gaps)
        pages = 1
        for stage in adapter.discovery_stages(connection, capabilities):
            cursor: str | None = None
            kind: CatalogKind = (
                "tool" if stage == "tools" else ("resource" if stage == "resources" else "prompt")
            )
            while True:
                if pages >= self.limits.discovery_pages:
                    gaps.append("DISCOVERY_PAGE_CAP_REACHED")
                    return MCP_PROTOCOL, capabilities, raw, gaps
                request = adapter.discovery(connection, cursor, pages, stage)
                if request is None:
                    break
                result = adapter.parse_discovery(
                    await self._read(request, connection, credential), stage
                )
                pages += 1
                gaps.extend(result.gaps)
                raw.extend((kind, entry) for entry in result.entries)
                if len(raw) >= self.limits.catalog_entries:
                    gaps.append("CATALOG_ENTRY_CAP_REACHED")
                    return MCP_PROTOCOL, capabilities, raw[: self.limits.catalog_entries], gaps
                if result.cursor is None:
                    break
                cursor = result.cursor
        return MCP_PROTOCOL, capabilities, raw, gaps

    async def catalog(self, project: UUID, connection_id: UUID) -> Json:
        connection = await self._db(self._store.connection, project, connection_id)
        entries = await self._db(
            self._store.catalog, project, connection_id, connection.grant_generation
        )
        now = self._clock.now()
        return {
            "connection": connection_view(connection),
            "namespace": connection.namespace,
            "entries": [
                entry_summary(entry) | {"fresh": entry.expires_at > now} for entry in entries
            ],
        }

    async def review_catalog(
        self,
        project: UUID,
        actor: Actor,
        connection_id: UUID,
        expected_revision: int,
        decisions: tuple[CatalogDecision, ...],
        request_id: UUID,
    ) -> Json:
        """Terminal-only trust decision over exact entry digests."""
        self._enabled()
        try:
            if not actor.terminal:
                raise ExternalError("terminal_auth_required", "EXTERNAL_TERMINAL_REQUIRED")
            connection = await self._db(self._store.connection, project, connection_id)
            if connection.revision != expected_revision:
                raise ExternalError("revision_conflict", "EXTERNAL_CONNECTION_REVISION_CHANGED")
            if connection.status != "active":
                raise ExternalError("stale_authority", "EXTERNAL_CONNECTION_NOT_ACTIVE")
            entries = {
                entry.id: entry
                for entry in await self._db(
                    self._store.catalog, project, connection_id, connection.grant_generation
                )
            }
            now = self._clock.now()
            rows: list[tuple[UUID, str, Literal["approved", "rejected"], str | None]] = []
            for item in decisions:
                entry = entries.get(item.entry)
                if entry is None or entry.entry_digest != item.entry_digest:
                    raise ExternalError("revision_conflict", "EXTERNAL_CATALOG_ENTRY_CHANGED")
                if entry.namespace != connection.namespace or entry.expires_at <= now:
                    raise ExternalError("stale_authority", "EXTERNAL_CATALOG_STALE")
                if item.decision == "approved" and review_blockers(entry):
                    raise ExternalError("denial", "EXTERNAL_CATALOG_ENTRY_BLOCKED")
                if (
                    item.decision == "approved"
                    and entry.kind == "tool"
                    and (entry.mapped_operation is None)
                ):
                    raise ExternalError("denial", "EXTERNAL_CATALOG_ENTRY_UNMAPPED")
                rows.append((item.entry, item.entry_digest, item.decision, item.note))
        except ExternalError as error:
            await self._deny(project, actor, "catalog.review", "catalog", connection_id, error)
            raise

        async def compute() -> Json:
            event = self._event(
                project,
                actor,
                "catalog.review",
                "catalog",
                connection_id,
                "allowed",
                "CATALOG_REVIEWED",
                {
                    "approved": sum(1 for row in rows if row[2] == "approved"),
                    "rejected": sum(1 for row in rows if row[2] == "rejected"),
                    "digest": digest([[str(r[0]), r[1], r[2]] for r in rows]),
                },
            )
            reviewed = await self._db(
                self._store.review_catalog, project, connection_id, rows, event
            )
            return {"entries": [entry_summary(entry) for entry in reviewed]}

        return await self._idempotent(
            project,
            request_id,
            "catalog.review",
            [str(connection_id), expected_revision, [[str(r[0]), r[1], r[2], r[3]] for r in rows]],
            compute,
        )

    async def revoke(
        self,
        project: UUID,
        actor: Actor,
        connection_id: UUID,
        expected_revision: int,
        request_id: UUID,
    ) -> Json:
        """Fence new calls and record the revocation, then invalidate cached catalogs and
        previews, disable refresh and delete local credentials. Remote revocation is recorded
        separately (unconfirmed until checked)."""

        async def compute() -> Json:
            connection = await self._db(self._store.connection, project, connection_id)
            saved = connection
            if connection.status != "revoked":
                if connection.revision != expected_revision:
                    raise ExternalError("revision_conflict", "EXTERNAL_CONNECTION_REVISION_CHANGED")
                with self._trace.operation(project, "external.revoke"):
                    self._permits.fence(connection.id, connection.grant_generation)
                    saved = await self._db(
                        self._store.update_connection,
                        connection.model_copy(
                            update={
                                "status": "revoked",
                                "revoked_at": self._clock.now(),
                                "remote_revocation": "unconfirmed",
                                "revision": connection.revision + 1,
                            }
                        ),
                        connection.revision,
                        self._event(
                            project,
                            actor,
                            "connection.revoke",
                            "connection",
                            connection.id,
                            "allowed",
                            "CONNECTION_REVOKED",
                            {"remote": "unconfirmed"},
                        ),
                    )
                    self._trace.record(
                        correlation=correlation(project, connection.id), code="CONNECTION_REVOKED"
                    )
            # Everything below is cleanup of an already durable revocation. It is repeatable:
            # revoking again finishes whatever a crash or a locked secret store left behind.
            if self._oauth is not None:
                self._oauth.forget(connection.id)
            await self._db(self._store.expire_catalog, project, connection.id, self._clock.now())
            await self._db(self._store.invalidate_previews, project, connection.id)
            deleted = await self._forget_credentials(
                (connection.credential_ref, connection.installation_credential_ref)
            )
            await self._db(
                self._store.append_audit,
                self._event(
                    project,
                    actor,
                    "connection.forget_credentials",
                    "connection",
                    connection.id,
                    "recorded",
                    "LOCAL_CREDENTIALS_FAILED" if "failed" in deleted else "LOCAL_CREDENTIALS_GONE",
                    {"deleted": deleted.count("deleted"), "failed": deleted.count("failed")},
                ),
            )
            return {"connection": connection_view(saved), "local_credentials": deleted}

        try:
            return await self._idempotent(
                project,
                request_id,
                "connection.revoke",
                [str(connection_id), expected_revision],
                compute,
            )
        except ExternalError as error:
            await self._deny(
                project, actor, "connection.revoke", "connection", connection_id, error
            )
            raise

    async def _forget_credentials(self, refs: tuple[CredentialRef | None, ...]) -> list[str]:
        """Delete local secrets, and the refresh token beside each access token."""
        results: list[str] = []
        for ref in refs:
            if ref is None or ref.store != self._secrets.name:
                continue
            try:
                found = await asyncio.to_thread(self._secrets.delete, ref)
                await asyncio.to_thread(
                    self._secrets.delete,
                    ref.model_copy(update={"service": "buildlens.external.refresh"}),
                )
            except Exception:
                results.append("failed")
            else:
                results.append("deleted" if found else "absent")
        return results

    # ------------------------------------------------------------- CI profiles

    async def propose_ci_profile(
        self, project: UUID, actor: Actor, profile: CIExecutionProfile, request_id: UUID
    ) -> Json:
        """A paired browser may propose; only the terminal operator can approve."""
        self._enabled()
        try:
            if not self._settings.ci_enabled:
                raise ExternalError("disabled", "EXTERNAL_CI_DISABLED")
            if profile.project != project or profile.review_status != "proposed":
                raise ExternalError("invalid", "EXTERNAL_CI_PROFILE_INVALID")
            connection = await self._db(self._store.connection, project, profile.connection)
            reasons = profile_reasons(profile, connection)
            if reasons:
                raise ExternalError("denial", _code("EXTERNAL_" + reasons[0]))
        except ExternalError as error:
            await self._deny(project, actor, "ci_profile.propose", "ci_profile", profile.id, error)
            raise

        async def compute() -> Json:
            saved = await self._db(
                self._store.insert_ci_profile,
                profile,
                self._event(
                    project,
                    actor,
                    "ci_profile.propose",
                    "ci_profile",
                    profile.id,
                    "allowed",
                    "CI_PROFILE_PROPOSED",
                    {"digest": profile.digest},
                ),
            )
            return ci_view(saved)

        return await self._idempotent(
            project, request_id, "ci_profile.propose", profile.model_dump(mode="json"), compute
        )

    async def approve_ci_profile(
        self,
        project: UUID,
        actor: Actor,
        profile_id: UUID,
        profile_digest: str,
        expected_revision: int,
        request_id: UUID,
    ) -> Json:
        self._enabled()
        try:
            if not actor.terminal:
                raise ExternalError("terminal_auth_required", "EXTERNAL_TERMINAL_REQUIRED")
            if not self._settings.ci_enabled:
                raise ExternalError("disabled", "EXTERNAL_CI_DISABLED")
            profile = await self._db(self._store.ci_profile, project, profile_id)
            if profile.revision != expected_revision:
                raise ExternalError("revision_conflict", "EXTERNAL_CI_PROFILE_REVISION_CHANGED")
            if profile.digest != profile_digest:
                raise ExternalError("revision_conflict", "EXTERNAL_CI_PROFILE_DIGEST_CHANGED")
            if profile.review_status not in {"proposed", "suspended"}:
                raise ExternalError("stale_authority", "EXTERNAL_CI_PROFILE_NOT_REVIEWABLE")
            connection = await self._db(self._store.connection, project, profile.connection)
            reasons = profile_reasons(profile, connection)
            if reasons:
                raise ExternalError("denial", _code("EXTERNAL_" + reasons[0]))
        except ExternalError as error:
            await self._deny(project, actor, "ci_profile.approve", "ci_profile", profile_id, error)
            raise

        async def compute() -> Json:
            approved = profile.model_copy(
                update={
                    "review_status": "approved",
                    "reviewed_at": self._clock.now(),
                    "revision": profile.revision + 1,
                }
            )
            saved = await self._db(
                self._store.update_ci_profile,
                approved,
                profile.revision,
                self._event(
                    project,
                    actor,
                    "ci_profile.approve",
                    "ci_profile",
                    profile.id,
                    "allowed",
                    "CI_PROFILE_APPROVED",
                    {"digest": profile.digest},
                ),
            )
            return ci_view(saved)

        return await self._idempotent(
            project,
            request_id,
            "ci_profile.approve",
            [str(profile_id), profile_digest, expected_revision],
            compute,
        )

    async def ci_profiles(self, project: UUID, cursor: str | None, limit: int) -> Page:
        return await self._db(self._store.list_ci_profiles, project, cursor, limit)

    # ------------------------------------------------------------------ preview

    async def preview(self, project: UUID, actor: Actor, request: PreviewRequest) -> Json:
        self._enabled()

        async def compute() -> Json:
            try:
                with self._trace.operation(project, "external.preview"):
                    preview = await self._prepare(project, actor, request)
                    self._trace.record(
                        correlation=correlation(project, preview.id),
                        effect=preview.effect,
                        code="PREVIEW_CREATED",
                    )
            except ExternalError as error:
                await self._deny(project, actor, "preview.create", "preview", None, error)
                raise
            return preview_view(preview)

        return await self._idempotent(
            project,
            request.request_id,
            "preview.create",
            request.model_dump(mode="json") | {"session": actor.session_digest},
            compute,
        )

    async def _prepare(
        self, project: UUID, actor: Actor, request: PreviewRequest
    ) -> ExternalPreview:
        connection = await self._db(self._store.connection, project, request.connection)
        if connection.revision != request.expected_connection_revision:
            raise ExternalError("revision_conflict", "EXTERNAL_CONNECTION_REVISION_CHANGED")
        if connection.status != "active":
            raise ExternalError("stale_authority", "EXTERNAL_CONNECTION_NOT_ACTIVE")
        if self._permits.fenced(connection.id, connection.grant_generation):
            raise ExternalError("stale_authority", "EXTERNAL_CONNECTION_FENCED")
        adapter = self._adapter(connection.provider)
        operation = adapter.profile.operation(request.operation)
        if operation.provider != connection.provider:
            raise ExternalError("unsupported_contract", "EXTERNAL_OPERATION_PROVIDER_MISMATCH")
        self._effect_enabled(operation)
        if operation.effect == "remote_mutation":
            installation = operation.protocol == "rest" and (
                connection.installation_credential_ref is not None
            )
            verified = connection.installation_subject if installation else connection.subject
            if verified is None:
                raise ExternalError("stale_authority", "EXTERNAL_SUBJECT_UNVERIFIED")
        ci_profile: CIExecutionProfile | None = None
        injected: Json = {}
        if operation.requires_ci_profile:
            if request.ci_profile is None:
                raise ExternalError("denial", "EXTERNAL_CI_PROFILE_REQUIRED")
            ci_profile = await self._db(self._store.ci_profile, project, request.ci_profile)
            if ci_profile.connection != connection.id:
                raise ExternalError("denial", "EXTERNAL_CI_PROFILE_CONNECTION_MISMATCH")
            self._ci_current(ci_profile, connection)
            names = {spec.name for spec in operation.arguments if spec.injected}
            bound: Json = {
                "workflow": ci_profile.workflow_path.rsplit("/", 1)[-1],
                "ref": ci_profile.protected_ref.removeprefix("refs/tags/"),
                "expected_commit": ci_profile.resolved_commit,
                "max_attempt": 1 + ci_profile.limits.max_reruns,
            }
            injected |= {key: value for key, value in bound.items() if key in names}
        elif request.ci_profile is not None:
            raise ExternalError("invalid", "EXTERNAL_CI_PROFILE_NOT_APPLICABLE")
        if operation.reconciliation == "correlation":
            injected["correlation"] = digest(
                [str(project), str(request.request_id)], domain="external-correlation.v1"
            )[:24]
        arguments = _validate_arguments(operation, request.arguments, injected)
        outbound = {
            spec.name: arguments[spec.name]
            for spec in operation.arguments
            if spec.name in arguments
            and not spec.injected
            and (spec.outbound_content or operation.sends_project_data)
        }
        disclosure = outbound_disclosure(
            self._disclosure.resolve, project, outbound, request.content_sources
        )
        for value in outbound.values():
            if isinstance(value, str) and deployment_command_reasons(value):
                raise ExternalError("denial", "EXTERNAL_DEPLOYMENT_COMMAND_IN_CONTENT")
        schema_digest = digest(
            [spec.model_dump(mode="json") for spec in operation.arguments],
            domain="operation-schema.v1",
        )
        provider_version = connection.protocol_version or "rest"
        if operation.protocol == "mcp":
            entries = await self._db(
                self._store.catalog, project, connection.id, connection.grant_generation
            )
            entry = approved_entry(entries, connection, operation.remote_name, self._clock.now())
            if entry is None:
                raise ExternalError("stale_authority", "EXTERNAL_CATALOG_ENTRY_NOT_APPROVED")
            schema = entry.normalized.get("schemas")
            remote = schema.get("inputSchema") if isinstance(schema, dict) else None
            if not isinstance(remote, dict):
                raise ExternalError("unsupported_contract", "EXTERNAL_REMOTE_SCHEMA_MISSING")
            if self._schema is None or not self._schema.available():
                raise ExternalError("unavailable", "EXTERNAL_SCHEMA_VALIDATOR_UNAVAILABLE")
            if self._schema.validate(remote, dict(arguments)):
                raise ExternalError("invalid", "EXTERNAL_ARGUMENTS_REJECTED_BY_REMOTE_SCHEMA")
            schema_digest = digest([schema_digest, entry.schema_digest, entry.entry_digest])
            provider_version = entry.protocol_version
        side_effects: list[str] = []
        if ci_profile is not None:
            reasons = input_reasons(ci_profile, arguments.get("inputs"))
            if reasons:
                raise ExternalError("denial", _code("EXTERNAL_" + reasons[0]))
            side_effects.extend(
                [
                    "CI_RUNS_ON_" + ci_profile.runner_class.upper(),
                    "CI_MAX_MINUTES_" + str(ci_profile.limits.max_minutes),
                    "CI_MAX_JOBS_" + str(ci_profile.limits.max_jobs),
                    "CI_USES_ORIGINAL_ACTOR_PRIVILEGES",
                ]
            )
        envelope = adapter.envelope(connection, operation, arguments)
        if envelope.kind != ("mutation" if operation.effect == "remote_mutation" else "read"):
            raise ExternalError("unsupported_contract", "EXTERNAL_ENVELOPE_EFFECT_MISMATCH")
        if envelope.origin != connection.origin and not (
            operation.protocol == "rest" and envelope.origin in adapter.profile.default_origins
        ):
            raise ExternalError("denial", "EXTERNAL_ENVELOPE_DESTINATION_CHANGED")
        if len(envelope.wire_body()) > self.limits.max_request_body_bytes:
            raise ExternalError("exhausted_budget", "EXTERNAL_REQUEST_TOO_LARGE")
        if outbound:
            side_effects.append("PROJECT_DATA_LEAVES_BUILDLENS")
        if operation.effect == "remote_mutation":
            side_effects.append("REMOTE_STATE_CHANGES")
        target = target_key(connection, operation, arguments)
        now = self._clock.now()
        principal = (
            connection.subject
            if operation.protocol == "mcp"
            else (connection.installation_subject or connection.subject)
        )
        draft = ExternalPreview(
            id=uuid4(),
            project=project,
            request_id=request.request_id,
            session_digest=actor.session_digest,
            principal=principal,
            connection=connection.id,
            provider=connection.provider,
            operation=operation.name,
            effect=operation.effect,
            resource=connection.resource,
            target=target,
            target_revision=_revision(arguments, operation),
            payload={
                "operation": operation.name,
                "remote_name": operation.remote_name,
                "destination": envelope.origin + envelope.path,
                "method": envelope.method,
                "arguments": arguments,
            },
            envelope_digest=envelope.digest,
            wire_body_digest=envelope.body_digest,
            provider_version=provider_version,
            schema_digest=schema_digest,
            grant_generation=connection.grant_generation,
            evidence_refs=request.evidence_refs,
            disclosure=disclosure.model_dump(mode="json"),
            ci_profile=ci_profile.id if ci_profile else None,
            ci_profile_digest=ci_profile.digest if ci_profile else None,
            side_effects=tuple(sorted(side_effects)),
            max_effect=operation.effect,
            created_at=now,
            expires_at=now + timedelta(seconds=self.limits.preview_seconds),
            digest="0" * 64,
        )
        preview = draft.model_copy(
            update={"digest": digest(draft.binding(), domain="external-preview.v1")}
        )
        return await self._db(
            self._store.insert_preview,
            preview,
            self._event(
                project,
                actor,
                "preview.create",
                "preview",
                preview.id,
                "allowed",
                "PREVIEW_CREATED",
                {
                    "digest": preview.digest,
                    "effect": preview.effect,
                    "envelope": preview.envelope_digest,
                },
            ),
        )

    def _effect_enabled(self, operation: OperationSpec) -> None:
        if operation.effect == "remote_mutation" and not self._settings.writes_enabled:
            raise ExternalError("disabled", "EXTERNAL_WRITES_DISABLED")
        if operation.requires_ci_profile and not self._settings.ci_enabled:
            raise ExternalError("disabled", "EXTERNAL_CI_DISABLED")
        if operation.name == "github.create_review" and not (
            self._settings.review_publication_enabled
        ):
            raise ExternalError("disabled", "EXTERNAL_REVIEW_PUBLICATION_DISABLED")

    def _ci_current(self, profile: CIExecutionProfile, connection: ConnectionRecord) -> None:
        if profile.review_status != "approved":
            raise ExternalError("stale_authority", "EXTERNAL_CI_PROFILE_NOT_APPROVED")
        reasons = profile_reasons(profile, connection)
        if reasons:
            raise ExternalError("denial", _code("EXTERNAL_" + reasons[0]))

    async def get_preview(self, project: UUID, preview: UUID) -> Json:
        return preview_view(await self._db(self._store.preview, project, preview))

    # --------------------------------------------------- admit, dispatch, settle

    async def approve(
        self,
        project: UUID,
        actor: Actor,
        preview_id: UUID,
        preview_digest: str,
        request_id: UUID,
    ) -> Json:
        self._enabled()

        async def compute() -> Json:
            return await self._approve(project, actor, preview_id, preview_digest)

        return await self._idempotent(
            project,
            request_id,
            "preview.approve",
            [str(preview_id), preview_digest, actor.session_digest],
            compute,
        )

    async def _approve(
        self, project: UUID, actor: Actor, preview_id: UUID, preview_digest: str
    ) -> Json:
        await self._recover_leftovers(project)
        attempt_id = uuid4()
        self._running.add(attempt_id)
        try:
            return await self._admit(project, actor, preview_id, preview_digest, attempt_id)
        finally:
            self._running.discard(attempt_id)

    async def _admit(
        self,
        project: UUID,
        actor: Actor,
        preview_id: UUID,
        preview_digest: str,
        attempt_id: UUID,
    ) -> Json:
        try:
            preview = await self._db(self._store.preview, project, preview_id)
            if not actor.terminal and actor.session_digest != preview.session_digest:
                raise ExternalError("denial", "EXTERNAL_PREVIEW_SESSION_MISMATCH")
            connection = await self._db(self._store.connection, project, preview.connection)
            adapter = self._adapter(connection.provider)
            operation = adapter.profile.operation(preview.operation)
            self._effect_enabled(operation)
            entries = (
                await self._db(
                    self._store.catalog, project, connection.id, connection.grant_generation
                )
                if operation.protocol == "mcp"
                else []
            )
            ci_profile = (
                await self._db(self._store.ci_profile, project, preview.ci_profile)
                if preview.ci_profile
                else None
            )
            now = self._clock.now()

            def recheck(locked: ExternalPreview) -> None:
                if locked.state != "open":
                    raise ExternalError("stale_authority", "EXTERNAL_PREVIEW_NOT_OPEN")
                if locked.digest != preview_digest or locked.digest != digest(
                    locked.binding(), domain="external-preview.v1"
                ):
                    raise ExternalError("revision_conflict", "EXTERNAL_PREVIEW_DIGEST_MISMATCH")
                if locked.expires_at <= now:
                    raise ExternalError("expired_pairing", "EXTERNAL_PREVIEW_EXPIRED")
                if connection.status != "active" or (
                    connection.grant_generation != locked.grant_generation
                ):
                    raise ExternalError("stale_authority", "EXTERNAL_GRANT_CHANGED")
                if self._permits.fenced(connection.id, connection.grant_generation):
                    raise ExternalError("stale_authority", "EXTERNAL_CONNECTION_FENCED")
                if (
                    operation.protocol == "mcp"
                    and approved_entry(entries, connection, operation.remote_name, now) is None
                ):
                    raise ExternalError("stale_authority", "EXTERNAL_CATALOG_STALE")
                if locked.ci_profile is not None:
                    if ci_profile is None or ci_profile.digest != locked.ci_profile_digest:
                        raise ExternalError("stale_authority", "EXTERNAL_CI_PROFILE_CHANGED")
                    self._ci_current(ci_profile, connection)

            approval = ExternalApproval(
                id=uuid4(),
                project=project,
                preview=preview.id,
                preview_digest=preview_digest,
                actor=actor.name,
                auth_channel=actor.channel,
                session_digest=actor.session_digest,
                approved_at=now,
                consumed_at=now,
            )
            attempt = ExternalAttempt(
                id=attempt_id,
                project=project,
                approval=approval.id,
                preview=preview.id,
                connection=connection.id,
                operation=operation.name,
                target_key=preview.target
                if operation.effect == "remote_mutation"
                else ("read:" + str(preview.id)),
                state="admitted",
                created_at=now,
                updated_at=now,
            )
            with self._trace.operation(project, "external.admit"):
                try:
                    admitted = await self._db(
                        self._store.admit,
                        project,
                        preview.id,
                        preview_digest,
                        approval,
                        attempt,
                        self._event(
                            project,
                            actor,
                            "attempt.admit",
                            "attempt",
                            attempt.id,
                            "allowed",
                            "ATTEMPT_ADMITTED",
                            {"preview": preview.digest, "approval_channel": actor.channel},
                        ),
                        recheck,
                    )
                except ExternalError:
                    raise
                except Exception:
                    # Admission and its audit row commit together; nothing was admitted or sent.
                    raise ExternalError(
                        "audit_unavailable", "EXTERNAL_ADMISSION_UNAVAILABLE"
                    ) from None
                self._trace.record(
                    correlation=correlation(project, admitted.id), state=admitted.state
                )
        except ExternalError as error:
            await self._deny(project, actor, "attempt.admit", "approval", preview_id, error)
            raise
        return await self._dispatch(
            project, actor, connection, adapter, operation, preview, admitted, ci_profile
        )

    async def _dispatch(
        self,
        project: UUID,
        actor: Actor,
        connection: ConnectionRecord,
        adapter: ProviderAdapter,
        operation: OperationSpec,
        preview: ExternalPreview,
        attempt: ExternalAttempt,
        ci_profile: CIExecutionProfile | None,
    ) -> Json:
        arguments = preview.payload.get("arguments")
        if not isinstance(arguments, dict):
            raise ExternalError("invalid", "EXTERNAL_PREVIEW_PAYLOAD_INVALID")
        mutation = operation.effect == "remote_mutation"
        async with self._guard:
            if mutation and attempt.target_key in self._targets:
                await self._settle(
                    project,
                    attempt,
                    ("admitted",),
                    ExternalEffectResult(
                        state="cancelled_before_send", code="EXTERNAL_TARGET_BUSY"
                    ),
                    "not_required",
                )
                raise ExternalError("duplicate_intent", "EXTERNAL_TARGET_BUSY", attempt=attempt.id)
            if mutation:
                self._targets.add(attempt.target_key)
        try:
            with self._trace.operation(project, "external.dispatch"):
                return await self._dispatch_locked(
                    project,
                    actor,
                    connection,
                    adapter,
                    operation,
                    preview,
                    attempt,
                    arguments,
                    ci_profile,
                )
        finally:
            # No lock: awaiting one here could be cancelled and leave the target held.
            if mutation:
                self._targets.discard(attempt.target_key)

    async def _dispatch_locked(
        self,
        project: UUID,
        actor: Actor,
        connection: ConnectionRecord,
        adapter: ProviderAdapter,
        operation: OperationSpec,
        preview: ExternalPreview,
        attempt: ExternalAttempt,
        arguments: Json,
        ci_profile: CIExecutionProfile | None,
    ) -> Json:
        role: Literal["primary", "installation"] = (
            "installation"
            if operation.protocol == "rest" and (connection.installation_credential_ref is not None)
            else "primary"
        )
        try:
            credential = await self._credential(connection, role)
            envelope = adapter.envelope(connection, operation, arguments)
            if envelope.digest != preview.envelope_digest:
                raise ExternalError("stale_authority", "EXTERNAL_ENVELOPE_CHANGED")
            check = adapter.precondition(connection, operation, arguments)
            if check is not None:
                precheck = check.evaluate(await self._read(check.envelope, connection, credential))
                if not precheck.ok:
                    raise ExternalError("stale_authority", _code(precheck.code))
        except ExternalError as error:
            return await self._never_sent(
                project,
                attempt,
                error.code,
                "denied" if error.kind != "unavailable" else "cancelled_before_send",
            )
        except TransportFailure as failure:
            return await self._never_sent(project, attempt, failure.code)
        except PermitRefusedError as refused:
            return await self._never_sent(project, attempt, "EXTERNAL_" + refused.code)
        except asyncio.CancelledError:
            await asyncio.shield(self._never_sent(project, attempt, "EXTERNAL_CANCELLED"))
            raise
        except Exception:
            return await self._never_sent(project, attempt, "EXTERNAL_PRECONDITION_FAULT")

        async def cas(permit_digest: str, nonce_digest: str) -> None:
            await self._db(
                self._store.begin_dispatch,
                project,
                attempt.id,
                connection.grant_generation,
                permit_digest,
                nonce_digest,
                self._event(
                    project,
                    actor,
                    "attempt.dispatch",
                    "attempt",
                    attempt.id,
                    "allowed",
                    "DISPATCH_BEGIN",
                    {"permit": permit_digest},
                ),
            )

        state: AttemptState
        mutation = operation.effect == "remote_mutation"
        try:
            if mutation:
                response = await asyncio.wait_for(
                    self._send(
                        envelope, connection, credential, attempt=attempt.id, permit_hook=cas
                    ),
                    timeout=self.limits.deadline_seconds,
                )
            else:

                async def before_send() -> None:
                    await cas(envelope.digest, digest([str(attempt.id), envelope.digest]))

                response = await asyncio.wait_for(
                    self._read(
                        envelope,
                        connection,
                        credential,
                        safe_retry=operation.safe_retry,
                        before_send=before_send,
                    ),
                    timeout=self.limits.deadline_seconds,
                )
        except ExternalError as error:
            settled = await self._interrupted(
                project,
                attempt,
                mutation,
                error.code,
                unsent="denied",
                sent="delivery_unknown" if mutation else "cancelled_before_send",
            )
            return self._outcome(settled, mutation, error.code)
        except PermitRefusedError as refused:
            # A permit refused because it was already used means an earlier send happened.
            used = refused.code == "PERMIT_ALREADY_USED"
            settled = await self._interrupted(
                project,
                attempt,
                mutation,
                "EXTERNAL_" + refused.code,
                sent="delivery_unknown" if used else "cancelled_before_send",
            )
            return self._outcome(settled, mutation, "EXTERNAL_" + refused.code)
        except TransportFailure as failure:
            settled = await self._interrupted(
                project,
                attempt,
                mutation,
                failure.code,
                sent="cancelled_before_send"
                if failure.phase == "before_send"
                else "delivery_unknown",
            )
            return attempt_view(settled) | {"code": _code(failure.code)}
        except TimeoutError:
            settled = await self._interrupted(project, attempt, mutation, "EXTERNAL_DEADLINE")
            return self._outcome(settled, mutation, "EXTERNAL_DEADLINE")
        except asyncio.CancelledError:
            await asyncio.shield(
                self._interrupted(project, attempt, mutation, "EXTERNAL_CANCELLED")
            )
            raise
        except Exception:
            settled = await self._interrupted(
                project, attempt, mutation, "EXTERNAL_TRANSPORT_FAULT"
            )
            return self._outcome(settled, mutation, "EXTERNAL_TRANSPORT_FAULT")

        if mutation:
            return await self._after_response(
                project,
                actor,
                connection,
                credential,
                adapter,
                operation,
                arguments,
                attempt,
                response,
                ci_profile,
            )
        try:
            read = adapter.interpret_read(operation, response, self.limits, arguments)
        except Exception:
            read = ExternalReadResult(
                outcome="unavailable", operation=operation.name, code="MALFORMED_RESPONSE"
            )
        state = (
            "succeeded"
            if read.outcome in {"complete", "partial", "empty"}
            else "provider_rejection"
            if read.outcome == "denied"
            else "malformed_response"
            if read.code == "MALFORMED_RESPONSE"
            else "tool_error"
            if read.code == "TOOL_ERROR"
            else "json_rpc_error"
            if read.code == "JSON_RPC_ERROR"
            else "provider_rejection"
        )
        read = read.model_copy(update={"observed_at": self._clock.now()})
        if state == "succeeded":
            try:
                await self._db(
                    self._store.record_observation,
                    project,
                    attempt.id,
                    read,
                    {
                        "items": list(read.items),
                        "gaps": list(read.gaps),
                        "continuation": read.continuation,
                        "outcome": read.outcome,
                    },
                )
            except Exception:
                await self._interrupted(
                    project, attempt, mutation, "EXTERNAL_OBSERVATION_UNAVAILABLE"
                )
                raise ExternalError(
                    "unavailable", "EXTERNAL_OBSERVATION_UNAVAILABLE", attempt=attempt.id
                ) from None
        settled = await self._conclude(
            project,
            attempt,
            "dispatching",
            ExternalEffectResult(
                state=state,
                code=read.code,
                observed={
                    "outcome": read.outcome,
                    "gaps": list(read.gaps),
                    "items": len(read.items),
                    "result_digest": read.result_digest,
                },
            ),
            "not_required",
        )
        return attempt_view(settled) | {"read": read.model_dump(mode="json")}

    async def _after_response(
        self,
        project: UUID,
        actor: Actor,
        connection: ConnectionRecord,
        credential: SecretMaterial | None,
        adapter: ProviderAdapter,
        operation: OperationSpec,
        arguments: Json,
        attempt: ExternalAttempt,
        response: WireResponse,
        ci_profile: CIExecutionProfile | None,
    ) -> Json:
        """Settle the provider's answer first. The postcondition only adds to that record."""
        try:
            effect = adapter.interpret_effect(operation, response, arguments)
        except Exception:
            effect = ExternalEffectResult(state="malformed_response", code="MALFORMED_RESPONSE")
        if effect.state in {"malformed_response", "json_rpc_error", "tool_error"} and (
            response.status < 400
        ):
            # A failure after possible dispatch stays uncertain unless the provider
            # establishes that no effect happened.
            effect = effect.model_copy(
                update={"state": "delivery_unknown", "code": effect.code or effect.state.upper()}
            )
        settled = await asyncio.shield(
            self._conclude(
                project,
                attempt,
                "dispatching",
                effect,
                "pending" if effect.state == "delivery_unknown" else "not_required",
            )
        )
        if settled.state != "succeeded":
            return attempt_view(settled)
        extra = await self._ci_drift(project, actor, ci_profile, effect.observed)
        try:
            post = adapter.postcondition(connection, operation, arguments, effect)
            if post is not None:
                result = post.evaluate(await self._read(post.envelope, connection, credential))
                extra = extra | {"postcondition": result.code, **result.observed}
                if not result.ok and ci_profile is not None:
                    await self._suspend_ci(project, actor, ci_profile, result.code)
                if "ci_drift" not in extra:
                    extra = extra | await self._ci_drift(
                        project, actor, ci_profile, dict(effect.observed) | extra
                    )
        except Exception:
            extra = extra | {"postcondition": "POSTCONDITION_UNAVAILABLE"}
        if not extra:
            return attempt_view(settled)
        try:
            settled = await self._db(
                self._store.observe,
                project,
                attempt.id,
                extra,
                self._clock.now(),
                self._event(
                    project,
                    None,
                    "attempt.observe",
                    "attempt",
                    attempt.id,
                    "recorded",
                    _code(str(extra.get("postcondition", "CI_RUN_MISMATCH"))),
                ),
            )
        except Exception:
            return attempt_view(settled) | {"code": "EXTERNAL_POSTCONDITION_NOT_RECORDED"}
        return attempt_view(settled)

    async def _ci_drift(
        self, project: UUID, actor: Actor, profile: CIExecutionProfile | None, observed: Json
    ) -> Json:
        run = observed.get("run")
        if profile is None or not isinstance(run, dict):
            return {}
        reasons = run_reasons(profile, run)
        if not reasons:
            return {}
        await self._suspend_ci(project, actor, profile, "CI_RUN_MISMATCH")
        return {"ci_drift": reasons}

    def _outcome(self, settled: ExternalAttempt, mutation: bool, code: str) -> Json:
        if mutation and settled.state == "delivery_unknown":
            raise ExternalError("delivery_unknown", "EXTERNAL_DELIVERY_UNKNOWN", attempt=settled.id)
        return attempt_view(settled) | {"code": _code(code)}

    async def _never_sent(
        self,
        project: UUID,
        attempt: ExternalAttempt,
        code: str,
        state: Literal["denied", "cancelled_before_send"] = "cancelled_before_send",
    ) -> Json:
        settled = await self._conclude(
            project,
            attempt,
            "admitted",
            ExternalEffectResult(state=state, code=_code(code)),
            "not_required",
        )
        return attempt_view(settled) | {"code": _code(code)}

    async def _interrupted(
        self,
        project: UUID,
        attempt: ExternalAttempt,
        mutation: bool,
        code: str,
        *,
        unsent: Literal["denied", "cancelled_before_send"] = "cancelled_before_send",
        sent: Literal["delivery_unknown", "cancelled_before_send"] = "delivery_unknown",
    ) -> ExternalAttempt:
        """Settle a dispatch that raised, from the durable state: ``admitted`` was never sent."""
        current = await self._db(self._store.attempt, project, attempt.id)
        if current.state == "admitted":
            current = await self._conclude(
                project,
                attempt,
                "admitted",
                ExternalEffectResult(state=unsent, code=_code(code)),
                "not_required",
            )
        if current.state == "dispatching":
            current = await self._conclude(
                project,
                attempt,
                "dispatching",
                ExternalEffectResult(state=sent, code=_code(code)),
                "pending" if mutation and sent == "delivery_unknown" else "not_required",
            )
        return current

    async def _conclude(
        self,
        project: UUID,
        attempt: ExternalAttempt,
        expected: Literal["admitted", "dispatching"],
        result: ExternalEffectResult,
        reconciliation: Literal["not_required", "pending"],
    ) -> ExternalAttempt:
        """Settle once, tolerating a lost commit acknowledgement and a concurrent recovery."""
        for final in (False, True):
            try:
                return await self._settle(project, attempt, (expected,), result, reconciliation)
            except ExternalError as error:
                if error.code != "EXTERNAL_ATTEMPT_STATE_CHANGED":
                    raise
                return await self._db(self._store.attempt, project, attempt.id)
            except Exception:
                if final:
                    break
        # The outcome could not be recorded. Recovery settles the attempt conservatively.
        raise ExternalError(
            "delivery_unknown" if expected == "dispatching" else "unavailable",
            "EXTERNAL_SETTLEMENT_UNAVAILABLE",
            attempt=attempt.id,
        )

    async def _settle(
        self,
        project: UUID,
        attempt: ExternalAttempt,
        expected: tuple[AttemptState, ...],
        result: ExternalEffectResult,
        reconciliation: Literal["not_required", "pending"],
    ) -> ExternalAttempt:
        return await self._db(
            self._store.settle,
            project,
            attempt.id,
            expected,
            result,
            reconciliation,
            self._clock.now(),
            self._event(
                project,
                None,
                "attempt.settle",
                "attempt",
                attempt.id,
                "recorded",
                _code("SETTLED_" + result.state.upper()),
                {"state": result.state, "code": result.code},
            ),
        )

    async def _suspend_ci(
        self, project: UUID, actor: Actor, profile: CIExecutionProfile, code: str
    ) -> None:
        for final in (False, False, True):
            current = await self._db(self._store.ci_profile, project, profile.id)
            if current.review_status == "suspended":
                return
            try:
                await self._db(
                    self._store.update_ci_profile,
                    current.model_copy(
                        update={"review_status": "suspended", "revision": current.revision + 1}
                    ),
                    current.revision,
                    self._event(
                        project,
                        actor,
                        "ci_profile.suspend",
                        "ci_profile",
                        profile.id,
                        "denied",
                        _code(code),
                    ),
                )
                return
            except ExternalError:
                if final:
                    raise

    # -------------------------------------------------------------- reconcile

    async def reconcile(
        self,
        project: UUID,
        actor: Actor,
        attempt_id: UUID,
        expected_revision: int,
        request_id: UUID,
    ) -> Json:
        """Available while the feature is disabled: outstanding reconciliation is preserved."""

        async def compute() -> Json:
            try:
                await self.recover(project)
                attempt = await self._db(self._store.attempt, project, attempt_id)
                # Recovery only records that the sender died. The operator's request still
                # refers to the same send when that is the one change since they looked.
                recovered = attempt.failure_class in _RECOVERED and (
                    attempt.revision == expected_revision + 1
                )
                if attempt.revision != expected_revision and not recovered:
                    raise ExternalError("revision_conflict", "EXTERNAL_ATTEMPT_REVISION_CHANGED")
                if attempt.state in {"admitted", "dispatching"}:
                    raise ExternalError(
                        "unavailable",
                        "EXTERNAL_ATTEMPT_STILL_RUNNING",
                        attempt=attempt.id,
                        retry_after=self.limits.deadline_seconds,
                    )
                if attempt.state == "cancelled_before_send" and recovered:
                    return attempt_view(attempt)
                if attempt.state != "delivery_unknown" or not attempt.unresolved:
                    raise ExternalError("invalid", "EXTERNAL_ATTEMPT_NOT_UNRESOLVED")
                preview = await self._db(self._store.preview, project, attempt.preview)
                connection = await self._db(self._store.connection, project, attempt.connection)
                if connection.status != "active":
                    raise ExternalError("stale_authority", "EXTERNAL_CONNECTION_NOT_ACTIVE")
                adapter = self._adapter(connection.provider)
                operation = adapter.profile.operation(attempt.operation)
                arguments = preview.payload.get("arguments")
                if not isinstance(arguments, dict):
                    raise ExternalError("invalid", "EXTERNAL_PREVIEW_PAYLOAD_INVALID")
                plan = adapter.reconciliation(connection, operation, arguments, attempt)
                if plan is None:
                    raise ExternalError("unsupported_contract", "EXTERNAL_NO_RECONCILIATION")
                role: Literal["primary", "installation"] = (
                    "installation"
                    if operation.protocol == "rest"
                    and connection.installation_credential_ref is not None
                    else "primary"
                )
                credential = await self._credential(connection, role)
                with self._trace.operation(project, "external.reconcile"):
                    response = await self._read(
                        plan.envelope, connection, credential, safe_retry=True
                    )
                    outcome = plan.evaluate(response)
                    self._trace.record(
                        correlation=correlation(project, attempt.id),
                        outcome=outcome.outcome,
                        candidates=outcome.candidates,
                    )
            except ExternalError as error:
                await self._deny(project, actor, "attempt.reconcile", "attempt", attempt_id, error)
                raise
            except TransportFailure as failure:
                raise ExternalError("unavailable", _code(failure.code)) from None
            except PermitRefusedError as refused:
                raise ExternalError("unavailable", _code("EXTERNAL_" + refused.code)) from None
            except (ValueError, TypeError, LookupError, AttributeError):
                raise ExternalError(
                    "unavailable", "EXTERNAL_RECONCILIATION_RESPONSE_INVALID"
                ) from None
            event = ReconciliationEvent(
                id=uuid4(),
                project=project,
                attempt=attempt.id,
                method=operation.reconciliation,
                outcome=outcome.outcome,
                candidates=outcome.candidates,
                remote_id=outcome.remote_id,
                observed_revision=outcome.revision,
                code=_code(outcome.code),
                observed_at=self._clock.now(),
            )
            result = (
                ExternalEffectResult(state="delivery_unknown", remote_ids=outcome.remote_ids)
                if outcome.outcome == "confirmed_delivered"
                else None
            )
            updated = await self._db(
                self._store.record_reconciliation,
                event,
                result,
                self._event(
                    project,
                    actor,
                    "attempt.reconcile",
                    "attempt",
                    attempt.id,
                    "recorded",
                    _code("RECONCILED_" + outcome.outcome.upper()),
                    {"candidates": outcome.candidates},
                ),
            )
            return attempt_view(updated) | {"reconciliation": event.model_dump(mode="json")}

        return await self._idempotent(
            project,
            request_id,
            "attempt.reconcile",
            [str(attempt_id), expected_revision],
            compute,
        )

    async def recover(self, project: UUID) -> int:
        """Settle up to 64 crash leftovers: ``admitted`` was never sent; ``dispatching`` may
        have been. A leftover is an attempt this process is not running and that is older than
        twice the send deadline, so another live process has long since given up on it."""
        horizon = self._clock.now() - timedelta(seconds=self.limits.deadline_seconds * 2)
        stale = await self._db(self._store.stale_attempts, project, horizon, 64)
        settled = 0
        for attempt in stale:
            if attempt.id in self._running or attempt.target_key in self._targets:
                continue
            unsent = attempt.state == "admitted"
            lost_read = attempt.target_key.startswith("read:")
            result = ExternalEffectResult(
                state="cancelled_before_send" if unsent else "delivery_unknown",
                code="EXTERNAL_RECOVERED_BEFORE_SEND"
                if unsent
                else "EXTERNAL_RECOVERED_AFTER_DISPATCH",
            )
            try:
                await self._settle(
                    project,
                    attempt,
                    (attempt.state,),
                    result,
                    "not_required" if unsent or lost_read else "pending",
                )
            except ExternalError as error:
                if error.code != "EXTERNAL_ATTEMPT_STATE_CHANGED":
                    raise
            else:
                settled += 1
        return settled

    async def _recover_leftovers(self, project: UUID) -> None:
        """Recovery beside another request. That request must not fail because this did."""
        with suppress(Exception):
            await self.recover(project)

    async def attempt(self, project: UUID, attempt_id: UUID) -> Json:
        await self._recover_leftovers(project)
        attempt = await self._db(self._store.attempt, project, attempt_id)
        events = await self._db(self._store.reconciliations, project, attempt_id)
        observation = await self._db(self._store.observation, project, attempt_id)
        return attempt_view(attempt) | {
            "reconciliations": [event.model_dump(mode="json") for event in events],
            "observation": observation,
        }

    async def attempts(self, project: UUID, cursor: str | None, limit: int) -> Page:
        await self._recover_leftovers(project)
        return await self._db(self._store.list_attempts, project, cursor, limit)

    async def audit(self, project: UUID, cursor: str | None, limit: int) -> Page:
        return await self._db(self._store.list_audit, project, cursor, limit)


def target_key(connection: ConnectionRecord, operation: OperationSpec, arguments: Json) -> str:
    return digest(
        [
            str(connection.project),
            connection.provider,
            connection.resource,
            operation.permission_group,
            [arguments.get(name) for name in operation.target_fields],
        ],
        domain="external-target.v1",
    )


def _revision(arguments: Json, operation: OperationSpec) -> str | None:
    if operation.revision_field is None:
        return None
    value = arguments.get(operation.revision_field)
    return str(value) if value is not None else None


def _retry_after(response: WireResponse) -> float | None:
    value = response.header("retry-after")
    if value is None:
        return None
    try:
        seconds = float(value)
    except ValueError:
        return None
    return seconds if 0 <= seconds <= 30 else None


def _code(value: str) -> str:
    cleaned = re.sub(r"[^A-Z0-9_]", "_", value.upper())[:80]
    return cleaned or "UNKNOWN"


def connection_view(record: ConnectionRecord) -> Json:
    data: Json = record.model_dump(mode="json", exclude={"metadata"})
    data["namespace"] = record.namespace
    return data


def preview_view(preview: ExternalPreview) -> Json:
    data: Json = preview.model_dump(mode="json")
    return data


def attempt_view(attempt: ExternalAttempt) -> Json:
    data: Json = attempt.model_dump(mode="json")
    return data | {"unresolved": attempt.unresolved}


def ci_view(profile: CIExecutionProfile) -> Json:
    data: Json = profile.model_dump(mode="json")
    return data | {"digest": profile.digest}
