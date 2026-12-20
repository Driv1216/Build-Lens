"""Allowlisted native dispatch. No transport, provider SDK, or SQL dependencies."""

from __future__ import annotations

from collections import OrderedDict
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import UTC, datetime
from threading import BoundedSemaphore, Event, Lock
from time import monotonic
from typing import TYPE_CHECKING, Any, Generic, Literal, TypeVar, cast
from uuid import UUID, uuid4

from pydantic import BaseModel, ValidationError

from buildlens.application.tool_policy import Decision, Disclosure
from buildlens.application.tracing import traced
from buildlens.application.work_ledger import Ledger, WorkLimit

if TYPE_CHECKING:
    from buildlens.application.impact import AnalysisRequest

from buildlens.domain.source import ContentRejectedError, digest, screen_content
from buildlens.domain.tools import Descriptor, Effect, Evidence, Json, Outcome, Receipt, Result


class ToolError(Exception):
    def __init__(self, code: str, outcome: Outcome = "unavailable") -> None:
        super().__init__(code)
        self.code = code
        self.outcome = outcome
        self.bytes_consumed = 0


@dataclass(frozen=True)
class Work:
    expires: float
    cancelled: Event = field(default_factory=Event)
    source_limit: int = 8 * 1024 * 1024
    ledger: Ledger | None = None

    def remaining(self) -> float:
        if self.cancelled.is_set():
            raise ToolError("CANCELLED", "cancelled")
        remaining = self.expires - monotonic()
        if remaining <= 0:
            raise ToolError("DEADLINE_EXCEEDED", "timeout")
        return remaining

    def child(self, seconds: float) -> Work:
        self.remaining()
        return Work(
            min(self.expires, monotonic() + seconds), self.cancelled, self.source_limit, self.ledger
        )

    def charge(self, **amounts: int) -> None:
        self.remaining()
        if self.ledger is not None:
            try:
                self.ledger.charge(**amounts)
            except WorkLimit as error:
                raise ToolError("WORK_LIMIT_" + error.resource.upper()) from None


active_work: ContextVar[Work | None] = ContextVar("native_work", default=None)


@dataclass(frozen=True)
class Scope:
    project: UUID
    snapshot: UUID
    caller: Literal["api", "cli", "plan", "investigator", "build"]
    snapshots: tuple[UUID, ...] = ()
    purpose: str = "native_read"
    run_id: UUID | None = None
    fence: int | None = None
    checkpoint: int | None = None

    def narrow(self, snapshot: UUID) -> Scope:
        if snapshot not in (self.snapshot, *self.snapshots):
            raise ToolError("NESTED_SNAPSHOT_DENIED", "denied")
        return Scope(
            self.project,
            snapshot,
            self.caller,
            (),
            self.purpose,
            self.run_id,
            self.fence,
            self.checkpoint,
        )


active_scope: ContextVar[Scope | None] = ContextVar("native_scope", default=None)


@contextmanager
def authorized_sides(scope: Scope, authorities: Json) -> Iterator[None]:
    sides = []
    for snapshot, expected in authorities.items():
        if (
            not isinstance(expected, dict)
            or expected.get("project") != str(scope.project)
            or expected.get("snapshot") != snapshot
        ):
            raise ToolError("NESTED_AUTHORITY_NOT_ADMITTED", "denied")
        selected = UUID(snapshot)
        if scope.caller in {"investigator", "build"}:
            scope.narrow(selected)
        sides.append(selected)
    child = Scope(
        scope.project,
        scope.snapshot,
        scope.caller,
        tuple(side for side in sides if side != scope.snapshot),
        scope.purpose,
        scope.run_id,
        scope.fence,
        scope.checkpoint,
    )
    token = active_scope.set(child)
    try:
        yield
    finally:
        active_scope.reset(token)


@dataclass(frozen=True)
class ConfirmedImpact:
    project: UUID
    snapshot: UUID
    proposal: UUID
    confirmation: str
    request: AnalysisRequest
    prepare: bool = False


@dataclass
class Observation:
    data: BaseModel
    authority: Json
    evidence: list[Evidence] = field(default_factory=list)
    gaps: list[str] = field(default_factory=list)
    source_bytes: int = 0


Args = TypeVar("Args", bound=BaseModel)


@dataclass(frozen=True)
class Tool(Generic[Args]):
    name: str
    description: str
    effect: Effect
    args: type[Args]
    result: type[BaseModel]
    handler: Callable[[Scope, Args, Work], Observation] | None
    timeout: float = 8
    unavailable: str | None = None
    variants: dict[str, Effect] = field(default_factory=dict)

    def descriptor(self, max_result_bytes: int | None = None) -> Descriptor:
        return Descriptor(
            name=self.name,
            description=self.description,
            effect=self.effect,
            sensitivity="metadata" if self.effect == "target_execution" else "repository",
            available=self.handler is not None,
            unavailable_reason=self.unavailable,
            timeout_seconds=self.timeout,
            callers=["api", "cli"]
            if self.effect == "live_read"
            else ["api", "cli", "plan", "investigator", "build"],
            authority_dependencies=["project", "snapshot", "manifest", "policy"],
            max_result_bytes=max_result_bytes,
            argument_schema=self.args.model_json_schema(),
            result_schema=self.result.model_json_schema(),
            variants=self.variants,
        )

    def normalize(self, raw: Json) -> Args:
        try:
            args = self.args.model_validate(raw)
        except ValidationError:
            raise ToolError("INVALID_TOOL_ARGUMENTS", "invalid") from None
        screen_output(args.model_dump(mode="json"))
        return cast(Args, args)

    def execute(self, scope: Scope, args: Args, work: Work) -> Observation:
        if self.handler is None:
            raise ToolError(self.unavailable or "TOOL_UNAVAILABLE")
        return self.handler(scope, args, work)


def screen_data(serialized: str) -> None:
    try:
        screen_content(serialized)
    except ContentRejectedError:
        raise ToolError("SENSITIVE_CONTENT", "denied") from None


def screen_output(value: object) -> None:
    """Check field values before JSON escaping can hide sensitive multiline text."""
    if isinstance(value, str):
        if any(
            (ord(char) < 32 and char not in "\t\r\n")
            or ord(char) == 127
            or 0x202A <= ord(char) <= 0x202E
            or 0x2066 <= ord(char) <= 0x2069
            for char in value
        ):
            raise ToolError("UNSAFE_TEXT_CONTROL", "denied")
        screen_data(value)
    elif isinstance(value, dict):
        for key, item in value.items():
            screen_output(key)
            screen_output(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            screen_output(item)


class Dispatcher:
    def __init__(
        self,
        tools: Iterable[Tool[Any]],
        authority: Callable[[Scope], Json],
        retain: Callable[[Receipt], None],
        slots: BoundedSemaphore,
        max_result_bytes: int,
        *,
        audit: Callable[[Decision], None] | None = None,
        confirmed_impact: Callable[[Scope, ConfirmedImpact, Work], Observation] | None = None,
    ) -> None:
        definitions = tuple(tools)
        self._tools = {tool.name: tool for tool in definitions}
        if len(self._tools) != len(definitions):
            raise ValueError("Duplicate native tool identity.")
        self._audit = audit
        self._confirmed_impact = confirmed_impact
        self._authority = authority
        self._retain = retain
        self._slots = slots
        self._max_result_bytes = max_result_bytes
        self._inventory_cache: OrderedDict[str, tuple[UUID, Observation]] = OrderedDict()
        self._cache_lock = Lock()

    def discover(self, scope: Scope) -> list[Descriptor]:
        self._authority(scope)
        return [tool.descriptor(self._max_result_bytes) for tool in self._tools.values()]

    @traced("tools.invoke")
    def invoke(
        self,
        scope: Scope,
        name: str,
        raw: Json,
        work: Work,
        version: int = 1,
        *,
        confirmed: ConfirmedImpact | None = None,
    ) -> Result:
        # Infrastructure installs the context through a narrow optional hook. Legacy
        # callers keep their existing unmetered database behavior.
        token = active_work.set(work)
        scope_token = active_scope.set(scope)
        try:
            return self._invoke(scope, name, raw, work, version, confirmed=confirmed)
        finally:
            active_work.reset(token)
            active_scope.reset(scope_token)

    def _invoke(
        self,
        scope: Scope,
        name: str,
        raw: Json,
        work: Work,
        version: int = 1,
        *,
        confirmed: ConfirmedImpact | None = None,
    ) -> Result:
        started = monotonic()
        before = self._authority(scope)
        authority = {key: before[key] for key in ("project", "snapshot", "manifest", "policy")}
        receipt = Receipt(
            invocation_id=uuid4(),
            name=name if name in self._tools else "unknown",
            version=version,
            project_id=scope.project,
            snapshot_id=scope.snapshot,
            caller=scope.caller,
            outcome="completed",
            elapsed_ms=0,
            authority=authority,
            observed_at=datetime.now(UTC).isoformat(),
        )
        payload = None
        provenance: Json | None = None
        acquired = False
        try:
            work.charge(native_attempts=1)
            tool = self._tools.get(name)
            if version != 1 or tool is None:
                raise ToolError("UNKNOWN_TOOL_CONTRACT")
            if scope.caller in {"plan", "investigator", "build"} and tool.effect == "live_read":
                raise ToolError("LIVE_AUTHORITY_DENIED", "denied")
            if tool.handler is None:
                raise ToolError(tool.unavailable or "TOOL_UNAVAILABLE")
            if not self._slots.acquire(blocking=False):
                raise ToolError("TOOLS_BUSY", "busy")
            acquired = True
            normalized = tool.normalize(raw)
            receipt.request_digest = digest(
                [name, version, authority, normalized.model_dump(mode="json")]
            )
            effect = tool.variants.get(str(raw.get("mode")), tool.effect)
            if effect in {"buildlens_write", "target_execution"} and confirmed is None:
                raise ToolError("CAPABILITY_VARIANT_DENIED", "denied")
            if confirmed is not None and (
                name != "analyze_impact"
                or raw.get("mode") != "hypothesis"
                or scope.caller != "plan"
                or confirmed.project != scope.project
                or confirmed.snapshot != scope.snapshot
                or raw.get("proposal") != str(confirmed.proposal)
                or raw.get("confirmation") != confirmed.confirmation
                or confirmed.request.mode != "hypothesis"
                or confirmed.request.before.snapshot_id != scope.snapshot
                or self._confirmed_impact is None
            ):
                raise ToolError("CONFIRMED_PLAN_HYPOTHESIS_REQUIRED", "denied")
            if self._audit:
                self._audit(
                    Decision(
                        scope.project,
                        scope.snapshot,
                        scope.caller,
                        scope.purpose,
                        name + ":" + str(raw.get("mode", "default")),
                        receipt.request_digest,
                        digest(before),
                        True,
                        "ADMITTED",
                        receipt.invocation_id,
                        run=scope.run_id,
                        fence=scope.fence,
                        checkpoint=scope.checkpoint,
                        reservation_digest=digest(work.ledger.limits) if work.ledger else None,
                    )
                )
            child = work.child(tool.timeout)
            cache_key = receipt.request_digest
            with self._cache_lock:
                cached = (
                    self._inventory_cache.get(cache_key)
                    if name == "list_files" and authority["manifest"]
                    else None
                )
                if cached:
                    self._inventory_cache.move_to_end(cache_key)
            if cached:
                receipt.producing_attempt_id, observed = cached
            elif confirmed is not None and self._confirmed_impact is not None:
                receipt.attempt_id = uuid4()
                observed = self._confirmed_impact(scope, confirmed, child)
            else:
                receipt.attempt_id = uuid4()
                observed = tool.execute(scope, normalized, child)
            receipt.source_bytes = observed.source_bytes
            child.remaining()
            dependencies = observed.authority.get("dependencies")
            after = self._authority(scope)
            nested = observed.authority.get("snapshot_dependencies", {})
            if not isinstance(nested, dict):
                raise ToolError("INVALID_NESTED_AUTHORITY", "denied")
            for snapshot, expected in nested.items():
                selected = (
                    scope.narrow(UUID(snapshot))
                    if scope.caller in {"investigator", "build"}
                    else Scope(scope.project, UUID(snapshot), scope.caller, (), scope.purpose)
                )
                if self._authority(selected) != expected:
                    raise ToolError("NESTED_AUTHORITY_CHANGED", "conflict")
            if any(after.get(key) != value for key, value in authority.items()) or (
                isinstance(dependencies, dict)
                and any(
                    before.get(key) != value or after.get(key) != value
                    for key, value in dependencies.items()
                )
            ):
                raise ToolError("TOOL_AUTHORITY_CHANGED", "conflict")
            if any(
                key in observed.authority and observed.authority[key] != value
                for key, value in authority.items()
            ):
                raise ToolError("RETURNED_AUTHORITY_MISMATCH", "denied")
            admitted_snapshots = {str(scope.snapshot), *nested.keys()}
            for evidence in observed.evidence:
                if (
                    evidence.authority.get("project", str(scope.project)) != str(scope.project)
                    or evidence.authority.get("snapshot", str(scope.snapshot))
                    not in admitted_snapshots
                ):
                    raise ToolError("EVIDENCE_SCOPE_MISMATCH", "denied")
            child.remaining()
            body = tool.result.model_validate(observed.data.model_dump())
            wire = body.model_dump_json()
            screen_data(wire)
            screen_output(body.model_dump(mode="json"))
            receipt.authority = authority | observed.authority
            receipt.gaps = sorted(set(observed.gaps))
            receipt.evidence = observed.evidence
            screen_data(receipt.model_dump_json())
            screen_output(receipt.model_dump(mode="json"))
            receipt.result_bytes = len(wire.encode())
            if (
                receipt.result_bytes > self._max_result_bytes
                or len(receipt.model_dump_json().encode()) > self._max_result_bytes
            ):
                raise ToolError("RESULT_BYTE_LIMIT")
            child.remaining()
            payload = body.model_dump(mode="json")
            provenance = Disclosure(
                classification=(
                    "local_only"
                    if tool.effect == "live_read"
                    else "approval_required"
                    if all(authority.values())
                    else "unknown"
                ),
                dependencies=[digest(authority), digest(observed.authority)],
                content_digest=digest(payload),
            ).model_dump(mode="json")
            receipt.result_digest = digest(
                [name, version, receipt.authority, payload, receipt.gaps]
            )
            if name == "list_files" and authority["manifest"] and receipt.attempt_id:
                with self._cache_lock:
                    self._inventory_cache[cache_key] = (receipt.attempt_id, observed)
                    while len(self._inventory_cache) > 32:
                        self._inventory_cache.popitem(last=False)
        except ToolError as error:
            receipt.outcome, receipt.code = error.outcome, error.code
            receipt.source_bytes = max(receipt.source_bytes, error.bytes_consumed)
            receipt.authority, receipt.evidence, receipt.gaps = authority, [], []
            payload, provenance = None, None
            if self._audit:
                self._audit(
                    Decision(
                        scope.project,
                        scope.snapshot,
                        scope.caller,
                        scope.purpose,
                        name if name in self._tools else "unknown",
                        digest([name, version, raw]),
                        digest(before),
                        False,
                        error.code,
                        receipt.invocation_id,
                        run=scope.run_id,
                        fence=scope.fence,
                        checkpoint=scope.checkpoint,
                        reservation_digest=digest(work.ledger.limits) if work.ledger else None,
                    )
                )
        except ValidationError:
            receipt.outcome, receipt.code = "failed", "INVALID_TOOL_RESULT"
        except (OSError, RuntimeError, TypeError, ValueError, LookupError):
            receipt.outcome, receipt.code = "failed", "TOOL_OPERATION_FAILED"
        finally:
            if acquired:
                self._slots.release()
        receipt.elapsed_ms = int((monotonic() - started) * 1000)
        receipt.integrity_digest = digest(
            receipt.model_dump(mode="json", exclude={"integrity_digest"})
        )
        self._retain(receipt)
        return Result(
            receipt=receipt,
            data=payload,
            complete=payload is not None and not receipt.gaps,
            disclosure=provenance,
        )
