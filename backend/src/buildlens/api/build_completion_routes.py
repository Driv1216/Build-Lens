"""Owner-only verification, acceptance and direct application controls."""

from pathlib import Path
from time import monotonic
from typing import Annotated, Any, Literal, cast
from uuid import UUID, uuid4, uuid5

from fastapi import APIRouter, Query, Request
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
from buildlens.application.build_acceptance import acceptance
from buildlens.application.build_obligations import compile_obligations
from buildlens.application.build_verification import VerificationEngine
from buildlens.application.builds import BuildService
from buildlens.application.tools import ToolError, Work
from buildlens.domain.build_run import Application, BuildRun
from buildlens.domain.build_verification_session import VerificationSession
from buildlens.domain.build_workspace import Checkpoint
from buildlens.domain.repository_policy import RepositoryPolicy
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
    policy: RepositoryPolicy | None = None


class Acceptance(Contract):
    """What the owner answers before application: failing receipts by id, and partial evidence."""

    explanations: dict[UUID, Annotated[str, Field(max_length=1000)]] = Field(
        default_factory=dict, max_length=64
    )
    accept_partially_verified: bool = False


class ApplyRequest(Approval, Acceptance):
    verification: UUID
    quiescent: bool


class ApplicationRecovery(Contract):
    confirmation: str = Field(pattern=r"^[a-f0-9]{64}$")


class RecoveryPreview(Contract):
    action: Literal["complete", "restore"]


class RecoveryRequest(ApplicationRecovery, RecoveryPreview):
    request: UUID
    quiescent: bool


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
            policy=payload.policy,
        )
        return {
            "state": state.model_dump(mode="json"),
            "confirmation": state.approval_digest,
            "impact_basis": "Owner review of exact changed paths and approved encoded cases",
            "limits": "No general proof of absent dynamic effects or power-loss durability",
        }

    return cast(dict[str, Any], await operation(perform))


@router.get("/verifications")
async def list_verifications(
    request: Request,
    project: UUID,
    run: UUID,
    cursor: str | None = Query(default=None, max_length=400),
    limit: int = Query(default=20, ge=1, le=50),
) -> dict[str, object]:
    """Verification sessions of one Build, newest first, including failed and abandoned ones."""
    service(request)
    store = SqlAlchemyVerifications(request.app.state.session_factory)
    page = await operation(lambda: store.page(project, run, cursor, limit))
    return {"items": page.items, "cursor": page.cursor}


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
            project,
            run,
            session,
            payload.generation,
            payload.request,
            Work(monotonic() + request.app.state.settings.build_verification_timeout_seconds),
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
    request: Request,
    builds: BuildService,
    project: UUID,
    run: UUID,
    session: UUID,
    answers: Acceptance,
) -> tuple[BuildRun, Checkpoint, CheckoutApplication, dict[str, Any], list[dict[str, Any]]]:
    state = builds.store.get(project, run)
    builds.store.approved_revision(state.grant)
    verification = engine(request, builds)
    journal = SqlAlchemyVerifications(request.app.state.session_factory)
    evidence = journal.get(project, run, session)
    basis, blockers = acceptance(
        verification,
        evidence,
        journal.sessions_for(project, run),
        answers.explanations,
        answers.accept_partially_verified,
    )
    work = work_for(request)
    baseline = builds.checkpoints(run).open(state.grant.baseline, work)
    candidate = builds.checkpoints(run).open(state.checkpoint, work)
    application = checkout(request, project)
    preview = application.preview(state, baseline, candidate, evidence, basis)
    return state, candidate, application, preview, blockers


async def previewed(
    request: Request, project: UUID, run: UUID, session: UUID, answers: Acceptance
) -> dict[str, Any]:
    builds = service(request)

    def perform() -> dict[str, Any]:
        *_, preview, blockers = application_preview(request, builds, project, run, session, answers)
        # A blocked proposal is shown, but there is nothing the owner could confirm yet.
        confirmation = None if blockers else preview["confirmation"]
        return {**preview, "confirmation": confirmation, "blockers": blockers}

    return await operation(perform)


@router.get("/application/preview/{session}")
async def preview_application(
    request: Request, project: UUID, run: UUID, session: UUID
) -> dict[str, Any]:
    return await previewed(request, project, run, session, Acceptance())


@router.post("/application/preview/{session}")
async def preview_accepted_application(
    request: Request, project: UUID, run: UUID, session: UUID
) -> dict[str, Any]:
    return await previewed(request, project, run, session, await _body(request, Acceptance))


def scoped(application: CheckoutApplication, project: UUID, run: UUID, execution: UUID) -> Any:
    try:
        journal = application.inspect(execution)
    except FileNotFoundError:
        raise ToolError("APPLICATION_NOT_FOUND") from None
    if (
        journal["proposal"]["project"] != str(project)
        or journal["proposal"]["run"] != str(run)
        or not journal["proposal"]["contract"].startswith("checkout-acceptance.")
    ):
        raise ToolError("APPLICATION_SCOPE_CHANGED", "denied")
    return journal


def settle(
    request: Request, builds: BuildService, execution: UUID, journal: dict[str, Any]
) -> dict[str, Any]:
    """Close the run once its checkout change is established. The checkout is never undone here."""
    proposal = journal["proposal"]
    project, run = UUID(proposal["project"]), UUID(proposal["run"])
    status, code = builds.store.get(project, run).status, None
    if journal["status"] == "applied_under_quiescence":
        try:
            session = proposal.get("session")
            if session is None:
                # A v1 journal names the exact session state but not its id.
                store = SqlAlchemyVerifications(request.app.state.session_factory)
                session = next(
                    (
                        str(item.id)
                        for item in store.sessions_for(project, run)
                        if item.fingerprint == proposal["verification"]
                    ),
                    None,
                )
            if session is None:
                raise ToolError("APPLICATION_VERIFICATION_NOT_FOUND")
            status = builds.mark_applied(
                project,
                run,
                uuid5(execution, "applied"),
                Application(
                    execution=execution,
                    verification=UUID(session),
                    checkpoint=proposal["checkpoint"],
                    proposal=journal["confirmation"],
                    status=journal["status"],
                ),
            ).status
        except ToolError as error:
            code = error.code
    return {**journal, "build": {"status": status, **({"code": code} if code else {})}}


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
            return settle(request, builds, payload.request, retained)
        state, candidate, application, preview, blockers = application_preview(
            request, builds, project, run, payload.verification, payload
        )
        if blockers:
            raise ToolError(blockers[0]["code"], "denied")
        if state.generation != payload.generation:
            raise ToolError("APPLICATION_BUILD_CHANGED", "conflict")

        def current() -> bool:
            builds.store.approved_revision(state.grant)
            return bool(builds.store.get(project, run) == state)

        result = application.apply(
            payload.request, preview, candidate, payload.confirmation, payload.quiescent, current
        )
        return settle(request, builds, payload.request, result)

    return await operation(perform)


@router.get("/application/{execution}")
async def get_application(
    request: Request, project: UUID, run: UUID, execution: UUID
) -> dict[str, Any]:
    service(request)

    def perform() -> dict[str, Any]:
        journal = scoped(checkout(request, project), project, run, execution)
        return {"state": journal, "recovery_confirmation": digest(journal)}

    return await operation(perform)


def _applied_by(state: BuildRun, execution: UUID) -> bool:
    return state.application is not None and state.application.execution == execution


@router.post("/application/{execution}/recover")
async def recover_application(
    request: Request, project: UUID, run: UUID, execution: UUID
) -> dict[str, Any]:
    """Establish what an interrupted application left behind. Changes no checkout file."""
    builds = service(request)
    payload = await _body(request, ApplicationRecovery)

    def perform() -> dict[str, Any]:
        application = checkout(request, project)
        journal = scoped(application, project, run, execution)
        state = builds.store.get(project, run)
        if _applied_by(state, execution):
            return settle(request, builds, execution, journal)
        result = application.recover(
            execution,
            payload.confirmation,
            lambda: (
                builds.store.get(project, run) == state
                and state.generation == journal["proposal"]["generation"]
                and state.checkpoint == journal["proposal"]["checkpoint"]
            ),
        )
        return settle(request, builds, execution, result)

    return await operation(perform)


def recovery_basis(
    request: Request, builds: BuildService, project: UUID, run: UUID, execution: UUID
) -> tuple[CheckoutApplication, dict[str, Any], BuildRun, Checkpoint]:
    application = checkout(request, project)
    journal = scoped(application, project, run, execution)
    state = builds.store.get(project, run)
    if _applied_by(state, execution):
        raise ToolError("APPLICATION_RECOVERY_NOT_REQUIRED", "conflict")
    candidate = builds.checkpoints(run).open(journal["proposal"]["checkpoint"], work_for(request))
    return application, journal, state, candidate


@router.post("/application/{execution}/recovery/preview")
async def preview_recovery(
    request: Request, project: UUID, run: UUID, execution: UUID
) -> dict[str, Any]:
    """Show how to finish or undo a partial application from what the checkout holds now."""
    builds = service(request)
    payload = await _body(request, RecoveryPreview)

    def perform() -> dict[str, Any]:
        application, _, _, candidate = recovery_basis(request, builds, project, run, execution)
        return application.recovery_preview(execution, payload.action, candidate)

    return await operation(perform)


@router.post("/application/{execution}/recovery")
async def run_recovery(
    request: Request, project: UUID, run: UUID, execution: UUID
) -> dict[str, Any]:
    builds = service(request)
    payload = await _body(request, RecoveryRequest)

    def perform() -> dict[str, Any]:
        retained = scoped(checkout(request, project), project, run, execution)
        if any(
            item["execution"] == str(payload.request) for item in retained.get("recoveries", [])
        ):
            return settle(request, builds, execution, retained)
        application, journal, state, candidate = recovery_basis(
            request, builds, project, run, execution
        )

        def current() -> bool:
            if payload.action == "restore":
                # Undoing a partial change needs no live grant, so a cancelled run can be undone.
                return True
            builds.store.approved_revision(state.grant)
            return bool(
                builds.store.get(project, run) == state
                and state.status == "ready_for_verification"
                and state.generation == journal["proposal"]["generation"]
                and state.checkpoint == journal["proposal"]["checkpoint"]
            )

        preview = application.recovery_preview(execution, payload.action, candidate)
        result = application.recover_partial(
            payload.request, preview, candidate, payload.confirmation, payload.quiescent, current
        )
        return settle(request, builds, execution, result)

    return await operation(perform)
