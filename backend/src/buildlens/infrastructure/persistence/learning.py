"""Reconstruct retained records in native order. No execution, replay or workspace mutation."""

from typing import Any
from uuid import UUID

from sqlalchemy import select

from buildlens.application.tool_policy import Disclosure
from buildlens.application.tools import ToolError, screen_output
from buildlens.application.tracing import traced
from buildlens.domain.knowledge import Reference
from buildlens.domain.planning import Revision
from buildlens.domain.source import digest
from buildlens.infrastructure.persistence import agent_runtime as runtime
from buildlens.infrastructure.persistence import knowledge_schema as k
from buildlens.infrastructure.persistence import models as m
from buildlens.infrastructure.persistence.build_verification import SESSIONS
from buildlens.infrastructure.persistence.builds import EVENTS, RUNS, SqlAlchemyBuilds
from buildlens.infrastructure.persistence.project_memory import Data, Memory


class Learning(Memory):
    def roots(self, offset: int) -> list[Data]:
        roots = []
        for kind, table, owner in [
            ("build", RUNS, None),
            ("investigation", m.InvestigationRecord.__table__, None),
            ("plan", m.EngineeringRevisionRecord.__table__, "plan_id"),
            ("workflow", runtime.RUNS, None),
            ("verification", SESSIONS, "run_id"),
        ]:
            for row in self.s.execute(
                select(table.c.id, table.c.created_at, *([table.c[owner]] if owner else []))
                .where(table.c.project_id == self.project)
                .order_by(table.c.created_at.desc(), table.c.id)
                .offset(offset)
                .limit(20)
            ):
                roots.append(
                    dict(
                        kind=kind,
                        id=str(row.id),
                        parent=str(row[2]) if owner else None,
                        at=row.created_at.isoformat(),
                    )
                )
        return sorted(roots, key=lambda x: x["at"], reverse=True)

    @traced("learning.reconstruct")
    def reconstruct(self, root: Reference, save: bool = True) -> Data:
        timeline: list[Data] = []
        gaps = []
        links: list[Data] = []
        p = self.project

        def add(title: str, ref: Reference, summary: str, **values: Any) -> None:
            timeline.append(
                dict(title=title, ref=ref.model_dump(mode="json"), summary=summary, **values)
            )

        def investigation(r: Reference) -> None:
            w = self.resolve(r)
            record = self.s.get(m.InvestigationRecord, (p, r.id))
            if not record:
                raise ToolError("INVESTIGATION_UNAVAILABLE")
            state = record.state
            shareable = (
                bool(state["intent"].get("model_opt_in"))
                and all(
                    Disclosure.model_validate(item["disclosure"]).external()
                    for item in state.get("evidence", [])
                    if item.get("disclosure")
                )
                and all(item.get("disclosure") for item in state.get("evidence", []))
            )
            add(
                "Investigation",
                r,
                w.excerpt,
                basis=w.fingerprint,
                snapshot=str(record.snapshot_id),
                shareable=shareable,
                questions=state.get("questions", [])[:12],
            )
            for event in self.s.scalars(
                select(m.InvestigationEventRecord)
                .filter_by(project_id=p, run_id=r.id)
                .order_by(m.InvestigationEventRecord.sequence)
                .limit(64)
            ):
                add(
                    "Investigation event",
                    r,
                    str(event.payload.get("kind", event.payload.get("action", "Recorded step"))),
                    sequence=event.sequence,
                    at=event.created_at.isoformat(),
                )
            for h in state.get("hypotheses", [])[:12]:
                add(
                    "Hypothesis",
                    r,
                    h["prediction"],
                    interpretation=h["interpretation"],
                    refuter=h["refuter_or_gap"],
                    shareable=shareable,
                )
            for rid in state.get("receipts", [])[:32]:
                ref = Reference(kind="receipt", id=UUID(rid), snapshot=record.snapshot_id)
                try:
                    receipt = self.resolve(ref)
                except ToolError:
                    gaps.append("Receipt missing or invalid · " + rid)
                    continue
                add(
                    "Tool observation",
                    ref,
                    receipt.excerpt,
                    basis=receipt.fingerprint,
                    limits=receipt.limits,
                )
            if not state.get("report"):
                gaps.append("No final investigation report")

        def plan(r: Reference, selected: str | None = None) -> None:
            w = self.resolve(r)
            row = self.s.get(m.EngineeringRevisionRecord, (p, r.parent, r.id))
            if not row:
                raise ToolError("PLAN_UNAVAILABLE")
            value = Revision.model_validate(row.payload)
            plan_record = self.s.get(m.EngineeringPlanRecord, (p, r.parent))
            state = plan_record.state if plan_record else {}
            disclosures = state.get("disclosures", {})
            shareable = (
                value.visual is None
                and bool(value.receipts)
                and all(
                    str(i) in disclosures
                    and Disclosure.model_validate(disclosures[str(i)]).external()
                    for i in value.receipts
                )
                and all(
                    Disclosure.model_validate(d).external()
                    for d in state.get("import_disclosures", [])
                )
            )
            if value.visual:
                add(
                    "Visual coverage",
                    r,
                    "Local-only approved scope",
                    shareable=False,
                    coverage=value.visual.coverage,
                    obligations=list(value.visual.obligations),
                    classification="local_only",
                )
            for item in value.analysis[:100]:
                if item.get("tool") == "investigation_import":
                    rid = self.s.scalar(
                        select(m.InvestigationRecord.id)
                        .filter_by(project_id=p)
                        .where(
                            m.InvestigationRecord.state["report"]["integrity_digest"].astext
                            == str(item["report_digest"])
                        )
                        .limit(1)
                    )
                    if rid:
                        investigation(Reference(kind="investigation", id=rid))
                    else:
                        gaps.append("Imported investigation unavailable")
            add(
                "Plan objective",
                r,
                w.excerpt,
                basis=w.fingerprint,
                snapshot=str(value.intent.snapshot_id),
                shareable=shareable,
                assertions=[
                    dict(
                        text=a.text,
                        classification="imported hypothesis"
                        if a.text.startswith("Review conditional investigation:")
                        else "recorded intent"
                        if a.origin == "developer"
                        else "producer observation"
                        if a.origin == "producer"
                        else a.classification,
                        citations=a.evidence,
                    )
                    for a in value.assertions[:32]
                ],
                assumptions=value.draft.assumptions,
                checks=[c.model_dump() for c in value.checks[:16]],
                limits=value.gaps,
            )
            for strategy in value.draft.strategies:
                add(
                    "Selected strategy" if selected == strategy.id else "Proposed strategy",
                    r,
                    strategy.title,
                    recorded_rationale=strategy.rationale,
                    shareable=shareable,
                    strategy=strategy.id,
                    tasks=[
                        dict(id=t.id, title=t.title, depends=[d.task for d in t.prerequisites])
                        for t in strategy.tasks
                    ],
                    premises=[premise.model_dump(mode="json") for premise in strategy.premises],
                    tradeoffs=strategy.tradeoffs,
                    decisions=[d.question for d in strategy.decisions],
                    order=value.order.get(strategy.id, []),
                    changes=[c.description for c in strategy.changes],
                )
            for build_id in self.s.scalars(
                select(RUNS.c.id)
                .filter_by(project_id=p, plan_id=r.parent, revision_id=r.id)
                .limit(16)
            ):
                links.append(dict(kind="build", id=str(build_id)))

        def verification(r: Reference) -> None:
            w = self.resolve(r)
            row = self.s.execute(
                select(SESSIONS.c.state).filter_by(project_id=p, run_id=r.parent, id=r.id)
            ).one()
            raw = row.state
            report = raw.get("report") or {}
            add(
                "Verification",
                r,
                w.excerpt,
                **(
                    {"classification": "local_only"}
                    if any(c.get("parameters", {}).get("visual") for c in raw["checks"])
                    else {}
                ),
                basis=w.fingerprint,
                limits=w.limits,
                scope=raw["scope"],
                recorded_status=report.get("status"),
                obligations=report.get("obligations", [])[:32],
                receipt_count=len(raw["receipts"]),
                authenticated=w.basis == "verification",
                checks=[
                    dict(id=c["id"], assertion=c["assertion"], evidence_kind=c["evidence_kind"])
                    for c in raw["checks"][:32]
                ],
            )

        w = self.resolve(root)
        if root.kind == "investigation":
            investigation(root)
            inv = self.s.get(m.InvestigationRecord, (p, root.id))
            if inv and inv.state.get("report"):
                for row in self.s.execute(
                    select(m.EngineeringRevisionRecord.id, m.EngineeringRevisionRecord.plan_id)
                    .filter_by(project_id=p)
                    .where(
                        m.EngineeringRevisionRecord.payload["analysis"].contains(
                            [
                                dict(
                                    tool="investigation_import",
                                    report_digest=inv.state["report"]["integrity_digest"],
                                )
                            ]
                        )
                    )
                    .limit(16)
                ):
                    links.append(dict(kind="plan", id=str(row.id), parent=str(row.plan_id)))
        elif root.kind == "media":
            add(
                "Media admission",
                root,
                "Private imported evidence",
                shareable=False,
                basis=w.fingerprint,
                classification="local_only",
                limits=w.limits,
            )
        elif root.kind == "plan":
            plan(root)
        elif root.kind == "verification":
            verification(root)
            links.append(dict(kind="build", id=str(root.parent)))
        elif root.kind == "workflow":
            wf = runtime.WorkflowStore._row(self.s, p, root.id)["state"]
            add(
                "Workflow",
                root,
                w.excerpt,
                basis=w.fingerprint,
                definition=wf["spec"]["definition"],
            )
            for effect in self.s.execute(
                select(runtime.EFFECTS)
                .filter_by(project_id=p, workflow_id=root.id)
                .order_by(runtime.EFFECTS.c.step)
                .limit(64)
            ):
                if (
                    digest(effect.inputs) != effect.input_digest
                    or effect.result is not None
                    and digest(effect.result) != effect.result_digest
                ):
                    raise ToolError("WORKFLOW_INTEGRITY", "integrity_failed")
                add(
                    "Native effect",
                    root,
                    effect.status,
                    step=effect.step,
                    operation=str(effect.id),
                    result=effect.result_digest,
                )
            native = UUID(wf["spec"]["native_run"])
            if self.s.scalar(select(RUNS.c.id).filter_by(project_id=p, id=native)):
                links.append(dict(kind="build", id=str(native)))
            if self.s.get(m.InvestigationRecord, (p, native)):
                links.append(dict(kind="investigation", id=str(native)))
        elif root.kind == "build" and root.step is None:
            head = self.s.execute(select(RUNS).filter_by(project_id=p, id=root.id)).one()
            build = SqlAlchemyBuilds._decode(head.state, head.state_digest)
            g = build.grant
            revision = self.s.get(m.EngineeringRevisionRecord, (p, g.plan, g.revision))
            if not revision or revision.payload_digest != g.revision_digest:
                raise ToolError("BUILD_REVISION_MISMATCH", "integrity_failed")
            plan(Reference(kind="plan", id=g.revision, parent=g.plan), g.strategy)
            add(
                "Build grant",
                root,
                g.strategy,
                baseline=g.baseline,
                approval=str(g.approval) if g.approval else "legacy",
                basis=w.fingerprint,
            )
            previous = g.baseline
            generation = 0
            for row in self.s.execute(
                select(EVENTS)
                .filter_by(project_id=p, run_id=root.id)
                .order_by(EVENTS.c.generation)
                .limit(256)
            ):
                step = SqlAlchemyBuilds._decode(row.state, row.state_digest)
                if (
                    step.grant.run != root.id
                    or step.grant.project != p
                    or step.grant.revision_digest != g.revision_digest
                    or step.generation != row.generation
                ):
                    raise ToolError("BUILD_EVENT_INTEGRITY", "integrity_failed")
                details: Data = dict(
                    at=row.created_at.isoformat(),
                    basis=row.state_digest,
                    checkpoint=step.checkpoint,
                    task=step.active_task,
                )
                if step.agent and step.agent.decision and row.action == "agent_decided":
                    details["recorded_rationale"] = step.agent.decision.rationale
                if step.generation != generation + 1:
                    gaps.append("Non-contiguous build history")
                elif step.checkpoint != previous:
                    details["before"] = previous
                if step.generation == head.generation and row.state_digest != head.state_digest:
                    raise ToolError("BUILD_EVENT_HEAD_MISMATCH", "integrity_failed")
                generation = step.generation
                previous = step.checkpoint
                add(
                    row.action.replace("_", " ").capitalize(),
                    Reference(kind="build", id=root.id, step=generation),
                    step.status,
                    **details,
                )
            if generation != head.generation:
                gaps.append("History incomplete or longer than 256 events")
            for sid in self.s.scalars(
                select(SESSIONS.c.id)
                .filter_by(project_id=p, run_id=root.id)
                .order_by(SESSIONS.c.created_at, SESSIONS.c.id)
                .limit(32)
            ):
                verification(Reference(kind="verification", parent=root.id, id=sid))
            for wid in self.s.scalars(
                select(runtime.RUNS.c.id)
                .filter_by(project_id=p)
                .where(runtime.RUNS.c.state["spec"]["native_run"].astext == str(root.id))
                .limit(16)
            ):
                links.append(dict(kind="workflow", id=str(wid)))
        else:
            raise ToolError("UNSUPPORTED_LEARNING_ROOT", "invalid")
        screen_output(timeline)
        manifest = dict(root=root.model_dump(mode="json"), fingerprint=digest(timeline), gaps=gaps)
        mid = self.s.scalar(
            select(k.MANIFESTS.c.id).filter_by(project_id=p, fingerprint=digest(manifest)).limit(1)
        )
        if not mid and save:
            mid = self.put(k.MANIFESTS, manifest, root=str(root.id))
        explanations = []
        if mid:
            explanations = [
                self.row(k.EXPLANATIONS, eid).payload
                for eid in self.s.scalars(
                    select(k.EXPLANATIONS.c.id)
                    .filter_by(project_id=p, manifest=mid)
                    .order_by(k.EXPLANATIONS.c.created_at.desc())
                    .limit(8)
                )
            ]
        return dict(
            explanations=explanations,
            manifest=str(mid) if mid else None,
            timeline=timeline,
            gaps=gaps,
            links=links,
            qualification="Grouped by record and sequence. Order alone cannot prove causation.",
        )

    def reopen_manifest(self, mid: UUID) -> Data:
        row = self.row(k.MANIFESTS, mid)
        view = self.reconstruct(Reference.model_validate(row.payload["root"]), False)
        if digest(view["timeline"]) != row.payload["fingerprint"]:
            raise ToolError("LEARNING_HISTORY_CHANGED", "conflict")
        return view
