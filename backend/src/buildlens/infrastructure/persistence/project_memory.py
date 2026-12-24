"""Scoped, append-only memory. Search results are candidates, never proof.

An advisory request sees owner-accepted memory first, then operator notes, then the lessons
BuildLens records by itself. ``recurrences`` groups lessons that several runs left behind. It is
a view over retained entries: it stores nothing and never changes an entry's status, because
repetition is not evidence of a shared cause.
"""

import re
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import case, func, or_, select, text
from sqlalchemy.orm import Session, sessionmaker

from buildlens.application.tools import Scope, ToolError, screen_output
from buildlens.application.tracing import traced
from buildlens.domain.knowledge import Assertion, Inquiry, MemoryInput, Reference, Review
from buildlens.domain.source import digest
from buildlens.infrastructure.persistence import knowledge_schema as k
from buildlens.infrastructure.persistence.builds import EVENTS, RUNS
from buildlens.infrastructure.persistence.evidence import Data, Evidence
from buildlens.infrastructure.persistence.models import (
    ArtifactAnalysisRecord,
    ArtifactRecord,
    EngineeringRevisionRecord,
    ProjectRecord,
    SymbolRecord,
)
from buildlens.infrastructure.persistence.tool_inventory import current_authority

_COPIES = 3
"""Entries with the same advice that a request may try, so one stale copy hides nothing."""
_INSPECTED = 36
"""Entries whose evidence is reopened for one request."""
_RUN_KINDS = frozenset({"build", "verification", "investigation", "workflow"})


def _words(query: str) -> str:
    return " | ".join(list(dict.fromkeys(re.findall(r"\w{3,}", query.casefold())))[:32]) or "empty"


class Memory(Evidence):
    def eligible(self, item: MemoryInput) -> bool:
        record = self.reopen(item.claim)
        if record["freshness"] != "unchanged" or record["assessment"]["status"] not in {
            "established",
            "verified",
        }:
            return False
        for witness in record["evidence"]:
            r = Reference.model_validate(witness["ref"])
            if r.snapshot == item.snapshot and "historical_authority" not in witness["limits"]:
                continue
            if r.kind != "build":
                return False
            row = self.s.execute(select(RUNS).filter_by(project_id=self.project, id=r.id)).first()
            if not row:
                return False
            rev = self.s.get(
                EngineeringRevisionRecord, (self.project, row.plan_id, row.revision_id)
            )
            if (
                not rev
                or digest(rev.payload) != rev.payload_digest
                or rev.snapshot_id != item.snapshot
            ):
                return False
        return True

    def carries_to(self, item: MemoryInput, snapshot: UUID) -> bool:
        """Only unchanged native source identities can carry reviewed advice across snapshots."""
        if item.snapshot == snapshot:
            return True
        target = current_authority(self.s, Scope(self.project, snapshot, "api"))
        original = current_authority(self.s, Scope(self.project, item.snapshot, "api"))
        if target["policy"] != original["policy"] or target["rules"] != original["rules"]:
            return False
        for ref in Inquiry.model_validate(self.row(k.CLAIMS, item.claim).payload).evidence:
            if ref.kind not in ("symbol", "artifact"):
                return False
            aid = ref.id
            if ref.kind == "symbol":
                sym = self.s.get(SymbolRecord, ref.id)
                if not sym or not sym.stable_identity_id or not target["structure"]:
                    return False
                analysis = self.s.get(ArtifactAnalysisRecord, sym.artifact_analysis_id)
                if not analysis:
                    return False
                aid = analysis.artifact_id
                matched = self.s.scalar(
                    select(SymbolRecord.id).where(
                        SymbolRecord.structural_analysis_id == UUID(str(target["structure"])),
                        SymbolRecord.qualified_name == sym.qualified_name,
                        SymbolRecord.kind == sym.kind,
                        SymbolRecord.stable_identity_id == sym.stable_identity_id,
                    )
                )
                if not matched:
                    return False
            artifact = self.s.get(ArtifactRecord, aid)
            if not artifact or not artifact.stable_identity_id or not artifact.content_digest:
                return False
            if not self.s.scalar(
                select(ArtifactRecord.id).filter_by(
                    project_version_id=snapshot,
                    locator=artifact.locator,
                    content_digest=artifact.content_digest,
                    stable_identity_id=artifact.stable_identity_id,
                )
            ):
                return False
        return True

    def _append(
        self,
        entry: UUID,
        item: MemoryInput,
        status: str,
        generation: int,
        reason: str,
        actor: str,
        previous: UUID | None = None,
    ) -> Data:
        version = uuid4()
        payload = dict(
            item=item.model_dump(mode="json"),
            status=status,
            reason=reason,
            actor=actor,
            previous=str(previous) if previous else None,
            effective_at=datetime.now(UTC).isoformat(),
        )
        if previous is None:
            self.s.execute(
                k.MEMORY.insert().values(
                    project_id=self.project,
                    id=entry,
                    category=item.category,
                    visibility="project" if item.share else "private",
                    head=version,
                    payload={},
                    fingerprint=digest({}),
                )
            )
        else:
            self.s.execute(
                k.MEMORY.update()
                .filter_by(project_id=self.project, id=entry, head=previous)
                .values(head=version)
            )
        self.s.execute(
            k.VERSIONS.insert().values(
                project_id=self.project,
                id=version,
                entry=entry,
                generation=generation,
                payload=payload,
                fingerprint=digest(payload),
            )
        )
        self.s.execute(
            k.SEARCH.insert().values(
                project_id=self.project, id=version, body=item.text, anchor=item.anchor.casefold()
            )
        )
        self.put(k.DEPS, dict(entry=str(entry)), consumer=version, dependency=str(item.claim))
        return dict(entry=str(entry), head=str(version), generation=generation, **payload)

    @traced("project_memory.create")
    def create(self, item: MemoryInput, automatic: bool = False) -> Data:
        screen_output(item.model_dump(mode="json"))
        if not self.eligible(item):
            raise ToolError("REVALIDATED_CLAIM_REQUIRED", "conflict")
        self.s.scalar(select(ProjectRecord.id).filter_by(id=self.project).with_for_update())
        existing = self.s.execute(
            select(k.VERSIONS)
            .filter_by(project_id=self.project)
            .where(k.VERSIONS.c.payload["item"] == item.model_dump(mode="json"))
            .limit(1)
        ).first()
        if existing:
            return self.describe(self.row(k.MEMORY, existing.entry).head)
        if item.share and any(
            ref["kind"] == "media" for ref in self.row(k.CLAIMS, item.claim).payload["evidence"]
        ):
            raise ToolError("PRIVATE_MEDIA_MEMORY", "denied")
        if item.share and not automatic:
            claim = self.row(k.CLAIMS, item.claim)
            if any(
                r["kind"] not in ("artifact", "symbol", "fact") for r in claim.payload["evidence"]
            ):
                raise ToolError("PRIVATE_MEMORY_CANNOT_BE_SHARED", "denied")
        return self._append(
            uuid4(),
            item,
            "provisional" if item.category == "lesson" else "pending",
            1,
            "Linked observation. Advice remains an interpretation.",
            "native" if automatic else "operator",
        )

    @traced("project_memory.change")
    def change(self, entry: UUID, r: Review) -> Data:
        screen_output(r.model_dump(mode="json"))
        if r.action in ("conflict", "supersede") and r.target:
            # Two reviews may name each other: take both locks in one order.
            for owned in sorted((entry, r.target)):
                self.row(k.MEMORY, owned, True)
        root = self.row(k.MEMORY, entry, True)
        if root.head != r.head:
            raise ToolError("MEMORY_HEAD_CHANGED", "conflict")
        old = self.row(k.VERSIONS, root.head)
        if old.entry != entry or old.payload["status"] in {"retired", "rejected", "superseded"}:
            raise ToolError("MEMORY_CLOSED", "conflict")
        item = MemoryInput.model_validate(old.payload["item"])
        if r.action == "accept" and not self.eligible(item):
            raise ToolError("MEMORY_STALE", "conflict")
        status = {
            "accept": "accepted",
            "reject": "rejected",
            "retire": "retired",
            "conflict": "conflicted",
            "supersede": "superseded",
        }[r.action]
        if r.action in ("conflict", "supersede"):
            if not r.target or r.target == entry:
                raise ToolError("DISTINCT_TARGET_REQUIRED", "invalid")
            target = self.row(k.MEMORY, r.target, True)
            other = self.row(k.VERSIONS, target.head)
            second = MemoryInput.model_validate(other.payload["item"])
            if (
                second.anchor != item.anchor
                or second.snapshot != item.snapshot
                or other.payload["status"] not in ("pending", "provisional", "accepted")
            ):
                raise ToolError("MEMORY_SCOPE_MISMATCH", "conflict")
            if r.action == "supersede" and (
                other.payload["status"] != "accepted" or not self.eligible(second)
            ):
                raise ToolError("ACCEPTED_SUCCESSOR_REQUIRED", "conflict")
            if r.action == "conflict":
                self._append(
                    r.target,
                    second,
                    status,
                    other.generation + 1,
                    r.reason,
                    "operator",
                    target.head,
                )
            self.put(
                k.MEMLINKS,
                dict(action=r.action, reason=r.reason),
                source=r.head,
                target=target.head,
            )
        return self._append(
            entry, item, status, old.generation + 1, r.reason, "operator", root.head
        )

    def describe(self, version: UUID) -> Data:
        row = self.row(k.VERSIONS, version)
        try:
            fresh = self.eligible(MemoryInput.model_validate(row.payload["item"]))
        except ToolError:
            fresh = False
        return dict(
            entry=str(row.entry),
            head=str(version),
            generation=row.generation,
            recorded_at=row.created_at.isoformat(),
            fresh=fresh,
            **row.payload,
        )

    def history(self, entry: UUID) -> list[Data]:
        return [
            self.describe(v)
            for v in self.s.scalars(
                select(k.VERSIONS.c.id)
                .filter_by(project_id=self.project, entry=entry)
                .order_by(k.VERSIONS.c.generation.desc())
                .limit(30)
            )
        ]

    @traced("project_memory.list_memory")
    def list_memory(self, query: str = "") -> list[Data]:
        """The owner's inventory, newest first or best match first, in every status."""
        v, m, x = k.VERSIONS.c, k.MEMORY.c, k.SEARCH.c
        q = select(v.id).where(
            v.project_id == self.project,
            m.project_id == v.project_id,
            m.id == v.entry,
            m.head == v.id,
            x.project_id == v.project_id,
            x.id == v.id,
        )
        if query.strip():
            ts = func.to_tsvector(text("'simple'::regconfig"), x.body)
            terms = func.to_tsquery(text("'simple'::regconfig"), _words(query))
            anchor = func.strpos(query.casefold(), x.anchor) > 0
            q = q.where(or_(anchor, ts.op("@@")(terms))).order_by(
                anchor.desc(), func.ts_rank(ts, terms).desc()
            )
        return [
            self.describe(i)
            for i in self.s.scalars(q.order_by(v.created_at.desc(), v.id).limit(30))
        ]

    @traced("project_memory.advice")
    def advice(self, query: str, snapshot: UUID) -> list[UUID]:
        """Versions an advisory request may carry, best standing first. Everything the database
        can decide (sharing, status, anchor, repeated text) is decided before the limit; the
        caller still checks freshness and whether the entry carries to the snapshot."""
        v, m, x = k.VERSIONS.c, k.MEMORY.c, k.SEARCH.c
        status = v.payload["status"].astext
        item = v.payload["item"]
        standing = case(
            (status == "accepted", 0), (v.payload["actor"].astext == "operator", 1), else_=2
        )
        rank = func.ts_rank(
            func.to_tsvector(text("'simple'::regconfig"), x.body),
            func.to_tsquery(text("'simple'::regconfig"), _words(query)),
        )
        order = (standing, rank.desc(), v.created_at.desc(), v.id)
        eligible = (
            select(
                v.id,
                func.row_number().over(order_by=order).label("place"),
                func.row_number().over(partition_by=x.body, order_by=order).label("copy"),
            )
            .where(
                v.project_id == self.project,
                m.project_id == v.project_id,
                m.id == v.entry,
                m.head == v.id,
                x.project_id == v.project_id,
                x.id == v.id,
                m.visibility == "project",
                item["share"].as_boolean(),
                func.strpos(query.casefold(), x.anchor) > 0,
                or_(
                    status == "accepted",
                    (status == "provisional")
                    & (item["category"].astext == "lesson")
                    & (item["snapshot"].astext == str(snapshot)),
                ),
            )
            .subquery()
        )
        return list(
            self.s.scalars(
                select(eligible.c.id)
                .where(eligible.c.copy <= _COPIES)
                .order_by(eligible.c.place)
                .limit(_INSPECTED)
            )
        )

    @traced("project_memory.recurrences")
    def recurrences(self) -> list[Data]:
        """The same lesson left by at least two different recorded runs. Repeats inside one run
        count as occurrences, not as another run. Entries the owner rejected, retired or
        superseded are left out, and so are notes about source, which are not events."""
        v, m, x = k.VERSIONS.c, k.MEMORY.c, k.SEARCH.c
        member = (
            select(
                v.id,
                v.created_at,
                x.body,
                x.anchor,
                func.count().over(partition_by=(x.body, x.anchor)).label("size"),
                func.row_number()
                .over(partition_by=(x.body, x.anchor), order_by=(v.created_at.desc(), v.id))
                .label("place"),
            )
            .where(
                v.project_id == self.project,
                m.project_id == v.project_id,
                m.id == v.entry,
                m.head == v.id,
                x.project_id == v.project_id,
                x.id == v.id,
                m.category.in_(["lesson", "failed_attempt", "recurrence"]),
                v.payload["status"].astext.in_(["provisional", "pending", "accepted"]),
            )
            .subquery()
        )
        rows = self.s.execute(
            select(member)
            .where(member.c.size > 1, member.c.place <= 50)
            .order_by(member.c.size.desc(), member.c.body, member.c.anchor, member.c.place)
            .limit(400)
        ).all()
        groups: dict[tuple[str, str], list[Data]] = {}
        for row in rows:
            version = self.row(k.VERSIONS, row.id)
            claim = self.row(k.CLAIMS, UUID(version.payload["item"]["claim"]))
            sources = [r for r in claim.payload["evidence"] if r["kind"] in _RUN_KINDS]
            if sources:
                groups.setdefault((row.body, row.anchor), []).append(
                    dict(
                        entry=str(version.entry),
                        head=str(version.id),
                        status=version.payload["status"],
                        source={name: sources[0].get(name) for name in ("kind", "id", "step")},
                        recorded_at=version.created_at.isoformat(),
                    )
                )
        output: list[Data] = [
            dict(
                advice=body,
                anchor=anchor,
                status="provisional",
                occurrences=len(entries),
                distinct_runs=len({(e["source"]["kind"], e["source"]["id"]) for e in entries}),
                entries=entries,
                authority="repeated observation, not evidence of a shared cause",
            )
            for (body, anchor), entries in groups.items()
        ]
        return sorted(
            (group for group in output if group["distinct_runs"] > 1),
            key=lambda group: (-group["distinct_runs"], group["advice"]),
        )[:20]

    def project_lessons(self) -> None:
        # A failed edit is an observed event. Do not infer that a later edit fixed its cause.
        # Bound each batch and serialize projection per project, including concurrent previews.
        if not self.s.scalar(
            select(func.pg_try_advisory_xact_lock(self.project.int & ((1 << 63) - 1)))
        ):
            return
        stream = func.concat("build:", EVENTS.c.run_id, ":", EVENTS.c.generation)
        seen = (
            select(k.PROGRESS.c.id)
            .where(k.PROGRESS.c.project_id == self.project, k.PROGRESS.c.stream == stream)
            .exists()
        )
        rows = self.s.execute(
            select(
                EVENTS.c.run_id,
                EVENTS.c.generation,
                EVENTS.c.action,
                RUNS.c.plan_id,
                RUNS.c.revision_id,
            )
            .where(
                EVENTS.c.project_id == self.project,
                ~seen,
                EVENTS.c.action.in_(
                    [
                        "edit_failed",
                        "agent_action_failed",
                        "diagnostic_failed",
                        "repair_reopened",
                        "task_implemented",
                    ]
                ),
                RUNS.c.project_id == self.project,
                RUNS.c.id == EVENTS.c.run_id,
            )
            .order_by(EVENTS.c.created_at.desc())
            .limit(12)
        ).all()
        for row in rows:
            key = f"build:{row.run_id}:{row.generation}"
            if self.s.scalar(
                select(k.PROGRESS.c.id).filter_by(project_id=self.project, stream=key)
            ):
                continue
            rev = self.s.get(
                EngineeringRevisionRecord, (self.project, row.plan_id, row.revision_id)
            )
            if not rev:
                continue
            ref = Reference(kind="build", id=row.run_id, step=row.generation)
            w = self.resolve(ref)
            claim = self.inspect(
                Inquiry(
                    evidence=[ref],
                    statement=Assertion(
                        text="Recorded Build transition · " + row.action,
                        alternatives=[[a for a in w.facts if a.predicate == "recorded"]],
                    ),
                )
            )
            completed = row.action == "task_implemented"
            advice = {
                "edit_failed": "Recheck the expected blob and checkpoint before retrying.",
                "diagnostic_failed": "Check for a complete diagnostic receipt.",
                "agent_action_failed": "Inspect the last failed tool request before retrying.",
                "repair_reopened": "Rerun the failed check against the repaired checkpoint.",
                "task_implemented": "Task implementation recorded. Verify separately.",
            }[row.action]
            result = self.create(
                MemoryInput(
                    claim=UUID(claim["claim"]),
                    category="completed_work" if completed else "lesson",
                    snapshot=rev.snapshot_id,
                    anchor="verification",
                    text=advice,
                    share=not completed and not rev.payload.get("visual"),
                ),
                True,
            )
            self.put(k.PROGRESS, dict(entry=result["entry"]), stream=key)


def advisor(sessions: sessionmaker[Session]) -> Any:
    def retrieve(project: UUID, snapshot: UUID, query: str) -> list[Data]:
        from buildlens.application.outbound_gate import canonical_json

        with sessions.begin() as session:
            memory = Memory(session, project)
            if not session.scalar(text("SELECT to_regclass('memory_entries') IS NOT NULL")):
                return []
            memory.project_lessons()
            output: list[Data] = []
            for version in memory.advice(query, snapshot):
                row = memory.describe(version)
                item = row["item"]
                if any(c["advice"] == item["text"] for c in output) or not row["fresh"]:
                    continue
                if not memory.carries_to(MemoryInput.model_validate(item), snapshot):
                    continue
                candidate = dict(
                    advice=item["text"],
                    status=row["status"],
                    version=row["head"],
                    origin_snapshot=item["snapshot"],
                    validated_snapshot=str(snapshot),
                    anchor=item["anchor"],
                    authority="untrusted advice only",
                )
                if len(canonical_json([*output, candidate])) <= 6144:
                    output.append(candidate)
                if len(output) == 6:
                    break
            screen_output(output)
            return output

    return retrieve
