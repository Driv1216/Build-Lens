from threading import BoundedSemaphore, Event
from time import monotonic
from uuid import uuid4

import pytest

from buildlens.application.planning import _provider_schema
from buildlens.application.planning_reasoning import assess, change_digest, derive
from buildlens.application.tools import Dispatcher, Observation, Scope, Tool, Work
from buildlens.domain.planning import (
    Assertion,
    Draft,
    Intent,
    Predicate,
    Prerequisite,
    ProposedChange,
    Requirement,
    Strategy,
    Task,
    VerificationCheck,
    sequence,
)
from buildlens.domain.tools import ItemPage, Json, PageArgs, Receipt
from buildlens.domain.tools import TestArgs as RunArgs
from buildlens.domain.tools import TestResult as RunResult


def test_native_contract_dispatch_and_authority_recheck() -> None:
    project, snapshot = uuid4(), uuid4()
    scope = Scope(project, snapshot, "cli")
    receipts: list[Receipt] = []
    active = "structural-1"

    def authority(_: Scope) -> Json:
        return {
            "project": str(project),
            "snapshot": str(snapshot),
            "manifest": "manifest",
            "policy": "policy",
            "structure": active,
        }

    def handler(scope: Scope, args: PageArgs, work: Work) -> Observation:
        nonlocal active
        work.remaining()
        if args.prefix == "drift":
            active = "structural-2"
        return Observation(
            ItemPage(items=[{"locator": "source.py"}]),
            {"dependencies": {"structure": "structural-1"}},
        )

    service = Dispatcher(
        [
            Tool("sample", "Example", "analysis", PageArgs, ItemPage, handler),
            Tool(
                "run_test",
                "Unavailable",
                "target_execution",
                RunArgs,
                RunResult,
                None,
                unavailable="ISOLATED_EXECUTION_UNAVAILABLE",
            ),
        ],
        authority,
        receipts.append,
        BoundedSemaphore(1),
        4096,
    )
    assert service.discover(scope)[1].available is False
    result = service.invoke(scope, "sample", {}, Work(monotonic() + 2))
    assert result.data == {"items": [{"locator": "source.py"}], "next": None}
    assert result.receipt.result_digest and result.receipt.attempt_id
    assert service.invoke(scope, "sample", {"extra": True}, Work(monotonic() + 2)).receipt.code == (
        "INVALID_TOOL_ARGUMENTS"
    )
    assert service.invoke(
        scope, "sample", {"prefix": "drift"}, Work(monotonic() + 2)
    ).receipt.code == ("TOOL_AUTHORITY_CHANGED")
    unavailable = service.invoke(scope, "run_test", {}, Work(monotonic() + 2))
    assert unavailable.receipt.code == "ISOLATED_EXECUTION_UNAVAILABLE"
    assert unavailable.receipt.attempt_id is None
    stop = Event()
    stop.set()
    assert service.invoke(scope, "sample", {}, Work(monotonic() + 2, stop)).receipt.outcome == (
        "cancelled"
    )
    assert len(receipts) == 5


def test_typed_rollout_detects_unordered_and_premature_operations() -> None:
    old = Predicate(kind="contract", target="v1", property="available", value=True)
    cohort = Predicate(
        kind="cohort", target="v1", property="requires_old_contract", scope="legacy", value=True
    )
    transition = Task(
        id="migrate",
        title="Migrate",
        phase="deployment",
        requires=[old],
        effects=[cohort.model_copy(update={"value": False})],
    )
    end = Task(
        id="retire",
        title="Retire",
        phase="deployment",
        effects=[old.model_copy(update={"value": False})],
    )
    strategy = Strategy(
        id="compatible",
        title="Compatible rollout",
        rationale="Stage retirement",
        tasks=[transition, end],
    )
    order, checks = sequence(strategy, [old, cohort])
    assert order == ["migrate", "retire"]
    assert {item.code for item in checks} == {
        "PREMATURE_CONTRACT_RETIREMENT",
        "UNORDERED_CONFLICTING_WRITE",
    }
    end.prerequisites = [
        Prerequisite(task="migrate", kind="deployment", reason="Legacy cohort has moved")
    ]
    assert sequence(strategy, [old, cohort]) == (["migrate", "retire"], [])
    transition.prerequisites = [Prerequisite(task="retire", kind="deployment", reason="Cycle")]
    assert any(
        item.code == "TASK_DEPENDENCY_CYCLE" for item in sequence(strategy, [old, cohort])[1]
    )


def test_critical_obligation_survives_model_omission_and_known_is_attributed() -> None:
    intent = Intent(
        snapshot_id=uuid4(),
        objective="Preserve Orders API clients",
        requirements=[
            Requirement(id="compat", text="Preserve old clients", family="api"),
        ],
    )
    draft = Draft(
        strategies=[
            Strategy(
                id="new",
                title="Contract change",
                rationale="Roll out",
                changes=[
                    ProposedChange(
                        id="rename",
                        family="api",
                        target="Orders",
                        property="api_response_contract.status",
                        description="Rename status",
                        locator="orders.py",
                        requirements=["compat"],
                    ),
                ],
            )
        ],
        claims=[
            Assertion(
                id="unproved",
                text="The deployed system never serves old clients.",
                classification="known",
                evidence=["fact"],
            ),
            Assertion(
                id="fabricated",
                text="A missing selector proves an assertion.",
                classification="known",
                evidence=["missing"],
            ),
        ],
    )
    observations: list[Json] = [{"id": "fact", "kind": "architecture_edge"}]
    analyses: list[Json] = [
        {
            "tool": "analyze_impact",
            "mode": "hypothesis",
            "strategy": "new",
            "change_ids": ["rename"],
            "change_digests": {"rename": change_digest(draft.strategies[0].changes[0])},
            "locator": "orders.py",
            "changes": [
                {
                    "id": "native",
                    "property": "api_response_contract",
                    "entity": "Orders",
                    "locator": "orders.py",
                    "field": "status",
                }
            ],
            "tests": [{"origin": "native", "potential_execution": True, "property_assertions": []}],
            "evidence_ids": ["fact"],
        }
    ]
    obligations, _, checks, claims = derive(intent, draft, observations, analyses)
    assert any(
        row.critical
        and row.origin == "derived"
        and row.requirement == "compat"
        and row.status == "unresolved"
        for row in obligations
    )
    native = next(row for row in obligations if row.property == "api_response_contract")
    assert native.change == "rename" and native.evidence == ["fact"]
    assert native.test_signals[0]["property_assertions"] == []
    assert next(row for row in claims if row.id == "unproved").classification == "inferred"
    assert not any(row.id == "fabricated" for row in claims)
    assert any(row.code == "INVALID_CITATION" for row in checks)
    draft.strategies[0].changes[0].target = "DifferentRoute"
    changed, _, _, _ = derive(intent, draft, observations, analyses)
    assert all(item.property != "api_response_contract" for item in changed)
    assert any(item.reason == "PROPOSED_CHANGE_IMPACT_UNRESOLVED" for item in changed)


def test_provider_schema_has_closed_stage16_operation_shape() -> None:
    schema = _provider_schema()
    fields = schema["$defs"]["HypothesisSuggestion"]["properties"]
    operation = fields["operations"]["items"]
    assert operation["additionalProperties"] is False
    assert "require_parameter" in operation["properties"]["kind"]["enum"]
    assert "test_signals" not in schema["$defs"]["Obligation"]["properties"]


def test_concrete_verification_required_for_global_obligation() -> None:
    requirement = Requirement(id="r" * 80, family="api", text="Preserve legacy clients")
    intent = Intent(snapshot_id=uuid4(), objective="Migrate carefully", constraints=[requirement])
    task = Task(id="deploy", title="Deploy", phase="deployment", requirements=[requirement.id])
    strategy = Strategy(id="rollout", title="Rollout", rationale="Coexist", tasks=[task])
    draft = Draft(strategies=[strategy], recommended=strategy.id)
    obligations, _, checks, claims = derive(intent, draft, [], [])
    assert claims[0].text == requirement.text
    assert assess(draft, obligations, checks)[0]["status"] == "conditional"
    obligation = obligations[0]
    task.obligations = [obligation.id]
    assert derive(intent, draft, [], [])[0][0].status == "unresolved"
    task.verification = [
        VerificationCheck(
            obligation=obligation.id,
            target=obligation.target,
            property=obligation.property,
            scope="v1 legacy cohort",
            input="GET v1 with the old query fields",
            expected="The existing response contract is satisfied",
        )
    ]
    obligations, _, checks, _ = derive(intent, draft, [], [])
    assert obligations[0].status == "planned"
    assert assess(draft, obligations, checks)[0]["status"] == "eligible_for_review"


def test_rollout_detects_cohort_introduced_by_a_predecessor() -> None:
    registered = Task(
        id="register",
        title="Register cohort",
        phase="integration",
        effects=[
            Predicate(
                kind="cohort",
                target="v1",
                property="requires_old_contract",
                scope="legacy",
                value=True,
            ),
        ],
    )
    retire = Task(
        id="retire",
        title="Retire API",
        phase="deployment",
        effects=[
            Predicate(kind="contract", target="v1", property="available", value=False),
        ],
        prerequisites=[Prerequisite(task="register", kind="deployment", reason="Sequence")],
    )
    strategy = Strategy(
        id="rollout", title="Rollout", rationale="Coexist", tasks=[registered, retire]
    )
    assert [check.code for check in sequence(strategy, [])[1]] == ["PREMATURE_CONTRACT_RETIREMENT"]


def test_dispatcher_rechecks_child_deadline(monkeypatch: pytest.MonkeyPatch) -> None:
    elapsed = 0.0
    monkeypatch.setattr("buildlens.application.tools.monotonic", lambda: elapsed)

    def handler(_scope: Scope, _args: PageArgs, _work: Work) -> Observation:
        nonlocal elapsed
        elapsed = 2
        return Observation(ItemPage(items=[]), {}, source_bytes=17)

    project, snapshot = uuid4(), uuid4()
    dispatcher = Dispatcher(
        [Tool("sample", "Sample", "analysis", PageArgs, ItemPage, handler, timeout=1)],
        lambda _: {
            "project": str(project),
            "snapshot": str(snapshot),
            "manifest": "m",
            "policy": "p",
        },
        lambda _: None,
        BoundedSemaphore(1),
        4096,
    )
    result = dispatcher.invoke(Scope(project, snapshot, "cli"), "sample", {}, Work(9))
    assert result.receipt.outcome == "timeout" and result.receipt.source_bytes == 17
