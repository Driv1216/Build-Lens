"""Versioned, provider-independent contracts for native repository tools."""

from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, JsonValue

Json = dict[str, JsonValue]
Outcome = Literal[
    "completed",
    "invalid",
    "unavailable",
    "denied",
    "conflict",
    "busy",
    "timeout",
    "cancelled",
    "integrity_failed",
    "failed",
]
Effect = Literal["snapshot_read", "live_read", "analysis", "buildlens_write", "target_execution"]


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Descriptor(Contract):
    name: str
    version: Literal[1] = 1
    description: str
    effect: Effect
    sensitivity: Literal["repository", "metadata"]
    scope: Literal["project_snapshot"] = "project_snapshot"
    available: bool = True
    unavailable_reason: str | None = None
    timeout_seconds: float
    callers: list[Literal["api", "cli", "plan", "investigator", "build"]] = Field(
        default_factory=list
    )
    authority_dependencies: list[str] = Field(default_factory=list)
    max_result_bytes: int | None = None
    cleanup: str = "Handler resources close before the receipt is retained."
    argument_schema: Json
    result_schema: Json
    variants: dict[str, Effect] = Field(default_factory=dict)


class Evidence(Contract):
    kind: str
    key: str
    digest: str | None = None
    authority: Json = Field(default_factory=dict)
    locator: str | None = None
    line: int | None = None
    observation: str | None = None
    replay: Literal["native", "matching_bytes", "recompute", "transient"] = "native"


class Receipt(Contract):
    invocation_id: UUID
    attempt_id: UUID | None = None
    producing_attempt_id: UUID | None = None
    name: str
    version: int
    project_id: UUID
    snapshot_id: UUID
    caller: Literal["api", "cli", "plan", "investigator", "build"]
    request_digest: str | None = None
    result_digest: str | None = None
    outcome: Outcome
    code: str | None = None
    elapsed_ms: int
    observed_at: str
    authority: Json = Field(default_factory=dict)
    gaps: list[str] = Field(default_factory=list)
    evidence: list[Evidence] = Field(default_factory=list)
    result_bytes: int = 0
    source_bytes: int = 0
    integrity_digest: str | None = None


class Result(Contract):
    receipt: Receipt
    data: Json | None = None
    complete: bool = False
    disclosure: Json | None = None


class PageArgs(Contract):
    prefix: str = Field(default="", max_length=1024)
    after: str = Field(default="", max_length=1024)
    limit: int = Field(default=25, ge=1, le=100)


class InventoryArgs(PageArgs):
    fingerprint_status: str | None = Field(default=None, max_length=40)


class ReadArgs(Contract):
    locator: str = Field(default="", max_length=1024)
    artifact_id: UUID | None = None
    start_line: int = Field(default=1, ge=1, le=1_000_000)
    lines: int = Field(default=80, ge=1, le=400)


class TextArgs(PageArgs):
    query: str = Field(min_length=1, max_length=256)
    max_files: int = Field(default=40, ge=1, le=100)
    resume_locator: str | None = Field(default=None, max_length=1024)
    resume_line: int = Field(default=1, ge=1)
    resume_column: int = Field(default=1, ge=1)


class SymbolArgs(PageArgs):
    exact: bool = False
    name: str = Field(min_length=1, max_length=128)
    kind: str | None = Field(default=None, max_length=40)


class RetrieveArgs(Contract):
    query: str = Field(min_length=1, max_length=2048)
    mode: Literal["exact", "lexical", "semantic", "hybrid"] = "lexical"
    ranking: Literal["retrieval_order", "local_cross_encoder"] = "retrieval_order"
    locator: str | None = Field(default=None, max_length=1024)
    limit: int = Field(default=8, ge=1, le=20)


class EntityArgs(Contract):
    key: str = Field(min_length=1, max_length=2048)
    limit: int = Field(default=25, ge=1, le=100)
    direction: Literal["in", "out", "both"] = "both"
    after: int | None = Field(default=None, ge=0)
    catalog: UUID | None = None


class GraphCursor(Contract):
    producer: UUID
    selector_digest: str = Field(pattern=r"^[a-f0-9]{64}$")
    node: str = Field(min_length=1, max_length=2048)
    direction: Literal["in", "out"]
    after: int = Field(ge=0)


class RelationshipArgs(Contract):
    keys: list[str] = Field(min_length=1, max_length=12)
    cursor: GraphCursor | None = None
    relations: list[str] = Field(default_factory=list, max_length=12)
    direction: Literal["in", "out", "both"] = "both"
    limit: int = Field(default=25, ge=1, le=50)
    depth: int = Field(default=1, ge=1, le=2)


class ArchitectureArgs(RelationshipArgs):
    view: Literal["dependencies", "api", "rules"] = "dependencies"
    rule_version: int | None = Field(default=None, ge=1)


class FlowArgs(RelationshipArgs):
    view: Literal["relationships", "trace"] = "relationships"
    depth: int = Field(default=1, ge=1, le=24)


class GitArgs(Contract):
    prefix: str = Field(default="", max_length=1024)
    limit: int = Field(default=50, ge=1, le=100)


class DiffArgs(GitArgs):
    mode: Literal["staged", "unstaged"]
    locator: str | None = Field(default=None, max_length=1024)


class TestArgs(Contract):
    profile_id: str = Field(min_length=1, max_length=128)
    selectors: list[str] = Field(min_length=1, max_length=30)
    authorization: UUID


class ImpactArgs(Contract):
    mode: Literal["entity", "retained", "hypothesis", "snapshots"]
    baseline: UUID | None = None
    locators: list[str] = Field(default_factory=list, max_length=16)
    entity: str | None = Field(default=None, max_length=2048)
    report: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    proposal: UUID | None = None
    snapshots: list[UUID] = Field(default_factory=list, max_length=2)
    confirmation: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")


class ItemPage(Contract):
    items: list[Json]
    next: str | None = None


class InventoryItem(Contract):
    id: UUID
    locator: str
    identity: UUID | None
    fingerprint_status: str | None
    size: int | None


class InventoryPage(Contract):
    items: list[InventoryItem]
    next: str | None = None


class TextMatch(Contract):
    locator: str
    line: int
    column: int
    digest: str
    artifact: UUID


class SearchCursor(Contract):
    after: str
    resume_locator: str
    resume_line: int
    resume_column: int


class TextPage(Contract):
    items: list[TextMatch]
    next: str | None = None
    frontier: SearchCursor | None = None


class SymbolMatch(Contract):
    id: UUID
    name: str
    qualified_name: str | None
    kind: str
    locator: str
    line: int
    end_line: int
    digest: str | None


class SymbolPage(Contract):
    items: list[SymbolMatch]
    next: str | None = None


class KnowledgeMatch(Contract):
    id: UUID
    locator: str
    line: int
    end_line: int
    digest: str
    rank: int | None
    retrieval_rank: int | None
    text: str
    symbol: UUID | None


class KnowledgePage(Contract):
    items: list[KnowledgeMatch]
    next: str | None = None


class FileText(Contract):
    locator: str
    start_line: int
    end_line: int
    text: str
    digest: str


class CatalogResult(Contract):
    entity: Json
    facts: list[Json]
    relationships: list[Json]
    cursors: dict[str, int] = Field(default_factory=dict)


class Relationships(Contract):
    nodes: list[Json]
    relationships: list[Json]
    rules: list[Json] = Field(default_factory=list)
    frontier: list[str] = Field(default_factory=list)
    continuations: list[GraphCursor] = Field(default_factory=list)
    trace: Json | None = None


class ImpactResult(Contract):
    mode: str
    status: str
    report_digest: str
    candidate_digest: str | None = None
    changes: list[Json]
    findings: list[Json]
    tests: list[Json]
    verification_gaps: list[Json]
    verification: Json | None = None
    frontier: list[Json] = Field(default_factory=list)
    preparations: list[Json] = Field(default_factory=list)
    comparisons: list[Json] = Field(default_factory=list)


class GitResult(Contract):
    head: str | None
    index_observation: str
    items: list[Json]
    omitted: bool
    hunks: str | None = None


class TestResult(Contract):
    profile_id: str
    outcome: Literal["passed", "failed", "interrupted"]
    process_exit: int | None = None
