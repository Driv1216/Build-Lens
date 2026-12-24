"""Earned verification, repository policy, shard batches and retained v1 records."""

import base64
import json
from pathlib import Path
from time import monotonic
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest

from buildlens.application.build_obligations import compile_obligations
from buildlens.application.build_text import excerpt
from buildlens.application.tools import ToolError, Work
from buildlens.domain.build_budget import SMALL
from buildlens.domain.build_execution import GuestJob, GuestProbe
from buildlens.domain.build_run import BuildRun
from buildlens.domain.build_verification import CheckSpec, assess
from buildlens.domain.build_verification_session import VerificationSession
from buildlens.domain.build_workspace import Checkpoint, File
from buildlens.domain.repository_policy import PolicyCheck, RepositoryPolicy
from buildlens.domain.source import digest
from buildlens.infrastructure.build_native_verification import (
    ExpectedResponse,
    NativeCheck,
    NativeVerification,
)
from buildlens.infrastructure.build_receipts import HostReceiptKey, ReceiptVerifier
from tests.unit.test_build_verification_engine import prepare_engine

GOLDEN = json.loads(
    (Path(__file__).parents[1] / "fixtures" / "build_v1_records.json").read_text(encoding="utf-8")
)
ENVIRONMENT = "b" * 64


def work(seconds: float = 30) -> Work:
    return Work(monotonic() + seconds)


@pytest.mark.parametrize("name", ["action_ready", "awaiting_outbound"])
def test_v1_build_records_reopen_with_identical_bytes(name: str) -> None:
    record = GOLDEN[name]
    state = BuildRun.model_validate(record["payload"])
    assert state.model_dump(mode="json") == record["payload"]
    assert state.fingerprint == record["fingerprint"] == digest(record["payload"])


def test_v1_verification_session_reduces_to_the_same_report() -> None:
    record = GOLDEN["session"]
    state = VerificationSession.model_validate(record["payload"])
    assert state.model_dump(mode="json") == record["payload"]
    assert state.fingerprint == record["fingerprint"]
    assert state.approval_digest == record["approval_digest"]
    assert state.receipts[0].signing_payload().decode() == GOLDEN["signing_payload"]
    public = bytes.fromhex(GOLDEN["public_key"])
    verifier = ReceiptVerifier({state.receipts[0].key_id: public})
    again = assess(
        state.scope, state.obligations, state.checks, state.receipts, verifier.authenticate
    )
    assert state.report is not None and again.status == "verified"
    assert again.model_dump_json() == state.report.model_dump_json()


def checks_for(engine: Any, run: BuildRun, count: int) -> tuple[CheckSpec, ...]:
    revision = engine.builds.store.approved_revision(run.grant)
    obligation = compile_obligations(revision, run.grant.strategy)[0]
    return tuple(
        CheckSpec(
            id=f"check-{index}",
            obligation=obligation,
            recipe="a" * 64,
            oracle="c" * 64,
            selectors="d" * 64,
            assertion="Scripted native oracle result",
            evidence_kind="independent_probe",
        )
        for index in range(count)
    )


def approved(tmp_path: Path, count: int = 1, policy: RepositoryPolicy | None = None) -> Any:
    engine, first, journal, runner, builds = prepare_engine(tmp_path)
    run = builds.store.get(first.project, first.run)
    state = engine.prepare(
        first.project,
        first.run,
        uuid4(),
        ENVIRONMENT,
        checks_for(engine, run, count),
        policy=policy,
    )
    state = engine.approve(
        state.project, state.run, state.id, state.generation, uuid4(), state.approval_digest
    )
    return engine, state, journal, runner, builds


def finish(engine: Any, state: VerificationSession) -> VerificationSession:
    while state.status == "approved":
        state = engine.advance(
            state.project, state.run, state.id, state.generation, uuid4(), work()
        )
    return state


@pytest.mark.parametrize(
    ("outcome", "status", "origin"),
    [
        (("satisfied", "fail_to_pass"), "verified", "fail_to_pass"),
        (("satisfied", "new_target"), "verified", "new_target"),
        (("satisfied", "stable_pass"), "partially_verified", "preserved_only"),
        (("violated", "preexisting_failure"), "failed", None),
        (("unresolved", "unresolved_or_conflicting"), "unverified", None),
    ],
)
def test_only_new_evidence_earns_a_verified_requirement(
    tmp_path: Path, outcome: tuple[str, str], status: str, origin: str | None
) -> None:
    engine, state, _, runner, _ = approved(tmp_path)
    runner.outcomes = {"check-0": outcome}
    report = finish(engine, state).report
    assert report is not None and report.version == "build-verification.v2"
    assert report.status == status
    assert [item.origin for item in report.requirements] == [origin]
    assert report.regression is not None
    assert (report.regression.status, report.regression.reason) == (
        "regression_not_executed",
        "no_policy",
    )


POLICY = RepositoryPolicy(
    checks=(
        PolicyCheck(kind="tests", recipe=GuestJob(recipe="python_script", target="run_tests.py")),
        PolicyCheck(
            kind="lint",
            recipe=GuestJob(recipe="python_syntax", target="src/main.py"),
            mandatory=False,
        ),
    )
)


def policy_spec(item: PolicyCheck, obligation: Any, environment: str) -> CheckSpec | None:
    if item.kind == "lint":
        return None
    return CheckSpec(
        id=obligation.id,
        obligation=obligation,
        recipe="a" * 64,
        oracle="c" * 64,
        selectors="d" * 64,
        assertion="Exit status",
        evidence_kind="supervised_execution",
    )


def test_policy_checks_are_pinned_and_a_check_that_cannot_run_is_reported(tmp_path: Path) -> None:
    engine, first, _, runner, builds = prepare_engine(tmp_path)
    runner.policy_check = policy_spec
    run = builds.store.get(first.project, first.run)
    state = engine.prepare(
        run.grant.project,
        run.grant.run,
        uuid4(),
        ENVIRONMENT,
        checks_for(engine, run, 1),
        policy=POLICY,
    )
    assert [item.id for item in state.obligations][-2:] == ["policy-01-tests", "policy-02-lint"]
    assert state.terms is not None and state.terms.policy == POLICY.fingerprint
    assert state.terms.policy_items[1].check is None
    state = engine.approve(
        state.project, state.run, state.id, state.generation, uuid4(), state.approval_digest
    )
    report = finish(engine, state).report
    assert report is not None and report.status == "verified" and report.regression is not None
    assert report.regression.status == "regression_not_executed"
    assert report.regression.reason == "environment_incompatible"
    assert report.regression.executed == ("tests",)
    assert report.regression.not_executed == ("lint",)


def test_a_failing_mandatory_policy_check_fails_the_session(tmp_path: Path) -> None:
    engine, first, _, runner, builds = prepare_engine(tmp_path)
    runner.policy_check = policy_spec
    runner.outcomes = {"policy-01-tests": ("violated", "regression")}
    run = builds.store.get(first.project, first.run)
    state = engine.prepare(
        run.grant.project, run.grant.run, uuid4(), ENVIRONMENT, checks_for(engine, run, 1),
        policy=RepositoryPolicy(checks=POLICY.checks[:1]),
    )  # fmt: skip
    state = engine.approve(
        state.project, state.run, state.id, state.generation, uuid4(), state.approval_digest
    )
    report = finish(engine, state).report
    assert report is not None and report.status == "failed" and report.regression is not None
    assert report.regression.status == "executed"


def test_a_check_that_cannot_finish_is_refused_before_anything_changes(tmp_path: Path) -> None:
    engine, state, journal, runner, builds = approved(tmp_path)
    runner.deadline = lambda check: 60
    before = builds.store.get(state.project, state.run)
    with pytest.raises(ToolError, match="VERIFICATION_DEADLINE_INSUFFICIENT"):
        engine.advance(state.project, state.run, state.id, state.generation, uuid4(), work(10))
    with pytest.raises(ToolError, match="VERIFICATION_DEADLINE_INSUFFICIENT"):
        engine.admissible(state.project, state.run, state.id, 10)
    assert journal.get(state.project, state.run, state.id) == state
    assert builds.store.get(state.project, state.run) == before
    engine.admissible(state.project, state.run, state.id, 90)
    runner.deadline = lambda check: SMALL.work.active_seconds + 1
    with pytest.raises(ToolError, match="BUILD_VERIFICATION_BUDGET_EXHAUSTED"):
        engine.advance(state.project, state.run, state.id, state.generation, uuid4(), work(10000))
    assert journal.get(state.project, state.run, state.id) == state


def test_batch_shards_settle_in_any_order_and_charge_measured_time(tmp_path: Path) -> None:
    engine, state, journal, runner, builds = approved(tmp_path, count=2)
    runner.deadline = lambda check: 20
    before = builds.store.get(state.project, state.run)
    published: list[VerificationSession] = []
    request = uuid4()
    begin = lambda: engine.begin_batch(  # noqa: E731
        state.project,
        state.run,
        state.id,
        state.generation,
        request,
        deadline_seconds=30,
        publish=lambda _, pending: published.append(pending),
    )
    pending = begin()
    assert pending.status == "running" and begin() == pending and published == [pending]
    reserved = builds.store.get(state.project, state.run)
    assert reserved.used["active_seconds"] - before.used.get("active_seconds", 0) == 40
    assert reserved.used["verification_jobs"] - before.used.get("verification_jobs", 0) == 2
    batch = pending.pending_batch
    assert batch is not None
    for shard in reversed(batch.shards):
        arguments = (
            state.project,
            state.run,
            state.id,
            batch.id,
            shard.check,
            shard.execution,
            pending.scope_digest,
        )
        receipt = engine.record_shard(*arguments, work())
        assert engine.record_shard(*arguments, work()) == receipt
        with pytest.raises(ToolError, match="VERIFICATION_BATCH_CHANGED"):
            engine.record_shard(*arguments[:-2], uuid4(), pending.scope_digest, work())
    assert runner.calls == 2
    settle = uuid4()
    final = engine.combine(state.project, state.run, state.id, batch.id, pending.generation, settle)
    assert final == engine.combine(
        state.project, state.run, state.id, batch.id, pending.generation, settle
    )
    assert final.status == "complete" and final.report is not None
    assert final.report.status == "verified" and final.pending_batch is None
    charged = builds.store.get(state.project, state.run)
    assert charged.used["active_seconds"] - before.used.get("active_seconds", 0) <= 2
    assert final.build_generation == charged.generation


def test_a_missing_shard_is_fenced_charged_and_left_unresolved(tmp_path: Path) -> None:
    engine, state, _, runner, builds = approved(tmp_path, count=2)
    runner.deadline = lambda check: 20
    pending = engine.begin_batch(state.project, state.run, state.id, state.generation, uuid4())
    batch = pending.pending_batch
    assert batch is not None
    first, second = batch.shards
    engine.record_shard(
        state.project, state.run, state.id, batch.id, first.check, first.execution,
        pending.scope_digest, work(),
    )  # fmt: skip
    runner.stopped = False
    with pytest.raises(ToolError, match="VERIFICATION_PHYSICAL_WORK_PENDING"):
        engine.combine(state.project, state.run, state.id, batch.id, pending.generation, uuid4())
    runner.stopped = True
    final = engine.combine(
        state.project, state.run, state.id, batch.id, pending.generation, uuid4()
    )
    assert final.report is not None and final.report.status == "unverified"
    assert len(final.receipts) == 1 and second.execution in runner.fenced
    assert 20 <= builds.store.get(state.project, state.run).used["active_seconds"] <= 21


def test_a_batch_is_refused_whole_when_one_shard_or_the_sum_cannot_fit(tmp_path: Path) -> None:
    engine, state, journal, runner, builds = approved(tmp_path, count=2)
    before = builds.store.get(state.project, state.run)
    begin = (state.project, state.run, state.id, state.generation)
    runner.deadline = lambda check: 40
    with pytest.raises(ToolError, match="VERIFICATION_DEADLINE_INSUFFICIENT"):
        engine.begin_batch(*begin, uuid4(), deadline_seconds=30)
    runner.deadline = lambda check: SMALL.work.active_seconds
    with pytest.raises(ToolError, match="BUILD_VERIFICATION_BUDGET_EXHAUSTED"):
        engine.begin_batch(*begin, uuid4())
    assert journal.get(state.project, state.run, state.id) == state
    assert builds.store.get(state.project, state.run) == before


class Lease:
    def __enter__(self) -> "Lease":
        return self

    def __exit__(self, *_: object) -> None:
        return None

    def revoked(self) -> bool:
        return False

    def observe_stopped(self) -> None:
        return None


class ScriptedVM:
    """Stands in for the qualified VM. Results are scripted per checkpoint."""

    environment = ENVIRONMENT
    resources = SMALL.vm

    def __init__(self, root: Path, results: dict[str, list[dict[str, Any]]]) -> None:
        self.root, self.results = root, results
        self.fences = SimpleNamespace(claim=lambda scope, execution: Lease())

    def execute(
        self, scope: Any, execution: Any, tree: Any, job: Any, work: Any, revoked: Any
    ) -> dict[str, Any]:
        result = self.results[scope.checkpoint].pop(0)
        directory = self.root / execution.hex
        directory.mkdir(mode=0o700)
        self._retain(directory / "result.json", result)
        return result

    def fence(self, scope: Any, execution: Any) -> bool:
        return True

    def _retain(self, path: Path, value: dict[str, Any]) -> None:
        path.parent.mkdir(mode=0o700, exist_ok=True)
        path.write_text(json.dumps(value, sort_keys=True), encoding="utf-8")
        path.chmod(0o600)


def exchange(status: int, body: str, stderr: str = "") -> dict[str, Any]:
    return {
        "outcome": "exit",
        "code": 0,
        "truncated": False,
        "stdout": "",
        "stderr": base64.b64encode(stderr.encode()).decode(),
        "probes": [{"status": status, "body": base64.b64encode(body.encode()).decode()}],
    }


def native(tmp_path: Path, baseline: list[Any], candidate: list[Any], absent: bool = False) -> Any:
    root = tmp_path / "runtime"
    root.mkdir(mode=0o700)
    root = root.resolve()
    keys = tmp_path / "native-keys"
    keys.mkdir(mode=0o700)
    key = HostReceiptKey(keys)
    engine, state, _, _, builds = approved(tmp_path)
    run = builds.store.get(state.project, state.run)
    names = {"baseline": "src/main.py" if absent else "server.py", "candidate": "server.py"}
    trees = {
        side: Checkpoint.from_files({name: File(side.encode())}) for side, name in names.items()
    }
    changed = run.model_copy(
        update={
            "grant": run.grant.model_copy(update={"baseline": trees["baseline"].fingerprint}),
            "checkpoint": trees["candidate"].fingerprint,
        }
    )
    ports = SimpleNamespace(
        store=SimpleNamespace(get=lambda *_: changed),
        checkpoints=lambda _: SimpleNamespace(
            open=lambda checkpoint, _: next(
                item for item in trees.values() if item.fingerprint == checkpoint
            )
        ),
    )
    vm = ScriptedVM(
        root,
        {trees["baseline"].fingerprint: baseline, trees["candidate"].fingerprint: candidate},
    )
    runner = NativeVerification(ports, vm, key)  # type: ignore[arg-type]
    obligation = state.obligations[0].model_copy(update={"id": "api"})
    check = NativeCheck(
        id="api",
        obligation="api",
        kind="http",
        job=GuestJob(
            recipe="python_script", target="server.py", probes=(GuestProbe(port=8087, path="/"),)
        ),
        expected_responses=(ExpectedResponse(status=200, body="new"),),
    ).compile(obligation)
    scope = state.scope.model_copy(
        update={
            "checkpoint": changed.checkpoint,
            "input_manifest": changed.checkpoint,
        }
    )
    return runner, scope, check


def test_native_receipt_signs_how_the_baseline_behaved(tmp_path: Path) -> None:
    good, bad = exchange(200, "new"), exchange(200, "old")
    runner, scope, check = native(tmp_path, [bad, bad], [good, good])
    receipt = runner.execute(scope, check, uuid4(), work())
    assert (receipt.outcome, receipt.classification) == ("satisfied", "fail_to_pass")
    assert receipt.version == "build-execution.v2"
    authenticate = ReceiptVerifier({runner.key.key_id: runner.key.public_key}).authenticate
    assert authenticate(receipt)
    assert not authenticate(receipt.model_copy(update={"classification": "stable_pass"}))
    assert runner.deadline(check) == 4 * 75


@pytest.mark.parametrize(("body", "outcome"), [("new", "satisfied"), ("wrong", "violated")])
def test_a_target_that_is_new_in_the_candidate_can_be_judged(
    tmp_path: Path, body: str, outcome: str
) -> None:
    runner, scope, check = native(tmp_path, [], [exchange(200, body)] * 2, absent=True)
    receipt = runner.execute(scope, check, uuid4(), work())
    assert (receipt.outcome, receipt.classification) == (outcome, "new_target")


def test_an_inconclusive_baseline_is_not_a_new_target(tmp_path: Path) -> None:
    lost = {**exchange(200, "new"), "outcome": "timeout"}
    runner, scope, check = native(tmp_path, [lost, lost], [exchange(200, "new")] * 2)
    receipt = runner.execute(scope, check, uuid4(), work())
    assert (receipt.outcome, receipt.classification) == ("unresolved", "unresolved_or_conflicting")


def test_failure_excerpt_shows_expected_and_actual_and_withholds_secrets(tmp_path: Path) -> None:
    failed = exchange(500, "old", stderr="\x1b[31mTraceback\x1b[0m\nValueError: boom\n")
    runner, scope, check = native(tmp_path, [exchange(200, "new")] * 2, [failed, failed])
    receipt = runner.execute(scope, check, uuid4(), work())
    assert receipt.classification == "regression"
    found = runner.failure_excerpt(check, receipt)
    assert found["expected"] == [{"status": 200, "body": {"text": "new"}}]
    assert found["actual"] == [{"status": 500, "body": {"text": "old"}}]
    assert found["stderr"] == {"text": "Traceback\nValueError: boom\n"}
    assert excerpt("token ghp_" + "a1B2c3D4" * 5, 100) == {"withheld": "SENSITIVE_CONTENT"}
    assert excerpt("x" * 50 + "end", 3) == {"text": "end", "omitted_bytes": 50}
    capture = runner.vm.root / receipt.id.hex
    assert not capture.exists()
    changed = receipt.model_copy(update={"observations": "0" * 64})
    with pytest.raises(ToolError, match="VERIFICATION_CAPTURE_INTEGRITY_FAILED"):
        runner.failure_excerpt(check, changed)


def test_policy_checks_compile_only_for_the_registered_environment(tmp_path: Path) -> None:
    runner, _, _ = native(tmp_path, [], [])
    item, obligation = POLICY.checks[0], POLICY.obligations()[0]
    check = runner.policy_check(item, obligation, ENVIRONMENT)
    assert check is not None and check.evidence_kind == "supervised_execution"
    assert runner.policy_check(item, obligation, "e" * 64) is None
    with pytest.raises(ValueError, match="exit status"):
        PolicyCheck(
            kind="tests",
            recipe=GuestJob(
                recipe="python_script", target="a.py", probes=(GuestProbe(port=8087, path="/"),)
            ),
        )
