from pathlib import Path
from time import monotonic
from typing import Any
from uuid import UUID, uuid4

import pytest

from buildlens.application.build_obligations import compile_obligations
from buildlens.application.build_verification import RetainedReceipt, VerificationEngine
from buildlens.application.tools import ToolError, Work
from buildlens.domain.build_verification import (
    CheckSpec,
    EvidenceBasis,
    ExecutionReceipt,
    VerificationScope,
)
from buildlens.domain.build_verification_session import VerificationSession
from buildlens.infrastructure.build_receipts import HostReceiptKey, ReceiptVerifier
from tests.unit.test_build_runs import setup_service


class Journal:
    def __init__(self, builds) -> None:  # type: ignore[no-untyped-def]
        self.builds = builds
        self.states: dict[UUID, VerificationSession] = {}
        self.events: list[tuple[UUID, str, VerificationSession]] = []
        self.captured: list[ExecutionReceipt] = []
        self.elapsed: dict[UUID, int | None] = {}

    def create(self, state: VerificationSession) -> VerificationSession:
        self.states[state.id] = state
        return state

    def get(self, project: UUID, run: UUID, session: UUID) -> VerificationSession:
        state = self.states[session]
        assert state.project == project and state.run == run
        return state

    def compare_swap(
        self,
        before: VerificationSession,
        after: VerificationSession,
        request: UUID,
        command: str,
    ) -> VerificationSession:
        current = self.builds.get(after.project, after.run)
        if (
            self.states[before.id] != before
            or current.generation != after.build_generation
            or current.checkpoint != after.scope.checkpoint
            or current.status != "ready_for_verification"
        ):
            raise ToolError("VERIFICATION_BUILD_CHANGED", "conflict")
        self.states[before.id] = after
        self.events.append((request, command, after))
        return after

    def replay(
        self,
        project: UUID,
        run: UUID,
        request: UUID,
        command: str,
    ) -> VerificationSession | None:
        for identifier, expected, state in reversed(self.events):
            if identifier != request or state.project != project or state.run != run:
                continue
            if command != expected:
                raise ToolError("VERIFICATION_IDEMPOTENCY_CONFLICT", "conflict")
            if state.status == "running":
                raise ToolError("VERIFICATION_PENDING_REQUIRES_RECOVERY", "conflict")
            return state
        return None

    def pending_operation(
        self, project: UUID, run: UUID, request: UUID, command: str
    ) -> VerificationSession | None:
        for identifier, expected, state in reversed(self.events):
            if identifier == request:
                if expected != command:
                    raise ToolError("VERIFICATION_IDEMPOTENCY_CONFLICT", "conflict")
                return state
        return None

    def record_return(
        self,
        state: VerificationSession,
        receipt: ExecutionReceipt,
        elapsed_ms: int | None = None,
    ) -> None:
        assert state.scope == receipt.scope
        if receipt not in self.captured:
            self.captured.append(receipt)
            self.elapsed[receipt.id] = elapsed_ms

    def receipts(self, project: UUID, run: UUID, session: UUID) -> tuple[RetainedReceipt, ...]:
        return tuple(RetainedReceipt(item, self.elapsed[item.id]) for item in self.captured)

    def swap_with_build(  # type: ignore[no-untyped-def]
        self, before, after, build_before, build_after, request, action, command, publish=None
    ) -> VerificationSession:
        self.builds.compare_swap(build_before, build_after, request, action, command)
        state = self.compare_swap(before, after, request, command)
        if publish is not None:
            publish(None, state)
        return state


class Runner:
    def __init__(self, key: HostReceiptKey) -> None:
        self.key = key
        self.calls = 0
        self.stopped = True
        self.fail = False
        self.before_return = lambda: None
        self.fenced: set[UUID] = set()
        self.outcomes: dict[str, tuple[str, str]] = {}

    def admit(self, scope: VerificationScope, check: CheckSpec) -> bool:
        return scope.environment == "b" * 64 and check.recipe == "a" * 64

    def execute(
        self, scope: VerificationScope, check: CheckSpec, execution: UUID, work: Work
    ) -> ExecutionReceipt:
        if execution in self.fenced:
            raise ToolError("EXECUTION_FENCED", "cancelled")
        work.remaining()
        self.calls += 1
        if self.fail:
            raise ToolError("SCRIPTED_RUNNER_INTERRUPTION", "timeout")
        self.before_return()
        outcome, classification = self.outcomes.get(check.id, ("satisfied", "fail_to_pass"))
        return self.key.issue(
            scope,
            check,
            outcome,  # type: ignore[arg-type]
            "completed",
            "c" * 64,
            EvidenceBasis(
                observation_source="host",
                assertion_source="host_oracle",
                oracle=check.oracle,
                candidate_controls_oracle=False,
                boundary="protocol",
            ),
            classification,  # type: ignore[arg-type]
        )

    def fence(self, scope: VerificationScope, execution: UUID) -> bool:
        self.fenced.add(execution)
        return self.stopped


def prepare_engine(tmp_path: Path):  # type: ignore[no-untyped-def]
    builds, initial, store, _ = setup_service(tmp_path)
    approved = builds.approve(
        initial.grant.project,
        initial.grant.run,
        initial.generation,
        uuid4(),
        initial.grant.fingerprint,
    )
    ready = approved.changed(status="ready_for_verification")
    store.compare_swap(approved, ready, uuid4(), "fixture_implemented", "fixture")
    keys = tmp_path / "keys"
    keys.mkdir(mode=0o700)
    key = HostReceiptKey(keys)
    journal = Journal(store)
    runner = Runner(key)
    verifier = ReceiptVerifier({key.key_id: key.public_key})
    engine = VerificationEngine(builds, journal, runner, verifier.authenticate, lambda _: True)
    obligation = compile_obligations(store.revision, ready.grant.strategy)[0]
    check = CheckSpec(
        id="fixture-check",
        obligation=obligation,
        recipe="a" * 64,
        oracle="c" * 64,
        selectors="d" * 64,
        assertion="Scripted native oracle result",
        evidence_kind="independent_probe",
    )
    state = engine.prepare(ready.grant.project, ready.grant.run, uuid4(), "b" * 64, (check,))
    state = engine.approve(
        state.project, state.run, state.id, state.generation, uuid4(), state.approval_digest
    )
    return engine, state, journal, runner, builds


def test_verification_lifecycle_authenticates_results_and_preserves_implementation_axis(
    tmp_path: Path,
) -> None:
    engine, state, journal, runner, builds = prepare_engine(tmp_path)
    request = uuid4()
    observed = engine.advance(
        state.project, state.run, state.id, state.generation, request, Work(monotonic() + 10)
    )
    assert len(observed.receipts) == 1
    assert runner.calls == 1
    assert builds.store.get(state.project, state.run).used["verification_jobs"] == 1
    assert (
        engine.advance(
            state.project, state.run, state.id, state.generation, request, Work(monotonic() + 10)
        )
        == observed
    )
    assert runner.calls == 1
    closed = engine.advance(
        state.project, state.run, state.id, observed.generation, uuid4(), Work(monotonic() + 10)
    )
    assert closed.report is not None and closed.report.status == "verified"
    assert builds.store.get(state.project, state.run).status == "ready_for_verification"


def test_interrupted_check_retains_charges_and_requires_observed_physical_cleanup(
    tmp_path: Path,
) -> None:
    engine, state, journal, runner, builds = prepare_engine(tmp_path)
    runner.fail, runner.stopped = True, False
    request = uuid4()
    with pytest.raises(ToolError, match="SCRIPTED_RUNNER_INTERRUPTION"):
        engine.advance(
            state.project, state.run, state.id, state.generation, request, Work(monotonic() + 10)
        )
    pending = journal.get(state.project, state.run, state.id)
    assert pending.status == "running" and pending.report is None
    assert builds.store.get(state.project, state.run).used["verification_jobs"] == 1
    with pytest.raises(ToolError, match="PENDING_REQUIRES_RECOVERY"):
        engine.advance(
            state.project, state.run, state.id, state.generation, request, Work(monotonic() + 10)
        )
    with pytest.raises(ToolError, match="PHYSICAL_WORK_PENDING"):
        engine.recover(
            state.project, state.run, state.id, pending.generation, uuid4(), pending.fingerprint
        )
    runner.stopped = True
    recovered = engine.recover(
        state.project, state.run, state.id, pending.generation, uuid4(), pending.fingerprint
    )
    assert recovered.status == "cancelled"
    assert builds.store.get(state.project, state.run).used["verification_jobs"] == 1
    with pytest.raises(ToolError, match="VERIFICATION_NOT_READY"):
        engine.advance(
            state.project,
            state.run,
            state.id,
            recovered.generation,
            uuid4(),
            Work(monotonic() + 10),
        )


def test_late_physical_return_is_retained_without_publishing_after_cancellation(
    tmp_path: Path,
) -> None:
    engine, state, journal, runner, builds = prepare_engine(tmp_path)

    def cancel() -> None:
        current = builds.store.get(state.project, state.run)
        builds.cancel(state.project, state.run, current.generation, uuid4())

    runner.before_return = cancel
    with pytest.raises(ToolError, match="BUILD_GENERATION_CHANGED"):
        engine.advance(
            state.project, state.run, state.id, state.generation, uuid4(), Work(monotonic() + 10)
        )
    assert len(journal.captured) == 1
    assert journal.get(state.project, state.run, state.id).report is None


def test_recovery_reopens_proven_completion_without_dispatching_again(tmp_path: Path) -> None:
    engine, state, journal, runner, builds = prepare_engine(tmp_path)
    execute = runner.execute
    returned = []

    def lose_acknowledgement(scope: Any, check: Any, execution: Any, work: Any) -> Any:
        returned.append(execute(scope, check, execution, work))
        raise ToolError("SCRIPTED_LOST_ACK", "timeout")

    runner.execute = lose_acknowledgement
    runner.reconcile = lambda scope, check, execution: returned[0]
    request = uuid4()
    with pytest.raises(ToolError, match="SCRIPTED_LOST_ACK"):
        engine.advance(
            state.project, state.run, state.id, state.generation, request, Work(monotonic() + 10)
        )
    pending = journal.get(state.project, state.run, state.id)
    recovered = engine.recover(
        state.project, state.run, state.id, pending.generation, uuid4(), pending.fingerprint
    )
    assert recovered.status == "approved" and recovered.receipts == (returned[0],)
    final = engine.advance(
        state.project, state.run, state.id, recovered.generation, uuid4(), Work(monotonic() + 10)
    )
    assert final.report.status == "verified" and runner.calls == 1


def test_recovery_requires_trusted_proof_of_non_execution_before_re_admission(
    tmp_path: Path,
) -> None:
    engine, state, journal, runner, builds = prepare_engine(tmp_path)
    runner.fail = True
    runner.proven_non_execution = lambda scope, execution: True
    with pytest.raises(ToolError, match="SCRIPTED_RUNNER_INTERRUPTION"):
        engine.advance(
            state.project, state.run, state.id, state.generation, uuid4(), Work(monotonic() + 10)
        )
    pending = journal.get(state.project, state.run, state.id)
    recovered = engine.recover(
        state.project, state.run, state.id, pending.generation, uuid4(), pending.fingerprint
    )
    assert recovered.status == "approved" and recovered.receipts == ()
    assert builds.store.get(state.project, state.run).used["verification_jobs"] == 1
