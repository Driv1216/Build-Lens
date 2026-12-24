from pathlib import Path
from time import monotonic
from uuid import UUID, uuid4

import pytest

from buildlens.application.build_queries import CandidateQueries
from buildlens.application.builds import BuildService
from buildlens.application.tools import ToolError, Work
from buildlens.domain.build_budget import SMALL, STANDARD, BudgetExtension
from buildlens.domain.build_run import BuildGrant, BuildRun, WriteScope
from buildlens.domain.build_workspace import Checkpoint, EditBatch, File, Replace
from buildlens.domain.planning import Draft, Intent, Prerequisite, Revision, Strategy, Task
from buildlens.domain.source import digest
from buildlens.infrastructure.build_checkpoints import GitCheckpoints


class MemoryBuilds:
    def __init__(self, revision: Revision) -> None:
        self.revision = revision
        self.states: dict[tuple[UUID, UUID], BuildRun] = {}
        self.events: dict[tuple[UUID, str], tuple[str, BuildRun]] = {}

    def approved_revision(self, grant: BuildGrant) -> Revision:
        assert grant.revision_digest == digest(self.revision.model_dump(mode="json"))
        return self.revision

    def create(self, run: BuildRun) -> BuildRun:
        self.states[(run.grant.project, run.grant.run)] = run
        return run

    def get(self, project: UUID, run: UUID) -> BuildRun:
        return self.states[(project, run)]

    def compare_swap(
        self, before: BuildRun, after: BuildRun, request: UUID, action: str, command: str
    ) -> BuildRun:
        key = (before.grant.project, before.grant.run)
        if self.states[key] != before:
            raise ToolError("BUILD_GENERATION_CHANGED", "conflict")
        self.states[key] = after
        self.events[(request, action)] = (command, after)
        return after

    def replay(self, project: UUID, run: UUID, request: UUID, command: str) -> BuildRun | None:
        matches = [
            (key, value)
            for key, value in self.events.items()
            if key[0] == request and value[1].grant.project == project and value[1].grant.run == run
        ]
        if not matches:
            return None
        (_, action), (expected, state) = max(matches, key=lambda item: item[1][1].generation)
        if expected != command:
            raise ToolError("BUILD_IDEMPOTENCY_CONFLICT", "conflict")
        if action == "edit_reserved":
            raise ToolError("BUILD_PENDING_EDIT_REQUIRES_RECOVERY", "conflict")
        if action == "edit_failed":
            raise ToolError("BUILD_PREVIOUS_EDIT_FAILED", "conflict")
        return state

    def latest_request(self, state: BuildRun) -> UUID | None:
        return next((key[0] for key, (_, result) in self.events.items() if result == state), None)


def setup_service(tmp_path: Path) -> tuple[BuildService, BuildRun, MemoryBuilds, Checkpoint]:
    baseline = Checkpoint.from_files({"src/main.py": File(b"x = 1\n")})
    project, run, plan, revision_id = (uuid4() for _ in range(4))
    revision = Revision(
        plan_id=plan,
        id=revision_id,
        intent=Intent(snapshot_id=uuid4(), objective="Change x"),
        authority={},
        evidence=[],
        analysis=[],
        receipts=[],
        draft=Draft(
            strategies=[
                Strategy(
                    id="chosen",
                    title="Change",
                    rationale="Preserve consumers",
                    tasks=[
                        Task(id="source", title="Change source", phase="implementation"),
                        Task(
                            id="consumer",
                            title="Update consumer",
                            phase="implementation",
                            prerequisites=[
                                Prerequisite(task="source", kind="implementation", reason="API")
                            ],
                        ),
                    ],
                )
            ]
        ),
        obligations=[],
        assertions=[],
        order={"chosen": ["source", "consumer"]},
        checks=[],
        gaps=[],
        completeness="qualified",
        analytical_validity="qualified",
    )
    grant = BuildGrant(
        project=project,
        run=run,
        plan=plan,
        revision=revision_id,
        revision_digest=digest(revision.model_dump(mode="json")),
        strategy="chosen",
        baseline=baseline.fingerprint,
        scope=WriteScope(directories=("src",), effects=("replace",)),
        budget=SMALL,
    )
    store = MemoryBuilds(revision)
    service = BuildService(store, lambda selected: GitCheckpoints(tmp_path, selected))
    state = service.prepare(grant, baseline, Work(monotonic() + 10))
    return service, state, store, baseline


def test_plan_to_private_checkpoint_requires_grant_and_task_dependencies(tmp_path: Path) -> None:
    service, state, store, baseline = setup_service(tmp_path)
    project, run = state.grant.project, state.grant.run
    batch = EditBatch(
        checkpoint=baseline.fingerprint,
        operations=(
            Replace(
                effect="replace",
                path="src/main.py",
                expected_blob=baseline.files["src/main.py"].fingerprint,
                start=4,
                old="1",
                text="2",
            ),
        ),
    )
    with pytest.raises(ToolError, match="BUILD_NOT_READY"):
        service.edit(
            project, run, state.generation, uuid4(), "source", batch, Work(monotonic() + 10)
        )
    approved = service.approve(project, run, state.generation, uuid4(), state.grant.fingerprint)
    with pytest.raises(ToolError, match="BUILD_TASK_NOT_READY"):
        service.edit(
            project, run, approved.generation, uuid4(), "consumer", batch, Work(monotonic() + 10)
        )
    request = uuid4()
    edited = service.edit(
        project, run, approved.generation, request, "source", batch, Work(monotonic() + 10)
    )
    assert edited.used["edit_batches"] == 1
    assert edited.status == "ready"
    assert edited.checkpoint != baseline.fingerprint
    assert (
        service.edit(
            project, run, approved.generation, request, "source", batch, Work(monotonic() + 10)
        )
        == edited
    )
    implemented = service.complete_task(project, run, edited.generation, uuid4(), "source")
    assert implemented.tasks[0].status == "implemented"
    assert implemented.status == "ready"
    assert store.get(project, run) == implemented
    rolled_back = service.rollback(
        project, run, implemented.generation, uuid4(), baseline.fingerprint, Work(monotonic() + 10)
    )
    assert rolled_back.checkpoint == baseline.fingerprint
    assert all(task.status == "pending" for task in rolled_back.tasks)
    assert rolled_back.used == implemented.used


def test_interrupted_edit_cannot_publish_over_cancellation(tmp_path: Path) -> None:
    service, state, store, baseline = setup_service(tmp_path)
    project, run = state.grant.project, state.grant.run
    approved = service.approve(project, run, state.generation, uuid4(), state.grant.fingerprint)
    reserved = approved.changed(status="editing", pending_request=uuid4(), used={"edit_batches": 1})
    store.compare_swap(approved, reserved, uuid4(), "edit_reserved", "command")
    cancelled = service.cancel(project, run, reserved.generation, uuid4())
    with pytest.raises(ToolError, match="BUILD_GENERATION_CHANGED"):
        store.compare_swap(reserved, reserved.changed(status="ready"), uuid4(), "edited", "command")
    assert cancelled.used["edit_batches"] == 1
    assert cancelled.status == "cancelled"


def test_search_reads_latest_candidate_and_recovery_keeps_charged_work(tmp_path: Path) -> None:
    service, state, store, baseline = setup_service(tmp_path)
    project, run = state.grant.project, state.grant.run
    approved = service.approve(project, run, state.generation, uuid4(), state.grant.fingerprint)
    reserved = approved.changed(status="editing", pending_request=uuid4(), used={"edit_batches": 1})
    store.compare_swap(approved, reserved, uuid4(), "edit_reserved", "command")
    recovered = service.recover_edit(
        project, run, reserved.generation, uuid4(), reserved.fingerprint
    )
    assert recovered.status == "ready"
    assert recovered.used == {"edit_batches": 1}
    queries = CandidateQueries(service)
    result = queries.search(project, run, baseline.fingerprint, "x = 1", Work(monotonic() + 10))
    assert result["complete"] is True
    assert result["matches"] == [
        {
            "path": "src/main.py",
            "blob": baseline.files["src/main.py"].fingerprint,
            "line": 1,
            "column": 1,
            "snippet": "x = 1",
        }
    ]
    with pytest.raises(ToolError, match="BUILD_CHECKPOINT_CHANGED"):
        queries.search(project, run, "f" * 64, "x", Work(monotonic() + 10))


def test_budget_extension_preserves_progress_and_exact_prior_grant(tmp_path: Path) -> None:
    service, state, store, baseline = setup_service(tmp_path)
    project, run = state.grant.project, state.grant.run
    ready = service.approve(project, run, state.generation, uuid4(), state.grant.fingerprint)
    proposal = BudgetExtension(
        run=run,
        previous_grant=ready.grant.fingerprint,
        generation=ready.generation,
        requested=STANDARD,
        reason="Two affected packages need more repair capacity.",
    )
    extended = service.extend_budget(
        project, run, ready.generation, uuid4(), proposal, proposal.fingerprint, STANDARD
    )
    assert extended.grant.budget == STANDARD
    assert extended.used == ready.used
    assert extended.tasks == ready.tasks
    assert extended.checkpoint == baseline.fingerprint
    with pytest.raises(ToolError, match="AUTHORITY_CHANGED"):
        service.extend_budget(
            project, run, extended.generation, uuid4(), proposal, proposal.fingerprint, STANDARD
        )
