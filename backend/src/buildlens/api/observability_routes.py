"""Operator-only, no-store observability and evaluation endpoints."""

import asyncio
import json
from collections.abc import Callable
from typing import Any, Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import Field
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from buildlens.api.build_sessions import authorize
from buildlens.api.knowledge_routes import authenticate
from buildlens.api.planning_routes import _body, _error
from buildlens.application.diagnosis import inspect_trace
from buildlens.application.experiments import dataset_resolution
from buildlens.application.observability_metrics import external_scores, recent, summarize
from buildlens.application.tools import ToolError, screen_output
from buildlens.application.trace_export import Dispatch, Preview
from buildlens.domain.experiments import (
    Assessment,
    Finding,
    Fingerprint,
    Incident,
    Promote,
    Register,
    Revision,
)
from buildlens.domain.knowledge import Reference
from buildlens.domain.source import ContentRejectedError, digest
from buildlens.domain.tools import Contract
from buildlens.infrastructure.evaluation.failures import Failures
from buildlens.infrastructure.evaluation.platform import run_one
from buildlens.infrastructure.evaluation.relevance import Judge, judge_top
from buildlens.infrastructure.evaluation.retained import Bundle
from buildlens.infrastructure.langsmith_delivery import batch, preview
from buildlens.infrastructure.persistence import observability_schema as db
from buildlens.infrastructure.persistence.models import ProjectRecord

router = APIRouter(prefix="/api/v1/projects/{project}/observability", tags=["observability"])
TABLES = {
    "traces": db.TRACES,
    "anchors": db.ANCHORS,
    "datasets": db.DATASETS,
    "experiments": db.EXPERIMENTS,
    "trials": db.TRIALS,
    "reviews": db.REVIEWS,
    "failures": db.INCIDENTS,
    "findings": db.FINDINGS,
    "regressions": db.REGRESSIONS,
    "exports": db.EXPORTS,
    "attempts": db.ATTEMPTS,
    "feedback": db.FEEDBACK,
    "archives": db.LEGACY,
}


class Retain(Contract):
    days: int = Field(ge=1, le=3650)
    confirmation: Fingerprint | None = None


class Archive(Contract):
    name: str = Field(pattern="^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}$")


class Control(Contract):
    experiment: UUID
    fingerprint: Fingerprint
    action: Literal["advance", "pause", "resume", "cancel", "recover"]


def access(request: Request, project: UUID) -> None:
    if not request.app.state.settings.observability_enabled:
        raise HTTPException(503, {"code": "OBSERVABILITY_DISABLED"})
    authorize(request, project, observatory=True)


async def perform(
    request: Request,
    project: UUID,
    call: Callable[[Failures], Any] | None = None,
    *,
    standalone: Callable[[], Any] | None = None,
) -> Any:
    def execute() -> Any:
        if standalone:
            return standalone()
        with request.app.state.session_factory.begin() as session:
            if not session.scalar(select(ProjectRecord.id).filter_by(id=project)):
                raise ToolError("PROJECT_NOT_FOUND")
            assert call
            result = call(Failures(session, project))
            if len(json.dumps(result, default=str).encode()) > 2 * 1024**2:
                raise ToolError("RESPONSE_LIMIT", "invalid")
            return result

    try:
        return await asyncio.to_thread(execute)
    except ToolError as error:
        raise _error(error) from None
    except SQLAlchemyError:
        raise HTTPException(503, {"code": "OBSERVABILITY_STORAGE_UNAVAILABLE"}) from None
    except (OSError, ValueError, TypeError, KeyError, ContentRejectedError):
        raise HTTPException(422, {"code": "INVALID_EVIDENCE"}) from None


@router.get("/health")
async def health(request: Request, project: UUID) -> Any:
    access(request, project)
    writer = request.app.state.trace_writer
    return {
        "writer_alive": writer.worker.is_alive(),
        "queued": writer.queue.qsize(),
        "saved": writer.saved,
        "failed": writer.failed,
        "dropped": writer.dropped,
        "capacity_drops": writer.capacity_drops,
        "project_limit": writer.limit,
        "scope": "process",
        "export_enabled": request.app.state.settings.langsmith_export_enabled,
    }


@router.get("/analytics")
async def analytics(
    request: Request, project: UUID, limit: int = Query(default=25, ge=1, le=100)
) -> Any:
    access(request, project)

    def sample(store: Failures) -> Any:
        rows = store.s.execute(
            store.query(db.TRACES)
            .order_by(db.TRACES.c.created_at.desc(), db.TRACES.c.id)
            .limit(limit)
        ).all()
        if any(digest(row.payload) != row.fingerprint for row in rows):
            raise ToolError("TRACE_INTEGRITY", "integrity_failed")
        return recent([row.payload for row in rows])

    return await perform(request, project, sample)


@router.get("/records/{kind}")
async def page(
    request: Request,
    project: UUID,
    kind: str,
    owner: UUID | None = None,
    offset: int = Query(default=0, ge=0, le=100000),
) -> Any:
    access(request, project)
    if kind not in TABLES:
        raise HTTPException(404)
    table = TABLES[kind]

    def listing(store: Failures) -> Any:
        cols = [col for col in table.c if col.name not in {"payload", "project_id"}]
        if kind == "trials":
            cols.extend(
                [
                    table.c.payload["score"]["verdict"].astext.label("verdict"),
                    table.c.payload["observed"]["trace"].astext.label("trace"),
                ]
            )
        if kind == "datasets":
            cols.extend(
                [
                    table.c.payload["name"].astext.label("name"),
                    table.c.payload["split"].astext.label("split"),
                ]
            )
        query = select(*cols).where(table.c.project_id == project)
        if owner:
            field = {
                "trials": "experiment",
                "reviews": "trial",
                "anchors": "native",
                "findings": "incident",
                "regressions": "incident",
                "attempts": "export_id",
                "feedback": "export_id",
            }.get(kind)
            if not field:
                raise ToolError("INVALID_OWNER_FILTER", "invalid")
            query = query.where(table.c[field] == (str(owner) if field == "native" else owner))
        rows = (
            store.s.execute(
                query.order_by(table.c.created_at.desc(), table.c.id).offset(offset).limit(51)
            )
            .mappings()
            .all()
        )
        return dict(rows=[dict(row) for row in rows[:50]], more=len(rows) > 50)

    return await perform(request, project, listing)


@router.get("/records/{kind}/{key}")
async def detail(request: Request, project: UUID, kind: str, key: UUID) -> Any:
    access(request, project)
    if kind not in TABLES:
        raise HTTPException(404)

    def read(store: Failures) -> Any:
        row = store.get(TABLES[kind], key)
        result = dict(row._mapping)
        if kind == "trials":
            result["trace"] = row.payload.get("observed", {}).get("trace")
        if kind == "traces":
            result["checks"] = inspect_trace(row.payload)
            result["summary"] = summarize(row.payload)
            a = db.ANCHORS.c
            associated = select(a.native).where(
                a.project_id == project,
                a.trace == key,
                a.kind.in_(
                    [
                        "episode",
                        "workflow",
                        "run",
                        "run_id",
                        "attempt",
                        "operation",
                        "session",
                        "request",
                    ]
                ),
            )
            result["related"] = [
                dict(entry)
                for entry in store.s.execute(
                    select(a.trace, a.kind, a.native)
                    .where(a.project_id == project, a.trace != key, a.native.in_(associated))
                    .order_by(a.created_at.desc())
                    .limit(50)
                ).mappings()
            ]
        if kind == "datasets":
            result["resolution"] = dataset_resolution(Revision.model_validate(row.payload))
        if kind == "exports":
            rows = store.s.execute(
                store.query(db.FEEDBACK).filter_by(export_id=key).limit(4097)
            ).all()
            if len(rows) > 4096 or any(digest(item.payload) != item.fingerprint for item in rows):
                raise ToolError("FEEDBACK_LIMIT_OR_INTEGRITY", "integrity_failed")
            result["summary"] = external_scores(
                row.payload["proposal"]["calls"], [r.payload for r in rows]
            )
        return result

    return await perform(request, project, read)


@router.get("/reports/{key}")
async def analysis(
    request: Request,
    project: UUID,
    key: UUID,
    judge: str | None = Query(default=None, pattern="^[0-9a-f]{64}$"),
) -> Any:
    access(request, project)
    return await perform(request, project, lambda store: store.analysis(key, judge))


@router.get("/packets/{key}")
async def packet(request: Request, project: UUID, key: UUID) -> Any:
    access(request, project)
    return await perform(request, project, lambda store: store.packet(key))


@router.post("/{action}")
async def submit(request: Request, project: UUID, action: str) -> Any:
    access(request, project)
    state = request.app.state
    operations: dict[str, tuple[type[Contract], Callable[[Failures, Any], Any]]] = {
        "history": (Reference, lambda s, r: s.history(r, authenticate(request))),
        "retention": (Retain, lambda s, r: s.retention(r.days, r.confirmation)),
        "datasets": (
            Revision,
            lambda s, r: s.revision(r, fixtures=state.settings.evaluation_archive_root),
        ),
        "register": (
            Register,
            lambda s, r: s.registration(
                s.register(r, fixtures=state.settings.evaluation_archive_root)
            ),
        ),
        "reviews": (Assessment, lambda s, r: s.assess(r)),
        "bundles": (Bundle, lambda s, r: s.bundle(state.settings.evaluation_archive_root, r)),
        "archives": (
            Archive,
            lambda s, r: s.archive(state.settings.evaluation_archive_root, r.name),
        ),
        "failures": (Incident, lambda s, r: s.open(r)),
        "findings": (Finding, lambda s, r: s.assess_finding(r)),
        "promote": (Promote, lambda s, r: s.promote(r)),
        "preview": (Preview, lambda s, r: preview(s, state.settings, r)),
    }
    try:
        if action == "control":
            control = await _body(request, Control)
            if control.action == "advance":
                return await perform(
                    request,
                    project,
                    standalone=lambda: run_one(
                        state, project, control.experiment, control.fingerprint
                    ),
                )
            return await perform(
                request,
                project,
                lambda s: s.control(control.experiment, control.action, control.fingerprint),
            )
        if action == "judge":
            judge = await _body(request, Judge)
            return await perform(
                request, project, standalone=lambda: judge_top(state, project, judge)
            )
        if action == "dispatch":
            command = await _body(request, Dispatch)
            return await perform(
                request, project, standalone=lambda: batch(state, project, command)
            )
        if action not in operations:
            raise HTTPException(404)
        schema, handler = operations[action]
        payload = await _body(request, schema)
    except ContentRejectedError:
        raise HTTPException(422, {"code": "SENSITIVE_CONTENT"}) from None

    def write(store: Failures) -> Any:
        screen_output(payload.model_dump(mode="json"))
        result = handler(store, payload)
        return {"id": str(result)} if isinstance(result, UUID) else result

    return await perform(request, project, write)
