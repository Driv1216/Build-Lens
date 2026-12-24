"""Durable Build authority and task progress, independent of providers and persistence."""

from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from buildlens.domain.build_agent import AgentState
from buildlens.domain.build_budget import BuildBudget
from buildlens.domain.build_execution import DiagnosticRecord, PendingExecution
from buildlens.domain.build_protected import protected_by_default
from buildlens.domain.build_workspace import EditScope
from buildlens.domain.source import digest

Fingerprint = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class WriteScope(Contract):
    paths: tuple[str, ...] = ()
    directories: tuple[str, ...] = ()
    protected: tuple[str, ...] = ()
    effects: tuple[Literal["create", "replace", "delete", "rename"], ...]
    unprotected: tuple[str, ...] = Field(default=(), max_length=16, exclude_if=lambda v: not v)

    @model_validator(mode="after")
    def exceptions(self) -> "WriteScope":
        """``unprotected`` can only name something the built-in list protects."""
        if any(not protected_by_default(path) for path in self.unprotected):
            raise ValueError("An unprotected entry must name a path protected by default")
        return self

    def edits(self) -> EditScope:
        return EditScope(
            self.paths,
            self.directories,
            frozenset(self.effects),
            self.protected,
            self.unprotected,
        )


class BuildGrant(Contract):
    approval: UUID | None = Field(default=None, exclude_if=lambda v: v is None)
    approval_generation: int | None = Field(default=None, ge=1, exclude_if=lambda v: v is None)
    project: UUID
    run: UUID
    plan: UUID
    revision: UUID
    revision_digest: Fingerprint
    strategy: str = Field(min_length=1, max_length=80)
    baseline: Fingerprint
    scope: WriteScope
    budget: BuildBudget

    @property
    def fingerprint(self) -> str:
        return digest(self.model_dump(mode="json"))


class NoChange(Contract):
    """Why a task needed no edit. It records a claim and never satisfies verification."""

    rationale: str = Field(min_length=20, max_length=1000)
    evidence: tuple[str, ...] = Field(min_length=1, max_length=8)


class TaskProgress(Contract):
    id: str
    prerequisites: tuple[str, ...]
    status: Literal["pending", "implementing", "implemented"] = "pending"
    checkpoint: Fingerprint | None = None
    no_change: NoChange | None = Field(default=None, exclude_if=lambda v: v is None)


class Application(Contract):
    """The checkout change that ended this run, and the verdict it was accepted under."""

    execution: UUID
    verification: UUID
    checkpoint: Fingerprint
    proposal: Fingerprint
    status: Literal["applied", "applied_under_quiescence"]


class BuildRun(Contract):
    version: Literal["build-run.v1"] = "build-run.v1"
    grant: BuildGrant
    generation: int = Field(default=0, ge=0)
    status: Literal[
        "approval_required",
        "ready",
        "editing",
        "ready_for_verification",
        "cancelled",
        "recovery_required",
        "executing",
        "applied",
    ] = "approval_required"
    checkpoint: Fingerprint
    checkpoints: tuple[Fingerprint, ...] = ()
    tasks: tuple[TaskProgress, ...]
    active_task: str | None = None
    pending_request: UUID | None = None
    used: dict[str, int] = Field(default_factory=dict)
    agent: AgentState | None = None
    execution: PendingExecution | None = None
    diagnostics: tuple[DiagnosticRecord, ...] = Field(default=(), max_length=32)
    application: Application | None = Field(default=None, exclude_if=lambda v: v is None)

    @property
    def fingerprint(self) -> str:
        return digest(self.model_dump(mode="json"))

    def changed(self, **values: object) -> "BuildRun":
        payload = self.model_dump(mode="python")
        payload.update(values)
        payload["generation"] = self.generation + 1
        result: BuildRun = BuildRun.model_validate(payload)
        return result
