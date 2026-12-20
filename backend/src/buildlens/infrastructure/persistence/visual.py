"""Private reference approval and immutable Plan attachment publication."""

from hashlib import sha256
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import text
from sqlalchemy.orm import Session

from buildlens.application.plan_state import PlanState
from buildlens.application.tools import Scope, ToolError
from buildlens.application.visual_coverage import Coverage
from buildlens.domain.planning import Draft, Intent, Revision, Strategy, Task
from buildlens.domain.source import digest
from buildlens.infrastructure.persistence.media import blob, checked, put, revision
from buildlens.infrastructure.persistence.models import (
    EngineeringPlanRecord,
    EngineeringRevisionRecord,
)
from buildlens.infrastructure.persistence.tool_inventory import current_authority


def reference(s: Session, p: UUID, key: UUID) -> dict[str, Any]:
    row = s.execute(
        text("""SELECT payload,fingerprint,revoked_at FROM visual_references
        WHERE project_id=:p AND id=:id FOR SHARE"""),
        dict(p=p, id=key),
    ).first()
    if not row or row.revoked_at:
        raise ToolError("VISUAL_REFERENCE_NOT_CURRENT", "denied")
    result = checked(row)
    info = revision(s, p, UUID(result["revision"]))
    if info["purpose"] not in {"design", "specification"} or result["project"] != str(p):
        raise ToolError("VISUAL_REFERENCE_CHANGED", "denied")
    return result


def approve(s: Session, p: UUID, key: UUID, page: int, confirmation: str | None) -> dict[str, Any]:
    info = revision(s, p, key)
    if info["purpose"] not in {"design", "specification"} or page < 1:
        raise ToolError("VISUAL_INTENT_REQUIRED", "denied")
    data = blob(s, p, key, page)
    payload = dict(
        project=str(p),
        revision=str(key),
        page=page,
        sha=sha256(data).hexdigest(),
        disclosure=info["disclosure"],
        purpose=info["purpose"],
        actor="local_operator",
    )
    review = digest(payload)
    if confirmation is None:
        return dict(intent=payload, confirmation=review)
    if review != confirmation:
        raise ToolError("VISUAL_INTENT_CHANGED", "conflict")
    identity = uuid4()
    put(s, "visual_references", p, identity, payload, revision=key)
    return dict(id=str(identity), fingerprint=review)


def authorize_coverage(s: Session, p: UUID, value: Revision, strategy: str) -> Coverage | None:
    if not value.visual:
        return None
    row = s.execute(
        text("""SELECT payload,fingerprint FROM visual_coverage
        WHERE project_id=:p AND plan=:plan AND revision=:id"""),
        dict(p=p, plan=value.plan_id, id=value.id),
    ).first()
    manifest: Coverage = Coverage.model_validate(checked(row))
    if (
        value.contract != "plan.v2"
        or manifest.attachment() != value.visual
        or strategy != manifest.strategy
        or value.intent.snapshot_id != manifest.snapshot
    ):
        raise ToolError("VISUAL_AUTHORITY_CHANGED", "denied")
    for case in manifest.predicates:
        if digest(reference(s, p, case.reference)) != case.reference_digest:
            raise ToolError("VISUAL_REFERENCE_CHANGED", "denied")
    return manifest


def publish(
    s: Session, p: UUID, coverage: Coverage, plan: UUID | None, parent: UUID | None
) -> dict[str, Any]:
    from buildlens.infrastructure.persistence.strategy_gate import load

    key = uuid4()
    if coverage.diagnostic_job:
        if plan or parent or coverage.strategy != "diagnostic":
            raise ToolError("DIAGNOSTIC_STRATEGY_REQUIRED", "invalid")
        plan = uuid4()
        intent = Intent(
            snapshot_id=coverage.snapshot,
            objective="Observe the sealed synthetic fixture without editing",
        )
        authority = current_authority(s, Scope(p, coverage.snapshot, "api"), lock=True)
        draft = Draft(
            strategies=[
                Strategy(
                    id="diagnostic",
                    title="Read-only diagnosis",
                    rationale="One approved synthetic scenario, no edit authority.",
                    tasks=[
                        Task(id="observe", title="Observe sealed baseline", phase="implementation")
                    ],
                )
            ]
        )
        state = PlanState(
            id=plan,
            project=p,
            intent=intent,
            input_digest=digest(intent.model_dump(mode="json")),
            generation=key,
            parent=key,
            status="published",
            expires_at=0,
            authority=authority,
            draft=draft,
        )
        s.add(EngineeringPlanRecord(project_id=p, id=plan, state=state.model_dump(mode="json")))
        s.flush()
        value = Revision(
            contract="plan.v2",
            projection_contract="projection.v2",
            plan_id=plan,
            id=key,
            intent=intent,
            authority=authority,
            evidence=[],
            analysis=[],
            receipts=[],
            draft=draft,
            obligations=[],
            assertions=[],
            order={"diagnostic": ["observe"]},
            checks=[],
            gaps=[],
            completeness="qualified",
            analytical_validity="qualified",
            visual=coverage.attachment(),
        )
    else:
        if not plan or not parent:
            raise ToolError("PUBLISHED_PLAN_REQUIRED", "invalid")
        head = s.get(EngineeringPlanRecord, (p, plan), with_for_update=True)
        prior, _ = load(s, p, plan, parent, lock=True)
        if (
            prior.contract != "plan.v2"
            or coverage.strategy not in prior.order
            or prior.visual
            and prior.visual.mode == "diagnostic"
        ):
            raise ToolError("VISUAL_PLAN_INVALID", "denied")
        if (
            not head
            or head.state.get("parent") != str(parent)
            or head.state["status"] != "published"
        ):
            raise ToolError("PLAN_PARENT_CHANGED", "conflict")
        head.state = {**head.state, "parent": str(key), "publication_request": str(key)}
        value = prior.model_copy(update=dict(id=key, parent=parent, visual=coverage.attachment()))
    payload = value.model_dump(mode="json")
    s.add(
        EngineeringRevisionRecord(
            project_id=p,
            plan_id=plan,
            id=key,
            snapshot_id=coverage.snapshot,
            payload=payload,
            payload_digest=digest(payload),
        )
    )
    s.flush()
    put(s, "visual_coverage", p, uuid4(), coverage.model_dump(mode="json"), plan=plan, revision=key)
    authorize_coverage(s, p, value, coverage.strategy)
    return dict(
        plan=str(plan),
        revision=str(key),
        revision_digest=digest(payload),
        strategy=coverage.strategy,
        attachment=coverage.attachment().model_dump(mode="json"),
    )


def observe(
    s: Session,
    p: UUID,
    run: UUID,
    snapshot: UUID,
    job: Any,
    result: dict[str, Any],
    predicate: Any = None,
) -> dict[str, Any]:
    from buildlens.application.visual_comparison import frame, measure
    from buildlens.domain.build_verification import VerificationScope

    scope = VerificationScope.model_validate(result["scope"])
    if (
        scope.project != p
        or scope.run != run
        or scope.input_manifest != scope.checkpoint
        or scope.input_manifest != result.get("input_manifest")
        or scope.environment != result.get("environment")
        or job.model_dump(mode="json") != result.get("job")
    ):
        raise ToolError("VISUAL_SOURCE_CHANGED", "integrity_failed")
    f, png = frame(job, result)
    v = job.scenario.visual
    expected = None
    dependencies = [f.digest, job.fingerprint, result["scope"]["checkpoint"]]
    if predicate:
        approved = reference(s, p, predicate.reference)
        if predicate.reference_digest != digest(approved):
            raise ToolError("VISUAL_REFERENCE_CHANGED", "denied")
        expected = blob(s, p, UUID(approved["revision"]), approved["page"])
        if sha256(expected).hexdigest() != approved["sha"]:
            raise ToolError("VISUAL_REFERENCE_CHANGED", "integrity_failed")
        dependencies.extend(approved["disclosure"]["dependencies"])
    measurement = measure(v, f, png, expected, predicate)
    identity = UUID(result["execution"])
    disclosure = dict(classification="local_only", dependencies=sorted(set(dependencies)))
    payload = dict(
        job=job.fingerprint,
        target=digest(
            next(
                a.locator.model_dump(mode="json") for a in job.scenario.actions if a.id == v.target
            )
        ),
        journey=digest([a.model_dump(mode="json", exclude={"id"}) for a in job.scenario.actions]),
        snapshot=str(snapshot),
        scope=result["scope"],
        frame=f.model_dump(mode="json", exclude={"data"}),
        profile=v.model_dump(mode="json"),
        disclosure=disclosure,
        audit=digest(result),
    )
    put(s, "visual_observations", p, identity, payload, run=run, capture=png)
    measurement.update(disclosure=disclosure, observation=str(identity))
    put(s, "visual_measurements", p, identity, measurement, observation=identity)
    return measurement
