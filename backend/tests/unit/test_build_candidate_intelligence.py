from pathlib import Path
from time import monotonic
from uuid import UUID

import pytest

from buildlens.application.build_intelligence import CandidateIntelligence
from buildlens.application.tools import ToolError, Work
from buildlens.domain.build_intelligence import CandidateFacts
from buildlens.domain.build_workspace import Checkpoint, File
from buildlens.infrastructure.build_candidate_parser import (
    SupervisedCandidateAnalyzer,
    declarations,
)
from buildlens.infrastructure.build_checkpoints import GitCheckpoints
from buildlens.infrastructure.structural.supervisor import SupervisedSourceReader
from tests.unit.test_build_runs import MemoryBuilds, setup_service


class Facts:
    def __init__(self, builds: MemoryBuilds) -> None:
        self.builds = builds
        self.rows: dict[tuple[UUID, UUID, str, str, str], CandidateFacts] = {}

    def get(
        self, project: UUID, run: UUID, contract: str, path: str, blob: str
    ) -> CandidateFacts | None:
        return self.rows.get((project, run, contract, path, blob))

    def retain(self, project: UUID, run: UUID, checkpoint: str, facts: CandidateFacts) -> None:
        if self.builds.get(project, run).checkpoint != checkpoint:
            raise ToolError("BUILD_CHECKPOINT_CHANGED", "conflict")
        self.rows[(project, run, facts.contract, facts.path, facts.blob)] = facts


@pytest.mark.parametrize(
    "path,raw,name",
    [
        (
            "example.py",
            b"# unicode: \xc3\xa9\n@decorator\ndef calculate(x):\n    return x + 1\n",
            "calculate",
        ),
        (
            "example.ts",
            "const accent = 'é';\nexport function calculate(x: number) { return x+1; }\n".encode(),
            "calculate",
        ),
        ("example.py", b"\xef\xbb\xbfdef calculate():\r\n    return 1\r\n", "calculate"),
    ],
)
def test_symbol_offsets_anchor_original_bytes_and_facts_are_deterministic(
    path: str,
    raw: bytes,
    name: str,
) -> None:
    one = CandidateFacts.model_validate(declarations(path, raw))
    assert one == CandidateFacts.model_validate(declarations(path, raw))
    assert one.status == "observed"
    symbol = next(item for item in one.symbols if item.name == name)
    assert b"calculate" in raw[symbol.start : symbol.end]
    assert raw[symbol.start : symbol.end].rstrip().endswith((b"return x + 1", b"}", b"return 1"))


def test_supervised_lazy_refresh_is_content_addressed_and_invalidation_is_bounded(
    tmp_path: Path,
) -> None:
    builds, state, store, _ = setup_service(tmp_path)
    tree = Checkpoint.from_files(
        {
            "src/main.py": File(b"def source():\n    return 1\n"),
            "src/consumer.py": File(
                b"from main import source\n\ndef consume():\n    return source()\n"
            ),
            "src/other.py": File(b"def other():\n    return 2\n"),
        }
    )
    work = Work(monotonic() + 20)
    builds.checkpoints(state.grant.run).retain(tree, work)
    current = state.changed(checkpoint=tree.fingerprint)
    store.compare_swap(state, current, state.grant.run, "fixture", "fixture")
    facts = Facts(store)
    worker = SupervisedSourceReader(max_rss_bytes=1024**3)
    try:
        analyzer = SupervisedCandidateAnalyzer(worker)
        intelligence = CandidateIntelligence(builds, facts, analyzer)
        project, run = state.grant.project, state.grant.run
        first = intelligence.inspect(
            project, run, tree.fingerprint, ("src/main.py", "src/consumer.py"), work
        )
        assert intelligence.resolve(
            project,
            run,
            tree.fingerprint,
            "src/main.py",
            tree.files["src/main.py"].fingerprint,
            "source",
            work,
        )
        assert (
            intelligence.inspect(project, run, tree.fingerprint, ("src/main.py",), work)
            == first[:1]
        )
        assert len(facts.rows) == 2
        affected = intelligence.invalidate(project, run, tree.fingerprint, ("src/main.py",), work)
        assert affected["affected"] == ["src/consumer.py", "src/main.py"]
        assert affected["coverage"] == "partial" and affected["unrefreshed_count"] == 1
        bounded = intelligence.invalidate(
            project, run, tree.fingerprint, ("src/main.py",), work, max_files=1
        )
        assert bounded["files_inspected"] == 1 and bounded["next"]
        assert bounded["material_impact_resolved"] is False
        with pytest.raises(ToolError, match="BUILD_CHECKPOINT_CHANGED"):
            intelligence.inspect(project, run, "f" * 64, ("src/main.py",), work)
    finally:
        worker.close()


def test_current_reads_and_search_do_not_reopen_all_source_blobs(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    builds, state, store, baseline = setup_service(tmp_path)

    def forbidden(*args: object, **kwargs: object) -> None:
        raise AssertionError("A small candidate query hydrated the complete checkpoint")

    monkeypatch.setattr(GitCheckpoints, "open", forbidden)
    from buildlens.application.build_queries import CandidateQueries

    query = CandidateQueries(builds)
    work = Work(monotonic() + 10)
    assert (
        query.read(state.grant.project, state.grant.run, state.checkpoint, "src/main.py", work)
        == baseline.files["src/main.py"]
    )
    assert query.search(state.grant.project, state.grant.run, state.checkpoint, "x", work)[
        "matches"
    ]


def test_reanalysis_uses_both_inventories_and_keeps_deleted_bindings_historical(
    tmp_path: Path,
) -> None:
    builds, state, store, _ = setup_service(tmp_path)
    work = Work(monotonic() + 30)
    baseline = Checkpoint.from_files(
        {
            "src/dep.py": File(b"def source():\n    return 1\n"),
            "src/consumer.py": File(
                b"from dep import source\ndef consume():\n    return source()\n"
            ),
            "pyproject.toml": File(b'[project]\nname="old"\n'),
        }
    )
    candidate = Checkpoint.from_files(
        {
            "src/renamed.py": baseline.files["src/dep.py"],
            "src/consumer.py": baseline.files["src/consumer.py"],
            "pyproject.toml": File(b'[project]\nname="new"\n'),
        }
    )
    builds.checkpoints(state.grant.run).retain(baseline, work)
    builds.checkpoints(state.grant.run).retain(candidate, work)
    current = state.changed(
        checkpoint=candidate.fingerprint,
        grant=state.grant.model_copy(update={"baseline": baseline.fingerprint}),
    )
    store.compare_swap(state, current, state.grant.run, "fixture", "fixture")
    worker = SupervisedSourceReader(max_rss_bytes=1024**3)
    try:
        analyzer = SupervisedCandidateAnalyzer(worker)
        incremental = CandidateIntelligence(builds, Facts(store), analyzer)
        args = (
            state.grant.project,
            state.grant.run,
            candidate.fingerprint,
            ("src/consumer.py",),
            work,
        )
        result = incremental.reanalyze(*args)
        clean = CandidateIntelligence(builds, Facts(store), analyzer).reanalyze(*args)
        assert (
            result["facts"] == clean["facts"]
            and result["dependency_digest"] == clean["dependency_digest"]
        )
        assert result["renames"] == [{"from": "src/dep.py", "to": "src/renamed.py"}]
        from typing import Any, cast

        affected = cast(list[str], result["affected"])
        assert result["config_changed"] and "src/consumer.py" in affected
        assert result["baseline_bindings"] == "historical"
        assert result["relations"] == []  # deleted target cannot remain current
        assert result["authoritative_snapshot_publication"] is False
        rebound = Checkpoint.from_files(
            {
                **candidate.files,
                "src/consumer.py": File(
                    b"from renamed import source as fresh\ndef consume():\n    return fresh()\n"
                ),
            }
        )
        builds.checkpoints(state.grant.run).retain(rebound, work)
        next_state = current.changed(checkpoint=rebound.fingerprint)
        store.compare_swap(current, next_state, state.grant.run, "rebind", "rebind")
        refreshed = incremental.reanalyze(
            state.grant.project, state.grant.run, rebound.fingerprint, ("src/consumer.py",), work
        )
        relations = cast(list[dict[str, Any]], refreshed["relations"])
        assert len(relations) == 1 and relations[0]["target"] == "src/renamed.py"
        assert relations[0]["alias"] == "fresh"
        assert relations[0]["target_blob"] == rebound.files["src/renamed.py"].fingerprint
    finally:
        worker.close()


def test_candidate_regions_reuse_native_producers_and_are_clean_parse_stable() -> None:
    examples = {
        "api.py": (
            b'from fastapi import APIRouter\nrouter=APIRouter()\n@router.get("/ite'
            b'ms")\ndef read(value: str):\n    return {"title": value}\n'
        ),
        "ItemView.tsx": (
            b'import React from "react";\nexport function ItemView({value}: {valu'
            b"e: string}) { return <div>{value.toLowerCase()}</div>; }\n"
        ),
    }
    worker = SupervisedSourceReader(max_rss_bytes=1024**3)
    try:
        analyzer = SupervisedCandidateAnalyzer(worker)
        for path, raw in examples.items():
            first = analyzer.analyze(path, raw, Work(monotonic() + 10))
            clean = analyzer.analyze(path, raw, Work(monotonic() + 10))
            assert first == clean and first.status == "observed"
            assert first.derived["authority"] == "candidate_only"
            semantic = first.derived["semantic"]
            assert isinstance(semantic, list)
            expected = "api_endpoint" if path.endswith(".py") else "component"
            assert any(isinstance(row, dict) and row["role"] == expected for row in semantic)
            flow = first.derived["flow"]
            assert isinstance(flow, dict) and flow["scopes"]
            assert "impact" in first.derived and "architecture" in first.derived
    finally:
        worker.close()
