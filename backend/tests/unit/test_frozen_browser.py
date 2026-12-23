import asyncio
import base64
import json
from typing import Any, cast
from uuid import uuid4

import pytest

from buildlens.domain.build_execution import GuestJob
from buildlens.domain.build_verification import VerificationObligation
from buildlens.domain.runtime_exploration import (
    BrowserAction,
    BrowserLocator,
    BrowserScenario,
    ServiceJob,
)
from buildlens.infrastructure.build_native_verification import NativeCheck, NativeVerification
from buildlens.infrastructure.build_vm import NativeVM


def browser_check() -> NativeCheck:
    scenario = BrowserScenario(
        actions=(
            BrowserAction(id="login", kind="fixture_login"),
            BrowserAction(
                id="read",
                kind="dom",
                locator=BrowserLocator(by="role", role="heading", name="Dashboard"),
            ),
        )
    )
    return NativeCheck(
        id="visible",
        obligation="visible",
        kind="browser",
        job=ServiceJob(scenario=scenario),
        expected_stdout='{"read":"Dashboard"}',
    )


def test_browser_oracle_is_scoped_e2_and_cannot_promote_workload_output() -> None:
    check = browser_check()
    compiled = check.compile(
        VerificationObligation(
            id="visible",
            origin="owner_requirement",
            property_class="behavior",
            property="The expected heading is visible",
        )
    )
    assert compiled.evidence_kind == "controlled_check"
    assert (
        NativeVerification(cast(Any, None), cast(NativeVM, None), cast(Any, None)).definition(
            compiled
        )
        == check
    )
    with pytest.raises(ValueError, match="protected browser"):
        NativeCheck(
            id="fake",
            obligation="visible",
            kind="browser",
            job=GuestJob(recipe="python_script", target="fake.py"),
            expected_stdout='{"read":"Dashboard"}',
        )
    with pytest.raises(ValueError, match="each DOM"):
        NativeCheck(**(check.model_dump(mode="json") | {"expected_stdout": '{"other":"x"}'}))


def test_browser_receipt_requires_exact_completed_steps_and_protected_observation() -> None:
    check = browser_check()
    report = {
        "observer": "protected_browser",
        "renderer_isolation": True,
        "browser_children_stopped": True,
        "completed_actions": ["login", "read"],
        "values": {"read": "Dashboard"},
    }

    def result(value: object) -> dict[str, object]:
        return {
            "outcome": "exit",
            "code": 0,
            "truncated": False,
            "stdout": base64.b64encode(json.dumps(value).encode()).decode(),
        }

    assert NativeVerification._matches(check, result(report)) is True
    assert (
        NativeVerification._matches(check, result(report | {"values": {"read": "Wrong"}})) is False
    )
    assert (
        NativeVerification._matches(check, result(report | {"completed_actions": ["read"]})) is None
    )
    assert NativeVerification._matches(check, result(report | {"observer": "workload"})) is None


def test_persistence_requires_fresh_independent_read_after_the_exact_restart() -> None:
    original = browser_check()
    assert isinstance(original.job, ServiceJob)
    scenario = original.job.scenario.model_copy(
        update={
            "restart": "datastore",
            "readback_title": "Synthetic item",
        }
    )
    check = NativeCheck(
        id="durable",
        obligation="durable",
        kind="browser_persistence",
        job=ServiceJob(scenario=scenario),
        expected_stdout='{"read":"Dashboard","datastore":"Saved"}',
    )
    obligation = VerificationObligation(
        id="durable",
        origin="owner_requirement",
        property_class="persistence",
        property="Write survives database restart",
        critical=True,
    )
    assert check.compile(obligation).evidence_kind == "independent_probe"
    report = {
        "observer": "protected_browser",
        "renderer_isolation": True,
        "browser_children_stopped": True,
        "completed_actions": ["login", "read"],
        "values": {"read": "Dashboard", "datastore": "Saved"},
    }

    def result(value: object) -> dict[str, object]:
        return {
            "outcome": "exit",
            "code": 0,
            "truncated": False,
            "stdout": base64.b64encode(json.dumps(value).encode()).decode(),
        }

    assert NativeVerification._matches(check, result(report)) is None
    restart = {
        "target": "datastore",
        "old_process": 12,
        "new_process": 20,
        "old_cgroup_empty": True,
        "fresh_client": True,
    }
    assert NativeVerification._matches(check, result(report | {"restart": restart})) is True
    lost = report | {
        "restart": restart,
        "readback_count": 0,
        "values": {"read": "Dashboard", "datastore": None},
    }
    assert NativeVerification._matches(check, result(lost)) is False
    for weakened in (
        restart | {"old_cgroup_empty": False},
        restart | {"fresh_client": False},
        restart | {"target": "application"},
        restart | {"new_process": 12},
    ):
        assert NativeVerification._matches(check, result(report | {"restart": weakened})) is None


def test_semantic_ordinals_require_cardinality_guards() -> None:
    assert BrowserLocator(by="role", role="cell", index=1, count=4).index == 1
    for fields in (
        {"by": "role", "role": "cell"},
        {"by": "role", "role": "cell", "index": 4, "count": 4},
        {"by": "text", "index": 0, "count": 1},
    ):
        with pytest.raises(ValueError):
            BrowserLocator.model_validate(fields)


def test_freezing_completed_actions_does_not_create_an_oracle(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from starlette.requests import Request

    from buildlens.api import build_routes

    original = browser_check()
    result = {
        "job": original.job.model_dump(mode="json"),
        "scope": {"checkpoint": "a" * 64},
        "vm_stopped": True,
        "outcome": "exit",
        "code": 0,
        "truncated": False,
        "stdout": base64.b64encode(
            json.dumps(
                {
                    "observer": "protected_browser",
                    "renderer_isolation": True,
                    "browser_children_stopped": True,
                    "values": {},
                    "completed_actions": ["login", "read"],
                }
            ).encode()
        ).decode(),
    }

    async def captured(*_: object) -> object:
        return result

    monkeypatch.setattr(build_routes, "diagnostic_capture", captured)
    frozen = asyncio.run(
        build_routes.diagnostic_scenario(Request({"type": "http"}), uuid4(), uuid4(), uuid4())
    )
    assert isinstance(frozen, dict) and frozen["oracle"] is None
    assert frozen["oracle_review_required"] is True


def test_localization_keeps_unobserved_http_hops_and_attribution_unresolved() -> None:
    from buildlens.application.runtime_localization import browser_divergences
    from buildlens.domain.runtime_exploration import RuntimePropertyBinding

    original = browser_check()
    assert isinstance(original.job, ServiceJob)
    actions = (
        BrowserAction(id="login", kind="fixture_login"),
        BrowserAction(
            id="submitted",
            kind="fill",
            value="Original",
            locator=BrowserLocator(by="label", name="Title *"),
        ),
        original.job.scenario.actions[-1],
    )
    job = ServiceJob(scenario=BrowserScenario(actions=actions))
    capture = {
        "scope": {"checkpoint": "a" * 64, "environment": "b" * 64},
        "execution": str(uuid4()),
        "vm_stopped": True,
        "outcome": "exit",
        "code": 0,
        "truncated": False,
        "stdout": base64.b64encode(
            json.dumps(
                {
                    "observer": "protected_browser",
                    "renderer_isolation": True,
                    "completed_actions": [a.id for a in actions],
                    "values": {"read": "original"},
                }
            ).encode()
        ).decode(),
    }
    binding = RuntimePropertyBinding(
        name="item.title", input_step="submitted", observed_step="read", source_terms=("title",)
    )
    report = browser_divergences(job, (binding,), capture)
    assert report["status"] == "observed_divergence" and report["attribution"] == "unresolved"
    properties = report["properties"]
    assert isinstance(properties, list) and properties[0]["first_supported"] is False
    assert properties[0]["coverage_gaps"] == [
        "REQUEST_FIELD_NOT_OBSERVED",
        "RESPONSE_FIELD_NOT_OBSERVED",
    ]
    assert (
        browser_divergences(job, (binding,), capture | {"outcome": "cancelled"})["status"]
        == "unresolved"
    )


@pytest.mark.parametrize(
    "action",
    [
        {"id": "escape", "kind": "navigate", "value": "//external.example/"},
        {"id": "script", "kind": "evaluate", "value": "steal()"},
        {"id": "secret", "kind": "fixture_login", "value": "another-password"},
    ],
)
def test_scenario_has_no_arbitrary_navigation_scripts_or_credentials(
    action: dict[str, str],
) -> None:
    with pytest.raises(ValueError):
        BrowserAction.model_validate(action)
