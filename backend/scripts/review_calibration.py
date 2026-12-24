"""Offline synthetic correspondence challenge. Run with PYTHONPATH=src from backend.

The edit log defines identity. No generated source is executed and no semantic equivalence
is assumed. A duplicate has no unique answer, so any automatic pairing counts against precision.
Only synthetic thresholds can be rejected here. Qualification requires independent real labels.
"""

from __future__ import annotations

import ast
import copy
import json
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from buildlens.application.reviews_matcher import match
from buildlens.domain.reviews import MATCH_MARGIN, MATCH_THRESHOLD, MATCHER_VERSION, MatcherMode
from buildlens.infrastructure.reviews_parser import ReviewSourceParser


@dataclass(frozen=True)
class Case:
    kind: str
    before: str
    after: tuple[str, ...]
    expected: str | None


def repository_inputs(limit: int = 32) -> list[str]:
    """Bounded, deterministic sample of top-level functions from the application layer."""
    root = Path(__file__).resolve().parents[1] / "src" / "buildlens" / "application"
    result: list[str] = []
    for path in sorted(root.glob("*.py")):
        if path.is_symlink():
            continue
        module = ast.parse(path.read_bytes())
        for fn in module.body:
            if (
                isinstance(fn, ast.FunctionDef)
                and 3 <= len(fn.body) <= 12
                and isinstance(fn.body[-1], ast.Return)
                and fn.body[-1].value is not None
                and not fn.decorator_list
                and len(ast.unparse(fn)) <= 1800
            ):
                result.append(ast.unparse(fn))
                break
        if len(result) == limit:
            break
    return result


def generate(inputs: Sequence[str]) -> list[Case]:
    """One original declaration per case. Hard negatives are separate deletion/addition edits."""
    if len(inputs) < 2:
        raise ValueError("At least two functions are required")
    nodes = [ast.parse(text).body[0] for text in inputs]
    shapes = [Counter(type(node).__name__ for node in ast.walk(fn)) for fn in nodes]
    cases = []
    for i, source in enumerate(inputs):
        original = nodes[i]
        if not isinstance(original, ast.FunctionDef) or len(original.body) < 3:
            raise ValueError("Expected a function with at least three statements")
        renamed = copy.deepcopy(original)
        renamed.name = f"moved_{original.name}"
        cases.append(Case("rename", source, (ast.unparse(renamed),), renamed.name))
        reordered = copy.deepcopy(renamed)
        reordered.body[:2] = reversed(reordered.body[:2])
        cases.append(Case("reorder", source, (ast.unparse(reordered),), renamed.name))
        extracted = copy.deepcopy(renamed)
        last = extracted.body[-1]
        if not isinstance(last, ast.Return) or last.value is None:
            raise ValueError("Expected a final return expression")
        expression = ast.unparse(last.value)
        args = ", ".join(
            sorted(
                {
                    n.id
                    for n in ast.walk(last.value)
                    if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load)
                }
            )
        )
        helper = f"def extracted_value({args}):\n    return {expression}"
        last.value = ast.parse(f"extracted_value({args})", mode="eval").body
        cases.append(
            Case("extract", source, (ast.unparse(extracted) + "\n" + helper,), renamed.name)
        )
        other = max(
            (j for j in range(len(inputs)) if j != i),
            key=lambda j: (shapes[i] & shapes[j]).total() / (shapes[i] | shapes[j]).total(),
        )
        cases.append(Case("neighbour", source, (inputs[other],), None))
        cases.append(Case("duplicates", source, (source, source), None))
    cases.append(
        Case("trivial", "def is_admin(x): return True", ("def has_beta(x): return True",), None)
    )
    sibling = (
        "def get_{}(db, key):\n row=db.get({},key)\n"
        " if row is None: raise Missing(key)\n return row"
    )
    cases.append(
        Case(
            "siblings",
            sibling.format("user", "User"),
            (sibling.format("invoice", "Invoice"),),
            None,
        )
    )
    return cases


def score_cases(cases: Sequence[Case], mode: MatcherMode) -> dict[str, Any]:
    parser = ReviewSourceParser()
    tp = fp = fn = 0
    kinds: Counter[str] = Counter()
    for case in cases:
        before = parser.parse("base", "old.py", case.before.encode(), None)
        head = {
            f"new_{i}.py": parser.parse("head", f"new_{i}.py", text.encode(), None)
            for i, text in enumerate(case.after)
        }
        if (
            any(f.status != "parsed" for f in [before, *head.values()])
            or len(before.declarations) != 1
        ):
            raise ValueError(f"Unusable synthetic input for {case.kind}")
        pairs = match({before.path: before}, head, mode=mode).head_for_base
        predicted = pairs.get(before.declarations[0].key)
        expected = [
            item.key
            for file in head.values()
            for item in file.declarations
            if item.name == case.expected
        ]
        if case.expected and len(expected) != 1:
            raise ValueError("Synthetic pair identity is ambiguous")
        correct = predicted in expected
        tp += int(correct)
        fp += int(predicted is not None and not correct)
        fn += int(bool(expected) and not correct)
        kinds[case.kind] += 1
    precision = tp / (tp + fp) if tp + fp else None
    recall = tp / (tp + fn) if tp + fn else None
    rejected = precision is None or precision < 0.9 or recall is None or recall < 0.8
    return dict(
        source="synthetic",
        matcher=MATCHER_VERSION,
        mode=mode,
        threshold=MATCH_THRESHOLD if mode == "calibrated" else None,
        margin=MATCH_MARGIN if mode == "calibrated" else None,
        cases=len(cases),
        kinds=dict(kinds),
        true_positive=tp,
        false_positive=fp,
        false_negative=fn,
        precision=precision,
        recall=recall,
        decision="rejected" if rejected else "not_rejected",
        qualification="real_world_precision_and_recall_unmeasured",
    )


if __name__ == "__main__":
    cases = generate(repository_inputs())
    print(json.dumps([score_cases(cases, "exact"), score_cases(cases, "calibrated")], indent=2))
