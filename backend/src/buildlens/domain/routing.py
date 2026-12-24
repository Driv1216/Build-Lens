"""Stage 34 model routing: catalog, policy, decision and evidence contracts.

Routing is a deterministic, per-task choice an operator configures. Nothing here ranks models by
observed quality: a model is ``qualified`` for a task only through held-out evidence, and no such
evidence exists yet, so every shipped route is an explicit operator pin labelled ``unqualified``.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Annotated, Any, Final, Literal, Self
from urllib.parse import urlsplit
from uuid import UUID

from pydantic import AfterValidator, AwareDatetime, BaseModel, ConfigDict, Field, model_validator

from buildlens.domain.source import digest
from buildlens.domain.telemetry import Tariff

ROUTING_VERSION: Final = "model-routing.v1"

TaskClass = Literal[
    "ask",
    "semantic_claims",
    "flow_explanation",
    "planning",
    "investigation",
    "build_edit",
    "teaching",
    "media_vision",
    "review_hypothesis",
]
Capability = Literal["json_schema", "image_input", "token_count"]
Locality = Literal["cloud", "loopback_unattested", "loopback_attested"]
Qualification = Literal["qualified", "unqualified", "failed", "stale"]
Provider = Literal["local", "gemini", "openai"]
Server = Literal["ollama", "lmstudio", "llama_cpp", "mlx", "other"]
DisclosureClass = Literal["approval_required", "local_only", "unknown"]
PolicyState = Literal["active", "shadow", "superseded"]

RejectionCode = Literal[
    "DISABLED",
    "NOT_ALLOWED",
    "NOT_PINNED",
    "ADAPTER_UNSUPPORTED",
    "NOT_CONFIGURED",
    "CAPABILITY_MISSING",
    "CONTEXT_TOO_SMALL",
    "OUTPUT_LIMIT",
    "DISCLOSURE_LOCAL_ONLY",
    "DISCLOSURE_UNKNOWN",
    "LOCALITY_NOT_ATTESTED",
    "PRICE_UNKNOWN",
    "OVER_BUDGET",
    "NOT_QUALIFIED",
]
DecisionReason = Literal[
    "OPERATOR_PINNED",
    "OPERATOR_PINNED_UNQUALIFIED",
    "CHEAPEST_QUALIFIED",
    "PINNED_MODEL_INELIGIBLE",
    "NO_QUALIFIED_ROUTE",
    "TASK_NOT_ROUTED",
    "POLICY_MISSING",
    "POLICY_CATALOG_CHANGED",
]

ADAPTERS: Final[dict[str, frozenset[str]]] = {
    "ask": frozenset({"gemini", "openai"}),
    "media_vision": frozenset({"local", "openai"}),
}
"""Tasks whose call site does not have an adapter for every provider. Absent means all."""
QUALIFYING_ESTIMATORS: Final = frozenset({"paired-score.v1"})
"""Estimators whose ``noninferior`` may qualify a route. Older reports name no estimator."""

Digest = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
ModelKey = Annotated[str, Field(pattern=r"^[a-z0-9][a-z0-9_.-]{0,39}/[A-Za-z0-9][\w.:/-]{0,127}$")]
Money = Annotated[Decimal, Field(ge=0, allow_inf_nan=False)]


class Contract(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


def _sorted(values: tuple[Capability, ...]) -> tuple[Capability, ...]:
    return tuple(sorted(set(values)))


Capabilities = Annotated[tuple[Capability, ...], AfterValidator(_sorted)]


class DatedPrice(Contract):
    """A price an operator read at ``source_url`` on ``observed_on``. Both dates of the window
    are inclusive UTC days. Above ``max_input_tokens`` this price does not apply."""

    tariff: Tariff
    cache_write_usd_per_million: Money | None = None
    max_input_tokens: int | None = Field(default=None, ge=1)
    effective_from: date
    effective_until: date | None = None
    source_url: str = Field(max_length=500)
    observed_on: date

    @model_validator(mode="after")
    def dated(self) -> Self:
        parts = urlsplit(self.source_url)
        if parts.scheme != "https" or not parts.hostname or parts.username or parts.password:
            raise ValueError("A price needs a public https source link")
        if self.effective_until is not None and self.effective_until < self.effective_from:
            raise ValueError("The price window ends before it starts")
        if self.tariff.windowed:
            raise ValueError("The price window belongs on the dated price, not its tariff")
        return self

    @property
    def digest(self) -> str:
        return digest(self.model_dump(mode="json"))

    def covers(self, day: date, input_tokens: int) -> bool:
        return (
            self.effective_from <= day
            and (self.effective_until is None or day <= self.effective_until)
            and (self.max_input_tokens is None or input_tokens <= self.max_input_tokens)
        )


class ModelSpec(Contract):
    """One registered model. ``locality`` is what the endpoint is, never a claim of privacy: a
    loopback server can proxy to a cloud model, so attestation is a separate operator record."""

    key: ModelKey
    provider: Provider
    model: str = Field(min_length=1, max_length=200)
    capabilities: Capabilities = ()
    context_tokens: int = Field(ge=512, le=100_000_000)
    max_output_tokens: int = Field(ge=16, le=10_000_000)
    locality: Literal["cloud", "loopback_unattested"]
    base_url: str | None = Field(default=None, max_length=200)
    server: Server | None = None
    weights_digest: str | None = Field(default=None, pattern=r"^(sha256:)?[0-9a-f]{12,64}$")
    prices: tuple[DatedPrice, ...] = Field(default=(), max_length=24)
    timeout_seconds: float = Field(gt=0, le=3600, allow_inf_nan=False)
    enabled: bool = False

    @model_validator(mode="after")
    def endpoint(self) -> Self:
        if self.provider == "local":
            parts = urlsplit(self.base_url or "")
            if (
                self.locality != "loopback_unattested"
                or self.server is None
                or parts.scheme != "http"
                or parts.netloc not in {f"127.0.0.1:{parts.port}", f"[::1]:{parts.port}"}
                or parts.path not in {"", "/"}
                or parts.query
                or parts.fragment
            ):
                raise ValueError("A local model needs its server kind and an http loopback URL")
        elif self.locality != "cloud" or self.base_url or self.server or self.weights_digest:
            raise ValueError("A cloud model has no endpoint, server or weights record")
        for index, one in enumerate(self.prices):
            for other in self.prices[index + 1 :]:
                if (
                    one.max_input_tokens == other.max_input_tokens
                    and one.effective_from <= (other.effective_until or date.max)
                    and other.effective_from <= (one.effective_until or date.max)
                ):
                    raise ValueError("Two prices of one tier overlap in time")
        return self


class TaskRule(Contract):
    task: TaskClass
    allowed: tuple[ModelKey, ...] = Field(default=(), max_length=64)
    pinned: ModelKey | None = None
    allow_unqualified: bool = False
    max_usd: Money | None = None
    require_local: bool = False
    """Only an operator-attested loopback model satisfies this."""

    @model_validator(mode="after")
    def choice(self) -> Self:
        if len(set(self.allowed)) != len(self.allowed):
            raise ValueError("Duplicate allowed model")
        if self.pinned is not None and self.pinned not in self.allowed:
            raise ValueError("A pinned model must be allowed")
        if self.allow_unqualified and self.pinned is None:
            raise ValueError("Only an explicit pin may allow an unqualified model")
        return self


class CatalogDraft(Contract):
    models: tuple[ModelSpec, ...] = Field(min_length=1, max_length=64)
    ask: TaskRule | None = None
    """Ask has one provider per process, so its rule belongs to the installation."""

    @model_validator(mode="after")
    def members(self) -> Self:
        keys = {spec.key for spec in self.models}
        if len(keys) != len(self.models):
            raise ValueError("Duplicate model key")
        if self.ask is not None and (self.ask.task != "ask" or set(self.ask.allowed) - keys):
            raise ValueError("The Ask rule must name catalogued models")
        return self


class CatalogRevision(CatalogDraft):
    version: Literal["model-routing.v1"] = ROUTING_VERSION
    revision: int = Field(ge=1)
    author: str = Field(min_length=1, max_length=80)

    @property
    def digest(self) -> str:
        return digest(self.model_dump(mode="json"))

    def spec(self, key: str | None) -> ModelSpec | None:
        return next((spec for spec in self.models if spec.key == key), None)


class PolicyDraft(Contract):
    rules: tuple[TaskRule, ...] = Field(max_length=16)

    @model_validator(mode="after")
    def tasks(self) -> Self:
        names = [rule.task for rule in self.rules]
        if len(set(names)) != len(names):
            raise ValueError("Duplicate task rule")
        if "ask" in names:
            raise ValueError("The Ask rule belongs to the catalog revision")
        return self


class RoutingPolicy(PolicyDraft):
    version: Literal["model-routing.v1"] = ROUTING_VERSION
    revision: int = Field(ge=1)
    catalog_digest: Digest

    @property
    def digest(self) -> str:
        return digest(self.model_dump(mode="json"))

    def rule(self, task: str) -> TaskRule | None:
        return next((rule for rule in self.rules if rule.task == task), None)


class Attestation(Contract):
    """An operator's statement about a loopback server. Label it "operator-attested": BuildLens
    has not verified it. It lapses with any catalog change or revocation."""

    id: UUID
    model_key: ModelKey
    catalog_digest: Digest
    server: Server
    weights_digest: str = Field(pattern=r"^(sha256:)?[0-9a-f]{12,64}$")
    cloud_features_disabled: Literal[True]
    attested_by: str = Field(min_length=1, max_length=80)
    attested_at: AwareDatetime

    def holds(self, spec: ModelSpec, catalog_digest: str) -> bool:
        return (
            self.model_key == spec.key
            and self.catalog_digest == catalog_digest
            and self.server == spec.server
            and self.weights_digest == spec.weights_digest
        )


class QualityEvidence(Contract):
    """The outcome of one Stage 31 experiment that compared generation models on one task."""

    id: UUID
    model_key: ModelKey
    config_profile_digest: Digest
    task: TaskClass
    contract_digest: Digest
    experiment: UUID
    split: Literal["development", "calibration", "holdout", "regression"]
    decision: Literal["noninferior", "regression", "inconclusive", "blocked", "descriptive"]
    clusters: int = Field(ge=0)
    estimator: str | None = Field(default=None, max_length=80)
    recorded_at: AwareDatetime

    @property
    def passes(self) -> bool:
        return (
            self.split == "holdout"
            and self.decision == "noninferior"
            and self.estimator in QUALIFYING_ESTIMATORS
        )


class ModelProfile(Contract):
    """What a call site's adapter would use for one model. Computed without any request."""

    key: ModelKey
    config_digest: Digest
    evidence_profile: Digest
    configured: bool


class RouteRequest(Contract):
    task: TaskClass
    contract_digest: Digest
    input_tokens_upper: int = Field(ge=0)
    """A ceiling (UTF-8 bytes plus a template allowance), not an estimate."""
    max_output_tokens: int = Field(ge=1)
    needs: Capabilities = ()
    disclosure: DisclosureClass
    at: AwareDatetime


class Candidate(Contract):
    key: ModelKey
    eligible: bool
    reasons: tuple[RejectionCode, ...]
    qualification: Qualification
    evidence: UUID | None = None
    locality: Locality
    ceiling_usd: Decimal | None = None
    price: Digest | None = None
    config_digest: Digest


class RouteDecision(Contract):
    version: Literal["model-routing.v1"] = ROUTING_VERSION
    request: RouteRequest
    catalog_digest: Digest
    policy_digest: Digest | None
    candidates: tuple[Candidate, ...]
    selected: ModelKey | None
    reason: DecisionReason
    config_digest: Digest | None

    @property
    def digest(self) -> str:
        return digest(self.model_dump(mode="json"))

    def candidate(self, key: str | None) -> Candidate | None:
        return next((item for item in self.candidates if item.key == key), None)


class RouteBinding(Contract):
    """The route an approval covers. ``digest`` is the retained decision's digest."""

    decision: UUID
    digest: Digest
    task: TaskClass
    key: ModelKey
    provider: Provider
    model: str
    locality: Locality
    qualification: Qualification
    reason: DecisionReason
    ceiling_usd: Decimal | None = None
    timeout_seconds: float

    @property
    def label(self) -> str:
        chosen = "operator choice" if self.reason.startswith("OPERATOR_PINNED") else "cheapest"
        return f"{chosen}, {self.qualification}"


class RouteUsage(Contract):
    """What one send reported. Missing counts stay missing: they never mean zero."""

    decision: UUID
    outcome: str = Field(max_length=40)
    returned_model: str | None = Field(default=None, max_length=200)
    finish_reason: str | None = Field(default=None, max_length=40)
    input_tokens: int | None = Field(default=None, ge=0)
    output_tokens: int | None = Field(default=None, ge=0)
    cached_tokens: int | None = Field(default=None, ge=0)
    reasoning_tokens: int | None = Field(default=None, ge=0)
    latency_ms: int | None = Field(default=None, ge=0)
    actual_usd: Decimal | None = None
    diagnostics: tuple[str, ...] = Field(default=(), max_length=16)


def evidence_profile(profile_digest: str, spec: ModelSpec) -> str:
    """Identity quality evidence is bound to: generator profile, server and exact weights."""
    return digest([profile_digest, spec.key, spec.server, spec.weights_digest])


def contract_digest(task: TaskClass, instructions: str, schema: dict[str, Any]) -> str:
    """Prompt and schema identity of a task. A change makes its quality evidence stale."""
    return digest([ROUTING_VERSION, task, instructions, schema])


def latest(evidence: Iterable[QualityEvidence]) -> QualityEvidence | None:
    return max(evidence, key=lambda item: (item.recorded_at, str(item.id)), default=None)


def utc_day(at: datetime) -> date:
    return at.astimezone(UTC).date()
