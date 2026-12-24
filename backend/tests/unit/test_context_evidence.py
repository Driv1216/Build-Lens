"""Reranker input, question limits and the evidence a model receives (context.v2)."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from threading import Lock
from uuid import UUID

import pytest

from buildlens.application.ask import prompt_projection
from buildlens.application.context import (
    ContextService,
    ContextSizer,
    RerankerRuntime,
    RerankQueryLimitError,
)
from buildlens.domain.ask import GroundedPrompt
from buildlens.domain.context import ContextResult, RankingPolicy, RerankPassage, RerankResult
from buildlens.domain.processing import Chunk
from buildlens.infrastructure.reranking import supervisor
from buildlens.infrastructure.reranking.supervisor import SupervisedCrossEncoder, local_contract
from tests.unit.test_context import FakeEvidenceStore, FakeReranker, FakeRetrieval, chunk, retrieval

SYMBOL = UUID(int=77)


class RecordingReranker(FakeReranker):
    def __init__(self, scores: dict[UUID, float], *, query_limit: int | None = None) -> None:
        super().__init__(scores)
        self.query_limit = query_limit
        self.passages: list[RerankPassage] = []

    def score(
        self, query: str, candidates: list[RerankPassage], timeout_seconds: float
    ) -> list[RerankResult]:
        self.passages = candidates
        if self.query_limit is not None and len(query.split()) > self.query_limit:
            raise RerankQueryLimitError
        return super().score(query, candidates, timeout_seconds)


def build(
    values: list[Chunk], reranker: FakeReranker, query: str, policy: RankingPolicy
) -> ContextResult:
    service = ContextService(
        FakeRetrieval(retrieval(values)),  # type: ignore[arg-type]
        RerankerRuntime(reranker, Lock()),
        FakeEvidenceStore(values),
        symbol_names=lambda symbols: {item: "Orders.total" for item in symbols if item == SYMBOL},
    )
    return service.build(UUID(int=500), UUID(int=400), query, "lexical", policy)


def test_a_question_beyond_the_reranker_limit_keeps_retrieval_order_and_says_so() -> None:
    values = [chunk(i, f"text {i}", start=i * 100) for i in range(1, 41)]
    reranker = RecordingReranker({item.id: float(item.ordinal) for item in values}, query_limit=128)
    question = "Traceback line " * 200

    result = build(values, reranker, question, "local_cross_encoder")

    assert result.reranker_state == "skipped_query_limit"
    assert result.ranking_policy == "local_cross_encoder"
    assert result.reranker_contract is None
    assert [item.chunk.id for item in result.items] == [item.id for item in values[:8]]
    assert all(item.rerank_score is None and item.rerank_rank is None for item in result.items)
    assert "outside_rerank_depth" not in {item.reason for item in result.decisions}
    assert not RerankerRuntime(reranker, Lock()).lock.locked()

    ranked = build(values, reranker, "short question", "local_cross_encoder")
    assert ranked.reranker_state == "completed"
    assert ranked.items[0].chunk.id == values[31].id


def test_the_reranker_reads_path_and_symbol_before_the_source() -> None:
    named = replace(chunk(1, "return 1"), symbol_id=SYMBOL)
    heading = replace(chunk(2, "Apply it.", start=100), heading_path=("Guide", "Migrations"))
    keyed = replace(chunk(3, "true", start=200), json_path="$.scripts")
    reranker = RecordingReranker({item.id: 1.0 for item in (named, heading, keyed)})
    build([named, heading, keyed], reranker, "question", "local_cross_encoder")
    assert [item.content for item in reranker.passages] == [
        "src/example.py\nOrders.total\nreturn 1",
        "src/example.py\nGuide > Migrations\nApply it.",
        "src/example.py\n$.scripts\ntrue",
    ]
    assert local_contract().input_format == "query-path-symbol-passage.v2"


def test_a_model_receives_places_and_names_but_no_record_identifiers() -> None:
    value = replace(chunk(1, "return 1"), symbol_id=SYMBOL)
    result = build([value], FakeReranker(), "question", "retrieval_order")
    projection = prompt_projection(
        GroundedPrompt("stage10.grounded-prompt.v2", "question", (("E1", result.items[0]),))
    )
    assert projection["evidence"] == [
        {
            "content": "return 1",
            "evidence_id": "E1",
            "kind": "python",
            "lines": "1-1",
            "locator": "src/example.py",
            "symbol": "Orders.total",
        }
    ]
    assert result.items[0].qualified_name == "Orders.total"


def test_the_measured_budget_is_the_payload_a_model_receives() -> None:
    values = [replace(chunk(i, f"x{i}", start=i * 10), symbol_id=SYMBOL) for i in range(1, 4)]
    result = build(values, FakeReranker(), "question", "retrieval_order")
    prompt = GroundedPrompt(
        "v", "question", tuple((f"E{i}", item) for i, item in enumerate(result.items, 1))
    )
    payload = {"evidence": prompt_projection(prompt)["evidence"], "query": "question"}
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    assert result.budget.used == len(encoded.encode())
    assert result.budget.measurement.policy == "canonical-json-evidence.v2"
    assert result.policy.version == "stage9.context.v2"
    metadata = result.budget.used - sum(len(item.chunk.content) for item in result.items)
    assert metadata < 130 * len(result.items) + ContextSizer().measure("question", [])


@pytest.mark.parametrize(
    ("versions", "reason"),
    [
        ({"torch": "not-installed"}, "RERANKER_DEPENDENCIES_MISSING"),
        ({"psutil": "not-installed"}, "RERANKER_DEPENDENCIES_MISSING"),
        ({"torch": "2.9.0"}, "RERANKER_DEPENDENCIES_UNTESTED"),
        ({"transformers": "5.0.0"}, "RERANKER_DEPENDENCIES_UNTESTED"),
        ({}, "RERANKER_MANIFEST_MISSING"),
        ({"torch": "2.8.0+cpu"}, "RERANKER_MANIFEST_MISSING"),
    ],
)
def test_reranker_status_depends_on_tested_versions_not_the_interpreter(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, versions: dict[str, str], reason: str
) -> None:
    installed = {"torch": "2.8.0", "transformers": "4.56.2", "psutil": "7.0.0"} | versions
    monkeypatch.setattr(supervisor, "_version", installed.__getitem__)
    status = SupervisedCrossEncoder(tmp_path).status()
    assert not status.available and status.reason == reason
