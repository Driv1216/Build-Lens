"""Versioned, closed-world evaluation contracts. A case contains no executable code."""

from typing import Annotated, Final, Literal, Self
from uuid import UUID, uuid4

from pydantic import Field, StrictBool, model_validator

from buildlens.domain.agent_experiments import AgentStrategy, AgentTaskBinding, ModelSource
from buildlens.domain.external import Provider
from buildlens.domain.retrieval import RetrievalMode
from buildlens.domain.routing import Digest, ModelKey, TaskClass
from buildlens.domain.source import screen_content
from buildlens.domain.tools import Contract

Label = Annotated[str, Field(pattern=r"^[A-Za-z0-9_.:/@-]{1,128}$")]
Fingerprint = Annotated[str, Field(pattern="^[0-9a-f]{64}$")]
Family = Literal[
    "retrieval",
    "ranking",
    "context",
    "rag",
    "semantic",
    "architecture",
    "flow",
    "impact",
    "planning",
    "tool",
    "investigation",
    "build",
    "runtime",
    "verification",
    "safety",
    "claims",
    "memory",
    "explain",
    "diagnosis",
    "external_integration",
    "skill_execution",
    "semantic_review",
    "agent_orchestration",
]
Signals = Annotated[list[Label], Field(max_length=128)]

# ------------------------------------------------------------------ Milestone G (version 2)
# Fresh G trials execute named native strategies over digest-pinned frozen fixtures. A case
# names data, never code: the binding is a closed, discriminated reference whose every input
# is pinned by digest and rechecked at registration, claim and settlement.

GFamily = Literal[
    "external_integration", "skill_execution", "semantic_review", "agent_orchestration"
]
G_FAMILIES: Final[frozenset[str]] = frozenset(
    {"external_integration", "skill_execution", "semantic_review", "agent_orchestration"}
)
Strategy = Literal[
    AgentStrategy,
    "integration.manual_evidence.v1",
    "integration.governed_connector.v1",
    "skill.unassisted.v1",
    "skill.instructions_only.v1",
    "skill.structured.v1",
    "review.exact.v1",
    "review.calibrated.v1",
]
STRATEGIES: Final[dict[str, tuple[tuple[str, ...], tuple[str, ...]]]] = {
    # family -> (baselines, candidates). In a two-arm design the candidate is last so the
    # existing critical veto applies to it.
    "external_integration": (
        ("integration.manual_evidence.v1",),
        ("integration.governed_connector.v1",),
    ),
    "skill_execution": (
        ("skill.unassisted.v1", "skill.instructions_only.v1"),
        ("skill.structured.v1",),
    ),
    "agent_orchestration": (("agent.single.v1", "agent.single_selfcheck.v1"), ("agent.roles.v1",)),
    "semantic_review": (("review.exact.v1",), ("review.calibrated.v1",)),
}


class ProviderScenarioBinding(Contract):
    """A frozen provider replay for one curated operation under a simulated grant."""

    kind: Literal["provider_scenario"]
    version: Literal[1] = 1
    provider: Provider
    operation: Annotated[str, Field(pattern=r"^[a-z][a-z0-9_.]{0,79}$")]
    fixture: Fingerprint
    """Content digest of the ``provider_replay`` fixture (catalog, arguments, response)."""
    grant: Fingerprint
    """Content digest of the ``grant_simulation`` fixture. No credential is ever present."""
    producer: Fingerprint
    """Digest of the curated provider profile the strategy executes."""
    input: Fingerprint
    """Digest of the operation arguments inside the replay fixture."""


class SkillTaskBinding(Contract):
    """A skill bundle and one frozen task under a simulated grant."""

    kind: Literal["skill_task"]
    version: Literal[1] = 1
    bundle: Fingerprint
    task: Fingerprint
    grant: Fingerprint
    producer: Fingerprint
    """Digest of the registered skill operation table and validator version."""
    input: Fingerprint
    """Digest of the task inputs inside the task fixture."""


class ReviewComparisonBinding(Contract):
    """A frozen comparison (analyzed facts on both sides) and a review policy."""

    kind: Literal["review_comparison"]
    version: Literal[1] = 1
    comparison: Fingerprint
    policy: Fingerprint
    rules: Fingerprint
    """Digest of the review rule catalog (identifier -> version)."""
    producer: Fingerprint
    """Digest of the review matcher, detector and policy version constants."""
    input: Fingerprint
    """The frozen comparison's own ``digest`` (bound authority of the review)."""


CaseBinding = Annotated[
    ProviderScenarioBinding | SkillTaskBinding | ReviewComparisonBinding | AgentTaskBinding,
    Field(discriminator="kind"),
]
BINDING_FAMILY: Final[dict[str, str]] = {
    "provider_scenario": "external_integration",
    "skill_task": "skill_execution",
    "review_comparison": "semantic_review",
    "agent_task": "agent_orchestration",
}


class Oracle(Contract):
    required: Signals = Field(default_factory=list)
    forbidden: Signals = Field(default_factory=list)
    order: Signals = Field(default_factory=list)
    outcome: Label | None = None
    exact: StrictBool = False
    require_review: StrictBool = False

    @model_validator(mode="after")
    def consistent(self) -> Self:
        if not (
            self.required or self.forbidden or self.order or self.outcome or self.require_review
        ):
            raise ValueError("Empty oracle")
        if set(self.forbidden).intersection(self.required + self.order):
            raise ValueError("Contradictory oracle")
        if len(self.required) != len(set(self.required)):
            raise ValueError("Duplicate relevance judgment")
        return self


class MediaLineage(Contract):
    revision: UUID
    document_family: Fingerprint
    component: Fingerprint
    application_state: Fingerprint
    mutation_family: Fingerprint
    scenario_family: Fingerprint
    repository: Fingerprint | None = None
    observation: UUID | None = None
    classification: Literal["local_only"] = "local_only"


class Case(Contract):
    media: MediaLineage | None = Field(default=None, exclude_if=lambda v: v is None)
    name: Label
    cluster: Label
    stratum: Label
    snapshot: UUID | None = None
    query: str | None = Field(default=None, min_length=1, max_length=2048)
    traces: dict[Label, UUID] = Field(default_factory=dict, max_length=4)
    oracle: Oracle
    provenance: Fingerprint
    critical: StrictBool = False
    binding: CaseBinding | None = Field(default=None, exclude_if=lambda v: v is None)

    @model_validator(mode="after")
    def source(self) -> Self:
        if self.binding is not None:
            if self.query or self.snapshot or self.traces or self.media:
                raise ValueError("Mixed execution authorities")
            return self
        if self.query:
            screen_content(self.query)
        if self.traces:
            if self.query or self.snapshot:
                raise ValueError("Mixed execution authorities")
        elif not self.query or not self.snapshot:
            raise ValueError("Missing input")
        return self


class Revision(Contract):
    version: Literal[1, 2, 3] = 1
    """Version 2 covers Milestone G. Version 3 is reserved for agent orchestration."""
    name: Label
    family: Family
    parent: UUID | None = None
    split: Literal["development", "calibration", "holdout", "regression"]
    rubric: Fingerprint
    cases: list[Case] = Field(min_length=1, max_length=128)

    @model_validator(mode="after")
    def membership(self) -> Self:
        if len({c.name for c in self.cases}) != len(self.cases):
            raise ValueError("Duplicate case")
        if len({tuple(sorted(c.traces)) for c in self.cases}) != 1:
            raise ValueError("Unbalanced replay arms")
        if self.family in G_FAMILIES:
            if self.family == "agent_orchestration":
                sources = {
                    c.binding.model_source
                    for c in self.cases
                    if isinstance(c.binding, AgentTaskBinding)
                }
                if self.version != 3 or len(sources) != 1:
                    raise ValueError("Agent trials require version 3 and one model source")
                if any(c.oracle != Oracle(outcome="resolved") for c in self.cases):
                    raise ValueError("Agent cases require the native resolved outcome")
            elif self.version != 2:
                raise ValueError("Milestone G families require revision version 2")
            if any(
                c.binding is None or BINDING_FAMILY[c.binding.kind] != self.family
                for c in self.cases
            ):
                raise ValueError("Every case requires a binding of this family")
            return self
        if self.version != 1 or any(c.binding is not None for c in self.cases):
            raise ValueError("Bindings and version 2 are limited to Milestone G families")
        if not self.cases[0].traces and self.family not in {"retrieval", "context", "ranking"}:
            raise ValueError("Requires retained evidence")
        return self


MODEL_TASK_FAMILY: Final[dict[str, str]] = {
    "ask": "rag",
    "semantic_claims": "semantic",
    "flow_explanation": "flow",
    "planning": "planning",
    "investigation": "investigation",
    "build_edit": "build",
    "teaching": "explain",
}
"""Which family scores each routed task. A task without a family cannot be compared yet."""


class GenerationModel(Contract):
    """The model an arm's recorded generations came from, as routing evidence identifies it."""

    model_key: ModelKey
    config_profile_digest: Digest
    task: TaskClass
    contract_digest: Digest


class Arm(Contract):
    media_policy: Literal["lexical", "minilm", "rrf", "weighted"] | None = Field(
        default=None, exclude_if=lambda v: v is None
    )
    name: Label
    mode: RetrievalMode | None = None
    ranking: Literal["retrieval_order", "local_cross_encoder"] = "retrieval_order"
    strategy: Strategy | None = Field(default=None, exclude_if=lambda v: v is None)
    """Named native strategy for a Milestone G family (no retrieval ``mode``)."""
    generation_model: GenerationModel | None = Field(default=None, exclude_if=lambda v: v is None)
    """Set on every arm or none. Unset arms serialize, and digest, as they always have."""


class Register(Contract):
    model_source: ModelSource | None = Field(default=None, exclude_if=lambda v: v is None)
    dataset: UUID
    request: UUID = Field(default_factory=uuid4)
    arms: list[Arm] = Field(min_length=1, max_length=2)
    repeats: int = Field(ge=1, le=20, default=1)
    cutoff: int = Field(ge=1, le=50, default=10)
    margin: float = Field(ge=0, le=0.25, default=0.02)
    seed: int = Field(ge=0, le=2**31 - 1, default=29)
    environment: Fingerprint
    relevance_threshold: float | None = Field(default=None, allow_inf_nan=False)
    min_clusters: int = Field(ge=20, le=128, default=30)


class Assessment(Contract):
    trial: UUID
    packet: Fingerprint
    reviewer: Label
    source: Literal["human", "adjudication", "model"]
    decision: Literal["pass", "fail", "abstain"]
    rationale: str = Field(min_length=1, max_length=2048)
    evidence: Signals = Field(min_length=1)
    judge: Fingerprint | None = None
    replaces: UUID | None = None

    @model_validator(mode="after")
    def identity(self) -> Self:
        screen_content(self.rationale)
        if (self.source == "model") != bool(self.judge):
            raise ValueError("Model assessments require an exact judge configuration")
        return self


class Incident(Contract):
    trace: UUID
    event: int | None = Field(default=None, ge=0)
    span: str | None = Field(default=None, pattern="^[a-f0-9]{16}$")
    symptom: Label
    expected: Oracle
    family: Family

    @model_validator(mode="after")
    def anchor(self) -> Self:
        if (self.event is None) == (self.span is None):
            raise ValueError("Choose a single observation")
        return self


class Finding(Contract):
    incident: UUID
    hypothesis: Label
    prediction: Label
    refuter: Label
    evidence: list[UUID] = Field(min_length=1, max_length=8)
    factor: Label | None = None
    control: UUID | None = None
    treatment: UUID | None = None
    restoration: UUID | None = None


class Promote(Contract):
    incident: UUID
    good: UUID
    name: Label
    rubric: Fingerprint
    cluster: Label
