"""Resolve only native, scoped identifiers. Persist links and fingerprints, never source copies."""

from __future__ import annotations

from collections.abc import Callable
from hashlib import sha256
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import Table, or_, select
from sqlalchemy.orm import Session, sessionmaker

from buildlens.application.tools import Scope, ToolError, active_scope, screen_output
from buildlens.application.tracing import traced
from buildlens.domain.build_verification import ExecutionReceipt
from buildlens.domain.build_verification import assess as verify
from buildlens.domain.investigation import Checkpoint
from buildlens.domain.knowledge import (
    Atom,
    Inquiry,
    Reference,
    Witness,
    assess,
    evaluate,
    qualify_text,
)
from buildlens.domain.planning import Revision
from buildlens.domain.source import digest
from buildlens.domain.tools import Receipt
from buildlens.infrastructure.persistence import knowledge_schema as k
from buildlens.infrastructure.persistence import models as m
from buildlens.infrastructure.persistence.agent_runtime import WorkflowStore
from buildlens.infrastructure.persistence.build_verification import (
    RECEIPTS,
    SESSIONS,
    SqlAlchemyVerifications,
)
from buildlens.infrastructure.persistence.builds import EVENTS, RUNS, SqlAlchemyBuilds
from buildlens.infrastructure.persistence.planning import _configure
from buildlens.infrastructure.persistence.tool_inventory import current_authority

Data = dict[str, Any]


class Evidence:
    def __init__(
        self,
        session: Session,
        project: UUID,
        authenticate: Callable[[ExecutionReceipt], bool] | None = None,
    ):
        _configure(session)
        self.s = session
        self.project = project
        self.authenticate = authenticate

    def put(self, table: Table, data: Data, **fields: Any) -> UUID:
        identifier = uuid4()
        self.s.execute(
            table.insert().values(
                project_id=self.project,
                id=identifier,
                payload=data,
                fingerprint=digest(data),
                **fields,
            )
        )
        return identifier

    def row(self, table: Table, identifier: UUID, lock: bool = False) -> Any:
        q = select(table).filter_by(project_id=self.project, id=identifier)
        row = self.s.execute(q.with_for_update() if lock else q).first()
        if not row:
            raise ToolError("KNOWLEDGE_RECORD_UNAVAILABLE")
        if digest(row.payload) != row.fingerprint:
            raise ToolError("KNOWLEDGE_INTEGRITY", "integrity_failed")
        return row

    def search(self, snapshot: UUID, query: str) -> list[Reference]:
        authority = current_authority(self.s, Scope(self.project, snapshot, "api"))
        token = query.strip()[:240]
        if not token:
            return []
        symbol = m.SymbolRecord
        artifact = m.ArtifactRecord
        result: list[Reference] = []
        if authority["structure"]:
            result.extend(
                Reference(kind="symbol", snapshot=snapshot, id=i)
                for i in self.s.scalars(
                    select(symbol.id)
                    .where(
                        symbol.structural_analysis_id == UUID(str(authority["structure"])),
                        or_(
                            symbol.qualified_name.icontains(token, autoescape=True),
                            symbol.name == token,
                        ),
                    )
                    .order_by(symbol.qualified_name, symbol.id)
                    .limit(8)
                )
            )
        result.extend(
            Reference(kind="artifact", snapshot=snapshot, id=i)
            for i in self.s.scalars(
                select(artifact.id)
                .where(
                    artifact.project_version_id == snapshot,
                    artifact.locator.icontains(token, autoescape=True),
                )
                .order_by(artifact.locator, artifact.id)
                .limit(8)
            )
        )
        return result

    def resolve(self, r: Reference) -> Witness:
        missing = ToolError("EVIDENCE_UNAVAILABLE")
        corrupt = ToolError("EVIDENCE_INTEGRITY", "integrity_failed")
        p = self.project
        scope = str(r.snapshot or r.id)
        auth: Data = {}
        root = str(r.id)
        facts: list[Atom] = []
        excerpt = ""
        limits = []
        source: Any = None
        basis: Any = "native"
        if r.snapshot:
            auth = current_authority(self.s, Scope(p, r.snapshot, "api"))

        def add(subject: str, predicate: Any, value: str) -> None:
            if 0 < len(value) <= 2048 and 0 < len(subject) <= 512:
                facts.append(Atom(subject=subject, predicate=predicate, value=value, scope=scope))

        if r.kind in {"artifact", "symbol", "chunk", "fact"}:
            if r.kind == "fact":
                fact = self.s.get(m.SemanticFactRecord, r.id)
                if not fact or str(fact.catalog_run_id) != auth["catalog"]:
                    raise missing
                from buildlens.infrastructure.persistence.semantic import (
                    SqlAlchemySemanticCatalogStore,
                    _fact,
                )

                if not r.snapshot:
                    raise missing
                token = active_scope.set(Scope(p, r.snapshot, "api"))
                try:
                    catalog = SqlAlchemySemanticCatalogStore(sessionmaker(bind=self.s.connection()))
                    if catalog.verify_facts([_fact(fact)]).get(fact.fact_digest) != "verified":
                        raise corrupt
                finally:
                    active_scope.reset(token)
                excerpt = fact.rendered_text[:1800]
                source = [fact.fact_digest, fact.source_refs, fact.derived, fact.rendered_text]
                add(fact.subject_entity_key, "fact", fact.fact_kind)
                root = "catalog:" + str(fact.catalog_run_id)
            else:
                aid = r.id
                if r.kind == "symbol":
                    symbol = self.s.get(m.SymbolRecord, r.id)
                    if not symbol or str(symbol.structural_analysis_id) != auth["structure"]:
                        raise missing
                    analysis = self.s.get(m.ArtifactAnalysisRecord, symbol.artifact_analysis_id)
                    if (
                        not analysis
                        or analysis.structural_analysis_id != symbol.structural_analysis_id
                    ):
                        raise corrupt
                    aid = analysis.artifact_id
                    add(analysis.locator, "declares", symbol.qualified_name)
                    excerpt = (
                        f"{symbol.kind} {symbol.qualified_name} "
                        f"· lines {symbol.start_line}–{symbol.end_line}"
                    )
                if r.kind == "chunk":
                    chunk = self.s.get(m.ChunkRecord, r.id)
                    if not chunk:
                        raise missing
                    processing = self.s.get(
                        m.ArtifactProcessingRecord, chunk.artifact_processing_id
                    )
                    if not processing or str(processing.processing_run_id) != auth["processing"]:
                        raise missing
                    if sha256(chunk.content.encode()).hexdigest() != chunk.content_hash:
                        raise corrupt
                    aid = processing.artifact_id
                    excerpt = chunk.content[:1800]
                    add(processing.locator, "contains", chunk.content)
                    source = chunk.content_hash
                artifact = self.s.get(m.ArtifactRecord, aid)
                if not artifact or artifact.project_version_id != r.snapshot:
                    raise missing
                root = "source:" + str(artifact.stable_identity_id or aid)
                source = [source, artifact.content_digest, artifact.locator]
                excerpt = artifact.locator + " " + excerpt
                add(artifact.locator, "present", "inventory")
            limits.append("snapshot_only")
        elif r.kind == "media":
            from buildlens.infrastructure.persistence.media import revision

            media = revision(self.s, p, r.id)
            source = digest(media)
            basis = "capture"
            limits.extend(["private_local_only", "imported_not_source"])
            # Only an opaque binding can accompany a separately established native claim.
            excerpt = "Private media attachment"
        elif r.kind == "receipt":
            receipt = self.s.get(m.ToolReceiptRecord, (p, r.id))
            if not receipt or receipt.snapshot_id != r.snapshot:
                raise missing
            value = Receipt.model_validate(receipt.payload)
            source = value.model_dump(mode="json", exclude={"integrity_digest"})
            if (
                value.project_id != p
                or value.invocation_id != r.id
                or value.snapshot_id != r.snapshot
                or digest(source) != value.integrity_digest
            ):
                raise corrupt
            if any(auth.get(key) != val for key, val in value.authority.items()):
                limits.append("historical_authority")
            add(root, "outcome", value.outcome)
            root = str(value.producing_attempt_id or r.id)
            excerpt = value.name + " · " + value.outcome
            limits.extend(value.gaps)
        elif r.kind == "plan":
            plan = self.s.get(m.EngineeringRevisionRecord, (p, r.parent, r.id))
            if not plan:
                raise missing
            rev = Revision.model_validate(plan.payload)
            if (
                digest(plan.payload) != plan.payload_digest
                or rev.id != r.id
                or rev.plan_id != r.parent
            ):
                raise corrupt
            source = plan.payload_digest
            excerpt = rev.intent.objective
            for choice in rev.draft.strategies:
                add(root, "recorded", choice.id)
            limits.append("proposal_only")
        elif r.kind == "investigation":
            inv = self.s.get(m.InvestigationRecord, (p, r.id))
            if not inv:
                raise missing
            state = Checkpoint.model_validate(inv.state)
            report = state.report
            if (
                state.project != p
                or state.id != r.id
                or report
                and (
                    report.run != r.id
                    or digest(report.model_dump(mode="json", exclude={"integrity_digest"}))
                    != report.integrity_digest
                )
            ):
                raise corrupt
            source = digest(inv.state)
            add(root, "status", state.status)
            excerpt = state.intent.question
            limits.append("hypotheses_are_interpretations")
        elif r.kind == "build":
            query = (
                select(RUNS).filter_by(project_id=p, id=r.id)
                if r.step is None
                else select(EVENTS).filter_by(project_id=p, run_id=r.id, generation=r.step)
            )
            row = self.s.execute(query).first()
            if not row:
                raise missing
            build = SqlAlchemyBuilds._decode(row.state, row.state_digest)
            if (
                build.grant.project != p
                or build.grant.run != r.id
                or build.generation != row.generation
            ):
                raise corrupt
            source = [row.state_digest, row.action if r.step is not None else None]
            scope = f"{r.id}@{row.generation}"
            add(root, "status", build.status)
            add(root, "strategy", build.grant.strategy)
            if r.step is not None:
                add(root, "recorded", row.action)
            for task in build.tasks:
                if task.status == "implemented":
                    add(task.id, "implemented", str(task.checkpoint))
            excerpt = f"{build.status} · {build.checkpoint}"
            limits.append("implementation_does_not_establish_correctness")
        elif r.kind == "verification":
            row = self.s.execute(
                select(SESSIONS).filter_by(project_id=p, id=r.id, run_id=r.parent)
            ).first()
            if not row:
                raise missing
            v = SqlAlchemyVerifications._decode(row.state, row.state_digest)
            if (
                (v.project, v.run, v.id) != (p, r.parent, r.id)
                or v.scope.project != p
                or v.scope.run != v.run
            ):
                raise corrupt
            source = row.state_digest
            scope = str(v.id) + "@" + v.scope.checkpoint
            excerpt = v.status
            add(str(v.id), "status", v.status)
            receipts = {
                row.id: row
                for row in self.s.execute(
                    select(RECEIPTS)
                    .filter_by(project_id=p, run_id=v.run, session_id=v.id)
                    .where(RECEIPTS.c.id.in_([r.id for r in v.receipts]))
                )
            }
            for receipt_item in v.receipts:
                native = receipts.get(receipt_item.id)
                if native and (
                    digest(native.payload) != native.payload_digest
                    or native.payload != receipt_item.model_dump(mode="json")
                ):
                    raise corrupt
            if (
                len(receipts) == len(v.receipts)
                and v.report
                and self.authenticate
                and all(self.authenticate(item) for item in v.receipts)
            ):
                checked = verify(
                    v.scope, v.obligations, v.checks, v.receipts, self.authenticate, v.terms
                )
                if checked != v.report:
                    raise corrupt
                basis = "verification"
                for verdict in checked.obligations:
                    add(verdict.obligation, "outcome", verdict.outcome)
                excerpt = checked.status
            else:
                limits.append("report_not_reauthenticated")
        else:
            workflow = WorkflowStore._row(self.s, p, r.id)
            source = workflow["state_digest"]
            add(root, "status", workflow["state"]["status"])
            excerpt = workflow["state"]["phase"]
        screen_output(excerpt)
        fp = digest(
            [
                r.model_dump(mode="json"),
                source,
                auth,
                excerpt,
                [f.model_dump(mode="json") for f in facts],
                basis,
            ]
        )
        return Witness(
            ref=r,
            root=root,
            fingerprint=fp,
            facts=facts,
            excerpt=excerpt[:2000],
            authority=auth,
            basis=basis,
            limits=limits,
        )

    @traced("evidence.inspect")
    def inspect(self, q: Inquiry, save: bool = True) -> Data:
        screen_output(q.model_dump(mode="json"))
        pool = [self.resolve(r) for r in q.evidence]
        result: Data = dict(evidence=[w.model_dump(mode="json") for w in pool])
        statement = q.statement
        if statement is None:
            return result
        evaluation = assess(statement, pool)
        evaluation["text_assessment"] = qualify_text(statement.text, [w.excerpt for w in pool])
        result["assessment"] = evaluation
        if save:
            claim = self.put(
                k.CLAIMS,
                q.model_dump(mode="json"),
                subject=statement.alternatives[0][0].subject,
                origin="operator",
            )
            aid = self.put(k.ASSESS, evaluation, claim=claim)
            if sum(map(len, statement.alternatives)) > 1:
                for group_index, atoms in enumerate(statement.alternatives):
                    for position, atom in enumerate(atoms):
                        child = self.put(
                            k.CLAIMS,
                            dict(atom=atom.model_dump(mode="json")),
                            subject=atom.subject,
                            origin="decomposition",
                        )
                        self.put(
                            k.RELATIONS,
                            dict(alternative=group_index, position=position),
                            ancestor=claim,
                            child=child,
                        )
            for w in pool:
                ref = self.put(
                    k.REFS,
                    dict(ref=w.ref.model_dump(mode="json"), basis=w.fingerprint),
                    kind=w.ref.kind,
                    native_key=str(w.ref.id),
                )
                roles = sorted(
                    {
                        key
                        for group in statement.alternatives
                        for atom in group
                        for item in [evaluate(atom, [w])]
                        for key in ("support", "refute")
                        if w.root in item[key]
                    }
                )
                self.put(
                    k.LINKS,
                    dict(root=w.root, roles=roles),
                    assessment=aid,
                    reference=ref,
                    role="+".join(roles) or "context",
                )
                self.put(
                    k.DEPS,
                    dict(fingerprint=w.fingerprint),
                    consumer=claim,
                    dependency=str(w.ref.snapshot or w.ref.id),
                )
            result.update(claim=str(claim), assessment_id=str(aid))
        return result

    def reopen(self, claim: UUID) -> Data:
        row = self.row(k.CLAIMS, claim)
        if row.origin == "decomposition":
            raise ToolError("OPEN_PARENT_CLAIM", "invalid")
        q = Inquiry.model_validate(row.payload)
        assessment = self.s.scalar(
            select(k.ASSESS.c.id).filter_by(project_id=self.project, claim=claim)
        )
        if not assessment:
            raise ToolError("CLAIM_ASSESSMENT_MISSING")
        previous = self.row(k.ASSESS, assessment).payload
        result = self.inspect(q, False)
        result.update(
            original=previous,
            freshness="unchanged" if previous == result["assessment"] else "changed",
            statement=q.model_dump(mode="json"),
        )
        return result
