"""Application-owned workflow identities; graph checkpoints contain references only."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any, Literal, TypedDict
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, JsonValue, model_serializer, model_validator

from buildlens.domain.build_verification import Digest
from buildlens.domain.source import digest


class RuntimeConflict(ValueError):
    """An incompatible checkpoint, identity, or generation requires native recovery."""


PHASES = {
    "resolve",
    "source",
    "runtime",
    "approval_required",
    "complete",
    "verified",
    "partially_verified",
    "failed",
    "scope_changed",
    "budget_exhausted",
    "recovery_required",
    "repair_proposal",
    "repair_action",
}


TERMINAL_PHASES = frozenset(
    {"complete", "verified", "partially_verified", "failed", "scope_changed", "budget_exhausted"}
)


def validate_update(value: dict[str, Any], version: str = "runtime.v1") -> None:
    fields = {"phase", "pending_ref", "evidence", "findings"}
    if version == "runtime.v2":
        fields.add("revision")
        revision = value.get("revision", "")
        if (
            not isinstance(revision, str)
            or len(revision) != 64
            or any(c not in "0123456789abcdef" for c in revision)
        ):
            raise RuntimeConflict("RUNTIME_NATIVE_UPDATE_REVISION")
    if set(value) - fields:
        raise RuntimeConflict("RUNTIME_NATIVE_UPDATE_FIELDS")
    if not isinstance(value.get("phase"), str) or value["phase"] not in PHASES:
        raise RuntimeConflict("RUNTIME_NATIVE_UPDATE_PHASE")
    if not isinstance(value.get("pending_ref", ""), str) or len(value.get("pending_ref", "")) > 256:
        raise RuntimeConflict("RUNTIME_NATIVE_UPDATE_REFERENCE")
    for field in ("evidence", "findings"):
        if field in value:
            if not isinstance(value[field], dict):
                raise RuntimeConflict("RUNTIME_NATIVE_UPDATE_COLLECTION")
            merge_refs({}, value[field])


def merge_refs(left: dict[str, str], right: dict[str, str]) -> dict[str, str]:
    """An ID is immutable. Sorting makes replay and merge order deterministic."""
    if len(left.keys() | right.keys()) > 128:
        raise RuntimeConflict("RUNTIME_REFERENCE_LIMIT")
    for key, value in right.items():
        if not isinstance(key, str) or not isinstance(value, str) or len(key) > 160:
            raise RuntimeConflict("RUNTIME_REFERENCE_SHAPE")
        if len(value) > 256 or (key in left and left[key] != value):
            raise RuntimeConflict("RUNTIME_REFERENCE_CONFLICT")
    return dict(sorted((left | right).items()))


class GraphState(TypedDict):
    version: str
    project: str
    run: str
    revision: str
    native_run: str
    question_ref: str
    step: int
    limit: int
    phase: str
    pending_ref: str
    decision_ref: str
    evidence: Annotated[dict[str, str], merge_refs]
    findings: Annotated[dict[str, str], merge_refs]


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


Definition = Literal["investigation", "verification_repair"]
Status = Literal[
    "ready", "running", "paused", "complete", "cancelled", "recovery_required", "unavailable"
]


class RepairPolicy(Contract):
    max_rounds: int = Field(default=2, ge=1, le=3)
    paths: tuple[str, ...] = Field(default=(), max_length=6)
    diagnostic_jobs: tuple[Digest, ...] = Field(default=(), max_length=6)

    @model_validator(mode="after")
    def bounded_paths(self) -> RepairPolicy:
        from buildlens.domain.build_workspace import _check_path

        if len(set(self.paths)) != len(self.paths):
            raise ValueError("Repair source paths must be unique")
        for path in self.paths:
            if len(path) > 1024:
                raise ValueError("Repair path exceeds its native locator bound")
            _check_path(path)
        return self


class WorkflowSpec(Contract):
    definition: Definition
    native_run: UUID
    revision: str = Field(min_length=1, max_length=128)
    verification: UUID | None = None
    max_steps: int = Field(default=24, ge=1, le=64)
    repair: RepairPolicy | None = None
    exploration: InvestigationEpisode | None = None

    @model_serializer(mode="wrap")
    def compatible_spec(self, handler: Any) -> dict[str, Any]:
        value: dict[str, Any] = handler(self)
        if self.exploration is None:
            value.pop("exploration", None)
        return value

    @model_validator(mode="after")
    def repair_scope(self) -> WorkflowSpec:
        if self.exploration is not None and self.definition != "investigation":
            raise ValueError("Exploration belongs to a native investigation")
        if self.repair is not None and (
            self.definition != "verification_repair" or self.verification is None
        ):
            raise ValueError(
                "Repair requires an independently prepared native verification session"
            )
        return self


class InvestigationEpisode(Contract):
    build_run: UUID
    checkpoint: Digest
    environment: Digest
    job: dict[str, JsonValue]

    @model_validator(mode="after")
    def typed_episode(self) -> InvestigationEpisode:
        from buildlens.domain.runtime_exploration import ServiceJob

        job = ServiceJob.model_validate(self.job)
        if job.scenario.exploration is None:
            raise ValueError("Investigator episodes require an explicit exploration grant")
        return self


class Workflow(Contract):
    id: UUID
    project: UUID
    spec: WorkflowSpec
    version: str = "runtime.v1"
    generation: int = Field(default=0, ge=0)
    driver: int = Field(default=0, ge=0)
    status: Status = "ready"
    phase: str = "created"
    pending_ref: str = ""
    cursor: int = Field(default=0, ge=0)
    terminal_at: datetime | None = None
    collected: bool = False

    @property
    def fingerprint(self) -> str:
        return str(digest(self.model_dump(mode="json")))


class Mutation(Contract):
    request: UUID
    generation: int = Field(ge=0)


class StartWorkflow(Mutation):
    spec: WorkflowSpec


class ResumeWorkflow(Mutation):
    decision: UUID


class Decision(Contract):
    id: UUID
    project: UUID
    workflow: UUID
    pending_ref: str = Field(min_length=1, max_length=256)
    confirmation: Digest
    expires_at: datetime
    review: str = Field(default="", max_length=4000)


def validate_state(value: object, workflow: Workflow) -> GraphState:
    if not isinstance(value, dict) or set(value) != set(GraphState.__annotations__):
        raise RuntimeConflict("RUNTIME_STATE_SHAPE")
    expected = {
        "version": workflow.version,
        "project": str(workflow.project),
        "run": str(workflow.id),
        "native_run": str(workflow.spec.native_run),
        "question_ref": str(workflow.spec.native_run),
        "limit": workflow.spec.max_steps,
    }
    if any(value.get(key) != item for key, item in expected.items()):
        raise RuntimeConflict("RUNTIME_STATE_SCOPE")
    if (
        workflow.version in {"runtime.v1", "runtime.v3"}
        and value.get("revision") != workflow.spec.revision
    ):
        raise RuntimeConflict("RUNTIME_STATE_SCOPE")
    if workflow.version == "runtime.v2":
        revision = value.get("revision")
        if (
            not isinstance(revision, str)
            or len(revision) != 64
            or any(c not in "0123456789abcdef" for c in revision)
        ):
            raise RuntimeConflict("RUNTIME_STATE_REVISION")
    if type(value["step"]) is not int or not 0 <= value["step"] <= workflow.spec.max_steps:
        raise RuntimeConflict("RUNTIME_STATE_STEP")
    for key in ("phase", "pending_ref", "decision_ref"):
        if not isinstance(value[key], str) or len(value[key]) > 256:
            raise RuntimeConflict("RUNTIME_STATE_REFERENCE")
    for key in ("evidence", "findings"):
        if not isinstance(value[key], dict):
            raise RuntimeConflict("RUNTIME_STATE_COLLECTION")
        merge_refs({}, value[key])
    return value  # type: ignore[return-value]


def initial_state(workflow: Workflow) -> GraphState:
    return GraphState(
        version=workflow.version,
        project=str(workflow.project),
        run=str(workflow.id),
        native_run=str(workflow.spec.native_run),
        revision=workflow.spec.revision,
        question_ref=str(workflow.spec.native_run),
        step=0,
        limit=workflow.spec.max_steps,
        phase="resolve",
        pending_ref="",
        decision_ref="",
        evidence={},
        findings={},
    )


WorkflowSpec.model_rebuild()
