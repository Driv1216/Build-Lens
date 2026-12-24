"""Stage 34: deterministic choice, frozen approvals, local hardening and unchanged legacy bytes."""

from __future__ import annotations

import asyncio
import itertools
import json
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from pydantic import ValidationError

from buildlens.application.multimodal import MediaAsk, Search, answer
from buildlens.application.outbound_gate import (
    OutboundGate,
    ProviderCallError,
    SensitiveOutboundError,
)
from buildlens.application.plan_state import Pending
from buildlens.application.routing import (
    ContextAdmissionError,
    RoutedGenerator,
    RouteRefusedError,
    Routes,
    RouteStaleError,
    actual_usd,
    approval_digest,
    ceiling_usd,
    decide,
    disclosure_class,
    input_tokens_upper,
    need,
    price_in_force,
    result_codes,
    route_of,
    routed_generator,
    sendable,
    text_tokens_upper,
)
from buildlens.application.routing_replay import evidence_of, replay, shadow_comparison
from buildlens.application.tool_policy import Disclosure
from buildlens.application.tools import ToolError
from buildlens.core.config import Settings
from buildlens.domain.multimodal import EngineeringEvidenceSet, Evidence
from buildlens.domain.routing import (
    Attestation,
    CatalogDraft,
    CatalogRevision,
    ModelProfile,
    QualityEvidence,
    RouteRequest,
    TaskRule,
)
from buildlens.domain.source import digest
from buildlens.infrastructure.generation.local_probe import probe
from buildlens.infrastructure.generation.local_schema import conforms
from buildlens.infrastructure.generation.semantic_gemini import GeminiSemanticGenerator
from buildlens.infrastructure.generation.semantic_local import LocalLimits, LoopbackGenerator
from buildlens.infrastructure.generation.semantic_openai import OpenAISemanticGenerator
from buildlens.infrastructure.routing_desk import ROUTED_TASKS, from_settings
from buildlens.infrastructure.runtime import semantic_generator
from tests.routing_support import (
    NOW,
    WEIGHTS,
    MemoryStore,
    catalog,
    cloud,
    loopback,
    pin,
    policy,
    price,
)
from tests.unit.test_outbound_screening import TOKEN

PROJECT = UUID(int=1)
CONTRACT = "c" * 64
SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"a": {"type": "string"}},
    "required": ["a"],
    "additionalProperties": False,
}


def request(**changes: Any) -> RouteRequest:
    values: dict[str, Any] = dict(
        task="planning",
        contract_digest=CONTRACT,
        input_tokens_upper=10_000,
        max_output_tokens=2_000,
        needs=("json_schema",),
        disclosure="approval_required",
        at=NOW,
    )
    found: RouteRequest = RouteRequest.model_validate(values | changes)
    return found


def profiles(book: CatalogRevision, **changes: Any) -> dict[str, ModelProfile]:
    values: dict[str, Any] = dict(
        config_digest="1" * 64, evidence_profile="2" * 64, configured=True
    )
    return {
        spec.key: ModelProfile.model_validate(dict(key=spec.key) | values | changes)
        for spec in book.models
    }


def proof(key: str, **changes: Any) -> QualityEvidence:
    values: dict[str, Any] = dict(
        id=uuid4(),
        model_key=key,
        config_profile_digest="2" * 64,
        task="planning",
        contract_digest=CONTRACT,
        experiment=uuid4(),
        split="holdout",
        decision="noninferior",
        clusters=40,
        estimator="paired-score.v1",
        recorded_at=NOW,
    )
    found: QualityEvidence = QualityEvidence.model_validate(values | changes)
    return found


def attestation(book: CatalogRevision, key: str) -> Attestation:
    return Attestation(
        id=uuid4(),
        model_key=key,
        catalog_digest=book.digest,
        server="ollama",
        weights_digest=WEIGHTS,
        cloud_features_disabled=True,
        attested_by="operator",
        attested_at=NOW,
    )


# ------------------------------------------------------------------ decision


def test_unqualified_model_runs_only_through_an_explicit_pin() -> None:
    book = catalog(cloud("a"), cloud("b"))
    keys = ("openai/a", "openai/b")
    open_rule = policy(book, TaskRule(task="planning", allowed=keys))
    refused = decide(request(), book, open_rule, [], profiles=profiles(book))
    assert refused.selected is None and refused.reason == "NO_QUALIFIED_ROUTE"
    assert all(item.reasons == ("NOT_QUALIFIED",) for item in refused.candidates)
    pinned = policy(
        book,
        TaskRule(task="planning", allowed=keys, pinned="openai/b", allow_unqualified=True),
    )
    chosen = decide(request(), book, pinned, [], profiles=profiles(book))
    assert chosen.selected == "openai/b" and chosen.reason == "OPERATOR_PINNED_UNQUALIFIED"
    with pytest.raises(ValidationError):
        TaskRule(task="planning", allowed=keys, allow_unqualified=True)


def test_an_ineligible_pin_is_refused_and_never_falls_back() -> None:
    book = catalog(cloud("a"), cloud("b", enabled=False))
    keys = ("openai/a", "openai/b")
    rule = TaskRule(task="planning", allowed=keys, pinned="openai/b", allow_unqualified=True)
    found = decide(request(), book, policy(book, rule), [], profiles=profiles(book))
    assert found.selected is None and found.reason == "PINNED_MODEL_INELIGIBLE"
    other, asked = found.candidate("openai/a"), found.candidate("openai/b")
    assert other and asked
    assert other.reasons == ("NOT_PINNED",) and asked.reasons == ("DISABLED",)


def test_cheapest_qualified_wins_with_stable_ties_and_any_input_order() -> None:
    models = [
        cloud("dear", prices=(price("9"),)),
        cloud("cheap", prices=(price("1"),)),
        cloud("tied", prices=(price("1"),)),
        cloud("unpriced"),
    ]
    keys = ("openai/unpriced", "openai/tied", "openai/cheap", "openai/dear")
    proofs, seen = [proof(key) for key in keys], set()
    for order in itertools.permutations(models):
        book = catalog(*order)
        rule = policy(book, TaskRule(task="planning", allowed=keys))
        found = decide(request(), book, rule, proofs, profiles=profiles(book))
        seen.add((found.selected, found.reason, found.candidates))
    assert len(seen) == 1
    assert seen.pop()[:2] == ("openai/tied", "CHEAPEST_QUALIFIED")


@pytest.mark.parametrize(
    ("spec", "asked", "code"),
    [
        ({"context_tokens": 11_999}, {}, "CONTEXT_TOO_SMALL"),
        ({"max_output_tokens": 1_999}, {}, "OUTPUT_LIMIT"),
        ({"capabilities": ()}, {}, "CAPABILITY_MISSING"),
        ({}, {"needs": ("image_input",)}, "CAPABILITY_MISSING"),
        ({}, {"disclosure": "local_only"}, "DISCLOSURE_LOCAL_ONLY"),
        ({}, {"disclosure": "unknown"}, "DISCLOSURE_UNKNOWN"),
        (
            {"provider": "gemini", "key": "gemini/a"},
            {"task": "media_vision"},
            "ADAPTER_UNSUPPORTED",
        ),
    ],
)
def test_each_hard_limit_is_reported(
    spec: dict[str, Any], asked: dict[str, Any], code: str
) -> None:
    model = cloud("a", **spec)
    book = catalog(model)
    needed = request(**asked)
    found = decide(
        needed, book, policy(book, pin(needed.task, model.key)), [], profiles=profiles(book)
    )
    assert found.selected is None and code in found.candidates[0].reasons


def test_budget_needs_a_known_price_and_configuration() -> None:
    limit = Decimal("0.02")
    for prices, code in ((), "PRICE_UNKNOWN"), ((price("5"),), "OVER_BUDGET"):
        book = catalog(cloud("a", prices=prices))
        rule = policy(book, pin("planning", "openai/a", max_usd=limit))
        found = decide(request(), book, rule, [], profiles=profiles(book))
        assert found.candidates[0].reasons == (code,)
    book = catalog(cloud("a", prices=(price("1"),)))
    rule = policy(book, pin("planning", "openai/a", max_usd=limit))
    found = decide(request(), book, rule, [], profiles=profiles(book))
    assert found.selected and found.candidates[0].ceiling_usd == Decimal("0.014")
    unset = decide(request(), book, rule, [], profiles=profiles(book, configured=False))
    assert unset.candidates[0].reasons == ("NOT_CONFIGURED",)


def test_missing_or_unbound_policy_routes_nothing() -> None:
    book, newer = catalog(cloud("a")), catalog(cloud("a"), revision=2)
    rule = pin("planning", "openai/a")
    for active, code in (
        (None, "POLICY_MISSING"),
        (policy(newer, rule), "POLICY_CATALOG_CHANGED"),
        (policy(book, pin("teaching", "openai/a")), "TASK_NOT_ROUTED"),
    ):
        found = decide(request(), book, active, [], profiles=profiles(book))
        assert found.selected is None and found.reason == code


@pytest.mark.parametrize(
    ("changes", "expected"),
    [
        ({}, "qualified"),
        ({"split": "development"}, "failed"),
        ({"decision": "inconclusive"}, "failed"),
        ({"estimator": None}, "failed"),
        ({"contract_digest": "d" * 64}, "stale"),
        ({"config_profile_digest": "e" * 64}, "stale"),
    ],
)
def test_only_matching_holdout_evidence_qualifies(changes: dict[str, Any], expected: str) -> None:
    book = catalog(cloud("a"))
    rule = policy(book, TaskRule(task="planning", allowed=("openai/a",)))
    older = proof("openai/a", recorded_at=NOW - timedelta(days=1))
    found = decide(
        request(), book, rule, [older, proof("openai/a", **changes)], profiles=profiles(book)
    )
    assert found.candidates[0].qualification == expected
    assert (found.selected is not None) == (expected == "qualified")


def test_disclosure_and_locality_matrix() -> None:
    model = loopback()
    book = catalog(model, cloud("a"))
    held = [attestation(book, model.key)]
    for key, attested, disclosure, sent in (
        (model.key, False, "approval_required", True),
        (model.key, False, "local_only", False),
        (model.key, True, "local_only", True),
        (model.key, True, "unknown", False),
        ("openai/a", True, "local_only", False),
    ):
        found = decide(
            request(disclosure=disclosure),
            book,
            policy(book, pin("planning", key)),
            [],
            profiles=profiles(book),
            attestations=held if attested else [],
        )
        assert (found.selected == key) is sent, (key, attested, disclosure)
    # A catalog change ends the attestation, because the weights or server may have changed.
    newer = catalog(model, revision=2)
    rule = policy(newer, pin("planning", model.key, require_local=True))
    lapsed = decide(request(), newer, rule, [], profiles=profiles(newer), attestations=held)
    assert lapsed.candidates[0].reasons == ("LOCALITY_NOT_ATTESTED",)


def test_disclosure_helpers() -> None:
    def item(kind: str, *dependencies: str) -> Disclosure:
        found: Disclosure = Disclosure.model_validate(
            dict(classification=kind, dependencies=list(dependencies), content_digest="x")
        )
        return found

    local, approved, unknown = (
        item("local_only", "a"),
        item("approval_required", "a"),
        item("unknown"),
    )
    assert disclosure_class([]) == "approval_required"
    assert disclosure_class([approved, local]) == "local_only"
    assert disclosure_class([local, unknown]) == "unknown"
    assert disclosure_class([item("approval_required")]) == "unknown"
    assert sendable(local, "loopback_attested")
    assert not sendable(local, "loopback_unattested") and not sendable(local, "cloud")
    assert sendable(approved, "cloud") and not sendable(unknown, "loopback_attested")


# ------------------------------------------------------------------ prices


def test_price_windows_tiers_and_unknowns() -> None:
    model = cloud(
        prices=(
            price("0.75", end=date(2026, 12, 31)),
            price("1.50", start=date(2027, 1, 1)),
            price("0.10", end=date(2026, 12, 31), tier=1_000, write="0.20"),
        )
    )
    last, first = datetime(2026, 12, 31, 23, 59, tzinfo=UTC), datetime(2027, 1, 1, tzinfo=UTC)

    def incoming(at: datetime, tokens: int) -> Decimal | None:
        found = price_in_force(model, at, tokens)
        return found.tariff.input_usd_per_million if found else None

    assert incoming(last, 1_001) == Decimal("0.75") and incoming(first, 1_001) == Decimal("1.50")
    assert incoming(last, 1_000) == Decimal("0.10")
    assert incoming(datetime(2025, 1, 1, tzinfo=UTC), 1) is None
    # A cache write may cost more than plain input, so the ceiling charges the dearer one.
    assert ceiling_usd(price_in_force(model, last, 1_000), 1_000_000, 0) == Decimal("0.20")
    assert ceiling_usd(None, 1, 1) is None
    assert actual_usd(model, last, 2_000, 1_000, 0, 0) == Decimal("0.0035")
    assert actual_usd(model, last, 2_000, None, 0, 0) is None
    assert actual_usd(model, last, 1_000, 1, 0, 0) is None  # cache writes are not reported
    with pytest.raises(ValidationError):
        cloud(prices=(price("1"), price("2", start=date(2026, 6, 1))))


# ------------------------------------------------------------------ frozen approvals


class Wire:
    """A counting chat-completions transport shared by every adapter built from it."""

    def __init__(self, reply: Callable[[dict[str, Any]], httpx.Response] | None = None) -> None:
        self.sent: list[dict[str, Any]] = []
        self.reply = reply or (lambda _: chat('{"a":"b"}'))

    def __call__(self, incoming: httpx.Request) -> httpx.Response:
        self.sent.append(json.loads(incoming.content))
        return self.reply(self.sent[-1])


def chat(text: str, **changes: Any) -> httpx.Response:
    values = dict(
        model="stub-model-1",
        choices=[{"message": {"content": text}, "finish_reason": "stop"}],
        usage={"prompt_tokens": 100, "completion_tokens": 5},
    )
    return httpx.Response(200, json=values | changes)


class Setup:
    def __init__(self, wire: Wire | None = None, **spec: Any) -> None:
        self.wire, self.spec, self.now = wire or Wire(), loopback(**spec), NOW
        self.book = catalog(self.spec, cloud("a"))
        self.store = MemoryStore(self.book, policy(self.book, pin("planning", self.spec.key)))
        self.url: str | None = None
        self.routes = Routes(self.store, self.build, lambda: self.now)

    def build(self, task: str, spec: Any, tokens: int, inline: bool) -> Any:
        if spec.provider != "local":
            return OpenAISemanticGenerator("key", spec.model, tokens)
        return LoopbackGenerator(
            self.url or spec.base_url,
            spec.model,
            tokens,
            httpx.MockTransport(self.wire),
            LocalLimits(spec.context_tokens),
        )

    def generator(self, **changes: Any) -> RoutedGenerator:
        wanted = need("planning", "Follow.", 500, SCHEMA, 100, **changes)
        found = routed_generator(self.routes, never, PROJECT, need=wanted)
        assert isinstance(found, RoutedGenerator)
        return found

    def resume(self, generator: RoutedGenerator) -> Any:
        return routed_generator(self.routes, never, PROJECT, route=generator.route)


def never() -> Any:
    raise AssertionError("The unrouted provider must not be used")


def send(generator: Any, data: str = "{}", timeout: float = 5) -> Any:
    canonical = generator.render("Follow.", data, SCHEMA, 100)
    gate = OutboundGate(uuid4(), uuid4())
    return asyncio.run(
        gate.send(generator, canonical, gate.mint(uuid4(), canonical.digest), timeout)
    )


def test_approved_route_runs_once_and_records_reported_usage() -> None:
    setup = Setup(prices=(price("1", "2"),))
    preview = setup.generator()
    assert preview.route.label == "operator choice, unqualified"
    result = send(setup.resume(preview))
    assert result.state == "completed" and len(setup.wire.sent) == 1
    usage = setup.store.usages[0]
    assert usage.decision == preview.route.decision
    assert (usage.input_tokens, usage.output_tokens, usage.returned_model) == (
        100,
        5,
        "stub-model-1",
    )
    assert usage.actual_usd is None  # the loopback server does not report cached tokens


@pytest.mark.parametrize("status", [429, 500, 503])
def test_provider_failure_never_reaches_another_model(status: int) -> None:
    setup = Setup(Wire(lambda _: httpx.Response(status, headers={"retry-after": "1"})))
    with pytest.raises(ProviderCallError):
        send(setup.resume(setup.generator()))
    assert len(setup.wire.sent) == 1 and len(setup.store.usages) == 1
    assert [row.decision.selected for row in setup.store.rows.values()] == [setup.spec.key]


def test_sensitive_content_is_refused_before_any_connection() -> None:
    setup = Setup()
    with pytest.raises(SensitiveOutboundError):
        send(setup.generator(), json.dumps({"key": TOKEN}))
    assert not setup.wire.sent


def test_any_change_to_the_approved_route_is_stale() -> None:
    def changed(setup: Setup) -> None:
        setup.store.book = catalog(*setup.book.models, revision=2)

    def repinned(setup: Setup) -> None:
        setup.store.policies["active"] = policy(setup.book, pin("planning", "openai/a"), revision=2)

    def moved(setup: Setup) -> None:
        setup.url = "http://127.0.0.1:9"

    def dated(setup: Setup) -> None:
        setup.now = datetime(2027, 1, 1, tzinfo=UTC)

    def proven(setup: Setup) -> None:
        setup.store.proofs = [proof(setup.spec.key)]

    def lost(setup: Setup) -> None:
        setup.store.rows.clear()

    for change, reason in (
        (changed, "CATALOG_CHANGED"),
        (repinned, "POLICY_CHANGED"),
        (moved, "CONFIGURATION_CHANGED"),
        (dated, "PRICE_WINDOW_CHANGED"),
        (proven, "ELIGIBILITY_CHANGED"),
        (lost, "DECISION_UNAVAILABLE"),
    ):
        setup = Setup(prices=(price(end=date(2026, 12, 31)), price(start=date(2027, 1, 1))))
        approved = setup.generator()
        assert route_of(setup.resume(approved)) == approved.route
        change(setup)
        with pytest.raises(RouteStaleError) as caught:
            setup.resume(approved)
        assert caught.value.reason == reason and caught.value.code == "ROUTE_STALE"
        assert not setup.wire.sent


def test_toggling_routing_between_preview_and_execution_is_stale() -> None:
    setup = Setup()
    approved = setup.generator()
    with pytest.raises(RouteStaleError) as off:
        routed_generator(None, never, PROJECT, route=approved.route)
    with pytest.raises(RouteStaleError) as on:
        routed_generator(setup.routes, never, PROJECT)
    assert (off.value.reason, on.value.reason) == ("ROUTING_DISABLED", "ROUTING_ENABLED")


def test_refusals_and_shadow_choices_are_retained() -> None:
    setup = Setup()
    setup.store.policies["shadow"] = policy(setup.book, pin("planning", "openai/a"), revision=2)
    active = setup.generator()
    rows = list(setup.store.rows.values())
    assert [row.decision.selected for row in rows] == [setup.spec.key, "openai/a"]
    assert rows[1].shadow_of == active.route.decision
    with pytest.raises(RouteRefusedError) as refused:
        setup.generator(disclosure="local_only")
    assert refused.value.code == "PINNED_MODEL_INELIGIBLE"
    assert refused.value.decision in setup.store.rows
    compared = shadow_comparison([rows[0]], [rows[1]])
    assert compared["changes"][0]["after"] == "openai/a"
    assert "quality is not measured" in compared["measures"]


def test_replay_reports_changes_without_quality_claims() -> None:
    setup = Setup(prices=(price("1", "2"),))
    send(setup.generator())
    rows = [row for row in setup.store.rows.values()]
    proposed = policy(setup.book, pin("planning", "openai/a", max_usd=Decimal(1)))

    def redecide(before: Any) -> Any:
        return decide(before.request, setup.book, proposed, [], profiles=profiles(setup.book))

    found = replay(rows, redecide)
    group = found["tasks"]["planning"]
    assert group["newly_refused"] == 1 and Decimal(group["ceiling_usd_before"]) > 0
    assert found["changes"][0]["previous_model_rejections"] == ["NOT_ALLOWED", "NOT_PINNED"]
    assert "quality is not measured" in found["measures"]


# ------------------------------------------------------------------ evidence


def test_only_an_experiment_that_varied_the_model_is_evidence() -> None:
    def arm(profile: str) -> dict[str, Any]:
        return dict(
            name=profile[0],
            generation_model=dict(
                model_key="openai/a",
                config_profile_digest=profile * 64,
                task="planning",
                contract_digest=CONTRACT,
            ),
        )

    result = dict(unresolved=0, decision="noninferior", paired_clusters=40)
    today = dict(arms=[dict(name="lexical", mode="lexical"), dict(name="hybrid", mode="hybrid")])
    for registration in (today, dict(arms=[arm("1")]), dict(arms=[arm("1"), arm("1")])):
        with pytest.raises(ToolError, match="EVIDENCE_NOT_MODEL_COMPARISON"):
            evidence_of(uuid4(), registration, "holdout", result, NOW)
    compared = dict(arms=[arm("1"), arm("2")])
    with pytest.raises(ToolError, match="EVIDENCE_INCOMPLETE"):
        evidence_of(uuid4(), compared, "holdout", result | dict(unresolved=1), NOW)
    assert not evidence_of(uuid4(), compared, "holdout", result, NOW).passes
    named = result | dict(estimator="paired-score.v1")
    assert evidence_of(uuid4(), compared, "holdout", named, NOW).passes
    assert not evidence_of(uuid4(), compared, "development", named, NOW).passes


# ------------------------------------------------------------------ loopback adapter


def local(wire: Wire, context: int | None = 4_000) -> LoopbackGenerator:
    return LoopbackGenerator(
        "http://127.0.0.1:11434",
        "stub-model-1",
        100,
        httpx.MockTransport(wire),
        LocalLimits(context) if context else None,
    )


@pytest.mark.parametrize(
    ("reply", "code"),
    [
        (chat('{"a":"b"}', usage={"prompt_tokens": 3}), "LOCAL_CONTEXT_SUSPECT"),
        (chat('{"a":"b"}', usage={}), "LOCAL_CONTEXT_SUSPECT"),
        (chat('{"a":"b"}', model="other"), "LOCAL_MODEL_MISMATCH"),
        (chat('{"a":1}'), "LOCAL_SCHEMA_INVALID"),
        (chat("Sure! Here it is."), "LOCAL_SCHEMA_INVALID"),
    ],
)
def test_suspicious_local_replies_are_incomplete(reply: httpx.Response, code: str) -> None:
    content = reply.content

    def answer_with(_: dict[str, Any]) -> httpx.Response:
        return httpx.Response(200, content=content)

    result = send(local(Wire(answer_with)))
    assert result.state == "incomplete" and result_codes(result) == (code,)
    # Without a declared window the adapter behaves as it did before Stage 34.
    assert send(local(Wire(answer_with), None)).state == "completed"


def test_local_requests_that_may_not_fit_are_never_sent() -> None:
    wire = Wire()
    with pytest.raises(ContextAdmissionError):
        send(local(wire, 1_000), json.dumps("x" * 900))
    assert not wire.sent
    assert send(local(wire, None), json.dumps("x" * 900)).state == "completed"


def test_a_timeout_uses_the_model_limit_and_is_not_retried() -> None:
    def slow(incoming: httpx.Request) -> httpx.Response:
        seen.append(incoming.extensions["timeout"]["read"])
        raise httpx.ReadTimeout("slow")

    seen: list[float] = []
    setup = Setup(timeout_seconds=2)
    setup.wire = slow  # type: ignore[assignment]
    with pytest.raises(ProviderCallError, match="timeout"):
        send(setup.generator(), timeout=50)
    assert seen == [2]


@pytest.mark.parametrize("data", ["{}", json.dumps({"a": 'é\n"' * 50}), json.dumps(["日本"] * 40)])
def test_the_early_bound_covers_every_rendered_request(data: str) -> None:
    for adapter, inline in (
        (LoopbackGenerator("http://127.0.0.1:1", "m", 100), True),
        (OpenAISemanticGenerator("k", "m", 100), True),
        (GeminiSemanticGenerator("k", "m", 100, inline_schema=True), True),
        (GeminiSemanticGenerator("k", "m", 100, inline_schema=False), False),
    ):
        canonical = adapter.render("Follow.", data, SCHEMA, 100)
        early = text_tokens_upper("Follow.", len(data.encode()), SCHEMA, inline_schema=inline)
        assert input_tokens_upper(canonical) <= early


def test_schema_subset_validator() -> None:
    schema = {
        "$defs": {"item": {"type": "object", "properties": {"n": {"type": "integer", "minimum": 0}},
                           "required": ["n"], "additionalProperties": False}},
        "type": "array",
        "maxItems": 2,
        "items": {"anyOf": [{"$ref": "#/$defs/item"}, {"type": "null"}, {"enum": ["x"]}]},
    }  # fmt: skip
    assert conforms('[{"n":1},null]', schema) and conforms('["x"]', schema)
    for bad in ('[{"n":-1}]', '[{"n":true}]', '[{"n":1,"z":2}]', "[1]", "[null,null,null]", "nope"):
        assert not conforms(bad, schema), bad


def test_probe_reports_what_the_server_says_and_proves_nothing() -> None:
    def server(incoming: httpx.Request) -> httpx.Response:
        return {
            "/v1/models": httpx.Response(200, json={"data": [{"id": "stub-model-1:latest"}]}),
            "/api/tags": httpx.Response(
                200, json={"models": [{"name": "stub-model-1:latest", "digest": WEIGHTS}]}
            ),
            "/api/ps": httpx.Response(
                200, json={"models": [{"name": "stub-model-1", "context_length": 4096}]}
            ),
        }[incoming.url.path]

    found = asyncio.run(probe(loopback(), httpx.MockTransport(server)))
    assert found["model_listed"] and found["weights_match"]
    assert found["context_covers_declaration"] is False and not found["gaps"]
    assert "does not prove" in found["qualification"]
    down = asyncio.run(probe(loopback(), httpx.MockTransport(lambda _: httpx.Response(500))))
    assert not down["model_listed"] and down["weights_match"] is None and len(down["gaps"]) == 3
    with pytest.raises(ToolError, match="MODEL_NOT_LOOPBACK"):
        asyncio.run(probe(cloud()))


# ------------------------------------------------------------------ import and golden bytes


def settings(**changes: Any) -> Settings:
    return Settings(
        _env_file=None,
        database_url="postgresql+psycopg://t@127.0.0.1:1/t",
        **changes,
    )


def test_settings_import_pins_today_and_invents_nothing() -> None:
    found, rules = from_settings(settings(semantic_provider="openai"), {}, {})
    # A routed task without a rule is refused, so the import must cover each configured one.
    assert {rule.task for rule in rules.rules} == {*ROUTED_TASKS} - {"ask", "media_vision"}
    assert {spec.key for spec in found.models} == {"gemini/gemini-3.8-flash", "openai/gpt-6-luna"}
    assert all(not spec.prices for spec in found.models)
    assert found.ask and found.ask.pinned == "gemini/gemini-3.8-flash"
    assert {rule.pinned for rule in rules.rules} == {"openai/gpt-6-luna"}
    unknown = settings(semantic_provider="openai", semantic_model="future")
    with pytest.raises(ValueError, match="--context openai/future=TOKENS"):
        from_settings(unknown, {}, {})
    supplied, _ = from_settings(unknown, {"openai/future": 5_000}, {"openai/future": (price(),)})
    spec = next(item for item in supplied.models if item.key == "openai/future")
    assert spec.context_tokens == 5_000 and len(spec.prices) == 1
    with pytest.raises(ValueError, match="Not a configured model"):
        from_settings(settings(semantic_provider="openai"), {"openai/typo": 5_000}, {})


@pytest.mark.parametrize(
    "url",
    ["http://localhost:11434", "https://127.0.0.1:1", "http://10.0.0.2:1", "http://127.0.0.1"],
)
def test_catalog_accepts_only_loopback_servers(url: str) -> None:
    with pytest.raises(ValidationError):
        loopback(url)
    with pytest.raises(ValidationError):
        CatalogDraft(models=(cloud("a"), cloud("a")))


GOLDEN = {
    "local": (
        "c0cc2a0f315aa8384e02b5fe8a207af9455f7bbf1f90df55243fd4a495d6f389",
        "5fc3df8c1a47b362930a5b820761d64bbea3a0002440fb61f80ed832f2717493",
        "2838827137e369839b7d77f8cea19fc721ee27093245c3cc9f5fefeb64f7fecd",
    ),
    "openai": (
        "c4e0b53d44b84d282d466219efb0fb4c747c556a43f49666bb09c14a33dbd044",
        "1a554bdedf5a60ed4bfd0f0951ee416051da642ec5ea801b74e233a61625b4cc",
        "85ebb39de0e234863f0afbf7e3a281d4d4bc9c183a7815113e0df496443249d1",
    ),
    "gemini": (
        "0ddb16b71cfce8d4629fb17fd4e382f655b4e0d622b768e2a30072abfe2e6a5c",
        "e4983316f4b2b9041cfc4832fcb5346e139cbe0fb6ec5191fb069676db8c4526",
        "5b97aa2b84ac59a22030d4c8d84b427440f9230280d0edeb64caff990d43496a",
    ),
}
"""Request, configuration (without SDK versions) and profile digests recorded before Stage 34."""


@pytest.mark.parametrize("provider", sorted(GOLDEN))
def test_bytes_and_digests_are_unchanged_without_routing(provider: str) -> None:
    extra = (
        dict(semantic_base_url="http://127.0.0.1:11434", semantic_model="stub")
        if provider == "local"
        else {}
    )
    values = settings(semantic_provider=provider, **extra)
    assert values.model_routing_enabled is False
    generator = routed_generator(None, lambda: semantic_generator(values), PROJECT)
    canonical = generator.render("Follow the contract.", '{"entity":"é"}', SCHEMA, 2048)
    config = {k: v for k, v in generator.config.as_dict().items() if k != "sdk_versions"}
    assert route_of(generator) is None
    assert approval_digest(canonical.digest, None) == canonical.digest
    assert (canonical.digest, digest(config), generator.config.profile_digest) == GOLDEN[provider]


def media_ask() -> tuple[MediaAsk, EngineeringEvidenceSet]:
    key = UUID(int=7)
    item = Evidence(revision=key, key="1.1", role="intent", page=1, box=(0, 0, 20, 20), text="Save")
    packed = EngineeringEvidenceSet(
        items=(item,), missing=(), incomplete_context=False, policy="rrf"
    )
    asked = MediaAsk(
        search=Search(query="Save", revisions=(key,)), operation="generate", request=UUID(int=9)
    )
    return asked, packed


def test_retained_approval_digests_are_unchanged_without_routing() -> None:
    asked, packed = media_ask()
    approved = Disclosure(
        classification="approval_required", dependencies=["x"], content_digest="0" * 64
    )
    found = answer(
        UUID(int=7), asked, packed, [approved], None, "vision", lambda *_: "t", lambda _: None
    )
    assert found["review"] == "a9b3916f2d03d244174c8866dceca077dedd31b715d5a6e56d826c5947b51a0b"
    pending = Pending(
        nonce=UUID(int=7),
        digest="a" * 64,
        configuration_digest="b" * 64,
        evidence_ids=["e"],
        expires_at=1.0,
    )
    assert (
        digest(pending.model_dump(mode="json"))
        == "994d8f0691e2658fe7b308d44c17939b60fff431d05d19269cf66fe0fdd422f6"
    )


def test_media_review_covers_the_route_and_local_evidence_needs_attestation() -> None:
    setup = Setup()
    spec = loopback(capabilities=("json_schema", "image_input"))
    book = catalog(spec)
    setup.store = MemoryStore(book, policy(book, pin("media_vision", spec.key)))
    setup.routes = Routes(setup.store, setup.build, lambda: NOW)
    asked, packed = media_ask()
    private = Disclosure(classification="local_only", dependencies=["x"], content_digest="0" * 64)

    def route(wanted: Any) -> Any:
        return setup.routes.preview(PROJECT, wanted, subject=asked.request).route

    def ask(value: MediaAsk) -> dict[str, Any]:
        return answer(
            UUID(int=7), value, packed, [private], None, None, lambda *_: "t", lambda _: None, route
        )

    with pytest.raises(RouteRefusedError):
        ask(asked)
    setup.store.attested = [attestation(book, spec.key)]
    preview = ask(asked)
    assert preview["plan"]["route"]["locality"] == "loopback_attested"
    assert preview["plan"]["model"] == spec.model and preview["plan"]["provider"] == "local"
    stored = setup.routes.subject(PROJECT, "media_vision", asked.request)
    assert stored and stored.model_dump(mode="json") == preview["plan"]["route"]
