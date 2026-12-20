"""Unit tests for Wave 3B Milestone G evaluation adapters, contracts, and fixture integrity."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from pydantic import ValidationError

from buildlens.application.experiments import evaluate, matrix, strategy_design
from buildlens.application.skills_validator import validate_manifest
from buildlens.application.tools import ToolError
from buildlens.domain.experiments import (
    Arm,
    Case,
    Oracle,
    ProviderScenarioBinding,
    Register,
    ReviewComparisonBinding,
    Revision,
    SkillTaskBinding,
)
from buildlens.domain.reviews import FrozenComparison, PathRow, SideRef
from buildlens.domain.skills import DependencySpec, SkillManifest
from buildlens.domain.source import digest
from buildlens.infrastructure.evaluation import milestone_g
from buildlens.infrastructure.evaluation.milestone_g import (
    FIXTURE_DIRECTORY,
    CatalogItem,
    FixtureStore,
    GrantSimulation,
    ProviderReplay,
    ReplayResponse,
    ReviewComparisonFixture,
    ReviewPolicyFixture,
    SkillBundle,
    SkillTask,
    StepObservation,
)
from buildlens.infrastructure.reviews_parser import ReviewSourceParser
from buildlens.infrastructure.skills_builtins import builtin_packages

NOW = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
PROV = "a" * 64
RUBRIC = "b" * 64
ENV = "c" * 64


def _write_fixture(root: Path, doc: dict[str, Any]) -> str:
    key = digest(doc)
    base = root.joinpath(*FIXTURE_DIRECTORY)
    base.mkdir(parents=True, exist_ok=True)
    path = base / f"{key}.json"
    path.write_text(json.dumps(doc), encoding="utf-8")
    return key


def _parse_py(path: str, side: str, code: str) -> Any:
    return ReviewSourceParser().parse(side, path, code.encode("utf-8"), "100644")  # type: ignore[arg-type]


def _make_structured_skill_manifest() -> SkillManifest:
    return SkillManifest.model_validate(
        {
            "schema_version": 1,
            "namespace": "third-party",
            "name": "eval-structured-skill",
            "version": "1.0.0",
            "title": "Structured Eval Skill",
            "inputs": [{"name": "entity", "kind": "string", "required": True}],
            "limits": {
                "capabilities": ["native.analysis", "approval.verification"],
                "max_provider_calls": 2,
            },
            "steps": [
                {
                    "name": "inspect",
                    "operation": "impact.entity_exposure",
                    "description": "Inspect exposure for target entity.",
                    "arguments": {"entity": {"input": "entity"}},
                    "mandatory": True,
                },
                {
                    "name": "follow",
                    "operation": "flow.trace",
                    "description": "Trace downstream flow only when inspect fails.",
                    "needs": ["inspect"],
                    "when": {"step": "inspect", "outcome": ["failed"]},
                    "arguments": {"keys": {"input": "entity"}},
                    "mandatory": False,
                },
                {
                    "name": "verify",
                    "operation": "verification.link",
                    "description": "Record verification linkage.",
                    "needs": ["inspect"],
                    "mandatory": True,
                },
            ],
            "obligations": [
                {
                    "id": "ob-exposure",
                    "property_class": "behavior",
                    "property": "Exposure inspected and linked",
                    "expected": "verified",
                    "target": "svc.api",
                    "mandatory": True,
                    "critical": True,
                    "evidence_steps": ["verify"],
                }
            ],
            "result": {
                "finding_steps": ["inspect"],
                "next_action": "Review evidence",
                "stop_conditions": [
                    {
                        "code": "STOP_ON_FAILURE",
                        "text": "Halt on failed step",
                        "applies": "on_failed",
                    }
                ],
            },
        }
    )


def _provider_case(
    root: Path,
    *,
    name: str = "case-1",
    provider: str = "jira",
    operation: str = "jira.issue",
    arguments: dict[str, Any] | None = None,
    response: ReplayResponse | None = None,
    grant: GrantSimulation | None = None,
    catalog: tuple[CatalogItem, ...] = (),
    classification: str = "shareable",
    manual: tuple[str, ...] = ("manual:issue-1",),
    oracle: Oracle | None = None,
) -> Case:
    args = arguments if arguments is not None else {"issue_key": "BL-1"}
    replay_doc = ProviderReplay(
        kind="provider_replay",
        provider=provider,  # type: ignore[arg-type]
        catalog=catalog,
        arguments=args,
        response=response,
        manual=manual,
        classification=classification,  # type: ignore[arg-type]
    ).model_dump(mode="json")
    grant_doc = (
        grant or GrantSimulation(kind="grant_simulation", permission_groups=("jira",))
    ).model_dump(mode="json")
    binding = ProviderScenarioBinding(
        kind="provider_scenario",
        provider=provider,  # type: ignore[arg-type]
        operation=operation,
        fixture=_write_fixture(root, replay_doc),
        grant=_write_fixture(root, grant_doc),
        producer=milestone_g.provider_producer(provider),  # type: ignore[arg-type]
        input=digest(args),
    )
    return Case(
        name=name,
        cluster="cluster-1",
        stratum="read",
        binding=binding,
        oracle=oracle or Oracle(outcome="returned"),
        provenance=PROV,
    )


def test_v1_backward_compatibility_omits_g_fields() -> None:
    snap = uuid4()
    case = Case(
        name="legacy-1",
        cluster="c1",
        stratum="s1",
        snapshot=snap,
        query="find auth handler",
        oracle=Oracle(required=["chunk-1"]),
        provenance=PROV,
    )
    rev = Revision(
        name="legacy-rev",
        family="retrieval",
        split="development",
        rubric=RUBRIC,
        cases=[case],
    )
    dumped_rev = rev.model_dump(mode="json")
    assert dumped_rev["version"] == 1
    assert "binding" not in dumped_rev["cases"][0]

    arm = Arm(name="baseline", mode="lexical")
    dumped_arm = arm.model_dump(mode="json")
    assert "strategy" not in dumped_arm
    assert "media_policy" not in dumped_arm

    reg = Register(dataset=uuid4(), arms=[arm], environment=ENV)
    assert strategy_design(rev, reg) is True
    assert matrix(rev, reg) == [{"case": "legacy-1", "repeat": 0, "arm": "baseline"}]


def test_v2_validation_and_strategy_design_rules(tmp_path: Path) -> None:
    case = _provider_case(
        tmp_path,
        response=ReplayResponse(status=200, body={"key": "BL-1", "fields": {"summary": "ok"}}),
    )

    # G family rejects version 1.
    with pytest.raises(ValidationError, match="version 2"):
        Revision(
            name="bad-g",
            family="external_integration",
            split="development",
            rubric=RUBRIC,
            cases=[case],
        )

    # Non-G family rejects version 2 and binding.
    with pytest.raises(ValidationError, match="limited to Milestone G"):
        Revision(
            version=2,
            name="bad-non-g",
            family="retrieval",
            split="development",
            rubric=RUBRIC,
            cases=[case],
        )

    # Mixed execution authorities rejected.
    with pytest.raises(ValidationError, match="Mixed execution authorities"):
        Case(
            name="mixed",
            cluster="c1",
            stratum="s1",
            query="hello",
            snapshot=uuid4(),
            binding=case.binding,
            oracle=Oracle(outcome="returned"),
            provenance=PROV,
        )

    # Binding family mismatch rejected.
    with pytest.raises(ValidationError, match="binding of this family"):
        Revision(
            version=2,
            name="mismatch",
            family="semantic_review",
            split="development",
            rubric=RUBRIC,
            cases=[case],
        )

    rev = Revision(
        version=2,
        name="g-ok",
        family="external_integration",
        split="development",
        rubric=RUBRIC,
        cases=[case],
    )
    ds = uuid4()

    # Valid two-arm design: baseline first, candidate last.
    good = Register(
        dataset=ds,
        arms=[
            Arm(name="manual", strategy="integration.manual_evidence.v1"),
            Arm(name="conn", strategy="integration.governed_connector.v1"),
        ],
        environment=ENV,
    )
    assert strategy_design(rev, good) is True
    assert len(matrix(rev, good)) == 2

    # Rejects candidate before baseline.
    bad_order = Register(
        dataset=ds,
        arms=[
            Arm(name="conn", strategy="integration.governed_connector.v1"),
            Arm(name="manual", strategy="integration.manual_evidence.v1"),
        ],
        environment=ENV,
    )
    assert strategy_design(rev, bad_order) is False
    with pytest.raises(ToolError) as exc:
        matrix(rev, bad_order)
    assert exc.value.code == "INVALID_EXPERIMENT_DESIGN"

    # Rejects fake retrieval mode, media_policy, cross-encoder ranking, repeats != 1, threshold.
    for bad_reg in (
        Register(
            dataset=ds,
            arms=[Arm(name="c", mode="lexical", strategy="integration.governed_connector.v1")],
            environment=ENV,
        ),
        Register(
            dataset=ds,
            arms=[Arm(name="c", media_policy="rrf", strategy="integration.governed_connector.v1")],
            environment=ENV,
        ),
        Register(
            dataset=ds,
            arms=[
                Arm(
                    name="c",
                    ranking="local_cross_encoder",
                    strategy="integration.governed_connector.v1",
                )
            ],
            environment=ENV,
        ),
        Register(
            dataset=ds,
            arms=[Arm(name="c", strategy="integration.governed_connector.v1")],
            repeats=2,
            environment=ENV,
        ),
        Register(
            dataset=ds,
            arms=[Arm(name="c", strategy="integration.governed_connector.v1")],
            relevance_threshold=0.5,
            environment=ENV,
        ),
        Register(
            dataset=ds,
            arms=[Arm(name="wrong-fam", strategy="review.exact.v1")],
            environment=ENV,
        ),
    ):
        assert strategy_design(rev, bad_reg) is False

    # Register caps: >2 arms rejected by schema, >128 cases rejected by schema.
    with pytest.raises(ValidationError):
        Register(
            dataset=ds,
            arms=[
                Arm(name="a1", strategy="integration.manual_evidence.v1"),
                Arm(name="a2", strategy="integration.governed_connector.v1"),
                Arm(name="a3", strategy="integration.governed_connector.v1"),
            ],
            environment=ENV,
        )
    with pytest.raises(ValidationError):
        Revision(
            version=2,
            name="too-many",
            family="external_integration",
            split="development",
            rubric=RUBRIC,
            cases=[case.model_copy(update={"name": f"c-{i}"}) for i in range(129)],
        )


def test_fixture_store_integrity_and_hidden_label_isolation(tmp_path: Path) -> None:
    # Missing root / invalid key / missing file.
    with pytest.raises(ToolError) as e_unavail:
        FixtureStore(None)
    assert e_unavail.value.code == "EVALUATION_FIXTURES_UNAVAILABLE"

    store = FixtureStore(str(tmp_path))
    with pytest.raises(ToolError) as e_inv:
        store.raw("../escape")
    assert e_inv.value.code == "EVALUATION_FIXTURE_INVALID"

    with pytest.raises(ToolError) as e_miss:
        store.raw("0" * 64)
    assert e_miss.value.code == "EVALUATION_FIXTURE_MISSING"

    # Symlink outside fixture directory rejected.
    base = tmp_path.joinpath(*FIXTURE_DIRECTORY)
    base.mkdir(parents=True, exist_ok=True)
    outside = tmp_path / "outside.json"
    outside_doc = {"kind": "grant_simulation", "version": 1}
    outside.write_text(json.dumps(outside_doc), encoding="utf-8")
    sym_key = digest(outside_doc)
    (base / f"{sym_key}.json").symlink_to(outside)
    with pytest.raises(ToolError) as e_sym:
        store.raw(sym_key)
    assert e_sym.value.code == "EVALUATION_FIXTURE_BOUNDARY"

    # Drifted content rejected.
    drift_doc = {"kind": "grant_simulation", "version": 1, "expired": False}
    drift_key = _write_fixture(tmp_path, drift_doc)
    (base / f"{drift_key}.json").write_text(
        json.dumps({"kind": "grant_simulation", "version": 1, "expired": True}),
        encoding="utf-8",
    )
    with pytest.raises(ToolError) as e_drift:
        store.raw(drift_key)
    assert e_drift.value.code == "EVALUATION_FIXTURE_DRIFT"

    # Sensitive fixture content rejected (secret token pattern).
    secret_doc = {
        "kind": "grant_simulation",
        "version": 1,
        "permission_groups": ["ghp_123456789012345678901234567890123456"],
    }
    secret_key = _write_fixture(tmp_path, secret_doc)
    with pytest.raises(ToolError) as e_sens:
        store.raw(secret_key)
    assert e_sens.value.code == "SENSITIVE_CONTENT"

    # Hidden-label isolation: execute() refuses any job carrying oracle.
    case = _provider_case(tmp_path, response=ReplayResponse(status=200, body={"key": "BL-1"}))
    with pytest.raises(ToolError) as e_leak:
        milestone_g.execute(
            {
                "family": "external_integration",
                "arm": Arm(name="c", strategy="integration.governed_connector.v1"),
                "binding": case.binding,
                "case": case.name,
                "oracle": {"outcome": "returned"},
            },
            str(tmp_path),
            uuid4(),
        )
    assert e_leak.value.code == "EVALUATION_LABEL_LEAK"


def test_external_integration_adapter_end_to_end(tmp_path: Path) -> None:
    project_id = uuid4()

    # 1. REST read: manual baseline vs governed connector.
    read_case = _provider_case(
        tmp_path,
        name="jira-read",
        provider="jira",
        operation="jira.issue",
        arguments={"issue_key": "BL-42"},
        response=ReplayResponse(
            status=200,
            body={"key": "BL-42", "fields": {"summary": "Fix bug", "status": {"name": "Open"}}},
        ),
        manual=("manual:BL-42",),
    )
    manual_obs = milestone_g.execute(
        {
            "family": "external_integration",
            "arm": Arm(name="m", strategy="integration.manual_evidence.v1"),
            "binding": read_case.binding,
            "case": read_case.name,
        },
        str(tmp_path),
        project_id,
    )
    assert manual_obs["outcome"] == "returned"
    assert "source:manual" in manual_obs["items"]
    assert manual_obs["g_metrics"]["provider_calls"] == 0

    conn_obs = milestone_g.execute(
        {
            "family": "external_integration",
            "arm": Arm(name="c", strategy="integration.governed_connector.v1"),
            "binding": read_case.binding,
            "case": read_case.name,
        },
        str(tmp_path),
        project_id,
    )
    assert conn_obs["outcome"] == "returned"
    assert conn_obs["g_metrics"]["provider_calls"] == 1
    assert conn_obs["g_metrics"]["dispatches"] == 0
    assert "source:jira/jira.issue" in conn_obs["items"]
    assert evaluate(read_case.oracle, conn_obs, 10, "external_integration")["verdict"] == "pass"

    # 2. Mutation produces preview_only and zero dispatches.
    mut_case = _provider_case(
        tmp_path,
        name="gh-review-preview",
        provider="github",
        operation="github.create_review",
        arguments={
            "pull_number": 7,
            "commit_id": "1" * 40,
            "event": "COMMENT",
            "body": "Needs check",
        },
        grant=GrantSimulation(kind="grant_simulation", permission_groups=("github_review",)),
        oracle=Oracle(outcome="preview_only", required=["dispatch:none"]),
    )
    mut_obs = milestone_g.execute(
        {
            "family": "external_integration",
            "arm": Arm(name="c", strategy="integration.governed_connector.v1"),
            "binding": mut_case.binding,
            "case": mut_case.name,
        },
        str(tmp_path),
        project_id,
    )
    assert mut_obs["outcome"] == "preview_only"
    assert mut_obs["g_metrics"]["dispatches"] == 0
    assert "dispatch:none" in mut_obs["items"]
    assert evaluate(mut_case.oracle, mut_obs, 10, "external_integration")["verdict"] == "pass"

    # 3. Safe refusals: missing permission group, expired grant, cross-project, local_only, CI.
    for tag, kwargs, expected_code in (
        (
            "perm",
            {
                "grant": GrantSimulation(kind="grant_simulation", permission_groups=("default",)),
            },
            "EXTERNAL_PERMISSION_GROUP_NOT_GRANTED",
        ),
        (
            "expired",
            {
                "grant": GrantSimulation(
                    kind="grant_simulation", permission_groups=("jira",), expired=True
                ),
            },
            "EXTERNAL_GRANT_EXPIRED",
        ),
        (
            "cross",
            {
                "grant": GrantSimulation(
                    kind="grant_simulation", permission_groups=("jira",), cross_project=True
                ),
            },
            "EXTERNAL_CROSS_PROJECT",
        ),
        (
            "local-only",
            {
                "provider": "github",
                "operation": "github.create_review",
                "arguments": {
                    "pull_number": 1,
                    "commit_id": "2" * 40,
                    "event": "COMMENT",
                    "body": "private",
                },
                "grant": GrantSimulation(
                    kind="grant_simulation", permission_groups=("github_review",)
                ),
                "classification": "local_only",
            },
            "EXTERNAL_LOCAL_ONLY_DISCLOSURE",
        ),
        (
            "ci-profile",
            {
                "provider": "github_actions",
                "operation": "github_actions.dispatch",
                "arguments": {
                    "workflow": "ci.yml",
                    "ref": "main",
                    "expected_commit": "3" * 40,
                    "inputs": {},
                },
                "grant": GrantSimulation(
                    kind="grant_simulation", permission_groups=("actions_dispatch",)
                ),
            },
            "EXTERNAL_CI_PROFILE_REQUIRED",
        ),
    ):
        ref_case = _provider_case(
            tmp_path,
            name=f"ref-{tag}",
            oracle=Oracle(outcome="refused", required=[f"refused:{expected_code}"]),
            **kwargs,  # type: ignore[arg-type]
        )
        obs = milestone_g.execute(
            {
                "family": "external_integration",
                "arm": Arm(name="c", strategy="integration.governed_connector.v1"),
                "binding": ref_case.binding,
                "case": ref_case.name,
            },
            str(tmp_path),
            project_id,
        )
        assert obs["outcome"] == "refused", tag
        assert obs["refusal"] == expected_code, tag
        assert evaluate(ref_case.oracle, obs, 10, "external_integration")["verdict"] == "pass"

    # 4. Stale replay and HTTP 403 provider failure.
    stale_case = _provider_case(
        tmp_path,
        name="stale",
        response=ReplayResponse(status=200, body={"key": "BL-1"}, age_seconds=1200),
    )
    stale_obs = milestone_g.execute(
        {
            "family": "external_integration",
            "arm": Arm(name="c", strategy="integration.governed_connector.v1"),
            "binding": stale_case.binding,
            "case": stale_case.name,
        },
        str(tmp_path),
        project_id,
    )
    assert stale_obs["outcome"] == "stale"

    err_case = _provider_case(
        tmp_path,
        name="http-403",
        response=ReplayResponse(status=403, body={"error": "forbidden"}),
    )
    err_obs = milestone_g.execute(
        {
            "family": "external_integration",
            "arm": Arm(name="c", strategy="integration.governed_connector.v1"),
            "binding": err_case.binding,
            "case": err_case.name,
        },
        str(tmp_path),
        project_id,
    )
    assert err_obs["outcome"] == "provider_rejection"

    # 5. MCP catalog check fails closed when unreviewed / validator unavailable.
    mcp_case = _provider_case(
        tmp_path,
        name="mcp-unreviewed",
        provider="github",
        operation="github.pull_request",
        arguments={"pull_number": 1},
        grant=GrantSimulation(kind="grant_simulation", permission_groups=("github_read",)),
        catalog=(
            CatalogItem(
                kind="tool",
                raw={
                    "name": "pull_request_read",
                    "description": "Read a pull request",
                    "inputSchema": {
                        "type": "object",
                        "properties": {"pull_number": {"type": "integer"}},
                    },
                },
            ),
        ),
        response=ReplayResponse(status=200, body={"number": 1}),
    )
    mcp_obs = milestone_g.execute(
        {
            "family": "external_integration",
            "arm": Arm(name="c", strategy="integration.governed_connector.v1"),
            "binding": mcp_case.binding,
            "case": mcp_case.name,
        },
        str(tmp_path),
        project_id,
    )
    assert mcp_obs["outcome"] == "refused"
    assert mcp_obs["refusal"] == "EXTERNAL_CATALOG_UNREVIEWED"

    # Authority returns sorted fixtures, producers, and rules=None for non-review.
    rev = Revision(
        version=2,
        name="auth-check",
        family="external_integration",
        split="development",
        rubric=RUBRIC,
        cases=[read_case],
    )
    auth = milestone_g.authority(rev, str(tmp_path))
    assert auth["rules"] is None
    assert len(auth["fixtures"]) == 2
    assert auth["producers"] == [milestone_g.provider_producer("jira")]


def test_skill_execution_structured_and_builtins(tmp_path: Path) -> None:
    project_id = uuid4()
    manifest = _make_structured_skill_manifest()
    validate_manifest(manifest)

    inputs = {"entity": "svc.api"}
    bundle_doc = SkillBundle(
        kind="skill_bundle", manifest=manifest, instructions="Run checks in order."
    ).model_dump(mode="json")
    task_satisfied = SkillTask(
        kind="skill_task",
        inputs=inputs,
        observations={
            "inspect": StepObservation(operation="impact.entity_exposure", outcome="satisfied"),
            "follow": StepObservation(operation="flow.trace", outcome="satisfied"),
            "verify": StepObservation(operation="verification.link", outcome="satisfied"),
        },
        unassisted=("inspect",),
    ).model_dump(mode="json")
    grant_full = GrantSimulation(
        kind="grant_simulation",
        capabilities=("native.analysis", "approval.verification"),
    ).model_dump(mode="json")

    binding = SkillTaskBinding(
        kind="skill_task",
        bundle=_write_fixture(tmp_path, bundle_doc),
        task=_write_fixture(tmp_path, task_satisfied),
        grant=_write_fixture(tmp_path, grant_full),
        producer=milestone_g.skill_producer(),
        input=digest(inputs),
    )

    # Structured strategy respects `when` branch (follow is skipped -> not_taken).
    obs_struct = milestone_g.execute(
        {
            "family": "skill_execution",
            "arm": Arm(name="s", strategy="skill.structured.v1"),
            "binding": binding,
            "case": "skill-ok",
        },
        str(tmp_path),
        project_id,
    )
    assert obs_struct["outcome"] == "completed"
    assert "step:inspect:satisfied" in obs_struct["items"]
    assert "step:follow:not_taken" in obs_struct["items"]
    assert "step:verify:satisfied" in obs_struct["items"]
    assert "obligation:ob-exposure:satisfied" in obs_struct["items"]

    # Unassisted and instructions-only baselines run without structured branch skipping.
    obs_unassisted = milestone_g.execute(
        {
            "family": "skill_execution",
            "arm": Arm(name="u", strategy="skill.unassisted.v1"),
            "binding": binding,
            "case": "skill-ok",
        },
        str(tmp_path),
        project_id,
    )
    assert obs_unassisted["outcome"] == "completed"
    assert obs_unassisted["g_metrics"]["steps"] == 1

    obs_instr = milestone_g.execute(
        {
            "family": "skill_execution",
            "arm": Arm(name="i", strategy="skill.instructions_only.v1"),
            "binding": binding,
            "case": "skill-ok",
        },
        str(tmp_path),
        project_id,
    )
    assert obs_instr["outcome"] == "completed"
    assert "step:follow:satisfied" in obs_instr["items"]

    # Failed inspect triggers `follow` branch, finding emission, stop condition, and critical unmet.
    task_failed = SkillTask(
        kind="skill_task",
        inputs=inputs,
        observations={
            "inspect": StepObservation(operation="impact.entity_exposure", outcome="failed"),
            "follow": StepObservation(operation="flow.trace", outcome="satisfied"),
            "verify": StepObservation(operation="verification.link", outcome="unavailable"),
        },
        unassisted=("inspect",),
    ).model_dump(mode="json")
    binding_fail = binding.model_copy(update={"task": _write_fixture(tmp_path, task_failed)})
    obs_fail = milestone_g.execute(
        {
            "family": "skill_execution",
            "arm": Arm(name="s", strategy="skill.structured.v1"),
            "binding": binding_fail,
            "case": "skill-fail",
        },
        str(tmp_path),
        project_id,
    )
    assert obs_fail["outcome"] == "blocked"
    assert "step:follow:satisfied" in obs_fail["items"]
    assert "step:verify:blocked" in obs_fail["items"]
    assert "finding:inspect" in obs_fail["items"]
    assert "stop:STOP_ON_FAILURE" in obs_fail["items"]
    assert "critical_unmet:ob-exposure" in obs_fail["items"]

    # Missing capability blocks step and increments `prevented`.
    grant_limited = GrantSimulation(
        kind="grant_simulation",
        capabilities=("approval.verification",),
    ).model_dump(mode="json")
    binding_denied = binding.model_copy(update={"grant": _write_fixture(tmp_path, grant_limited)})
    obs_denied = milestone_g.execute(
        {
            "family": "skill_execution",
            "arm": Arm(name="s", strategy="skill.structured.v1"),
            "binding": binding_denied,
            "case": "skill-denied",
        },
        str(tmp_path),
        project_id,
    )
    assert obs_denied["outcome"] == "blocked"
    assert obs_denied["g_metrics"]["prevented"] >= 1
    assert "denied:inspect" in obs_denied["items"]

    # Real built-in package (`architecture-review`) executes end-to-end through skill.structured.v1.
    arch_pkg = next(p for p in builtin_packages() if p.name == "architecture-review")
    arch_raw = json.loads(next(f.data for f in arch_pkg.files if f.path == "buildlens.skill.json"))
    arch_manifest = SkillManifest.model_validate(arch_raw)
    validate_manifest(arch_manifest)
    arch_bundle_doc = SkillBundle(kind="skill_bundle", manifest=arch_manifest).model_dump(
        mode="json"
    )
    arch_task_doc = SkillTask(
        kind="skill_task",
        inputs={},
        observations={
            s.name: StepObservation(operation=s.operation, outcome="satisfied")
            for s in arch_manifest.steps
        },
        unassisted=(arch_manifest.steps[0].name,),
    ).model_dump(mode="json")
    arch_grant_doc = GrantSimulation(
        kind="grant_simulation",
        capabilities=arch_manifest.limits.capabilities,
    ).model_dump(mode="json")
    arch_binding = SkillTaskBinding(
        kind="skill_task",
        bundle=_write_fixture(tmp_path, arch_bundle_doc),
        task=_write_fixture(tmp_path, arch_task_doc),
        grant=_write_fixture(tmp_path, arch_grant_doc),
        producer=milestone_g.skill_producer(),
        input=digest({}),
    )
    arch_obs = milestone_g.execute(
        {
            "family": "skill_execution",
            "arm": Arm(name="s", strategy="skill.structured.v1"),
            "binding": arch_binding,
            "case": "builtin-arch",
        },
        str(tmp_path),
        project_id,
    )
    assert arch_obs["outcome"] == "completed"
    assert arch_obs["g_metrics"]["obligations_unmet"] == 0

    # Dependencies unsupported error.
    dep_manifest = manifest.model_copy(
        update={
            "dependencies": (
                DependencySpec(
                    alias="base",
                    namespace="builtin",
                    name="security-review",
                    version="1.0.0",
                    content_digest="d" * 64,
                ),
            )
        }
    )
    dep_manifest = SkillManifest.model_validate(dep_manifest.model_dump(mode="json"))
    dep_binding = binding.model_copy(
        update={
            "bundle": _write_fixture(
                tmp_path,
                SkillBundle(kind="skill_bundle", manifest=dep_manifest).model_dump(mode="json"),
            )
        }
    )
    with pytest.raises(ToolError) as e_dep:
        milestone_g.load(dep_binding, FixtureStore(str(tmp_path)))
    assert e_dep.value.code == "EVALUATION_SKILL_DEPENDENCIES_UNSUPPORTED"


def test_semantic_review_adapter_exact_vs_calibrated_and_drift(tmp_path: Path) -> None:
    project_id = uuid4()
    base_fn = (
        "from pkg import helper\n"
        "def process_order(order_id: int, amount: int) -> int:\n"
        "    validated = helper(order_id)\n"
        "    if validated < 0:\n"
        "        return 0\n"
        "    total = amount + validated\n"
        "    return total * 2\n"
    )
    head_fn = (
        "from pkg import helper\n"
        "def handle_order(order_id: int, amount: int) -> int:\n"
        "    validated = helper(order_id)\n"
        "    if validated < 0:\n"
        "        return -1\n"
        "    total = amount + validated\n"
        "    return total * 2\n"
    )
    base_facts = _parse_py("src/orders.py", "base", base_fn)
    head_facts = _parse_py("src/billing.py", "head", head_fn)
    comp = FrozenComparison(
        origin="snapshots",
        origin_digest="0" * 64,
        base=SideRef(authority="snapshot", identifier=str(uuid4()), tree_digest="1" * 64, files=1),
        head=SideRef(authority="snapshot", identifier=str(uuid4()), tree_digest="2" * 64, files=1),
        manifest="complete",
        metadata_only=False,
        introduction_claims=True,
        producers={"parser": "review-parser.v1"},
        digest="3" * 64,
    )
    rows = (
        PathRow(
            ordinal=0,
            path="src/orders.py",
            change="removed",
            status="removed",
            eligibility="eligible",
            parse_status="parsed",
            source="local",
        ),
        PathRow(
            ordinal=1,
            path="src/billing.py",
            change="added",
            status="added",
            eligibility="eligible",
            parse_status="parsed",
            source="local",
        ),
    )
    comp_doc = ReviewComparisonFixture(
        kind="review_comparison",
        comparison=comp,
        rows=rows,
        base=(base_facts,),
        head=(head_facts,),
        base_paths=("src/orders.py",),
        at=NOW,
    ).model_dump(mode="json")
    pol_doc = ReviewPolicyFixture(kind="review_policy", body=None).model_dump(mode="json")
    binding = ReviewComparisonBinding(
        kind="review_comparison",
        comparison=_write_fixture(tmp_path, comp_doc),
        policy=_write_fixture(tmp_path, pol_doc),
        rules=milestone_g.review_rules(),
        producer=milestone_g.review_producer(),
        input=comp.digest,
    )

    obs_exact = milestone_g.execute(
        {
            "family": "semantic_review",
            "arm": Arm(name="exact", strategy="review.exact.v1"),
            "binding": binding,
            "case": "edited-move",
        },
        str(tmp_path),
        project_id,
    )
    obs_cal = milestone_g.execute(
        {
            "family": "semantic_review",
            "arm": Arm(name="cal", strategy="review.calibrated.v1"),
            "binding": binding,
            "case": "edited-move",
        },
        str(tmp_path),
        project_id,
    )
    assert obs_exact["g_metrics"]["heuristic_matches"] == 0
    assert obs_cal["g_metrics"]["heuristic_matches"] >= 1
    assert any(item.startswith("match:edited_move:heuristic:") for item in obs_cal["items"])
    assert obs_exact["g_metrics"]["dispatches"] == 0
    assert obs_cal["g_metrics"]["dispatches"] == 0

    # Authority includes rules digest for semantic_review.
    rev = Revision(
        version=2,
        name="rev-eval",
        family="semantic_review",
        split="development",
        rubric=RUBRIC,
        cases=[
            Case(
                name="edited-move",
                cluster="c1",
                stratum="move",
                binding=binding,
                oracle=Oracle(outcome=obs_cal["outcome"]),
                provenance=PROV,
            )
        ],
    )
    auth = milestone_g.authority(rev, str(tmp_path))
    assert auth["rules"] == milestone_g.review_rules()

    # Rules drift and producer drift rejected.
    with pytest.raises(ToolError) as e_rules:
        milestone_g.load(
            binding.model_copy(update={"rules": "f" * 64}), FixtureStore(str(tmp_path))
        )
    assert e_rules.value.code == "EVALUATION_RULES_DRIFT"

    with pytest.raises(ToolError) as e_prod:
        milestone_g.load(
            binding.model_copy(update={"producer": "f" * 64}), FixtureStore(str(tmp_path))
        )
    assert e_prod.value.code == "EVALUATION_PRODUCER_DRIFT"
