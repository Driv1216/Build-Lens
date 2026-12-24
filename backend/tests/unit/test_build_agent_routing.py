"""Scripted approval boundaries for Build and investigation model calls."""

import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest

from buildlens.application.investigations import Investigator
from buildlens.application.outbound_gate import CanonicalOutbound
from buildlens.application.routing import (
    RouteRefusedError,
    Routes,
    RouteStaleError,
    approval_digest,
    need,
)
from buildlens.domain.routing import ModelSpec, TaskClass
from buildlens.domain.source import digest
from tests.routing_support import NOW, MemoryStore, catalog, loopback, pin, policy
from tests.unit.test_build_agent import Provider, generate, prepared, preview
from tests.unit.test_investigation_context import checkpoint
from tests.unit.test_routing import attestation


def routing(provider: Provider, window: int = 100_000) -> tuple[Routes, MemoryStore]:
    spec = loopback(
        "http://127.0.0.1:19999", key="local/scripted", model="scripted", context_tokens=window
    )
    book = catalog(spec)
    store = MemoryStore(
        book, policy(book, pin("build_edit", spec.key), pin("investigation", spec.key))
    )

    def adapter(task: TaskClass, model: ModelSpec, maximum: int, inline: bool) -> Provider:
        assert not inline
        return provider

    return Routes(store, adapter, lambda: NOW), store


def test_build_route_covers_confirmation_but_gate_and_return_use_exact_bytes(
    tmp_path: Path,
) -> None:
    agent, state, legacy, returns, worker = prepared(tmp_path)
    provider = Provider()
    try:
        agent.routes, store = routing(provider)
        agent.inline_schema = False
        ready = preview(agent, state)
        assert ready.agent and ready.agent.pending
        pending = ready.agent.pending
        route = pending.route
        assert route and route.task == "build_edit"
        outbound = CanonicalOutbound(
            pending.provider, pending.model, pending.body, pending.settings
        )
        assert pending.request_digest == approval_digest(outbound.digest, route) != outbound.digest
        body: dict[str, Any] = outbound.body
        expected = need(
            "build_edit",
            body["instructions"],
            len(body["data"].encode()),
            body["schema"],
            agent.output_tokens,
            inline_schema=False,
        )
        assert store.rows[route.decision].decision.request == expected.request(NOW)
        assert generate(agent, ready).used["model_admissions"] == 1
        assert provider.calls == len(store.rows) == len(store.usages) == 1 and legacy.calls == 0
        assert returns.requests == [outbound.digest]
    finally:
        worker.close()


@pytest.mark.parametrize("change", ["POLICY_CHANGED", "ROUTING_DISABLED", "ROUTING_ENABLED"])
def test_build_stale_route_voids_without_charge(tmp_path: Path, change: str) -> None:
    agent, state, provider, returns, worker = prepared(tmp_path)
    try:
        routes, store = routing(provider)
        agent.inline_schema = False
        agent.routes = None if change == "ROUTING_ENABLED" else routes
        ready = preview(agent, state)
        assert ready.agent and ready.agent.pending
        pending = ready.agent.pending
        if change == "ROUTING_ENABLED":
            assert "route" not in pending.model_dump(mode="json")
            assert pending.configuration == digest(provider.config.as_dict())
            assert (
                pending.request_digest
                == CanonicalOutbound(
                    pending.provider, pending.model, pending.body, pending.settings
                ).digest
            )
            agent.routes = routes
        elif change == "ROUTING_DISABLED":
            agent.routes = None
        else:
            store.policies["active"] = None
        with pytest.raises(RouteStaleError) as error:
            generate(agent, ready)
        assert error.value.reason == change
        idle = agent.builds.store.get(state.grant.project, state.grant.run)
        assert idle.agent.phase == "idle" and idle.agent.pending is None
        assert idle.used == ready.used and not provider.calls and not store.usages
        agent.routes = None
        again = preview(agent, idle)
        assert again.agent and again.agent.pending
    finally:
        worker.close()


def test_build_rejects_oversized_render_before_approval(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    agent, state, provider, returns, worker = prepared(tmp_path)
    try:
        agent.routes, store = routing(provider, 30_000)
        agent.inline_schema = False
        original = provider.render

        def padded(*args: Any) -> CanonicalOutbound:
            outbound: CanonicalOutbound = original(*args)
            # Fit the Build work budget but exceed the declared model context.
            outbound.body["padding"] = "x" * (34_000 - outbound.size)
            return outbound

        monkeypatch.setattr(provider, "render", padded)
        with pytest.raises(RouteRefusedError, match="CONTEXT_TOO_SMALL"):
            preview(agent, state)
        idle = agent.builds.store.get(state.grant.project, state.grant.run)
        assert idle.agent.phase == "idle" and idle.agent.pending is None
        assert not provider.calls and not store.usages
    finally:
        worker.close()


@pytest.mark.parametrize("change", ["ELIGIBILITY_CHANGED", "ROUTING_DISABLED"])
def test_investigation_local_only_requires_current_attestation(change: str) -> None:
    state = checkpoint(1, 32)
    state.evidence[0].disclosure.update(classification="local_only", dependencies=["receipt"])
    provider = Provider()
    routes, store = routing(provider)
    records = SimpleNamespace(get=lambda *_: state, duplicate=lambda *_: False)
    service = Investigator(records, None, lambda _: {}, lambda: provider, routes=routes)  # type: ignore[arg-type]
    state.model_due = True
    service._preview(state)
    assert state.status == "running" and not state.pending and not state.model_due
    assert "PINNED_MODEL_INELIGIBLE" in state.limits
    store.attested.append(attestation(routes.catalog(), "local/scripted"))
    service._preview(state)
    pending = state.pending
    assert pending and pending.route and pending.route.locality == "loopback_attested"
    if change == "ROUTING_DISABLED":
        service.routes = None
    else:
        store.attested.clear()
    with pytest.raises(RouteStaleError) as error:
        asyncio.run(service.preview(state.project, state.id))
    assert error.value.reason == change
    with pytest.raises(RouteStaleError):
        asyncio.run(
            service.approve(state.project, state.id, state.checkpoint, uuid4(), pending.digest)
        )
    assert not pending.consumed and not provider.calls and not store.usages


def test_investigation_refuses_oversized_render_without_approval(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    state = checkpoint(0, 0)
    provider = Provider()
    routes, store = routing(provider, 22_000)
    original = provider.render

    def padded(*args: Any) -> CanonicalOutbound:
        outbound = original(*args)
        outbound.body["padding"] = "x" * (26_000 - outbound.size)
        return outbound

    monkeypatch.setattr(provider, "render", padded)
    service = Investigator(None, None, lambda _: {}, lambda: provider, routes=routes)  # type: ignore[arg-type]
    service._preview(state)
    assert "CONTEXT_TOO_SMALL" in state.limits
    assert state.status == "running" and state.pending is None
    assert len(store.rows) == 1 and not store.usages and not provider.calls


def test_investigation_legacy_preview_matches_canonical_and_switch_invalidates_it() -> None:
    state = checkpoint(0, 0)
    provider = Provider()
    records = SimpleNamespace(get=lambda *_: state, duplicate=lambda *_: False)
    service = Investigator(records, None, lambda _: {}, lambda: provider)  # type: ignore[arg-type]
    service._preview(state)
    pending = state.pending
    assert pending and "route" not in pending.model_dump(mode="json")
    outbound = service._canonical(state, provider, pending.id)
    assert pending.digest == outbound.digest
    assert pending.configuration_digest == digest(provider.config.as_dict())
    payload = asyncio.run(service.preview(state.project, state.id))
    assert payload["canonical"] == outbound.data.decode() and payload["digest"] == outbound.digest
    assert "route" not in payload and "request_digest" not in payload
    service.routes, store = routing(provider)
    with pytest.raises(RouteStaleError):
        asyncio.run(
            service.approve(state.project, state.id, state.checkpoint, uuid4(), pending.digest)
        )
    assert not store.rows and not provider.calls
