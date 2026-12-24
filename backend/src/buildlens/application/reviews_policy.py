"""Findings, project policy, exceptions, history and publication text (Stage 37, 4-5;
``review-policy-eval.v2``).

Evaluation order is fixed: system restrictions, then mandatory project rules, then evidence and
coverage requirements, then severity. Every matched rule and every withholding reason is
emitted. Independent findings remain actionable when unrelated coverage is incomplete, but a
partial review never yields clearance. A scoped exception applies only under its recorded
policy revision and never overrides disclosure or safety constraints.

Two limits apply to every outcome. In ``advisory`` mode nothing blocks: a finding that the policy
would block is listed in ``would_block`` and clearance is withheld. And clearance means only that
the static rules found nothing in a complete analysis; it says nothing about runtime behavior.

History is carried by cause. An open item is resolved only by evidence that the candidate no
longer has the condition. When the baseline moved on, a rule that compares two versions cannot
give that evidence, so the item stays ``unassessed`` until it is seen again or settled.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from datetime import datetime
from uuid import UUID, uuid4

from pydantic import ValidationError

from buildlens.application.reviews_detectors import adjudicate
from buildlens.domain.architecture_rules import glob_expression
from buildlens.domain.reviews import (
    CAUSE_V1,
    CAUSE_VERSION,
    POLICY_EVALUATION_VERSION,
    RULES,
    SEVERITY_ORDER,
    Coverage,
    Disposition,
    Enforcement,
    Finding,
    FindingDecision,
    FindingDraft,
    FrozenComparison,
    HistoryEntry,
    HistoryState,
    InlineCoordinate,
    Outcome,
    PathRow,
    Recommendation,
    ReviewException,
    ReviewPolicy,
    ReviewPolicyBody,
    ReviewRun,
    cause_fingerprint,
    occurrence_fingerprint,
    review_error,
    root_cause_fingerprint,
)
from buildlens.domain.tools import Json

DEFAULT_POLICY: ReviewPolicyBody = ReviewPolicyBody(
    enabled_rules=tuple(sorted(item for item in RULES if item != "model.hypothesis")),
    reason="BuildLens proposed default (no project policy is active).",
)
CLEARANCE_LIMITS = ("STATIC_RULES_ONLY", "PRECISION_NOT_MEASURED")
EVALUATION_VERSION = POLICY_EVALUATION_VERSION
# Decided on the candidate alone. Every other rule compares it with the baseline.
_HEAD_CHECKED = frozenset({"api.removed_declaration", "api.signature_compatibility"})
_STRENGTH = {
    "unsupported": 0,
    "supported_risk": 1,
    "unresolved_or_conflicting": 2,
    "demonstrated": 3,
}


def parse_policy(raw: Json) -> ReviewPolicyBody:
    """Strict ``review-policy.v1`` validation with a stable rejection code."""
    try:
        body: ReviewPolicyBody = ReviewPolicyBody.model_validate(raw)
        if any(RULES[ident].version != value for ident, value in body.mandatory_rules.items()):
            raise review_error("invalid", "REVIEW_POLICY_RULE_VERSION_MISMATCH")
        return body
    except ValidationError as error:
        for item in error.errors():
            message = str(item.get("msg", ""))
            for token in message.replace(",", " ").split():
                if token.startswith("REVIEW_POLICY_"):
                    raise review_error("invalid", token) from None
            location = [str(part) for part in item.get("loc", ())]
            if "publication_requires_approval" in location:
                raise review_error("invalid", "REVIEW_POLICY_APPROVAL_BYPASS") from None
            if item.get("type") == "extra_forbidden":
                raise review_error("invalid", "REVIEW_POLICY_UNKNOWN_FIELD") from None
            if "enabled_rules" in location or "mandatory_rules" in location:
                raise review_error("invalid", "REVIEW_POLICY_UNKNOWN_RULE") from None
        raise review_error("invalid", "REVIEW_POLICY_INVALID") from None


def in_scope(body: ReviewPolicyBody, path: str | None) -> bool:
    if not path:
        return True
    return any(glob_expression(item).match(path) for item in body.scope)


# ------------------------------------------------------------------ findings


def build_findings(
    project: UUID, review: UUID, drafts: Sequence[FindingDraft], at: datetime
) -> list[Finding]:
    """Adjudicate each draft and collapse duplicates of the same cause in this review. Root
    causes group symptoms by structural anchor, never by similar text."""
    by_cause: dict[str, Finding] = {}
    order: list[str] = []
    for draft in drafts:
        spec = RULES[draft.rule]
        evidence_class, roots, uncertainty, diagnostic = adjudicate(draft)
        cause = cause_fingerprint(
            draft.family,
            project,
            draft.logical_anchor,
            draft.affected_contract,
            draft.failure_condition,
        )
        anchor = draft.after or draft.before
        finding = Finding(
            id=uuid4(),
            project=project,
            review=review,
            cause_fingerprint=cause,
            root_cause=root_cause_fingerprint(project, draft.root_anchor),
            occurrence=occurrence_fingerprint(cause, review, anchor),
            rule=draft.rule,
            rule_version=spec.version,
            family=draft.family,
            logical_anchor=draft.logical_anchor,
            affected_contract=draft.affected_contract,
            failure_condition=draft.failure_condition,
            before=draft.before,
            after=draft.after,
            affected=draft.affected,
            triggering=draft.triggering,
            expected=draft.expected,
            observed=draft.observed,
            introduced=draft.introduced,
            severity=draft.severity,
            evidence_class=evidence_class,
            match_confidence=draft.match_confidence,
            premises=draft.premises,
            counterevidence=draft.contrary,
            evidence=draft.evidence,
            independent_roots=roots,
            uncertainty=uncertainty,
            correction=draft.correction,
            verification=draft.verification,
            witnesses=draft.witnesses,
            diagnostic=diagnostic,
            cause_version=CAUSE_VERSION,
            created_at=at,
        )
        existing = by_cause.get(cause)
        if existing is None:
            by_cause[cause] = finding
            order.append(cause)
            continue
        stronger = (
            finding
            if _STRENGTH[finding.evidence_class] > _STRENGTH[existing.evidence_class]
            else existing
        )
        merged_evidence = {link.lineage: link for link in (*existing.evidence, *finding.evidence)}
        affected = {
            item.model_dump_json(): item for item in (*existing.affected, *finding.affected)
        }
        by_cause[cause] = stronger.model_copy(
            update={
                "id": existing.id,
                "evidence": tuple(merged_evidence.values())[:64],
                "affected": tuple(affected.values())[:32],
                "independent_roots": len(
                    {link.lineage for link in merged_evidence.values() if link.proof_eligible}
                ),
            }
        )
    return [by_cause[cause] for cause in order]


# ------------------------------------------------------------------ history


def _path(item: Finding) -> str | None:
    anchor = item.after or item.before
    return anchor.path if anchor else None


def _earlier(item: Finding, prior: Sequence[Finding]) -> tuple[Finding | None, str]:
    """The same problem in an earlier review. Causes of ``review-cause.v1`` had no module in their
    anchor, so those are recognised by rule, contract and file instead."""
    for other in prior:
        if other.cause_fingerprint == item.cause_fingerprint:
            return other, "SEEN_IN_PREVIOUS_REVIEW"
    paths = {anchor.path for anchor in (item.before, item.after) if anchor is not None}
    for other in prior:
        if (
            other.cause_version == CAUSE_V1
            and item.cause_version != CAUSE_V1
            and other.rule == item.rule
            and other.affected_contract == item.affected_contract
            and _path(other) in paths
        ):
            return other, "SEEN_UNDER_PREVIOUS_CAUSE_VERSION"
    return None, "FIRST_OBSERVED"


def carry_history(
    review: UUID,
    current: list[Finding],
    previous_run: ReviewRun | None,
    previous: Sequence[Finding],
    evaluated: Mapping[str, str],
    analyzed: set[str],
    removed_paths: set[str],
    *,
    recheck: Callable[[Finding], bool | None] | None = None,
    same_baseline: bool = True,
) -> tuple[list[Finding], list[HistoryEntry]]:
    """Carry open, recurring, resolved and unassessed states across one review series.

    ``previous`` holds every item the series still has open: the previous review's findings and
    the older ones it carried. ``recheck`` answers, for rules that read the candidate alone,
    whether the condition still holds there (``None`` when it was not analyzed). Other rules can
    show a resolution only against the baseline they were found with (``same_baseline``).
    History follows the series, so it survives a rebase."""
    entries: list[HistoryEntry] = []
    updated: list[Finding] = []
    seen: set[UUID] = set()
    for item in current:
        before, reason = _earlier(item, previous)
        if before is not None:
            seen.add(before.id)
        state: HistoryState = "recurring" if before is not None else "open"
        updated.append(item.model_copy(update={"history": state}))
        entries.append(
            HistoryEntry(
                review=review,
                cause_fingerprint=item.cause_fingerprint,
                state=state,
                previous_review=previous_run.id if previous_run and before else None,
                previous_finding=before.id if before else None,
                finding=item.id,
                reason=reason,
            )
        )
    recorded = {item.cause_fingerprint for item in current}
    for item in previous:
        if item.id in seen or item.cause_fingerprint in recorded or item.history == "resolved":
            continue
        recorded.add(item.cause_fingerprint)
        path = _path(item)
        holds = recheck(item) if recheck is not None and item.rule in _HEAD_CHECKED else None
        checked = evaluated.get(item.rule) == "evaluated" and path is not None and path in analyzed
        if holds is True:
            state, reason = "recurring", "CONDITION_STILL_PRESENT"
        elif holds is False:
            state, reason = "resolved", "COMPARABLE_RECHECK_PASSED"
        elif item.rule in _HEAD_CHECKED and recheck is not None:
            state, reason = "unassessed", "EVIDENCE_MISSING"
        elif item.after is not None and path in removed_paths:
            state, reason = "resolved", "OFFENDING_CONDITION_REMOVED"
        elif checked and same_baseline:
            state, reason = "resolved", "COMPARABLE_RECHECK_PASSED"
        else:
            state = "unassessed"
            reason = "BASELINE_ADVANCED" if checked else "EVIDENCE_MISSING"
        entries.append(
            HistoryEntry(
                review=review,
                cause_fingerprint=item.cause_fingerprint,
                state=state,
                previous_review=previous_run.id if previous_run else None,
                previous_finding=item.id,
                reason=reason,
            )
        )
    return updated, entries


def still_open(entries: Iterable[HistoryEntry], previous: Iterable[Finding]) -> list[Finding]:
    """Serious items the series still has open although this review did not report them again."""
    items = {item.id: item for item in previous}
    return [
        items[entry.previous_finding]
        for entry in entries
        if entry.finding is None
        and entry.state in {"recurring", "unassessed"}
        and entry.previous_finding in items
        and (
            items[entry.previous_finding].evidence_class == "demonstrated"
            or SEVERITY_ORDER[items[entry.previous_finding].severity] >= SEVERITY_ORDER["high"]
        )
    ]


# ------------------------------------------------------------------ policy evaluation


def _coverage_gaps(body: ReviewPolicyBody, coverage: Coverage) -> list[str]:
    gaps: list[str] = []
    minimum = body.minimum_coverage
    if minimum.manifest == "complete" and (
        coverage.manifest != "complete" or coverage.unknown_paths
    ):
        gaps.append("COVERAGE_BELOW_MINIMUM:manifest")
    if minimum.manifest == "truncated" and coverage.manifest == "metadata_only":
        gaps.append("COVERAGE_BELOW_MINIMUM:manifest")
    if coverage.semantic_ratio < minimum.semantic_ratio:
        gaps.append("COVERAGE_BELOW_MINIMUM:semantic")
    if minimum.impact == "complete" and coverage.impact != "complete":
        gaps.append("COVERAGE_BELOW_MINIMUM:impact")
    if minimum.impact == "partial" and coverage.impact == "none":
        gaps.append("COVERAGE_BELOW_MINIMUM:impact")
    if coverage.caps_reached:
        gaps.append("COVERAGE_CAP_REACHED")
    if coverage.unassessed_paths and minimum.semantic_ratio >= 1:
        gaps.append("COVERAGE_CHANGED_FILES_UNASSESSED")
    return gaps


def _exception_for(
    item: Finding, policy: ReviewPolicy | None, exceptions: Iterable[ReviewException], at: datetime
) -> ReviewException | None:
    if policy is None or not policy.body.exception_rules.allowed or not RULES[item.rule].exceptable:
        return None
    families = policy.body.exception_rules.families
    if families and item.family not in families:
        return None
    for exception in exceptions:
        if (
            exception.active_at(at)
            and exception.cause_fingerprint == item.cause_fingerprint
            and exception.rule == item.rule
            and exception.policy == policy.id
            and exception.policy_revision == policy.revision
        ):
            return exception
    return None


def evaluate(
    findings: Sequence[Finding],
    coverage: Coverage,
    comparison: FrozenComparison,
    evaluated: Mapping[str, str],
    policy: ReviewPolicy | None,
    exceptions: Iterable[ReviewException],
    at: datetime,
    *,
    body: ReviewPolicyBody | None = None,
    paired_evidence: bool = False,
    enforcement: Enforcement = "enforced",
    carried: Sequence[Finding] = (),
    series_open: bool = False,
) -> Recommendation:
    """``carried`` are serious items of earlier reviews in the series that are still open. Callers
    that act on the result pass the configured ``enforcement``; the parameter's default keeps
    recorded verdicts reproducible."""
    rules = body or (policy.body if policy else DEFAULT_POLICY)
    exceptions = list(exceptions)
    withheld: list[str] = []
    matched: set[str] = set()
    decisions: list[FindingDecision] = []
    admissible: list[Finding] = []

    # 1. System restrictions.
    if comparison.metadata_only:
        withheld.append("SYSTEM_METADATA_ONLY_REVIEW")
    if not comparison.introduction_claims:
        withheld.append("SYSTEM_BASELINE_UNAVAILABLE")
    for item in findings:
        anchor = item.after or item.before
        if item.evidence_class == "unsupported":
            decisions.append(
                FindingDecision(
                    finding=item.id, disposition="omitted", reasons=("SYSTEM_UNSUPPORTED_OMITTED",)
                )
            )
        elif item.rule not in rules.enabled_rules:
            decisions.append(
                FindingDecision(
                    finding=item.id, disposition="omitted", reasons=("RULE_NOT_ENABLED",)
                )
            )
        elif not in_scope(rules, anchor.path if anchor else None):
            decisions.append(
                FindingDecision(
                    finding=item.id, disposition="omitted", reasons=("OUT_OF_POLICY_SCOPE",)
                )
            )
        else:
            matched.add(item.rule)
            admissible.append(item)

    # 2. Mandatory project rules.
    for ident in sorted(rules.mandatory_rules):
        status = evaluated.get(ident)
        matched.add(ident)
        if rules.mandatory_rules[ident] != RULES[ident].version:
            withheld.append(f"MANDATORY_RULE_VERSION_STALE:{ident}")
        if status != "evaluated":
            withheld.append(f"MANDATORY_RULE_NOT_EVALUATED:{ident}:{status or 'NOT_RUN'}"[:120])
        if ident in rules.paired_execution_rules and not paired_evidence:
            withheld.append(f"PAIRED_EXECUTION_REQUIRED:{ident}")
        if any(
            item.rule == ident and item.evidence_class == "unresolved_or_conflicting"
            for item in admissible
        ):
            withheld.append(f"MANDATORY_EVIDENCE_CONFLICTING:{ident}")

    # 3. Evidence and coverage requirements.
    for ident in rules.enabled_rules:
        status = evaluated.get(ident) or ""
        if status.startswith("NOT_DETERMINABLE") and ident not in rules.mandatory_rules:
            withheld.append(f"RULE_NOT_DETERMINABLE:{ident}:{status.partition(':')[2]}"[:120])
    withheld.extend(_coverage_gaps(rules, coverage))

    # 4. Severity.
    threshold = SEVERITY_ORDER[rules.severity_threshold]
    would_block: list[UUID] = []
    undecided = False
    for item in admissible:
        reasons: list[str] = []
        disposition: Disposition
        mandatory = item.rule in rules.mandatory_rules
        if item.evidence_class not in rules.allowed_evidence:
            disposition = "advisory"
            reasons.append("EVIDENCE_CLASS_NOT_ENFORCEABLE")
        elif item.introduced == "pre_existing":
            disposition = "existing_debt"
            reasons.append("PRE_EXISTING_WITHOUT_DEMONSTRATED_WORSENING")
        elif item.evidence_class == "demonstrated" and item.introduced == "introduced":
            if item.rule in rules.paired_execution_rules and not any(
                link.kind == "paired_check" and link.proof_eligible for link in item.evidence
            ):
                disposition = "advisory"
                reasons.append("PAIRED_EXECUTION_REQUIRED")
            elif mandatory:
                disposition = "blocking"
                reasons.append("MANDATORY_RULE_VIOLATION")
            elif SEVERITY_ORDER[item.severity] >= threshold:
                disposition = "blocking"
                reasons.append("SEVERITY_AT_OR_ABOVE_THRESHOLD")
            else:
                disposition = "advisory"
                reasons.append("BELOW_SEVERITY_THRESHOLD")
        else:
            disposition = "advisory"
            reasons.append(
                "INTRODUCTION_UNKNOWN"
                if item.introduced == "unknown"
                else "SUPPORTED_RISK_ADVISORY"
                if item.evidence_class == "supported_risk"
                else "COMPETING_EVIDENCE_WITHHELD"
            )
        exception = _exception_for(item, policy, exceptions, at)
        if exception is not None and disposition == "blocking":
            disposition = "excepted"
            reasons.append("SCOPED_EXCEPTION_APPLIED")
        if disposition == "blocking" and enforcement == "advisory":
            disposition = "advisory"
            reasons.append("ADVISORY_MODE_WOULD_BLOCK")
            would_block.append(item.id)
        elif disposition == "advisory" and SEVERITY_ORDER[item.severity] >= SEVERITY_ORDER["high"]:
            undecided = True
        decisions.append(
            FindingDecision(
                finding=item.id,
                disposition=disposition,
                reasons=tuple(reasons),
                exception=exception.id if exception else None,
            )
        )

    blocking = any(item.disposition == "blocking" for item in decisions)
    advisory = any(
        item.disposition in {"advisory", "excepted", "existing_debt"} for item in decisions
    )
    outcome: Outcome
    if blocking:
        outcome = "request_changes"
    elif would_block:
        outcome = "comment"
    elif withheld:
        outcome = "incomplete"
    elif advisory:
        outcome = "comment"
    else:
        outcome = "no_blocking_findings"
    if would_block:
        withheld.append("ADVISORY_MODE_WOULD_BLOCK")
    if undecided:
        withheld.append("UNDECIDED_HIGH_SEVERITY_FINDING")
    if carried or series_open:
        withheld.append("SERIES_ITEMS_STILL_OPEN")
    cleared = not blocking and not withheld and coverage.complete
    if not coverage.complete and "COVERAGE_PARTIAL_REVIEW" not in withheld:
        withheld.append("COVERAGE_PARTIAL_REVIEW")
    if withheld and outcome == "no_blocking_findings":
        outcome = "incomplete"
    return Recommendation(
        outcome=outcome,
        clearance="cleared" if cleared else "withheld",
        policy=policy.id if policy else None,
        policy_revision=policy.revision if policy else None,
        policy_digest=policy.digest if policy else None,
        matched_rules=tuple(sorted(matched)),
        withheld=tuple(dict.fromkeys(withheld)),
        decisions=tuple(decisions),
        enforcement=enforcement,
        would_block=tuple(would_block),
        limits=CLEARANCE_LIMITS,
    )


def preview(
    body: ReviewPolicyBody,
    examples: Sequence[tuple[ReviewRun, list[Finding]]],
    active: ReviewPolicy | None,
    exceptions: Sequence[ReviewException],
    at: datetime,
    enforcement: Enforcement = "enforced",
) -> list[Json]:
    """Dry run on retained reviews. Historical verdicts are never modified."""
    rows: list[Json] = []
    for run, findings in examples:
        current = evaluate(
            findings,
            run.coverage,
            run.comparison,
            run.evaluated,
            active,
            exceptions,
            at,
            paired_evidence=run.paired_evidence,
            series_open="SERIES_ITEMS_STILL_OPEN" in run.recommendation.withheld,
            enforcement=enforcement,
        )
        proposed = evaluate(
            findings,
            run.coverage,
            run.comparison,
            run.evaluated,
            None,
            (),
            at,
            body=body,
            paired_evidence=run.paired_evidence,
            series_open="SERIES_ITEMS_STILL_OPEN" in run.recommendation.withheld,
            enforcement=enforcement,
        )
        before = {item.finding: item.disposition for item in current.decisions}
        changed = [
            str(item.finding)
            for item in proposed.decisions
            if before.get(item.finding) != item.disposition
        ]
        rows.append(
            {
                "review": str(run.id),
                "recorded_outcome": run.recommendation.outcome,
                "current_policy_outcome": current.outcome,
                "proposed_outcome": proposed.outcome,
                "proposed_clearance": proposed.clearance,
                "proposed_would_block": len(proposed.would_block),
                "changed_findings": changed[:64],
                "proposed_withheld": list(proposed.withheld)[:32],
            }
        )
    return rows


# ------------------------------------------------------------------ publication text


def inline_coordinates(
    findings: Sequence[Finding], rows: Mapping[str, PathRow]
) -> list[InlineCoordinate]:
    """Every anchor without a valid diff location becomes a summary reference. Stage 35's
    ``github.create_review`` contract carries no inline comments, so all coordinates are
    rendered as summary references with the reason recorded."""
    result: list[InlineCoordinate] = []
    for item in findings:
        anchor = item.after or item.before
        if anchor is None:
            continue
        row = rows.get(anchor.path)
        reason = (
            "INLINE_COMMENTS_NOT_IN_STAGE35_CONTRACT"
            if row is not None and row.change in {"added", "modified", "renamed"}
            else "ANCHOR_OUTSIDE_DIFF"
        )
        result.append(
            InlineCoordinate(
                finding=item.id,
                path=anchor.path,
                line=anchor.line,
                placement="summary_reference",
                reason=reason,
            )
        )
    return result


def render_body(
    run: ReviewRun,
    policy: ReviewPolicy,
    commit: str,
    findings: Sequence[Finding],
    decisions: Mapping[UUID, FindingDecision],
    limit: int = 60_000,
) -> str:
    coverage = run.coverage
    lines = [
        f"BuildLens semantic review {run.id}",
        f"Commit: {commit} | Policy revision {policy.revision} ({policy.digest[:12]})",
        f"Recommendation: {run.recommendation.outcome} (clearance {run.recommendation.clearance})",
        f"Coverage: manifest {coverage.manifest}"
        + (" (remaining paths unknown)" if coverage.unknown_paths else "")
        + f"; semantic {coverage.analyzed}/{coverage.eligible}; impact {coverage.impact}"
        f" (frontier {coverage.impact_frontier}); execution {coverage.execution}",
    ]
    if run.recommendation.enforcement == "advisory":
        lines.append(
            "Mode: advisory. Review precision has not been measured, so nothing here blocks"
            f" ({len(run.recommendation.would_block)} finding(s) would block under the policy)."
        )
    if run.recommendation.withheld:
        lines.append("Limits: " + ", ".join(run.recommendation.withheld[:12]))
    lines.append("")
    groups: dict[str, list[Finding]] = {"blocking": [], "advisory": [], "existing_debt": []}
    for item in findings:
        decision = decisions.get(item.id)
        if decision is None or decision.disposition not in groups:
            continue
        groups[decision.disposition].append(item)
    titles = {
        "blocking": "Changes requested",
        "advisory": "Advisory",
        "existing_debt": "Existing debt (not introduced by this change)",
    }
    for key, items in groups.items():
        if not items:
            continue
        lines.append(f"## {titles[key]}")
        for index, item in enumerate(items[:50], 1):
            anchor = item.after or item.before
            where = (
                f"{anchor.path}:{anchor.line}"
                if anchor and anchor.line
                else (anchor.path if anchor else "n/a")
            )
            lines.append(
                f"{index}. [{item.severity}/{item.evidence_class}] {item.rule}: {item.observed}"
                f" (ref {where})"
            )
            lines.append(f"   Expected: {item.expected}")
            lines.append(f"   Suggested: {item.correction}")
            lines.append(f"   Verify: {item.verification}")
        lines.append("")
    lines.append(
        "Match scores are ranking heuristics; model text and remote observations are never "
        "proof. Unsupported claims are omitted."
    )
    text = "\n".join(lines)
    return text[:limit]
