"""``declaration-continuity.v2``: which stable identity a declaration keeps between two analyses.

An identity names a declaration slot: its parent's identity, kind and qualified name inside one
artifact. (The qualified name matters where a scope is written but not linked, as in two Go methods
of the same name on different receivers.) It is continued only on evidence, in this order:

1. the artifact's bytes did not change, so every declaration keeps its identity by position;
2. the slot is unique on both sides (``continued_unique_slot``);
3. the slot is shared by several declarations, for example a property and its setter or overloads,
   and exactly one on each side has the same content (``continued_unchanged_declaration``).

Anything else gets a new identity. Similar names, moved files and edited ambiguous declarations are
never guessed. The rules are independent of the interpreter's patch version and of the contract
that decides whether parsed rows may be reused.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from uuid import UUID, uuid4

from buildlens.domain.structural import Symbol

UNIQUE_SLOT = "continued_unique_slot"
UNCHANGED_SOURCE = "continued_unchanged_source"
UNCHANGED_DECLARATION = "continued_unchanged_declaration"
NEW_OR_AMBIGUOUS = "new_or_ambiguous_slot"

_Slot = tuple[UUID | None, str, str]


@dataclass(frozen=True, slots=True)
class BaselineSymbol:
    id: UUID
    parent_id: UUID | None
    ordinal: int
    kind: str
    name: str
    qualified_name: str
    stable_identity_id: UUID | None
    state_fingerprint: str | None


@dataclass(frozen=True, slots=True)
class Baseline:
    """Verified declarations of the same artifact identity, observed by an earlier run."""

    artifact_analysis_id: UUID
    input_fingerprint: str | None
    symbols: tuple[BaselineSymbol, ...]


@dataclass(frozen=True, slots=True)
class Assignment:
    identity_id: UUID
    parent_identity_id: UUID | None
    reason: str
    created: bool


def assign_identities(
    symbols: Sequence[Symbol],
    baseline: Baseline | None,
    input_fingerprint: str | None,
) -> dict[UUID, Assignment]:
    """Assign one identity per symbol. ``symbols`` must list parents before their children."""
    siblings: dict[_Slot, list[Symbol]] = defaultdict(list)
    for symbol in symbols:
        siblings[(symbol.parent_id, symbol.kind, symbol.qualified_name)].append(symbol)
    previous = _by_position(symbols, baseline, input_fingerprint)
    earlier = _by_slot(baseline.symbols if baseline else ())
    assigned: dict[UUID, Assignment] = {}
    for symbol in symbols:
        owner = assigned.get(symbol.parent_id) if symbol.parent_id else None
        parent = owner.identity_id if owner else None
        group = siblings[(symbol.parent_id, symbol.kind, symbol.qualified_name)]
        candidates = earlier.get((parent, symbol.kind, symbol.qualified_name), [])
        unique = len(candidates) == 1 and len(group) == 1
        identity: UUID | None
        if symbol.stable_identity_id is not None:
            # Reused rows already carry their identity and are their own baseline.
            identity = symbol.stable_identity_id
            reason = UNIQUE_SLOT if len(group) == 1 else NEW_OR_AMBIGUOUS
        elif unique and candidates[0].stable_identity_id is not None:
            identity, reason = candidates[0].stable_identity_id, UNIQUE_SLOT
        elif symbol.id in previous:
            identity, reason = previous[symbol.id], UNCHANGED_SOURCE
        else:
            identity, reason = _same_content(symbol, group, candidates), UNCHANGED_DECLARATION
        if identity is None:
            assigned[symbol.id] = Assignment(uuid4(), parent, NEW_OR_AMBIGUOUS, True)
        else:
            assigned[symbol.id] = Assignment(identity, parent, reason, False)
    return assigned


def _by_slot(symbols: Iterable[BaselineSymbol]) -> dict[_Slot, list[BaselineSymbol]]:
    values = tuple(symbols)
    identity = {item.id: item.stable_identity_id for item in values}
    slots: dict[_Slot, list[BaselineSymbol]] = defaultdict(list)
    for item in values:
        parent = identity.get(item.parent_id) if item.parent_id else None
        slots[(parent, item.kind, item.qualified_name)].append(item)
    return slots


def _by_position(
    symbols: Sequence[Symbol], baseline: Baseline | None, input_fingerprint: str | None
) -> dict[UUID, UUID]:
    if (
        baseline is None
        or input_fingerprint is None
        or baseline.input_fingerprint != input_fingerprint
        or len(baseline.symbols) != len(symbols)
    ):
        return {}
    pairs = list(
        zip(
            sorted(symbols, key=lambda item: item.ordinal),
            sorted(baseline.symbols, key=lambda item: item.ordinal),
            strict=True,
        )
    )
    if any(
        (new.kind, new.qualified_name) != (old.kind, old.qualified_name)
        or old.stable_identity_id is None
        for new, old in pairs
    ):
        return {}
    return {new.id: old.stable_identity_id for new, old in pairs if old.stable_identity_id}


def _same_content(
    symbol: Symbol, group: Sequence[Symbol], candidates: Sequence[BaselineSymbol]
) -> UUID | None:
    state = symbol.state_fingerprint
    if state is None or sum(item.state_fingerprint == state for item in group) != 1:
        return None
    matches = [item for item in candidates if item.state_fingerprint == state]
    return matches[0].stable_identity_id if len(matches) == 1 else None
