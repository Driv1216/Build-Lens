"""Stage 38 fixture loader, hermetic structured generation and post-stop byte checks."""

import asyncio
import json
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from time import monotonic
from typing import Any, Protocol, Self, TypeVar
from uuid import UUID

from pydantic import Field, model_validator

from buildlens.application.agent_experiments import (
    SHARES,
    instruction,
    limits,
    require_offline,
    topology,
    trial_result,
    valid_handoffs,
)
from buildlens.application.build_agent import coding_schema
from buildlens.application.outbound_gate import (
    CanonicalOutbound,
    GateTicket,
    ProviderResult,
    StructuredGenerator,
)
from buildlens.application.tools import ToolError, Work
from buildlens.domain.agent_experiments import (
    NOTICE,
    AgentStrategy,
    AgentTask,
    AgentTaskBinding,
    Check,
    CheckOutcome,
    Checks,
    Contract,
    JudgeResult,
    ModelSource,
    Repository,
    Role,
    TotalBudget,
)
from buildlens.domain.build_workspace import Checkpoint, File, Fingerprint
from buildlens.domain.semantic_generation import ProviderConfig
from buildlens.domain.source import digest
from buildlens.domain.tools import Json
from buildlens.infrastructure.evaluation.agent_workspace import Workspace

CONFIG = ProviderConfig("local", "offline-fixture", {}, "agent-offline.v1", {})
T = TypeVar("T", bound=Contract)


class Store(Protocol):
    def load(self, key: str, model: type[T]) -> T: ...


class Response(Contract):
    role: Role
    ordinal: int = Field(strict=True, ge=1, le=128)
    expected_request_digest: Fingerprint
    response: Json


class Tape(Contract):
    entries: tuple[Response, ...] = Field(max_length=512)

    @model_validator(mode="after")
    def unique(self) -> Self:
        if len({e.expected_request_digest for e in self.entries}) != len(self.entries):
            raise ValueError("Ambiguous replay")
        return self


class ScriptedGenerator:
    config = CONFIG

    def __init__(
        self, tape: Tape, strategy: AgentStrategy, role: Role, *, revision: bool = False
    ) -> None:
        self.tape, self.strategy, self.role, self.revision = tape, strategy, role, revision
        self.ordinal = 0

    def status(self) -> dict[str, object]:
        return {"offline": True}

    def render(
        self, instructions: str, data: str, schema: dict[str, Any], max_output_tokens: int
    ) -> CanonicalOutbound:
        extra = instruction(self.strategy, self.role, revision=self.revision)
        return CanonicalOutbound(
            self.config.provider,
            self.config.model,
            {
                "instructions": instructions + ("\n" + extra if extra else ""),
                "data": data,
                "schema": schema,
            },
            {"max_output_tokens": max_output_tokens},
        )

    def lookup(self, key: str) -> Json:
        for e in self.tape.entries:
            if (e.role, e.ordinal, e.expected_request_digest) == (self.role, self.ordinal, key):
                return e.response
        raise ToolError("MODEL_SCRIPT_MISMATCH", "conflict")

    async def send(
        self, canonical: CanonicalOutbound, ticket: GateTicket, timeout_seconds: float
    ) -> ProviderResult:
        ticket.redeem(canonical)
        self.ordinal += 1
        body = self.lookup(canonical.digest)
        return ProviderResult(json.dumps(body, sort_keys=True), "completed", self.config.model)

    async def close(self) -> None:
        pass


class ReplayGenerator(ScriptedGenerator):
    def lookup(self, key: str) -> Json:
        for e in self.tape.entries:
            if e.expected_request_digest == key:
                return e.response
        raise ToolError("MODEL_REPLAY_MISS", "conflict")


@dataclass(frozen=True)
class OfflineModels:
    source: ModelSource
    tape: Tape
    strategy: AgentStrategy

    def __post_init__(self) -> None:
        require_offline(self.source)

    def open(self, trial: UUID, role: Role, *, revision: bool = False) -> StructuredGenerator:
        cls = ScriptedGenerator if self.source == "scripted" else ReplayGenerator
        return cls(self.tape, self.strategy, role, revision=revision)


def producer() -> str:
    """Include the actual coding prompt and build implementation, even between version bumps."""
    root = Path(__file__).resolve().parents[2]
    files = (
        "application/build_agent",
        "application/build_context",
        "application/build_queries",
        "application/builds",
        "application/outbound_gate",
        "application/work_ledger",
        "domain/build_workspace",
        "domain/build_protected",
        "domain/build_budget",
        "domain/planning",
        "application/build_obligations",
        "domain/agent_experiments",
        "application/agent_experiments",
        "infrastructure/evaluation/agent_workspace",
        "infrastructure/evaluation/agent_trials",
    )
    return str(
        digest(
            dict(
                contract="agent-trial.v1",
                schema=coding_schema(),
                model=CONFIG.as_dict(),
                topologies=[topology(strategy).model_dump(mode="json") for strategy in SHARES],
                files={
                    name: sha256((root / (name + ".py")).read_bytes()).hexdigest() for name in files
                },
            )
        )
    )


def fixture_digests(binding: AgentTaskBinding) -> tuple[str, ...]:
    return (
        binding.repository,
        binding.task,
        binding.budget,
        binding.responses,
        binding.hidden_oracle,
    )


@dataclass(frozen=True)
class LoadedTrial:
    task: AgentTask
    baseline: Checkpoint
    budget: TotalBudget
    tape: Tape
    checks: Checks


def load(binding: AgentTaskBinding, store: Store) -> LoadedTrial:
    require_offline(binding.model_source)
    repo = store.load(binding.repository, Repository)
    task = store.load(binding.task, AgentTask)
    budget = store.load(binding.budget, TotalBudget)
    tape = store.load(binding.responses, Tape)
    checks = store.load(binding.hidden_oracle, Checks)
    if binding.input != digest(task.model_dump(mode="json")):
        raise ToolError("EVALUATION_INPUT_DIGEST_MISMATCH", "conflict")
    try:
        baseline = Checkpoint.from_files({p: File(s.encode()) for p, s in repo.files.items()})
    except ValueError:
        raise ToolError("EVALUATION_FIXTURE_INVALID", "invalid") from None
    if any(
        c.path not in baseline.files or baseline.files[c.path].fingerprint != c.expected_blob
        for c in checks.regressions
    ):
        raise ToolError("AGENT_REGRESSION_BASELINE_INVALID", "invalid")
    return LoadedTrial(task, baseline, budget, tape, checks)


@dataclass(frozen=True)
class ByteJudge:
    workspace: Workspace
    checks: Checks

    def score(self, checkpoint: str) -> JudgeResult:
        files = self.workspace.trees.trees[checkpoint].files

        def check(c: Check) -> CheckOutcome:
            return CheckOutcome(
                name=c.name, passed=c.path in files and files[c.path].fingerprint == c.expected_blob
            )

        return JudgeResult(
            hidden=tuple(map(check, self.checks.required)),
            regressions=tuple(map(check, self.checks.regressions)),
        )


def execute(
    trial: UUID, strategy: AgentStrategy, binding: AgentTaskBinding, loaded: LoadedTrial
) -> dict[str, Any]:
    design = topology(strategy)
    models = OfflineModels(binding.model_source, loaded.tape, strategy)
    workspace = Workspace(
        loaded.task, loaded.baseline, loaded.budget, Work(monotonic() + loaded.budget.wall_seconds)
    )
    result = asyncio.run(
        trial_result(
            trial, design, loaded.budget, models, workspace, ByteJudge(workspace, loaded.checks)
        )
    )
    usage = result.usage
    conserved = all(
        getattr(usage, k) == sum(getattr(v, k) for v in usage.by_role.values()) <= cap
        for k, cap in limits(loaded.budget, design).items()
    )
    valid = valid_handoffs(design, result.handoffs) and "stale_handoff" not in result.failure_modes
    return dict(
        source="agent_orchestration",
        strategy=strategy,
        trial=result.model_dump(mode="json"),
        budget_conserved=conserved,
        handoffs_valid=valid,
        items=[],
        outcome=result.outcome,
        gaps=[result.error_code] if result.outcome == "harness_error" else [],
        qualification=NOTICE,
    )
