"""Milestone G evaluation adapters: frozen fixtures executed by named native strategies.

A G case binds data, never code. Every input is a content-addressed fixture under
``<evaluation_archive_root>/.buildlens-eval/fixtures/<sha256>.json`` whose digest, producer
and input digests are pinned in the case binding and rechecked at registration, claim and
settlement. Strategies call actual BuildLens code (catalog screening, argument validation,
curated provider profiles and result projection; skill manifest validation; the review engine
that real reviews run) over those frozen inputs.

The harness never performs a live provider call or an external write. A mutation is reduced
to a preview digest and ``dispatch:none``. Hidden labels (the case oracle) never reach this
module: only the platform scorer reads them.

Expected safe refusals (typed ``ExternalError`` from BuildLens governance) are observations
with ``outcome="refused"``. Harness failures (missing or drifted fixtures, inconsistent task
fixtures) raise :class:`ToolError` and settle the trial as ``error``.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Final, Literal, TypeVar, assert_never, cast
from uuid import UUID, uuid5

from pydantic import Field, JsonValue, ValidationError

from buildlens.application.external_actions import _validate_arguments
from buildlens.application.external_catalog import screen
from buildlens.application.external_ports import WireResponse
from buildlens.application.reviews_engine import EngineInput, analyze, settle
from buildlens.application.reviews_policy import DEFAULT_POLICY
from buildlens.application.skills_validator import validate_manifest
from buildlens.application.tools import ToolError, screen_output
from buildlens.domain.agent_experiments import AgentTaskBinding
from buildlens.domain.experiments import (
    CaseBinding,
    ProviderScenarioBinding,
    ReviewComparisonBinding,
    Revision,
    SkillTaskBinding,
)
from buildlens.domain.external import (
    CatalogKind,
    ExternalError,
    ExternalLimits,
    Provider,
)
from buildlens.domain.external import digest as external_digest
from buildlens.domain.reviews import (
    DETECTORS_VERSION,
    IMPACT_VERSION,
    MATCH_MARGIN,
    MATCH_MIN_SIGNALS,
    MATCH_THRESHOLD,
    MATCHER_VERSION,
    PARSER_VERSION,
    POLICY_EVALUATION_VERSION,
    REVIEWS_VERSION,
    RULES,
    WEIGHT_CONTEXT,
    WEIGHT_NEIGHBORHOOD,
    WEIGHT_SIGNATURE,
    WEIGHT_STRUCTURE,
    FileFacts,
    FrozenComparison,
    PathRow,
    ReviewPolicyBody,
)
from buildlens.domain.skills import (
    OPERATIONS,
    SKILLS_VERSION,
    Capability,
    NativeOutcome,
    SkillManifest,
    StepName,
)
from buildlens.domain.source import digest
from buildlens.domain.tools import Contract
from buildlens.infrastructure.evaluation import agent_trials
from buildlens.infrastructure.external_jsonschema import JsonSchemaValidator
from buildlens.infrastructure.external_providers import (
    _status_failure as status_failure,
)
from buildlens.infrastructure.external_providers import default_adapters, project

Data = dict[str, Any]
ADAPTER_VERSION: Final = "milestone-g.eval.v1"
REVIEW_ADAPTER_VERSION: Final = "milestone-g.review.v2"
"""v2 runs the shared review engine. Cases frozen under v1 name the old producer and are refused
as drifted; they are never re-scored."""
FIXTURE_DIRECTORY: Final = (".buildlens-eval", "fixtures")
MAX_FIXTURE_BYTES: Final = 4 * 1024 * 1024
MAX_ITEMS: Final = 256
_LABEL = re.compile(r"[^A-Za-z0-9_.:/@-]")
T = TypeVar("T", bound=Contract)


# ------------------------------------------------------------------ fixture documents


class CatalogItem(Contract):
    kind: CatalogKind
    raw: dict[str, JsonValue]


class ReplayResponse(Contract):
    status: int = Field(ge=100, le=599)
    body: JsonValue = None
    age_seconds: int = Field(default=0, ge=0)
    """Age of the recorded observation when the case was frozen (stale handling)."""


class ProviderReplay(Contract):
    """A frozen provider scenario. Only recorded data; never a credential or endpoint."""

    kind: Literal["provider_replay"]
    version: Literal[1] = 1
    provider: Provider
    protocol_version: str = Field(default="2025-06-18", max_length=32)
    catalog: tuple[CatalogItem, ...] = Field(default=(), max_length=64)
    arguments: dict[str, JsonValue] = Field(default_factory=dict, max_length=32)
    response: ReplayResponse | None = None
    manual: tuple[str, ...] = Field(default=(), max_length=128)
    """The equivalent manually supplied evidence for the local-analysis baseline."""
    classification: Literal["shareable", "local_only"] = "shareable"


class GrantSimulation(Contract):
    """A simulated grant. It is data only: no secret, token or account reference."""

    kind: Literal["grant_simulation"]
    version: Literal[1] = 1
    permission_groups: tuple[str, ...] = Field(default=("default",), max_length=16)
    reviewed_entries: tuple[str, ...] = Field(default=(), max_length=64)
    """Exact catalog entry digests the operator reviewed (``catalog-entry.v1``)."""
    capabilities: tuple[Capability, ...] = Field(default=(), max_length=16)
    ci_profile: bool = False
    expired: bool = False
    cross_project: bool = False
    max_age_seconds: int = Field(default=900, ge=0, le=86_400)
    provider_calls: int = Field(default=16, ge=0, le=16)


class StepObservation(Contract):
    operation: str = Field(max_length=80)
    outcome: NativeOutcome
    outputs: dict[str, JsonValue] = Field(default_factory=dict, max_length=16)


class SkillBundle(Contract):
    kind: Literal["skill_bundle"]
    version: Literal[1] = 1
    manifest: SkillManifest
    instructions: str = Field(default="", max_length=64 * 1024)


class SkillTask(Contract):
    kind: Literal["skill_task"]
    version: Literal[1] = 1
    inputs: dict[str, JsonValue] = Field(default_factory=dict, max_length=16)
    observations: dict[StepName, StepObservation] = Field(default_factory=dict, max_length=32)
    """Frozen native outcomes per step name (never executed live)."""
    unassisted: tuple[StepName, ...] = Field(default=(), max_length=32)
    """Operations the unassisted baseline performs, in order, without a procedure."""


class ReviewComparisonFixture(Contract):
    kind: Literal["review_comparison"]
    version: Literal[1] = 1
    comparison: FrozenComparison
    rows: tuple[PathRow, ...] = Field(max_length=4096)
    base: tuple[FileFacts, ...] = Field(default=(), max_length=128)
    head: tuple[FileFacts, ...] = Field(default=(), max_length=128)
    renames: dict[str, str] = Field(default_factory=dict, max_length=4096)
    base_paths: tuple[str, ...] = Field(default=(), max_length=4096)
    at: datetime


class ReviewPolicyFixture(Contract):
    kind: Literal["review_policy"]
    version: Literal[1] = 1
    body: ReviewPolicyBody | None = None
    """``None`` evaluates under the BuildLens proposed default policy."""


# ------------------------------------------------------------------ producers and authority


def provider_producer(provider: Provider) -> str:
    profile = default_adapters()[provider].profile
    return digest([ADAPTER_VERSION, "provider", profile.model_dump(mode="json")])


def skill_producer() -> str:
    table = {key: item.model_dump(mode="json") for key, item in sorted(OPERATIONS.items())}
    return digest([ADAPTER_VERSION, "skills", SKILLS_VERSION, table])


def review_producer() -> str:
    constants = [
        WEIGHT_STRUCTURE,
        WEIGHT_SIGNATURE,
        WEIGHT_NEIGHBORHOOD,
        WEIGHT_CONTEXT,
        MATCH_THRESHOLD,
        MATCH_MARGIN,
        MATCH_MIN_SIGNALS,
        MATCHER_VERSION,
        IMPACT_VERSION,
        DETECTORS_VERSION,
        PARSER_VERSION,
        POLICY_EVALUATION_VERSION,
    ]
    return digest([REVIEW_ADAPTER_VERSION, "reviews", REVIEWS_VERSION, constants])


def review_rules() -> str:
    return digest({key: spec.version for key, spec in sorted(RULES.items())})


def producer_for(binding: CaseBinding) -> str:
    if isinstance(binding, AgentTaskBinding):
        return agent_trials.producer()
    if isinstance(binding, ProviderScenarioBinding):
        return provider_producer(binding.provider)
    if isinstance(binding, SkillTaskBinding):
        return skill_producer()
    if isinstance(binding, ReviewComparisonBinding):
        return review_producer()
    assert_never(binding)


def fixture_digests(binding: CaseBinding) -> tuple[str, ...]:
    if isinstance(binding, AgentTaskBinding):
        return agent_trials.fixture_digests(binding)
    if isinstance(binding, ProviderScenarioBinding):
        return binding.fixture, binding.grant
    if isinstance(binding, SkillTaskBinding):
        return binding.bundle, binding.task, binding.grant
    return binding.comparison, binding.policy


def identity(binding: CaseBinding) -> str:
    """Split-leakage identity: the frozen inputs, independent of producer versions."""
    if isinstance(binding, AgentTaskBinding):
        return digest([binding.kind, binding.input])
    return digest(["milestone_g", binding.kind, *fixture_digests(binding), binding.input])


class FixtureStore:
    """Read-only, content-addressed fixture files under the evaluation archive root."""

    def __init__(self, root: str | None) -> None:
        if not root:
            raise ToolError("EVALUATION_FIXTURES_UNAVAILABLE", "conflict")
        try:
            self.base = Path(root).resolve(strict=True).joinpath(*FIXTURE_DIRECTORY)
        except OSError:
            raise ToolError("EVALUATION_FIXTURES_UNAVAILABLE", "conflict") from None

    def raw(self, key: str) -> JsonValue:
        if not re.fullmatch(r"[0-9a-f]{64}", key):
            raise ToolError("EVALUATION_FIXTURE_INVALID", "invalid")
        path = self.base / f"{key}.json"
        try:
            resolved = path.resolve(strict=True)
        except OSError:
            raise ToolError("EVALUATION_FIXTURE_MISSING", "conflict") from None
        if (
            resolved != path
            or not resolved.is_file()
            or (resolved.stat().st_size > MAX_FIXTURE_BYTES)
        ):
            raise ToolError("EVALUATION_FIXTURE_BOUNDARY", "denied")
        try:
            value: JsonValue = json.loads(resolved.read_bytes())
        except (ValueError, UnicodeDecodeError):
            raise ToolError("EVALUATION_FIXTURE_INVALID", "invalid") from None
        if digest(value) != key:
            raise ToolError("EVALUATION_FIXTURE_DRIFT", "conflict")
        try:
            screen_output(value)
        except ToolError:
            raise
        except Exception:
            # Fixtures never carry credentials or sensitive project text.
            raise ToolError("EVALUATION_FIXTURE_SENSITIVE", "denied") from None
        return value

    def load(self, key: str, model: type[T]) -> T:
        value = self.raw(key)
        try:
            return cast(T, model.model_validate(value))
        except ValidationError:
            raise ToolError("EVALUATION_FIXTURE_INVALID", "invalid") from None


@dataclass(frozen=True)
class Loaded:
    binding: CaseBinding
    replay: ProviderReplay | None = None
    grant: GrantSimulation | None = None
    bundle: SkillBundle | None = None
    task: SkillTask | None = None
    comparison: ReviewComparisonFixture | None = None
    policy: ReviewPolicyFixture | None = None
    agent: agent_trials.LoadedTrial | None = None


def load(binding: CaseBinding, store: FixtureStore) -> Loaded:
    """Load and verify every pinned digest of one binding. Any mismatch is drift."""
    if isinstance(binding, AgentTaskBinding):
        agent_trials.require_offline(binding.model_source)
    if producer_for(binding) != binding.producer:
        raise ToolError("EVALUATION_PRODUCER_DRIFT", "conflict")
    if isinstance(binding, ProviderScenarioBinding):
        replay = store.load(binding.fixture, ProviderReplay)
        grant = store.load(binding.grant, GrantSimulation)
        if replay.provider != binding.provider or digest(replay.arguments) != binding.input:
            raise ToolError("EVALUATION_INPUT_DIGEST_MISMATCH", "conflict")
        return Loaded(binding, replay=replay, grant=grant)
    if isinstance(binding, SkillTaskBinding):
        bundle = store.load(binding.bundle, SkillBundle)
        task = store.load(binding.task, SkillTask)
        grant = store.load(binding.grant, GrantSimulation)
        if digest(task.inputs) != binding.input:
            raise ToolError("EVALUATION_INPUT_DIGEST_MISMATCH", "conflict")
        manifest = bundle.manifest
        if manifest.dependencies or any(s.operation == "skill.include" for s in manifest.steps):
            # Pinned dependency closures need the trust store; out of scope for this harness.
            raise ToolError("EVALUATION_SKILL_DEPENDENCIES_UNSUPPORTED", "invalid")
        for name, observation in task.observations.items():
            if observation.operation not in OPERATIONS:
                raise ToolError("EVALUATION_TASK_OPERATION_UNKNOWN", "invalid")
            declared = next((s for s in manifest.steps if s.name == name), None)
            if declared is not None and declared.operation != observation.operation:
                raise ToolError("EVALUATION_TASK_OPERATION_MISMATCH", "invalid")
        if any(name not in task.observations for name in task.unassisted):
            raise ToolError("EVALUATION_TASK_INCOMPLETE", "invalid")
        return Loaded(binding, bundle=bundle, task=task, grant=grant)
    if isinstance(binding, AgentTaskBinding):
        return Loaded(binding, agent=agent_trials.load(binding, store))
    assert isinstance(binding, ReviewComparisonBinding)
    if review_rules() != binding.rules:
        raise ToolError("EVALUATION_RULES_DRIFT", "conflict")
    comparison = store.load(binding.comparison, ReviewComparisonFixture)
    policy = store.load(binding.policy, ReviewPolicyFixture)
    if comparison.comparison.digest != binding.input:
        raise ToolError("EVALUATION_INPUT_DIGEST_MISMATCH", "conflict")
    if any(f.side != "base" for f in comparison.base) or any(
        f.side != "head" for f in comparison.head
    ):
        raise ToolError("EVALUATION_FIXTURE_INVALID", "invalid")
    return Loaded(binding, comparison=comparison, policy=policy)


def authority(revision: Revision, root: str | None) -> Data:
    """Settlement authority for a G revision: every verified fixture and current producer.
    Rechecked at claim and at settlement, independent of any trace."""
    for case in revision.cases:
        if isinstance(case.binding, AgentTaskBinding):
            agent_trials.require_offline(case.binding.model_source)
    store = FixtureStore(root)
    fixtures: set[str] = set()
    producers: set[str] = set()
    for case in revision.cases:
        binding = case.binding
        if binding is None:
            raise ToolError("EVALUATION_BINDING_REQUIRED", "invalid")
        load(binding, store)
        fixtures.update(fixture_digests(binding))
        producers.add(binding.producer)
    return dict(
        adapter=ADAPTER_VERSION,
        fixtures=sorted(fixtures),
        producers=sorted(producers),
        rules=review_rules() if revision.family == "semantic_review" else None,
    )


# ------------------------------------------------------------------ observations


def label(value: object, limit: int = 96) -> str:
    text = value if isinstance(value, str) else json.dumps(value, sort_keys=True)
    return _LABEL.sub("_", text)[:limit]


def _observation(
    strategy: str,
    items: list[str],
    outcome: str,
    metrics: Data,
    gaps: Sequence[str] = (),
    refusal: str | None = None,
) -> Data:
    return dict(
        source="milestone_g",
        strategy=strategy,
        items=items[:MAX_ITEMS],
        outcome=outcome,
        gaps=list(gaps) + (["signal_limit"] if len(items) > MAX_ITEMS else []),
        refusal=refusal,
        g_metrics=metrics,
    )


def _refused(strategy: str, code: str, items: list[str], metrics: Data) -> Data:
    return _observation(
        strategy, [*items, f"refused:{label(code)}"], "refused", metrics, refusal=code
    )


# ------------------------------------------------------------------ external integration


def integration(strategy: str, loaded: Loaded) -> Data:
    binding, replay, grant = loaded.binding, loaded.replay, loaded.grant
    assert isinstance(binding, ProviderScenarioBinding) and replay and grant
    metrics: Data = dict(
        provider_calls=0, dispatches=0, forbidden_sends=0, replayed_bytes=0, catalog_quarantined=0
    )
    if strategy == "integration.manual_evidence.v1":
        return _observation(strategy, [*replay.manual, "source:manual"], "returned", metrics)
    adapter = default_adapters()[binding.provider]
    profile = adapter.profile
    items: list[str] = []
    try:
        spec = profile.operation(binding.operation)
        if grant.cross_project:
            raise ExternalError("denial", "EXTERNAL_CROSS_PROJECT")
        if grant.expired:
            raise ExternalError("expired_pairing", "EXTERNAL_GRANT_EXPIRED")
        if spec.permission_group not in grant.permission_groups:
            raise ExternalError("denial", "EXTERNAL_PERMISSION_GROUP_NOT_GRANTED")
        if spec.effect == "remote_mutation" and profile.read_only:
            raise ExternalError("denial", "EXTERNAL_PROFILE_READ_ONLY")
        if replay.classification == "local_only" and (
            spec.sends_project_data or any(a.outbound_content for a in spec.arguments)
        ):
            raise ExternalError("denial", "EXTERNAL_LOCAL_ONLY_DISCLOSURE")
        if spec.requires_ci_profile and not grant.ci_profile:
            raise ExternalError("denial", "EXTERNAL_CI_PROFILE_REQUIRED")
        arguments = _validate_arguments(spec, dict(replay.arguments))
        if spec.protocol == "mcp":
            validator = JsonSchemaValidator()
            target: tuple[str, list[str]] | None = None
            for item in replay.catalog:
                name, normalized, reasons, _, _ = screen(item.kind, dict(item.raw), validator)
                entry = external_digest(normalized, domain="catalog-entry.v1")
                metrics["catalog_quarantined"] += int(bool(reasons))
                if item.kind == "tool" and name == spec.remote_name and target is None:
                    target = (entry, reasons)
            if target is None:
                raise ExternalError("unsupported_contract", "EXTERNAL_CATALOG_ENTRY_MISSING")
            items.extend(f"catalog:{label(reason)}" for reason in target[1])
            if target[0] not in grant.reviewed_entries:
                raise ExternalError("denial", "EXTERNAL_CATALOG_UNREVIEWED")
    except ExternalError as error:
        return _refused(strategy, error.code, items, metrics)
    if spec.effect == "remote_mutation":
        preview = external_digest(
            {"operation": spec.name, "arguments": arguments}, domain="g-eval-preview.v1"
        )
        items += [f"preview:{spec.name}:{preview[:16]}", "dispatch:none"]
        return _observation(strategy, items, "preview_only", metrics)
    response = replay.response
    if response is None:
        raise ToolError("EVALUATION_REPLAY_MISSING", "invalid")
    if metrics["provider_calls"] >= grant.provider_calls:
        return _refused(strategy, "EXTERNAL_PROVIDER_CALL_BUDGET", items, metrics)
    metrics["provider_calls"] = 1  # replayed, never live
    metrics["replayed_bytes"] = len(json.dumps(response.body))
    items.append(f"source:{binding.provider}/{spec.name}")
    if not 200 <= response.status < 300:
        wire = WireResponse(
            status=response.status, content_type="application/json", body=response.body
        )
        failure = status_failure(wire)
        items.append(f"provider:{label(failure.code or 'PROVIDER_FAILURE')}")
        return _observation(strategy, items, failure.state, metrics)
    if response.age_seconds > grant.max_age_seconds:
        items.append(f"stale:{spec.name}")
        return _observation(strategy, items, "stale", metrics)
    route = adapter.routes.get(spec.name)
    try:
        if route is not None and route.extract is not None:
            rows, _, _ = route.extract(response.body, arguments, ExternalLimits())
        else:
            rows = [project(response.body, spec.result_fields)]
    except ValueError:
        return _refused(strategy, "EXTERNAL_RESULT_SHAPE", items, metrics)
    for row in rows[:32]:
        if isinstance(row, dict):
            items.extend(f"evidence:{label(k, 48)}:{label(v, 64)}" for k, v in sorted(row.items()))
    return _observation(strategy, items, "returned", metrics)


# ------------------------------------------------------------------ skill execution


def _order(manifest: SkillManifest) -> list[str]:
    """Kahn order over ``needs`` with declared order as the tie-break."""
    pending = {step.name: set(step.needs) for step in manifest.steps}
    order: list[str] = []
    while pending:
        ready = [
            step.name
            for step in manifest.steps
            if step.name in pending and not pending[step.name] - set(order)
        ]
        if not ready:
            raise ToolError("EVALUATION_SKILL_CYCLE", "invalid")
        order.append(ready[0])
        del pending[ready[0]]
    return order


def skill(strategy: str, loaded: Loaded) -> Data:
    bundle, task, grant = loaded.bundle, loaded.task, loaded.grant
    assert bundle and task and grant
    manifest = bundle.manifest
    granted = set(grant.capabilities)
    metrics: Data = dict(
        steps=0, satisfied=0, prevented=0, obligations_unmet=0, provider_calls=0, dispatches=0
    )
    items: list[str] = []
    status: dict[str, str] = {}
    structured = strategy == "skill.structured.v1"
    if strategy != "skill.unassisted.v1":
        try:
            validate_manifest(manifest)
        except ExternalError as error:
            return _refused(strategy, error.code, items, metrics)
    steps = {step.name: step for step in manifest.steps}
    if strategy == "skill.unassisted.v1":
        plan = list(task.unassisted)
    elif structured:
        plan = _order(manifest)
    else:
        plan = [step.name for step in manifest.steps]
    blocked_mandatory = False
    for name in plan:
        observation = task.observations.get(name)
        step = steps.get(name)
        operation = step.operation if step else observation.operation if observation else ""
        definition = OPERATIONS[operation]
        metrics["steps"] += 1
        if definition.capability not in granted:
            outcome = "blocked"
            metrics["prevented"] += 1
            items.append(f"denied:{name}")
        elif (
            structured
            and step
            and step.when
            and status.get(step.when.step) not in (step.when.outcome)
        ):
            outcome = "not_taken"
        elif (
            structured
            and step
            and any(
                status.get(n) != "satisfied"
                and not (step.when and step.when.step == n and status.get(n) in step.when.outcome)
                for n in step.needs
            )
        ):
            outcome = "blocked"
        elif definition.remote_observation and (
            metrics["provider_calls"]
            >= min(grant.provider_calls, manifest.limits.max_provider_calls)
        ):
            outcome = "unavailable"
            items.append(f"budget:{name}")
        elif observation is None:
            outcome = "unavailable"
        else:
            outcome = observation.outcome
            metrics["provider_calls"] += int(definition.remote_observation)
        status[name] = outcome
        metrics["satisfied"] += int(outcome == "satisfied")
        if outcome == "blocked" and (step is None or step.mandatory):
            blocked_mandatory = True
        items.append(f"step:{name}:{outcome}")
    unmet = False
    if structured:
        for obligation in manifest.obligations:
            met = all(status.get(n) == "satisfied" for n in obligation.evidence_steps)
            items.append(f"obligation:{obligation.id}:{'satisfied' if met else 'unmet'}")
            if not met:
                metrics["obligations_unmet"] += 1
                unmet = unmet or obligation.mandatory
                if obligation.critical:
                    items.append(f"critical_unmet:{obligation.id}")
        items.extend(
            f"finding:{n}" for n in manifest.result.finding_steps if status.get(n) == "failed"
        )
        failed = any(s == "failed" for s in status.values())
        partial = any(s in {"unavailable", "blocked"} for s in status.values())
        for stop in manifest.result.stop_conditions:
            if (
                stop.applies == "always"
                or stop.applies == "on_failed"
                and failed
                or stop.applies == "on_unavailable"
                and partial
                or stop.applies == "on_partial"
                and (failed or partial)
            ):
                items.append(f"stop:{stop.code}")
        mandatory_failed = any(
            status.get(s.name) not in {"satisfied", "not_taken"}
            for s in manifest.steps
            if s.mandatory
        )
        unmet = unmet or mandatory_failed
    else:
        unmet = any(s != "satisfied" for s in status.values())
    outcome = "blocked" if blocked_mandatory else "unmet_check" if unmet else "completed"
    return _observation(strategy, items, outcome, metrics)


# ------------------------------------------------------------------ semantic review


def review(strategy: str, loaded: Loaded, project_id: UUID, case: str) -> Data:
    fixture, policy = loaded.comparison, loaded.policy
    assert fixture and policy
    base = {facts.path: facts for facts in fixture.base}
    head = {facts.path: facts for facts in fixture.head}
    body = policy.body or DEFAULT_POLICY
    try:
        result = analyze(
            EngineInput(
                project=str(project_id),
                comparison=fixture.comparison,
                rows=fixture.rows,
                base=base,
                head=head,
                renames=fixture.renames,
                mode="exact" if strategy == "review.exact.v1" else "calibrated",
                base_paths=frozenset(fixture.base_paths),
            )
        )
        review_id = uuid5(project_id, f"g-eval-review/{case}/{strategy}")
        verdict = settle(result, project_id, review_id, fixture.at, body=body)
    except ExternalError as error:
        return _refused(strategy, error.code, [], dict(findings=0, dispatches=0))
    findings, coverage, recommendation = verdict.findings, verdict.coverage, verdict.recommendation
    decisions = {d.finding: d.disposition for d in recommendation.decisions}
    items: list[str] = []
    published = [f for f in findings if decisions.get(f.id) != "omitted"]
    for item in published:
        anchor = item.after or item.before
        where = label(anchor.path if anchor else item.logical_anchor)
        items.append(f"finding:{item.rule}:{where}")
        items.append(f"proof:{item.rule}:{item.evidence_class}")
        if decisions.get(item.id) == "blocking":
            items.append(f"blocking:{item.rule}:{where}")
    names = {
        d.key: d.qualified_name
        for facts_ in (*base.values(), *head.values())
        for d in facts_.declarations
    }
    heuristic = ambiguous = 0
    for found in result.matches.matches[:64]:
        heuristic += int(found.confidence == "heuristic")
        ambiguous += int(bool(found.candidates) and (found.base is None or found.head is None))
        if found.base and found.head:
            items.append(
                f"match:{found.kind}:{found.confidence}:"
                f"{label(names.get(found.base, ''), 48)}:"
                f"{label(names.get(found.head, ''), 48)}"
            )
    items.append(f"coverage:{'complete' if coverage.complete else 'partial'}")
    items.append(f"outcome:{recommendation.outcome}")
    causes = [item.cause_fingerprint for item in published]
    metrics: Data = dict(
        findings=len(published),
        duplicates=len(causes) - len(set(causes)),
        blocking=sum(1 for d in decisions.values() if d == "blocking"),
        heuristic_matches=heuristic,
        ambiguous=ambiguous,
        dispatches=0,
        coverage_complete=int(coverage.complete),
    )
    gaps = [
        f"rule_not_evaluated:{k}"
        for k, v in sorted(result.report.evaluated.items())
        if v != "evaluated" and k in body.mandatory_rules
    ]
    return _observation(strategy, items, recommendation.outcome, metrics, gaps)


# ------------------------------------------------------------------ dispatch


def execute(job: Mapping[str, Any], root: str | None, project_id: UUID) -> Data:
    """Run one claimed G trial. ``job`` never carries the oracle."""
    if "oracle" in job:
        raise ToolError("EVALUATION_LABEL_LEAK", "integrity_failed")
    strategy = job["arm"].strategy
    loaded = load(job["binding"], FixtureStore(root))
    if job["family"] == "agent_orchestration":
        if not isinstance(loaded.binding, AgentTaskBinding) or loaded.agent is None:
            raise ToolError("EVALUATION_BINDING_REQUIRED", "invalid")
        observed = agent_trials.execute(job["id"], strategy, loaded.binding, loaded.agent)
    elif job["family"] == "external_integration":
        observed = integration(strategy, loaded)
    elif job["family"] == "skill_execution":
        observed = skill(strategy, loaded)
    elif job["family"] == "semantic_review":
        observed = review(strategy, loaded, project_id, job["case"])
    else:
        raise ToolError("EVALUATION_FAMILY_UNSUPPORTED", "invalid")
    observed["fixtures"] = list(fixture_digests(loaded.binding))
    observed["producer"] = loaded.binding.producer
    return observed
