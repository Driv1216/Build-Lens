"""Narrow native proof hydration to the admitted snapshot side before row materialization."""

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any
from uuid import UUID

from sqlalchemy import select

from buildlens.application.tools import Scope, ToolError, active_scope
from buildlens.infrastructure.persistence.models import (
    ArtifactAnalysisRecord,
    ArtifactProcessingRecord,
)


@contextmanager
def proof_scope(project: UUID, snapshot: UUID) -> Iterator[None]:
    parent = active_scope.get()
    if parent is None:
        yield
        return
    if parent.project != project or snapshot not in (parent.snapshot, *parent.snapshots):
        raise ToolError("NESTED_PROOF_SCOPE_DENIED", "denied")
    token = active_scope.set(
        Scope(
            project,
            snapshot,
            parent.caller,
            (),
            parent.purpose,
            parent.run_id,
            parent.fence,
            parent.checkpoint,
        )
    )
    try:
        yield
    finally:
        active_scope.reset(token)


def confined(query: Any, model: Any) -> Any:
    query = query.correlate(None)
    scope = active_scope.get()
    if scope is None:
        return query
    if hasattr(model, "project_version_id"):
        return query.where(model.project_version_id == scope.snapshot)
    if hasattr(model, "artifact_analysis_id"):
        return query.where(
            model.artifact_analysis_id.in_(
                select(ArtifactAnalysisRecord.id).where(
                    ArtifactAnalysisRecord.project_version_id == scope.snapshot
                )
            )
        )
    if hasattr(model, "artifact_processing_id"):
        return query.where(
            model.artifact_processing_id.in_(
                select(ArtifactProcessingRecord.id).where(
                    ArtifactProcessingRecord.project_version_id == scope.snapshot
                )
            )
        )
    raise ToolError("NESTED_PROOF_SELECTOR_UNAVAILABLE", "denied")
