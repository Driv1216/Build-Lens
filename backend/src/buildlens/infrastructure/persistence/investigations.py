"""PostgreSQL-time leases, monotone fencing, CAS checkpoints and atomic send admission."""

from datetime import datetime, timedelta
from typing import Any, cast
from uuid import UUID, uuid4, uuid5

from sqlalchemy import func, select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session, sessionmaker

from buildlens.application.tools import Scope, ToolError, screen_output
from buildlens.application.tracing import reservation_transition, traced
from buildlens.domain.investigation import Checkpoint
from buildlens.domain.source import digest
from buildlens.domain.tools import Json
from buildlens.infrastructure.persistence.models import (
    InvestigationDiagnosticRecord as Diagnostic,
)
from buildlens.infrastructure.persistence.models import (
    InvestigationEventRecord as Event,
)
from buildlens.infrastructure.persistence.models import (
    InvestigationLeaseRecord as Lease,
)
from buildlens.infrastructure.persistence.models import (
    InvestigationPreviewRecord as Preview,
)
from buildlens.infrastructure.persistence.models import (
    InvestigationRecord as Run,
)
from buildlens.infrastructure.persistence.models import (
    ProjectRecord,
)
from buildlens.infrastructure.persistence.tool_inventory import current_authority

TERMINAL = {"completed", "cancelled", "stale"}


def configure(session: Session) -> None:
    from buildlens.infrastructure.persistence.work_meter import control_rows

    control_rows.set({"rows": 0})
    session.execute(text("SET LOCAL statement_timeout = '1500ms'"))
    session.execute(text("SET LOCAL lock_timeout = '500ms'"))


class Investigations:
    def __init__(self, sessions: sessionmaker[Session]) -> None:
        self.sessions = sessions

    @staticmethod
    def _row(session: Session, project: UUID, run: UUID, lock: bool = False) -> Run:
        query = select(Run).where(Run.project_id == project, Run.id == run)
        row = session.scalar(query.with_for_update() if lock else query)
        if row is None:
            raise ToolError("INVESTIGATION_NOT_FOUND")
        return cast(Run, row)

    @staticmethod
    def _state(row: Run) -> Checkpoint:
        return cast(Checkpoint, Checkpoint.model_validate(row.state))

    @staticmethod
    def _payload(state: Checkpoint) -> dict[str, Any]:
        value = state.model_dump(mode="json")
        screen_output(value)
        if len(state.model_dump_json().encode()) > state.effective_profile.projection_bytes:
            raise ToolError("INVESTIGATION_PROJECTION_LIMIT")
        return cast(dict[str, Any], value)

    @staticmethod
    def _authorities(session: Session, state: Checkpoint) -> None:
        session.scalar(
            select(ProjectRecord.id)
            .where(ProjectRecord.id == state.project)
            .with_for_update(read=True)
        )
        for snapshot, expected in state.authorities.items():
            actual = current_authority(
                session, Scope(state.project, UUID(snapshot), "investigator"), lock=True
            )
            if actual != expected:
                raise ToolError("INVESTIGATION_AUTHORITY_CHANGED", "conflict")

    @staticmethod
    def _lease(session: Session, project: UUID) -> Lease:
        session.execute(insert(Lease).values(project_id=project, fence=0).on_conflict_do_nothing())
        return cast(
            Lease,
            session.scalar(select(Lease).where(Lease.project_id == project).with_for_update()),
        )

    @staticmethod
    def _duplicate(session: Session, state: Checkpoint, request: UUID, command: str) -> bool:
        event = session.scalar(
            select(Event).where(
                Event.project_id == state.project,
                Event.run_id == state.id,
                Event.request_id == request,
            )
        )
        if event is None:
            return False
        if event.payload.get("command") != command:
            raise ToolError("INVESTIGATION_IDEMPOTENCY_CONFLICT", "conflict")
        return True

    def _write(
        self,
        session: Session,
        row: Run,
        state: Checkpoint,
        request: UUID,
        command: str,
        details: Json | None = None,
    ) -> Checkpoint:
        from buildlens.infrastructure.persistence.work_meter import control_rows

        # One fixed, bounded bookkeeping transaction is one store batch. Its
        # actual selected metadata rows join the same run ledger as native reads.
        tally = control_rows.get()
        limits = state.effective_profile.work_limits()
        for key, amount in {"store_batches": 1, "rows": (tally or {}).get("rows", 0)}.items():
            if state.usage.get(key, 0) + amount > limits[key]:
                raise ToolError("WORK_LIMIT_" + key.upper())
            state.usage[key] = state.usage.get(key, 0) + amount
        if state.report is not None:
            state.report.usage = dict(state.usage)
            state.report.integrity_digest = digest(
                state.report.model_dump(mode="json", exclude={"integrity_digest"})
            )
        state.checkpoint += 1
        row.state = self._payload(state)
        session.add(
            Event(
                project_id=state.project,
                run_id=state.id,
                sequence=state.checkpoint,
                request_id=request,
                payload={"version": 1, "command": command, "fence": state.fence, **(details or {})},
            )
        )
        if state.pending is not None:
            session.execute(
                insert(Preview)
                .values(
                    project_id=state.project,
                    run_id=state.id,
                    id=state.pending.id,
                    payload=state.pending.model_dump(mode="json"),
                )
                .on_conflict_do_update(
                    index_elements=[Preview.project_id, Preview.run_id, Preview.id],
                    set_={"payload": state.pending.model_dump(mode="json")},
                )
            )
        return cast(Checkpoint, state.model_copy(deep=True))

    def create(self, state: Checkpoint) -> Checkpoint:
        with self.sessions.begin() as session:
            configure(session)
            self._authorities(session, state)
            from buildlens.infrastructure.persistence.work_meter import control_rows

            tally = control_rows.get()
            state.usage["store_batches"] = state.usage.get("store_batches", 0) + 1
            state.usage["rows"] = state.usage.get("rows", 0) + (tally or {}).get("rows", 0) + 1
            session.execute(
                insert(Run)
                .values(
                    project_id=state.project,
                    id=state.id,
                    snapshot_id=state.intent.snapshot_id,
                    state=self._payload(state),
                )
                .on_conflict_do_nothing()
            )
            existing = self._state(self._row(session, state.project, state.id))
            if existing.input_digest != state.input_digest:
                raise ToolError("INVESTIGATION_IDEMPOTENCY_CONFLICT", "conflict")
            return existing

    def get(self, project: UUID, run: UUID) -> Checkpoint:
        with self.sessions() as session:
            configure(session)
            return self._state(self._row(session, project, run))

    def list_runs(self, project: UUID, limit: int = 30) -> list[Json]:
        with self.sessions() as session:
            configure(session)
            if session.get(ProjectRecord, project) is None:
                raise ToolError("PROJECT_NOT_FOUND")
            rows = session.execute(
                select(
                    Run.id,
                    Run.state["intent"]["question"].as_string(),
                    Run.state["status"].as_string(),
                    Run.state["checkpoint"].as_integer(),
                )
                .where(Run.project_id == project)
                .order_by(Run.created_at.desc(), Run.id)
                .limit(limit)
            )
            return [
                {"id": str(key), "question": question, "status": status, "checkpoint": version}
                for key, question, status, version in rows
            ]

    def events(self, project: UUID, run: UUID, after: int = 0) -> list[Json]:
        with self.sessions() as session:
            configure(session)
            self._row(session, project, run)
            return [
                {"sequence": row.sequence, **row.payload}
                for row in session.scalars(
                    select(Event)
                    .where(Event.project_id == project, Event.run_id == run, Event.sequence > after)
                    .order_by(Event.sequence)
                    .limit(100)
                )
            ]

    def operation_published(self, project: UUID, run: UUID, request: UUID, kind: str) -> bool:
        """Confirm a specific slice/model publication, not merely its admission event."""
        from uuid import uuid5

        identities = (
            [uuid5(request, "model_outcome")]
            if kind == "investigation_approve"
            else [
                uuid5(request, label)
                for label in ("observation:0", "preview", "finalize", "finalize_at_slice_end")
            ]
        )
        with self.sessions() as session:
            configure(session)
            self._row(session, project, run)
            return bool(
                session.scalar(
                    select(Event.sequence)
                    .where(
                        Event.project_id == project,
                        Event.run_id == run,
                        Event.request_id.in_(identities),
                        Event.payload["command"].astext.in_(
                            ["provider_outcome", "observation", "exact_preview", "terminal_report"]
                        ),
                    )
                    .limit(1)
                )
            )

    def duplicate(self, project: UUID, run: UUID, request: UUID, command: str) -> bool:
        with self.sessions() as session:
            configure(session)
            state = self._state(self._row(session, project, run))
            return self._duplicate(session, state, request, command)

    def claim(
        self, project: UUID, run: UUID, expected: int, request: UUID, command: str = "slice"
    ) -> tuple[Checkpoint, bool]:
        with self.sessions.begin() as session:
            configure(session)
            lease = self._lease(session, project)
            if lease.run_id is not None and lease.run_id != run:
                owner = self._state(self._row(session, project, lease.run_id))
                if owner.runtime_execution is not None:
                    raise ToolError("INVESTIGATION_RUNTIME_RECOVERY_REQUIRED", "busy")
            row = self._row(session, project, run, True)
            state = self._state(row)
            if self._duplicate(session, state, request, command):
                return state, True
            if state.runtime_execution is not None:
                raise ToolError("INVESTIGATION_RUNTIME_RECOVERY_REQUIRED", "busy")
            now = cast(datetime, session.scalar(select(func.clock_timestamp())))
            if lease.expires_at is not None and lease.expires_at > now:
                raise ToolError("INVESTIGATION_PROJECT_BUSY", "busy")
            if (
                state.status == "awaiting_approval"
                and command.split(":", 1)[0] == "slice"
                and not (state.pending and state.pending.consumed)
            ):
                return state, True
            if command.split(":", 1)[0] == "approve" and (
                state.pending is None or state.pending.checkpoint != expected
            ):
                raise ToolError("INVESTIGATION_APPROVAL_CHECKPOINT_CHANGED", "conflict")
            if state.checkpoint != expected or state.status in TERMINAL or state.status == "paused":
                raise ToolError("INVESTIGATION_CHECKPOINT_CONFLICT", "conflict")
            if state.outstanding:
                limits = state.effective_profile.work_limits()
                for key, amount in state.outstanding.items():
                    state.usage[key] = min(limits[key], state.usage.get(key, 0) + amount)
                state.outstanding = {}
                state.limits.append("INTERRUPTED_RESERVATION_CONSERVATIVELY_CHARGED")
            try:
                self._authorities(session, state)
            except ToolError as error:
                if error.code != "INVESTIGATION_AUTHORITY_CHANGED":
                    raise
                from buildlens.application.investigation_agenda import Agenda

                state.status = "stale"
                Agenda.finalize(state, "snapshot_authority_changed_start_a_fresh_run")
                return self._write(session, row, state, request, command), True
            if state.pending and state.pending.consumed:
                state.pending = None
                state.status = "running"
                state.model_due = False
                state.limits.append("PRIOR_PROVIDER_DELIVERY_UNKNOWN_NO_AUTOMATIC_RESEND")
            limits = state.effective_profile.work_limits()
            if (
                limits["store_batches"] - state.usage.get("store_batches", 0) <= 6
                or limits["rows"] - state.usage.get("rows", 0) <= 96
                or limits["native_attempts"] - state.usage.get("native_attempts", 0) <= 0
                or limits["active_ms"] - state.usage.get("active_ms", 0) <= 5000
            ):
                from buildlens.application.investigation_agenda import Agenda

                lease.fence += 1
                lease.run_id, lease.expires_at = run, None
                state.fence = lease.fence
                Agenda.finalize(state, "work_limit")
                return self._write(session, row, state, request, command), True
            state.usage["store_batches"] = state.usage.get("store_batches", 0) + 1
            state.usage["rows"] = state.usage.get("rows", 0) + 1
            lease.fence += 1
            lease.run_id = run
            lease.expires_at = now + timedelta(seconds=21)
            state.fence = lease.fence
            return self._write(session, row, state, request, command), False

    @traced("investigations.reserve_runtime")
    def reserve_runtime(
        self,
        project: UUID,
        run: UUID,
        expected: int,
        operation: UUID,
        confirmation: str,
        seconds: int,
        attempts: int,
    ) -> Checkpoint:
        with self.sessions.begin() as session:
            configure(session)
            lease = self._lease(session, project)
            if lease.run_id is not None and lease.run_id != run:
                owner = self._state(self._row(session, project, lease.run_id))
                if owner.runtime_execution is not None:
                    raise ToolError("INVESTIGATION_RUNTIME_RECOVERY_REQUIRED", "busy")
            row = self._row(session, project, run, True)
            state = self._state(row)
            now = cast(datetime, session.scalar(select(func.clock_timestamp())))
            if (
                state.checkpoint != expected
                or state.status not in {"running", "awaiting_approval"}
                or state.runtime_execution is not None
                or state.outstanding
                or (lease.expires_at is not None and lease.expires_at > now)
            ):
                raise ToolError("INVESTIGATION_RUNTIME_SCOPE_CHANGED", "conflict")
            self._authorities(session, state)
            limits = state.effective_profile.work_limits()
            for key, amount in {"native_attempts": attempts, "active_ms": seconds * 1000}.items():
                if (
                    amount < 1
                    or state.usage.get(key, 0) + amount + (5000 if key == "active_ms" else 0)
                    > limits[key]
                ):
                    raise ToolError("WORK_LIMIT_" + key.upper(), "denied")
                state.usage[key] = state.usage.get(key, 0) + amount
            lease.fence += 1
            lease.run_id, lease.expires_at = run, now + timedelta(seconds=seconds + 15)
            state.fence = lease.fence
            state.runtime_execution = operation
            state.runtime_proposals = []
            state.pending = None
            state.status = "running"
            state.model_due = False
            return self._write(
                session,
                row,
                state,
                operation,
                "runtime_reserved",
                {"confirmation": confirmation, "seconds": seconds},
            )

    @traced("investigations.settle_runtime")
    def settle_runtime(
        self,
        project: UUID,
        run: UUID,
        operation: UUID,
        summary: Json,
        reserved_seconds: int,
        elapsed_ms: int,
        stopped: bool,
    ) -> Checkpoint:
        from buildlens.domain.investigation import EvidenceReference
        from buildlens.domain.tools import Evidence

        with self.sessions.begin() as session:
            configure(session)
            lease = self._lease(session, project)
            row = self._row(session, project, run, True)
            state = self._state(row)
            prior_return = str(operation) in state.runtime_results
            if prior_return and (state.runtime_execution != operation or not stopped):
                return state
            if state.runtime_execution != operation:
                raise ToolError("INVESTIGATION_RUNTIME_IDENTITY_CHANGED", "conflict")
            # Late returns are retained, but never revive a paused/cancelled run.
            state.runtime_results[str(operation)] = summary
            if stopped:
                state.runtime_execution = None
                state.usage["active_ms"] = max(
                    0,
                    state.usage.get("active_ms", 0) - max(0, reserved_seconds * 1000 - elapsed_ms),
                )
                if lease.run_id == run:
                    lease.expires_at = None
                if state.status in {"running", "awaiting_approval"}:
                    try:
                        self._authorities(session, state)
                    except ToolError as error:
                        if error.code != "INVESTIGATION_AUTHORITY_CHANGED":
                            raise
                        state.status = "stale"
                        state.stop_reason = "snapshot_authority_changed"
                if state.status in {"running", "awaiting_approval"}:
                    captured = {"attempt": str(operation), **summary}
                    reference = EvidenceReference(
                        id="runtime-" + operation.hex,
                        receipt=operation,
                        receipt_digest=digest(summary),
                        snapshot=state.intent.snapshot_id,
                        handle=Evidence(
                            kind="runtime_attempt", key=str(operation), digest=digest(summary)
                        ),
                        arguments={},
                        tool="runtime_episode",
                        captured=captured,
                        captured_digest=digest(captured),
                        disclosure={
                            "version": 1,
                            "classification": "approval_required",
                            "dependencies": [str(state.intent.snapshot_id)],
                            "content_digest": digest(captured),
                        },
                        limits=["RUNTIME_CAUSAL_ATTRIBUTION_UNRESOLVED"],
                    )
                    size = len(reference.model_dump_json().encode())
                    if (
                        state.usage.get("retained_extract_bytes", 0) + size
                        <= state.effective_profile.retained_extract_bytes
                    ):
                        state.evidence.append(reference)
                        state.usage["retained_extract_bytes"] = (
                            state.usage.get("retained_extract_bytes", 0) + size
                        )
                    else:
                        state.limits.append("RUNTIME_PROJECTION_LIMIT")
                    state.pending = None
                    state.status = "running"
                    state.model_due = True
            else:
                state.limits.append("RUNTIME_PHYSICAL_RECOVERY_REQUIRED")
            published = self._write(
                session,
                row,
                state,
                uuid5(operation, "runtime-stopped" if prior_return else "runtime-return"),
                "runtime_return",
                {"stopped": stopped},
            )
        reservation_transition(published.runtime_execution is None, published.checkpoint)
        return published

    def commit(
        self,
        state: Checkpoint,
        expected: int,
        request: UUID,
        command: str,
        details: Json | None = None,
    ) -> Checkpoint:
        with self.sessions.begin() as session:
            configure(session)
            lease = self._lease(session, state.project)
            row = self._row(session, state.project, state.id, True)
            current = self._state(row)
            now = cast(datetime, session.scalar(select(func.clock_timestamp())))
            if (
                current.checkpoint != expected
                or current.status in TERMINAL
                or lease.run_id != state.id
                or lease.fence != state.fence
                or lease.expires_at is None
                or lease.expires_at <= now
            ):
                raise ToolError("INVESTIGATION_FENCE_LOST", "conflict")
            self._authorities(session, state)
            return self._write(session, row, state, request, command, details)

    def release(self, project: UUID, run: UUID, fence: int, elapsed_ms: int = 0) -> None:
        with self.sessions.begin() as session:
            configure(session)
            lease = self._lease(session, project)
            session.add(
                Diagnostic(
                    project_id=project,
                    run_id=run,
                    id=uuid4(),
                    payload={
                        "fence": fence,
                        "physical_work_return_observed": True,
                        "elapsed_ms": elapsed_ms,
                        "slice_elapsed_overrun_ms": max(0, elapsed_ms - 20000),
                        "logical_fence_current": lease.run_id == run and lease.fence == fence,
                    },
                )
            )
            if lease.run_id == run and lease.fence == fence:
                lease.expires_at = None

    def control(
        self, project: UUID, run: UUID, expected: int, request: UUID, command: str
    ) -> Checkpoint:
        with self.sessions.begin() as session:
            configure(session)
            lease = self._lease(session, project)
            row = self._row(session, project, run, True)
            state = self._state(row)
            if self._duplicate(session, state, request, command):
                return state
            if state.checkpoint != expected or state.status in TERMINAL:
                raise ToolError("INVESTIGATION_CHECKPOINT_CONFLICT", "conflict")
            if command == "resume":
                self._authorities(session, state)
                if state.status != "paused":
                    raise ToolError("INVESTIGATION_NOT_PAUSED", "conflict")
                state.status = "running"
            elif command == "skip":
                if (
                    state.status != "awaiting_approval"
                    or not state.pending
                    or state.pending.consumed
                ):
                    raise ToolError("INVESTIGATION_PREVIEW_UNAVAILABLE", "conflict")
                if state.pending:
                    state.pending.skipped = True
                state.status = "running"
                state.model_due = False
            elif command in {"cancel", "pause"}:
                if state.outstanding:
                    limits = state.effective_profile.work_limits()
                    for key, amount in state.outstanding.items():
                        state.usage[key] = min(limits[key], state.usage.get(key, 0) + amount)
                    state.outstanding = {}
                    state.limits.append("INTERRUPTED_RESERVATION_CONSERVATIVELY_CHARGED")
                state.status = "cancelled" if command == "cancel" else "paused"
                state.stop_reason = "operator_cancelled" if command == "cancel" else None
            else:
                raise ToolError("INVALID_INVESTIGATION_CONTROL", "invalid")
            limits = state.effective_profile.work_limits()
            if command != "cancel" and (
                limits["store_batches"] - state.usage.get("store_batches", 0) <= 4
                or limits["rows"] - state.usage.get("rows", 0) <= 64
            ):
                from buildlens.application.investigation_agenda import Agenda

                Agenda.finalize(state, "work_limit")
            if command == "cancel":
                from buildlens.application.investigation_agenda import Agenda

                limits = state.effective_profile.work_limits()
                for key, amount in state.outstanding.items():
                    state.usage[key] = min(limits[key], state.usage.get(key, 0) + amount)
                state.outstanding = {}
                Agenda.finalize(state, "operator_cancelled")
            if lease.run_id == run:
                lease.fence += 1
                lease.expires_at = None
                state.fence = lease.fence
            return self._write(session, row, state, request, command)

    def admit(
        self,
        state: Checkpoint,
        expected: int,
        grant_digest: str,
        configuration: str,
        request_bytes: int,
        request: UUID,
    ) -> tuple[Checkpoint, UUID]:
        """Consumption and attempt admission are distinct facts in the same transaction."""
        with self.sessions.begin() as session:
            configure(session)
            lease = self._lease(session, state.project)
            row = self._row(session, state.project, state.id, True)
            current = self._state(row)
            now = cast(datetime, session.scalar(select(func.clock_timestamp())))
            pending = current.pending
            if (
                current.checkpoint != expected
                or current.status != "awaiting_approval"
                or lease.fence != state.fence
                or lease.run_id != state.id
                or lease.expires_at is None
                or lease.expires_at <= now
                or pending is None
                or pending.consumed
                or pending.skipped
                or pending.expires_at <= now.timestamp()
                or pending.digest != grant_digest
                or pending.policy != "native-policy.v1"
                or pending.checkpoint + 1 != current.checkpoint
                or pending.configuration_digest != configuration
                or pending.authority_digest != digest(current.authorities)
            ):
                raise ToolError("INVESTIGATION_APPROVAL_INVALID", "conflict")
            self._authorities(session, current)
            limits = current.effective_profile.work_limits()
            for key, amount in {"model_attempts": 1, "provider_bytes": request_bytes}.items():
                if current.usage.get(key, 0) + amount > limits[key]:
                    raise ToolError("WORK_LIMIT_" + key.upper())
                current.usage[key] = current.usage.get(key, 0) + amount
            active_remaining = limits["active_ms"] - current.usage.get("active_ms", 0) - 5000
            if active_remaining <= 0:
                raise ToolError("WORK_LIMIT_ACTIVE_MS")
            current.outstanding = {"active_ms": min(16000, active_remaining)}
            pending.consumed = True
            attempt = uuid4()
            result = self._write(
                session,
                row,
                current,
                request,
                "send_admission",
                {
                    "approval_consumed": str(pending.id),
                    "attempt_admitted": str(attempt),
                    "request_digest": grant_digest,
                    "request_bytes": request_bytes,
                    "delivery": "unknown",
                },
            )
            return result, attempt
