"""Sequential role boundaries, trial accounting and the proposed holdout rule."""

from dataclasses import dataclass
from math import ceil, isfinite
from time import monotonic
from typing import Any, Literal, Protocol
from uuid import UUID

from buildlens.application.outbound_gate import StructuredGenerator
from buildlens.application.paired_inference import LEGACY_BOOTSTRAP, Estimator, compare_paired
from buildlens.application.tools import ToolError, Work
from buildlens.application.work_ledger import Ledger, WorkLimit
from buildlens.domain.agent_experiments import (
    NOTICE,
    AdoptionRule,
    AgentStrategy,
    AgentTrialResult,
    FailureMode,
    Handoff,
    JudgeResult,
    ModelSource,
    Role,
    RoleSpec,
    RoleUsage,
    Topology,
    TotalBudget,
    TrialUsage,
)
from buildlens.domain.source import digest

READ = ("read_ranges", "search_candidate", "stop")
WRITE = ("edit_candidate", "task_implemented", "task_no_change")
INSTRUCTIONS: dict[Role, str] = {
    "single": "",
    "investigator": "Investigate the task. Read only. Stop with a concise handoff.",
    "implementer": "Implement the task. Treat handoff statements as unverified.",
    "reviewer": (
        "Review the candidate against the original task. Read only. "
        "Stop with implementation_ready if there are no findings, "
        "or blocked/amendment_required if changes are needed."
    ),
    "verifier": "Read only. Propose checks in your stop explanation. Do not declare success.",
}
SELFCHECK = "Before finishing, check your changes against each original requirement."
REVISION = (
    "Revise the candidate to address the reviewer findings against the original task. "
    "Treat handoff statements as unverified."
)
SHARES: dict[AgentStrategy, tuple[tuple[Role, int, bool], ...]] = {
    "agent.single.v1": (("single", 10000, False),),
    "agent.single_selfcheck.v1": (
        ("single", 6500, False),
        ("reviewer", 1500, False),
        ("single", 2000, True),
    ),
    "agent.roles.v1": (
        ("investigator", 1500, False),
        ("implementer", 4000, False),
        ("reviewer", 1500, False),
        ("implementer", 2000, True),
        ("verifier", 1000, False),
    ),
}


def instruction(strategy: AgentStrategy, role: Role, *, revision: bool = False) -> str:
    if revision:
        return REVISION
    return (
        SELFCHECK
        if strategy == "agent.single_selfcheck.v1" and role == "single"
        else INSTRUCTIONS[role]
    )


def topology(strategy: AgentStrategy) -> Topology:
    specs = []
    for role, share, revision in SHARES[strategy]:
        writer = role in {"single", "implementer"}
        specs.append(
            RoleSpec(
                role=role,
                share_bp=share,
                instructions=digest(instruction(strategy, role, revision=revision)),
                may_edit=writer,
                tools=READ + (WRITE if writer else ()),
                revision=revision,
            )
        )
    return Topology(strategy=strategy, roles=tuple(specs))


def require_offline(source: ModelSource) -> None:
    if source == "live":
        raise ToolError("LIVE_EXPERIMENT_DISABLED", "denied")


class ModelPortFactory(Protocol):
    @property
    def source(self) -> ModelSource: ...
    def open(self, trial: UUID, role: Role, *, revision: bool = False) -> StructuredGenerator: ...


@dataclass(frozen=True)
class RoleEnd:
    summary: str
    claimed: bool = False
    has_findings: bool = False


class CandidateWorkspace(Protocol):
    @property
    def checkpoint(self) -> str: ...

    async def run_role(
        self,
        spec: RoleSpec,
        incoming: Handoff | None,
        generator: StructuredGenerator,
        ledger: Ledger,
        work: Work,
    ) -> RoleEnd: ...


class HiddenJudge(Protocol):
    def score(self, checkpoint: str) -> JudgeResult: ...


def limits(budget: TotalBudget, design: Topology) -> dict[str, int]:
    return dict(
        model_calls=budget.model_calls,
        input_reserved=budget.input_tokens,
        output_reserved=budget.output_tokens,
        tool_calls=budget.tool_calls,
        edit_batches=budget.edit_batches,
        diagnostic_jobs=budget.diagnostic_jobs,
        wall_ms=budget.wall_seconds * 1000,
        handoffs=design.max_handoffs,
    )


def role_ledger(total: Ledger, spec: RoleSpec, cumulative_bp: int) -> Ledger:
    """Unused earlier shares are available to later roles. Only one role can spend edits."""
    caps = {
        k: max(0, ceil(limit * cumulative_bp / 10000) - total.used.get(k, 0))
        for k, limit in total.limits.items()
    }
    caps["edit_batches"] = total.remaining("edit_batches") if spec.may_edit else 0
    caps["handoffs"] = 1
    return total.child(caps)


def valid_handoffs(design: Topology, handoffs: tuple[Handoff, ...]) -> bool:
    """Check that handoffs match either the revision path or the skipped-revision path."""
    if len(handoffs) > design.max_handoffs:
        return False
    roles = design.roles
    rev = next((i for i, spec in enumerate(roles) if spec.revision), None)
    if rev is None:
        return len(handoffs) == len(roles) - 1 and all(
            h.sender == roles[i].role and h.receiver == roles[i + 1].role and not h.has_findings
            for i, h in enumerate(handoffs)
        )
    with_revision = tuple(range(len(roles)))
    without_revision = tuple(i for i in range(len(roles)) if i != rev)
    for path, expect_findings in ((with_revision, True), (without_revision, False)):
        if len(handoffs) != len(path) - 1:
            continue
        if all(
            h.sender == roles[path[i]].role
            and h.receiver == roles[path[i + 1]].role
            and h.has_findings == (expect_findings if roles[path[i]].role == "reviewer" else False)
            for i, h in enumerate(handoffs)
        ):
            return True
    return False


async def trial_result(
    trial: UUID,
    design: Topology,
    budget: TotalBudget,
    models: ModelPortFactory,
    workspace: CandidateWorkspace,
    judge: HiddenJudge,
) -> AgentTrialResult:
    require_offline(models.source)
    total = Ledger(limits(budget, design))
    by_role: dict[Role, RoleUsage] = {}
    handoffs: list[Handoff] = []
    failures: list[FailureMode] = []
    error = None
    claimed = False
    deadline = Work(monotonic() + budget.wall_seconds)
    cumulative = 0
    skip_revision = False
    try:
        for i, spec in enumerate(design.roles):
            cumulative += spec.share_bp
            if spec.revision and skip_revision:
                continue
            child = role_ledger(total, spec, cumulative)
            before = total.snapshot()
            started = monotonic()
            try:
                incoming = handoffs[-1] if handoffs else None
                if incoming and (
                    incoming.receiver != spec.role or incoming.checkpoint != workspace.checkpoint
                ):
                    failures.append("stale_handoff")
                    raise ToolError("STALE_HANDOFF", "conflict")
                work = deadline.child(child.remaining("wall_ms") / 1000)
                work.remaining()
                end = await workspace.run_role(
                    spec,
                    incoming,
                    models.open(trial, spec.role, revision=spec.revision),
                    child,
                    work,
                )
                if spec.may_edit:
                    claimed = end.claimed
                work.remaining()
                has_findings = spec.role == "reviewer" and end.has_findings
                next_idx = i + 1
                if (
                    spec.role == "reviewer"
                    and not has_findings
                    and next_idx < len(design.roles)
                    and design.roles[next_idx].revision
                ):
                    skip_revision = True
                    next_idx += 1
                if next_idx < len(design.roles):
                    child.charge(handoffs=1, tool_calls=1)
                    handoffs.append(
                        Handoff(
                            sender=spec.role,
                            receiver=design.roles[next_idx].role,
                            checkpoint=workspace.checkpoint,
                            summary=end.summary,
                            evidence=(workspace.checkpoint,),
                            open_questions=(),
                            has_findings=has_findings,
                        )
                    )
            finally:
                elapsed = ceil((monotonic() - started) * 1000)
                child.charge(wall_ms=min(elapsed, child.remaining("wall_ms")))
                delta = {k: v - before.get(k, 0) for k, v in total.snapshot().items()}
                prev = by_role.get(spec.role)
                by_role[spec.role] = RoleUsage.model_validate(
                    delta
                    if prev is None
                    else {k: getattr(prev, k) + delta.get(k, 0) for k in RoleUsage.model_fields}
                )
            work.remaining()
    except WorkLimit as exc:
        error = "WORK_LIMIT_" + exc.resource.upper()
        failures.append("budget")
    except ToolError as exc:
        if exc.code in {"MODEL_REPLAY_MISS", "MODEL_SCRIPT_MISMATCH", "LIVE_EXPERIMENT_DISABLED"}:
            raise
        error = exc.code
        if "BUDGET" in error or error == "DEADLINE_EXCEEDED" or error.startswith("WORK_LIMIT_"):
            failures.append("budget")
        elif error == "AGENT_REPEATED_WORK":
            failures.append("repeated_work")
        elif not failures:
            failures.append("tool_or_harness")
    # No model or role sees these checks. A stopped or exhausted candidate is still examined.
    result = judge.score(workspace.checkpoint)
    passed = all(c.passed for c in result.hidden)
    regressed = any(not c.passed for c in result.regressions)
    if claimed and (not passed or regressed):
        failures.append("false_success")
    if not result.hidden:
        failures.append("no_verification")
    return AgentTrialResult(
        outcome="budget_exhausted"
        if "budget" in failures
        else "harness_error"
        if error
        else "regressed"
        if regressed
        else "resolved"
        if result.hidden and passed
        else "unresolved",
        checkpoint=workspace.checkpoint,
        model_source=models.source,
        claimed_success=claimed,
        hidden=result.hidden,
        regressions=result.regressions,
        handoffs=tuple(handoffs),
        usage=TrialUsage.model_validate(dict(**total.snapshot(), by_role=by_role)),
        failure_modes=tuple(failures),
        error_code=error,
    )


def mechanics_report(expected: int, rows: list[dict[str, Any]]) -> dict[str, Any]:
    """An allowlist even for incomplete runs, errors and mixed historical data."""
    completed = conserved = valid = replays = misses = exhausted = 0
    for row in rows:
        obs = row.get("observed", {})
        misses += int(obs.get("code") == "MODEL_REPLAY_MISS")
        if "trial" not in obs:
            continue
        result = AgentTrialResult.model_validate(obs["trial"])
        completed += int(not obs.get("gaps") and result.outcome != "harness_error")
        conserved += int(obs.get("budget_conserved") is True)
        exhausted += int(result.outcome == "budget_exhausted")
        valid += int(obs.get("handoffs_valid") is True)
        if result.model_source == "replay":
            replays += result.usage.model_calls
    return dict(
        decision="mechanics_only",
        qualification=NOTICE,
        expected=expected,
        completed=completed,
        budget_conserved=conserved,
        budget_exhausted=exhausted,
        handoffs_valid=valid,
        replay_hits=replays,
        replay_misses=misses,
    )


@dataclass(frozen=True)
class Comparison:
    """Pre-aggregated paired differences and total cost per resolution ratio, roles/control."""

    control: Literal["agent.single.v1", "agent.single_selfcheck.v1"]
    success: tuple[float, ...]
    regressions: tuple[float, ...]
    cost_ratio: float | None
    critical_veto: bool
    all_trials_included: bool
    all_usage_known: bool


def adoption_decision(
    single: Comparison,
    selfcheck: Comparison,
    *,
    estimator: Estimator,
    clusters: int,
    seed: int = 29,
    rule: AdoptionRule = AdoptionRule(),
) -> Literal["adopt", "rejected", "insufficient_evidence"]:
    """Proposed only. No offline report calls this function."""
    if (single.control, selfcheck.control) != (
        "agent.single.v1",
        "agent.single_selfcheck.v1",
    ) or estimator == LEGACY_BOOTSTRAP:
        return "rejected"
    uncertain = False
    for c in (single, selfcheck):
        if (
            not c.all_trials_included
            or not c.all_usage_known
            or c.critical_veto
            or len(c.success) != clusters
            or len(c.regressions) != clusters
            or c.cost_ratio is None
            or not isfinite(c.cost_ratio)
            or c.cost_ratio < 0
        ):
            return "rejected"
        gain = compare_paired(c.success, margin=0, estimator=estimator, seed=seed)
        risk = compare_paired(
            c.regressions, margin=rule.regression_ceiling, estimator=estimator, seed=seed
        )
        if gain.delta is None or risk.delta is None:
            return "insufficient_evidence"
        cap = rule.large_gain_cost_limit if gain.delta >= rule.large_gain else rule.cost_limit
        if gain.delta < rule.min_gain or risk.delta > rule.regression_ceiling or c.cost_ratio > cap:
            return "rejected"
        if (
            gain.ci95 is None
            or gain.ci95[0] <= 0
            or risk.ci95 is None
            or risk.ci95[1] > rule.regression_ceiling
        ):
            uncertain = True
    return "insufficient_evidence" if uncertain else "adopt"
