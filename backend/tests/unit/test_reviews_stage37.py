from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

import pytest

from buildlens.application.reviews_detectors import adjudicate
from buildlens.application.reviews_matcher import match
from buildlens.application.reviews_policy import (
    DEFAULT_POLICY,
    carry_history,
    evaluate,
    parse_policy,
)
from buildlens.domain.external import ExternalError
from buildlens.domain.impact_patch import MAX_PATCH_FILES as STAGE16_MAX_FILES
from buildlens.domain.reviews import (
    MAX_PATCH_REVIEW_FILES,
    Anchor,
    Coverage,
    EvidenceLink,
    FileFacts,
    Finding,
    FindingDraft,
    FrozenComparison,
    Premise,
    ReviewPolicy,
    ReviewRun,
    SideRef,
    policy_digest,
    review_digest,
)
from buildlens.infrastructure.reviews_parser import ReviewSourceParser


def _parse_py(path: str, side: str, code: str) -> FileFacts:
    parser = ReviewSourceParser()
    data = code.encode("utf-8")
    return parser.parse(side, path, data, "100644")  # type: ignore[arg-type]


def test_stage16_patch_and_knowledge_contracts_preserved() -> None:
    assert MAX_PATCH_REVIEW_FILES == 8
    assert STAGE16_MAX_FILES == 8


def test_exact_matching_and_duplicate_copy_protection() -> None:
    base_code = (
        "def compute(a: int, b: int) -> int:\n"
        "    total = a + b\n"
        "    return total * 2\n"
    )
    head_code = base_code
    base = {"src/math_a.py": _parse_py("src/math_a.py", "base", base_code)}
    head = {"src/math_b.py": _parse_py("src/math_b.py", "head", head_code)}

    # Unique exact file move pairs declaration as exact_move.
    res_move = match(base, head, mode="exact", renames={"src/math_b.py": "src/math_a.py"})
    assert len(res_move.matches) == 1
    assert res_move.matches[0].kind == "exact_move"
    assert res_move.matches[0].confidence == "exact"

    # Duplicate helper copy on head side MUST NOT pair automatically.
    dup_head = {
        "src/copy_1.py": _parse_py("src/copy_1.py", "head", base_code),
        "src/copy_2.py": _parse_py("src/copy_2.py", "head", base_code),
    }
    res_dup = match(base, dup_head, mode="exact")
    assert not any(m.kind == "exact_subtree_move" for m in res_dup.matches)
    assert not res_dup.head_for_base


def test_calibrated_edited_move_vs_ambiguous_heuristic() -> None:
    base_fn = (
        "from pkg import helper\n"
        "def process_order(order_id: int, amount: int) -> int:\n"
        "    validated = helper(order_id)\n"
        "    if validated < 0:\n"
        "        return 0\n"
        "    total = amount + validated\n"
        "    return total * 2\n"
    )
    head_fn = (
        "from pkg import helper\n"
        "def handle_order(order_id: int, amount: int) -> int:\n"
        "    validated = helper(order_id)\n"
        "    if validated < 0:\n"
        "        return -1\n"
        "    total = amount + validated\n"
        "    return total * 2\n"
    )
    base = {"src/orders.py": _parse_py("src/orders.py", "base", base_fn)}
    head = {"src/billing.py": _parse_py("src/billing.py", "head", head_fn)}

    # Exact baseline does NOT pair a renamed/edited function across files.
    exact = match(base, head, mode="exact")
    assert not exact.head_for_base

    # Calibrated mode pairs it with heuristic confidence (never exact proof).
    cal = match(base, head, mode="calibrated")
    assert len(cal.head_for_base) == 1
    paired = next(m for m in cal.matches if m.kind == "edited_move")
    assert paired.confidence == "heuristic"
    assert paired.stage == "calibrated"
    assert paired.score is not None and paired.score >= 0.80
    assert paired.signals is not None and paired.signals.supporting() >= 2

    # Two identical edited candidates create ambiguity; nothing pairs automatically.
    amb_head = {
        "src/billing_a.py": _parse_py("src/billing_a.py", "head", head_fn),
        "src/billing_b.py": _parse_py("src/billing_b.py", "head", head_fn),
    }
    amb = match(base, amb_head, mode="calibrated")
    assert not amb.head_for_base
    assert any(m.kind == "ambiguous" for m in amb.matches)


def test_adjudication_proof_classes_and_counterevidence() -> None:
    lineage_a = review_digest({"root": "a"})
    lineage_b = review_digest({"root": "b"})

    # Model/remote/memory text cannot carry proof_eligible=True.
    with pytest.raises(ValueError):
        EvidenceLink(
            kind="model_hypothesis",
            reference="hyp-1",
            lineage=lineage_a,
            proof_eligible=True,
        )

    base_draft = FindingDraft(
        rule="api.signature_compatibility",
        family="api",
        logical_anchor="pkg.fn",
        root_anchor="pkg.fn",
        affected_contract="signature",
        failure_condition="removed_param",
        proposed_class="demonstrated",
        introduced="introduced",
        severity="high",
        match_confidence="exact",
        triggering="caller passes removed arg",
        expected="compatible signature",
        observed="missing parameter",
        correction="restore param or update callers",
        verification="run contract tests",
        evidence=(
            EvidenceLink(
                kind="native_witness",
                reference="wit-1",
                lineage=lineage_a,
                proof_eligible=True,
            ),
        ),
    )
    cls, roots, _, diag = adjudicate(base_draft)
    assert cls == "demonstrated" and roots == 1 and diag is None

    # Heuristic edited-move match CANNOT prove a demonstrated blocking defect.
    heur = base_draft.model_copy(update={"match_confidence": "heuristic"})
    cls_h, _, unc_h, _ = adjudicate(heur)
    assert cls_h == "supported_risk"
    assert "EDITED_MOVE_NEVER_SOLE_PROOF" in unc_h

    # Contradicted premise or proof-eligible counterevidence forces conflict.
    conflict = base_draft.model_copy(
        update={
            "premises": (Premise(name="baseline_present", status="contradicted"),),
            "contrary": (
                EvidenceLink(
                    kind="counterevidence",
                    reference="cnt-1",
                    lineage=lineage_b,
                    proof_eligible=True,
                ),
            ),
        }
    )
    cls_c, _, unc_c, _ = adjudicate(conflict)
    assert cls_c == "unresolved_or_conflicting"
    assert "PREMISE_CONTRADICTED:baseline_present" in unc_c

    # Only non-proof text is unsupported and omitted from publication.
    only_model = base_draft.model_copy(
        update={
            "evidence": (
                EvidenceLink(
                    kind="model_hypothesis",
                    reference="m-1",
                    lineage=lineage_a,
                    proof_eligible=False,
                ),
            )
        }
    )
    cls_m, roots_m, _, diag_m = adjudicate(only_model)
    assert cls_m == "unsupported" and roots_m == 0 and diag_m == "ONLY_NON_PROOF_TEXT"


def test_policy_validation_and_history_carry() -> None:
    # Reject unknown rule.
    with pytest.raises(ExternalError) as exc1:
        parse_policy({"enabled_rules": ["bogus.rule"], "reason": "bad"})
    assert exc1.value.code == "REVIEW_POLICY_UNKNOWN_RULE"

    # Reject approval bypass.
    with pytest.raises(ExternalError) as exc2:
        parse_policy(
            {
                "enabled_rules": list(DEFAULT_POLICY.enabled_rules),
                "publication_requires_approval": False,
                "reason": "bypass",
            }
        )
    assert exc2.value.code == "REVIEW_POLICY_APPROVAL_BYPASS"

    # Reject unknown field.
    with pytest.raises(ExternalError) as exc3:
        parse_policy(
            {
                "enabled_rules": list(DEFAULT_POLICY.enabled_rules),
                "extra_flag": True,
                "reason": "unknown",
            }
        )
    assert exc3.value.code == "REVIEW_POLICY_UNKNOWN_FIELD"

    now = datetime.now(UTC)
    project = uuid4()
    review_1 = uuid4()
    review_2 = uuid4()
    f1 = Finding(
        id=uuid4(),
        project=project,
        review=review_1,
        cause_fingerprint="a" * 64,
        root_cause="b" * 64,
        occurrence="c" * 64,
        rule="api.signature_compatibility",
        rule_version=1,
        family="api",
        logical_anchor="pkg.fn",
        affected_contract="signature",
        failure_condition="removed_param",
        after=Anchor(path="src/api.py", line=10),
        triggering="caller passes removed arg",
        expected="compatible signature",
        observed="missing parameter",
        introduced="introduced",
        severity="high",
        evidence_class="demonstrated",
        match_confidence="exact",
        evidence=(
            EvidenceLink(
                kind="native_witness",
                reference="wit-1",
                lineage="d" * 64,
                proof_eligible=True,
            ),
        ),
        independent_roots=1,
        correction="restore param",
        verification="run tests",
        created_at=now,
    )
    # Same cause on second run -> recurring.
    comp = FrozenComparison(
        origin="snapshots",
        origin_digest="0" * 64,
        base=SideRef(authority="snapshot", identifier=str(uuid4()), tree_digest="1" * 64),
        head=SideRef(authority="snapshot", identifier=str(uuid4()), tree_digest="2" * 64),
        manifest="complete",
        metadata_only=False,
        introduction_claims=True,
        producers={"parser": "review-parser.v1"},
        digest="3" * 64,
    )
    cov = Coverage(
        manifest="complete",
        listed_paths=1,
        observed_total=1,
        unknown_paths=False,
        eligible=1,
        analyzed=1,
        semantic_ratio=1.0,
        impact="complete",
        impact_frontier=0,
        execution="observed",
    )
    from buildlens.domain.reviews import ImpactSummary, Recommendation

    prev_run = ReviewRun(
        id=review_1,
        project=project,
        request_id=uuid4(),
        origin="snapshots",
        comparison=comp,
        matcher_mode="exact",
        state="completed",
        coverage=cov,
        impact=ImpactSummary(baseline_exposure=0, current_reachability=0, coverage="complete"),
        recommendation=Recommendation(outcome="request_changes", clearance="withheld"),
        cache_key="5" * 64,
        created_at=now,
    )
    f2 = f1.model_copy(update={"id": uuid4(), "review": review_2})
    carried, entries = carry_history(
        review_2,
        [f2],
        prev_run,
        [f1],
        evaluated={"api.signature_compatibility": "evaluated"},
        analyzed={"src/api.py"},
        removed_paths=set(),
    )
    assert carried[0].history == "recurring"
    assert entries[0].state == "recurring"

    # Evaluate blocks on demonstrated high-severity finding under active default policy.
    pol = ReviewPolicy(
        id=uuid4(),
        project=project,
        revision=1,
        author="terminal",
        auth_channel="terminal",
        effective_at=now,
        body=DEFAULT_POLICY,
        digest=policy_digest(project, 1, "terminal", now, DEFAULT_POLICY),
        state="active",
        created_at=now,
    )
    rec = evaluate(
        carried,
        cov,
        comp,
        {"api.signature_compatibility": "evaluated"},
        pol,
        (),
        now,
    )
    assert rec.outcome == "request_changes"
    assert rec.decisions[0].disposition == "blocking"
