from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from buildlens.application.tools import Scope, ToolError, screen_output
from buildlens.domain.build_run import BuildGrant
from buildlens.domain.knowledge import Inquiry
from buildlens.domain.planning import Revision, Strategy
from buildlens.domain.source import digest
from buildlens.domain.strategy_gate import Approval, gate
from buildlens.domain.tools import Receipt
from buildlens.infrastructure.persistence.knowledge_schema import APPROVALS, AUTH, EXCEPTIONS
from buildlens.infrastructure.persistence.models import (
    EngineeringApprovalRecord,
    EngineeringRevisionRecord,
    ToolReceiptRecord,
)
from buildlens.infrastructure.persistence.planning import _configure, _verify


def load(
    session: Session, project: UUID, plan: UUID, revision: UUID, *, lock: bool = False
) -> tuple[Revision, str]:
    _configure(session)
    row = session.get(EngineeringRevisionRecord, (project, plan, revision), with_for_update=lock)
    if not row or digest(row.payload) != row.payload_digest:
        raise ToolError("PLAN_INTEGRITY_FAILED", "integrity_failed")
    value = Revision.model_validate(row.payload)
    if value.id != revision or value.plan_id != plan or value.intent.snapshot_id != row.snapshot_id:
        raise ToolError("PLAN_SCOPE_INVALID", "integrity_failed")
    _verify(session, Scope(project, row.snapshot_id, "plan"), value.authority)
    if value.contract == "plan.v2":
        receipts = session.scalars(
            select(ToolReceiptRecord).where(
                ToolReceiptRecord.project_id == project, ToolReceiptRecord.id.in_(value.receipts)
            )
        )
        pending = set(value.receipt_digests)
        for retained in receipts:
            pending.discard(retained.id)
            r = Receipt.model_validate(retained.payload)
            if (
                r.invocation_id != retained.id
                or r.project_id != project
                or r.snapshot_id != retained.snapshot_id
                or r.integrity_digest != value.receipt_digests.get(retained.id)
                or r.integrity_digest
                and digest(r.model_dump(mode="json", exclude={"integrity_digest"}))
                != r.integrity_digest
            ):
                raise ToolError("PLAN_RECEIPT_INTEGRITY_FAILED", "integrity_failed")
        if pending:
            raise ToolError("PLAN_RECEIPT_UNAVAILABLE", "integrity_failed")
    return value, row.payload_digest


def evaluate(session: Session, project: UUID, value: Revision, choice: Strategy) -> dict[str, Any]:
    from buildlens.infrastructure.persistence.evidence import Evidence

    if value.visual:
        from buildlens.infrastructure.persistence.visual import authorize_coverage

        authorize_coverage(session, project, value, choice.id)
    db = Evidence(session, project)
    claims = {c.id: c for c in value.draft.claims}
    resolved = {}
    for premise in choice.premises:
        if not premise.observation or premise.claim not in claims:
            continue
        result = db.reopen(premise.observation)
        q = Inquiry.model_validate(result["statement"])
        statement = q.statement
        if not statement or len(statement.alternatives) != 1 or len(statement.alternatives[0]) != 1:
            raise ToolError("PLAN_ATOMIC_OBSERVATION_REQUIRED", "invalid")
        atom = statement.alternatives[0][0]
        if (
            atom.describe() != claims[premise.claim].text
            or atom.conditions
            or atom.quantifier != "one"
            or atom.scope != str(value.intent.snapshot_id)
            or any(
                r.snapshot != value.intent.snapshot_id
                or r.kind not in ("artifact", "symbol", "fact")
                for r in q.evidence
            )
        ):
            raise ToolError("PLAN_CLAIM_BINDING_INVALID", "invalid")
        resolved[premise.claim] = dict(
            status=result["assessment"]["status"]
            if result["freshness"] == "unchanged"
            else "stale",
            basis=result["assessment"]["basis"],
            observation=str(premise.observation),
        )
    report = gate(value, choice, resolved)
    if value.visual:
        report["visual"] = value.visual.model_dump(mode="json")
    return report


def binding(
    session: Session, project: UUID, plan: UUID, revision: UUID, strategy: str
) -> dict[str, Any]:
    row = session.execute(
        select(AUTH)
        .filter_by(project_id=project, plan=plan, revision=revision, strategy=strategy)
        .with_for_update(read=True)
    ).first()
    return {"approval": row.approval, "approval_generation": row.generation} if row else {}


def review(
    session: Session,
    project: UUID,
    plan: UUID,
    revision: UUID,
    strategy: str,
    decision: Approval | None = None,
) -> dict[str, Any]:
    value, fp = load(session, project, plan, revision, lock=True)
    if value.contract != "plan.v2":
        raise ToolError("LEGACY_REPUBLISH_REQUIRED", "conflict")
    choices = [s for s in value.draft.strategies if s.id == strategy]
    if len(choices) != 1:
        raise ToolError("STRATEGY_INVALID", "invalid")
    report = evaluate(session, project, value, choices[0])
    columns = dict(project_id=project, plan=plan, revision=revision, strategy=strategy)
    active = binding(session, project, plan, revision, strategy)
    result = dict(
        project=str(project),
        plan=str(plan),
        revision=str(revision),
        digest=fp,
        **report,
        generation=active.get("approval_generation", 0),
        current=str(active["approval"]) if active else None,
    )
    recorded: dict[str, str] = {}
    if active:
        prior = session.execute(
            select(APPROVALS).filter_by(**columns, id=active["approval"])
        ).first()
        if (
            not prior
            or digest(prior.payload) != prior.fingerprint
            or prior.payload["generation"] != active["approval_generation"]
        ):
            raise ToolError("APPROVAL_INTEGRITY_FAILED", "integrity_failed")
        for key, identifier in prior.payload["exceptions"].items():
            exception = session.execute(
                select(EXCEPTIONS).filter_by(**columns, id=UUID(identifier))
            ).first()
            if (
                not exception
                or digest(exception.payload) != exception.fingerprint
                or exception.payload["approval"] != str(active["approval"])
                or exception.payload["claim"] != key
            ):
                raise ToolError("EXCEPTION_INTEGRITY_FAILED", "integrity_failed")
            recorded[key] = exception.payload["reason"]
        result["binding_current"] = prior.payload["report"] == digest(report)
    result["recorded_exceptions"] = recorded
    result["review"] = digest(result)
    if decision is None:
        return result
    if decision.review != result["review"]:
        raise ToolError("STALE_STRATEGY_REVIEW", "conflict")
    if (
        report["invalid"]
        or set(decision.exceptions) != set(report["blockers"])
        or any(not 1 <= len(x.strip()) <= 1000 for x in decision.exceptions.values())
    ):
        raise ToolError("MATERIAL_CLAIM_EXCEPTION_REQUIRED", "denied")
    screen_output(decision.model_dump(mode="json"))
    generation = result["generation"] + 1
    approval = uuid4()
    exceptions = {}
    for key, reason in decision.exceptions.items():
        eid = uuid4()
        payload = dict(
            claim=key,
            reason=reason,
            review=decision.review,
            approval=str(approval),
            actor="local_operator",
        )
        session.execute(
            EXCEPTIONS.insert().values(
                **columns, id=eid, payload=payload, fingerprint=digest(payload)
            )
        )
        exceptions[key] = str(eid)
    record = dict(
        report=digest(report),
        revision_digest=fp,
        review=decision.review,
        generation=generation,
        exceptions=exceptions,
        actor="local_operator",
    )
    session.execute(
        APPROVALS.insert().values(
            **columns, id=approval, payload=record, fingerprint=digest(record)
        )
    )
    session.execute(
        insert(AUTH)
        .values(**columns, approval=approval, generation=generation)
        .on_conflict_do_update(
            index_elements=list(AUTH.primary_key),
            set_=dict(approval=approval, generation=generation),
        )
    )
    return dict(
        approval=str(approval), generation=generation, strategy=strategy, exceptions=exceptions
    )


def approved(session: Session, g: BuildGrant) -> Revision:
    value, fp = load(session, g.project, g.plan, g.revision)
    error = ToolError("BUILD_APPROVED_REVISION_REQUIRED", "denied")
    if fp != g.revision_digest:
        raise error
    if value.contract == "plan.v1":
        old = session.get(EngineeringApprovalRecord, (g.project, g.plan, g.revision))
        if not old or old.revision_digest != fp or g.approval or g.approval_generation:
            raise error
        return value
    if (
        value.visual
        and value.visual.mode == "diagnostic"
        and (g.scope.effects or g.scope.paths or g.scope.directories)
    ):
        raise ToolError("DIAGNOSTIC_READ_ONLY", "denied")
    active = binding(session, g.project, g.plan, g.revision, g.strategy)
    if active != dict(approval=g.approval, approval_generation=g.approval_generation):
        raise error
    cols = dict(project_id=g.project, plan=g.plan, revision=g.revision, strategy=g.strategy)
    row = session.execute(select(APPROVALS).filter_by(**cols, id=g.approval)).first()
    choices = [s for s in value.draft.strategies if s.id == g.strategy]
    if not row or len(choices) != 1 or digest(row.payload) != row.fingerprint:
        raise error
    record = row.payload
    report = evaluate(session, g.project, value, choices[0])
    if (
        record["revision_digest"] != fp
        or record["generation"] != g.approval_generation
        or record["report"] != digest(report)
        or set(record["exceptions"]) != set(report["blockers"])
        or report["invalid"]
    ):
        raise error
    for key, eid in record["exceptions"].items():
        item = session.execute(select(EXCEPTIONS).filter_by(**cols, id=UUID(eid))).first()
        if (
            not item
            or digest(item.payload) != item.fingerprint
            or item.payload["approval"] != str(g.approval)
            or item.payload["claim"] != key
            or item.payload["review"] != record["review"]
        ):
            raise error
    return value
