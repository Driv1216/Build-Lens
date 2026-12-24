"""Nothing holding a recognizable credential leaves, even when an older policy admitted it."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Mapping
from typing import Any
from uuid import UUID, uuid4

import pytest

from buildlens.application.ask import AskInputError, AskSensitiveContentError, AskService
from buildlens.application.external_disclosure import outbound_disclosure
from buildlens.application.outbound_gate import (
    CanonicalOutbound,
    OutboundGate,
    OutboundRefusedError,
    ProviderCallError,
    SensitiveOutboundError,
)
from buildlens.core.config import Settings
from buildlens.domain.ask import AskRequest
from buildlens.domain.external import ExternalError
from buildlens.infrastructure import langsmith_delivery
from tests.unit.test_ask import FakeProvider
from tests.unit.test_context import FakeReranker, chunk, service
from tests.unit.test_secret_scan import BASE62, pem, pick

TOKEN = "sk-" + "ant-api03-" + pick(BASE62, 90)


@pytest.mark.parametrize(
    "secret", [TOKEN, "def f():\n" + TOKEN + "\n", pem(), "API_TOKEN = '" + pick(BASE62, 40) + "'"]
)
def test_the_gate_refuses_and_consumes_a_ticket_for_sensitive_bytes(secret: str) -> None:
    # Evidence reaches an adapter as JSON inside a message, so line breaks are already escaped.
    body = {"input": [{"role": "user", "content": json.dumps({"evidence": [{"content": secret}]})}]}
    canonical = CanonicalOutbound("fake", "model", body, {})
    gate = OutboundGate(uuid4(), uuid4())
    ticket = gate.mint(uuid4(), canonical.digest)
    with pytest.raises(SensitiveOutboundError) as failure:
        ticket.redeem(canonical)
    error: ProviderCallError = failure.value
    assert error.code == "context_rejected"
    assert error.diagnostics == ("NOT_SENT_SENSITIVE_CONTENT",)
    assert secret[-20:] not in str(error) and error.__cause__ is None
    assert gate.redeemed == 0
    with pytest.raises(OutboundRefusedError):
        ticket.redeem(canonical)


def _ask(contents: list[str], question: str = "What is shown?") -> FakeProvider:
    provider = FakeProvider()
    context = service(
        [chunk(i, v, start=i * 500) for i, v in enumerate(contents, 1)], FakeReranker()
    )
    request = AskRequest(UUID(int=500), UUID(int=400), question, "lexical", "retrieval_order")
    try:
        asyncio.run(AskService(context, provider, enabled=True).ask(request))
    except (AskInputError, AskSensitiveContentError) as error:
        assert TOKEN not in repr(error)
        assert error.code in {"ASK_INPUT_INVALID", "ASK_SENSITIVE_CONTENT"}
        provider.text = error.code
    return provider


def test_ask_never_counts_or_generates_with_sensitive_evidence_or_question() -> None:
    provider = _ask(["harmless", f"client = Client('{TOKEN}')"])
    assert provider.text == "ASK_SENSITIVE_CONTENT"
    assert all(not prompt.evidence for prompt in provider.counts) and not provider.generations
    provider = _ask(["harmless"], f"Why is {TOKEN} rejected?")
    assert provider.text == "ASK_INPUT_INVALID"
    assert not provider.counts and not provider.generations
    assert len(_ask(["harmless"]).generations) == 1


def test_langsmith_delivery_screens_an_already_approved_body(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def connect(*_: object, **__: object) -> None:
        raise AssertionError("no connection may be opened")

    monkeypatch.setattr(langsmith_delivery, "HTTPSConnection", connect)
    settings = Settings(
        _env_file=None,
        database_url="postgresql+psycopg://test@127.0.0.1:1/test",
        langsmith_export_enabled=True,
        langsmith_workspace=str(UUID(int=1)),
        langsmith_project="p",
        langsmith_api_key="k",
    )
    body: Mapping[str, Any] = {"id": str(UUID(int=2)), "name": TOKEN}
    job = {
        "call": {"path": "/runs", "body": body},
        "target": langsmith_delivery.destination(settings),
    }
    outcome = langsmith_delivery.exchange(settings, job, "send")
    assert outcome == {"result": "rejected", "reason": "SENSITIVE_CONTENT_NOT_SENT"}


def test_external_actions_refuse_sensitive_fields_before_any_approval() -> None:
    def resolve(*_: object) -> Any:
        raise AssertionError("lineage must not be consulted for refused content")

    with pytest.raises(ExternalError) as failure:
        outbound_disclosure(resolve, uuid4(), {"body": f"See {TOKEN}"}, ())
    assert failure.value.code == "EXTERNAL_CONTENT_SENSITIVE"
    assert TOKEN not in repr(failure.value)
