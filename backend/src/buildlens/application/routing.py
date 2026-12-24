"""Stage 34 deterministic model routing. There is no fallback, retry or learned choice.

How a generation call site uses it (Build agent, investigations and flow explanations included)::

    # Preview: choose, persist and freeze the route next to the request digest.
    generator = routed_generator(routes, legacy_factory, project, need=need(...))
    canonical = generator.render(...)
    require_admission(generator, canonical)          # before any approval or ticket exists
    pending.route = route_of(generator)              # None while routing is disabled
    pending.digest = approval_digest(canonical.digest, pending.route)

    # Execute: never choose again. A changed route raises RouteStaleError and nothing is sent.
    generator = routed_generator(routes, legacy_factory, project, route=pending.route,
                                 inline_schema=...)   # the same constant as in need(...)
    canonical = generator.render(...)                # must reproduce the approved bytes
    ticket = gate.mint(attempt, canonical.digest)
    result = await gate.send(generator, canonical, ticket, remaining_seconds)

``routes`` is ``None`` while ``model_routing_enabled`` is false. The legacy factory is then used
unchanged, ``route_of`` is ``None`` and ``approval_digest`` returns the request digest itself, so
canonical bytes, configuration digests and approval digests are the same as without Stage 34.
Declare the ``route`` field with ``exclude_if=lambda v: v is None`` so old payloads keep their
digests. A provider failure is final for the approval: another model needs a new preview.
"""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, Protocol, cast
from uuid import UUID, uuid4

from buildlens.application.outbound_gate import (
    CanonicalOutbound,
    GateTicket,
    ProviderCallError,
    ProviderResult,
    StructuredGenerator,
    canonical_json,
)
from buildlens.application.tool_policy import Disclosure
from buildlens.application.tools import ToolError
from buildlens.domain.routing import (
    ADAPTERS,
    Attestation,
    Candidate,
    Capability,
    CatalogRevision,
    DatedPrice,
    DecisionReason,
    DisclosureClass,
    Locality,
    ModelProfile,
    ModelSpec,
    Qualification,
    QualityEvidence,
    RejectionCode,
    RouteBinding,
    RouteDecision,
    RouteRequest,
    RouteUsage,
    RoutingPolicy,
    TaskClass,
    TaskRule,
    contract_digest,
    evidence_profile,
    latest,
    utc_day,
)
from buildlens.domain.semantic_generation import TEMPLATE_TOKEN_ALLOWANCE, ProviderConfig
from buildlens.domain.source import digest
from buildlens.domain.telemetry import price as usage_price

UNTRUSTED_PREFIX_BYTES = 64
"""Room for the adapters' fixed untrusted-data prefix in a bound made before rendering."""


class RouteStaleError(ToolError):
    """The approved route no longer holds. Nothing was sent; a new preview is required."""

    def __init__(self, reason: str) -> None:
        super().__init__("ROUTE_STALE", "conflict")
        self.reason = reason


class RouteRefusedError(ToolError):
    """No model may take this request. The retained decision lists every reason."""

    def __init__(self, reason: str, decision: UUID | None = None) -> None:
        super().__init__(reason, "conflict")
        self.decision = decision


class ContextAdmissionError(ProviderCallError):
    """The request cannot fit the declared window, so it was refused and never sent."""

    def __init__(self) -> None:
        super().__init__("context_rejected")

    @property
    def diagnostics(self) -> tuple[str, ...]:
        return ("NOT_SENT_CONTEXT_TOO_SMALL",)


@dataclass(frozen=True, slots=True)
class MeasuredResult(ProviderResult):
    """A provider result with its billing counts, finish reason and adapter findings.

    ``billed_output_tokens`` includes reasoning where the provider bills it as output."""

    finish_reason: str | None = None
    cached_tokens: int | None = None
    reasoning_tokens: int | None = None
    billed_output_tokens: int | None = None
    diagnostics: tuple[str, ...] = ()


def result_codes(result: ProviderResult) -> tuple[str, ...]:
    return result.diagnostics if isinstance(result, MeasuredResult) else ()


# ------------------------------------------------------------------ bounds


def _utf8(value: object) -> int:
    """UTF-8 bytes of the text a model reads. Encoded images are bounded separately."""
    if isinstance(value, str):
        return len(value.encode())
    if isinstance(value, Mapping):
        return sum(_utf8(item) for key, item in value.items() if key != "image_url")
    if isinstance(value, (list, tuple)):
        return sum(_utf8(item) for item in value)
    return 0


_MESSAGES = ("messages", "input", "contents")


def message_bytes(canonical: CanonicalOutbound) -> int:
    return sum(_utf8(canonical.body.get(key)) for key in _MESSAGES)


def input_tokens_upper(canonical: CanonicalOutbound) -> int:
    """A ceiling on input tokens without a tokenizer: every text and schema byte as one token,
    plus the declared template allowance. It overstates usage; it is never an estimate."""
    rest = {key: value for key, value in canonical.body.items() if key not in _MESSAGES}
    return (
        message_bytes(canonical)
        + len(canonical_json(rest))
        + len(canonical_json(canonical.settings))
        + TEMPLATE_TOKEN_ALLOWANCE
    )


def text_tokens_upper(
    instructions: str, data: int, schema: dict[str, Any], *, inline_schema: bool
) -> int:
    """The same ceiling before a model is known. ``data`` is the UTF-8 size of the project data.
    It covers every adapter's envelope, so a chosen route admits what was bounded here."""
    encoded = json.dumps(schema, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    size = len(encoded.encode())
    return (
        len(instructions.encode())
        + data
        + UNTRUSTED_PREFIX_BYTES
        + size * (2 if inline_schema else 1)
        + 2 * TEMPLATE_TOKEN_ALLOWANCE
    )


# ------------------------------------------------------------------ prices


def price_in_force(spec: ModelSpec, at: datetime, input_tokens: int) -> DatedPrice | None:
    """The narrowest tier in force that covers the whole input bound, or unknown."""
    day = utc_day(at)
    found = [item for item in spec.prices if item.covers(day, input_tokens)]
    return min(
        found,
        key=lambda item: (item.max_input_tokens is None, item.max_input_tokens or 0),
        default=None,
    )


def ceiling_usd(price: DatedPrice | None, input_tokens: int, output_tokens: int) -> Decimal | None:
    """The most this request can cost at a known price. Unknown stays unknown, never zero.
    Input is charged at the dearer of the input and cache-write prices."""
    if price is None:
        return None
    incoming = max(
        price.tariff.input_usd_per_million, price.cache_write_usd_per_million or Decimal(0)
    )
    return (
        incoming * input_tokens + price.tariff.output_usd_per_million * output_tokens
    ) / Decimal(1_000_000)


def actual_usd(
    spec: ModelSpec,
    at: datetime,
    incoming: int | None,
    outgoing: int | None,
    cached: int | None,
    reasoning: int | None,
) -> Decimal | None:
    """Cost of reported usage, or None when any billed quantity is unreported."""
    if incoming is None or outgoing is None:
        return None
    price = price_in_force(spec, at, incoming)
    if price is None:
        return None
    write = price.cache_write_usd_per_million
    if write is not None and write != price.tariff.input_usd_per_million:
        return None  # No supported adapter reports cache writes separately.
    value = usage_price(
        {"input": incoming, "output": outgoing, "cached": cached, "reasoning": reasoning},
        price.tariff,
    )
    return Decimal(value) if value is not None else None


# ------------------------------------------------------------------ decision


def sendable(disclosure: Disclosure, locality: Locality) -> bool:
    """``external()`` is unchanged for ordinary content. Local-only content may go only to a
    loopback server an operator attested; unknown provenance never leaves."""
    if disclosure.classification == "local_only":
        return locality == "loopback_attested" and bool(disclosure.dependencies)
    return disclosure.external()


def disclosure_class(items: Sequence[Disclosure]) -> DisclosureClass:
    if not items:
        return "approval_required"
    if any(item.classification == "unknown" or not item.dependencies for item in items):
        return "unknown"
    if any(item.classification == "local_only" for item in items):
        return "local_only"
    return "approval_required"


def _locality(
    spec: ModelSpec, catalog_digest: str, attestations: Sequence[Attestation]
) -> Locality:
    if spec.locality == "loopback_unattested" and any(
        item.holds(spec, catalog_digest) for item in attestations
    ):
        return "loopback_attested"
    return spec.locality


def _qualification(
    request: RouteRequest, profile: ModelProfile, evidence: Sequence[QualityEvidence]
) -> tuple[Qualification, UUID | None]:
    newest = latest(
        item for item in evidence if item.model_key == profile.key and item.task == request.task
    )
    if newest is None:
        return "unqualified", None
    if (
        newest.config_profile_digest != profile.evidence_profile
        or newest.contract_digest != request.contract_digest
    ):
        return "stale", newest.id
    return ("qualified" if newest.passes else "failed"), newest.id


def assess(
    request: RouteRequest,
    spec: ModelSpec,
    rule: TaskRule | None,
    catalog_digest: str,
    profile: ModelProfile,
    evidence: Sequence[QualityEvidence],
    attestations: Sequence[Attestation],
) -> Candidate:
    """Everything that decides one model's eligibility, with every rejection reason."""
    locality = _locality(spec, catalog_digest, attestations)
    qualification, proof = _qualification(request, profile, evidence)
    price = price_in_force(spec, request.at, request.input_tokens_upper)
    ceiling = ceiling_usd(price, request.input_tokens_upper, request.max_output_tokens)
    limit = rule.max_usd if rule else None
    needs_proof = rule is None or rule.pinned is None or not rule.allow_unqualified
    checks: tuple[tuple[RejectionCode, bool], ...] = (
        ("DISABLED", not spec.enabled),
        ("NOT_ALLOWED", rule is None or spec.key not in rule.allowed),
        ("NOT_PINNED", rule is not None and rule.pinned not in {None, spec.key}),
        (
            "ADAPTER_UNSUPPORTED",
            spec.provider not in ADAPTERS.get(request.task, frozenset({spec.provider})),
        ),
        ("NOT_CONFIGURED", not profile.configured),
        ("CAPABILITY_MISSING", not set(request.needs) <= set(spec.capabilities)),
        (
            "CONTEXT_TOO_SMALL",
            request.input_tokens_upper + request.max_output_tokens > spec.context_tokens,
        ),
        ("OUTPUT_LIMIT", request.max_output_tokens > spec.max_output_tokens),
        (
            "DISCLOSURE_LOCAL_ONLY",
            request.disclosure == "local_only" and locality != "loopback_attested",
        ),
        ("DISCLOSURE_UNKNOWN", request.disclosure == "unknown"),
        (
            "LOCALITY_NOT_ATTESTED",
            rule is not None and rule.require_local and locality != "loopback_attested",
        ),
        ("PRICE_UNKNOWN", limit is not None and ceiling is None),
        ("OVER_BUDGET", limit is not None and ceiling is not None and ceiling > limit),
        ("NOT_QUALIFIED", needs_proof and qualification != "qualified"),
    )
    reasons = tuple(code for code, failed in checks if failed)
    return Candidate(
        key=spec.key,
        eligible=not reasons,
        reasons=reasons,
        qualification=qualification,
        evidence=proof,
        locality=locality,
        ceiling_usd=ceiling,
        price=price.digest if price else None,
        config_digest=profile.config_digest,
    )


def rule_for(
    task: TaskClass, catalog: CatalogRevision, policy: RoutingPolicy | None
) -> TaskRule | None:
    return catalog.ask if task == "ask" else policy.rule(task) if policy else None


def decide(
    request: RouteRequest,
    catalog: CatalogRevision,
    policy: RoutingPolicy | None,
    evidence: Sequence[QualityEvidence],
    *,
    profiles: Mapping[str, ModelProfile],
    attestations: Sequence[Attestation] = (),
) -> RouteDecision:
    """Pure choice for one request. Input order never changes it, and it never falls back: when
    nothing is eligible, ``selected`` is None."""
    catalog_digest = catalog.digest
    rule = rule_for(request.task, catalog, policy)
    blocked: DecisionReason | None = None
    if request.task != "ask" and policy is None:
        blocked = "POLICY_MISSING"
    elif request.task != "ask" and policy and policy.catalog_digest != catalog_digest:
        blocked = "POLICY_CATALOG_CHANGED"
    elif rule is None or not rule.allowed:
        blocked = "TASK_NOT_ROUTED"
    candidates = tuple(
        assess(request, spec, rule, catalog_digest, profiles[spec.key], evidence, attestations)
        for spec in sorted(catalog.models, key=lambda item: item.key)
    )
    chosen: Candidate | None = None
    reason: DecisionReason
    if blocked is not None:
        reason = blocked
    elif rule is not None and rule.pinned is not None:
        chosen = next((item for item in candidates if item.eligible), None)
        reason = (
            "PINNED_MODEL_INELIGIBLE"
            if chosen is None
            else "OPERATOR_PINNED"
            if chosen.qualification == "qualified"
            else "OPERATOR_PINNED_UNQUALIFIED"
        )
    else:
        order = {key: index for index, key in enumerate(rule.allowed if rule else ())}
        chosen = min(
            (item for item in candidates if item.eligible),
            key=lambda item: (
                item.ceiling_usd is None,
                item.ceiling_usd or Decimal(0),
                order[item.key],
                item.key,
            ),
            default=None,
        )
        reason = "CHEAPEST_QUALIFIED" if chosen else "NO_QUALIFIED_ROUTE"
    return RouteDecision(
        request=request,
        catalog_digest=catalog_digest,
        policy_digest=policy.digest if policy and request.task != "ask" else None,
        candidates=candidates,
        selected=chosen.key if chosen else None,
        reason=reason,
        config_digest=chosen.config_digest if chosen else None,
    )


# ------------------------------------------------------------------ routes


class RoutableAdapter(Protocol):
    """What routing needs from a call site's adapter. Reading it makes no request."""

    @property
    def config(self) -> ProviderConfig: ...
    def status(self) -> dict[str, object]: ...
    async def close(self) -> None: ...


@dataclass(frozen=True, slots=True)
class RouteNeed:
    """What a call site asks for. ``contract`` comes from ``contract_digest``."""

    task: TaskClass
    contract: str
    input_tokens_upper: int
    max_output_tokens: int
    needs: tuple[Capability, ...] = ("json_schema",)
    disclosure: DisclosureClass = "approval_required"
    inline_schema: bool = True

    def request(self, at: datetime) -> RouteRequest:
        return RouteRequest(
            task=self.task,
            contract_digest=self.contract,
            input_tokens_upper=self.input_tokens_upper,
            max_output_tokens=self.max_output_tokens,
            needs=self.needs,
            disclosure=self.disclosure,
            at=at,
        )


def need(
    task: TaskClass,
    instructions: str,
    data: int,
    schema: dict[str, Any],
    max_output_tokens: int,
    *,
    disclosure: DisclosureClass = "approval_required",
    inline_schema: bool = True,
) -> RouteNeed:
    """The need of an ordinary structured call: ``data`` is the UTF-8 size of its project data."""
    return RouteNeed(
        task,
        contract_digest(task, instructions, schema),
        text_tokens_upper(instructions, data, schema, inline_schema=inline_schema),
        max_output_tokens,
        disclosure=disclosure,
        inline_schema=inline_schema,
    )


AdapterFactory = Callable[[TaskClass, ModelSpec, int, bool], RoutableAdapter]
"""(task, model, maximum output tokens, inline schema) -> adapter. It must not contact anyone."""


@dataclass(frozen=True, slots=True)
class StoredDecision:
    id: UUID
    decision: RouteDecision
    subject: UUID | None = None
    shadow_of: UUID | None = None
    created_at: datetime | None = None
    usage: tuple[RouteUsage, ...] = ()


class RoutingStore(Protocol):
    def catalog(self) -> CatalogRevision | None: ...
    def policy(self, project: UUID, state: str = "active") -> RoutingPolicy | None: ...
    def attestations(self, catalog_digest: str) -> list[Attestation]: ...
    def evidence(self, project: UUID) -> list[QualityEvidence]: ...
    def add_decision(
        self,
        project: UUID | None,
        key: UUID,
        decision: RouteDecision,
        *,
        subject: UUID | None = None,
        shadow_of: UUID | None = None,
    ) -> None: ...
    def decision(self, project: UUID | None, key: UUID) -> StoredDecision | None: ...
    def subject_decision(
        self, project: UUID, task: TaskClass, subject: UUID
    ) -> StoredDecision | None: ...
    def add_usage(self, project: UUID | None, usage: RouteUsage) -> None:
        """Best effort: usage is a measurement and must never lose a provider result."""


class RoutedGenerator:
    """One approved route over the ordinary adapter. ``config`` and ``render`` are the adapter's
    own, so routed bytes equal unrouted bytes for the same model."""

    def __init__(
        self,
        adapter: RoutableAdapter,
        spec: ModelSpec,
        route: RouteBinding,
        record: Callable[[RouteUsage], None],
    ) -> None:
        self.adapter, self.spec, self.route, self._record = adapter, spec, route, record

    @property
    def config(self) -> ProviderConfig:
        return self.adapter.config

    def status(self) -> dict[str, object]:
        return self.adapter.status()

    def render(
        self, instructions: str, data: str, schema: dict[str, Any], max_output_tokens: int
    ) -> CanonicalOutbound:
        return cast(StructuredGenerator, self.adapter).render(
            instructions, data, schema, max_output_tokens
        )

    def admits(self, canonical: CanonicalOutbound) -> bool:
        output = canonical.settings.get("max_output_tokens", canonical.settings.get("max_tokens"))
        reserved = output if isinstance(output, int) else self.spec.max_output_tokens
        return input_tokens_upper(canonical) + reserved <= self.spec.context_tokens

    async def send(
        self, canonical: CanonicalOutbound, ticket: GateTicket, timeout_seconds: float
    ) -> ProviderResult:
        """The model's own timeout applies, capped by what the operation has left."""
        if not self.admits(canonical):
            raise ContextAdmissionError
        started, at = time.monotonic(), datetime.now(UTC)
        try:
            result = await cast(StructuredGenerator, self.adapter).send(
                canonical, ticket, min(timeout_seconds, self.route.timeout_seconds)
            )
        except ProviderCallError as error:
            await self._settle(
                started, RouteUsage(decision=self.route.decision, outcome=error.code)
            )
            raise
        extra = result if isinstance(result, MeasuredResult) else None
        outgoing = extra.billed_output_tokens if extra else result.output_tokens
        cached = extra.cached_tokens if extra else None
        reasoning = extra.reasoning_tokens if extra else None
        await self._settle(
            started,
            RouteUsage(
                decision=self.route.decision,
                outcome=result.state,
                returned_model=(result.returned_model or "")[:200] or None,
                finish_reason=(extra.finish_reason or "")[:40] or None if extra else None,
                input_tokens=result.input_tokens,
                output_tokens=outgoing,
                cached_tokens=cached,
                reasoning_tokens=reasoning,
                actual_usd=actual_usd(
                    self.spec, at, result.input_tokens, outgoing, cached, reasoning
                ),
                diagnostics=result_codes(result),
            ),
        )
        return result

    async def _settle(self, started: float, usage: RouteUsage) -> None:
        elapsed = int((time.monotonic() - started) * 1000)
        await asyncio.to_thread(self._record, usage.model_copy(update={"latency_ms": elapsed}))

    async def close(self) -> None:
        await self.adapter.close()


def _binding(key: UUID, decision: RouteDecision, catalog: CatalogRevision) -> RouteBinding | None:
    spec, chosen = catalog.spec(decision.selected), decision.candidate(decision.selected)
    if spec is None or chosen is None:
        return None
    return RouteBinding(
        decision=key,
        digest=decision.digest,
        task=decision.request.task,
        key=spec.key,
        provider=spec.provider,
        model=spec.model,
        locality=chosen.locality,
        qualification=chosen.qualification,
        reason=decision.reason,
        ceiling_usd=chosen.ceiling_usd,
        timeout_seconds=spec.timeout_seconds,
    )


@dataclass(slots=True)
class Routes:
    """Chooses at preview and re-checks at execution. It never sends anything itself."""

    store: RoutingStore
    build: AdapterFactory
    clock: Callable[[], datetime] = field(default=lambda: datetime.now(UTC))

    def catalog(self) -> CatalogRevision:
        catalog = self.store.catalog()
        if catalog is None:
            raise RouteRefusedError("MODEL_CATALOG_REQUIRED")
        return catalog

    def _profile(self, need: RouteNeed, spec: ModelSpec) -> ModelProfile:
        adapter = self.build(need.task, spec, need.max_output_tokens, need.inline_schema)
        return ModelProfile(
            key=spec.key,
            config_digest=adapter.config.digest,
            evidence_profile=evidence_profile(adapter.config.profile_digest, spec),
            configured=bool(adapter.status().get("configured", True)),
        )

    def evaluate(
        self,
        project: UUID | None,
        need: RouteNeed,
        *,
        policy: RoutingPolicy | None = None,
        catalog: CatalogRevision | None = None,
        at: datetime | None = None,
    ) -> RouteDecision:
        """Decide without persisting or sending. Used by previews, explain and replay."""
        catalog = catalog or self.catalog()
        if policy is None and project is not None:
            policy = self.store.policy(project)
        return decide(
            need.request(at or self.clock()),
            catalog,
            policy,
            self.store.evidence(project) if project is not None else (),
            profiles={spec.key: self._profile(need, spec) for spec in catalog.models},
            attestations=self.store.attestations(catalog.digest),
        )

    def preview(
        self, project: UUID | None, need: RouteNeed, *, subject: UUID | None = None
    ) -> RoutedGenerator:
        """Choose and retain a route, then return its generator. Refusals are retained too."""
        catalog, key, at = self.catalog(), uuid4(), self.clock()
        decision = self.evaluate(project, need, catalog=catalog, at=at)
        self.store.add_decision(project, key, decision, subject=subject)
        shadow = self.store.policy(project, "shadow") if project is not None else None
        if shadow is not None:
            other = self.evaluate(project, need, policy=shadow, catalog=catalog, at=at)
            self.store.add_decision(project, uuid4(), other, subject=subject, shadow_of=key)
        spec, route = catalog.spec(decision.selected), _binding(key, decision, catalog)
        if spec is None or route is None:
            raise RouteRefusedError(decision.reason, key)
        return self._generator(project, need, spec, route)

    def resume(
        self, project: UUID | None, route: RouteBinding, *, inline_schema: bool = True
    ) -> RoutedGenerator:
        """Rebuild the approved route without choosing. Any change to what made the model
        eligible, its price window or its configuration raises ``RouteStaleError``."""
        stored = self.store.decision(project, route.decision)
        if stored is None or stored.decision.digest != route.digest or stored.shadow_of:
            raise RouteStaleError("DECISION_UNAVAILABLE")
        decision, retained = stored.decision, stored.decision.candidate(route.key)
        if decision.selected != route.key or retained is None:
            raise RouteStaleError("DECISION_UNAVAILABLE")
        catalog = self.catalog()
        if catalog.digest != decision.catalog_digest:
            raise RouteStaleError("CATALOG_CHANGED")
        request = decision.request
        policy = self.store.policy(project) if project is not None else None
        if request.task != "ask" and (policy is None or policy.digest != decision.policy_digest):
            raise RouteStaleError("POLICY_CHANGED")
        spec = catalog.spec(route.key)
        if spec is None:
            raise RouteStaleError("CATALOG_CHANGED")
        need = RouteNeed(
            request.task,
            request.contract_digest,
            request.input_tokens_upper,
            request.max_output_tokens,
            request.needs,
            request.disclosure,
            inline_schema,
        )
        profile = self._profile(need, spec)
        if profile.config_digest != decision.config_digest:
            raise RouteStaleError("CONFIGURATION_CHANGED")
        current = assess(
            request.model_copy(update={"at": self.clock()}),
            spec,
            rule_for(request.task, catalog, policy),
            catalog.digest,
            profile,
            self.store.evidence(project) if project is not None else (),
            self.store.attestations(catalog.digest),
        )
        if current.price != retained.price:
            raise RouteStaleError("PRICE_WINDOW_CHANGED")
        if current != retained:
            raise RouteStaleError("ELIGIBILITY_CHANGED")
        return self._generator(project, need, spec, route)

    def subject(self, project: UUID, task: TaskClass, subject: UUID) -> RouteBinding | None:
        """The newest route previewed for a caller-held identity, for stateless approvals."""
        stored = self.store.subject_decision(project, task, subject)
        catalog = self.store.catalog()
        if stored is None or catalog is None:
            return None
        return _binding(stored.id, stored.decision, catalog)

    def _generator(
        self, project: UUID | None, need: RouteNeed, spec: ModelSpec, route: RouteBinding
    ) -> RoutedGenerator:
        return RoutedGenerator(
            self.build(need.task, spec, need.max_output_tokens, need.inline_schema),
            spec,
            route,
            lambda usage: self.store.add_usage(project, usage),
        )


# ------------------------------------------------------------------ call-site helpers


def routed_generator(
    routes: Routes | None,
    legacy: Callable[[], StructuredGenerator],
    project: UUID,
    *,
    need: RouteNeed | None = None,
    route: RouteBinding | None = None,
    inline_schema: bool = True,
    subject: UUID | None = None,
) -> StructuredGenerator:
    """The generator for a preview (``need``) or for executing an approval (``route``).
    ``inline_schema`` is the call site's own constant and must match its ``need``.

    An approval made with routing on cannot run with it off, or the other way round: both are
    ``RouteStaleError``, because the model was not chosen the way the operator approved."""
    if routes is None:
        if route is not None:
            raise RouteStaleError("ROUTING_DISABLED")
        return legacy()
    if route is not None:
        return routes.resume(project, route, inline_schema=inline_schema)
    if need is None:
        raise RouteStaleError("ROUTING_ENABLED")
    return routes.preview(project, need, subject=subject)


def route_of(generator: object) -> RouteBinding | None:
    return generator.route if isinstance(generator, RoutedGenerator) else None


def require_admission(generator: object, canonical: CanonicalOutbound) -> None:
    """Refuse a request that cannot fit its model, before an approval or ticket exists. Without
    routing this applies only to a loopback server with a declared context window."""
    admits = getattr(generator, "admits", None)
    if admits is not None and not admits(canonical):
        route = route_of(generator)
        raise RouteRefusedError("CONTEXT_TOO_SMALL", route.decision if route else None)


def quality_note(evidence: bool | Sequence[QualityEvidence]) -> str:
    """What every routing answer must say about quality."""
    proven = evidence if isinstance(evidence, bool) else any(item.passes for item in evidence)
    if proven:
        return "Only models marked qualified passed a held-out comparison for that task."
    return (
        "No model is qualified. Every route is an operator choice, and answer quality is "
        "unmeasured. Cost ceilings use the prices the operator recorded."
    )


def approval_digest(request_digest: str, route: RouteBinding | None) -> str:
    """What the operator confirms: the exact bytes, and the route when there is one."""
    if route is None:
        return request_digest
    return digest([request_digest, route.model_dump(mode="json")])
