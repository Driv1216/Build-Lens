"""Authenticated local CLI controls for private candidate editing."""

import asyncio
import os
from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from time import monotonic
from typing import Annotated, TypeVar
from uuid import UUID, uuid4

from fastapi import APIRouter, HTTPException, Query, Request, Response
from pydantic import Field
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from buildlens.api.build_sessions import authorize
from buildlens.api.planning_routes import _body, _error
from buildlens.application.build_agent import AgentInputs, CodingAgent
from buildlens.application.build_diagnostics import Diagnostics
from buildlens.application.build_intelligence import CandidateIntelligence
from buildlens.application.build_obligations import compile_obligations
from buildlens.application.build_queries import CandidateQueries
from buildlens.application.builds import BuildService
from buildlens.application.source_ports import SourceReadError
from buildlens.application.tools import Scope, ToolError, Work
from buildlens.domain.build_budget import STANDARD, BudgetExtension, BuildBudget
from buildlens.domain.build_execution import DiagnosticRecord, GuestJob
from buildlens.domain.build_run import BuildGrant, BuildRun, NoChange, WriteScope
from buildlens.domain.build_transitions import next_actions
from buildlens.domain.build_verification import VerificationObligation
from buildlens.domain.build_workspace import AnyEditBatch, EditRejected
from buildlens.domain.runtime_exploration import RuntimePropertyBinding, ServiceJob
from buildlens.domain.source import ContentRejectedError
from buildlens.domain.tools import Contract
from buildlens.infrastructure.build_candidate_parser import SupervisedCandidateAnalyzer
from buildlens.infrastructure.build_capture import capture_snapshot
from buildlens.infrastructure.build_checkpoints import CheckpointStoreError, GitCheckpoints
from buildlens.infrastructure.build_receipts import HostReceiptKey
from buildlens.infrastructure.build_runtime import load_runtime, read_private
from buildlens.infrastructure.persistence.build_agent import SqlAlchemyAgentReturns
from buildlens.infrastructure.persistence.build_intelligence import SqlAlchemyCandidateFacts
from buildlens.infrastructure.persistence.builds import SqlAlchemyBuilds
from buildlens.infrastructure.persistence.models import ProjectRecord
from buildlens.infrastructure.persistence.tool_inventory import ToolInventory
from buildlens.infrastructure.planning_runtime import planning_runtime
from buildlens.infrastructure.routing_runtime import routes
from buildlens.infrastructure.runtime import semantic_generator
from buildlens.infrastructure.structural.supervisor import SupervisedSourceReader

router = APIRouter(prefix="/api/v1/projects/{project}/builds", tags=["builds"])
Fingerprint = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]


class Preview(Contract):
    run: UUID = Field(default_factory=uuid4)
    plan: UUID
    revision: UUID
    revision_digest: Fingerprint
    strategy: str = Field(min_length=1, max_length=80)
    scope: WriteScope
    budget: BuildBudget = STANDARD


class Transition(Contract):
    generation: int = Field(ge=0)
    request: UUID


class Approval(Transition):
    confirmation: Fingerprint


class Edit(Transition):
    task: str = Field(min_length=1, max_length=80)
    batch: AnyEditBatch


class Complete(Transition):
    task: str = Field(min_length=1, max_length=80)
    no_change: NoChange | None = None


class Rollback(Transition):
    checkpoint: Fingerprint


class ExtendBudget(Approval):
    proposal: BudgetExtension


class AnalyzeCandidate(Contract):
    checkpoint: Fingerprint
    paths: tuple[str, ...] = Field(min_length=1, max_length=10)


class CandidateInvalidation(Contract):
    checkpoint: Fingerprint
    changed: tuple[str, ...] = Field(max_length=128)
    after: str = Field(default="", max_length=1024)


class CandidateReanalysis(Contract):
    checkpoint: Fingerprint
    anchors: tuple[str, ...] = Field(default=(), max_length=16)


class AgentPreview(Transition):
    paths: tuple[str, ...] = Field(default=(), max_length=6)


class DiagnosticRequest(Transition):
    job: Annotated[GuestJob | ServiceJob, Field(discriminator="recipe")]


class RuntimeVariantRequest(Transition):
    bindings: tuple[RuntimePropertyBinding, ...] = Field(min_length=1, max_length=6)
    optional: tuple[str, ...] = Field(default=(), max_length=3)
    input_step: str | None = Field(default=None, min_length=1, max_length=40)
    value: str = Field(default="", max_length=512)
    confirmation: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")


@router.post("/{run}/diagnostics/{execution}/variants/preview")
@router.post("/{run}/diagnostics/{execution}/variants")
async def diagnostic_variants(
    request: Request, project: UUID, run: UUID, execution: UUID
) -> object:
    from buildlens.application.runtime_variants import ReproductionVariants
    from buildlens.domain.source import digest

    builds = service(request)
    payload = await _body(request, RuntimeVariantRequest)

    def perform() -> object:
        def capture(record: DiagnosticRecord) -> dict[str, object]:
            configured = request.app.state.settings.build_runtime_root
            result = read_private(
                Path(configured) / "jobs" / record.id.hex, "result.json", 8 * 1024**2
            )
            if (
                not isinstance(result, dict)
                or digest(result) != record.receipt.observations
                or result.get("scope", {}).get("project") != str(project)
                or result.get("scope", {}).get("run") != str(run)
            ):
                raise ToolError("DIAGNOSTIC_CAPTURE_INTEGRITY_FAILED", "integrity_failed")
            return result

        variants = ReproductionVariants(diagnostic_service(request, builds), capture)
        preview = variants.preview(
            project,
            run,
            execution,
            payload.bindings,
            payload.optional,
            payload.input_step,
            payload.value,
        )
        if request.url.path.endswith("/preview"):
            return preview
        # Reconstruct exact choices from native source evidence on every request.
        # The original generation permits native idempotent replay of a partial batch.
        preview["body"]["generation"] = payload.generation
        preview["confirmation"] = digest(preview["body"])
        if not payload.confirmation or payload.confirmation != preview["confirmation"]:
            raise ToolError("RUNTIME_VARIANT_PREVIEW_CHANGED", "conflict")
        return variants.run(
            project, run, payload.request, preview["body"], payload.confirmation, work_for(request)
        )

    return await operation(perform)


class RuntimeLocalization(Contract):
    bindings: tuple[RuntimePropertyBinding, ...] = Field(min_length=1, max_length=6)


def diagnostic_service(request: Request, builds: BuildService) -> Diagnostics:
    configured = request.app.state.settings.build_runtime_root
    if not configured:
        raise HTTPException(503, {"code": "BUILD_RUNTIME_UNAVAILABLE"})
    root = Path(configured)
    source_root = Path(request.app.state.settings.build_workspace_root)
    with request.app.state.session_factory() as session:
        project_path = session.scalar(
            select(ProjectRecord.root_path).where(
                ProjectRecord.id == UUID(str(request.path_params["project"]))
            )
        )
    project_root = Path(project_path).resolve()
    if (
        root.is_relative_to(source_root)
        or source_root.is_relative_to(root)
        or root.is_relative_to(project_root)
        or project_root.is_relative_to(root)
    ):
        raise HTTPException(503, {"code": "BUILD_RUNTIME_ROOT_OVERLAPS_WORKSPACE"})
    runtime = load_runtime(root)
    return Diagnostics(builds, runtime, HostReceiptKey(root / "keys").issue)


def service(request: Request) -> BuildService:
    settings = request.app.state.settings
    expected = settings.build_operator_token
    if not settings.build_enabled or expected is None or not settings.build_workspace_root:
        raise HTTPException(503, {"code": "BUILD_DISABLED"})
    authorize(request, UUID(str(request.path_params["project"])))
    root = Path(settings.build_workspace_root)
    if not root.is_absolute() or root.is_symlink() or not root.is_dir():
        raise HTTPException(503, {"code": "BUILD_PRIVATE_ROOT_REQUIRED"})
    info = root.stat()
    if info.st_mode & 0o077 or info.st_uid != os.getuid() or root.resolve() != root:
        raise HTTPException(503, {"code": "BUILD_PRIVATE_ROOT_PERMISSIONS"})
    store = SqlAlchemyBuilds(request.app.state.session_factory)
    project = request.path_params.get("project")
    try:
        with request.app.state.session_factory() as session:
            source_root = session.scalar(
                select(ProjectRecord.root_path).where(ProjectRecord.id == UUID(str(project)))
            )
    except SQLAlchemyError:
        raise HTTPException(503, {"code": "BUILD_STORAGE_UNAVAILABLE"}) from None
    if source_root is None:
        raise HTTPException(404, {"code": "PROJECT_NOT_FOUND"})
    source_path = Path(source_root).resolve()
    if root.is_relative_to(source_path) or source_path.is_relative_to(root):
        raise HTTPException(503, {"code": "BUILD_WORKSPACE_OVERLAPS_PROJECT"})
    return BuildService(
        store, lambda run: GitCheckpoints(root, run, settings.build_workspace_quota_bytes)
    )


T = TypeVar("T")


def work_for(request: Request, fraction: float = 1) -> Work:
    return Work(monotonic() + request.app.state.settings.build_operation_timeout_seconds * fraction)


@contextmanager
def failures() -> Iterator[None]:
    """One stable HTTP answer for every failure a Build step can end with."""
    try:
        yield
    except ToolError as error:
        raise _error(error) from None
    except SourceReadError:
        raise HTTPException(409, {"code": "BUILD_SOURCE_UNAVAILABLE"}) from None
    except EditRejected as error:
        raise HTTPException(
            422, {"code": "BUILD_INPUT_REJECTED", "reason": error.code, "detail": error.detail}
        ) from None
    except CheckpointStoreError as error:  # A ValueError, so it must come first.
        raise HTTPException(409, {"code": str(error)}) from None
    except (ContentRejectedError, ValueError):
        raise HTTPException(422, {"code": "BUILD_INPUT_REJECTED"}) from None
    except (OSError, SQLAlchemyError):
        raise HTTPException(503, {"code": "BUILD_STORAGE_UNAVAILABLE"}) from None


async def operation(call: Callable[[], T]) -> T:
    with failures():
        return await asyncio.to_thread(call)


async def awaited(call: Awaitable[T]) -> T:
    with failures():
        return await call


def coding_agent(
    request: Request, builds: BuildService, worker: SupervisedSourceReader
) -> CodingAgent:
    settings = request.app.state.settings
    if not settings.build_generation_enabled:
        raise HTTPException(503, {"code": "BUILD_AGENT_DISABLED"})
    intelligence = CandidateIntelligence(
        builds,
        SqlAlchemyCandidateFacts(request.app.state.session_factory),
        SupervisedCandidateAnalyzer(worker),
    )

    def capture(record: DiagnosticRecord) -> dict[str, object]:
        from buildlens.domain.source import digest

        root = Path(settings.build_runtime_root) / "jobs" / record.id.hex
        result = read_private(root, "result.json", 8 * 1024**2)
        if not isinstance(result, dict) or digest(result) != record.receipt.observations:
            raise ToolError("DIAGNOSTIC_CAPTURE_INTEGRITY_FAILED", "integrity_failed")
        return result

    agent = CodingAgent(
        builds,
        AgentInputs(builds, intelligence, planning_runtime(request.app.state).dispatcher),
        lambda: semantic_generator(settings),
        SqlAlchemyAgentReturns(request.app.state.session_factory),
        output_tokens=settings.build_max_output_tokens,
        routes=routes(request.app.state),
        inline_schema=settings.semantic_inline_schema,
        decision_ttl=settings.build_decision_ttl_seconds,
        source_per_round=settings.build_context_source_bytes,
        diagnostics=lambda *args: diagnostic_service(request, builds).run(*args),
        diagnostic_capture=capture,
        diagnostic_recovery=lambda *args: diagnostic_service(request, builds).recover(*args),
    )
    from buildlens.infrastructure.persistence.project_memory import advisor

    agent.advisory = advisor(request.app.state.session_factory)
    return agent


@router.post("/{run}/agent/preview")
async def preview_agent(request: Request, project: UUID, run: UUID) -> BuildRun:
    builds = service(request)
    payload = await _body(request, AgentPreview)
    worker = SupervisedSourceReader(max_rss_bytes=1024**3)
    try:
        agent = coding_agent(request, builds, worker)
        return await awaited(
            agent.preview(
                project,
                run,
                payload.generation,
                payload.request,
                payload.paths,
                work_for(request),
            )
        )
    finally:
        worker.close()


@router.post("/{run}/diagnostics")
async def run_diagnostic(request: Request, project: UUID, run: UUID) -> BuildRun:
    builds = service(request)
    payload = await _body(request, DiagnosticRequest)
    return await operation(
        lambda: diagnostic_service(request, builds).run(
            project, run, payload.generation, payload.request, payload.job, work_for(request)
        )
    )


@router.post("/{run}/diagnostics/recover")
async def recover_diagnostic(request: Request, project: UUID, run: UUID) -> BuildRun:
    builds = service(request)
    payload = await _body(request, Approval)
    return await operation(
        lambda: diagnostic_service(request, builds).recover(
            project, run, payload.generation, payload.request, payload.confirmation
        )
    )


@router.get("/{run}/diagnostics/{execution}")
async def diagnostic_capture(request: Request, project: UUID, run: UUID, execution: UUID) -> object:
    builds = service(request)

    def capture() -> object:
        state = builds.store.get(project, run)
        if execution not in {item.id for item in state.diagnostics}:
            raise ToolError("DIAGNOSTIC_NOT_FOUND")
        configured = request.app.state.settings.build_runtime_root
        if not configured:
            raise ToolError("BUILD_RUNTIME_UNAVAILABLE")
        result = read_private(Path(configured) / "jobs" / execution.hex, "result.json", 8 * 1024**2)
        if (
            not isinstance(result, dict)
            or result.get("scope", {}).get("project") != str(project)
            or result.get("scope", {}).get("run") != str(run)
        ):
            raise ToolError("DIAGNOSTIC_CAPTURE_SCOPE_CHANGED", "integrity_failed")
        record = next(item for item in state.diagnostics if item.id == execution)
        from buildlens.domain.source import digest

        if digest(result) != record.receipt.observations:
            raise ToolError("DIAGNOSTIC_CAPTURE_INTEGRITY_FAILED", "integrity_failed")
        return result

    return await operation(capture)


@router.get("/{run}/diagnostics/{execution}/capture")
async def diagnostic_image(request: Request, project: UUID, run: UUID, execution: UUID) -> Response:
    import base64

    from buildlens.application.runtime_reproduction import read_observation
    from buildlens.infrastructure.runtime_artifacts import validate_png

    result = await diagnostic_capture(request, project, run, execution)
    if not isinstance(result, dict):
        raise HTTPException(404, {"code": "RUNTIME_CAPTURE_NOT_FOUND"})
    try:
        job = ServiceJob.model_validate(result["job"])
        image = read_observation(job, result).get("capture")
        if (
            not job.scenario.capture
            or not isinstance(image, dict)
            or image.get("masked") is not True
            or image.get("mime") != "image/png"
        ):
            raise ToolError("RUNTIME_CAPTURE_NOT_FOUND")
        data = base64.b64decode(image["data"], validate=True)
        validate_png(data, image["digest"], maximum=24576)
    except ToolError as error:
        raise _error(error) from None
    except (ValueError, KeyError, TypeError):
        raise HTTPException(409, {"code": "RUNTIME_CAPTURE_INVALID"}) from None
    return Response(
        data,
        media_type="image/png",
        headers={
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
            "Content-Disposition": "inline; filename=runtime.png",
        },
    )


@router.get("/{run}/diagnostics/{execution}/scenario")
async def diagnostic_scenario(
    request: Request, project: UUID, run: UUID, execution: UUID
) -> object:
    """Freeze completed native actions without deriving an expected-value oracle."""
    from buildlens.application.tools import screen_output
    from buildlens.domain.source import digest

    result = await diagnostic_capture(request, project, run, execution)
    if not isinstance(result, dict):
        raise HTTPException(409, {"code": "SCENARIO_CAPTURE_INVALID"})
    try:
        from buildlens.application.runtime_reproduction import freeze

        job = freeze(ServiceJob.model_validate(result["job"]), result)
        if job.scenario.observation_mode != "standard":
            job = ServiceJob.model_validate(
                {
                    **job.model_dump(mode="json"),
                    "scenario": {
                        **job.scenario.model_dump(mode="json"),
                        "observation_mode": "standard",
                    },
                }
            )
        screen_output(job.model_dump(mode="json"))
    except ToolError as error:
        raise _error(error) from None
    except (ValueError, KeyError, TypeError):
        raise HTTPException(409, {"code": "SCENARIO_CAPTURE_INCOMPLETE"}) from None
    return {
        "job": job.model_dump(mode="json"),
        "scenario_digest": digest(job.scenario.model_dump(mode="json")),
        "source_attempt": str(execution),
        "source_revision": result["scope"]["checkpoint"],
        "oracle": None,
        "oracle_review_required": True,
        "coverage": (
            "Recorded fixture/actions without diagnostic instrumentation; "
            "approve expectations in Verify"
        ),
    }


@router.post("/{run}/diagnostics/{execution}/localization")
async def runtime_localization(
    request: Request, project: UUID, run: UUID, execution: UUID
) -> object:
    builds = service(request)
    payload = await _body(request, RuntimeLocalization)
    capture = await diagnostic_capture(request, project, run, execution)

    def inspect() -> object:
        from buildlens.application.runtime_localization import browser_divergences

        if not isinstance(capture, dict):
            raise ToolError("RUNTIME_CAPTURE_INVALID", "integrity_failed")
        job: ServiceJob = ServiceJob.model_validate(capture.get("job"))
        report = browser_divergences(job, payload.bindings, capture)
        state = builds.store.get(project, run)
        if report.get("revision") != state.checkpoint:
            return {**report, "source_status": "historical_or_unresolved", "sources": None}
        worker = SupervisedSourceReader(max_rss_bytes=1024**3)
        try:
            intelligence = CandidateIntelligence(
                builds,
                SqlAlchemyCandidateFacts(request.app.state.session_factory),
                SupervisedCandidateAnalyzer(worker),
            )
            terms = tuple(
                dict.fromkeys(t for binding in payload.bindings for t in binding.source_terms)
            )
            sources = (
                intelligence.runtime_sources(
                    project, run, state.checkpoint, terms, work_for(request, 0.5)
                )
                if terms
                else None
            )
            return {**report, "sources": sources, "source_status": "current_candidate"}
        finally:
            worker.close()

    return await operation(inspect)


@router.post("/{run}/agent/generate")
async def generate_agent(request: Request, project: UUID, run: UUID) -> BuildRun:
    builds = service(request)
    payload = await _body(request, Approval)
    worker = SupervisedSourceReader(max_rss_bytes=1024**3)
    try:
        agent = coding_agent(request, builds, worker)
        return await awaited(
            agent.generate(
                project,
                run,
                payload.generation,
                payload.request,
                payload.confirmation,
                Work(monotonic() + request.app.state.settings.build_model_timeout_seconds),
            )
        )
    finally:
        worker.close()


@router.post("/{run}/agent/advance")
async def advance_agent(request: Request, project: UUID, run: UUID) -> BuildRun:
    builds = service(request)
    payload = await _body(request, Transition)

    def advance() -> BuildRun:
        worker = SupervisedSourceReader(max_rss_bytes=1024**3)
        try:
            return coding_agent(request, builds, worker).advance(
                project,
                run,
                payload.generation,
                payload.request,
                work_for(request),
            )
        finally:
            worker.close()

    return await operation(advance)


@router.post("/{run}/agent/recover")
async def recover_agent(request: Request, project: UUID, run: UUID) -> BuildRun:
    builds = service(request)
    payload = await _body(request, Approval)

    def recover() -> BuildRun:
        worker = SupervisedSourceReader(max_rss_bytes=1024**3)
        try:
            return coding_agent(request, builds, worker).recover(
                project,
                run,
                payload.generation,
                payload.request,
                payload.confirmation,
            )
        finally:
            worker.close()

    return await operation(recover)


@router.get("")
async def listing(
    request: Request,
    project: UUID,
    cursor: str | None = Query(default=None, max_length=400),
    limit: int = Query(default=20, ge=1, le=50),
) -> dict[str, object]:
    """Builds of one project, newest first."""
    store = service(request).store
    if not isinstance(store, SqlAlchemyBuilds):
        raise HTTPException(503, {"code": "BUILD_STORAGE_UNAVAILABLE"})
    page = await operation(lambda: store.runs(project, cursor, limit))
    return {"items": page.items, "cursor": page.cursor}


@router.get("/{run}/next-actions")
async def available(request: Request, project: UUID, run: UUID) -> dict[str, object]:
    """Steps that can move this Build forward. Each still checks its own preconditions."""
    builds = service(request)
    state = await operation(lambda: builds.store.get(project, run))
    return {
        "generation": state.generation,
        "status": state.status,
        "confirmation": state.fingerprint,
        "actions": [item.model_dump(mode="json") for item in next_actions(state)],
    }


@router.get("/{run}")
async def get(request: Request, response: Response, project: UUID, run: UUID) -> BuildRun:
    builds = service(request)
    state = await operation(lambda: builds.store.get(project, run))
    response.headers["ETag"] = '"' + state.fingerprint + '"'
    response.headers["X-Build-Grant-Digest"] = state.grant.fingerprint
    return state


@router.post("/{run}/agent/resume")
async def resume_agent(request: Request, project: UUID, run: UUID) -> BuildRun:
    builds = service(request)
    payload = await _body(request, Approval)

    def resume() -> BuildRun:
        worker = SupervisedSourceReader(max_rss_bytes=1024**3)
        try:
            return coding_agent(request, builds, worker).resume(
                project,
                run,
                payload.generation,
                payload.request,
                payload.confirmation,
            )
        finally:
            worker.close()

    return await operation(resume)


@router.post("/preview")
async def preview(request: Request, response: Response, project: UUID) -> BuildGrant:
    builds = service(request)
    payload = await _body(request, Preview)
    if not payload.budget.fits(request.app.state.settings.build_budget_ceiling):
        raise HTTPException(403, {"code": "BUILD_GRANT_OUTSIDE_POLICY"})

    def prepare() -> BuildGrant:
        grant = BuildGrant(
            project=project,
            run=payload.run,
            plan=payload.plan,
            revision=payload.revision,
            revision_digest=payload.revision_digest,
            strategy=payload.strategy,
            scope=payload.scope,
            baseline="0" * 64,
            budget=payload.budget,
        )
        from buildlens.infrastructure.persistence.strategy_gate import binding, load

        with request.app.state.session_factory.begin() as session:
            plan, _ = load(session, project, payload.plan, payload.revision)
            if plan.contract == "plan.v2":
                grant = grant.model_copy(
                    update=binding(
                        session, project, payload.plan, payload.revision, payload.strategy
                    )
                )
        revision = builds.store.approved_revision(grant)
        scope = Scope(project, revision.intent.snapshot_id, "api")
        baseline = capture_snapshot(
            ToolInventory(request.app.state.session_factory),
            SupervisedSourceReader(),
            scope,
            work_for(request),
        )
        captured: BuildGrant = grant.model_copy(update={"baseline": baseline.fingerprint})
        return captured

    grant = await operation(prepare)
    response.headers["ETag"] = '"' + grant.fingerprint + '"'
    return grant


@router.post("")
async def create(request: Request, project: UUID) -> BuildRun:
    builds = service(request)
    grant = await _body(request, BuildGrant)
    if grant.project != project or not grant.budget.fits(
        request.app.state.settings.build_budget_ceiling
    ):
        raise HTTPException(403, {"code": "BUILD_GRANT_OUTSIDE_POLICY"})
    if grant.scope.unprotected and authorize(request, project) is not None:
        raise HTTPException(403, {"code": "BUILD_PROTECTED_PATHS_REQUIRE_TERMINAL"})

    def prepare() -> BuildRun:
        revision = builds.store.approved_revision(grant)
        baseline = capture_snapshot(
            ToolInventory(request.app.state.session_factory),
            SupervisedSourceReader(),
            Scope(project, revision.intent.snapshot_id, "api"),
            work_for(request),
        )
        return builds.prepare(grant, baseline, work_for(request))

    return await operation(prepare)


@router.post("/{run}/approve")
async def approve(request: Request, project: UUID, run: UUID) -> BuildRun:
    builds = service(request)
    payload = await _body(request, Approval)
    terminal = authorize(request, project) is None
    return await operation(
        lambda: builds.approve(
            project,
            run,
            payload.generation,
            payload.request,
            payload.confirmation,
            terminal=terminal,
        )
    )


@router.post("/{run}/edit")
async def edit(request: Request, project: UUID, run: UUID) -> BuildRun:
    builds = service(request)
    payload = await _body(request, Edit)

    def apply() -> BuildRun:
        work = work_for(request)
        with_candidate = SupervisedSourceReader(max_rss_bytes=1024**3)
        try:
            intelligence = CandidateIntelligence(
                builds,
                SqlAlchemyCandidateFacts(request.app.state.session_factory),
                SupervisedCandidateAnalyzer(with_candidate),
            )
            return builds.edit(
                project,
                run,
                payload.generation,
                payload.request,
                payload.task,
                payload.batch,
                work,
                lambda checkpoint, path, blob, symbol: intelligence.resolve(
                    project, run, checkpoint, path, blob, symbol, work
                ),
            )
        finally:
            with_candidate.close()

    return await operation(apply)


@router.post("/{run}/candidate-analysis")
async def analyze_candidate(request: Request, project: UUID, run: UUID) -> dict[str, object]:
    builds = service(request)
    payload = await _body(request, AnalyzeCandidate)

    def analyze() -> dict[str, object]:
        worker = SupervisedSourceReader(max_rss_bytes=1024**3)
        try:
            intelligence = CandidateIntelligence(
                builds,
                SqlAlchemyCandidateFacts(request.app.state.session_factory),
                SupervisedCandidateAnalyzer(worker),
            )
            facts = intelligence.inspect(
                project, run, payload.checkpoint, payload.paths, work_for(request, 0.5)
            )
            return {
                "checkpoint": payload.checkpoint,
                "facts": [item.model_dump(mode="json") for item in facts],
            }
        finally:
            worker.close()

    return await operation(analyze)


@router.post("/{run}/candidate-invalidation")
async def candidate_invalidation(request: Request, project: UUID, run: UUID) -> dict[str, object]:
    builds = service(request)
    payload = await _body(request, CandidateInvalidation)

    def inspect() -> dict[str, object]:
        worker = SupervisedSourceReader(max_rss_bytes=1024**3)
        try:
            result: dict[str, object] = CandidateIntelligence(
                builds,
                SqlAlchemyCandidateFacts(request.app.state.session_factory),
                SupervisedCandidateAnalyzer(worker),
            ).invalidate(
                project,
                run,
                payload.checkpoint,
                payload.changed,
                work_for(request, 0.25),
                after=payload.after,
            )
            return result
        finally:
            worker.close()

    return await operation(inspect)


@router.post("/{run}/candidate-reanalysis")
async def candidate_reanalysis(request: Request, project: UUID, run: UUID) -> dict[str, object]:
    builds = service(request)
    payload = await _body(request, CandidateReanalysis)

    def refresh() -> dict[str, object]:
        worker = SupervisedSourceReader(max_rss_bytes=1024**3)
        try:
            result: dict[str, object] = CandidateIntelligence(
                builds,
                SqlAlchemyCandidateFacts(request.app.state.session_factory),
                SupervisedCandidateAnalyzer(worker),
            ).reanalyze(project, run, payload.checkpoint, payload.anchors, work_for(request, 0.5))
            return result
        finally:
            worker.close()

    return await operation(refresh)


@router.post("/{run}/complete-task")
async def complete(request: Request, project: UUID, run: UUID) -> BuildRun:
    builds = service(request)
    payload = await _body(request, Complete)
    return await operation(
        lambda: builds.complete_task(
            project, run, payload.generation, payload.request, payload.task, payload.no_change
        )
    )


@router.post("/{run}/cancel")
async def cancel(request: Request, project: UUID, run: UUID) -> BuildRun:
    builds = service(request)
    payload = await _body(request, Transition)
    return await operation(lambda: builds.cancel(project, run, payload.generation, payload.request))


@router.post("/{run}/recover-edit")
async def recover(request: Request, project: UUID, run: UUID) -> BuildRun:
    builds = service(request)
    payload = await _body(request, Approval)
    return await operation(
        lambda: builds.recover_edit(
            project, run, payload.generation, payload.request, payload.confirmation
        )
    )


@router.post("/{run}/rollback")
async def rollback(request: Request, project: UUID, run: UUID) -> BuildRun:
    builds = service(request)
    payload = await _body(request, Rollback)
    return await operation(
        lambda: builds.rollback(
            project,
            run,
            payload.generation,
            payload.request,
            payload.checkpoint,
            work_for(request, 0.5),
        )
    )


@router.post("/{run}/collect-workspace")
async def collect_workspace(request: Request, project: UUID, run: UUID) -> BuildRun:
    builds = service(request)
    payload = await _body(request, Approval)
    return await operation(
        lambda: builds.collect_workspace(
            project,
            run,
            payload.generation,
            payload.request,
            payload.confirmation,
            work_for(request),
        )
    )


@router.post("/{run}/extend-budget")
async def extend_budget(request: Request, project: UUID, run: UUID) -> BuildRun:
    builds = service(request)
    payload = await _body(request, ExtendBudget)
    return await operation(
        lambda: builds.extend_budget(
            project,
            run,
            payload.generation,
            payload.request,
            payload.proposal,
            payload.confirmation,
            request.app.state.settings.build_budget_ceiling,
        )
    )


@router.get("/{run}/search")
async def search(
    request: Request,
    project: UUID,
    run: UUID,
    checkpoint: Fingerprint,
    q: str = Query(min_length=1, max_length=256),
    after: str = Query(default="", max_length=1024),
    limit: int = Query(default=25, ge=1, le=100),
) -> dict[str, object]:
    builds = service(request)
    return await operation(
        lambda: CandidateQueries(builds).search(
            project, run, checkpoint, q, work_for(request, 0.25), after=after, limit=limit
        )
    )


@router.get("/{run}/events")
async def events(
    request: Request,
    project: UUID,
    run: UUID,
    after: int = Query(default=0, ge=0),
    limit: int = Query(default=25, ge=1, le=100),
) -> list[dict[str, object]]:
    builds = service(request)
    store = builds.store
    if not isinstance(store, SqlAlchemyBuilds):
        raise HTTPException(503, {"code": "BUILD_EVENT_STORE_UNAVAILABLE"})
    return await operation(lambda: store.events(project, run, after, limit))


@router.get("/{run}/obligations")
async def obligations(
    request: Request,
    project: UUID,
    run: UUID,
) -> dict[str, object]:
    builds = service(request)

    def prepare() -> dict[str, object]:
        state = builds.store.get(project, run)
        revision = builds.store.approved_revision(state.grant)
        required: tuple[VerificationObligation, ...] = compile_obligations(
            revision, state.grant.strategy
        )
        return {
            "run": str(run),
            "generation": state.generation,
            "checkpoint": state.checkpoint,
            "plan_revision": state.grant.revision_digest,
            "obligations": [
                item.model_dump(mode="json")
                | {
                    "required_tier": int(item.required_tier),
                    "outcome": "unresolved",
                }
                for item in required
            ],
        }

    return await operation(prepare)
