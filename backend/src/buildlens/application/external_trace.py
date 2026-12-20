"""Allowlisted metadata spans for Stage 35. Private prefixes are excluded from HTTP capture;
only these explicit projections reach the native trace store (never LangSmith).

Attributes are opaque correlation digests, producer versions, timing, counters, policy codes,
coverage labels and attempt states. URLs, tokens, source, tool output, prompts, package text and
private identifiers never appear. Trace loss never changes an authority decision.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from typing import Final
from uuid import UUID

from buildlens.application.tracing import Sink, _active, separate_episode
from buildlens.domain.external import EXTERNAL_VERSION, digest

OPERATIONS: Final[frozenset[str]] = frozenset(
    {
        "external.discover",
        "external.preview",
        "external.admit",
        "external.dispatch",
        "external.reconcile",
        "external.revoke",
        "external.oauth",
    }
)
_CODE = re.compile(r"^[A-Z0-9_]{1,80}$")
_LABEL = re.compile(r"^[a-z][a-z0-9_]{0,40}$")
_COUNTERS: Final[frozenset[str]] = frozenset(
    {"pages", "entries", "quarantined", "bytes", "sends", "refused", "candidates", "retries"}
)
_LABELS: Final[frozenset[str]] = frozenset({"state", "coverage", "provider", "effect", "outcome"})


def correlation(*identities: UUID | None) -> str:
    """An opaque correlation identifier that does not reveal private record IDs."""
    return digest([str(item) for item in identities], domain="external-correlation.v1")[:32]


def projection(attributes: dict[str, object]) -> dict[str, object]:
    """Drop everything outside the allowlist."""
    kept: dict[str, object] = {"producer": EXTERNAL_VERSION}
    for key, value in attributes.items():
        if key == "correlation" and isinstance(value, str) and re.fullmatch(r"[0-9a-f]{32}", value):
            kept[key] = value
        elif key == "code" and isinstance(value, str) and _CODE.fullmatch(value):
            kept[key] = value
        elif key in _COUNTERS and type(value) is int and 0 <= value < 2**53:
            kept[key] = value
        elif key in _LABELS and isinstance(value, str) and _LABEL.fullmatch(value):
            kept[key] = value
        elif key == "elapsed_ms" and type(value) is int and 0 <= value < 2**31:
            kept[key] = value
    return kept


class ExternalTrace:
    def __init__(self, sink: Sink | None) -> None:
        self._sink = sink

    @contextmanager
    def operation(self, project: UUID, name: str) -> Iterator[None]:
        if name not in OPERATIONS:
            raise ValueError("Unregistered external trace operation")
        with separate_episode(self._sink, project, name):
            yield

    def record(self, **attributes: object) -> None:
        with suppress(Exception):
            current = _active.get()
            if current is None or current[1] is None:
                return
            current[0].record(current[1], "external", projection(attributes))
