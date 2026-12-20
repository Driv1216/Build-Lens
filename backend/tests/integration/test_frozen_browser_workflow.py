"""Native Build repair and paired real browser checks; engineering smoke, not scored evaluation."""

import json
import os
from hashlib import sha256
from pathlib import Path
from time import monotonic
from uuid import uuid4

import pytest

from buildlens.application.build_obligations import compile_obligations
from buildlens.application.build_verification import VerificationEngine
from buildlens.application.builds import BuildService
from buildlens.application.tools import Work
from buildlens.domain.build_budget import STANDARD
from buildlens.domain.build_run import BuildGrant, WriteScope
from buildlens.domain.build_workspace import Checkpoint, EditBatch, File, Replace
from buildlens.domain.eligibility import exclusion_reason
from buildlens.domain.planning import Draft, Intent, Obligation, Revision, Strategy, Task
from buildlens.domain.runtime_exploration import (
    BrowserAction,
    BrowserLocator,
    BrowserScenario,
    BrowserTraffic,
    ServiceJob,
)
from buildlens.domain.source import digest
from buildlens.infrastructure.build_checkpoints import GitCheckpoints
from buildlens.infrastructure.build_native_verification import NativeCheck, NativeVerification
from buildlens.infrastructure.build_receipts import HostReceiptKey, ReceiptVerifier
from buildlens.infrastructure.build_runtime import load_runtime
from tests.unit.test_build_runs import MemoryBuilds
from tests.unit.test_build_verification_engine import Journal

pytestmark = pytest.mark.integration


def representative_job() -> ServiceJob:
    def action(
        identity: str,
        kind: str,
        by: str | None = None,
        name: str = "",
        role: str = "button",
        value: str = "",
    ) -> BrowserAction:
        selected: BrowserAction = BrowserAction.model_validate(
            {
                "id": identity,
                "kind": kind,
                "value": value,
                "locator": {"by": by, "name": name, "role": role} if by else None,
            }
        )
        return selected

    empty = sha256(b"").hexdigest()
    body = '{"title":"Frozen scenario item","description":"Frozen scoped value"}'
    traffic = (
        BrowserTraffic(
            path="/api/v1/items/",
            method="GET",
            query="skip=0&limit=100",
            body_digest=empty,
            authenticated=True,
        ),
        BrowserTraffic(
            path="/api/v1/items/", method="OPTIONS", query="skip=0&limit=100", body_digest=empty
        ),
        BrowserTraffic(
            path="/api/v1/items/",
            method="POST",
            body_digest=sha256(body.encode()).hexdigest(),
            request_bytes=4096,
            requests=1,
            authenticated=True,
        ),
        BrowserTraffic(path="/api/v1/items/", method="OPTIONS", body_digest=empty),
    )
    return ServiceJob(
        scenario=BrowserScenario(
            actions=(
                action("login", "fixture_login"),
                action("items", "click", "role", "Items", "link"),
                action("add", "click", "role", "Add Item"),
                action("title", "fill", "label", "Title *", value="Frozen scenario item"),
                action("description", "fill", "label", "Description", value="Frozen scoped value"),
                action("save", "click", "role", "Save"),
                BrowserAction(
                    id="visible",
                    kind="dom",
                    locator=BrowserLocator(by="role", role="cell", index=1, count=4),
                ),
                BrowserAction(
                    id="adjacent",
                    kind="dom",
                    locator=BrowserLocator(by="role", role="cell", index=2, count=4),
                ),
            ),
            traffic=traffic,
        )
    )


@pytest.mark.parametrize("mode", ["visible", "datastore"])
def test_native_private_repair_and_paired_browser_comparison(tmp_path: Path, mode: str) -> None:
    configured = os.environ.get("BUILDLENS_TEST_SERVICE_RUNTIME")
    source = os.environ.get("BUILDLENS_TEST_SERVICE_SOURCE")
    if not configured or not source:
        pytest.skip("Requires the operator-qualified runtime and pinned representative source")
    assert configured is not None and source is not None
    root = Path(source)
    files = {
        p.relative_to(root).as_posix(): File(p.read_bytes(), bool(p.stat().st_mode & 0o111))
        for role in ("backend", "frontend")
        for p in (root / role).rglob("*")
        if p.is_file()
        and not p.is_symlink()
        and not exclusion_reason(p.relative_to(root).as_posix(), False)
    }
    if mode == "visible":
        path = "frontend/src/components/Items/columns.tsx"
        original = files[path].content
        assert original.count(b"{row.original.title}") == 1
        broken = original.replace(b"{row.original.title}", b"{row.original.title.toLowerCase()}")
        old, replacement = "row.original.title.toLowerCase()", "row.original.title"
    else:
        path = "backend/app/main.py"
        original = files[path].content
        old = (
            "\n"
            "from sqlmodel import Session as _FixtureSession, delete as _fixture_delete\n"
            "from app.core.db import engine as _fixture_engine\n"
            "from app.models import Item as _FixtureItem\n"
            "with _FixtureSession(_fixture_engine) as _fixture_session:\n"
            "    _fixture_session.exec(_fixture_delete(_FixtureItem))\n"
            "    _fixture_session.commit()\n"
        )
        broken = original + old.encode()
        replacement = ""
    files[path] = File(broken)
    baseline = Checkpoint.from_files(files)
    plan, revision_id, project, run = (uuid4() for _ in range(4))
    revision = Revision(
        plan_id=plan,
        id=revision_id,
        intent=Intent(
            snapshot_id=uuid4(), objective="Preserve submitted item title and adjacent description"
        ),
        authority={},
        evidence=[],
        analysis=[],
        receipts=[],
        assertions=[],
        checks=[],
        gaps=[],
        completeness="qualified",
        analytical_validity="qualified",
        order={"repair": ["render"]},
        draft=Draft(
            strategies=[
                Strategy(
                    id="repair",
                    title="Repair rendering",
                    rationale="Preserve submitted values",
                    tasks=[
                        Task(id="render", title="Repair title rendering", phase="implementation")
                    ],
                )
            ]
        ),
        obligations=[
            Obligation(
                id="visible",
                origin="derived",
                family="database" if mode == "datastore" else "interface",
                target=path,
                property="Submitted title and adjacent description remain visible",
                setup="Fresh synthetic item",
                assertion="Exact title and description",
                critical=mode == "datastore",
                status="planned",
            )
        ],
    )
    store = MemoryBuilds(revision)
    builds = BuildService(store, lambda selected: GitCheckpoints(tmp_path, selected))
    grant = BuildGrant(
        project=project,
        run=run,
        plan=plan,
        revision=revision_id,
        revision_digest=digest(revision.model_dump(mode="json")),
        strategy="repair",
        baseline=baseline.fingerprint,
        scope=WriteScope(paths=(path,), effects=("replace",)),
        budget=STANDARD,
    )
    state = builds.prepare(grant, baseline, Work(monotonic() + 20))
    state = builds.approve(project, run, state.generation, uuid4(), grant.fingerprint)
    batch = EditBatch(
        checkpoint=state.checkpoint,
        operations=(
            Replace(
                effect="replace",
                path=path,
                expected_blob=files[path].fingerprint,
                start=broken.index(old.encode()),
                old=old,
                text=replacement,
            ),
        ),
    )
    state = builds.edit(
        project, run, state.generation, uuid4(), "render", batch, Work(monotonic() + 20)
    )
    state = builds.complete_task(project, run, state.generation, uuid4(), "render")
    assert (root / path).read_bytes() == original  # Developer/upstream checkout was not edited.
    key_root = tmp_path / "keys"
    key_root.mkdir(mode=0o700)
    key = HostReceiptKey(key_root)
    vm = load_runtime(Path(configured))
    runner = NativeVerification(builds, vm, key)
    job = representative_job()
    expected = {"visible": "Frozen scenario item", "adjacent": "Frozen scoped value"}
    if mode == "datastore":
        job = job.model_copy(
            update={
                "scenario": job.scenario.model_copy(
                    update={"restart": "datastore", "readback_title": "Frozen scenario item"}
                )
            }
        )
        expected["datastore"] = "Frozen scoped value"
    native = NativeCheck(
        id="visible",
        obligation="visible",
        kind="browser_persistence" if mode == "datastore" else "browser",
        job=job,
        expected_stdout=json.dumps(expected),
    )
    check = native.compile(compile_obligations(revision, "repair")[0])
    engine = VerificationEngine(
        builds,
        Journal(store),
        runner,
        ReceiptVerifier({key.key_id: key.public_key}).authenticate,
        lambda _: True,
    )
    session = engine.prepare(project, run, uuid4(), vm.environment, (check,))
    session = engine.approve(
        project, run, session.id, session.generation, uuid4(), session.approval_digest
    )
    execution = uuid4()
    session = engine.advance(
        project, run, session.id, session.generation, execution, Work(monotonic() + 120)
    )
    capture = runner.observation(execution, session.receipts[0])
    assert isinstance(capture, dict)
    assert capture["classification"] == "fail_to_pass"
    assert [(r["label"], r["matched"]) for r in capture["records"]] == [
        ("baseline", False),
        ("candidate", True),
        ("candidate", True),
        ("baseline", False),
    ]
    session = engine.advance(
        project, run, session.id, session.generation, uuid4(), Work(monotonic() + 5)
    )
    assert session.report is not None and session.report.status == "verified"
    (tmp_path / "browser-workflow-result.json").write_text(
        json.dumps(
            {
                "classification": capture["classification"],
                "records": capture["records"],
                "report": session.report.model_dump(mode="json"),
                "execution": str(execution),
                "environment": vm.environment,
                "baseline": baseline.fingerprint,
                "candidate": state.checkpoint,
            },
            sort_keys=True,
        )
    )
