"""Which operator step is legal next. Advice only: every step checks its own preconditions."""

from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field

from buildlens.domain.build_run import BuildRun

RESUMABLE = frozenset(
    {
        "blocked",
        "no_progress",
        "repeated_failure",
        "interrupted_round",
        "implementation_ready",
        "failure_registry_exhausted",
        "model_input_budget_exhausted",
    }
)
_RUNNING = {"preparing", "model_running", "action_running"}


class NextAction(BaseModel):
    """``path`` is relative to ``/api/v1/projects/{project}/builds/{run}``."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    action: Annotated[str, Field(max_length=40)]
    path: Annotated[str, Field(max_length=80)]
    reason: Annotated[str, Field(max_length=300)]


def _step(action: str, path: str, reason: str) -> NextAction:
    return NextAction(action=action, path=path, reason=reason)


def exhausted(run: BuildRun) -> tuple[str, ...]:
    """Budgets a coding round needs that have nothing left."""
    limits = run.grant.budget.work.limits()
    needed = ("model_admissions", "active_seconds", "source_bytes", "graph_pages")
    return tuple(name for name in needed if run.used.get(name, 0) >= limits.get(name, 1))


def resume_refusal(run: BuildRun) -> str | None:
    """Why a paused agent cannot resume yet, as a stable code."""
    agent = run.agent
    if agent is None or agent.phase != "paused":
        return "BUILD_AGENT_NOT_PAUSED"
    if agent.stop_reason == "amendment_required":
        return "BUILD_AGENT_AMENDMENT_REQUIRED"
    if agent.stop_reason not in RESUMABLE:
        return "BUILD_AGENT_RESUMPTION_CHANGED"
    before = agent.paused_limits.get("model_tokens")
    if (
        agent.stop_reason == "model_input_budget_exhausted"
        and before is not None
        and run.grant.budget.work.model_tokens <= before
    ):
        return "BUILD_AGENT_BUDGET_EXTENSION_REQUIRED"
    return None


def next_actions(run: BuildRun) -> tuple[NextAction, ...]:
    cancel = _step("cancel", "cancel", "Stop this Build. Retained evidence is kept.")
    if run.status == "approval_required":
        return (_step("approve", "approve", "The grant needs owner approval."), cancel)
    if run.status == "editing":
        return (
            _step("recover_edit", "recover-edit", "An edit started and did not finish."),
            cancel,
        )
    if run.status in {"executing", "recovery_required"}:
        return (
            _step(
                "recover_diagnostic",
                "diagnostics/recover",
                "A diagnostic started and has not settled.",
            ),
            cancel,
        )
    if run.status in {"cancelled", "applied"}:
        steps = (_step("collect_workspace", "collect-workspace", "Reclaim unpublished objects."),)
        if run.execution is not None:
            settle = "A diagnostic was running when the Build was cancelled."
            return (_step("recover_diagnostic", "diagnostics/recover", settle), *steps)
        return steps
    rollback = (
        (_step("rollback", "rollback", "Return to an earlier checkpoint of this Build."),)
        if len(run.checkpoints) > 1
        else ()
    )
    if run.status == "ready_for_verification":
        verify = "Every task is implemented. Prepare or continue a verification session."
        return (_step("verify", "verification/prepare", verify), *rollback, cancel)
    return (*_coding(run), *rollback, cancel)


def _coding(run: BuildRun) -> tuple[NextAction, ...]:
    phase = run.agent.phase if run.agent else "idle"
    if phase in _RUNNING:
        why = f"A coding round stopped while {phase.replace('_', ' ')}."
        return (_step("recover_agent", "agent/recover", why),)
    if phase == "paused" and run.agent is not None:
        refusal = resume_refusal(run)
        reason = run.agent.stop_reason or "paused"
        if refusal == "BUILD_AGENT_BUDGET_EXTENSION_REQUIRED":
            why = "The model token budget is spent. Extend it, then resume."
            return (_step("extend_budget", "extend-budget", why),)
        if refusal is not None:
            why = f"The agent stopped for {reason}. Revise the plan and start a new Build."
            return (_step("amend_plan", "", why),)
        return (_step("resume_agent", "agent/resume", f"The agent stopped for {reason}."),)
    if phase == "awaiting_outbound":
        return (
            _step("approve_outbound", "agent/generate", "One exact model request is waiting."),
            _step("replace_outbound", "agent/preview", "Discard it and prepare another."),
        )
    if phase == "action_ready":
        return (_step("advance_agent", "agent/advance", "A decided action has not run."),)
    spent = exhausted(run)
    first = (
        _step("extend_budget", "extend-budget", "Nothing is left of: " + ", ".join(spent) + ".")
        if spent
        else _step("preview_agent", "agent/preview", "Prepare the next model request.")
    )
    return (first, _step("edit", "edit", "Edit the private candidate directly."))
