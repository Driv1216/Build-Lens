from uuid import uuid4

from buildlens.application.build_obligations import compile_obligations
from buildlens.domain.build_verification import EvidenceTier
from buildlens.domain.planning import Draft, Intent, Obligation, Requirement, Revision, Strategy


def test_plan_compilation_preserves_hard_requirements_and_critical_evidence_strength() -> None:
    revision = Revision(
        plan_id=uuid4(),
        id=uuid4(),
        intent=Intent(
            snapshot_id=uuid4(),
            objective="Protect cross-tenant reads",
            requirements=[
                Requirement(id="tenant", text="Deny reads across tenants", family="security"),
                Requirement(id="persistence", text="Changes survive reconnect", family="database"),
            ],
        ),
        authority={},
        evidence=[],
        analysis=[],
        receipts=[],
        draft=Draft(
            strategies=[Strategy(id="chosen", title="Policy", rationale="Enforce at boundary")]
        ),
        obligations=[
            Obligation(
                id="native",
                origin="derived",
                family="security",
                target="orders",
                property="tenant isolation",
                setup="Tenant A requests tenant B's order",
                assertion="Denied and no side effects",
                critical=True,
                status="unresolved",
                requirement="tenant",
            )
        ],
        assertions=[],
        order={},
        checks=[],
        gaps=[],
        completeness="qualified",
        analytical_validity="qualified",
    )
    obligations = compile_obligations(revision, "chosen")
    assert len(obligations) == 2
    assert {item.source_requirement for item in obligations} == {"tenant", "persistence"}
    assert all(
        item.mandatory and item.required_tier == EvidenceTier.INDEPENDENT for item in obligations
    )
    native = next(item for item in obligations if item.id == "native")
    assert native.setup == "Tenant A requests tenant B's order"
    assert native.expected == "Denied and no side effects"
