"""The offline retrieval experiment on a three-chunk corpus with known answers."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import Engine

from scripts import retrieval_ablation as ablation

pytestmark = pytest.mark.integration

STORE = "class Store:\n    def load(self, key):\n        return self.rows[key]\n"
FILES = {
    "store.py": STORE,
    "guide.md": "# Payments\n\nInvoices are charged once a month.\n",
    "notes.md": "# Release\n\nTag the commit and publish it.\n",
}
QUESTIONS = {
    "identifier-01": ("identifier", "Which method loads rows from the store by key?", "store.py"),
    "semantic-01": ("semantic", "When are invoices charged?", "guide.md"),
}


def _files(tmp_path: Path) -> tuple[Path, Path]:
    def selector(locator: str) -> dict[str, Any]:
        return {"stable_key": locator.ljust(64, "0"), "locator": locator}

    index: dict[str, Any] = {
        locator: {
            "text": content,
            # Orthogonal to every query but the first file, so dense ranking is wrong on purpose.
            "vector": [1.0 if position == offset else 0.0 for position in range(384)],
            "metadata": {
                **selector(locator),
                "start_offset": 0,
                "end_offset": len(content),
                "kind": "source",
                "language": "Python" if locator.endswith(".py") else "Markdown",
                "heading_path": [],
                "json_path": None,
                "unit_anchor": "unit",
                "part_index": 0,
                "ordinal": 0,
            },
        }
        for offset, (locator, content) in enumerate(FILES.items())
    }
    cases = [
        {
            "id": name,
            "category": category,
            "question": question,
            "answerable": True,
            "judgments": [
                {"relevant": locator == answer, "selector": selector(locator)} for locator in FILES
            ],
            "targets": [
                {
                    "id": "e1",
                    "locator": answer,
                    "start_offset": 0,
                    "end_offset": len(FILES[answer]),
                }
            ],
            "requirements": [{"alternatives": [["e1"]]}],
        }
        for name, (category, question, answer) in QUESTIONS.items()
    ]
    index_path, dataset_path = tmp_path / "index.json", tmp_path / "dataset.json"
    index_path.write_text(json.dumps(index))
    dataset_path.write_text(json.dumps({"cases": cases}))
    return index_path, dataset_path


def test_experiment_scores_both_policies_and_stops_on_a_wrong_baseline(
    pg_engine: Engine, tmp_path: Path
) -> None:
    index, dataset = _files(tmp_path)
    chunks, cases = ablation.load_chunks(index), ablation.load_cases(dataset)
    assert {chunk.symbol for chunk in chunks} == {"Store", None}
    release = [0.0, 0.0, 1.0] + [0.0] * 381
    vectors = {case.question: release for case in cases}

    result = ablation.evaluate(
        pg_engine, chunks, cases, vectors, published=None, latency_chunks=len(chunks)
    )
    assert result["means_percent"]["v1 hybrid"]["R@1"] == 0
    assert result["means_percent"]["v2 lexical"]["R@1"] == 100
    assert result["means_percent"]["v2 lexical"]["Cov@5"] == 100
    assert result["identifier_cases_regressed"] == []
    # Two saturated cases and a tiny timing corpus can never satisfy the adoption rule.
    assert result["adopt_v2"] is False

    with pytest.raises(SystemExit, match="published baseline"):
        ablation.evaluate(pg_engine, chunks, cases, vectors)


def test_paired_interval_is_reproducible_and_centred_on_the_mean() -> None:
    differences = [0.0, 0.5, 1.0, 0.25]
    interval = ablation.paired_interval(differences)
    assert interval == ablation.paired_interval(differences)
    assert interval["mean"] == pytest.approx(43.75)
    assert interval["low"] <= interval["mean"] <= interval["high"]
    assert (interval["better"], interval["worse"]) == (3, 0)
