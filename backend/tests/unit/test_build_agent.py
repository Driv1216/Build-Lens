import asyncio
import json
from pathlib import Path
from threading import BoundedSemaphore
from time import monotonic
from uuid import UUID, uuid4

import pytest
from pydantic import ValidationError

from buildlens.application.build_agent import AgentInputs, CodingAgent, coding_schema
from buildlens.application.build_intelligence import CandidateIntelligence
from buildlens.application.outbound_gate import CanonicalOutbound, GateTicket, ProviderResult
from buildlens.application.tools import Dispatcher, ToolError, Work
from buildlens.domain.build_agent import AgentDecision
from buildlens.domain.build_run import BuildRun
from buildlens.domain.semantic_generation import ProviderConfig
from buildlens.infrastructure.build_candidate_parser import SupervisedCandidateAnalyzer
from buildlens.infrastructure.structural.supervisor import SupervisedSourceReader
from tests.unit.test_build_candidate_intelligence import Facts
from tests.unit.test_build_runs import setup_service


class Provider:
    config = ProviderConfig(
        "local", "scripted", {}, "fixture.v1", {}, base_url="http://127.0.0.1:19999"
    )

    def __init__(self) -> None:
        self.calls = 0
        self.body = {
            "rationale": "Read the current candidate before proposing an edit",
            "action": {
                "kind": "read_ranges",
                "ranges": [
                    {"path": "src/main.py", "start_line": 1, "max_lines": 400, "segment": 0}
                ],
            },
        }
        self.before_return = lambda: None

    def status(self) -> dict[str, object]:
        return {"available": True}

    def render(
        self, instructions: str, data: str, schema: dict[str, object], max_output_tokens: int
    ) -> CanonicalOutbound:
        return CanonicalOutbound(
            "local",
            "scripted",
            {"instructions": instructions, "data": data, "schema": schema},
            {"max_output_tokens": max_output_tokens},
        )

    async def send(
        self, canonical: CanonicalOutbound, ticket: GateTicket, timeout_seconds: float
    ) -> ProviderResult:
        ticket.redeem(canonical)
        self.calls += 1
        self.before_return()
        return ProviderResult(json.dumps(self.body), "completed", "scripted", 100, 100)

    async def close(self) -> None:
        pass


class Returns:
    def __init__(self) -> None:
        self.responses: list[ProviderResult] = []
        self.requests: list[str] = []

    def retain(
        self, project: UUID, run: UUID, attempt: UUID, request: str, result: ProviderResult
    ) -> None:
        self.responses.append(result)
        self.requests.append(request)


def prepared(tmp_path: Path):  # type: ignore[no-untyped-def]
    builds, initial, store, baseline = setup_service(tmp_path)
    ready = builds.approve(
        initial.grant.project,
        initial.grant.run,
        initial.generation,
        uuid4(),
        initial.grant.fingerprint,
    )
    worker = SupervisedSourceReader(max_rss_bytes=1024**3)
    intelligence = CandidateIntelligence(builds, Facts(store), SupervisedCandidateAnalyzer(worker))
    dispatcher = Dispatcher([], lambda _: {}, lambda _: None, BoundedSemaphore(1), 65536)
    provider, returns = Provider(), Returns()
    agent = CodingAgent(
        builds, AgentInputs(builds, intelligence, dispatcher), lambda: provider, returns
    )
    return agent, ready, provider, returns, worker


def preview(agent: CodingAgent, state: BuildRun) -> BuildRun:
    return asyncio.run(
        agent.preview(
            state.grant.project,
            state.grant.run,
            state.generation,
            uuid4(),
            ("src/main.py",),
            Work(monotonic() + 10),
        )
    )


def generate(agent: CodingAgent, state: BuildRun, request: UUID | None = None) -> BuildRun:
    assert state.agent and state.agent.pending
    return asyncio.run(
        agent.generate(
            state.grant.project,
            state.grant.run,
            state.generation,
            request or uuid4(),
            state.agent.pending.request_digest,
            Work(monotonic() + 10),
        )
    )


def test_exact_preview_is_required_and_a_model_decision_has_no_write_authority(
    tmp_path: Path,
) -> None:
    agent, initial, provider, returns, worker = prepared(tmp_path)
    try:
        state = preview(agent, initial)
        assert state.agent and state.agent.pending
        assert provider.calls == 0
        pending = state.agent.pending
        request = uuid4()
        with pytest.raises(ToolError, match="OUTBOUND_CHANGED"):
            asyncio.run(
                agent.generate(
                    state.grant.project,
                    state.grant.run,
                    state.generation,
                    request,
                    "0" * 64,
                    Work(monotonic() + 10),
                )
            )
        assert provider.calls == 0
        decided = generate(agent, state, request)
        assert decided.agent and decided.agent.phase == "action_ready"
        assert decided.checkpoint == initial.checkpoint
        assert decided.used["model_admissions"] == 1
        # The provider reported 100 input and 100 output tokens, so the rest is returned.
        assert decided.used["model_tokens"] == 200 < pending.token_reservation
        assert generate(agent, state, request) == decided
        assert provider.calls == 1
        advanced = agent.advance(
            state.grant.project,
            state.grant.run,
            decided.generation,
            uuid4(),
            Work(monotonic() + 10),
        )
        assert advanced.agent and advanced.agent.phase == "idle"
        assert advanced.agent.observations[-1].payload["outbound_allowed"] is True
        assert advanced.checkpoint == initial.checkpoint
        assert len(returns.responses) == 1
        assert state.used["source_bytes"] == len(b"x = 1\n")
        assert advanced.used["source_bytes"] == 2 * len(b"x = 1\n")
    finally:
        worker.close()


def test_cancellation_retains_return_and_consumption_without_publishing_model_authority(
    tmp_path: Path,
) -> None:
    agent, initial, provider, returns, worker = prepared(tmp_path)
    try:
        state = preview(agent, initial)

        def cancel() -> None:
            current = agent.builds.store.get(state.grant.project, state.grant.run)
            agent.builds.cancel(state.grant.project, state.grant.run, current.generation, uuid4())

        provider.before_return = cancel
        with pytest.raises(ToolError, match="BUILD_GENERATION_CHANGED"):
            generate(agent, state)
        current = agent.builds.store.get(state.grant.project, state.grant.run)
        assert current.status == "cancelled" and current.used["model_admissions"] == 1
        assert current.agent and current.agent.pending is None
        assert len(returns.responses) == 1
    finally:
        worker.close()


def test_invalid_or_scope_expanding_model_actions_cannot_gain_authority(tmp_path: Path) -> None:
    agent, initial, provider, returns, worker = prepared(tmp_path)
    try:
        provider.body = {
            "rationale": "Pretend verification is complete",
            "action": {"kind": "verified", "apply": True},
        }
        state = preview(agent, initial)
        rejected = generate(agent, state)
        assert rejected.agent and rejected.agent.phase == "idle"
        assert rejected.agent.observations[-1].payload["code"] == "BUILD_AGENT_INVALID_DECISION"
        assert rejected.checkpoint == initial.checkpoint and rejected.status == "ready"
        # Only a stopped process leaves a round running.
        current = rejected.changed(agent=rejected.agent.model_copy(update={"phase": "preparing"}))
        agent.builds.store.compare_swap(rejected, current, uuid4(), "fixture", "fixture")
        recovered = agent.recover(
            current.grant.project,
            current.grant.run,
            current.generation,
            uuid4(),
            current.fingerprint,
        )
        assert recovered.agent and recovered.agent.phase == "paused"
        assert recovered.used == current.used
        with pytest.raises(ToolError, match="NOT_IDLE"):
            preview(agent, recovered)
        resumed = agent.resume(
            recovered.grant.project,
            recovered.grant.run,
            recovered.generation,
            uuid4(),
            recovered.fingerprint,
        )
        assert resumed.agent and resumed.agent.phase == "idle"
        assert resumed.used == recovered.used
        with pytest.raises(ValidationError):
            AgentDecision.model_validate(
                {"rationale": "Expand", "action": {"kind": "edit_candidate", "scope": ["/etc"]}}
            )
    finally:
        worker.close()


def test_provider_schema_has_closed_objects_required_fields_and_supported_unions() -> None:
    schema = coding_schema()

    def inspect(value: object) -> None:
        if isinstance(value, dict):
            assert "oneOf" not in value and "default" not in value and "discriminator" not in value
            if value.get("type") == "object":
                assert value["additionalProperties"] is False
                assert set(value["required"]) == set(value["properties"])
            for child in value.values():
                inspect(child)
        elif isinstance(value, list):
            for child in value:
                inspect(child)

    inspect(schema)


def test_repeated_scope_violation_stops_and_requires_owner_resumption(tmp_path: Path) -> None:
    agent, initial, provider, returns, worker = prepared(tmp_path)
    try:
        from hashlib import sha256

        provider.body = {
            "rationale": "Try a forbidden edit",
            "action": {
                "kind": "edit_candidate",
                "task": "source",
                "batch": {
                    "contract": "build-edit.v2",
                    "checkpoint": initial.checkpoint,
                    "operations": [
                        {
                            "effect": "replace_text",
                            "path": "../outside.py",
                            "expected_blob": sha256(b"x = 1\n").hexdigest(),
                            "old": "1",
                            "new": "2",
                            "start_line": None,
                        }
                    ],
                },
            },
        }
        current = initial
        for _ in range(initial.grant.budget.work.repair_attempts_per_failure):
            pending = preview(agent, current)
            proposed = generate(agent, pending)
            current = agent.advance(
                current.grant.project,
                current.grant.run,
                proposed.generation,
                uuid4(),
                Work(monotonic() + 10),
            )
        assert current.agent and current.agent.phase == "paused"
        assert current.agent.stop_reason == "repeated_failure"
        assert current.checkpoint == initial.checkpoint
        assert current.used["edit_batches"] == initial.grant.budget.work.repair_attempts_per_failure
        assert not (tmp_path.parent / "outside.py").exists()
        with pytest.raises(ToolError, match="NOT_IDLE"):
            preview(agent, current)
        resumed = agent.resume(
            current.grant.project,
            current.grant.run,
            current.generation,
            uuid4(),
            current.fingerprint,
        )
        assert resumed.agent and resumed.agent.failures == current.agent.failures
        assert resumed.used == current.used
    finally:
        worker.close()
