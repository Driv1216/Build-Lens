import base64

import pytest

from buildlens.domain.build_execution import GuestJob, GuestProbe
from buildlens.domain.build_verification import VerificationObligation
from buildlens.infrastructure.build_native_verification import (
    ExpectedResponse,
    NativeCheck,
    NativeVerification,
)


def test_native_oracles_reject_report_promotion_and_require_restart_observation() -> None:
    security = VerificationObligation(
        id="auth",
        origin="plan",
        property_class="security",
        property="Reject unauthenticated request",
        critical=True,
    )
    report = NativeCheck(
        id="report",
        obligation="auth",
        kind="exit",
        job=GuestJob(recipe="python_script", target="tests.py"),
    )
    with pytest.raises(ValueError, match="Interface cannot establish"):
        report.compile(security)
    behavioral = security.model_copy(update={"property_class": "behavior"})
    with pytest.raises(ValueError, match="candidate test reports"):
        report.model_copy(update={"kind": "stdout"}).compile(behavioral)
    static = security.model_copy(update={"property_class": "static"})
    with pytest.raises(ValueError, match="protected parser"):
        report.model_copy(update={"kind": "static"}).compile(static)
    persistence = NativeCheck(
        id="persist",
        obligation="persist",
        kind="persistence",
        job=GuestJob(
            recipe="python_script",
            target="server.py",
            probes=(GuestProbe(port=8087, path="/"),) * 2,
            restart_between_probes=True,
        ),
        expected_responses=(ExpectedResponse(status=200, body="stored"),) * 2,
    )
    observation = {
        "outcome": "exit",
        "code": 0,
        "truncated": False,
        "probes": [{"status": 200, "body": base64.b64encode(b"stored").decode()}] * 2,
    }
    assert NativeVerification._matches(persistence, observation) is None
    observation.update(restart_confirmed=True, restarts_observed=1)
    assert NativeVerification._matches(persistence, observation) is True
    observation["probes"][1]["body"] = base64.b64encode(b"lost").decode()  # type: ignore[index]
    assert NativeVerification._matches(persistence, observation) is False


def test_comparison_defaults_are_paired_and_legacy_check_parameters_reopen_unchanged() -> None:
    from typing import Any, cast

    obligation = VerificationObligation(
        id="run", origin="plan", property_class="toolchain", property="Executes"
    )
    definition = NativeCheck(
        id="run",
        obligation="run",
        kind="exit",
        job=GuestJob(recipe="python_script", target="main.py"),
    )
    assert definition.repeats == 2 and definition.comparison_order == "paired.v1"
    legacy = definition.model_copy(update={"repeats": 1, "comparison_order": "grouped.v1"}).compile(
        obligation
    )
    assert "comparison_order" not in legacy.parameters
    verifier = NativeVerification(cast(Any, None), cast(Any, None), cast(Any, None))
    assert verifier.definition(legacy).compile(obligation) == legacy
