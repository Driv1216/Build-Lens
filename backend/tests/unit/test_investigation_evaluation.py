import importlib.util
from pathlib import Path
from typing import Any, cast
from uuid import uuid4

import pytest

from buildlens.domain.investigation import Report, profile
from buildlens.domain.source import digest

spec = importlib.util.spec_from_file_location(
    "investigation_evaluation", Path(__file__).parents[2] / "scripts/investigation_evaluation.py"
)
assert spec and spec.loader
protocol = importlib.util.module_from_spec(spec)
spec.loader.exec_module(protocol)


def registration() -> dict[str, Any]:
    return cast(
        dict[str, Any],
        protocol.register(
            {
                "provider_configuration": {"provider": "fixture", "model": "offline"},
                "corpus_digest": protocol.freeze()["digest"],
                "starting_packets": {case: {"digest": digest(case)} for case in protocol.FIXTURES},
                "tool_contracts": "native.v1",
                "policy": "native-policy.v1",
                "work_limits": profile("standard").work_limits(),
                "model_calls": 3,
                "model_bytes": 98304,
                "source_bytes": 8388608,
                "result_bytes": 524288,
                "ask_reference_cases": list(protocol.FIXTURES)[:4],
                "creator": "runner",
            }
        ),
    )


def test_missing_trials_cannot_pass_even_with_favorable_judgments() -> None:
    registered = registration()
    rows = [
        {
            "case": key,
            "outcome": "correct_scoped_diagnosis"
            if oracle["diagnosable"]
            else "required_abstention",
            "paired_winner": "investigator",
            "investigator_terminal_receipt": "unsealed",
            "react_terminal_receipt": "unsealed",
            "actual_usage_sealed": True,
        }
        for key, oracle in protocol.ORACLES.items()
    ]
    judgments = {
        "registration_digest": registered["digest"],
        "cases": rows,
        "judge": "independent",
        "independent_blind_attestation": True,
    }
    scored = protocol.score(registered, judgments)
    assert scored["verdict"] == "inconclusive" and scored["denominator"] == 8
    rows[0]["critical_unsupported"] = True
    assert protocol.score(registered, judgments)["verdict"] == "failed"
    judgments["cases"] = rows[:-1]
    with pytest.raises(ValueError, match="eight pairs"):
        protocol.score(registered, judgments)


def test_sealing_rejects_two_admissions_for_one_grant() -> None:
    registered = registration()
    usage = {"model_attempts": 2, "provider_bytes": 8}
    report = Report(
        run=uuid4(),
        objective="Inspect the request",
        status="completed",
        stop_reason="budget",
        user_observations=[],
        questions=[],
        hypotheses=[],
        evidence=[],
        surviving_alternatives=[],
        next_check="Observe runtime binding",
        limits=[],
        usage=usage,
        authority={},
    )
    report.integrity_digest = digest(report.model_dump(mode="json", exclude={"integrity_digest"}))
    attempt = {
        "case": "behavior",
        "arm": "investigator",
        "registration_digest": registered["digest"],
        "terminal_receipt": report.model_dump(mode="json"),
        "usage": usage,
        "tool_receipts": [],
        "events": [
            {
                "command": "send_admission",
                "request_bytes": 4,
                "approval_consumed": "one",
                "attempt_admitted": str(uuid4()),
            }
            for _ in range(2)
        ],
        "starting_packet_digest": digest("behavior"),
        "configuration_digest": digest(registered["binding"]["provider_configuration"]),
    }
    with pytest.raises(ValueError, match="single-use"):
        protocol.seal_attempt(registered, attempt)
