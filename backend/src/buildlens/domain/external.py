"""Milestone G Stage 35: governed external connections and actions.

Immutable, provider-independent contracts. No FastAPI, SDK, SQLAlchemy or LangGraph types
appear here. A connection authorizes a known provider account to offer a reviewed set of
operations; the BuildLens policy decides whether a particular request may run. External
content is untrusted: catalog text, annotations and server hints never reduce risk.

Remote effects are explicit (``remote_read``/``remote_mutation``/``discovery``) and are never
aliased to the native ``buildlens_write`` effect from ``domain/tools.py``.
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime
from typing import Final, Literal
from urllib.parse import quote, urlencode
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, JsonValue, SecretStr, field_validator

EXTERNAL_VERSION: Final = "external.v1"
ENVELOPE_VERSION: Final = "external-envelope.v1"
POLICY_VERSION: Final = "external-policy.v1"
CATALOG_SCREEN_VERSION: Final = "catalog-screen.v1"
CI_PROFILE_VERSION: Final = "ci-profile.v1"
MCP_PROTOCOL: Final = "2026-07-28"
MCP_LEGACY_PROTOCOL: Final = "2025-11-25"
OPERATOR_TRUST: Final = "local_operator_is_project_owner"
"""The pairing model cannot establish enterprise roles or independent reviewers."""

Json = dict[str, JsonValue]

Provider = Literal[
    "github", "github_actions", "jira", "confluence", "grafana_cloud", "google_cloud"
]
PROVIDERS: Final[tuple[Provider, ...]] = (
    "github",
    "github_actions",
    "jira",
    "confluence",
    "grafana_cloud",
    "google_cloud",
)
WireProtocol = Literal["mcp", "rest"]
RemoteEffect = Literal["discovery", "remote_read", "remote_mutation"]
PermitKind = Literal["discovery", "read", "mutation", "oauth"]
ConnectionStatus = Literal["pending_authorization", "active", "suspended", "revoked"]
RemoteRevocation = Literal["not_requested", "confirmed", "unconfirmed"]
CatalogKind = Literal["tool", "resource", "prompt"]
ReviewStatus = Literal["quarantined", "approved", "rejected"]
AuthChannel = Literal["terminal", "paired_browser"]
PreviewState = Literal["open", "approved", "invalidated", "expired"]
CIReviewStatus = Literal["proposed", "approved", "suspended", "rejected"]

AttemptState = Literal[
    "admitted",
    "dispatching",
    "denied",
    "cancelled_before_send",
    "provider_rejection",
    "json_rpc_error",
    "tool_error",
    "malformed_response",
    "succeeded",
    "delivery_unknown",
]
SETTLED_STATES: Final[frozenset[str]] = frozenset(
    {
        "denied",
        "cancelled_before_send",
        "provider_rejection",
        "json_rpc_error",
        "tool_error",
        "malformed_response",
        "succeeded",
        "delivery_unknown",
    }
)
UNRESOLVED_STATES: Final[frozenset[str]] = frozenset(
    {"admitted", "dispatching", "delivery_unknown"}
)
"""States that block a duplicate intent against the same target."""
NO_EFFECT_STATES: Final[frozenset[str]] = frozenset(
    {"denied", "cancelled_before_send", "provider_rejection"}
)
"""States in which the provider established (or BuildLens guarantees) that nothing happened."""

ReadOutcome = Literal["unavailable", "empty", "partial", "complete", "denied"]
ReconciliationStatus = Literal[
    "not_required", "pending", "confirmed_delivered", "confirmed_not_delivered", "ambiguous"
]
ErrorCode = Literal[
    "expired_pairing",
    "denial",
    "stale_authority",
    "unsupported_contract",
    "exhausted_budget",
    "delivery_unknown",
    "revision_conflict",
    "terminal_auth_required",
    "not_found",
    "disabled",
    "invalid",
    "duplicate_intent",
    "audit_unavailable",
    "unavailable",
]
AuditDecision = Literal["allowed", "denied", "recorded"]

TENANT_ORIGIN: Final = re.compile(
    r"^https://[a-z0-9][a-z0-9-]{0,62}\.(atlassian\.net|grafana\.net)$"
)
"""Tenant-specific origins an operator may approve in addition to built-in profile origins."""
_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/@-]{0,199}$")
_SECRET_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_SHA40 = re.compile(r"^[0-9a-f]{40}$")
_SHA64 = re.compile(r"^[0-9a-f]{64}$")


def canonical(value: object) -> bytes:
    """Canonical JSON bytes shared by every digest in this module."""
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    ).encode("utf-8")


def digest(value: object, *, domain: str = EXTERNAL_VERSION) -> str:
    return hashlib.sha256(domain.encode() + b"\0" + canonical(value)).hexdigest()


def bytes_digest(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


class ExternalError(Exception):
    """A typed, source-free failure. ``code`` is a stable reason; ``kind`` maps to HTTP."""

    def __init__(
        self, kind: ErrorCode, code: str, *, attempt: UUID | None = None, retry_after: float = 0
    ) -> None:
        super().__init__(code)
        self.kind = kind
        self.code = code
        self.attempt = attempt
        self.retry_after = retry_after


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class ExternalLimits(Contract):
    """Proposed starting limits per grant (Stage 35 plan, technical review revision 1)."""

    reads_in_flight: int = Field(default=2, ge=1, le=8)
    mutations_per_target: Literal[1] = 1
    discovery_pages: int = Field(default=10, ge=1, le=10)
    catalog_entries: int = Field(default=500, ge=1, le=500)
    response_metadata_bytes: int = Field(default=1024 * 1024, ge=1024, le=1024 * 1024)
    operation_bytes: int = Field(default=4 * 1024 * 1024, ge=1024, le=4 * 1024 * 1024)
    compressed_bytes: int = Field(default=4 * 1024 * 1024, ge=1024, le=4 * 1024 * 1024)
    deadline_seconds: float = Field(default=30.0, gt=0, le=30.0)
    safe_read_retries: int = Field(default=1, ge=0, le=1)
    json_depth: int = Field(default=32, ge=4, le=64)
    json_items: int = Field(default=50_000, ge=10, le=200_000)
    sse_events: int = Field(default=256, ge=1, le=4096)
    catalog_cache_seconds: float = Field(default=300.0, gt=0, le=300.0)
    preview_seconds: float = Field(default=900.0, gt=0, le=3600.0)
    max_request_body_bytes: int = Field(default=256 * 1024, ge=1024, le=1024 * 1024)
    github_file_list_cap: int = Field(default=3000, ge=1, le=3000)


class ImportBudget(Contract):
    """Streaming source/package import budgets reserved for Stage 36 (not used for metadata)."""

    max_files: int = Field(default=128, ge=1, le=128)
    per_blob_bytes: int = Field(default=256 * 1024, ge=1024, le=256 * 1024)
    aggregate_bytes: int = Field(default=8 * 1024 * 1024, ge=1024, le=8 * 1024 * 1024)
    expansion_ratio: int = Field(default=50, ge=1, le=50)
    chunk_bytes: int = Field(default=192 * 1024, ge=1024, le=256 * 1024)


DEFAULT_LIMITS: Final = ExternalLimits()
DEFAULT_IMPORT_BUDGET: Final = ImportBudget()


class CredentialRef(Contract):
    """A handle to an operator-provisioned secret. The secret itself never enters PostgreSQL."""

    store: Literal["macos_keychain", "test"]
    service: str = Field(pattern=_SECRET_NAME.pattern)
    account: str = Field(pattern=_SECRET_NAME.pattern)

    @property
    def key(self) -> str:
        return f"{self.store}:{self.service}:{self.account}"


class SecretMaterial(Contract):
    """A resolved credential. ``repr`` and serialization never reveal the value."""

    ref: CredentialRef
    value: SecretStr
    generation: int = Field(ge=1)
    expires_at: datetime | None = None


class EgressPolicy(Contract):
    """Controlled egress for one connection. Private, loopback and metadata addresses are
    refused; loopback is only reachable through the explicit test transport hook."""

    allowed_origins: tuple[str, ...]
    allowed_ports: tuple[int, ...] = (443,)
    allow_loopback_fixture: bool = False

    @field_validator("allowed_origins")
    @classmethod
    def _canonical(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if not value or len(value) > 8:
            raise ValueError("Between one and eight approved origins are required")
        for origin in value:
            if not re.fullmatch(r"https://[a-z0-9.-]{1,253}(:[0-9]{1,5})?", origin):
                raise ValueError("Approved origins must be canonical lower-case https origins")
        return tuple(sorted(set(value)))


class ArgumentSpec(Contract):
    """A closed argument definition. Only these shapes can reach a provider."""

    name: str = Field(pattern=r"^[a-z][a-z0-9_]{0,63}$")
    kind: Literal["string", "integer", "boolean", "enum", "sha", "path", "text", "object"]
    required: bool = True
    max_length: int = Field(default=256, ge=1, le=65_536)
    choices: tuple[str, ...] = ()
    pattern: str | None = None
    minimum: int | None = None
    maximum: int | None = None
    outbound_content: bool = False
    """True when the value is free content leaving the project (subject to disclosure)."""
    injected: bool = False
    """Bound by BuildLens from trusted records (CI profile, correlation); callers cannot set it."""


class OperationSpec(Contract):
    """A curated, reviewed operation. Model selection uses ``description`` from here, never
    the server's catalog text."""

    name: str = Field(pattern=r"^[a-z][a-z0-9_.]{0,79}$")
    provider: Provider
    protocol: WireProtocol
    effect: RemoteEffect
    description: str = Field(max_length=400)
    remote_name: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._:/@{} -]{0,199}$")
    """MCP tool name or REST ``METHOD /path/{template}``."""
    arguments: tuple[ArgumentSpec, ...] = ()
    result_fields: tuple[str, ...] = ()
    """Approved result fields; everything else is dropped before screening."""
    target_fields: tuple[str, ...] = ()
    """Arguments that identify the mutation target (one in-flight mutation per target)."""
    revision_field: str | None = None
    """Argument that carries the expected target revision for a mutation."""
    reconciliation: Literal["none", "remote_id", "correlation", "revision"] = "none"
    requires_ci_profile: bool = False
    safe_retry: bool = False
    sends_project_data: bool = False
    max_result_bytes: int = Field(default=1024 * 1024, ge=1024, le=1024 * 1024)
    permission_group: str = Field(default="default", pattern=r"^[a-z][a-z0-9_]{0,63}$")


class ProviderProfile(Contract):
    provider: Provider
    title: str
    protocols: tuple[WireProtocol, ...]
    default_origins: tuple[str, ...]
    """Built-in origins; tenant-specific origins must still be approved per connection."""
    audience: str
    scopes: tuple[str, ...]
    permission_groups: tuple[str, ...] = ("default",)
    operations: tuple[OperationSpec, ...]
    mcp_path: str | None = None
    legacy_handshake_allowed: bool = False
    """Only an explicitly enabled 2025-11-25 profile may use ``initialize``."""
    read_only: bool = False

    def operation(self, name: str) -> OperationSpec:
        for item in self.operations:
            if item.name == name:
                return item
        raise ExternalError("unsupported_contract", "EXTERNAL_OPERATION_UNKNOWN")


class OAuthClientConfig(Contract):
    """Pre-registered or trusted client metadata. Open dynamic registration is disabled."""

    client_id: str = Field(pattern=r"^[A-Za-z0-9._:~-]{1,200}$")
    issuer: str = Field(pattern=r"^https://[a-z0-9.-]{1,253}(:[0-9]{1,5})?(/[A-Za-z0-9._~/-]*)?$")
    redirect_uri: str = Field(
        pattern=r"^http://(127\.0\.0\.1|localhost):[0-9]{2,5}/[A-Za-z0-9._~/-]+$"
    )
    scopes: tuple[str, ...] = ()
    client_secret_ref: CredentialRef | None = None
    issuer_identification: bool = True
    """False only for a permitted legacy issuer, which must use its own distinct redirect URI."""


class ConnectionRecord(Contract):
    id: UUID
    project: UUID
    provider: Provider
    protocol: WireProtocol
    origin: str
    resource: str = Field(pattern=_NAME.pattern)
    """Canonical approved resource, e.g. ``owner/repo`` or a Jira project key."""
    tenant: str = Field(pattern=_NAME.pattern)
    audience: str
    subject: str | None = None
    """Verified remote principal (``None`` until verified through a discovery permit)."""
    installation_subject: str | None = None
    """GitHub App installation subject for native REST, bound separately from MCP consent."""
    scopes: tuple[str, ...] = ()
    protocol_version: str | None = None
    credential_ref: CredentialRef | None = None
    installation_credential_ref: CredentialRef | None = None
    """Scoped GitHub App installation credential for native REST (selected repositories)."""
    oauth: OAuthClientConfig | None = None
    grant_generation: int = Field(default=1, ge=1)
    status: ConnectionStatus = "pending_authorization"
    remote_revocation: RemoteRevocation = "not_requested"
    created_at: datetime
    revoked_at: datetime | None = None
    revision: int = Field(default=1, ge=1)
    metadata: Json = Field(default_factory=dict)

    @property
    def namespace(self) -> str:
        """Catalog namespace: project, connection, principal, audience, scope, protocol."""
        return digest(
            [
                str(self.project),
                str(self.id),
                self.subject,
                self.audience,
                sorted(self.scopes),
                self.protocol,
                self.protocol_version,
                self.grant_generation,
            ],
            domain="catalog-namespace.v1",
        )


class CatalogEntry(Contract):
    id: UUID
    project: UUID
    connection: UUID
    grant_generation: int
    namespace: str
    protocol: WireProtocol
    protocol_version: str
    kind: CatalogKind
    name: str = Field(max_length=200)
    capability_digest: str = Field(pattern=_SHA64.pattern)
    schema_digest: str = Field(pattern=_SHA64.pattern)
    routing_digest: str = Field(pattern=_SHA64.pattern)
    entry_digest: str = Field(pattern=_SHA64.pattern)
    normalized: Json
    """Screened normalized entry. Untrusted text is retained as quoted data only."""
    review_status: ReviewStatus = "quarantined"
    quarantine_reasons: tuple[str, ...] = ()
    mapped_operation: str | None = None
    observed_at: datetime
    expires_at: datetime


class CatalogDiff(Contract):
    added: tuple[str, ...] = ()
    changed: tuple[str, ...] = ()
    removed: tuple[str, ...] = ()
    unchanged: tuple[str, ...] = ()
    truncated: bool = False
    gaps: tuple[str, ...] = ()


class ExternalRequestEnvelope(Contract):
    """The exact outbound request BuildLens controls, separate from ``outbound_gate``'s model
    envelope. Credentials are injected beneath the permit check and never appear here."""

    version: Literal["external-envelope.v1"] = "external-envelope.v1"
    project: UUID
    connection: UUID
    grant_generation: int = Field(ge=1)
    provider: Provider
    operation: str
    effect: RemoteEffect
    kind: PermitKind
    method: Literal["GET", "POST", "PUT", "PATCH"]
    origin: str
    path: str = Field(max_length=2048)
    query: tuple[tuple[str, str], ...] = ()
    headers: tuple[tuple[str, str], ...] = ()
    """Approved, non-secret headers (lower-case names)."""
    credential_header: str | None = None
    credential_scheme: Literal["bearer", "basic"] = "bearer"
    resource: str
    body: JsonValue = None
    body_format: Literal["json", "form"] = "json"

    @field_validator("path")
    @classmethod
    def _path(cls, value: str) -> str:
        if not value.startswith("/") or "//" in value or "\\" in value or "#" in value:
            raise ValueError("Envelope path must be absolute and canonical")
        if any(part in {".", ".."} for part in value.split("/")):
            raise ValueError("Envelope path must not contain dot segments")
        return value

    @field_validator("headers")
    @classmethod
    def _headers(cls, value: tuple[tuple[str, str], ...]) -> tuple[tuple[str, str], ...]:
        names = [name for name, _ in value]
        if len(set(names)) != len(names) or any(name != name.lower() for name in names):
            raise ValueError("Envelope headers must be unique lower-case names")
        if any(name in FORBIDDEN_ENVELOPE_HEADERS for name in names):
            raise ValueError("Credential and routing headers are injected beneath the permit")
        return tuple(sorted(value))

    def wire_body(self) -> bytes:
        if self.body is None:
            return b""
        if self.body_format == "form":
            if not isinstance(self.body, dict) or not all(
                isinstance(value, str) for value in self.body.values()
            ):
                raise ExternalError("invalid", "EXTERNAL_FORM_BODY_INVALID")
            pairs = sorted((key, str(value)) for key, value in self.body.items())
            return urlencode(pairs, quote_via=quote).encode("ascii")
        return canonical(self.body)

    @property
    def body_digest(self) -> str:
        return bytes_digest(self.wire_body())

    @property
    def digest(self) -> str:
        return digest(self.model_dump(mode="json"), domain=ENVELOPE_VERSION)


FORBIDDEN_ENVELOPE_HEADERS: Final[frozenset[str]] = frozenset(
    {
        "authorization",
        "cookie",
        "proxy-authorization",
        "host",
        "content-length",
        "transfer-encoding",
        "mcp-session-id",
        "x-forwarded-for",
        "x-forwarded-host",
        "forwarded",
    }
)


class TransportPermit(Contract):
    """Single-use authority for exactly one physical send."""

    id: UUID
    nonce_digest: str = Field(pattern=_SHA64.pattern)
    attempt: UUID | None = None
    kind: PermitKind
    envelope_digest: str = Field(pattern=_SHA64.pattern)
    method: str
    origin: str
    path: str
    query: tuple[tuple[str, str], ...]
    header_names: tuple[str, ...]
    body_digest: str = Field(pattern=_SHA64.pattern)
    resource: str
    connection: UUID
    credential_generation: int
    deadline_epoch: float
    max_response_bytes: int

    @property
    def digest(self) -> str:
        return digest(self.model_dump(mode="json"), domain="transport-permit.v1")


class ContentSource(Contract):
    """Lineage for outbound content; asserted classifications are never accepted."""

    kind: Literal["operator_input", "tool_receipt", "generated_review"]
    """``generated_review`` is text BuildLens composed from a review, not text an operator wrote."""
    field: str = Field(pattern=r"^[a-z][a-z0-9_]{0,63}$")
    snapshot: UUID | None = None
    invocation: UUID | None = None


class PreviewRequest(Contract):
    request_id: UUID
    connection: UUID
    operation: str = Field(pattern=r"^[a-z][a-z0-9_.]{0,79}$")
    arguments: Json
    content_sources: tuple[ContentSource, ...] = ()
    evidence_refs: tuple[str, ...] = Field(default=(), max_length=32)
    ci_profile: UUID | None = None
    expected_connection_revision: int = Field(ge=1)


class ExternalPreview(Contract):
    id: UUID
    project: UUID
    request_id: UUID
    session_digest: str
    principal: str | None
    connection: UUID
    provider: Provider
    operation: str
    effect: RemoteEffect
    resource: str
    target: str
    target_revision: str | None
    payload: Json
    """Exact semantic payload shown to the operator (no authorization headers)."""
    envelope_digest: str
    wire_body_digest: str
    provider_version: str
    schema_digest: str
    policy_version: str = POLICY_VERSION
    grant_generation: int
    evidence_refs: tuple[str, ...] = ()
    disclosure: Json
    ci_profile: UUID | None = None
    ci_profile_digest: str | None = None
    side_effects: tuple[str, ...] = ()
    max_effect: RemoteEffect
    created_at: datetime
    expires_at: datetime
    state: PreviewState = "open"
    digest: str = Field(pattern=_SHA64.pattern)

    def binding(self) -> Json:
        """Everything the digest covers (all authority, never the digest or state)."""
        data: Json = self.model_dump(mode="json", exclude={"digest", "state"})
        return data


class ExternalApproval(Contract):
    id: UUID
    project: UUID
    preview: UUID
    preview_digest: str
    actor: str
    auth_channel: AuthChannel
    session_digest: str
    operator_trust: Literal["local_operator_is_project_owner"] = OPERATOR_TRUST
    approved_at: datetime
    consumed_at: datetime | None = None


class ExternalAttempt(Contract):
    id: UUID
    project: UUID
    approval: UUID
    preview: UUID
    connection: UUID
    operation: str
    target_key: str
    state: AttemptState
    permit_digest: str | None = None
    permit_nonce_digest: str | None = None
    remote_ids: Json = Field(default_factory=dict)
    observed: Json = Field(default_factory=dict)
    result_digest: str | None = None
    failure_class: str | None = None
    reconciliation: ReconciliationStatus = "not_required"
    observed_at: datetime | None = None
    created_at: datetime
    updated_at: datetime
    revision: int = Field(default=1, ge=1)

    @property
    def unresolved(self) -> bool:
        if self.state == "delivery_unknown" and self.reconciliation == "not_required":
            return False  # A lost read changed nothing remotely, so nothing is outstanding.
        return self.state in UNRESOLVED_STATES and self.reconciliation not in {
            "confirmed_delivered",
            "confirmed_not_delivered",
        }


class ReconciliationEvent(Contract):
    id: UUID
    project: UUID
    attempt: UUID
    method: Literal["remote_id", "correlation", "revision", "none"]
    outcome: ReconciliationStatus
    candidates: int = Field(ge=0)
    remote_id: str | None = None
    observed_revision: str | None = None
    code: str
    observed_at: datetime


class ExternalReadResult(Contract):
    outcome: ReadOutcome
    operation: str
    items: tuple[Json, ...] = ()
    gaps: tuple[str, ...] = ()
    continuation: str | None = None
    bytes_observed: int = 0
    result_digest: str | None = None
    observed_at: datetime | None = None
    code: str | None = None


class ExternalEffectResult(Contract):
    state: AttemptState
    remote_ids: Json = Field(default_factory=dict)
    observed: Json = Field(default_factory=dict)
    code: str | None = None
    failure_class: str | None = None


class PinnedRef(Contract):
    uses: str = Field(pattern=r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+(/[A-Za-z0-9_./-]+)?$")
    sha: str = Field(pattern=_SHA40.pattern)


class CIInputSpec(Contract):
    kind: Literal["string", "boolean", "choice"]
    choices: tuple[str, ...] = ()
    max_length: int = Field(default=128, ge=1, le=1024)


class CILimits(Contract):
    max_minutes: int = Field(ge=1, le=360)
    max_jobs: int = Field(ge=1, le=64)
    max_reruns: int = Field(default=1, ge=0, le=3)
    max_cost_cents: int = Field(ge=0, le=100_000)


class CIExecutionProfile(Contract):
    """Owner-reviewed execution boundary for dispatch and failed-job reruns."""

    id: UUID
    project: UUID
    connection: UUID
    repository: str = Field(pattern=r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
    workflow_path: str = Field(pattern=r"^\.github/workflows/[A-Za-z0-9_.-]+\.ya?ml$")
    workflow_digest: str = Field(pattern=_SHA40.pattern)
    """Git blob SHA of the reviewed workflow file at ``resolved_commit``."""
    protected_ref: str = Field(pattern=r"^refs/tags/[A-Za-z0-9_./-]{1,200}$")
    resolved_commit: str = Field(pattern=_SHA40.pattern)
    reusable_workflows: tuple[PinnedRef, ...] = ()
    actions: tuple[PinnedRef, ...] = ()
    runner_class: Literal["github_hosted_isolated", "self_hosted_isolated_ephemeral"]
    job_graph: tuple[str, ...] = Field(min_length=1, max_length=64)
    effective_identity: str = Field(pattern=_NAME.pattern)
    token_permissions: dict[str, Literal["none", "read"]]
    allowed_inputs: dict[str, CIInputSpec] = Field(default_factory=dict)
    downstream_events: tuple[str, ...] = ()
    downstream_reviewed: bool
    production_secrets: bool
    cloud_identity: bool
    privileged_followup: bool
    deploy_path: bool
    limits: CILimits
    review_status: CIReviewStatus = "proposed"
    reviewed_at: datetime | None = None
    observed_settings_at: datetime
    created_at: datetime
    revision: int = Field(default=1, ge=1)

    @property
    def digest(self) -> str:
        return digest(
            self.model_dump(
                mode="json", exclude={"review_status", "reviewed_at", "revision", "created_at"}
            ),
            domain=CI_PROFILE_VERSION,
        )


class ExternalAuditEvent(Contract):
    id: UUID
    project: UUID
    at: datetime
    actor: str
    auth_channel: AuthChannel | Literal["system"]
    operator_trust: Literal["local_operator_is_project_owner"] = OPERATOR_TRUST
    action: str = Field(pattern=r"^[a-z][a-z0-9_.]{0,79}$")
    subject_kind: Literal[
        "connection", "catalog", "ci_profile", "preview", "approval", "attempt", "oauth", "read"
    ]
    subject_id: UUID | None
    decision: AuditDecision
    code: str = Field(pattern=r"^[A-Z0-9_]{1,80}$")
    policy_version: str = POLICY_VERSION
    references: Json = Field(default_factory=dict)
    """Digests and opaque IDs only; never URLs, tokens, payload text or remote output."""


class StoredResponse(Contract):
    """One stored result per (project, request ID, operation)."""

    request_id: UUID
    operation: str
    content_hash: str
    response: Json
