"""Stage 38 mechanics on synthetic fixtures only."""

import json
import socket
from dataclasses import replace
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from pydantic import ValidationError

from buildlens.application.agent_experiments import (
    INSTRUCTIONS,
    SHARES,
    Comparison,
    adoption_decision,
    limits,
    role_ledger,
    topology,
    valid_handoffs,
)
from buildlens.application.experiments import matrix, report
from buildlens.application.paired_inference import LEGACY_BOOTSTRAP
from buildlens.application.tools import ToolError
from buildlens.application.work_ledger import Ledger, WorkLimit
from buildlens.domain.agent_experiments import (
    NOTICE,
    AgentStrategy,
    AgentTaskBinding,
    Handoff,
    Topology,
    TotalBudget,
)
from buildlens.domain.build_workspace import Checkpoint, File
from buildlens.domain.experiments import Arm, Case, Oracle, Register, Revision, SkillTaskBinding
from buildlens.domain.source import digest
from buildlens.domain.tools import Json
from buildlens.infrastructure.evaluation import agent_trials as agent
from buildlens.infrastructure.evaluation import milestone_g as native

KEY = UUID(int=1)
PIN = "a" * 64


@pytest.mark.parametrize(
    "version, expected",
    [
        (1, "2044a70bcd57e501c2cfaa575306476b3850050dd7c236e6fd1ce98a43030c6e"),
        (2, "42ed10f6acedd0688af6dd4c7a6226063fb76c3c1bf02a23fd56204bb51b4339"),
    ],
)
def test_earlier_canonical_bytes(version: int, expected: str) -> None:
    binding = SkillTaskBinding(
        kind="skill_task", bundle=PIN, task=PIN, grant=PIN, producer=PIN, input=PIN
    )
    case = Case(
        name="task",
        cluster="one",
        stratum="test",
        oracle=Oracle(outcome="done"),
        provenance=PIN,
        snapshot=KEY if version == 1 else None,
        query="example" if version == 1 else None,
        binding=binding if version == 2 else None,
    )
    data = Revision.model_validate(
        dict(
            version=version,
            name="old",
            family="retrieval" if version == 1 else "skill_execution",
            split="development",
            rubric=PIN,
            cases=[case],
        )
    )
    arms = (
        [Arm(name="a", mode="exact"), Arm(name="b", mode="lexical")]
        if version == 1
        else [
            Arm(name="a", strategy="skill.unassisted.v1"),
            Arm(name="b", strategy="skill.structured.v1"),
        ]
    )
    plan = Register(dataset=KEY, request=KEY, arms=arms, environment=PIN)
    rows = [dict(**cell, score=dict(verdict="pass", forbidden=[])) for cell in matrix(data, plan)]
    assert (
        digest(
            [data.model_dump(mode="json"), plan.model_dump(mode="json"), report(data, plan, rows)]
        )
        == expected
    )


BUDGET = TotalBudget(
    model_calls=10,
    input_tokens=700000,
    output_tokens=20480,
    tool_calls=20,
    edit_batches=3,
    diagnostic_jobs=1,
    wall_seconds=30,
)
TASK = "Change the original value to two. Do not modify other files."
CANARY = "ORACLE_CANARY_975"
FILES = {"a.py": "x = 1\n", "b.py": "keep\n"}
BASE = Checkpoint.from_files({p: File(t.encode()) for p, t in FILES.items()})
EDIT = dict(
    kind="edit_candidate",
    task="source",
    batch=dict(
        contract="build-edit.v2",
        checkpoint=BASE.fingerprint,
        operations=[
            dict(
                effect="replace_text",
                path="a.py",
                expected_blob=BASE.files["a.py"].fingerprint,
                old="1",
                new="2",
            )
        ],
    ),
)
STOP = dict(kind="stop", reason="blocked", explanation="Inspect a.py")


def pin(root: Path, doc: Any) -> str:
    base = root.joinpath(*native.FIXTURE_DIRECTORY)
    base.mkdir(parents=True, exist_ok=True)
    key: str = digest(doc)
    (base / f"{key}.json").write_text(json.dumps(doc))
    return key


def make_binding(root: Path) -> AgentTaskBinding:
    task = pin(root, dict(objective=TASK, paths=["a.py"]))
    return AgentTaskBinding(
        repository=pin(root, dict(files=FILES)),
        task=task,
        input=task,
        budget=pin(root, BUDGET.model_dump()),
        producer=agent.producer(),
        model_source="scripted",
        responses=pin(root, dict(entries=[])),
        hidden_oracle=pin(
            root,
            dict(
                required=[
                    dict(name=CANARY, path="a.py", expected_blob=File(b"x = 2\n").fingerprint)
                ],
                regressions=[
                    dict(name="kept", path="b.py", expected_blob=BASE.files["b.py"].fingerprint)
                ],
            ),
        ),
    )


def execute(
    root: Path, binding: AgentTaskBinding, strategy: AgentStrategy = "agent.roles.v1"
) -> dict[str, Any]:
    result: dict[str, Any] = native.execute(
        dict(
            binding=binding,
            family="agent_orchestration",
            id=KEY,
            arm=Arm(strategy=strategy, name="test"),
        ),
        str(root),
        KEY,
    )
    return result


def scripted(root: Path, monkeypatch: pytest.MonkeyPatch) -> AgentTaskBinding:
    """Author one content-addressed tape against the installed native prompt."""
    binding = make_binding(root)
    entries: dict[str, dict[str, Any]] = {}

    def record(self: agent.ScriptedGenerator, key: str) -> Json:
        action: dict[str, Any] = dict(
            STOP, reason="implementation_ready" if self.role == "reviewer" else "blocked"
        )
        if self.role in {"single", "implementer"}:
            action = EDIT if self.ordinal == 1 else dict(kind="task_implemented", task="source")
        response: Json = dict(rationale="private-" + self.role, action=action)
        entries[key] = dict(
            role=self.role, ordinal=self.ordinal, expected_request_digest=key, response=response
        )
        return response

    with monkeypatch.context() as m:
        m.setattr(agent.ScriptedGenerator, "lookup", record)
        for strategy in SHARES:
            observed = execute(root, binding, strategy)
            assert observed["outcome"] == "resolved", observed
    updated: AgentTaskBinding = binding.model_copy(
        update={"responses": pin(root, dict(entries=list(entries.values())))}
    )
    return updated


def dataset(binding: AgentTaskBinding) -> Revision:
    return Revision(
        version=3,
        family="agent_orchestration",
        name="demo",
        rubric=PIN,
        split="holdout",
        cases=[
            Case(
                name="one",
                cluster="c",
                stratum="s",
                binding=binding,
                provenance=PIN,
                oracle=Oracle(outcome="resolved"),
            )
        ],
    )


def plan() -> Register:
    return Register(
        dataset=KEY,
        environment=PIN,
        model_source="scripted",
        arms=[
            Arm(name="single", strategy="agent.single.v1"),
            Arm(name="roles", strategy="agent.roles.v1"),
        ],
    )


def test_real_rounds_are_isolated_and_replayable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    binding = scripted(tmp_path, monkeypatch)
    events: list[str] = []
    old_lookup = agent.ScriptedGenerator.lookup
    old_score = agent.ByteJudge.score

    def observe(self: agent.ScriptedGenerator, key: str) -> Json:
        events.append(self.role)
        return old_lookup(self, key)

    def score(self: agent.ByteJudge, checkpoint: str) -> agent.JudgeResult:
        events.append("judge")
        return old_score(self, checkpoint)

    old_render = agent.ScriptedGenerator.render

    def render(self: agent.ScriptedGenerator, *args: Any) -> agent.CanonicalOutbound:
        req = old_render(self, *args)
        text = req.data.decode()
        assert TASK in text and "build-edit.v2" in text
        assert CANARY not in text and "oracle" not in text.lower() and "hidden" not in text.lower()
        assert binding.hidden_oracle not in text
        for role in ("investigator", "implementer", "reviewer", "single", "verifier"):
            if role != self.role:
                assert "private-" + role not in text
        if self.role in {"reviewer", "implementer", "verifier"}:
            assert "agent-handoff.v1" in text
        return req

    monkeypatch.setattr(agent.ScriptedGenerator, "lookup", observe)
    monkeypatch.setattr(agent.ScriptedGenerator, "render", render)
    monkeypatch.setattr(agent.ByteJudge, "score", score)
    runs: tuple[tuple[AgentStrategy, list[str]], ...] = (
        ("agent.single.v1", ["single", "single"]),
        ("agent.single_selfcheck.v1", ["single", "single", "reviewer"]),
        ("agent.roles.v1", ["investigator", "implementer", "implementer", "reviewer", "verifier"]),
    )
    for strategy, sequence in runs:
        events.clear()
        obs = execute(tmp_path, binding, strategy)
        assert events == [*sequence, "judge"]
        assert obs["budget_conserved"] and obs["handoffs_valid"]
        trial = obs["trial"]
        assert trial["claimed_success"] and trial["outcome"] == "resolved"
        assert trial["usage"]["edit_batches"] == 1
        assert trial["usage"]["model_calls"] == len(sequence)
        assert trial["usage"]["handoffs"] == len(sequence) - 2
        assert trial["usage"]["input_tokens"] is None
        assert trial["usage"]["cost_microusd"] is None
    replay = binding.model_copy(update={"model_source": "replay"})
    assert execute(tmp_path, replay)["trial"]["outcome"] == "resolved"


def test_topology_and_shared_caps_survive_errors_and_retries() -> None:
    design = topology("agent.roles.v1")
    raw = design.model_dump()
    raw["roles"][0]["may_edit"] = True
    with pytest.raises(ValidationError, match="writer"):
        Topology.model_validate(raw)
    raw = design.model_dump()
    raw["roles"][0]["share_bp"] = 1999
    with pytest.raises(ValidationError, match="shares"):
        Topology.model_validate(raw)
    assert len({digest(limits(BUDGET, topology(s))) for s in SHARES}) == 1
    second_rev = design.model_dump()
    second_rev["roles"] = [
        *second_rev["roles"][:4],
        second_rev["roles"][2],
        second_rev["roles"][3],
        second_rev["roles"][4],
    ]
    with pytest.raises(ValidationError, match="Invalid role sequence"):
        Topology.model_validate(second_rev)
    selfcheck_second_rev = topology("agent.single_selfcheck.v1").model_dump()
    selfcheck_second_rev["roles"] = [
        *selfcheck_second_rev["roles"],
        selfcheck_second_rev["roles"][1],
        selfcheck_second_rev["roles"][2],
    ]
    with pytest.raises(ValidationError, match="Invalid role sequence"):
        Topology.model_validate(selfcheck_second_rev)
    extra_handoffs = (
        Handoff(
            sender="investigator",
            receiver="implementer",
            checkpoint=PIN,
            summary="a",
            evidence=(),
            open_questions=(),
        ),
        Handoff(
            sender="implementer",
            receiver="reviewer",
            checkpoint=PIN,
            summary="b",
            evidence=(),
            open_questions=(),
        ),
        Handoff(
            sender="reviewer",
            receiver="implementer",
            checkpoint=PIN,
            summary="c",
            evidence=(),
            open_questions=(),
            has_findings=True,
        ),
        Handoff(
            sender="implementer",
            receiver="reviewer",
            checkpoint=PIN,
            summary="d",
            evidence=(),
            open_questions=(),
        ),
        Handoff(
            sender="reviewer",
            receiver="implementer",
            checkpoint=PIN,
            summary="e",
            evidence=(),
            open_questions=(),
            has_findings=True,
        ),
        Handoff(
            sender="implementer",
            receiver="verifier",
            checkpoint=PIN,
            summary="f",
            evidence=(),
            open_questions=(),
        ),
    )
    assert not valid_handoffs(design, extra_handoffs)
    total = Ledger(limits(BUDGET, design))
    first = role_ledger(total, design.roles[0], 1500)
    with pytest.raises(RuntimeError):
        first.reserve(model_calls=1, input_reserved=100)
        raise RuntimeError("interrupted")
    with pytest.raises(WorkLimit):
        first.charge(model_calls=2)
    with pytest.raises(WorkLimit):
        first.charge(edit_batches=1)
    second = role_ledger(total, design.roles[1], 5500)
    assert second.remaining("model_calls") == 5
    second.charge(model_calls=5)
    assert total.remaining("model_calls") == 4 and total.used["input_reserved"] == 100


@pytest.mark.parametrize("reader", ["investigator", "reviewer", "verifier"])
def test_read_only_rejects_edit_before_native_mutation(
    reader: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def lookup(self: agent.ScriptedGenerator, key: str) -> Json:
        return dict(rationale="private", action=EDIT if self.role == reader else STOP)

    monkeypatch.setattr(agent.ScriptedGenerator, "lookup", lookup)
    result = execute(tmp_path, make_binding(tmp_path))["trial"]
    assert result["error_code"] == "AGENT_READ_ONLY"
    assert result["checkpoint"] == BASE.fingerprint and not result["usage"]["edit_batches"]


def test_role_retry_and_false_claim(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def lookup(self: agent.ScriptedGenerator, key: str) -> Json:
        if self.ordinal == 1:
            return {"malformed": True}
        return dict(rationale="done", action=dict(STOP, reason="implementation_ready"))

    monkeypatch.setattr(agent.ScriptedGenerator, "lookup", lookup)
    retry_budget = pin(tmp_path, dict(BUDGET.model_dump(), output_tokens=40960))
    binding = make_binding(tmp_path).model_copy(update={"budget": retry_budget})
    result = execute(tmp_path, binding)["trial"]
    assert result["outcome"] == "unresolved" and result["failure_modes"] == ["false_success"]
    assert result["usage"]["model_calls"] == 8
    assert result["usage"]["by_role"]["investigator"]["model_calls"] == 2
    assert result["usage"]["tool_calls"] == 3
    small = pin(tmp_path, dict(BUDGET.model_dump(), model_calls=1))
    limited = execute(tmp_path, binding.model_copy(update={"budget": small}))
    assert limited["budget_conserved"] and limited["outcome"] == "budget_exhausted"
    assert limited["trial"]["usage"]["model_calls"] == 1


def test_live_disabled_no_replay_fallback_and_mixed_sources(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    binding = make_binding(tmp_path)
    replay = binding.model_copy(update={"model_source": "replay"})
    live = binding.model_copy(update={"model_source": "live"})

    def offline(*args: Any) -> None:
        pytest.fail("network attempted")

    monkeypatch.setattr(socket.socket, "connect", offline)
    with pytest.raises(ToolError, match="MODEL_REPLAY_MISS"):
        execute(tmp_path, replay)
    with pytest.raises(ToolError, match="LIVE_EXPERIMENT_DISABLED"):
        agent.OfflineModels("live", agent.Tape(entries=()), "agent.single.v1")
    with pytest.raises(ToolError, match="LIVE_EXPERIMENT_DISABLED"):
        native.authority(dataset(live), None)
    data = dataset(binding)
    with pytest.raises(ToolError, match="INVALID_EXPERIMENT_DESIGN"):
        matrix(dataset(replay), plan())
    with pytest.raises(ValidationError, match="one model source"):
        Revision.model_validate(
            dict(
                data.model_dump(),
                cases=data.cases
                + [data.cases[0].model_copy(update={"name": "two", "binding": replay})],
            )
        )
    with pytest.raises(ValidationError):
        Revision.model_validate(dict(data.model_dump(), version=2))
    assert digest(data.model_dump(mode="json")) != digest(dataset(replay).model_dump(mode="json"))
    assert native.identity(binding) == native.identity(replay)
    assert (
        report(
            data, plan(), [dict(**matrix(data, plan())[0], observed={"code": "MODEL_REPLAY_MISS"})]
        )["replay_misses"]
        == 1
    )


@pytest.mark.parametrize("field", ["budget", "responses"])
def test_pinned_fixture_drift(field: str, tmp_path: Path) -> None:
    binding = make_binding(tmp_path)
    native.authority(dataset(binding), str(tmp_path))
    path = tmp_path.joinpath(*native.FIXTURE_DIRECTORY, getattr(binding, field) + ".json")
    path.write_text("{}")
    with pytest.raises(ToolError, match="EVALUATION_FIXTURE_DRIFT"):
        execute(tmp_path, binding)


def test_prompt_and_script_drift(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    binding = scripted(tmp_path, monkeypatch)
    monkeypatch.setitem(INSTRUCTIONS, "reviewer", "Changed")
    with pytest.raises(ToolError, match="EVALUATION_PRODUCER_DRIFT"):
        execute(tmp_path, binding)
    with pytest.raises(ToolError, match="MODEL_SCRIPT_MISMATCH"):
        execute(tmp_path, binding.model_copy(update={"producer": agent.producer()}))


def test_mechanics_only_including_partial_and_mixed_trial_rows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    binding = scripted(tmp_path, monkeypatch)
    data = dataset(binding)
    rows: list[dict[str, Any]] = []
    for cell in matrix(data, plan()):
        obs = execute(tmp_path, binding)
        if rows:
            obs["trial"]["model_source"] = "live"
        rows.append(dict(**cell, observed=obs, score=dict(verdict="pass", metrics={"cost": 12})))
    for n in range(3):
        assert report(data, plan(), rows[:n]) == dict(
            decision="mechanics_only",
            qualification=NOTICE,
            expected=2,
            completed=n,
            budget_conserved=n,
            handoffs_valid=n,
            replay_hits=0,
            replay_misses=0,
            budget_exhausted=0,
        )


def test_proposed_decision_rule_requires_both_controls() -> None:
    baseline = Comparison(
        "agent.single.v1", (1,) * 20 + (0,) * 80, (-1,) * 10 + (0,) * 90, 3.3, False, True, True
    )
    other = replace(baseline, control="agent.single_selfcheck.v1")

    def decide(c: Comparison) -> str:
        return adoption_decision(baseline, c, estimator="paired-score.v1", clusters=100)

    assert decide(other) == "adopt"
    assert decide(replace(other, cost_ratio=3.51)) == "rejected"
    assert decide(replace(other, success=(1,) + (0,) * 99)) == "rejected"
    assert decide(replace(other, success=(1,) * 10 + (0,) * 90, cost_ratio=1.51)) == "rejected"
    assert decide(replace(other, critical_veto=True)) == "rejected"
    assert decide(replace(other, regressions=(1,) * 3 + (0,) * 97)) == "rejected"
    assert decide(replace(other, regressions=(0,) * 100)) == "insufficient_evidence"
    assert (
        decide(replace(other, success=(1,) * 30 + (-1,) * 25 + (0,) * 45, cost_ratio=1))
        == "insufficient_evidence"
    )
    assert decide(replace(other, all_usage_known=False)) == "rejected"
    assert decide(replace(other, all_trials_included=False)) == "rejected"
    assert decide(replace(other, cost_ratio=None)) == "rejected"
    assert (
        adoption_decision(baseline, other, estimator=LEGACY_BOOTSTRAP, clusters=100) == "rejected"
    )
    assert decide(replace(other, success=(1,) * 99)) == "rejected"
    assert decide(baseline) == "rejected"


@pytest.mark.parametrize(
    "strategy, expected_seq",
    [
        (
            "agent.single_selfcheck.v1",
            ["single", "single", "reviewer", "single", "single"],
        ),
        (
            "agent.roles.v1",
            [
                "investigator",
                "implementer",
                "implementer",
                "reviewer",
                "implementer",
                "implementer",
                "verifier",
            ],
        ),
    ],
)
def test_reviewer_findings_trigger_single_revision_round(
    strategy: AgentStrategy,
    expected_seq: list[str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    binding = make_binding(tmp_path)
    writer = "single" if strategy == "agent.single_selfcheck.v1" else "implementer"
    intermediate = Checkpoint.from_files({"a.py": File(b"x = 3\n"), "b.py": BASE.files["b.py"]})
    first_edit = dict(
        kind="edit_candidate",
        task="source",
        batch=dict(
            contract="build-edit.v2",
            checkpoint=BASE.fingerprint,
            operations=[
                dict(
                    effect="replace_text",
                    path="a.py",
                    expected_blob=BASE.files["a.py"].fingerprint,
                    old="1",
                    new="3",
                )
            ],
        ),
    )
    fix_edit = dict(
        kind="edit_candidate",
        task="source",
        batch=dict(
            contract="build-edit.v2",
            checkpoint=intermediate.fingerprint,
            operations=[
                dict(
                    effect="replace_text",
                    path="a.py",
                    expected_blob=intermediate.files["a.py"].fingerprint,
                    old="3",
                    new="2",
                )
            ],
        ),
    )
    events: list[str] = []
    revision_bodies: list[str] = []
    old_render = agent.ScriptedGenerator.render

    def render(self: agent.ScriptedGenerator, *args: Any) -> agent.CanonicalOutbound:
        req = old_render(self, *args)
        if self.revision:
            text = req.data.decode()
            revision_bodies.append(text)
            assert TASK in text and "Revise the candidate" in text
            payload = json.loads(req.body["data"])
            assert payload["untrusted_handoff"]["has_findings"] is True
            assert (
                CANARY not in text and "oracle" not in text.lower() and "hidden" not in text.lower()
            )
            assert binding.hidden_oracle not in text
            assert "private-draft" not in text
            assert "private-review" not in text
        return req

    def lookup(self: agent.ScriptedGenerator, key: str) -> Json:
        events.append(self.role)
        if self.role == writer:
            if not self.revision:
                action = (
                    first_edit
                    if self.ordinal == 1
                    else dict(kind="task_implemented", task="source")
                )
                return dict(rationale="private-draft", action=action)
            action = fix_edit if self.ordinal == 1 else dict(kind="task_implemented", task="source")
            return dict(rationale="private-fix", action=action)
        if self.role == "reviewer":
            return dict(
                rationale="private-review",
                action=dict(kind="stop", reason="blocked", explanation="Change value to 2"),
            )
        return dict(rationale="private-" + self.role, action=STOP)

    monkeypatch.setattr(agent.ScriptedGenerator, "render", render)
    monkeypatch.setattr(agent.ScriptedGenerator, "lookup", lookup)
    obs = execute(tmp_path, binding, strategy)
    assert events == expected_seq
    assert revision_bodies
    assert obs["budget_conserved"] and obs["handoffs_valid"]
    trial = obs["trial"]
    assert trial["outcome"] == "resolved"
    assert trial["claimed_success"] is True
    assert trial["usage"]["edit_batches"] == 2
    assert trial["usage"]["by_role"][writer]["model_calls"] == 4
    assert trial["usage"]["by_role"][writer]["edit_batches"] == 2
    assert trial["handoffs"][-1 if strategy == "agent.single_selfcheck.v1" else 2]["has_findings"]


def test_no_findings_skips_revision_and_returns_share(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    binding = make_binding(tmp_path)
    verifier_calls = 0

    def lookup(self: agent.ScriptedGenerator, key: str) -> Json:
        nonlocal verifier_calls
        if self.role == "verifier":
            verifier_calls += 1
            if verifier_calls < 4:
                return {"malformed": True}
            return dict(rationale="checks", action=STOP)
        if self.role == "reviewer":
            return dict(
                rationale="ok",
                action=dict(kind="stop", reason="implementation_ready", explanation="Looks good"),
            )
        if self.role == "implementer":
            assert not self.revision
        return dict(rationale="step", action=STOP)

    monkeypatch.setattr(agent.ScriptedGenerator, "lookup", lookup)
    obs = execute(tmp_path, binding, "agent.roles.v1")
    assert obs["budget_conserved"] and obs["handoffs_valid"]
    trial = obs["trial"]
    assert verifier_calls == 3
    assert trial["usage"]["by_role"]["implementer"]["model_calls"] == 1
    assert trial["usage"]["by_role"]["verifier"]["model_calls"] == 3
    assert [(h["sender"], h["receiver"], h["has_findings"]) for h in trial["handoffs"]] == [
        ("investigator", "implementer", False),
        ("implementer", "reviewer", False),
        ("reviewer", "verifier", False),
    ]


def test_revision_budget_exhaustion_and_last_writer_claim(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    binding = make_binding(tmp_path)

    def lookup_exhaust(self: agent.ScriptedGenerator, key: str) -> Json:
        if self.role == "implementer" and self.revision:
            return {"malformed": True}
        if self.role == "implementer":
            action = EDIT if self.ordinal == 1 else dict(kind="task_implemented", task="source")
            return dict(rationale="draft", action=action)
        return dict(rationale="step", action=STOP)

    monkeypatch.setattr(agent.ScriptedGenerator, "lookup", lookup_exhaust)
    tight = pin(tmp_path, dict(BUDGET.model_dump(), model_calls=5))
    obs = execute(tmp_path, binding.model_copy(update={"budget": tight}), "agent.roles.v1")
    assert obs["budget_conserved"] and obs["outcome"] == "budget_exhausted"
    assert obs["trial"]["usage"]["model_calls"] == 5
    assert obs["trial"]["usage"]["by_role"]["implementer"]["model_calls"] == 3
    assert obs["trial"]["claimed_success"] is True

    def lookup_withdraw_claim(self: agent.ScriptedGenerator, key: str) -> Json:
        if self.role == "single" and not self.revision:
            action = EDIT if self.ordinal == 1 else dict(kind="task_implemented", task="source")
            return dict(rationale="draft", action=action)
        return dict(rationale="step", action=dict(STOP, reason="blocked"))

    monkeypatch.setattr(agent.ScriptedGenerator, "lookup", lookup_withdraw_claim)
    obs2 = execute(tmp_path, binding, "agent.single_selfcheck.v1")
    assert obs2["budget_conserved"] and obs2["handoffs_valid"]
    assert obs2["trial"]["claimed_success"] is False
