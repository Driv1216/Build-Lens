"""Findings, project policy, exceptions, history and publication text (Stage 37, 4-5).

Evaluation order is fixed: system restrictions, then mandatory project rules, then evidence and
coverage requirements, then severity. Every matched rule and every withholding reason is
emitted. Independent findings remain actionable when unrelated coverage is incomplete, but a
partial review never yields clearance. A scoped exception applies only under its recorded
policy revision and never overrides disclosure or safety constraints.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from datetime import datetime
from uuid import UUID, uuid4

from pydantic import ValidationError

from buildlens.application.reviews_detectors import adjudicate
from buildlens.domain.architecture_rules import glob_expression
from buildlens.domain.reviews import (
    RULES,
    SEVERITY_ORDER,
    Coverage,
    Disposition,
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


def carry_history(
    review: UUID,
    current: list[Finding],
    previous_run: ReviewRun | None,
    previous: Sequence[Finding],
    evaluated: Mapping[str, str],
    analyzed: set[str],
    removed_paths: set[str],
) -> tuple[list[Finding], list[HistoryEntry]]:
    """Carry open, recurring, resolved and unassessed states across one review series.

    Resolution needs a comparable successful recheck (the rule was evaluated and the anchor
    analyzed on both sides) or supported removal of the offending condition. Missing evidence
    leaves an issue unassessed. History follows the series, so it survives a rebase."""
    entries: list[HistoryEntry] = []
    prior = {item.cause_fingerprint: item for item in previous}
    updated: list[Finding] = []
    for item in current:
        before = prior.get(item.cause_fingerprint)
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
                reason="SEEN_IN_PREVIOUS_REVIEW" if before else "FIRST_OBSERVED",
            )
        )
    seen = {item.cause_fingerprint for item in current}
    for item in previous:
        if item.cause_fingerprint in seen or item.history == "resolved":
            continue
        anchor = item.after or item.before
        path = anchor.path if anchor else None
        if path is not None and path in removed_paths:
            state, reason = "resolved", "OFFENDING_CONDITION_REMOVED"
        elif evaluated.get(item.rule) == "evaluated" and path is not None and path in analyzed:
            state, reason = "resolved", "COMPARABLE_RECHECK_PASSED"
        else:
            state, reason = "unassessed", "EVIDENCE_MISSING"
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
) -> Recommendation:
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
    withheld.extend(_coverage_gaps(rules, coverage))

    # 4. Severity.
    threshold = SEVERITY_ORDER[rules.severity_threshold]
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
    elif withheld:
        outcome = "incomplete"
    elif advisory:
        outcome = "comment"
    else:
        outcome = "no_blocking_findings"
    cleared = not blocking and not withheld and coverage.complete
    if not coverage.complete and "COVERAGE_PARTIAL_REVIEW" not in withheld:
        withheld.append("COVERAGE_PARTIAL_REVIEW")
    return Recommendation(
        outcome=outcome,
        clearance="cleared" if cleared else "withheld",
        policy=policy.id if policy else None,
        policy_revision=policy.revision if policy else None,
        policy_digest=policy.digest if policy else None,
        matched_rules=tuple(sorted(matched)),
        withheld=tuple(dict.fromkeys(withheld)),
        decisions=tuple(decisions),
    )


def preview(
    body: ReviewPolicyBody,
    examples: Sequence[tuple[ReviewRun, list[Finding]]],
    active: ReviewPolicy | None,
    exceptions: Sequence[ReviewException],
    at: datetime,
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
