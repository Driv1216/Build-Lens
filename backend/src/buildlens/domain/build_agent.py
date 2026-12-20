"""Model proposals have no independent execution, approval or verdict authority."""

from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, JsonValue

from buildlens.domain.build_execution import GuestJob
from buildlens.domain.build_workspace import EditBatch
from buildlens.domain.runtime_exploration import ServiceJob

Fingerprint = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]


class Contract(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class CandidateRead(Contract):
    kind: Literal["read_candidate"]
    paths: tuple[str, ...] = Field(min_length=1, max_length=6)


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
    batch: EditBatch


class TaskImplemented(Contract):
    kind: Literal["task_implemented"]
    task: str = Field(min_length=1, max_length=80)


class RunDiagnostic(Contract):
    kind: Literal["run_diagnostic"]
    job: Annotated[GuestJob | ServiceJob, Field(discriminator="recipe")]


class AgentStop(Contract):
    kind: Literal["stop"]
    reason: Literal["implementation_ready", "blocked", "amendment_required"]
    explanation: str = Field(min_length=1, max_length=2000)


Action = Annotated[
    CandidateRead
    | CandidateSearch
    | CandidateAnalyze
    | BaselineQuery
    | CandidateEdit
    | TaskImplemented
    | RunDiagnostic
    | AgentStop,
    Field(discriminator="kind"),
]


class AgentDecision(Contract):
    rationale: str = Field(min_length=1, max_length=2000)
    action: Action


class PendingModel(Contract):
    advisory_digest: Fingerprint | None = Field(default=None, exclude_if=lambda v: v is None)
    id: UUID
    checkpoint: Fingerprint
    expires: float
    configuration: Fingerprint
    request_digest: Fingerprint
    provider: str
    model: str
    body: dict[str, JsonValue] = Field(repr=False)
    settings: dict[str, JsonValue]
    token_reservation: int = Field(gt=0)


class AgentObservation(Contract):
    checkpoint: Fingerprint
    kind: str = Field(max_length=80)
    payload: dict[str, JsonValue]


class AgentState(Contract):
    version: Literal["build-agent.v1"] = "build-agent.v1"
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
