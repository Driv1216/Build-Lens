"""Frozen Stage 38 inputs, role boundaries and private trial evidence."""

from typing import Annotated, Literal, Self

from pydantic import ConfigDict, Field, StrictBool, model_validator

from buildlens.domain.build_workspace import Fingerprint, Locator
from buildlens.domain.tools import Contract as BaseContract

Role = Literal["single", "investigator", "implementer", "reviewer", "verifier"]
AgentStrategy = Literal["agent.single.v1", "agent.single_selfcheck.v1", "agent.roles.v1"]
ModelSource = Literal["scripted", "replay", "live"]
FailureMode = Literal[
    "misread_task",
    "lost_constraint",
    "stale_handoff",
    "conflicting_decision",
    "repeated_work",
    "no_verification",
    "false_success",
    "budget",
    "tool_or_harness",
]
Label = Annotated[str, Field(pattern=r"^[A-Za-z0-9_.:/@-]{1,128}$")]
Positive = Annotated[int, Field(gt=0, strict=True, le=10**9)]
Count = Annotated[int, Field(ge=0, strict=True)]
NOTICE = "Scripted responses. This does not measure agent quality."


class Contract(BaseContract):
    model_config = ConfigDict(frozen=True, extra="forbid")


class RoleSpec(Contract):
    role: Role
    instructions: Fingerprint
    tools: tuple[Label, ...]
    may_edit: StrictBool
    share_bp: Positive
    revision: StrictBool = False


class Topology(Contract):
    contract: Literal["agent-topology.v1"] = "agent-topology.v1"
    strategy: AgentStrategy
    roles: tuple[RoleSpec, ...]
    max_handoffs: Count = 6

    @model_validator(mode="after")
    def validate_roles(self) -> Self:
        expected = {
            "agent.single.v1": (("single", False),),
            "agent.single_selfcheck.v1": (("single", False), ("reviewer", False), ("single", True)),
            "agent.roles.v1": (
                ("investigator", False),
                ("implementer", False),
                ("reviewer", False),
                ("implementer", True),
                ("verifier", False),
            ),
        }[self.strategy]
        if (
            tuple((r.role, r.revision) for r in self.roles) != expected
            or len(expected) - 1 > self.max_handoffs
        ):
            raise ValueError("Invalid role sequence")
        if sum(r.share_bp for r in self.roles) != 10000:
            raise ValueError("Role shares must sum to 10000")
        writers = {spec.role for spec in self.roles if spec.may_edit}
        if len(writers) != 1:
            raise ValueError("Exactly one writer role required")
        for spec in self.roles:
            if spec.may_edit != (spec.role in {"single", "implementer"}) or (
                not spec.may_edit
                and set(spec.tools) & {"edit_candidate", "task_implemented", "task_no_change"}
            ):
                raise ValueError("Exactly one writer required")
        return self


class TotalBudget(Contract):
    model_calls: int = Field(strict=True, ge=1, le=128)
    input_tokens: Positive
    output_tokens: Positive
    tool_calls: Positive
    edit_batches: Positive
    diagnostic_jobs: Positive
    wall_seconds: int = Field(strict=True, ge=1, le=120)


class Handoff(Contract):
    contract: Literal["agent-handoff.v1"] = "agent-handoff.v1"
    sender: Role
    receiver: Role
    checkpoint: Fingerprint
    summary: str = Field(min_length=1, max_length=2000)
    evidence: tuple[Fingerprint, ...] = Field(max_length=8)
    open_questions: tuple[Annotated[str, Field(max_length=256)], ...] = Field(max_length=4)
    has_findings: StrictBool = False


class AgentTaskBinding(Contract):
    kind: Literal["agent_task"] = "agent_task"
    version: Literal[1] = 1
    repository: Fingerprint
    task: Fingerprint
    budget: Fingerprint
    hidden_oracle: Fingerprint
    responses: Fingerprint
    producer: Fingerprint
    input: Fingerprint
    model_source: ModelSource


class AgentTask(Contract):
    objective: str = Field(min_length=5, max_length=4000)
    paths: tuple[Locator, ...] = Field(min_length=1, max_length=6)


class Repository(Contract):
    files: dict[Locator, str] = Field(min_length=1, max_length=128)


class Check(Contract):
    name: Label
    path: Locator
    expected_blob: Fingerprint


class Checks(Contract):
    required: tuple[Check, ...] = Field(min_length=1, max_length=64)
    regressions: tuple[Check, ...] = Field(default=(), max_length=64)


class CheckOutcome(Contract):
    name: Label
    passed: StrictBool


class JudgeResult(Contract):
    hidden: tuple[CheckOutcome, ...]
    regressions: tuple[CheckOutcome, ...]


class RoleUsage(Contract):
    model_calls: Count = 0
    input_reserved: Count = 0
    output_reserved: Count = 0
    tool_calls: Count = 0
    edit_batches: Count = 0
    diagnostic_jobs: Count = 0
    wall_ms: Count = 0
    handoffs: Count = 0


class TrialUsage(RoleUsage):
    input_tokens: Count | None = None
    output_tokens: Count | None = None
    cost_microusd: Count | None = None
    by_role: dict[Role, RoleUsage]


class AgentTrialResult(JudgeResult):
    outcome: Literal["resolved", "unresolved", "regressed", "budget_exhausted", "harness_error"]
    model_source: ModelSource
    checkpoint: Fingerprint
    claimed_success: StrictBool
    usage: TrialUsage
    failure_modes: tuple[FailureMode, ...]
    error_code: Label | None = None
    handoffs: tuple[Handoff, ...]


class AdoptionRule(Contract):
    """Proposal only. A live registration would require a separately approved contract."""

    status: Literal["proposed_awaiting_owner_approval"] = "proposed_awaiting_owner_approval"
    min_gain: float = Field(default=0.05, ge=0.05, le=0.05)
    regression_ceiling: float = Field(default=0.02, ge=0.02, le=0.02)
    cost_limit: float = Field(default=1.5, ge=1.5, le=1.5)
    large_gain: float = Field(default=0.15, ge=0.15, le=0.15)
    large_gain_cost_limit: float = Field(default=3.5, ge=3.5, le=3.5)
