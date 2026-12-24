"""Scripted repair control through real PostgreSQL checkpoints; no model-quality claim."""

import asyncio
import hashlib
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from threading import BoundedSemaphore
from time import monotonic
from typing import Any, cast
from uuid import UUID, uuid4, uuid5

import pytest
from sqlalchemy import text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import sessionmaker

from buildlens.application.agent_runtime import LangGraphRuntime
from buildlens.application.build_agent import AgentInputs, CodingAgent
from buildlens.application.build_intelligence import CandidateIntelligence
from buildlens.application.routing import Routes
from buildlens.application.runtime_native import NativeServices
from buildlens.application.runtime_repair import RepairServices
from buildlens.application.tools import Dispatcher, ToolError, Work
from buildlens.domain.agent_runtime import RepairPolicy, WorkflowSpec
from buildlens.domain.build_budget import STANDARD, BudgetExtension
from buildlens.domain.build_verification import EvidenceBasis
from buildlens.domain.source import digest
from buildlens.infrastructure.build_candidate_parser import SupervisedCandidateAnalyzer
from buildlens.infrastructure.persistence.agent_runtime import WorkflowStore
from buildlens.infrastructure.runtime_checkpoints import setup
from buildlens.infrastructure.structural.supervisor import SupervisedSourceReader
from tests.routing_support import MemoryStore, catalog, loopback, pin, policy
from tests.unit.test_build_agent import Provider, Returns
from tests.unit.test_build_candidate_intelligence import Facts
from tests.unit.test_build_verification_engine import prepare_engine

pytestmark = pytest.mark.integration


@pytest.mark.parametrize("routed", [False, True])
def test_failed_check_repairs_private_candidate_and_reverifies_frozen_oracle(
    pg_engine: Engine, tmp_path: Path, routed: bool
) -> None:
    engine, original, journal, runner, builds = prepare_engine(tmp_path)
    project, run = original.project, original.run
    current = builds.store.get(project, run)
    extension = BudgetExtension(
        run=run,
        previous_grant=current.grant.fingerprint,
        generation=current.generation,
        requested=STANDARD,
        reason="Approve the Standard repair fixture budget",
    )
    builds.extend_budget(
        project, run, current.generation, uuid4(), extension, extension.fingerprint, STANDARD
    )
    original = engine.prepare(project, run, uuid4(), original.scope.environment, original.checks)
    original = engine.approve(
        project, run, original.id, original.generation, uuid4(), original.approval_digest
    )
    with pg_engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO projects(id,name,root_path,updated_at) "
                "VALUES (:id,'repair',:path,:now)"
            ),
            {"id": project, "path": str(tmp_path / "source"), "now": datetime.now(UTC)},
        )
    provider = Provider()
    records = WorkflowStore(sessionmaker(pg_engine))
    baseline = builds.store.get(project, run).checkpoint

    def execute(scope: Any, check: Any, execution: Any, work: Any) -> Any:
        runner.calls += 1
        if runner.calls == 2:
            raise ToolError("SCRIPTED_RUNNER_INTERRUPTION", "timeout")
        raw = builds.checkpoints(run).read(scope.checkpoint, "src/main.py", work).content
        return runner.key.issue(
            scope,
            check,
            "satisfied" if raw.splitlines()[0] == b"x = 2" else "violated",
            "completed",
            digest(["scripted-file-oracle", raw.hex()]),
            EvidenceBasis(
                observation_source="host",
                assertion_source="host_oracle",
                oracle=check.oracle,
                candidate_controls_oracle=False,
                boundary="protocol",
            ),
            "fail_to_pass" if raw.splitlines()[0] == b"x = 2" else "preexisting_failure",
        )

    runner.execute = execute
    interruptions: list[str] = []

    class DyingReturns(Returns):
        """The second provider answer arrives but its receipt is never written."""

        def retain(self, *arguments: Any) -> None:
            super().retain(*arguments)
            if len(self.responses) == 2:
                raise RuntimeError("scripted process death")

    returns = DyingReturns()
    spec = loopback("http://127.0.0.1:19999", key="local/scripted", model="scripted")
    book = catalog(spec)
    routing = MemoryStore(book, policy(book, pin("build_edit", spec.key)))
    routes = Routes(routing, lambda *_: provider) if routed else None

    @contextmanager
    def agents() -> Any:
        worker = SupervisedSourceReader(max_rss_bytes=1024**3)
        try:
            intelligence = CandidateIntelligence(
                builds, Facts(builds.store), SupervisedCandidateAnalyzer(worker)
            )
            dispatcher = Dispatcher([], lambda _: {}, lambda _: None, BoundedSemaphore(1), 65536)
            yield CodingAgent(
                builds,
                AgentInputs(builds, intelligence, dispatcher),
                lambda: provider,
                returns,
                routes=routes,
            )
        finally:
            worker.close()

    native = NativeServices(None, builds, engine, RepairServices(builds, engine, records, agents))
    dsn = pg_engine.url.set(drivername="postgresql").render_as_string(hide_password=False)

    async def journey() -> None:
        await setup(dsn, pg_engine.url.username)
        runtime = LangGraphRuntime(records, native, dsn, dsn)
        workflow = await runtime.create(
            project,
            WorkflowSpec(
                definition="verification_repair",
                native_run=run,
                revision=baseline,
                verification=original.id,
                max_steps=64,
                repair=RepairPolicy(paths=("src/main.py",)),
            ),
            uuid4(),
        )
        assert workflow.version == "runtime.v2"
        previews: list[str] = []
        for _ in range(64):
            decision = None
            if workflow.pending_ref:
                preview = await native.preview(
                    workflow,
                    "Reviewed the exact source file, frozen expected value, "
                    "and adjacent task scope.",
                )
                previews.append(preview["kind"])
                current = builds.store.get(project, run)
                if preview["kind"] == "agent_generate":
                    if current.checkpoint == baseline:
                        index = builds.checkpoints(run).index(baseline, Work(monotonic() + 10))
                        operation = {
                            "effect": "replace_text",
                            "path": "src/main.py",
                            "expected_blob": index.files["src/main.py"].fingerprint,
                            "old": "x = 1",
                            "new": "x = 2",
                        }
                        action = {
                            "kind": "edit_candidate",
                            "task": "source",
                            "batch": {
                                "contract": "build-edit.v2",
                                "checkpoint": baseline,
                                "operations": [operation],
                            },
                        }
                    else:
                        selected = next(t for t in current.tasks if t.status != "implemented")
                        action = (
                            {
                                "kind": "task_no_change",
                                "task": selected.id,
                                "rationale": "The source edit already covers the consumer.",
                                "evidence": ["src/main.py"],
                            }
                            if selected.status == "pending"
                            else {"kind": "task_implemented", "task": selected.id}
                        )
                    if provider.calls == 0:
                        action = {"kind": "malformed"}
                    provider.body = {
                        "rationale": "Scripted action under the reviewed native repair grant",
                        "action": action,
                    }
                approved = records.decide(
                    workflow,
                    uuid4(),
                    workflow.generation,
                    preview["confirmation"],
                    preview["review"],
                )
                decision = approved.id
            try:
                workflow = await runtime.advance(
                    project, workflow.id, workflow.generation, uuid4(), decision
                )
            except Exception as error:
                interruptions.append(str(error))
                workflow = await runtime.inspect(project, workflow.id)
                assert workflow.status == "recovery_required"
                workflow = await runtime.advance(
                    project, workflow.id, workflow.generation, uuid4(), recover=True
                )
            if workflow.status == "complete":
                break
        if workflow.phase != "verified":
            current = builds.store.get(project, run)
            raise AssertionError(
                {
                    "phase": workflow.phase,
                    "checkpoint": current.checkpoint,
                    "previews": previews,
                    "agent_stop": current.agent.stop_reason,
                    "observations": [(o.kind, o.payload) for o in current.agent.observations],
                }
            )
        assert "repair_reopen" in previews and "repair_prepare" in previews
        assert interruptions == ["scripted process death", "SCRIPTED_RUNNER_INTERRUPTION"]
        # The unknown verification attempt was closed and needed a second review and approval.
        assert previews.count("repair_prepare") == previews.count("verification_approve") == 2
        assert provider.calls == 5
        assert len(routing.usages) == (5 if routed else 0)
        current = builds.store.get(project, run)
        candidate = "candidate:" + current.checkpoint
        abandoned = journal.get(project, run, uuid5(original.id, candidate))
        assert abandoned.status == "cancelled" and abandoned.receipts == ()
        repaired = journal.get(project, run, uuid5(original.id, candidate + ":attempt:2"))
        assert journal.get(project, run, original.id).report.status == "failed"
        assert repaired.report.status == "verified" and repaired.checks == original.checks
        assert repaired.scope.material_impact_review is not None
        assert repaired.scope.specification == original.scope.specification
        assert repaired.scope.environment == original.scope.environment
        assert current.grant.baseline == baseline and current.used["model_admissions"] == 5
        assert current.status == "ready_for_verification"
        assert runner.calls == 3

    asyncio.run(journey())


def test_real_vm_failed_candidate_repair_and_frozen_comparison(
    pg_engine: Engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Real guest observations with a scripted provider; no live-model quality claim."""
    import os
    import subprocess
    from pathlib import Path

    from fastapi.testclient import TestClient
    from pydantic import SecretStr

    from buildlens.api.main import create_app
    from buildlens.application.build_verification import VerificationEngine
    from buildlens.application.builds import BuildService
    from buildlens.core.config import Settings
    from buildlens.domain.build_run import BuildGrant
    from buildlens.infrastructure.build_checkpoints import GitCheckpoints
    from buildlens.infrastructure.build_native_verification import NativeVerification
    from buildlens.infrastructure.build_receipts import HostReceiptKey, ReceiptVerifier
    from buildlens.infrastructure.build_runtime import load_runtime, read_private
    from buildlens.infrastructure.persistence.build_intelligence import SqlAlchemyCandidateFacts
    from buildlens.infrastructure.persistence.build_verification import SqlAlchemyVerifications
    from buildlens.infrastructure.persistence.builds import SqlAlchemyBuilds
    from tests.semantic_support import CatalogStack

    installed = os.environ.get("BUILDLENS_TEST_NATIVE_RUNTIME")
    if not installed:
        pytest.skip("Explicit admitted real ARM64 runtime required")
    assert installed is not None
    source, private = tmp_path / "source", tmp_path / "private"
    source.mkdir()
    private.mkdir(mode=0o700)
    raw = b'def calculate():\n    return 1\n\nif __name__ == "__main__":\n    print(calculate())\n'
    (source / "service.py").write_bytes(raw)
    subprocess.run(["/usr/bin/git", "init", "-q", str(source)], check=True)
    stack = CatalogStack(pg_engine, source)
    snapshot = stack.prepared()
    project = stack.project.id
    provider = Provider()
    settings = Settings(
        database_url=pg_engine.url.render_as_string(hide_password=False),
        build_enabled=True,
        build_generation_enabled=True,
        build_operator_token=SecretStr("z" * 48),
        build_workspace_root=str(private),
        build_runtime_root=installed,
    )
    with TestClient(create_app(settings)) as client:
        prefix = f"/api/v1/projects/{project}"
        response = client.post(
            prefix + "/plans",
            json={
                "intent": {
                    "snapshot_id": str(snapshot.id),
                    "objective": "Return two from the public application interface",
                    "locators": ["service.py"],
                }
            },
        )
        assert response.status_code == 200, response.text
        path = prefix + "/plans/" + response.json()["id"]
        assert client.post(path + "/prepare", json={}).status_code == 200
        draft = {
            "recommended": "change",
            "strategies": [
                {
                    "id": "change",
                    "title": "Change value",
                    "rationale": "Requested contract",
                    "tasks": [
                        {"id": "source", "title": "Update calculation", "phase": "implementation"}
                    ],
                }
            ],
        }
        assert client.post(path + "/draft", json=draft).status_code == 200
        published = client.post(path + "/publish", json={}).json()
        headers = {"Authorization": "Bearer " + "z" * 48}
        revision_path = path + "/revisions/" + published["revision"]["id"]
        report = client.post(
            revision_path + "/review", headers=headers, json={"strategy": "change"}
        ).json()
        approved = client.post(
            revision_path + "/approve",
            headers=headers,
            json={"strategy": "change", "decision": {"review": report["review"]}},
        )
        assert approved.status_code == 200
        grant_response = client.post(
            prefix + "/builds/preview",
            headers=headers,
            json={
                "plan": response.json()["id"],
                "revision": published["revision"]["id"],
                "revision_digest": published["digest"],
                "strategy": "change",
                "scope": {"paths": ["service.py"], "effects": ["replace"]},
                "budget": STANDARD.model_dump(mode="json"),
            },
        )
        assert grant_response.status_code == 200, grant_response.text
        grant = grant_response.json()
        prepared = client.post(prefix + "/builds", headers=headers, json=grant)
        assert prepared.status_code == 200, prepared.text
        state = prepared.json()
        run = state["grant"]["run"]
        base = prefix + "/builds/" + run
        state = client.post(
            base + "/approve",
            headers=headers,
            json={
                "generation": state["generation"],
                "request": str(uuid4()),
                "confirmation": BuildGrant.model_validate(grant).fingerprint,
            },
        ).json()
        state = client.post(
            base + "/edit",
            headers=headers,
            json={
                "generation": state["generation"],
                "request": str(uuid4()),
                "task": "source",
                "batch": {
                    "checkpoint": state["checkpoint"],
                    "operations": [
                        {
                            "effect": "replace",
                            "path": "service.py",
                            "expected_blob": hashlib.sha256(raw).hexdigest(),
                            "start": raw.index(b"return 1") + 7,
                            "old": "1",
                            "text": "0",
                        }
                    ],
                },
            },
        ).json()
        state = client.post(
            base + "/complete-task",
            headers=headers,
            json={"generation": state["generation"], "request": str(uuid4()), "task": "source"},
        ).json()
        assert state["status"] == "ready_for_verification"
        obligation = client.get(base + "/obligations", headers=headers).json()["obligations"][0][
            "id"
        ]
        result = client.post(
            base + "/verification/prepare",
            headers=headers,
            json={
                "checks": [
                    {
                        "id": "exact-public-result",
                        "obligation": obligation,
                        "kind": "stdout",
                        "application_interface": True,
                        "job": {
                            "recipe": "python_script",
                            "target": "service.py",
                            "stdin": "request\n",
                            "seconds": 15,
                        },
                        "expected_stdout": "2\n",
                    }
                ],
                "reviewed_changed_paths": ["service.py"],
                "material_impact_resolved": True,
                "impact_review": (
                    "Review covers the one public entry point and exact changed path; "
                    "external consumers are absent in this fixture."
                ),
            },
        )
        assert result.status_code == 200, result.text
        frozen = result.json()["state"]
        run_uuid = UUID(run)
        builds = BuildService(
            SqlAlchemyBuilds(client.app.state.session_factory),
            lambda id: GitCheckpoints(private, id),
        )
        vm = load_runtime(Path(installed))
        key = HostReceiptKey(Path(installed) / "keys")
        authenticate = ReceiptVerifier({key.key_id: key.public_key}).authenticate
        engine = VerificationEngine(
            builds,
            SqlAlchemyVerifications(client.app.state.session_factory),
            NativeVerification(builds, vm, key),
            authenticate,
            lambda _: True,
        )
        records = WorkflowStore(client.app.state.session_factory)

        @contextmanager
        def agents() -> Iterator[CodingAgent]:
            worker = SupervisedSourceReader(max_rss_bytes=1024**3)
            try:
                intelligence = CandidateIntelligence(
                    builds,
                    SqlAlchemyCandidateFacts(client.app.state.session_factory),
                    SupervisedCandidateAnalyzer(worker),
                )
                dispatcher = Dispatcher(
                    [], lambda _: {}, lambda _: None, BoundedSemaphore(1), 65536
                )
                yield CodingAgent(
                    builds,
                    AgentInputs(builds, intelligence, dispatcher),
                    lambda: provider,
                    Returns(),
                )
            finally:
                worker.close()

        native = NativeServices(
            None, builds, engine, RepairServices(builds, engine, records, agents)
        )
        dsn = pg_engine.url.set(drivername="postgresql").render_as_string(hide_password=False)

        async def journey() -> None:
            await setup(dsn, pg_engine.url.username)
            runtime = LangGraphRuntime(records, native, dsn, dsn)
            initial = builds.store.get(project, run_uuid)
            workflow = await runtime.create(
                project,
                WorkflowSpec(
                    definition="verification_repair",
                    native_run=run_uuid,
                    revision=initial.checkpoint,
                    verification=UUID(frozen["id"]),
                    max_steps=64,
                    repair=RepairPolicy(paths=("service.py",)),
                ),
                uuid4(),
            )
            for _ in range(64):
                decision = None
                if workflow.pending_ref:
                    preview = await native.preview(
                        workflow,
                        "Review covers the exact changed public entry point, "
                        "immutable expected result, and original grant.",
                    )
                    current = builds.store.get(project, run_uuid)
                    if preview["kind"] == "agent_generate":
                        if current.checkpoint == initial.checkpoint:
                            file = builds.checkpoints(run_uuid).read(
                                current.checkpoint, "service.py", Work(monotonic() + 10)
                            )
                            action = {
                                "kind": "edit_candidate",
                                "task": "source",
                                "batch": {
                                    "contract": "build-edit.v2",
                                    "checkpoint": current.checkpoint,
                                    "operations": [
                                        {
                                            "effect": "replace_text",
                                            "path": "service.py",
                                            "expected_blob": file.fingerprint,
                                            "old": "return 0",
                                            "new": "return 2",
                                        }
                                    ],
                                },
                            }
                        else:
                            action = {"kind": "task_implemented", "task": "source"}
                        provider.body = {
                            "rationale": (
                                "Scripted candidate fix; independently frozen oracle remains native"
                            ),
                            "action": action,
                        }
                    decision = records.decide(
                        workflow,
                        uuid4(),
                        workflow.generation,
                        preview["confirmation"],
                        preview["review"],
                    ).id
                workflow = await runtime.advance(
                    project, workflow.id, workflow.generation, uuid4(), decision
                )
                if workflow.status == "complete":
                    break
            assert workflow.phase == "verified"
            current = builds.store.get(project, run_uuid)
            verified = engine.store.get(
                project, run_uuid, uuid5(UUID(frozen["id"]), "candidate:" + current.checkpoint)
            )
            assert verified.report is not None and verified.report.status == "verified"
            assert verified.checks == engine.store.get(project, run_uuid, UUID(frozen["id"])).checks
            assert (source / "service.py").read_bytes() == raw
            assert provider.calls == 2
            for receipt in verified.receipts:
                indexed = cast(
                    dict[str, Any],
                    read_private(vm.root / "receipt-index" / receipt.id.hex, "native.json"),
                )
                observed = cast(
                    dict[str, Any],
                    read_private(vm.root / UUID(indexed["execution"]).hex, "verification.json"),
                )
                assert [r["label"] for r in observed["records"]] == [
                    "baseline",
                    "candidate",
                    "candidate",
                    "baseline",
                ]
                assert observed["classification"] == "fail_to_pass"

        asyncio.run(journey())
