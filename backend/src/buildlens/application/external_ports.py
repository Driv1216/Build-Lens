"""Typed ports for Stage 35 governed integrations. Infrastructure implements every one."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal, Protocol
from uuid import UUID

from pydantic import JsonValue, SecretStr

from buildlens.application.tool_policy import Disclosure
from buildlens.domain.external import (
    AttemptState,
    CatalogEntry,
    CIExecutionProfile,
    ConnectionRecord,
    ContentSource,
    CredentialRef,
    ExternalApproval,
    ExternalAttempt,
    ExternalAuditEvent,
    ExternalEffectResult,
    ExternalLimits,
    ExternalPreview,
    ExternalReadResult,
    ExternalRequestEnvelope,
    Json,
    OperationSpec,
    ProviderProfile,
    ReconciliationEvent,
    ReconciliationStatus,
    SecretMaterial,
    StoredResponse,
    TransportPermit,
)


class Clock(Protocol):
    def now(self) -> datetime: ...

    def epoch(self) -> float: ...


class SecretStore(Protocol):
    """Operator-provisioned OS secret store. Never falls back to plaintext."""

    name: Literal["macos_keychain", "test"]

    def available(self) -> bool: ...

    def read(self, ref: CredentialRef) -> SecretStr: ...

    def write(self, ref: CredentialRef, value: SecretStr) -> None: ...

    def delete(self, ref: CredentialRef) -> bool: ...


@dataclass(frozen=True, slots=True)
class WireResponse:
    """A bounded, already-parsed response. Only allowlisted headers survive."""

    status: int
    content_type: str
    body: JsonValue
    events: tuple[JsonValue, ...] = ()
    headers: tuple[tuple[str, str], ...] = ()
    bytes_read: int = 0

    def header(self, name: str) -> str | None:
        for key, value in self.headers:
            if key == name:
                return value
        return None


class TransportFailure(Exception):
    """A send failure classified by whether bytes may have reached the provider."""

    def __init__(self, phase: Literal["before_send", "after_send"], code: str) -> None:
        super().__init__(code)
        self.phase = phase
        self.code = code


class GuardedSender(Protocol):
    """The only path to external traffic. Every physical send redeems the permit first."""

    async def send(
        self,
        envelope: ExternalRequestEnvelope,
        permit: TransportPermit,
        credential: SecretMaterial | None,
        limits: ExternalLimits,
    ) -> WireResponse: ...


@dataclass(frozen=True, slots=True)
class CheckResult:
    ok: bool
    code: str
    observed: Json = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class ReconcileResult:
    outcome: ReconciliationStatus
    candidates: int
    code: str
    remote_id: str | None = None
    revision: str | None = None
    remote_ids: Json = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class RemoteCheck:
    """A separately governed read (own permit) and a pure evaluation of its response."""

    envelope: ExternalRequestEnvelope
    evaluate: Callable[[WireResponse], CheckResult]


@dataclass(frozen=True, slots=True)
class RemoteReconciliation:
    envelope: ExternalRequestEnvelope
    evaluate: Callable[[WireResponse], ReconcileResult]


@dataclass(frozen=True, slots=True)
class SubjectCheck:
    """Verifies one remote subject with the credential bound to ``role``."""

    role: Literal["primary", "installation"]
    check: RemoteCheck
    catalog_tool: str | None = None
    """A curated MCP tool that must already be operator-approved before this check runs."""


@dataclass(frozen=True, slots=True)
class DiscoveryPage:
    entries: tuple[Json, ...]
    cursor: str | None
    protocol_version: str | None = None
    gaps: tuple[str, ...] = ()


class ProviderAdapter(Protocol):
    """A reviewed provider contract. Envelope construction and evaluation are pure."""

    @property
    def profile(self) -> ProviderProfile: ...

    def envelope(
        self, connection: ConnectionRecord, operation: OperationSpec, arguments: Json
    ) -> ExternalRequestEnvelope: ...

    def interpret_read(
        self,
        operation: OperationSpec,
        response: WireResponse,
        limits: ExternalLimits,
        arguments: Json,
    ) -> ExternalReadResult: ...

    def interpret_effect(
        self, operation: OperationSpec, response: WireResponse, arguments: Json
    ) -> ExternalEffectResult: ...

    def precondition(
        self, connection: ConnectionRecord, operation: OperationSpec, arguments: Json
    ) -> RemoteCheck | None: ...

    def postcondition(
        self,
        connection: ConnectionRecord,
        operation: OperationSpec,
        arguments: Json,
        effect: ExternalEffectResult,
    ) -> RemoteCheck | None: ...

    def reconciliation(
        self,
        connection: ConnectionRecord,
        operation: OperationSpec,
        arguments: Json,
        attempt: ExternalAttempt,
    ) -> RemoteReconciliation | None: ...

    def subject_checks(self, connection: ConnectionRecord) -> tuple[SubjectCheck, ...]: ...

    def discovery(
        self, connection: ConnectionRecord, cursor: str | None, page: int, stage: str
    ) -> ExternalRequestEnvelope | None:
        """The next discovery request for ``stage`` (``None`` when nothing remains)."""
        ...

    def parse_discovery(self, response: WireResponse, stage: str) -> DiscoveryPage: ...

    def discovery_stages(self, connection: ConnectionRecord, capabilities: Json) -> tuple[str, ...]:
        """Ordered catalog stages after ``server/discover`` (e.g. tools, resources, prompts)."""
        ...


@dataclass(frozen=True, slots=True)
class OAuthStart:
    authorization_url: str
    expires_in_seconds: int
    state_digest: str


@dataclass(frozen=True, slots=True)
class OAuthGrant:
    project: UUID
    connection: UUID
    session_digest: str
    issuer: str
    access_token: SecretStr
    refresh_token: SecretStr | None
    scopes: tuple[str, ...]
    expires_at: datetime | None


class OAuthPort(Protocol):
    """Authorization code + PKCE S256 with RFC 9207 issuer checks, via controlled egress."""

    async def begin(self, connection: ConnectionRecord, session_digest: str) -> OAuthStart: ...

    async def complete(
        self, state: str, code: str, issuer: str | None, route: Literal["standard", "legacy"]
    ) -> OAuthGrant: ...

    async def refresh(
        self, connection: ConnectionRecord, refresh_token: SecretStr
    ) -> OAuthGrant: ...

    def forget(self, connection: UUID) -> None:
        """Disable refresh and drop pending flows for a revoked connection."""
        ...


class DisclosureResolver(Protocol):
    """Derives disclosure lineage from retained native evidence (never from the caller)."""

    def resolve(self, project: UUID, source: ContentSource, value: JsonValue) -> Disclosure: ...


@dataclass(frozen=True, slots=True)
class Page:
    items: tuple[Json, ...]
    cursor: str | None


class ExternalStore(Protocol):
    """Durable Stage 35 records. Short transactions; no lock is ever held across remote I/O."""

    # Idempotency: one stored result per (project, request ID, operation).
    def stored_response(
        self, project: UUID, request_id: UUID, operation: str
    ) -> StoredResponse | None: ...

    def store_response(self, project: UUID, response: StoredResponse) -> StoredResponse: ...

    # Audit: every decision including denials; a failure raises and stops dispatch.
    def append_audit(self, event: ExternalAuditEvent) -> None: ...

    def list_audit(self, project: UUID, cursor: str | None, limit: int) -> Page: ...

    # Connections.
    def insert_connection(
        self, record: ConnectionRecord, audit: ExternalAuditEvent
    ) -> ConnectionRecord: ...

    def connection(self, project: UUID, connection: UUID) -> ConnectionRecord: ...

    def list_connections(self, project: UUID, cursor: str | None, limit: int) -> Page: ...

    def update_connection(
        self,
        record: ConnectionRecord,
        expected_revision: int,
        audit: ExternalAuditEvent,
    ) -> ConnectionRecord: ...

    # Catalog.
    def replace_catalog(
        self,
        project: UUID,
        connection: UUID,
        grant_generation: int,
        entries: Sequence[CatalogEntry],
        audit: ExternalAuditEvent,
    ) -> None: ...

    def catalog(
        self, project: UUID, connection: UUID, grant_generation: int
    ) -> list[CatalogEntry]: ...

    def review_catalog(
        self,
        project: UUID,
        connection: UUID,
        decisions: Sequence[tuple[UUID, str, Literal["approved", "rejected"], str | None]],
        audit: ExternalAuditEvent,
    ) -> list[CatalogEntry]: ...

    # CI execution profiles.
    def insert_ci_profile(
        self, profile: CIExecutionProfile, audit: ExternalAuditEvent
    ) -> CIExecutionProfile: ...

    def ci_profile(self, project: UUID, profile: UUID) -> CIExecutionProfile: ...

    def list_ci_profiles(self, project: UUID, cursor: str | None, limit: int) -> Page: ...

    def update_ci_profile(
        self, profile: CIExecutionProfile, expected_revision: int, audit: ExternalAuditEvent
    ) -> CIExecutionProfile: ...

    # Previews, approvals and attempts.
    def insert_preview(
        self, preview: ExternalPreview, audit: ExternalAuditEvent
    ) -> ExternalPreview: ...

    def invalidate_previews(self, project: UUID, connection: UUID) -> int: ...

    def preview(self, project: UUID, preview: UUID) -> ExternalPreview: ...

    def admit(
        self,
        project: UUID,
        preview: UUID,
        preview_digest: str,
        approval: ExternalApproval,
        attempt: ExternalAttempt,
        audit: ExternalAuditEvent,
        recheck: Callable[[ExternalPreview], None],
    ) -> ExternalAttempt:
        """One transaction: lock the preview, run ``recheck`` (pure, raises to deny), consume
        the single approval, refuse a duplicate unresolved intent and create the attempt."""
        ...

    def begin_dispatch(
        self,
        project: UUID,
        attempt: UUID,
        grant_generation: int,
        permit_digest: str,
        nonce_digest: str,
        audit: ExternalAuditEvent,
    ) -> ExternalAttempt:
        """Compare-and-set ``admitted -> dispatching`` immediately before I/O. The same
        transaction requires the connection to be active at ``grant_generation``, so a
        committed revocation always precedes or refuses the send."""
        ...

    def settle(
        self,
        project: UUID,
        attempt: UUID,
        expected: Sequence[AttemptState],
        result: ExternalEffectResult,
        reconciliation: ReconciliationStatus,
        observed_at: datetime,
        audit: ExternalAuditEvent,
    ) -> ExternalAttempt: ...

    def observe(
        self,
        project: UUID,
        attempt: UUID,
        observed: Json,
        observed_at: datetime,
        audit: ExternalAuditEvent,
    ) -> ExternalAttempt:
        """Add what was seen after a recorded success. Never changes the settled state."""
        ...

    def record_observation(
        self, project: UUID, attempt: UUID, result: ExternalReadResult, payload: Json
    ) -> None: ...

    def observation(self, project: UUID, attempt: UUID) -> Json | None: ...

    def record_reconciliation(
        self,
        event: ReconciliationEvent,
        result: ExternalEffectResult | None,
        audit: ExternalAuditEvent,
    ) -> ExternalAttempt: ...

    def attempt(self, project: UUID, attempt: UUID) -> ExternalAttempt: ...

    def list_attempts(self, project: UUID, cursor: str | None, limit: int) -> Page: ...

    def reconciliations(self, project: UUID, attempt: UUID) -> list[ReconciliationEvent]: ...

    def stale_attempts(
        self, project: UUID, older_than: datetime, limit: int
    ) -> list[ExternalAttempt]:
        """``admitted`` or ``dispatching`` attempts left behind by a crash or lost worker."""
        ...

    def expire_catalog(self, project: UUID, connection: UUID, at: datetime) -> int: ...
