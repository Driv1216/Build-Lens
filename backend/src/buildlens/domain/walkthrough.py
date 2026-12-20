"""Bounded line comparisons for checkpoint walkthroughs. No parsing or execution."""

from difflib import SequenceMatcher
from typing import Any

PROMPTS = {
    "iteration": "Which input controls the iteration count? Trace zero, one and many elements.",
    "branch": "Which inputs take each branch? Check the boundary case on both sides.",
    "return": "Compare the returned value and its callers for the same input.",
    "exception": "Which error reaches the caller? Check whether cleanup still runs.",
    "dependency": "Which module supplies this name? Check the imported contract and its callers.",
    "declaration": "Compare the interface, defaults and downstream callers.",
    "change": "What observable behavior would distinguish these two versions?",
}


def walkthrough(before: str, after: str) -> list[dict[str, Any]]:
    original = before.splitlines()
    revised = after.splitlines()
    if max(len(original), len(revised)) > 2000:
        return []
    result = []
    for operation, a, b, c, d in SequenceMatcher(None, original, revised).get_opcodes():
        if operation == "equal":
            continue
        signals = set()
        for line in original[a:b] + revised[c:d]:
            keyword = line.strip().split(" ", 1)[0].rstrip(":")
            for name, words in (
                ("iteration", {"for", "while"}),
                ("branch", {"if", "elif", "else", "switch", "case"}),
                ("return", {"return", "yield"}),
                ("exception", {"raise", "except", "throw", "catch", "finally"}),
                ("dependency", {"import", "from", "require"}),
                ("declaration", {"def", "function", "class", "interface", "async", "export"}),
            ):
                if keyword in words:
                    signals.add(name)
        result.append(
            dict(
                operation=operation,
                before=[a + 1, b] if b > a else None,
                after=[c + 1, d] if d > c else None,
                questions=[PROMPTS[s] for s in sorted(signals or {"change"})],
            )
        )
        if len(result) == 32:
            break
    return result
