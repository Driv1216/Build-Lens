"""Structured engineering plans and bounded deterministic checks."""

from collections import defaultdict
from heapq import heapify, heappop, heappush
from typing import Final, Literal
from uuid import UUID

from pydantic import Field

from buildlens.domain.architecture_graph import Graph, GraphEdge, cyclic_components
from buildlens.domain.source import digest
from buildlens.domain.tools import Contract, Json
from buildlens.domain.visual import Attachment

PLAN_CONTRACT: Final = "plan.v1"
OBLIGATIONS_CONTRACT: Final = "engineering-obligations.v1"
Family = Literal["interface", "api", "database", "architecture", "security", "other"]
Verdict = Literal["supported_satisfaction", "supported_violation", "undetermined"]


class Requirement(Contract):
    id: str = Field(min_length=1, max_length=80)
    text: str = Field(min_length=1, max_length=1000)
    hard: bool = True
    family: Family = "other"
    origin: Literal["developer_explicit", "inferred", "recommendation"] = "developer_explicit"


class Predicate(Contract):
    kind: Literal["contract", "schema", "cohort", "invariant", "decision", "verification"]
    target: str = Field(min_length=1, max_length=200)
    property: str = Field(min_length=1, max_length=120)
    scope: str = Field(default="all", max_length=120)
    value: bool | str

    def key(self) -> tuple[str, str, str, str]:
        return self.kind, self.target, self.property, self.scope


class Intent(Contract):
    snapshot_id: UUID
    objective: str = Field(min_length=5, max_length=4000)
    requirements: list[Requirement] = Field(default_factory=list, max_length=24)
    constraints: list[Requirement] = Field(default_factory=list, max_length=24)
    locators: list[str] = Field(default_factory=list, max_length=8)
    symbols: list[str] = Field(default_factory=list, max_length=8)
    baseline: list[Predicate] = Field(default_factory=list, max_length=24)
    retained_impact_reports: list[str] = Field(default_factory=list, max_length=4)
    retrieval_mode: Literal["exact", "lexical", "semantic", "hybrid"] = "lexical"
    ranking: Literal["retrieval_order", "local_cross_encoder"] = "retrieval_order"


class Assertion(Contract):
    id: str = Field(min_length=1, max_length=80)
    text: str = Field(min_length=1, max_length=1200)
    classification: Literal["known", "inferred", "unknown"]
    evidence: list[str] = Field(default_factory=list, max_length=12)
    origin: Literal["developer", "producer", "model"] = "model"


class Risk(Contract):
    title: str = Field(min_length=1, max_length=240)
    consequence: str = Field(min_length=1, max_length=600)
    severity: Literal["critical", "material", "limited"]
    evidence: list[str] = Field(default_factory=list, max_length=12)
    uncertainty: str = Field(default="", max_length=500)


class ProposedChange(Contract):
    id: str = Field(min_length=1, max_length=80)
    family: Family
    target: str = Field(min_length=1, max_length=300)
    property: str = Field(min_length=1, max_length=120)
    description: str = Field(min_length=1, max_length=1000)
    locator: str | None = Field(default=None, max_length=1024)
    evidence: list[str] = Field(default_factory=list, max_length=12)
    requirements: list[str] = Field(default_factory=list, max_length=12)
    dependency_target: str | None = Field(default=None, max_length=300)
    import_class: str | None = Field(default=None, max_length=40)
    boundaries: list[str] = Field(default_factory=list, max_length=8)


class Prerequisite(Contract):
    task: str = Field(min_length=1, max_length=80)
    kind: Literal["implementation", "integration", "deployment"]
    reason: str = Field(min_length=1, max_length=350)


class VerificationCheck(Contract):
    obligation: str = Field(min_length=1, max_length=80)
    target: str = Field(min_length=1, max_length=300)
    property: str = Field(min_length=1, max_length=120)
    scope: str = Field(min_length=1, max_length=200)
    input: str = Field(min_length=1, max_length=1000)
    expected: str = Field(min_length=1, max_length=1000)


class Task(Contract):
    id: str = Field(min_length=1, max_length=80)
    title: str = Field(min_length=1, max_length=240)
    phase: Literal["implementation", "integration", "deployment"]
    parent: str | None = Field(default=None, max_length=80)
    changes: list[str] = Field(default_factory=list, max_length=20)
    requirements: list[str] = Field(default_factory=list, max_length=24)
    obligations: list[str] = Field(default_factory=list, max_length=24)
    prerequisites: list[Prerequisite] = Field(default_factory=list, max_length=30)
    requires: list[Predicate] = Field(default_factory=list, max_length=20)
    effects: list[Predicate] = Field(default_factory=list, max_length=20)
    verification: list[VerificationCheck] = Field(default_factory=list, max_length=24)


class Obligation(Contract):
    id: str
    origin: Literal["derived", "model_proposed"]
    family: Family
    target: str
    property: str
    setup: str
    assertion: str
    critical: bool
    status: Literal["planned", "unresolved", "conditional"]
    reason: str = ""
    strategy: str | None = None
    change: str | None = None
    requirement: str | None = None
    evidence: list[str] = Field(default_factory=list, max_length=20)
    test_signals: list[Json] = Field(default_factory=list, max_length=12)
    consequences: list[str] = Field(default_factory=list, max_length=12)


class Decision(Contract):
    id: str = Field(min_length=1, max_length=80)
    question: str = Field(min_length=1, max_length=1000)
    consequence: str = Field(min_length=1, max_length=1000)
    evidence: list[str] = Field(default_factory=list, max_length=12)


class Premise(Contract):
    observation: UUID | None = Field(default=None, exclude_if=lambda v: v is None)
    claim: str = Field(min_length=1, max_length=80)
    dependency: Literal["safety", "feasibility", "correctness"]
    reason: str = Field(min_length=1, max_length=500)


class Strategy(Contract):
    premises: list[Premise] = Field(
        default_factory=list,
        max_length=30,
        exclude_if=lambda v: not v,
        description="Reference material factual dependencies by draft claim ID.",
    )
    id: str = Field(min_length=1, max_length=80)
    title: str = Field(min_length=1, max_length=200)
    rationale: str = Field(min_length=1, max_length=2000)
    tradeoffs: list[str] = Field(default_factory=list, max_length=12)
    changes: list[ProposedChange] = Field(default_factory=list, max_length=24)
    tasks: list[Task] = Field(default_factory=list, max_length=80)
    risks: list[Risk] = Field(default_factory=list, max_length=16)
    decisions: list[Decision] = Field(default_factory=list, max_length=12)


class HypothesisSuggestion(Contract):
    strategy: str = Field(min_length=1, max_length=80)
    changes: list[str] = Field(min_length=1, max_length=20)
    locator: str = Field(min_length=1, max_length=1024)
    operations: list[Json] = Field(min_length=1, max_length=15)


class Followup(Contract):
    kind: Literal["retrieval", "architecture", "flow"]
    target: str = Field(min_length=1, max_length=500)
    reason: Literal["constraint", "irreversible_decision", "verification"]
    requirement: str | None = Field(default=None, max_length=80)


class Draft(Contract):
    strategies: list[Strategy] = Field(default_factory=list, max_length=4)
    recommended: str | None = Field(default=None, max_length=80)
    claims: list[Assertion] = Field(default_factory=list, max_length=30)
    assumptions: list[str] = Field(default_factory=list, max_length=20)
    decisions: list[Decision] = Field(default_factory=list, max_length=20)
    obligations: list[Obligation] = Field(default_factory=list, max_length=40)
    hypotheses: list[HypothesisSuggestion] = Field(default_factory=list, max_length=4)
    followups: list[Followup] = Field(default_factory=list, max_length=6)


class Check(Contract):
    code: str
    status: Verdict
    strategy: str | None = None
    task: str | None = None
    subjects: list[str] = Field(default_factory=list)
    evidence: list[str] = Field(default_factory=list)


class Revision(Contract):
    visual: Attachment | None = Field(default=None, exclude_if=lambda v: v is None)
    contract: Literal["plan.v1", "plan.v2"] = PLAN_CONTRACT
    projection_contract: Literal["legacy", "projection.v2"] = "legacy"
    obligation_contract: Literal["engineering-obligations.v1"] = OBLIGATIONS_CONTRACT
    plan_id: UUID
    id: UUID
    parent: UUID | None = None
    intent: Intent
    authority: Json
    evidence: list[Json]
    analysis: list[Json]
    receipts: list[UUID]
    receipt_digests: dict[UUID, str] = Field(default_factory=dict)
    provider_activity: list[Json] = Field(default_factory=list)
    candidate_history: list[Json] = Field(default_factory=list)
    draft: Draft
    obligations: list[Obligation]
    assertions: list[Assertion]
    assessments: list[Json] = Field(default_factory=list)
    order: dict[str, list[str]]
    checks: list[Check]
    gaps: list[str]
    completeness: Literal["qualified", "complete_for_scope"]
    analytical_validity: Literal["qualified", "consistent_for_encoded_scope"]


def obligation_id(*parts: str) -> str:
    return "ob-" + digest(parts)[:18]


def sequence(strategy: Strategy, baseline: list[Predicate]) -> tuple[list[str], list[Check]]:
    tasks = {task.id: task for task in strategy.tasks}
    checks: list[Check] = []

    def finding(
        code: str, task: str | None, subjects: list[str], status: Verdict = "supported_violation"
    ) -> None:
        checks.append(
            Check(code=code, status=status, strategy=strategy.id, task=task, subjects=subjects)
        )

    edges = []
    parents = []
    phase_order = {"implementation": 0, "integration": 1, "deployment": 2}
    if len(tasks) != len(strategy.tasks):
        finding("DUPLICATE_TASK", None, [])
    for task in tasks.values():
        if task.parent:
            if task.parent not in tasks:
                finding("MISSING_TASK_PARENT", task.id, [task.parent])
            else:
                parents.append(GraphEdge(task.id, task.parent, task.id))
        for dependency in task.prerequisites:
            if dependency.task not in tasks:
                finding("MISSING_PREREQUISITE_TASK", task.id, [dependency.task])
                continue
            previous = tasks[dependency.task]
            if phase_order[previous.phase] > phase_order[task.phase]:
                finding("REVERSED_ENGINEERING_PHASE", task.id, [previous.id])
            edges.append(GraphEdge(f"{previous.id}:{task.id}", previous.id, task.id))
    for cycle in cyclic_components(Graph(parents)):
        finding("TASK_GROUP_CYCLE", None, list(cycle))
    graph = Graph(edges, nodes=tasks)
    remaining = {key: len(graph.inc.get(key, ())) for key in tasks}
    ready = [key for key, count in remaining.items() if count == 0]
    heapify(ready)
    order: list[str] = []
    ancestors: dict[str, set[str]] = defaultdict(set)
    while ready:
        key = heappop(ready)
        order.append(key)
        for target, _ in graph.out.get(key, ()):
            ancestors[target].add(key)
            ancestors[target].update(ancestors[key])
            remaining[target] -= 1
            if remaining[target] == 0:
                heappush(ready, target)
    if len(order) != len(tasks):
        for cycle in cyclic_components(graph):
            members = set(cycle)
            finding(
                "TASK_DEPENDENCY_CYCLE",
                None,
                [edge.key for edge in edges if edge.source in members and edge.target in members],
            )

    initial: dict[tuple[str, str, str, str], set[bool | str]] = defaultdict(set)
    effects: dict[tuple[str, str, str, str], dict[str, set[bool | str]]] = defaultdict(
        lambda: defaultdict(set)
    )
    for predicate in baseline:
        initial[predicate.key()].add(predicate.value)
    for task in tasks.values():
        for predicate in task.effects:
            effects[predicate.key()][task.id].add(predicate.value)
        for field, predicates in (("PRECONDITIONS", task.requires), ("EFFECTS", task.effects)):
            values: dict[tuple[str, str, str, str], set[bool | str]] = defaultdict(set)
            for predicate in predicates:
                values[predicate.key()].add(predicate.value)
            for condition_key, options in values.items():
                if len(options) > 1:
                    finding(f"CONTRADICTORY_{field}", task.id, list(condition_key))
    for condition_key, choices in initial.items():
        if len(choices) > 1:
            finding("CONTRADICTORY_BASELINE", None, list(condition_key))
    for task_id in order:
        task = tasks[task_id]
        for predicate in task.requires:
            writers = effects[predicate.key()]
            preceding = set(writers) & ancestors[task_id]
            latest = {
                key for key in preceding if not any(key in ancestors[other] for other in preceding)
            }
            reachable_values = (
                set().union(*(writers[key] for key in latest))
                if latest
                else initial[predicate.key()]
            )
            if predicate.value not in reachable_values:
                finding(
                    "MISSING_STATE_PREREQUISITE",
                    task_id,
                    list(predicate.key()),
                    "undetermined" if not reachable_values else "supported_violation",
                )
            elif reachable_values != {predicate.value}:
                finding("CONFLICTING_PRECEDING_EFFECTS", task_id, sorted(latest))
            for writer, writes in writers.items():
                if (
                    writer != task_id
                    and writer not in preceding
                    and task_id not in ancestors[writer]
                    and writes != {predicate.value}
                ):
                    finding("UNORDERED_CONFLICTING_WRITE", task_id, [writer, *predicate.key()])
        for effect in task.effects:
            if (
                effect.kind != "contract"
                or effect.property != "available"
                or effect.value is not False
            ):
                continue
            for condition_key in initial.keys() | effects.keys():
                if condition_key[:3] != ("cohort", effect.target, "requires_old_contract") or (
                    effect.scope != "all" and condition_key[3] not in {"all", effect.scope}
                ):
                    continue
                # The release of an old-contract cohort must hold immediately before retirement.
                writers = effects[condition_key]
                preceding = set(writers) & ancestors[task_id]
                latest = {
                    writer
                    for writer in preceding
                    if not any(writer in ancestors[other] for other in preceding)
                }
                unsafe_unordered = any(
                    True in values
                    and writer != task_id
                    and writer not in preceding
                    and task_id not in ancestors[writer]
                    for writer, values in writers.items()
                )
                before_retirement = (
                    set().union(*(writers[writer] for writer in latest))
                    if latest
                    else initial.get(condition_key, set())
                )
                if True in before_retirement or unsafe_unordered:
                    finding("PREMATURE_CONTRACT_RETIREMENT", task_id, list(condition_key))
    return order, checks
