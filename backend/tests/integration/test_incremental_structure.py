"""Incremental structure: identities, reuse and coverage survive gaps, upgrades and limits."""

from __future__ import annotations

import sys
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from alembic.config import Config
from sqlalchemy import Engine, event, text

from alembic import command
from buildlens.application.structural import StructuralAnalysisService
from buildlens.domain.structural import StructuralAnalysis
from buildlens.infrastructure.structural.worker import SupervisedArtifactAnalyzer
from tests.semantic_support import CatalogStack, write

pytestmark = pytest.mark.integration

FILES = {
    "app/model.py": (
        "class Item:\n"
        "    @property\n    def size(self):\n        return self._size\n\n"
        "    @size.setter\n    def size(self, value):\n        self._size = value\n\n"
        "    def grow(self):\n        def step():\n            return 1\n        return step()\n"
    ),
    "app/service.py": "from .model import Item\n\n\ndef load(key):\n    return Item()\n",
    "web/api.ts": "export function get(path: string) { return fetch(path); }\n",
}


def _identities(run: StructuralAnalysis) -> dict[tuple[str, int], UUID | None]:
    return {
        (item.locator, symbol.ordinal): symbol.stable_identity_id
        for item in run.artifact_analyses
        for symbol in item.symbols
    }


def _counting(engine: Engine, action: Callable[[], Any]) -> tuple[Any, int]:
    statements: list[str] = []

    def observe(*args: Any) -> None:
        # At most one per table: large inserts refresh the planner statistics.
        if not args[2].startswith("ANALYZE"):
            statements.append(args[2])

    event.listen(engine, "before_cursor_execute", observe)
    try:
        return action(), len(statements)
    finally:
        event.remove(engine, "before_cursor_execute", observe)


def _limited(stack: CatalogStack, **limits: Any) -> StructuralAnalysisService:
    return StructuralAnalysisService(stack.structure_store, SupervisedArtifactAnalyzer(), **limits)


def _active(stack: CatalogStack, snapshot_id: UUID) -> StructuralAnalysis | None:
    return stack.structural.latest_analysis(stack.project.id, snapshot_id)


def test_identities_and_reuse_survive_an_unanalysed_snapshot(
    pg_engine: Engine, tmp_path: Path
) -> None:
    write(tmp_path, FILES)
    stack = CatalogStack(pg_engine, tmp_path)
    first = stack.structural.analyse(stack.project.id, stack.snapshots.create(stack.project.id).id)
    stack.snapshots.create(stack.project.id)  # observed, never analysed
    third = stack.structural.analyse(stack.project.id, stack.snapshots.create(stack.project.id).id)
    assert _identities(third) == _identities(first)
    assert {item.execution_mode for item in third.artifact_analyses} == {"reused"}


def test_identities_survive_a_python_patch_upgrade(
    pg_engine: Engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write(tmp_path, FILES)
    stack = CatalogStack(pg_engine, tmp_path)
    first = stack.structural.analyse(stack.project.id, stack.snapshots.create(stack.project.id).id)
    monkeypatch.setattr(sys, "version", "3.99.1 " + sys.version.split(" ", 1)[1])
    snapshot = stack.snapshots.create(stack.project.id)
    second = stack.structural.analyse(stack.project.id, snapshot.id)
    modes = {item.locator: item.execution_mode for item in second.artifact_analyses}
    # Python must be parsed again; TypeScript depends only on its own declaration contract (M4).
    assert modes == {"app/model.py": "parsed", "app/service.py": "parsed", "web/api.ts": "reused"}
    # Includes the property/setter pair, whose name alone is ambiguous.
    assert _identities(second) == _identities(first)
    assert not second.superseded
    active = _active(stack, snapshot.id)
    assert active is not None and active.id == second.id


def test_ambiguous_names_keep_identity_when_only_other_code_changes(
    pg_engine: Engine, tmp_path: Path
) -> None:
    write(tmp_path, FILES)
    stack = CatalogStack(pg_engine, tmp_path)
    first = stack.structural.analyse(stack.project.id, stack.snapshots.create(stack.project.id).id)
    write(tmp_path, {"app/model.py": "import os\n\n\n" + FILES["app/model.py"] + "\nX = 1\n"})
    second = stack.structural.analyse(stack.project.id, stack.snapshots.create(stack.project.id).id)
    assert _identities(second) == _identities(first)
    # An edited ambiguous declaration is not guessed: it becomes a new identity.
    write(tmp_path, {"app/model.py": FILES["app/model.py"].replace("self._size\n", "0\n", 1)})
    third = stack.structural.analyse(stack.project.id, stack.snapshots.create(stack.project.id).id)
    before, after = _identities(first), _identities(third)
    changed = {key for key in before if before[key] != after[key]}
    assert changed == {("app/model.py", 1)}


def test_quarantined_evidence_is_never_a_baseline(pg_engine: Engine, tmp_path: Path) -> None:
    write(tmp_path, FILES)
    stack = CatalogStack(pg_engine, tmp_path)
    first = stack.structural.analyse(stack.project.id, stack.snapshots.create(stack.project.id).id)
    with stack.factory.begin() as session:
        session.execute(text("UPDATE structural_analyses SET quarantined = true"))
        session.execute(text("UPDATE project_versions SET active_analysis_id = NULL"))
    second = stack.structural.analyse(stack.project.id, stack.snapshots.create(stack.project.id).id)
    assert not set(_identities(first).values()) & set(_identities(second).values())
    assert {item.execution_mode for item in second.artifact_analyses} == {"parsed"}


def test_an_exhausted_deadline_still_reuses_everything(pg_engine: Engine, tmp_path: Path) -> None:
    write(tmp_path, FILES)
    stack = CatalogStack(pg_engine, tmp_path)
    first = stack.structural.analyse(stack.project.id, stack.snapshots.create(stack.project.id).id)
    snapshot = stack.snapshots.create(stack.project.id)
    second = _limited(stack, overall_timeout_seconds=1e-9).analyse(stack.project.id, snapshot.id)
    assert second.outcome == "complete"
    assert _identities(second) == _identities(first)
    assert second.coverage is not None and second.coverage["skipped_by_limit"] == 0


def test_a_limit_never_replaces_better_evidence_and_reruns_converge(
    pg_engine: Engine, tmp_path: Path
) -> None:
    write(tmp_path, FILES)
    stack = CatalogStack(pg_engine, tmp_path)
    first = stack.structural.analyse(stack.project.id, stack.snapshots.create(stack.project.id).id)
    write(
        tmp_path,
        {name: body + ("\n# edit\n" if name.endswith("py") else "") for name, body in FILES.items()}
        | {"app/aaa_new.py": "def fresh():\n    pass\n"},
    )
    snapshot = stack.snapshots.create(stack.project.id)
    # Room for the reused file and one more: a changed file goes before a new one.
    limited = _limited(stack, max_artifacts=2)
    second = limited.analyse(stack.project.id, snapshot.id)
    outcomes = {item.locator: item.outcome for item in second.artifact_analyses}
    assert outcomes == {
        "app/aaa_new.py": "skipped",
        "app/model.py": "parsed",
        "app/service.py": "skipped",
        "web/api.ts": "parsed",
    }
    coverage = second.coverage or {}
    assert (coverage["skipped_by_limit"], coverage["lost_to_limit"]) == (2, 1)
    assert coverage["activation"] == "withheld_limit_loss"
    assert _active(stack, snapshot.id) is None

    # The withheld run is still evidence: the next run continues from it.
    third = stack.structural.analyse(stack.project.id, snapshot.id)
    modes = {item.locator: item.execution_mode for item in third.artifact_analyses}
    assert modes["app/model.py"] == "reused" and modes["app/service.py"] == "parsed"
    active = _active(stack, snapshot.id)
    assert active is not None and active.id == third.id
    old = _identities(first)
    assert {key: value for key, value in _identities(third).items() if key in old} == old


def test_coverage_loss_can_be_accepted_explicitly(pg_engine: Engine, tmp_path: Path) -> None:
    write(tmp_path, FILES)
    stack = CatalogStack(pg_engine, tmp_path)
    stack.structural.analyse(stack.project.id, stack.snapshots.create(stack.project.id).id)
    write(tmp_path, {"app/model.py": "class Item:\n    pass\n", "app/service.py": "x = 1\n"})
    snapshot = stack.snapshots.create(stack.project.id)
    run = _limited(stack, max_artifacts=2).analyse(
        stack.project.id, snapshot.id, accept_coverage_loss=True
    )
    assert (run.coverage or {})["activation"] == "accepted_limit_loss"
    active = _active(stack, snapshot.id)
    assert active is not None and active.id == run.id


def test_statement_count_does_not_grow_with_symbols(pg_engine: Engine, tmp_path: Path) -> None:
    def body(count: int) -> str:
        return "".join(
            f"class C{index}:\n    def m(self):\n        return m{index}()\n\n"
            for index in range(count)
        )

    counts = []
    for size in (2, 200):
        root = tmp_path / str(size)
        write(root, {f"m{index}.py": body(size) for index in range(4)})
        stack = CatalogStack(pg_engine, root, name=f"size {size}")
        for _ in range(2):
            snapshot = stack.snapshots.create(stack.project.id)
            _, statements = _counting(
                pg_engine,
                lambda stack=stack, snapshot=snapshot: stack.structural.analyse(  # type: ignore[misc]
                    stack.project.id, snapshot.id
                ),
            )
            counts.append(statements)
    assert counts[2] <= counts[0] + 4 and counts[3] <= counts[1] + 4
    assert max(counts) < 60


def test_returned_aggregate_equals_the_stored_one(pg_engine: Engine, tmp_path: Path) -> None:
    write(tmp_path, FILES | {"broken.ts": "export function ok() {}\nconst = ;\n"})
    stack = CatalogStack(pg_engine, tmp_path)
    for _ in range(2):
        snapshot = stack.snapshots.create(stack.project.id)
        run = stack.structural.analyse(stack.project.id, snapshot.id)
        # Bytes read are an operation statistic, not evidence; they are not stored per artifact.
        comparable = replace(
            run,
            summary_data=run.summary,
            artifact_analyses=tuple(
                replace(
                    item,
                    bytes_consumed=0,
                    extractions=tuple(sorted(item.extractions, key=lambda x: x.extractor)),
                )
                for item in run.artifact_analyses
            ),
        )
        assert comparable == stack.structure_store.aggregate(stack.project.id, snapshot.id, run.id)


def test_downgrade_keeps_a_recorded_coverage_loss(pg_engine: Engine, tmp_path: Path) -> None:
    write(tmp_path, FILES)
    stack = CatalogStack(pg_engine, tmp_path)
    stack.structural.analyse(stack.project.id, stack.snapshots.create(stack.project.id).id)
    root = Path(__file__).resolve().parents[2]
    config = Config(str(root / "alembic.ini"))
    config.set_main_option("script_location", str(root / "alembic"))
    command.downgrade(config, "0050_flow_references")
    command.upgrade(config, "head")
    with stack.factory() as session:
        assert session.scalar(text("SELECT count(*) FROM structural_analyses")) == 1
    write(tmp_path, {"app/model.py": "x = 1\n", "app/service.py": "x = 1\n"})
    snapshot = stack.snapshots.create(stack.project.id)
    _limited(stack, max_artifacts=2).analyse(stack.project.id, snapshot.id)
    with pytest.raises(Exception, match="Refusing to discard retained evidence"):
        command.downgrade(config, "0050_flow_references")
