"""Versioned Investigator contracts. Native propositions and interpretations remain separate."""

from __future__ import annotations

from typing import Literal
from uuid import UUID

from pydantic import Field, model_validator

from buildlens.domain.routing import RouteBinding
from buildlens.domain.runtime_exploration import BrowserProbe
from buildlens.domain.tools import Contract, Evidence, Json


class Profile(Contract):
    version: Literal[1] = 1
    name: Literal["local", "standard", "deeper"]
    native_attempts: int
    model_attempts: int
    active_ms: int
    graph_pages: int
    candidate_edges: int
    retained_edges: int
    store_batches: int
    rows: int
    source_bytes: int = 8 * 1024 * 1024
    projection_bytes: int = 512 * 1024
    retained_extract_bytes: int = 64 * 1024
    request_bytes: int = 32 * 1024
    output_tokens: int = 2000
    slice_ms: int = 20000
    finalization_ms: int = 5000

    def work_limits(self) -> dict[str, int]:
        return {
            key: getattr(self, key)
            for key in (
                "native_attempts",
                "graph_pages",
                "candidate_edges",
                "retained_edges",
                "store_batches",
                "rows",
                "source_bytes",
                "projection_bytes",
                "retained_extract_bytes",
                "active_ms",
                "model_attempts",
            )
        } | {
            "files": 128,
            "worker_launches": 128,
            "provider_bytes": self.request_bytes * self.model_attempts,
            "reranked_items": 64,
            "vector_candidates": self.rows,
        }


def profile(name: Literal["local", "standard", "deeper"]) -> Profile:
    attempts, model, seconds, pages, candidates, edges, batches, rows = {
        "local": (12, 0, 75, 16, 512, 128, 96, 8192),
        "standard": (18, 3, 120, 24, 1024, 256, 160, 16384),
        "deeper": (36, 5, 240, 48, 2048, 512, 320, 32768),
    }[name]
    return Profile(
        name=name,
        native_attempts=attempts,
        model_attempts=model,
        active_ms=seconds * 1000,
        graph_pages=pages,
        candidate_edges=candidates,
        retained_edges=edges,
        store_batches=batches,
        rows=rows,
    )


class Intent(Contract):
    version: Literal[1] = 1
    question: str = Field(min_length=3, max_length=4096)
    snapshot_id: UUID
    baseline_id: UUID | None = None
    locators: list[str] = Field(default_factory=list, max_length=16)
    identifiers: list[str] = Field(default_factory=list, max_length=12)
    flow_keys: list[str] = Field(default_factory=list, max_length=12)
    architecture_keys: list[str] = Field(default_factory=list, max_length=12)
    profile: Literal["local", "standard", "deeper"] = "local"
    model_opt_in: bool = False
    controller: Literal["agenda", "react"] = "agenda"

    @model_validator(mode="after")
    def valid(self) -> Intent:
        if self.baseline_id == self.snapshot_id:
            raise ValueError("Comparison requires distinct snapshots.")
        if self.controller == "react" and not self.model_opt_in:
            raise ValueError("ReAct action selection requires model opt-in.")
        if self.model_opt_in and self.profile == "local":
            raise ValueError("Local profile has no model attempts.")
        return self


class Question(Contract):
    id: str
    kind: Literal["location", "reachability", "change", "invariant", "missing_observation"]
    text: str
    disposition: Literal["open", "resolved", "bounded", "unresolved"] = "open"
    evidence: list[str] = Field(default_factory=list)
    limits: list[str] = Field(default_factory=list)


ToolName = Literal[
    "list_files",
    "read_file",
    "search_text",
    "search_symbols",
    "retrieve_knowledge",
    "inspect_entity",
    "query_architecture",
    "trace_flow",
    "analyze_impact",
]


class Action(Contract):
    version: Literal[1] = 1
    id: str
    question: str
    tool: ToolName
    arguments: Json
    snapshot: UUID
    discriminator: int = Field(default=1, ge=0, le=3)
    strength: int = Field(default=1, ge=0, le=3)
    relevance: int = Field(default=1, ge=0, le=3)
    cost: int = Field(default=1, ge=1, le=10)
    retry: int = Field(default=0, ge=0, le=1)
    frontier: str | None = None
    origin: Literal["agenda", "model"] = "agenda"


class Proposition(Contract):
    predicate: Literal[
        "native_witness", "changed_property", "caller_omission", "guard_refutes_path"
    ]
    subject: str
    property: str
    scope: Json
    condition: list[str] = Field(default_factory=list)


class Assessment(Contract):
    version: Literal[1] = 1
    rule: str
    proposition: Proposition
    outcome: Literal["established", "refuted", "undetermined"]
    producer: str
    witnesses: list[str]
    limits: list[str]


class Interpretation(Contract):
    attributed_to: Literal["native_agenda", "model", "operator"]
    text: str = Field(max_length=2048)
    premises: list[str] = Field(default_factory=list, max_length=20)
    counterevidence: list[str] = Field(default_factory=list, max_length=20)
    alternatives: list[str] = Field(default_factory=list, max_length=12)
    status: Literal["supported_conditional", "unresolved", "contradicted"] = "unresolved"


class Hypothesis(Contract):
    id: str
    prediction: str = Field(min_length=1, max_length=2048)
    refuter_or_gap: str = Field(min_length=1, max_length=2048)
    mechanical: list[Assessment] = Field(default_factory=list)
    interpretation: Interpretation


class EvidenceReference(Contract):
    version: Literal[1] = 1
    id: str
    receipt: UUID
    receipt_digest: str
    snapshot: UUID
    handle: Evidence
    arguments: Json
    tool: str
    disclosure: Json
    captured: Json | None = None
    captured_digest: str | None = None
    limits: list[str] = Field(default_factory=list)


class Preview(Contract):
    id: UUID
    digest: str
    route: RouteBinding | None = Field(default=None, exclude_if=lambda v: v is None)
    configuration_digest: str
    checkpoint: int
    authority_digest: str
    policy: str
    expires_at: float
    consumed: bool = False
    skipped: bool = False


class Report(Contract):
    version: Literal[1] = 1
    run: UUID
    objective: str
    status: str
    stop_reason: str
    user_observations: list[str]
    questions: list[Question]
    hypotheses: list[Hypothesis]
    evidence: list[EvidenceReference]
    surviving_alternatives: list[str]
    next_check: str
    limits: list[str]
    usage: dict[str, int]
    authority: Json
    runtime_verification: Literal["unavailable"] = "unavailable"
    integrity_digest: str = ""


class Checkpoint(Contract):
    version: Literal[1] = 1
    id: UUID
    project: UUID
    intent: Intent
    effective_profile: Profile
    input_digest: str
    checkpoint: int = 0
    fence: int = 0
    status: Literal["running", "paused", "awaiting_approval", "completed", "cancelled", "stale"] = (
        "running"
    )
    authorities: Json
    usage: dict[str, int] = Field(default_factory=dict)
    outstanding: dict[str, int] = Field(default_factory=dict)
    questions: list[Question] = Field(default_factory=list)
    agenda: list[Action] = Field(default_factory=list)
    attempted: list[str] = Field(default_factory=list)
    receipts: list[UUID] = Field(default_factory=list)
    receipt_digests: dict[str, str] = Field(default_factory=dict)
    hypotheses: list[Hypothesis] = Field(default_factory=list)
    evidence: list[EvidenceReference] = Field(default_factory=list)
    limits: list[str] = Field(default_factory=list)
    reranked_questions: list[str] = Field(default_factory=list)
    last_frontier: str | None = None
    frontier_pages: int = 0
    pending: Preview | None = None
    model_due: bool = False
    react_turns: list[Json] = Field(default_factory=list)
    report: Report | None = None
    stop_reason: str | None = None
    runtime_execution: UUID | None = None
    runtime_results: dict[str, Json] = Field(default_factory=dict)
    runtime_proposals: list[Json] = Field(default_factory=list)


class Proposal(Contract):
    """Model proposals confer no mechanical assessment or execution authority."""

    hypotheses: list[HypothesisProposal] = Field(default_factory=list, max_length=6)
    probes: list[ProbeProposal] = Field(default_factory=list, max_length=6)
    next_check: str = Field(default="", max_length=1000)
    runtime_probes: list[BrowserProbe] = Field(default_factory=list, max_length=6)
    runtime_intervention: RuntimeInputProposal | None = None


class RuntimeInputProposal(Contract):
    step: str = Field(pattern=r"^[a-z][a-z0-9_-]{0,39}$")
    value: str = Field(max_length=512)
    reason: str = Field(min_length=1, max_length=1000)


class HypothesisProposal(Contract):
    prediction: str = Field(min_length=1, max_length=1000)
    refuter_or_gap: str = Field(min_length=1, max_length=1000)
    interpretation: str = Field(max_length=1500)
    premises: list[str] = Field(default_factory=list, max_length=12)
    counterevidence: list[str] = Field(default_factory=list, max_length=12)
    alternatives: list[str] = Field(default_factory=list, max_length=8)


class ProbeProposal(Contract):
    tool: ToolName
    arguments: Json
    question: str = Field(max_length=256)


Proposal.model_rebuild()
