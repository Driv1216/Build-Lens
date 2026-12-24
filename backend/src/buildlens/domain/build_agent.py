"""Model proposals have no independent execution, approval or verdict authority.

``build-agent.v2`` proposals quote text to edit, read by line range and can state that a task needs
no change. Actions retained under v1 still decode and run, but are no longer offered to a model.
"""

from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, JsonValue

from buildlens.domain.build_execution import GuestJob
from buildlens.domain.build_workspace import AnyEditBatch, EditBatchV2
from buildlens.domain.routing import RouteBinding
from buildlens.domain.runtime_exploration import ServiceJob
from buildlens.domain.source import digest

Fingerprint = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]


class Contract(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class CandidateRead(Contract):
    kind: Literal["read_candidate"]
    paths: tuple[str, ...] = Field(min_length=1, max_length=6)


class ReadRange(Contract):
    """Lines from ``start_line``. One line over 8 KiB is returned alone, a segment at a time."""

    path: str = Field(min_length=1, max_length=1024)
    start_line: int = Field(default=1, ge=1, le=8 * 1024**2)
    max_lines: int = Field(default=400, ge=1, le=400)
    segment: int = Field(default=0, ge=0, le=1024)


class CandidateRanges(Contract):
    kind: Literal["read_ranges"]
    ranges: tuple[ReadRange, ...] = Field(min_length=1, max_length=6)


class CandidateSearch(Contract):
    kind: Literal["search_candidate"]
    query: str = Field(min_length=1, max_length=256)
    after: str = Field(default="", max_length=1024)


class CandidateAnalyze(Contract):
    kind: Literal["analyze_candidate"]
    paths: tuple[str, ...] = Field(min_length=1, max_length=6)


class BaselineQuery(Contract):
    kind: Literal["query_baseline"]
    tool: Literal["retrieve_knowledge", "query_architecture", "trace_flow", "search_symbols"]
    arguments_json: str = Field(min_length=2, max_length=16384)


class CandidateEdit(Contract):
    kind: Literal["edit_candidate"]
    task: str = Field(min_length=1, max_length=80)
    batch: AnyEditBatch


class CandidateTextEdit(Contract):
    kind: Literal["edit_candidate"]
    task: str = Field(min_length=1, max_length=80)
    batch: EditBatchV2


class TaskImplemented(Contract):
    kind: Literal["task_implemented"]
    task: str = Field(min_length=1, max_length=80)


class TaskNoChange(Contract):
    """The task's outcome already holds. A reviewed claim: verification must still show it."""

    kind: Literal["task_no_change"]
    task: str = Field(min_length=1, max_length=80)
    rationale: str = Field(min_length=20, max_length=1000)
    evidence: tuple[str, ...] = Field(min_length=1, max_length=8)


class RunDiagnostic(Contract):
    kind: Literal["run_diagnostic"]
    job: Annotated[GuestJob | ServiceJob, Field(discriminator="recipe")]


class AgentStop(Contract):
    kind: Literal["stop"]
    reason: Literal["implementation_ready", "blocked", "amendment_required"]
    explanation: str = Field(min_length=1, max_length=2000)


ProposedAction = Annotated[
    CandidateRanges
    | CandidateSearch
    | CandidateAnalyze
    | BaselineQuery
    | CandidateTextEdit
    | TaskImplemented
    | TaskNoChange
    | RunDiagnostic
    | AgentStop,
    Field(discriminator="kind"),
]


class ProposedDecision(Contract):
    """What a model may return now."""

    rationale: str = Field(min_length=1, max_length=2000)
    action: ProposedAction


Action = Annotated[
    CandidateRead
    | CandidateRanges
    | CandidateSearch
    | CandidateAnalyze
    | BaselineQuery
    | CandidateEdit
    | TaskImplemented
    | TaskNoChange
    | RunDiagnostic
    | AgentStop,
    Field(discriminator="kind"),
]


class AgentDecision(Contract):
    """What a journal may hold, including actions retained under v1."""

    rationale: str = Field(min_length=1, max_length=2000)
    action: Action


class PendingModel(Contract):
    advisory_digest: Fingerprint | None = Field(default=None, exclude_if=lambda v: v is None)
    id: UUID
    checkpoint: Fingerprint
    expires: float
    configuration: Fingerprint
    request_digest: Fingerprint = Field(
        description="The operator confirms the exact outbound bytes and the route, if present."
    )
    route: RouteBinding | None = Field(default=None, exclude_if=lambda v: v is None)
    provider: str
    model: str
    body: dict[str, JsonValue] = Field(repr=False)
    settings: dict[str, JsonValue]
    token_reservation: int = Field(gt=0)


class AgentObservation(Contract):
    """``blobs`` name the file versions observed, so an edit elsewhere does not make it stale."""

    checkpoint: Fingerprint
    kind: str = Field(max_length=80)
    payload: dict[str, JsonValue]
    blobs: dict[str, Fingerprint] = Field(
        default_factory=dict, max_length=16, exclude_if=lambda v: not v
    )
    outcome: str = Field(default="", max_length=300, exclude_if=lambda v: not v)

    @property
    def fingerprint(self) -> str:
        return digest(self.model_dump(mode="json"))


class AgentState(Contract):
    version: Literal["build-agent.v1", "build-agent.v2"] = "build-agent.v2"
    phase: Literal[
        "idle",
        "preparing",
        "awaiting_outbound",
        "model_running",
        "action_ready",
        "action_running",
        "paused",
    ] = "idle"
    pending: PendingModel | None = None
    decision: AgentDecision | None = None
    action_request: UUID | None = None
    action_generation: int | None = None
    observations: tuple[AgentObservation, ...] = Field(default=(), max_length=24)
    steps: int = Field(default=0, ge=0)
    failures: dict[str, int] = Field(default_factory=dict, max_length=128)
    stop_reason: str | None = Field(default=None, max_length=80)
    claims: tuple[Annotated[str, Field(max_length=500)], ...] = Field(
        default=(), max_length=8, exclude_if=lambda v: not v
    )
    paused_limits: dict[str, int] = Field(
        default_factory=dict, max_length=8, exclude_if=lambda v: not v
    )
