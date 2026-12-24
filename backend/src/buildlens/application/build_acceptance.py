"""What an owner must see and answer before a verified candidate reaches the checkout.

Every session on the same checkpoint counts. An authenticated failure in another session, or in
an abandoned one, blocks application until the owner explains that exact receipt. Passing a new
session therefore cannot quietly replace a failing one.
"""

from collections.abc import Iterable, Mapping
from typing import Any
from uuid import UUID

from buildlens.application.build_verification import VerificationEngine
from buildlens.application.tools import ToolError, screen_output
from buildlens.domain.build_verification_session import VerificationSession

MINIMUM_EXPLANATION = 20


def acceptance(
    verification: VerificationEngine,
    selected: VerificationSession,
    sessions: Iterable[VerificationSession],
    explanations: Mapping[UUID, str],
    accept_partial: bool,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """The evidence an acceptance covers, and what still stops it."""
    report = verification.report(selected)
    if (
        selected.status != "complete"
        or report != selected.report
        or report.status not in {"verified", "partially_verified"}
    ):
        raise ToolError("APPLICATION_EVIDENCE_NOT_VERIFIED", "denied")
    screen_output(list(explanations.values()))
    blockers: list[dict[str, Any]] = []
    if report.status == "partially_verified" and not accept_partial:
        blockers.append({"code": "PARTIALLY_VERIFIED_REQUIRES_ACCEPTANCE"})
    related = [item for item in sessions if item.scope.checkpoint == selected.scope.checkpoint]
    contradictions = []
    for session in related:
        checks = {item.fingerprint: item.obligation.id for item in session.checks}
        for receipt in session.receipts:
            if receipt.outcome != "violated" or receipt.scope != session.scope:
                continue
            if not verification.authenticate(receipt):
                raise ToolError("VERIFICATION_RECEIPT_INTEGRITY_FAILED", "integrity_failed")
            text = explanations.get(receipt.id, "").strip()
            entry = {
                "session": str(session.id),
                "receipt": str(receipt.id),
                "obligation": checks.get(receipt.check, ""),
                "explanation": text,
            }
            contradictions.append(entry)
            if not MINIMUM_EXPLANATION <= len(text) <= 1000:
                blockers.append({"code": "CONTRADICTING_RECEIPT_UNEXPLAINED", **entry})
    known = {entry["receipt"] for entry in contradictions}
    if any(str(key) not in known for key in explanations):
        raise ToolError("APPLICATION_EXPLANATION_UNKNOWN_RECEIPT", "invalid")
    basis = {
        "status": report.status,
        "preserved_only": [
            item.requirement for item in report.requirements if item.origin == "preserved_only"
        ],
        "regression": report.regression.model_dump(mode="json") if report.regression else None,
        "sessions": [
            {
                "id": str(item.id),
                "status": item.status,
                "report": item.report.status if item.report else None,
            }
            for item in related
        ],
        "contradictions": contradictions,
    }
    return basis, blockers
