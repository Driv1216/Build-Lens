"""Helpers shared by the review-local Python and TypeScript/JavaScript producers."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Iterable, Sequence
from typing import Literal

from buildlens.domain.reviews import review_digest

Side = Literal["base", "head"]
Topic = Literal["authorization", "validation", "path"]
Atom = frozenset[str]

MAX_DECLARATIONS = 2048
MAX_CALLS = 1024
MAX_MODULE_CALLS = 512
MAX_USES = 4096
MAX_BOUND = 2048
MAX_STRINGS = 512
_SHINGLE = 4
_SHINGLES = 128
_TEXT = 100
_ATOMS = 16

DROP_SQL = re.compile(r"\b(DROP\s+(TABLE|COLUMN)|TRUNCATE)\b", re.IGNORECASE)
DOTTED = re.compile(r"^[A-Za-z_]\w*(?:[.:][A-Za-z_]\w*)+$")
_WORD = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|\d+")

# One word is enough to recognise a check. The lists stay short on purpose: a wider list turns
# ordinary early returns into security findings.
_AUTHORIZATION = frozenset(
    "admin auth authenticated authentication authorization authorize authorized credential "
    "credentials csrf denied forbidden login logged owner permission permissions permitted "
    "principal privileged role roles unauthenticated unauthorized 401 403".split()
)
_VALIDATION = frozenset(
    "allowlist allowed blocklist denylist invalid sanitize sanitized untrusted valid validate "
    "validated validation validator verified verify whitelist".split()
)
_PATH = frozenset("commonpath islink realpath relative_to symlink traversal".split())


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _token(value: str) -> int:
    return int.from_bytes(hashlib.blake2b(value.encode(), digest_size=6).digest(), "big")


def shingles(types: Sequence[str]) -> tuple[int, ...]:
    """Bottom-k sketch of node-type k-grams: identifier-free structural similarity."""
    if len(types) < _SHINGLE:
        grams = {"/".join(types)} if types else set()
    else:
        grams = {"/".join(types[i : i + _SHINGLE]) for i in range(len(types) - _SHINGLE + 1)}
    return tuple(sorted({_token(item) for item in grams})[:_SHINGLES])


def bounded(values: Sequence[str], limit: int = 256) -> tuple[str, ...]:
    return tuple(item[:_TEXT] for item in values[:limit])


def topic_of(texts: Iterable[str]) -> Topic | None:
    """What a check is about, from the names and codes in it; ``None`` for ordinary control flow."""
    words: set[str] = set()
    for text in texts:
        words.update(item.lower() for item in _WORD.findall(text))
        if "relative_to" in text or ".." in text:
            words.add("traversal")
    if words & _AUTHORIZATION:
        return "authorization"
    if words & _PATH:
        return "path"
    return "validation" if words & _VALIDATION else None


def atom(text: str, positive: bool) -> str:
    return review_digest([text, positive], domain="review-guard.v2")


def any_of(groups: Iterable[list[Atom]]) -> list[Atom]:
    return [item for group in groups for item in group][:_ATOMS]


def all_of(groups: Iterable[list[Atom]]) -> list[Atom]:
    """Conjunction of alternatives, distributed; the bound keeps the product small."""
    result: list[Atom] = [frozenset()]
    for group in groups:
        result = [left | right for left in result for right in group][:_ATOMS]
    return result


def recorded(atoms: Iterable[Atom]) -> tuple[tuple[str, ...], ...]:
    return tuple(sorted({tuple(sorted(item)) for item in atoms if item}))[:32]
