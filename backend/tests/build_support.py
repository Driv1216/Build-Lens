"""A real approved plan and private Build on PostgreSQL, with a scripted runner."""

from dataclasses import dataclass
from pathlib import Path
from time import monotonic
from uuid import UUID, uuid4

from sqlalchemy import Engine

from buildlens.application.build_obligations import compile_obligations
from buildlens.application.build_verification import VerificationEngine
from buildlens.application.builds import BuildService
from buildlens.application.tools import Work
from buildlens.domain.build_budget import SMALL
from buildlens.domain.build_run import BuildGrant, BuildRun, WriteScope
from buildlens.domain.build_verification import CheckSpec
from buildlens.domain.build_verification_session import VerificationSession
from buildlens.domain.build_workspace import Checkpoint, File
from buildlens.domain.source import digest
from buildlens.infrastructure.build_checkpoints import GitCheckpoints
from buildlens.infrastructure.build_receipts import HostReceiptKey, ReceiptVerifier
from buildlens.infrastructure.persistence.build_verification import SqlAlchemyVerifications
from buildlens.infrastructure.persistence.builds import SqlAlchemyBuilds
from buildlens.infrastructure.persistence.models import (
    EngineeringApprovalRecord,
    EngineeringPlanRecord,
    EngineeringRevisionRecord,
)
from tests.semantic_support import CatalogStack
from tests.unit.test_build_runs import setup_service
from tests.unit.test_build_verification_engine import Runner

SOURCE = {"src/main.py": b"x = 1\n"}
ENVIRONMENT = "b" * 64


def work(seconds: float = 30) -> Work:
    return Work(monotonic() + seconds)


@dataclass
class Stack:
    source: Path
    private: Path
    project: UUID
    grant: BuildGrant
    baseline: Checkpoint
    builds: BuildService
    store: SqlAlchemyBuilds
    journal: SqlAlchemyVerifications
    runner: Runner
    engine: VerificationEngine
    key: HostReceiptKey

    def create(self, run: UUID | None = None) -> BuildRun:
        grant = self.grant.model_copy(update={"run": run or uuid4()})
        state = self.builds.prepare(grant, self.baseline, work())
        return self.builds.approve(
            self.project, grant.run, state.generation, uuid4(), grant.fingerprint
        )

    def ready(self) -> BuildRun:
        """Implemented by fixture. Tests of editing drive the real transitions instead."""
        state = self.create()
        return self.store.compare_swap(
            state, state.changed(status="ready_for_verification"), uuid4(), "fixture", "fixture"
        )

    def checks(self, count: int = 1) -> tuple[CheckSpec, ...]:
        revision = self.store.approved_revision(self.grant)
        obligation = compile_obligations(revision, self.grant.strategy)[0]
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

    def approved(self, build: BuildRun, count: int = 1) -> VerificationSession:
        state = self.engine.prepare(
            self.project, build.grant.run, uuid4(), ENVIRONMENT, self.checks(count)
        )
        return self.engine.approve(
            self.project, state.run, state.id, state.generation, uuid4(), state.approval_digest
        )

    def verified(self, build: BuildRun, count: int = 1) -> VerificationSession:
        state = self.approved(build, count)
        while state.status == "approved":
            state = self.engine.advance(
                self.project, state.run, state.id, state.generation, uuid4(), work()
            )
        return state


def build_stack(
    engine: Engine, tmp_path: Path, files: dict[str, bytes] | None = None, **scope: object
) -> Stack:
    source, private, keys = (tmp_path / name for name in ("source", "private", "keys"))
    for directory in (source, private, keys, tmp_path / "template"):
        directory.mkdir(mode=0o700)
    contents = files or SOURCE
    for name, content in contents.items():
        path = source / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
    catalog = CatalogStack(engine, source)
    snapshot = catalog.snapshots.create(catalog.project.id)
    _, template, memory, _ = setup_service(tmp_path / "template")
    revision = memory.revision.model_copy(
        update={
            "contract": "plan.v1",
            "intent": memory.revision.intent.model_copy(update={"snapshot_id": snapshot.id}),
        }
    )
    payload = revision.model_dump(mode="json")
    identity = {"project_id": catalog.project.id, "plan_id": revision.plan_id}
    with catalog.factory.begin() as session:
        session.add(
            EngineeringPlanRecord(project_id=catalog.project.id, id=revision.plan_id, state={})
        )
        session.flush()
        session.add(
            EngineeringRevisionRecord(
                **identity,
                id=revision.id,
                snapshot_id=snapshot.id,
                payload=payload,
                payload_digest=digest(payload),
            )
        )
        session.flush()
        session.add(
            EngineeringApprovalRecord(
                **identity, revision_id=revision.id, revision_digest=digest(payload)
            )
        )
    baseline = Checkpoint.from_files({name: File(content) for name, content in contents.items()})
    grant = template.grant.model_copy(
        update={
            "project": catalog.project.id,
            "revision_digest": digest(payload),
            "baseline": baseline.fingerprint,
            "scope": WriteScope.model_validate(
                {"directories": ("src",), "effects": ("replace",), **scope}
            ),
            "budget": SMALL,
        }
    )
    store = SqlAlchemyBuilds(catalog.factory)
    builds = BuildService(store, lambda run: GitCheckpoints(private, run))
    journal = SqlAlchemyVerifications(catalog.factory)
    key = HostReceiptKey(keys)
    runner = Runner(key)
    verifier = ReceiptVerifier({key.key_id: key.public_key})
    return Stack(
        source,
        private,
        catalog.project.id,
        grant,
        baseline,
        builds,
        store,
        journal,
        runner,
        VerificationEngine(builds, journal, runner, verifier.authenticate, lambda _: True),
        key,
    )
