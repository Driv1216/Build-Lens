"""Evidence a review may use besides source text: Build receipts, project decisions and the
local commit graph.

* :class:`BuildReceipts` returns checks of the exact reviewed checkpoint from authenticated
  verification receipts. Only a ``build-execution.v2`` receipt signs how the same check behaved on
  the run's baseline, so only that receipt can form a pair. An older receipt still shows that a
  check failed on the candidate, never that the change caused it.
* :class:`ProjectDecisions` returns accepted, still current decisions and conventions anchored to
  a changed path. They explain intent and are never proof.
* :class:`LocalMergeBases` asks Git, through the same isolated metadata copy as the scanner, for
  the merge base of two commits the local clone already has. Nothing is fetched.
"""

from __future__ import annotations

import os
import re
from collections.abc import Callable, Sequence
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, Literal
from uuid import UUID

from sqlalchemy import select, text

from buildlens.application.reviews_ports import DecisionNote, PairedCheck
from buildlens.application.tools import ToolError
from buildlens.core.config import Settings
from buildlens.domain.build_verification import Classification, ExecutionReceipt, assess
from buildlens.domain.build_verification_session import VerificationSession
from buildlens.domain.reviews import BuildOrigin, ComparisonOrigin, FrozenComparison, review_error

Behaviour = Literal["satisfied", "violated", "unavailable"]

_BASELINE: dict[Classification, Behaviour] = {
    "fail_to_pass": "violated",
    "new_target": "unavailable",
    "stable_pass": "satisfied",
    "regression": "satisfied",
    "preexisting_failure": "violated",
    "unresolved_or_conflicting": "unavailable",
}
_MAX_CHECKS = 256
_MAX_DECISIONS = 512
_MAX_NOTES = 8
_COMMIT = re.compile(r"[0-9a-f]{40}")


def receipt_verifier(settings: Settings) -> Callable[[ExecutionReceipt], bool] | None:
    """``None`` when this host has no receipt key: then no receipt can be trusted."""
    if not settings.build_enabled or not settings.build_runtime_root:
        return None
    from buildlens.infrastructure.build_receipts import (
        HostReceiptKey,
        ReceiptKeyError,
        ReceiptVerifier,
    )

    try:
        key = HostReceiptKey(Path(settings.build_runtime_root) / "keys", create=False)
        verify: Callable[[ExecutionReceipt], bool] = ReceiptVerifier(
            {key.key_id: key.public_key}
        ).authenticate
        return verify
    except (OSError, ReceiptKeyError):
        return None


# ------------------------------------------------------------------ Build receipts


def checks_from_sessions(
    sessions: Sequence[VerificationSession],
    checkpoint: str,
    authenticate: Callable[[ExecutionReceipt], bool],
) -> list[PairedCheck]:
    """One row for each check of the checkpoint. The Build's own assessment decides which receipts
    are admissible. Repeated receipts that disagree make the check not comparable."""
    found: dict[str, tuple[str, list[ExecutionReceipt]]] = {}
    for state in sessions:
        if (
            state.scope.checkpoint != checkpoint
            or state.scope.project != state.project
            or state.scope.run != state.run
        ):
            continue
        try:
            report = assess(
                state.scope,
                state.obligations,
                state.checks,
                state.receipts,
                authenticate,
                state.terms,
            )
        except ValueError:
            continue
        admitted = {ident for verdict in report.obligations for ident in verdict.receipts}
        names = {item.fingerprint: item.obligation.property for item in state.checks}
        for receipt in state.receipts:
            if (
                receipt.id in admitted
                and receipt.check in names
                and receipt.scope == state.scope
                and authenticate(receipt)
            ):
                key = f"{receipt.check}:{receipt.scope.environment}"
                found.setdefault(key, (names[receipt.check], []))[1].append(receipt)
    if len(found) > _MAX_CHECKS:
        raise review_error("exhausted_budget", "REVIEW_EXECUTION_CHECK_CAP")
    return [_check(name, receipts) for name, receipts in found.values()]


def _check(name: str, receipts: Sequence[ExecutionReceipt]) -> PairedCheck:
    latest = next((item for item in reversed(receipts) if item.outcome == "violated"), receipts[-1])
    seen = {(item.outcome, item.classification) for item in receipts}
    outcome, classification = latest.outcome, latest.classification
    consistent = (
        classification is None
        or (classification in {"regression", "preexisting_failure"}) == (outcome == "violated")
        or classification == "new_target"
    )
    return PairedCheck(
        requirement=name[:200],
        rule="tests.paired_regression",
        baseline=_BASELINE[classification] if classification else "unavailable",
        candidate="unavailable" if outcome == "unresolved" else outcome,
        comparable=consistent and len(seen) == 1 and classification != "unresolved_or_conflicting",
        receipt=f"build-receipt:{latest.id}",
        environment=latest.scope.environment,
    )


class BuildReceipts:
    def __init__(self, state: Any) -> None:
        self._state = state

    def paired_checks(
        self, project: UUID, comparison: FrozenComparison, origin: ComparisonOrigin
    ) -> Sequence[PairedCheck]:
        if (
            not isinstance(origin, BuildOrigin)
            or comparison.origin != "build"
            or origin.checkpoint != comparison.head.identifier
        ):
            return ()
        authenticate = receipt_verifier(self._state.settings)
        if authenticate is None:
            return ()
        from buildlens.infrastructure.persistence.build_verification import (
            SqlAlchemyVerifications,
        )
        from buildlens.infrastructure.persistence.builds import SqlAlchemyBuilds

        sessions = self._state.session_factory
        try:
            run = SqlAlchemyBuilds(sessions).get(project, origin.run)
            if run.grant.baseline != comparison.base.identifier:
                return ()
            states = SqlAlchemyVerifications(sessions).sessions_for(project, origin.run)
        except ToolError:
            raise review_error("unavailable", "REVIEW_BUILD_EVIDENCE_UNAVAILABLE") from None
        return checks_from_sessions(
            [state for state in states if state.project == project and state.run == origin.run],
            comparison.head.identifier or "",
            authenticate,
        )


# ------------------------------------------------------------------ project decisions


def anchored_paths(anchor: str, paths: Sequence[str]) -> tuple[str, ...]:
    """Changed paths a memory anchor names: the path itself, its trailing part or a directory."""
    name = anchor.strip().strip("/")
    if "/" not in name and "." not in name:
        return ()
    return tuple(
        path
        for path in paths
        if path == name or path.endswith("/" + name) or path.startswith(name + "/")
    )


class ProjectDecisions:
    def __init__(self, state: Any) -> None:
        self._state = state

    def notes(
        self, project: UUID, paths: Sequence[str], cutoff: datetime
    ) -> Sequence[DecisionNote]:
        from buildlens.infrastructure.persistence import knowledge_schema as k
        from buildlens.infrastructure.persistence.project_memory import Memory

        entries, versions = k.MEMORY.c, k.VERSIONS.c
        found: list[DecisionNote] = []
        with self._state.session_factory.begin() as session:
            memory = Memory(session, project, receipt_verifier(self._state.settings))
            if not session.scalar(text("SELECT to_regclass('memory_entries') IS NOT NULL")):
                return ()
            rows = session.execute(
                select(versions.id, versions.payload)
                .where(
                    versions.project_id == project,
                    entries.project_id == versions.project_id,
                    entries.id == versions.entry,
                    entries.head == versions.id,
                    entries.visibility == "project",
                    versions.payload["item"]["share"].as_boolean(),
                    entries.category.in_(["decision", "convention"]),
                    versions.payload["status"].astext == "accepted",
                    versions.created_at <= cutoff,
                )
                .order_by(versions.created_at.desc(), versions.id)
                .limit(_MAX_DECISIONS)
            ).all()
            for version, payload in rows:
                about = anchored_paths(str(payload["item"]["anchor"]), paths)
                if not about or not memory.describe(version)["fresh"]:
                    continue
                found.append(
                    DecisionNote(
                        reference=f"memory:{version}",
                        summary=str(payload["item"]["text"])[:200],
                        paths=about,
                    )
                )
                if len(found) == _MAX_NOTES:
                    break
        return tuple(found)


# ------------------------------------------------------------------ merge bases


def local_merge_base(root: str, base: str, head: str, timeout: float) -> str | None:
    """``None`` unless the clone holds the full history of both commits and they have exactly one
    best common ancestor."""
    from buildlens.infrastructure.discovery.git import (
        _capture,
        _git_output,
        _locate,
        _Unsupported,
    )

    if not (_COMMIT.fullmatch(base) and _COMMIT.fullmatch(head)):
        return None
    try:
        located = _locate(Path(root))
        if located is None:
            return None
        top, metadata = located
        with TemporaryDirectory(prefix="buildlens-git-") as temporary:
            shadow = Path(os.path.realpath(temporary))
            objects = _capture(metadata, shadow, timeout)
            if (objects.parent / "shallow").exists():
                return None
            answer = _git_output(
                str(top),
                ["merge-base", "--all", base, head],
                timeout,
                metadata=(str(shadow), str(objects)),
            )
    except (OSError, ValueError, _Unsupported):
        return None
    lines = (answer or "").split()
    return lines[0] if len(lines) == 1 and _COMMIT.fullmatch(lines[0]) else None


class LocalMergeBases:
    def __init__(self, state: Any) -> None:
        self._state = state

    def merge_base(self, project: UUID, snapshot: UUID, base: str, head: str) -> str | None:
        from buildlens.infrastructure.persistence.snapshots import SqlAlchemySnapshotStore

        version = SqlAlchemySnapshotStore(self._state.session_factory).get_snapshot(
            project, snapshot
        )
        if version is None or not version.canonical_root or version.legacy_unverified:
            return None
        return local_merge_base(
            version.canonical_root, base, head, self._state.settings.scan_git_timeout_seconds
        )
