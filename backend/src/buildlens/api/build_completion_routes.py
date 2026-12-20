"""Owner-only verification, acceptance and direct application controls."""

from pathlib import Path
from typing import Any, cast
from uuid import UUID, uuid4

from fastapi import APIRouter, Request
from pydantic import Field
from sqlalchemy import select

from buildlens.api.build_routes import (
    Approval,
    Transition,
    diagnostic_service,
    operation,
    service,
    work_for,
)
from buildlens.api.planning_routes import _body
from buildlens.application.build_obligations import compile_obligations
from buildlens.application.build_verification import VerificationEngine
from buildlens.application.builds import BuildService
from buildlens.application.tools import ToolError
from buildlens.domain.build_run import BuildRun
from buildlens.domain.build_verification import assess
from buildlens.domain.build_verification_session import VerificationSession
from buildlens.domain.build_workspace import Checkpoint
from buildlens.domain.source import digest
from buildlens.domain.tools import Contract
from buildlens.infrastructure.build_checkout import CheckoutApplication
from buildlens.infrastructure.build_native_verification import NativeCheck, NativeVerification
from buildlens.infrastructure.build_receipts import HostReceiptKey, ReceiptVerifier
from buildlens.infrastructure.build_vm import NativeVM
from buildlens.infrastructure.persistence.build_verification import SqlAlchemyVerifications
from buildlens.infrastructure.persistence.models import ProjectRecord

router = APIRouter(prefix="/api/v1/projects/{project}/builds/{run}", tags=["build completion"])


class PrepareVerification(Contract):
    session: UUID = Field(default_factory=uuid4)
    checks: tuple[NativeCheck, ...] = Field(min_length=1, max_length=64)
    reviewed_changed_paths: tuple[str, ...] = Field(default=(), max_length=5000)
    impact_review: str = Field(default="", max_length=4000)
    material_impact_resolved: bool = False


class ApplyRequest(Approval):
    verification: UUID
    quiescent: bool


class ApplicationRecovery(Contract):
    confirmation: str = Field(pattern=r"^[a-f0-9]{64}$")


def engine(
    request: Request, builds: BuildService, impact_closed: bool = False
) -> VerificationEngine:
    diagnostic = diagnostic_service(request, builds)
    vm = cast(NativeVM, diagnostic.executor)
    key = HostReceiptKey(Path(request.app.state.settings.build_runtime_root) / "keys")
    authenticate = ReceiptVerifier({key.key_id: key.public_key}).authenticate
    runner = NativeVerification(builds, vm, key)
    journal = SqlAlchemyVerifications(request.app.state.session_factory)
    return VerificationEngine(builds, journal, runner, authenticate, lambda _: impact_closed)


@router.post("/verification/prepare")
async def prepare(request: Request, project: UUID, run: UUID) -> dict[str, Any]:
    builds = service(request)
    payload = await _body(request, PrepareVerification)

    def perform() -> dict[str, Any]:
        state = builds.store.get(project, run)
        revision = builds.store.approved_revision(state.grant)
        obligations = {
            item.id: item for item in compile_obligations(revision, state.grant.strategy)
        }
        if any(item.obligation not in obligations for item in payload.checks):
            raise ToolError("VERIFICATION_UNKNOWN_OBLIGATION", "invalid")
        work = work_for(request)
        baseline = builds.checkpoints(run).open(state.grant.baseline, work)
        candidate = builds.checkpoints(run).open(state.checkpoint, work)
        changed = tuple(
            path
            for path in sorted(set(baseline.files) | set(candidate.files))
            if baseline.files.get(path) != candidate.files.get(path)
        )
        reviewed = payload.material_impact_resolved
        if reviewed and (
            tuple(sorted(payload.reviewed_changed_paths)) != changed
            or len(payload.impact_review.strip()) < 20
        ):
            raise ToolError("VERIFICATION_MATERIAL_IMPACT_REVIEW_REQUIRED", "denied")
        verification = engine(request, builds, reviewed)
        checks = tuple(item.compile(obligations[item.obligation]) for item in payload.checks)
        state = verification.prepare(
            project,
            run,
            payload.session,
            cast(NativeVerification, verification.runner).vm.environment,
            checks,
            digest(payload.model_dump(mode="json")) if reviewed else None,
        )
        return {
            "state": state.model_dump(mode="json"),
            "confirmation": state.approval_digest,
            "impact_basis": "Owner review of exact changed paths and approved encoded cases",
            "limits": "No general proof of absent dynamic effects or power-loss durability",
        }

    return cast(dict[str, Any], await operation(perform))


@router.get("/verification/{session}")
async def get_verification(
    request: Request, project: UUID, run: UUID, session: UUID
) -> dict[str, Any]:
    service(request)

    def perform() -> dict[str, Any]:
        state = SqlAlchemyVerifications(request.app.state.session_factory).get(
            project, run, session
        )
        return {
            "state": state.model_dump(mode="json"),
            "confirmation": state.approval_digest,
            "recovery_confirmation": state.fingerprint,
        }

    return cast(dict[str, Any], await operation(perform))


@router.post("/verification/{session}/approve")
async def approve(request: Request, project: UUID, run: UUID, session: UUID) -> VerificationSession:
    builds = service(request)
    payload = await _body(request, Approval)
    return await operation(
        lambda: engine(request, builds).approve(
            project, run, session, payload.generation, payload.request, payload.confirmation
        )
    )


@router.post("/verification/{session}/advance")
async def advance(request: Request, project: UUID, run: UUID, session: UUID) -> VerificationSession:
    builds = service(request)
    payload = await _body(request, Transition)
    return await operation(
        lambda: engine(request, builds).advance(
            project, run, session, payload.generation, payload.request, work_for(request)
        )
    )


@router.post("/verification/{session}/recover")
async def recover(request: Request, project: UUID, run: UUID, session: UUID) -> VerificationSession:
    builds = service(request)
    payload = await _body(request, Approval)
    return await operation(
        lambda: engine(request, builds).recover(
            project, run, session, payload.generation, payload.request, payload.confirmation
        )
    )


@router.get("/verification/{session}/observations/{execution}")
async def observations(
    request: Request, project: UUID, run: UUID, session: UUID, execution: UUID
) -> object:
    builds = service(request)

    def perform() -> object:
        verification = engine(request, builds)
        state = verification.store.get(project, run, session)
        # Execution identity is persisted in the session's receipt capture.
        runner = cast(NativeVerification, verification.runner)
        from buildlens.infrastructure.build_runtime import read_private

        result = read_private(runner.vm.root / execution.hex, "verification.json")
        if not any(receipt.observations == digest(result) for receipt in state.receipts):
            raise ToolError("VERIFICATION_CAPTURE_NOT_PUBLISHED", "denied")
        return result

    return cast(dict[str, Any], await operation(perform))


def checkout(request: Request, project: UUID) -> CheckoutApplication:
    with request.app.state.session_factory() as session:
        source = session.scalar(select(ProjectRecord.root_path).where(ProjectRecord.id == project))
    return CheckoutApplication(
        Path(request.app.state.settings.build_workspace_root), Path(source).resolve()
    )


def application_preview(
    request: Request, builds: BuildService, project: UUID, run: UUID, session: UUID
) -> tuple[BuildRun, Checkpoint, CheckoutApplication, dict[str, Any]]:
    state = builds.store.get(project, run)
    builds.store.approved_revision(state.grant)
    verification = engine(request, builds)
    evidence = verification.store.get(project, run, session)
    report = assess(
        evidence.scope,
        evidence.obligations,
        evidence.checks,
        evidence.receipts,
        verification.authenticate,
    )
    if report != evidence.report or report.status != "verified":
        raise ToolError("APPLICATION_EVIDENCE_NOT_VERIFIED", "denied")
    work = work_for(request)
    baseline = builds.checkpoints(run).open(state.grant.baseline, work)
    candidate = builds.checkpoints(run).open(state.checkpoint, work)
    application = checkout(request, project)
    return state, candidate, application, application.preview(state, baseline, candidate, evidence)


@router.get("/application/preview/{session}")
async def preview_application(
    request: Request, project: UUID, run: UUID, session: UUID
) -> dict[str, Any]:
    builds = service(request)
    return await operation(lambda: application_preview(request, builds, project, run, session)[3])


@router.post("/application")
async def apply(request: Request, project: UUID, run: UUID) -> dict[str, Any]:
    builds = service(request)
    payload = await _body(request, ApplyRequest)

    def perform() -> dict[str, Any]:
        application = checkout(request, project)
        try:
            retained = application.inspect(payload.request)
        except FileNotFoundError:
            retained = None
        if retained is not None:
            if (
                retained["proposal"]["project"] != str(project)
                or retained["proposal"]["run"] != str(run)
                or retained["confirmation"] != payload.confirmation
            ):
                raise ToolError("APPLICATION_IDEMPOTENCY_CONFLICT", "conflict")
            return retained
        state, candidate, application, preview = application_preview(
            request, builds, project, run, payload.verification
        )
        if state.generation != payload.generation:
            raise ToolError("APPLICATION_BUILD_CHANGED", "conflict")

        def current() -> bool:
            builds.store.approved_revision(state.grant)
            return bool(builds.store.get(project, run) == state)

        result: dict[str, Any] = application.apply(
            payload.request, preview, candidate, payload.confirmation, payload.quiescent, current
        )
        return result

    return cast(dict[str, Any], await operation(perform))


@router.get("/application/{execution}")
async def get_application(
    request: Request, project: UUID, run: UUID, execution: UUID
) -> dict[str, Any]:
    service(request)

    def perform() -> dict[str, Any]:
        journal = checkout(request, project).inspect(execution)
        if journal["proposal"]["project"] != str(project) or journal["proposal"]["run"] != str(run):
            raise ToolError("APPLICATION_SCOPE_CHANGED", "denied")
        return {"state": journal, "recovery_confirmation": digest(journal)}

    return cast(dict[str, Any], await operation(perform))


@router.post("/application/{execution}/recover")
async def recover_application(
    request: Request, project: UUID, run: UUID, execution: UUID
) -> dict[str, Any]:
    builds = service(request)
    payload = await _body(request, ApplicationRecovery)

    def perform() -> dict[str, Any]:
        application = checkout(request, project)
        journal = application.inspect(execution)
        if journal["proposal"]["project"] != str(project) or journal["proposal"]["run"] != str(run):
            raise ToolError("APPLICATION_SCOPE_CHANGED", "denied")
        state = builds.store.get(project, run)
        return application.recover(
            execution,
            payload.confirmation,
            lambda: (
                builds.store.get(project, run) == state
                and state.generation == journal["proposal"]["generation"]
                and state.checkpoint == journal["proposal"]["checkpoint"]
            ),
        )

    return cast(dict[str, Any], await operation(perform))
