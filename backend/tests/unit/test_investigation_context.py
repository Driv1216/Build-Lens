"""A long investigation keeps reasoning over reduced evidence and says that it did."""

import json
from typing import Any
from uuid import uuid4

import pytest

from buildlens.application.investigations import CONTEXT_EXCEEDED, Investigator
from buildlens.application.outbound_gate import CanonicalOutbound
from buildlens.application.tools import ToolError
from buildlens.domain.investigation import Checkpoint, EvidenceReference, Intent, profile
from buildlens.domain.source import digest


class Generator:
    def render(
        self, instructions: str, data: str, schema: dict[str, Any], maximum: int
    ) -> CanonicalOutbound:
        return CanonicalOutbound("local", "scripted", {"data": data}, {})


def checkpoint(items: int, size: int, question: str = "Why does it fail?") -> Checkpoint:
    snapshot = uuid4()
    evidence = []
    for index in range(items):
        captured = {"text": f"{index}:" + "x" * size}
        evidence.append(
            EvidenceReference.model_construct(
                id=f"e{index}",
                receipt=uuid4(),
                receipt_digest="d" * 64,
                snapshot=snapshot,
                handle=None,
                arguments={},
                tool="source_context",
                disclosure={
                    "classification": "approval_required",
                    "dependencies": [],
                    "content_digest": "d" * 64,
                },
                captured=captured,
                captured_digest=digest(captured),
                limits=[],
            )
        )
    state = Checkpoint(
        id=uuid4(),
        project=uuid4(),
        intent=Intent(
            question=question,
            snapshot_id=snapshot,
            controller="react",
            model_opt_in=True,
            profile="standard",
        ),
        effective_profile=profile("standard"),
        input_digest="d",
        authorities={},
    )
    state.evidence = evidence
    state.react_turns = [
        {"tool": "source_context", "evidence": [item.id for item in evidence[: index + 1]]}
        for index in range(items)
    ]
    return state


def packet(canonical: CanonicalOutbound) -> dict[str, Any]:
    return dict(json.loads(canonical.body["data"]))


def test_oldest_payloads_are_omitted_and_the_same_state_renders_the_same_bytes() -> None:
    service = Investigator(None, None, lambda _: {})  # type: ignore[arg-type]
    state, nonce = checkpoint(10, 6000), uuid4()
    canonical, reduced = service._render(state, Generator(), nonce)  # type: ignore[arg-type]
    assert reduced and canonical.size <= state.effective_profile.request_bytes
    sent = packet(canonical)
    omitted = [item["captured"] is None for item in sent["evidence"]]
    assert omitted == sorted(omitted, reverse=True) and True in omitted and False in omitted
    assert all(item["captured_digest"] and item["receipt"] for item in sent["evidence"])
    assert "CONTEXT_LIMITED" in sent["limits"]
    assert [turn["evidence"] for turn in sent["transcript"]] == [[f"e{i}"] for i in range(10)]
    # The preview records the limit in state. The approval must still render the same bytes.
    state.limits.append("CONTEXT_LIMITED")
    assert service._canonical(state, Generator(), nonce).digest == canonical.digest  # type: ignore[arg-type]
    assert all(item.captured is not None for item in state.evidence)


def test_a_fitting_request_is_untouched_and_an_impossible_one_is_refused() -> None:
    service = Investigator(None, None, lambda _: {})  # type: ignore[arg-type]
    small, reduced = service._render(checkpoint(2, 100), Generator(), uuid4())  # type: ignore[arg-type]
    assert not reduced and "CONTEXT_LIMITED" not in packet(small)["limits"]
    state = checkpoint(1, 10)
    state.react_turns = [{"tool": "t", "arguments": {"q": "y" * 40000}, "evidence": []}]
    with pytest.raises(ToolError, match=CONTEXT_EXCEEDED):
        service._render(state, Generator(), uuid4())  # type: ignore[arg-type]
