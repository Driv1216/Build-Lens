"""Agent rounds settle after every ordinary failure, and context stays bounded and labelled."""

import asyncio
import json
from hashlib import sha256
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from buildlens.application.build_agent import _INSTRUCTIONS, _observations
from buildlens.application.build_context import LEVELS, read_lines, reduced
from buildlens.application.outbound_gate import ProviderCallError, ProviderResult
from buildlens.application.tools import ToolError
from buildlens.domain.build_agent import AgentObservation, AgentState, ReadRange
from buildlens.domain.build_run import BuildRun, NoChange
from buildlens.domain.build_transitions import next_actions
from buildlens.domain.build_workspace import EditBatchV2
from tests.build_support import work
from tests.unit.test_build_agent import generate, prepared, preview

BLOB = sha256(b"x = 1\n").hexdigest()


@pytest.fixture
def coding(tmp_path: Path) -> Any:
    agent, state, provider, returns, worker = prepared(tmp_path)
    yield agent, state, provider
    worker.close()


def advance(agent: Any, state: BuildRun) -> Any:
    return agent.advance(state.grant.project, state.grant.run, state.generation, uuid4(), work())


def turn(agent: Any, state: BuildRun, provider: Any, action: Any) -> Any:
    provider.body = {"rationale": f"Scripted {action['kind']}", "action": action}
    return advance(agent, generate(agent, preview(agent, state)))


def sent(state: BuildRun) -> dict[str, Any]:
    assert state.agent and state.agent.pending
    return dict(json.loads(str(state.agent.pending.body["data"])))


def replacement(checkpoint: str, old: str, new: str, blob: str = BLOB) -> dict[str, object]:
    return {
        "kind": "edit_candidate",
        "task": "source",
        "batch": {
            "contract": "build-edit.v2",
            "checkpoint": checkpoint,
            "operations": [
                {
                    "effect": "replace_text",
                    "path": "src/main.py",
                    "expected_blob": blob,
                    "old": old,
                    "new": new,
                    "start_line": None,
                }
            ],
        },
    }


READ = {
    "kind": "read_ranges",
    "ranges": [{"path": "src/main.py", "start_line": 1, "max_lines": 10, "segment": 0}],
}


@pytest.mark.parametrize(
    ("result", "code", "tokens"),
    [
        (ProviderResult("", "refused", "m", 30, 5), "BUILD_AGENT_MODEL_REFUSED", 35),
        (
            ProviderResult("{", "incomplete", "m", 30, 5),
            "BUILD_AGENT_MODEL_RESPONSE_UNAVAILABLE",
            35,
        ),
        (ProviderResult("{", "completed", "m", 30, 5), "BUILD_AGENT_INVALID_DECISION", 35),
        (ProviderResult("{", "completed", "m", None, 5), "BUILD_AGENT_INVALID_DECISION", None),
        (ProviderCallError("timeout"), "BUILD_AGENT_PROVIDER_TIMEOUT", None),
        (ProviderCallError("rate_limited"), "BUILD_AGENT_PROVIDER_RATE_LIMITED", 0),
    ],
)
def test_every_unusable_answer_returns_the_run_to_idle_then_pauses(
    coding: Any, result: Any, code: str, tokens: int | None
) -> None:
    agent, state, provider = coding

    async def send(*_: object) -> Any:
        if isinstance(result, Exception):
            raise result
        return result

    provider.send = send
    waiting = preview(agent, state)
    assert waiting.agent and waiting.agent.pending
    request = uuid4()
    settled = generate(agent, waiting, request)
    assert generate(agent, waiting, request) == settled
    assert settled.agent and settled.agent.phase == "idle" and settled.agent.steps == 1
    assert settled.agent.observations[-1].payload["code"] == code
    charge = tokens if tokens is not None else waiting.agent.pending.token_reservation
    assert settled.used["model_tokens"] == charge and settled.used["model_admissions"] == 1
    assert settled.used["active_seconds"] <= 3
    if tokens is None:
        # An answer of unknown cost keeps its whole reservation.
        return
    paused = generate(agent, preview(agent, settled))
    assert paused.agent and paused.agent.phase == "paused"
    assert paused.agent.stop_reason == "repeated_failure"
    assert next_actions(paused)[0].action == "resume_agent"


def test_a_waiting_request_can_be_replaced_and_an_expired_one_does_not_strand_the_run(
    coding: Any,
) -> None:
    agent, state, provider = coding
    first = preview(agent, state)
    second = preview(agent, first)
    assert first.agent and second.agent and first.agent.pending != second.agent.pending
    assert second.used.get("model_tokens", 0) == 0
    agent.decision_ttl = -1
    expired = preview(agent, second)
    request = uuid4()
    with pytest.raises(ToolError, match="BUILD_AGENT_OUTBOUND_CHANGED"):
        generate(agent, expired, request)
    current = agent.builds.store.get(state.grant.project, state.grant.run)
    assert current.agent.phase == "idle" and current.agent.pending is None
    assert provider.calls == 0
    agent.decision_ttl = 600
    changed = preview(agent, current)
    provider.config = type(provider.config)(
        "local", "other", {}, "fixture.v1", {}, base_url="http://127.0.0.1:19999"
    )
    with pytest.raises(ToolError, match="BUILD_AGENT_PROVIDER_CHANGED"):
        generate(agent, changed)
    current = agent.builds.store.get(state.grant.project, state.grant.run)
    assert current.agent.phase == "idle" and provider.calls == 0


def test_a_failed_preview_settles_with_only_the_work_it_did(coding: Any) -> None:
    agent, state, provider = coding
    project, run = state.grant.project, state.grant.run
    with pytest.raises(ToolError, match="BUILD_CANDIDATE_PATH_MISSING"):
        asyncio.run(agent.preview(project, run, state.generation, uuid4(), ("src/no.py",), work()))
    assert agent.builds.store.get(project, run) == state
    render = provider.render

    def broken(*_: object) -> Any:
        raise OSError("disk")

    provider.render = broken
    with pytest.raises(OSError, match="disk"):
        preview(agent, state)
    current = agent.builds.store.get(project, run)
    assert current.agent is not None
    assert current.agent.phase == "idle" and current.used["source_bytes"] == len(b"x = 1\n")
    assert current.used["active_seconds"] <= 2
    provider.render = render
    renewed = preview(agent, current).agent
    assert renewed is not None and renewed.phase == "awaiting_outbound"


def test_rejected_edits_report_their_code_and_position(coding: Any) -> None:
    agent, state, provider = coding
    failed = turn(agent, state, provider, replacement(state.checkpoint, "y = 1", "y = 2"))
    payload = failed.agent.observations[-1].payload
    assert payload["code"] == "ANCHOR_MISSING"
    assert payload["detail"] == {"path": "src/main.py", "whitespace_differs": False}
    edited = turn(agent, failed, provider, replacement(state.checkpoint, "x = 1", "x = 2"))
    assert edited.checkpoint != state.checkpoint and edited.agent.phase == "idle"
    assert edited.agent.observations[-1].outcome == "edited src/main.py"


def test_no_progress_counts_only_an_unbroken_series(coding: Any) -> None:
    agent, state, provider = coding
    limit = state.grant.budget.work.repair_attempts_per_failure
    current = turn(agent, state, provider, READ)
    for number in range(1):
        # Repeating an old read between new searches is not a stall.
        current = turn(agent, current, provider, READ)
        assert current.agent.phase == "idle"
        query = {"kind": "search_candidate", "query": f"x{number}", "after": ""}
        current = turn(agent, current, provider, query)
        assert "no_progress" not in current.agent.failures
    for _ in range(limit):
        current = turn(agent, current, provider, READ)
    assert current.agent.stop_reason == "no_progress"


def resume(agent: Any, state: BuildRun) -> BuildRun:
    result: BuildRun = agent.resume(
        state.grant.project, state.grant.run, state.generation, uuid4(), state.fingerprint
    )
    return result


def paused(agent: Any, state: BuildRun, reason: str, **more: object) -> BuildRun:
    stopped = AgentState(phase="paused", stop_reason=reason).model_copy(update=more)
    result: BuildRun = agent.builds.store.compare_swap(
        state, state.changed(agent=stopped), uuid4(), "fixture", "fixture"
    )
    return result


def test_every_pause_except_an_amendment_can_resume(coding: Any) -> None:
    agent, state, _ = coding
    for reason in ("implementation_ready", "failure_registry_exhausted", "blocked"):
        stopped = paused(agent, state, reason, failures={"key": 1})
        assert next_actions(stopped)[0].path == "agent/resume"
        state = resume(agent, stopped)
        cleared = reason == "failure_registry_exhausted"
        assert state.agent and state.agent.failures == ({} if cleared else {"key": 1})
    tokens = state.grant.budget.work.model_tokens
    stopped = paused(
        agent, state, "model_input_budget_exhausted", paused_limits={"model_tokens": tokens}
    )
    assert next_actions(stopped)[0].action == "extend_budget"
    with pytest.raises(ToolError, match="BUILD_AGENT_BUDGET_EXTENSION_REQUIRED"):
        resume(agent, stopped)
    lower = {"model_tokens": tokens - 1}
    state = resume(
        agent, paused(agent, stopped, "model_input_budget_exhausted", paused_limits=lower)
    )
    stopped = paused(agent, state, "amendment_required")
    assert next_actions(stopped)[0].action == "amend_plan"
    with pytest.raises(ToolError, match="BUILD_AGENT_AMENDMENT_REQUIRED"):
        resume(agent, stopped)


def test_a_task_can_need_no_change_but_must_name_known_evidence(coding: Any) -> None:
    agent, state, provider = coding
    claim = {
        "kind": "task_no_change",
        "task": "source",
        "rationale": "The value already has the requested form.",
        "evidence": ["src/other.py"],
    }
    refused = turn(agent, state, provider, claim)
    assert refused.agent.observations[-1].payload["code"] == "BUILD_NO_CHANGE_EVIDENCE_UNKNOWN"
    assert refused.tasks[0].status == "pending"
    known = refused.agent.observations[-1].fingerprint
    done = turn(agent, refused, provider, {**claim, "evidence": ["src/main.py", known]})
    assert done.tasks[0].status == "implemented" and done.tasks[0].no_change is not None
    assert done.checkpoint == state.checkpoint
    final = agent.builds.complete_task(
        done.grant.project,
        done.grant.run,
        done.generation,
        uuid4(),
        "consumer",
        NoChange(rationale="No consumer reads this value.", evidence=("src/main.py",)),
    )
    assert final.status == "ready_for_verification"


def test_context_keeps_two_observations_and_reduces_older_or_stale_ones(coding: Any) -> None:
    agent, state, provider = coding
    current = turn(agent, state, provider, READ)
    searches = [{"kind": "search_candidate", "query": q, "after": ""} for q in ("x", "=", "1")]
    for action in searches:
        current = turn(agent, current, provider, action)
    waiting = preview(agent, current)
    context = sent(waiting)
    assert context["contract"] == "build-agent-context.v2"
    assert [item["outcome"] for item in context["observations"]] == [
        "1 matches for '='",
        "1 matches for '1'",
    ]
    assert context["observations"][0]["payload"]["matches"][0]["snippet"] == "x = 1"
    assert [item["outcome"] for item in context["history"]] == [
        "read src/main.py:1-1",
        "1 matches for 'x'",
    ]
    assert context["history"][0]["current"] is True and "payload" not in context["history"][0]
    assert context["earlier_model_claims"]["basis"] == "unverified_claim"
    assert "budget" not in _INSTRUCTIONS.casefold() and "remaining" not in context
    edited = turn(agent, waiting, provider, replacement(state.checkpoint, "x = 1", "x = 2"))
    context = sent(preview(agent, edited))
    assert [item["kind"] for item in context["observations"]] == ["edit_candidate"]
    assert {item["current"] for item in context["history"]} == {False}
    assert context["candidate"]["files"][0]["text"] == "x = 2\n"


def test_the_repair_failure_is_pinned_with_its_screened_text(coding: Any) -> None:
    agent, state, provider = coding
    failure = AgentObservation(
        checkpoint=state.checkpoint,
        kind="verification_failure",
        payload={"excerpts": [{"check": "c", "expected": "2"}], "outbound_allowed": True},
        outcome="verification failed",
    )
    seeded = state.changed(agent=AgentState(observations=(failure,)))
    agent.builds.store.compare_swap(state, seeded, uuid4(), "fixture", "fixture")
    current = turn(agent, seeded, provider, replacement(state.checkpoint, "x = 1", "x = 3"))
    context = sent(preview(agent, current))
    assert context["repair"]["payload"]["excerpts"] == [{"check": "c", "expected": "2"}]
    other = failure.model_copy(update={"kind": "search_candidate"})
    many = AgentState(observations=(failure, *[other] * 23))
    assert _observations(many, other)[0] == failure and len(_observations(many, other)) == 24


def test_one_sensitive_file_does_not_block_the_others(tmp_path: Path) -> None:
    agent, state, _, _, worker = prepared(tmp_path)
    try:
        secret = b"token = 'ghp_" + b"a1B2c3D4" * 5 + b"'\n"
        contents = {"src/main.py": b"x = 1\n", "src/secret.py": secret}
        files = {path: type("F", (), {"fingerprint": BLOB})() for path in contents}
        agent.inputs.index = lambda *_: type("I", (), {"fingerprint": "f" * 64, "files": files})()
        agent.inputs.queries.read = lambda p, r, c, path, w: type(
            "F", (), {"content": contents[path]}
        )()
        ranges = tuple(ReadRange(path=path) for path in contents)
        result = agent.inputs.read_ranges(state, ranges, work())
        assert result["files"][0]["text"] == "x = 1\n"
        assert result["files"][1] == {
            "path": "src/secret.py",
            "blob": BLOB,
            "coverage": "withheld_sensitive",
        }
    finally:
        worker.close()


def test_line_reads_continue_without_losing_or_repeating_text() -> None:
    content = "".join(f"line {number} é\n" for number in range(1, 2001)).encode()
    text, start = "", 1
    while start:
        page = read_lines(content, ReadRange(path="a", start_line=start), 3000)
        text += str(page["text"])
        assert page["total_lines"] == 2000
        start = page["next_line"]
    assert text.encode() == content
    long = ("é" * 9000 + "\n" + "tail").encode()
    parts, segment = "", 0
    while segment is not None:
        page = read_lines(long, ReadRange(path="a", segment=segment), 24576)
        parts += str(page["text"])
        segment = page["next_segment"]
    assert parts == "é" * 9000 + "\n" and page["next_line"] == 2
    with pytest.raises(ToolError, match="BUILD_READ_RANGE_OUTSIDE_FILE"):
        read_lines(b"a\n", ReadRange(path="a", start_line=3), 100)
    assert read_lines(b"", ReadRange(path="a"), 100)["text"] == ""


def test_an_oversized_context_is_reduced_before_it_is_refused(coding: Any) -> None:
    agent, state, provider = coding
    render, sizes = provider.render, []

    def measured(instructions: str, data: str, schema: Any, tokens: int) -> Any:
        sizes.append(len(data))
        context = json.loads(data)
        padding = "p" * 70000 if "CONTEXT_REDUCED" not in context["gaps"] else ""
        return render(instructions, data + padding, schema, tokens)

    provider.render = measured
    waiting = preview(agent, state)
    assert waiting.agent and waiting.agent.phase == "awaiting_outbound" and len(sizes) == 2
    provider.render = lambda i, d, s, t: render(i, d + "p" * 70000, s, t)
    with pytest.raises(ToolError, match="BUILD_AGENT_MODEL_INPUT_LIMIT"):
        preview(agent, waiting)
    assert agent.builds.store.get(state.grant.project, state.grant.run).agent.phase == "idle"
    text = "".join(f"{n}\n" for n in range(4000))
    page = {"path": "a", "first_line": 1, "last_line": 4000, "next_line": None, "text": text}
    context = {
        "gaps": [],
        "history": [{}] * 9,
        "observations": [{"digest": "d", "payload": "p" * 20000}] * 2,
        "obligations": [{"id": "o", "property": "p", "mandatory": True, "setup": "s"}],
        "baseline": {"analyses": [1]},
        "candidate": {"files": [page]},
        "repair": {"payload": "kept"},
    }
    lengths = [len(json.dumps(reduced(context, level))) for level in range(LEVELS)]
    assert lengths == sorted(lengths, reverse=True) and lengths[-1] < 4000
    short = reduced(context, 3)["candidate"]["files"][0]
    assert short["text"] == "".join(f"{n}\n" for n in range(short["last_line"]))
    assert short["next_line"] == short["last_line"] + 1
    assert reduced(context, 3)["repair"] == {"payload": "kept"}


def test_an_interrupted_operation_settles_to_idle_once(coding: Any) -> None:
    agent, state, provider = coding
    provider.body = {
        "rationale": "Edit",
        "action": replacement(state.checkpoint, "x = 1", "x = 2"),
    }
    decided = generate(agent, preview(agent, state))
    assert decided.agent is not None
    store = agent.builds.store
    running = store.compare_swap(
        decided,
        decided.changed(
            status="editing", agent=decided.agent.model_copy(update={"phase": "action_running"})
        ),
        uuid4(),
        "edit_reserved",
        "fixture",
    )
    assert next_actions(running)[0].action == "recover_edit"
    operation = uuid4()
    settled = agent.settle_interrupted(state.grant.project, state.grant.run, operation)
    assert settled.status == "ready" and settled.agent.phase == "idle"
    assert settled.used == running.used
    assert agent.settle_interrupted(state.grant.project, state.grant.run, operation) == settled


def test_protected_paths_need_the_terminal(tmp_path: Path) -> None:
    from tests.unit.test_build_runs import setup_service

    service, state, store, _ = setup_service(tmp_path)
    scope = state.grant.scope.model_copy(update={"unprotected": (".github/workflows",)})
    lifted = state.model_copy(update={"grant": state.grant.model_copy(update={"scope": scope})})
    store.states[(state.grant.project, state.grant.run)] = lifted
    arguments = (state.grant.project, state.grant.run, 0, uuid4(), lifted.grant.fingerprint)
    with pytest.raises(ToolError, match="BUILD_PROTECTED_PATHS_REQUIRE_TERMINAL"):
        service.approve(*arguments, terminal=False)
    assert service.approve(*arguments).status == "ready"


def test_the_edit_contract_is_required_in_new_batches() -> None:
    assert EditBatchV2.model_fields["contract"].is_required()
