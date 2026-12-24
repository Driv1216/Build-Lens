"""Offline Stage 37 evidence tests using locally signed synthetic observations."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest

from buildlens.application.external_actions import Actor
from buildlens.application.reviews_engine import analyze
from buildlens.application.reviews_ports import DecisionNote
from buildlens.application.reviews_service import ReviewService, ReviewSettings
from buildlens.domain.build_verification import (
    CheckSpec,
    EvidenceBasis,
    VerificationObligation,
    VerificationScope,
    specification_digest,
)
from buildlens.domain.build_verification_session import VerificationSession
from buildlens.domain.external import ExternalError
from buildlens.domain.reviews import BuildOrigin
from buildlens.infrastructure.build_checkpoints import CheckpointStoreError
from buildlens.infrastructure.build_receipts import HostReceiptKey, ReceiptVerifier
from buildlens.infrastructure.persistence.build_verification import SqlAlchemyVerifications
from buildlens.infrastructure.persistence.builds import SqlAlchemyBuilds
from buildlens.infrastructure.reviews_evidence import BuildReceipts, checks_from_sessions
from buildlens.infrastructure.reviews_runtime import CheckpointBuilds
from tests.unit.test_reviews_correctness import (
    CALL,
    FN,
    PARSER,
    PROJECT,
    REQUIRED,
    Trees,
    analyze_files,
    verdict,
)


def test_signed_regression_is_distinct_from_an_unpaired_or_conflicting_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    keys = tmp_path / "keys"
    keys.mkdir(mode=0o700)
    key = HostReceiptKey(keys)
    verify = ReceiptVerifier({key.key_id: key.public_key}).authenticate
    obligation = VerificationObligation(
        id="check",
        origin="owner_requirement",
        property_class="behavior",
        property="Preserve output",
    )
    spec = CheckSpec(
        id="test",
        obligation=obligation,
        recipe="a" * 64,
        oracle="b" * 64,
        selectors="c" * 64,
        assertion="Exit zero",
        evidence_kind="controlled_check",
    )
    scope = VerificationScope(
        project=PROJECT,
        run=uuid4(),
        checkpoint="d" * 64,
        input_manifest="e" * 64,
        environment="f" * 64,
        material_impact_resolved=True,
        specification=specification_digest([obligation], [spec]),
    )
    basis = EvidenceBasis(
        observation_source="host",
        assertion_source="host_oracle",
        oracle=spec.oracle,
        candidate_controls_oracle=False,
    )
    fail = key.issue(scope, spec, "violated", "completed", "1" * 64, basis, "regression")
    unpaired = key.issue(scope, spec, "violated", "completed", "2" * 64, basis)
    passed = key.issue(scope, spec, "satisfied", "completed", "3" * 64, basis, "stable_pass")
    session = VerificationSession(
        id=uuid4(),
        project=PROJECT,
        run=scope.run,
        build_generation=1,
        scope=scope,
        obligations=(obligation,),
        checks=(spec,),
        status="complete",
        receipts=(fail,),
    )
    given = analyze_files({}, {"a.py": "pass"}).given
    baseline = "0" * 64
    comp = given.comparison.model_copy(
        update={
            "origin": "build",
            "base": given.comparison.base.model_copy(
                update={"authority": "build_checkpoint", "identifier": baseline}
            ),
            "head": given.comparison.head.model_copy(
                update={"authority": "build_checkpoint", "identifier": scope.checkpoint}
            ),
        }
    )
    origin = BuildOrigin(run=scope.run, checkpoint=scope.checkpoint)
    monkeypatch.setattr(
        SqlAlchemyBuilds,
        "get",
        lambda *_: SimpleNamespace(grant=SimpleNamespace(baseline=baseline)),
    )
    monkeypatch.setattr(SqlAlchemyVerifications, "sessions_for", lambda *_: (session,))
    adapter = BuildReceipts(
        SimpleNamespace(
            session_factory=Mock(),
            settings=SimpleNamespace(build_enabled=True, build_runtime_root=str(tmp_path)),
        )
    )
    checks = adapter.paired_checks(PROJECT, comp, origin)
    result = verdict(analyze(replace(given, comparison=comp, paired=checks)))
    assert [(item.rule, item.evidence_class) for item in result.findings] == [
        ("tests.paired_regression", "demonstrated")
    ]
    assert result.recommendation.would_block and result.coverage.execution == "observed"
    assert not adapter.paired_checks(uuid4(), comp, origin)
    assert not checks_from_sessions([session], "9" * 64, verify)
    assert not checks_from_sessions([session], scope.checkpoint, lambda _: False)
    for rows in ((unpaired,), (fail, passed), (passed, fail)):
        state = session.model_copy(update={"receipts": rows})
        checks = checks_from_sessions([state], scope.checkpoint, verify)
        result = verdict(analyze(replace(given, comparison=comp, paired=checks)))
        assert result.findings[0].evidence_class != "demonstrated"
        assert result.coverage.execution == "partial"
        assert result.recommendation.clearance == "withheld"
        assert not result.recommendation.would_block


def test_review_reopens_pinned_build_baseline_and_never_substitutes_head(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    run = uuid4()
    baseline, head = "a" * 64, "b" * 64
    state = SimpleNamespace(
        grant=SimpleNamespace(baseline=baseline), checkpoint=head, checkpoints=(head,)
    )
    monkeypatch.setattr(SqlAlchemyBuilds, "get", lambda *_: state)
    adapter = CheckpointBuilds(SimpleNamespace(session_factory=Mock()))
    checkpoints = Mock()
    checkpoints.index.return_value = SimpleNamespace(files={})
    monkeypatch.setattr(adapter, "_store", lambda _: checkpoints)
    pair = adapter.sealed(PROJECT, run, head)
    assert [side.identifier for side in pair] == [baseline, head]
    checkpoints.index.side_effect = CheckpointStoreError("missing")
    with pytest.raises(ExternalError, match="REVIEW_BUILD_CHECKPOINT_UNAVAILABLE"):
        adapter.sealed(PROJECT, run, head)
    with pytest.raises(ExternalError, match="REVIEW_BUILD_CHECKPOINT_NOT_RETAINED"):
        adapter.sealed(PROJECT, run, "c" * 64)


def test_decisions_only_add_non_proof_context() -> None:
    given = analyze_files(
        {"app/a.py": FN, "use.py": CALL}, {"app/a.py": REQUIRED, "use.py": CALL}
    ).given
    notes = (
        DecisionNote(reference="memory:1", summary="Keep this API stable", paths=("app/a.py",)),
    )
    item = verdict(analyze(replace(given, notes=notes))).findings[0]
    assert item.evidence_class == "demonstrated"
    assert [link.proof_eligible for link in item.evidence if link.kind == "memory_note"] == [False]


def test_advisory_mode_refuses_approval_of_old_blocking_preview() -> None:
    store, reads = Mock(), AsyncMock()
    store.stored_response.return_value = None
    store.publication.return_value = SimpleNamespace(
        digest="a" * 64, revision=1, state="previewed", event="REQUEST_CHANGES"
    )
    svc = ReviewService(
        store,
        Trees({}, {}),
        PARSER,
        Mock(),
        ReviewSettings(enabled=True, external_enabled=True, publication_enabled=True),
        pull_requests=reads,
    )
    with pytest.raises(ExternalError, match="REVIEW_ADVISORY_MODE_NEVER_BLOCKS"):
        asyncio.run(
            svc.approve_publication(
                PROJECT, Actor("terminal", "f" * 64), uuid4(), uuid4(), "a" * 64, 1
            )
        )
    assert not reads.mock_calls


def test_workspace_collection_pins_baseline_even_outside_rollback_history() -> None:
    from buildlens.application.builds import BuildService

    builds, checkpoints = Mock(), Mock()
    builds.replay.return_value = None
    state = builds.get.return_value
    state.generation = 4
    state.status = "applied"
    state.grant.baseline = "a" * 64
    state.checkpoint = "b" * 64
    state.checkpoints = ("c" * 64,)
    state.fingerprint = "d" * 64
    BuildService(builds, lambda _: checkpoints).collect_workspace(
        PROJECT, uuid4(), 4, uuid4(), state.fingerprint, Mock()
    )
    assert checkpoints.collect.call_args.args[0] == frozenset({"a" * 64, "b" * 64, "c" * 64})
