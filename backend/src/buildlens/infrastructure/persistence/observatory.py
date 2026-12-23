"""Scoped immutable evidence, fenced work heads, and diagnostic retention."""

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4, uuid5

from sqlalchemy import Table, delete, exists, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from buildlens.application.tools import ToolError
from buildlens.domain.build_verification import ExecutionReceipt
from buildlens.domain.knowledge import Reference
from buildlens.domain.source import digest
from buildlens.infrastructure.persistence import agent_runtime as runtime
from buildlens.infrastructure.persistence import observability_schema as db
from buildlens.infrastructure.persistence.build_verification import (
    EVENTS,
    RECEIPTS,
    SqlAlchemyVerifications,
)
from buildlens.infrastructure.persistence.learning import Learning

Data = dict[str, Any]


class Records:
    def __init__(self, session: Session, project: UUID):
        self.s, self.project = session, project

    def query(self, table: Table) -> Any:
        return select(table).where(table.c.project_id == self.project)

    def get(self, table: Table, key: UUID, lock: bool = False) -> Any:
        query = self.query(table).where(table.c.id == key)
        row = self.s.execute(query.with_for_update() if lock else query).one_or_none()
        if not row:
            raise ToolError("RECORD_NOT_FOUND")
        if digest(row.payload) != row.fingerprint:
            raise ToolError("RECORD_INTEGRITY", "integrity_failed")
        return row

    def put(self, table: Table, data: Data, key: UUID | None = None, **fields: Any) -> UUID:
        key = key or uuid4()
        fingerprint = digest(data)
        added = self.s.scalar(
            insert(table)
            .values(
                project_id=self.project, id=key, payload=data, fingerprint=fingerprint, **fields
            )
            .on_conflict_do_nothing()
            .returning(table.c.id)
        )
        if added is None:
            row = self.get(table, key)
            if row.fingerprint != fingerprint or any(
                row._mapping[k] != v for k, v in fields.items()
            ):
                raise ToolError("IDEMPOTENCY_CONFLICT", "conflict")
        return key

    def advance(self, table: Table, row: Any, state: str, **values: Any) -> None:
        if table not in (db.EXPERIMENTS, db.TRIALS, db.EXPORTS):
            raise ToolError("IMMUTABLE_RECORD", "denied")
        data = {**row.payload, **values, "state": state}
        changed = self.s.scalar(
            update(table)
            .where(
                table.c.project_id == self.project,
                table.c.id == row.id,
                table.c.fingerprint == row.fingerprint,
                table.c.state == row.state,
            )
            .values(state=state, payload=data, fingerprint=digest(data))
            .returning(table.c.id)
        )
        if changed is None:
            raise ToolError("STALE_RECORD", "conflict")

    def pin(self, key: UUID, reason: str) -> None:
        self.get(db.TRACES, key, True)
        self.put(db.PINS, {"reason": reason}, uuid5(key, reason), trace=key, reason=reason)

    def trace(self, data: Data) -> UUID:
        key = UUID(data["trace_id"])
        operation = next(
            (s["operation"] for s in data["spans"] if s["parent"]),
            data.get("root", {}).get("kind", "request"),
        )
        self.put(db.TRACES, data, key, source=data["source"], operation=operation)
        refs = {
            (e["attributes"]["kind"], e["attributes"]["id"])
            for e in data["events"]
            if e["kind"] == "reference"
        }
        if data["source"] == "observed":
            refs.add(("episode", str(key)))
        if refs:
            self.s.execute(
                insert(db.ANCHORS)
                .values(
                    [
                        dict(
                            project_id=self.project,
                            id=uuid5(key, kind + native),
                            trace=key,
                            kind=kind,
                            native=native,
                            payload={},
                            fingerprint=digest({}),
                        )
                        for kind, native in sorted(refs)
                    ]
                )
                .on_conflict_do_nothing()
            )
        return key

    def retention(self, days: int, confirmation: str | None) -> Data:
        t, p = db.TRACES.c, db.PINS.c
        cutoff = datetime.now(UTC) - timedelta(days=days)
        query = (
            select(t.id, t.fingerprint)
            .where(
                t.project_id == self.project,
                t.created_at < cutoff,
                ~exists().where(p.project_id == self.project, p.trace == t.id),
            )
            .order_by(t.created_at, t.id)
            .limit(100)
        )
        rows = self.s.execute(query.with_for_update() if confirmation else query).all()
        keys = [key for key, _ in rows]
        token = digest([str(self.project), days, [(str(k), f) for k, f in rows]])
        if confirmation:
            if confirmation != token:
                raise ToolError("RETENTION_SELECTION_CHANGED", "conflict")
            for table, column in ((db.ANCHORS, db.ANCHORS.c.trace), (db.TRACES, t.id)):
                self.s.execute(
                    delete(table).where(table.c.project_id == self.project, column.in_(keys))
                )
        return dict(days=days, selected=len(keys), digest=token, removed=bool(confirmation))

    def history(self, ref: Reference, authenticate: Any) -> UUID:
        learning = Learning(self.s, self.project, authenticate)
        if ref.kind in {"workflow", "build", "verification", "investigation", "plan"}:
            view = learning.reconstruct(ref, save=False)
        else:
            witness = learning.resolve(ref)
            view = dict(
                timeline=[
                    dict(title=ref.kind, ref=ref.model_dump(mode="json"), basis=witness.fingerprint)
                ],
                gaps=witness.limits,
                links=[],
            )
        events: list[Data] = []
        gaps = [
            "historical_projection",
            "bounded_native_view",
            "durations_unknown",
            "provider_usage_unknown",
            "execution_parentage_unknown",
        ]
        if view["gaps"]:
            gaps.append("native_gaps")
        for row in view["timeline"][:512]:
            # Keep native order, without inventing execution intervals or copying rationale.
            source = row["ref"]
            events.append(
                dict(
                    kind="reference",
                    span=None,
                    offset_ns=None,
                    attributes={
                        **source,
                        "relation": "native_record",
                        "record_type": row["title"],
                        "record_digest": digest(row),
                        **{
                            k: row[k]
                            for k in (
                                "basis",
                                "at",
                                "step",
                                "sequence",
                                "checkpoint",
                                "authenticated",
                                "recorded_status",
                                "receipt_count",
                            )
                            if k in row
                        },
                        **(
                            {
                                "delivery": row["summary"],
                                "settlement": "unknown",
                                "operation": row["operation"],
                                "result": row["result"],
                            }
                            if row["title"] == "Native effect"
                            else {}
                        ),
                    },
                )
            )
        if len(view["timeline"]) > 512:
            gaps.append("native_timeline_truncated")
        if ref.kind == "verification":
            generations = self.s.execute(
                select(EVENTS)
                .filter_by(project_id=self.project, run_id=ref.parent, session_id=ref.id)
                .order_by(EVENTS.c.generation)
                .limit(257)
            )
            previous = 0
            for index, step in enumerate(generations):
                if index == 256:
                    gaps.append("verification_events_truncated")
                    break
                verified = SqlAlchemyVerifications._decode(step.state, step.state_digest)
                if (
                    verified.run != ref.parent
                    or verified.project != self.project
                    or verified.id != ref.id
                    or verified.generation != step.generation
                ):
                    raise ToolError("VERIFICATION_HISTORY_INTEGRITY", "integrity_failed")
                if step.generation != previous + 1:
                    gaps.append("non_contiguous_generation")
                previous = step.generation
                events.append(
                    dict(
                        kind="reference",
                        span=None,
                        offset_ns=None,
                        attributes=dict(
                            kind="request",
                            id=str(step.request_id),
                            relation="control",
                            generation=previous,
                            recorded_status=verified.status,
                            checkpoint=verified.scope.checkpoint,
                            at=step.created_at.isoformat(),
                            record_digest=step.state_digest,
                            command_digest=step.command_digest,
                        ),
                    )
                )
            receipts = self.s.execute(
                select(RECEIPTS)
                .filter_by(project_id=self.project, run_id=ref.parent, session_id=ref.id)
                .order_by(RECEIPTS.c.created_at, RECEIPTS.c.id)
                .limit(257)
            )
            for index, entry in enumerate(receipts):
                if index == 256:
                    gaps.append("receipt_history_truncated")
                    break
                receipt = ExecutionReceipt.model_validate(entry.payload)
                if (
                    digest(entry.payload) != entry.payload_digest
                    or receipt.id != entry.id
                    or receipt.scope.run != ref.parent
                    or receipt.scope.project != self.project
                ):
                    raise ToolError("RECEIPT_INTEGRITY", "integrity_failed")
                authenticated = authenticate(receipt) if authenticate else None
                if authenticated is not True and "unauthenticated_receipts" not in gaps:
                    gaps.append("unauthenticated_receipts")
                events.append(
                    dict(
                        kind="reference",
                        span=None,
                        offset_ns=None,
                        attributes=dict(
                            kind="execution_receipt",
                            id=str(entry.id),
                            relation="evidence",
                            recorded_outcome=receipt.outcome,
                            termination=receipt.termination,
                            authenticated=authenticated,
                            evidence_kind=receipt.evidence_kind,
                            record_digest=entry.payload_digest,
                            at=entry.created_at.isoformat(),
                            checkpoint=receipt.scope.checkpoint,
                            check=receipt.check,
                        ),
                    )
                )
        if ref.kind == "workflow":
            for table, order, kind in [
                (runtime.EVENTS, runtime.EVENTS.c.cursor, "cursor"),
                (runtime.DECISIONS, runtime.DECISIONS.c.id, "decision"),
            ]:
                rows = self.s.execute(
                    select(table)
                    .filter_by(project_id=self.project, workflow_id=ref.id)
                    .order_by(order)
                    .limit(129)
                )
                for i, entry in enumerate(rows):
                    if i == 128:
                        gaps.append(kind + "_truncated")
                        break
                    if kind == "decision" and digest(entry.payload) != entry.payload_digest:
                        raise ToolError("DECISION_INTEGRITY", "integrity_failed")
                    events.append(
                        dict(
                            kind=kind,
                            span=None,
                            offset_ns=None,
                            attributes={
                                "key": str(entry._mapping[order]),
                                "record_digest": digest(entry.payload),
                            },
                        )
                    )
        data = dict(
            schema="native.v1",
            source="historical",
            started=None,
            status=None,
            root=ref.model_dump(mode="json"),
            spans=[],
            events=events,
            gaps=gaps,
            links=view["links"],
            native_gap_count=len(view["gaps"]),
            lost=None,
        )
        if ref.kind == "media" or any(
            row.get("classification") == "local_only" for row in view["timeline"]
        ):
            data["disclosure"] = dict(classification="local_only", dependencies=[str(ref.id)])
        data["trace_id"] = uuid5(self.project, digest(data)).hex
        return self.trace(data)
