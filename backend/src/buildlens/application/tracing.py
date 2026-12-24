"""Bounded, passive, process-local spans. Only explicit scalar projections cross this boundary."""

from __future__ import annotations

import asyncio
import inspect
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime
from functools import wraps
from threading import Lock
from time import monotonic_ns
from typing import Any, Protocol, TypeVar, cast
from uuid import UUID, uuid4

from buildlens.domain.source import digest
from buildlens.domain.telemetry import Tariff, decompose, price

Data = dict[str, Any]
F = TypeVar("F", bound=Callable[..., Any])
_active: ContextVar[tuple[Episode, str | None] | None] = ContextVar("native_span", default=None)


class Episode:
    def __init__(self, project: UUID, tariffs: dict[str, Tariff] | None = None) -> None:
        self.project = project
        self.id = uuid4()
        self.at = datetime.now(UTC).isoformat()
        self.start = monotonic_ns()
        self.tariffs = tariffs or {}
        self.lock = Lock()
        self.spans: list[Data] = []
        self.events: list[Data] = []
        self.lost = 0
        self.sealed = False

    @contextmanager
    def activate(self) -> Iterator[None]:
        token = _active.set((self, None))
        try:
            yield
        finally:
            _active.reset(token)

    def begin(self, name: str, parent: str | None) -> Data | None:
        with self.lock:
            if self.sealed or len(self.spans) >= 256:
                self.lost += 1
                return None
            node: Data = dict(
                id=uuid4().hex[-16:],
                parent=parent,
                operation=name,
                offset_ns=monotonic_ns() - self.start,
                duration_ns=None,
                status="unsettled",
                error=None,
                links=[],
            )
            self.spans.append(node)
            return node

    def record(self, owner: str, kind: str, attributes: Data) -> None:
        with self.lock:
            if self.sealed or len(self.events) >= 512:
                self.lost += 1
                return
            if kind == "reference":
                node = next((s for s in reversed(self.spans) if s["id"] == owner), None)
                if node:
                    node["links"].append(dict(attributes))
            self.events.append(
                dict(
                    span=owner,
                    kind=kind,
                    attributes=attributes,
                    offset_ns=monotonic_ns() - self.start,
                )
            )

    def finish(self, status: int | None = None) -> Data:
        with self.lock:
            self.sealed = True
            decompose(self.spans)
            gaps = []
            if self.lost:
                gaps.append("capture_loss")
                for span in self.spans:
                    span["exclusive_ns"] = None
            if any(s["duration_ns"] is None for s in self.spans):
                gaps.append("unsettled_work")
            return dict(
                schema="native.v1",
                source="observed",
                trace_id=self.id.hex,
                started=self.at,
                status=status,
                spans=self.spans,
                events=self.events,
                lost=self.lost,
                gaps=gaps,
            )


def _count(n: Any) -> int | None:
    return n if type(n) is int and 0 <= n < 2**63 else None


def metered(provider: str, response: Any, usage: Any) -> None:
    current = _active.get()
    if current is None:
        return
    episode, owner = current
    if owner is None:
        return
    try:
        if provider == "gemini":
            model = getattr(response, "model_version", None)
            incoming = _count(getattr(usage, "prompt_token_count", None))
            cached = getattr(usage, "cached_content_token_count", None)
            reasoning = _count(getattr(usage, "thoughts_token_count", None))
            candidates = _count(getattr(usage, "candidates_token_count", None))
            outgoing = None if candidates is None or reasoning is None else candidates + reasoning
            total = _count(getattr(usage, "total_token_count", None))
            if outgoing is None and candidates is not None and incoming is not None:
                if total == incoming + candidates:
                    outgoing = candidates
        elif provider == "openai":
            model = getattr(response, "model", None)
            incoming = getattr(usage, "input_tokens", None)
            outgoing = getattr(usage, "output_tokens", None)
            cached = getattr(getattr(usage, "input_tokens_details", None), "cached_tokens", None)
            reasoning = getattr(
                getattr(usage, "output_tokens_details", None), "reasoning_tokens", None
            )
        else:
            model = response.get("model")
            incoming, outgoing = usage.get("prompt_tokens"), usage.get("completion_tokens")
            reasoning = cached = None
        tariff = episode.tariffs.get(f"{provider}/{model}") if type(model) is str else None
        fields = dict(
            provider=provider,
            model_digest=digest(model) if type(model) is str else None,
            input=_count(incoming),
            output=_count(outgoing),
            cached=_count(cached),
            reasoning=_count(reasoning),
            tariff=tariff.model_dump(mode="json") if tariff else None,
        )
        fields["estimated_usd"] = price(fields, tariff)
        episode.record(owner, "usage", fields)
    except Exception:
        episode.lost += 1


def observe(stage: str, value: Any) -> None:
    current = _active.get()
    if current is None:
        return
    episode, owner = current
    if owner is None:
        return
    try:
        if stage in {"generation_settings", "provider_reported_settings"}:
            attrs = {}
            for name in (
                "model_id",
                "max_output_tokens",
                "temperature",
                "reasoning_effort",
                "thinking_level",
                "truncation",
                "provider_store",
                "automatic_retries",
                "streaming",
                "tools_enabled",
            ):
                if name in value:
                    attrs[name] = {
                        key: digest(v) if isinstance(v, str) else v
                        for key, v in value[name].items()
                        if key in {"requested", "sent", "transmitted_value", "value"}
                        and type(v) in (str, int, float, bool, type(None))
                    }
            episode.record(owner, stage, attrs)
        elif stage in {"count_measurement", "prompt_measurement"}:
            episode.record(
                owner,
                stage,
                {
                    "input": _count(getattr(value, "input_tokens", None)),
                    "prepared_digest": getattr(value, "prepared_request_digest", None),
                    "exact": getattr(value, "counting_exact", None),
                },
            )
        elif stage in {"generation_evidence", "generation_decisions", "validated_answer"}:
            episode.record(owner, stage, {"observed": True})
    except Exception:
        episode.lost += 1


def link(kind: str, identity: UUID, relation: str = "evidence", **indices: int | None) -> None:
    current = _active.get()
    if current is None or not isinstance(identity, UUID):
        return
    episode, owner = current
    if owner:
        episode.record(
            owner,
            "reference",
            dict(
                kind=kind,
                id=str(identity),
                relation=relation,
                **{k: _count(v) for k, v in indices.items()},
            ),
        )


def _result(operation: str, result: Any) -> None:
    current = _active.get()
    if current is None:
        return
    episode, owner = current
    if not owner:
        return
    if operation in {"retrieval._search", "context.build", "context.repack"}:
        hits = result.hits if operation.startswith("retrieval") else result.items
        episode.record(
            owner,
            "selection",
            {
                "items": [str(h.chunk.id) for h in hits[:50] if isinstance(h.chunk.id, UUID)],
                "truncated": len(hits) > 50,
                "mode": getattr(result, "executed_mode", None),
            },
        )
        run = getattr(result, "processing_run", None)
        if run:
            link("processing", run.id, "input")
        ranking = getattr(result, "ranking_observation", None)
        if ranking is not None:
            episode.record(
                owner,
                "ranking",
                dict(
                    candidates=[
                        dict(
                            id=str(c.chunk_id),
                            retrieval=c.retrieval_rank,
                            lexical=c.lexical_rank,
                            semantic=c.semantic_rank,
                            rerank=c.rerank_rank,
                            selection=c.selection_order,
                        )
                        for c in ranking.candidates[:64]
                    ],
                    truncated=len(ranking.candidates) > 64,
                ),
            )
    signals: list[str] = []
    outcome = None
    if operation == "ask.ask":
        outcome = result.status
        signals = ["citation:" + str(c.item.chunk.id) for c in result.citations[:64]]
        signals.extend("support:" + s.support for s in result.statements[:32])
        episode.record(
            owner,
            "provenance",
            dict(context=result.original_context_digest, evidence=result.evidence_digest),
        )
    elif operation in {"architecture.build", "semantic_catalog.build"}:
        link("catalog" if operation.startswith("semantic") else "architecture", result.id, "output")
        outcome = result.outcome
        signals = [
            str(v)
            for v in (
                getattr(result, "graph_digest", None),
                getattr(result, "catalog_digest", None),
            )
            if v
        ]
    elif operation == "flow_trace_service.trace":
        outcome = result["verification"]
        signals = ["edge:" + digest(s["edge"]) for s in result["steps"][:64]]
        signals.append(result["trace_digest"])
    elif operation == "impact.analyze":
        outcome = result["verification"]
        signals = ["entity:" + digest(f["entity"]) for f in result["findings"][:64]]
        if result["gaps"]:
            signals.append("coverage_gap")
    elif operation.startswith("build_verification.") and hasattr(result, "obligations"):
        link("verification", result.id, "output", generation=result.generation)
        outcome = result.report.status if result.report else result.status
        signals = (
            ["obligation:" + o.outcome for o in result.report.obligations[:64]]
            if result.report
            else []
        )
        signals.append("checkpoint:" + result.scope.checkpoint)
        for receipt in result.receipts[:32]:
            link("execution_receipt", receipt.id, "evidence")
    elif operation == "runtime_journal.dispatch":
        link("operation", result, "dispatch")
        outcome = "dispatched"
    elif operation == "runtime_journal.record":
        outcome = "result_retained"
        signals = ["physical_settlement:unknown"]
    elif operation == "runtime_journal.decide" and isinstance(result, UUID):
        link("decision", result, "output")
    elif operation.startswith("agent_runtime.") and hasattr(result, "cursor"):
        link("workflow", result.id, "output", generation=result.generation, cursor=result.cursor)
        outcome = result.status
    elif operation.startswith(("builds.", "build_agent.", "build_diagnostics.")):
        if hasattr(result, "checkpoint"):
            signals = ["checkpoint:" + str(result.checkpoint)]
            outcome = result.status
    elif operation == "evidence.inspect" and "assessment" in result:
        outcome = result["assessment"]["status"]
        signals = ["roots:" + str(result["assessment"]["root_count"])]
    elif operation == "learning.reconstruct":
        outcome = "gaps" if result["gaps"] else "reconstructed"
        signals = [r["ref"]["kind"] for r in result["timeline"][:64]]
    elif operation == "project_memory.list_memory":
        signals = [str(UUID(r["head"])) for r in result[:64]]
    elif operation == "project_memory.advice":
        signals = [str(version) for version in result[:64]]
    elif operation in {"investigations.reserve_runtime", "investigations.settle_runtime"}:
        outcome = "reserved" if result.runtime_execution is not None else "released"
        signals = ["reservation:" + outcome, "checkpoint:" + str(result.checkpoint)]
        if result.runtime_execution is not None:
            link("operation", result.runtime_execution, "holds_reservation")
    elif operation.startswith("runtime_localization."):
        outcome = result["status"]
        signals = ["attribution:unresolved"]
        if result.get("first_supported"):
            signals.append("first_supported")
        if result.get("gaps"):
            signals.append("coverage_gap")
        if result.get("requires_uninstrumented_corroboration"):
            signals.append("corroboration_required")
        for key in ("from", "to", "attempt"):
            if result.get(key):
                link("observation" if key != "attempt" else "attempt", UUID(result[key]), key)
    elif operation == "runtime_variants.run":
        outcome = result["status"]
        signals = ["attribution:" + result["causal_attribution"]]
    elif isinstance(result, dict) and operation.startswith(
        ("project_memory.", "planning.", "investigations.")
    ):
        import re

        status = result.get("status")
        if type(status) is str and re.fullmatch(r"[a-z_]{1,48}", status):
            outcome = status
        for key in ("revision", "head", "entry"):
            if isinstance(result.get(key), str):
                with_uuid = UUID(result[key])
                link(key, with_uuid, "output")
    if signals or outcome:
        episode.record(owner, "result", dict(outcome=outcome, signals=signals))
    if operation == "tools.invoke":
        receipt = result.receipt
        link("receipt", receipt.invocation_id, "output", elapsed_ms=receipt.elapsed_ms)
        if receipt.attempt_id:
            link("attempt", receipt.attempt_id, "execution")
        if receipt.producing_attempt_id:
            link("attempt", receipt.producing_attempt_id, "produced_by")
        episode.record(
            owner,
            "tool",
            {
                "outcome": receipt.outcome,
                "request_digest": receipt.request_digest,
                "result_digest": receipt.result_digest,
            },
        )
    if isinstance(result, dict):
        for key in ("manifest", "claim", "run_id", "workflow_id", "session_id", "revision_id"):
            if isinstance(result.get(key), (str, UUID)):
                try:
                    link(key, UUID(str(result[key])), "output")
                except ValueError:
                    continue


@contextmanager
def span(name: str) -> Iterator[None]:
    current = _active.get()
    if current is None:
        yield
        return
    episode, parent = current
    try:
        node = episode.begin(name, parent)
    except Exception:
        node = None
        episode.lost += 1
    if node is None:
        # Do not attribute a dropped subtree's observations to its parent.
        token = _active.set(None)
        try:
            yield
        finally:
            _active.reset(token)
        return
    token = _active.set((episode, node["id"]))
    state, error = "returned", None
    try:
        yield
    except BaseException as exc:
        state = (
            "interrupted"
            if isinstance(exc, (asyncio.CancelledError, KeyboardInterrupt))
            else "error"
        )
        error = type(exc).__name__[:80]
        raise
    finally:
        _active.reset(token)
        with episode.lock:
            if not episode.sealed:
                node.update(
                    status=state,
                    error=error,
                    duration_ns=monotonic_ns() - episode.start - node["offset_ns"],
                )


def traced(name: str) -> Callable[[F], F]:
    def decorate(fn: F) -> F:
        signature = inspect.signature(fn)

        def inputs(args: tuple[Any, ...], kwargs: Data) -> None:
            try:
                bound = signature.bind_partial(*args, **kwargs).arguments
                for key, value in bound.items():
                    if key == "request" and name == "ask.ask":
                        link("snapshot", value.snapshot_id, "input")
                    if key == "stopped" and name == "investigations.settle_runtime":
                        active = _active.get()
                        if active and active[1]:
                            active[0].record(
                                active[1], "physical_stop", {"reported": value is True}
                            )
                    if key in {"request", "request_id", "decision", "operation"} and isinstance(
                        value, UUID
                    ):
                        link(key, value, "control", generation=bound.get("generation"))
                    if key == "ticket" and name.startswith(("semantic_", "outbound.")):
                        link("attempt", value.attempt_id, "authorization")
                        link("run", value.run_id, "input")
                    if key == "state" and name.startswith("runtime_journal."):
                        link(
                            "workflow",
                            value.id,
                            "effect",
                            cursor=value.cursor,
                            driver=value.driver,
                            generation=value.generation,
                            step=bound.get("step"),
                        )
                    if key == "workflow" and isinstance(getattr(value, "id", None), UUID):
                        link(
                            "workflow",
                            value.id,
                            "resume",
                            cursor=value.cursor,
                            generation=value.generation,
                        )
                    if key in {
                        "run",
                        "run_id",
                        "snapshot",
                        "snapshot_id",
                        "workflow",
                        "workflow_id",
                        "session",
                        "session_id",
                        "plan",
                        "revision",
                        "claim",
                        "attempt",
                    }:
                        if isinstance(value, UUID):
                            link(key, value, "input")
            except Exception:
                pass

        def returned(value: Any) -> Any:
            try:
                _result(name, value)
            except Exception:
                current = _active.get()
                if current:
                    current[0].lost += 1
            return value

        @wraps(fn)
        async def asynchronous(*args: Any, **kwargs: Any) -> Any:
            if _active.get() is None:
                return await fn(*args, **kwargs)
            with span(name):
                inputs(args, kwargs)
                return returned(await fn(*args, **kwargs))

        @wraps(fn)
        def synchronous(*args: Any, **kwargs: Any) -> Any:
            if _active.get() is None:
                return fn(*args, **kwargs)
            with span(name):
                inputs(args, kwargs)
                return returned(fn(*args, **kwargs))

        return cast(F, asynchronous if inspect.iscoroutinefunction(fn) else synchronous)

    return decorate


class Sink(Protocol):
    def submit(self, project: UUID, data: Data) -> None: ...


@contextmanager
def separate_episode(
    sink: Sink | None, project: UUID, operation: str, tariffs: dict[str, Tariff] | None = None
) -> Iterator[None]:
    """A detached task may finish after its originating request has closed."""
    if sink is None:
        yield
        return
    upstream = _active.get()
    try:
        child = Episode(project, tariffs)
        if upstream and upstream[0].project == project:
            link("episode", child.id, "scheduled")
    except Exception:
        yield
        return
    try:
        with child.activate(), span(operation):
            if upstream and upstream[0].project == project:
                link("episode", upstream[0].id, "scheduled_by")
            yield
    finally:
        try:
            sink.submit(project, child.finish())
        except Exception:
            pass


@contextmanager
def evaluation_cell(
    sink: Sink | None, project: UUID, snapshot: UUID, run: str, case: str, variant: str
) -> Iterator[None]:
    with separate_episode(sink, project, "evaluation.legacy_cell"):
        current = _active.get()
        if sink and current and current[1]:
            try:
                link("evaluation_run", UUID(run), "input")
                link("snapshot", snapshot, "input")
                current[0].record(current[1], "cell", {"digest": digest([run, case, variant])})
            except Exception:
                current[0].lost += 1
        yield


def reservation_transition(released: bool, generation: int) -> None:
    current = _active.get()
    if current and current[1]:
        try:
            current[0].record(
                current[1], "reservation_transition", dict(released=released, generation=generation)
            )
        except Exception:
            current[0].lost += 1
