"""Cross-file declaration correspondence for one review (``review-matcher.v2``).

Correspondences belong to the review. They never rewrite the historical symbol catalog or
snapshot identities.

**Stage 1 - exact production baseline.**

1. Unchanged files (same path, fingerprint and mode) pair their declarations as
   ``unchanged``; unique exact file moves (fingerprint and mode unique among removed and
   added paths) pair as ``exact_move``.
2. Same path, same qualified name and a compatible kind pair by stable identity. Several
   declarations of one name (a property and its setter) pair by syntax, then by order when their
   number is unchanged.
3. Exact subtree moves pair by normalized syntax and a unique compatible kind. When the name
   changed as well, the subtree must have at least ``MIN_MOVE_SIZE`` syntax nodes: ``return True``
   is the body of many unrelated functions, so a smaller pair stays ``ambiguous``. A digest seen
   more than once on either side, or also kept by an already matched declaration, is a
   duplicate helper or copy: it never pairs automatically.
4. Members of two paired classes pair by name when their syntax is the same.

**Stage 2 - calibrated edited-move scorer** (``matcher_mode="calibrated"`` only). Candidates
are narrowed by language, compatible role, arity and indexed syntax shingles (at most 20 per
unmatched declaration) and ranked by structure (0.40), signature (0.25), neighborhood (0.25)
and context (0.10). A pair needs a reciprocal unique best match, at least two independent
supporting signals, a score of at least 0.80 and a lead of at least 0.15. It also needs the same
declared name or an identifier overlap of at least ``MIN_IDENTIFIER_OVERLAP``, because structure
alone cannot tell ``get_user`` from ``get_invoice``. Missing signals contribute no support. Scores
are ranking heuristics, never probabilities or proof.

Ambiguous, tied, split, merged and copied declarations are retained as separate removals and
additions with candidate links. Nothing transfers across an uncertain match.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import PurePosixPath

from buildlens.domain.reviews import (
    MATCH_MARGIN,
    MATCH_MIN_SIGNALS,
    MATCH_THRESHOLD,
    MIN_IDENTIFIER_OVERLAP,
    MIN_MOVE_SIZE,
    WEIGHT_CONTEXT,
    WEIGHT_NEIGHBORHOOD,
    WEIGHT_SIGNATURE,
    WEIGHT_STRUCTURE,
    Candidate,
    Declaration,
    DeclarationMatch,
    FileFacts,
    MatcherMode,
    MatchKind,
    SignalScores,
)

_COMPATIBLE: dict[str, str] = {
    "function": "callable",
    "async_function": "callable",
    "method": "callable",
    "async_method": "callable",
    "class": "class",
    "interface": "type",
    "type_alias": "type",
    "enum": "type",
    "field": "value",
    "constant": "value",
}


def kind_family(kind: str) -> str:
    return _COMPATIBLE.get(kind, kind)


def _jaccard(left: Iterable[object], right: Iterable[object]) -> float | None:
    a, b = set(left), set(right)
    if not a or not b:
        return None
    return len(a & b) / len(a | b)


@dataclass
class MatchResult:
    matches: list[DeclarationMatch] = field(default_factory=list)
    head_for_base: dict[str, str] = field(default_factory=dict)
    base_for_head: dict[str, str] = field(default_factory=dict)
    kinds: dict[str, MatchKind] = field(default_factory=dict)
    """Match kind by declaration key (either side)."""
    comparisons: int = 0
    capped: bool = False


class _Builder:
    def __init__(self) -> None:
        self.result = MatchResult()

    def pair(
        self,
        kind: MatchKind,
        stage: str,
        base: Declaration,
        head: Declaration,
        *,
        score: float | None = None,
        lead: float | None = None,
        signals: SignalScores | None = None,
        candidates: Sequence[Candidate] = (),
    ) -> None:
        result = self.result
        result.head_for_base[base.key] = head.key
        result.base_for_head[head.key] = base.key
        result.kinds[base.key] = kind
        result.kinds[head.key] = kind
        result.matches.append(
            DeclarationMatch(
                ordinal=len(result.matches),
                kind=kind,
                stage="exact" if stage == "exact" else "calibrated",
                base=base.key,
                head=head.key,
                confidence="exact" if stage == "exact" else "heuristic",
                score=score,
                lead=lead,
                signals=signals,
                candidates=tuple(candidates)[:20],
            )
        )

    def single(
        self, kind: MatchKind, declaration: Declaration, candidates: Sequence[Candidate] = ()
    ) -> None:
        result = self.result
        result.kinds.setdefault(declaration.key, kind)
        side_base = declaration.side == "base"
        result.matches.append(
            DeclarationMatch(
                ordinal=len(result.matches),
                kind=kind,
                stage="none",
                base=declaration.key if side_base else None,
                head=None if side_base else declaration.key,
                confidence="none",
                candidates=tuple(candidates)[:20],
            )
        )


def _neighborhood(declaration: Declaration, facts: FileFacts | None) -> set[str]:
    names = {call.name.rsplit(".", 1)[-1] for call in declaration.calls}
    if facts is not None:
        names |= {item.module for item in facts.imports if item.module}
    return names


def score(
    base: Declaration, head: Declaration, base_file: FileFacts | None, head_file: FileFacts | None
) -> tuple[float, SignalScores]:
    """Weighted ranking heuristic. Identifiers and literals are deliberately excluded."""
    structure = _jaccard(base.shingles, head.shingles)
    signature: float | None = None
    if base.parameters is not None and head.parameters is not None:
        arity_a, arity_b = base.arity or 0, head.arity or 0
        arity = (
            1.0
            if arity_a == arity_b
            else max(0.0, 1 - abs(arity_a - arity_b) / max(arity_a, arity_b, 1))
        )
        names = _jaccard([p.name for p in base.parameters], [p.name for p in head.parameters])
        kinds = (
            1.0 if [p.kind for p in base.parameters] == [p.kind for p in head.parameters] else 0.5
        )
        parts = [arity, kinds] + ([names] if names is not None else [])
        if base.returns is not None and head.returns is not None:
            parts.append(1.0 if base.returns == head.returns else 0.0)
        signature = sum(parts) / len(parts)
    neighborhood = _jaccard(_neighborhood(base, base_file), _neighborhood(head, head_file))
    context: float | None = None
    if base.parent is not None or head.parent is not None:
        if base.parent and head.parent:
            context = (
                1.0 if base.parent.rsplit(".", 1)[-1] == head.parent.rsplit(".", 1)[-1] else 0.0
            )
        else:
            context = 0.0
    else:
        stem_a, stem_b = PurePosixPath(base.path).stem, PurePosixPath(head.path).stem
        context = 1.0 if stem_a == stem_b else None
    signals = SignalScores(
        structure=structure, signature=signature, neighborhood=neighborhood, context=context
    )
    total = (
        WEIGHT_STRUCTURE * (structure or 0)
        + WEIGHT_SIGNATURE * (signature or 0)
        + WEIGHT_NEIGHBORHOOD * (neighborhood or 0)
        + WEIGHT_CONTEXT * (context or 0)
    )
    return round(min(1.0, total), 6), signals


def _same_entity(base: Declaration, head: Declaration) -> bool:
    if base.name == head.name:
        return True
    if min(base.size, head.size) < MIN_MOVE_SIZE:
        return False
    overlap = _jaccard(base.identifiers, head.identifiers)
    return overlap is not None and overlap >= MIN_IDENTIFIER_OVERLAP


def match(
    base_files: Mapping[str, FileFacts],
    head_files: Mapping[str, FileFacts],
    *,
    mode: MatcherMode,
    renames: Mapping[str, str] | None = None,
    candidate_limit: int = 20,
    comparison_limit: int = 20_000,
) -> MatchResult:
    """Correspondence between the analyzed base and head declarations. ``renames`` maps an
    added path to the removed path it exactly moved from (fingerprint and mode unique)."""
    builder = _Builder()
    renames = dict(renames or {})
    base_by_path = {path: list(facts.declarations) for path, facts in base_files.items()}
    head_by_path = {path: list(facts.declarations) for path, facts in head_files.items()}
    matched: set[str] = set()

    def keyed(items: Sequence[Declaration]) -> dict[tuple[str, str], list[Declaration]]:
        index: dict[tuple[str, str], list[Declaration]] = defaultdict(list)
        for item in items:
            index[(item.qualified_name, kind_family(item.kind))].append(item)
        return index

    # Stage 1a/1b: unchanged files and unique exact file moves.
    for head_path, head_facts in head_files.items():
        base_path = renames.get(head_path, head_path)
        base_facts = base_files.get(base_path)
        if (
            base_facts is None
            or base_facts.fingerprint != head_facts.fingerprint
            or (base_facts.mode != head_facts.mode)
        ):
            continue
        kind: MatchKind = "unchanged" if base_path == head_path else "exact_move"
        left, right = keyed(base_by_path[base_path]), keyed(head_by_path[head_path])
        for name, items in left.items():
            counterpart = right.get(name, [])
            for base_item, head_item in zip(items, counterpart, strict=False):
                builder.pair(kind, "exact", base_item, head_item)
                matched.update((base_item.key, head_item.key))

    # Stage 1c: stable identity (same path, unique qualified name, compatible kind).
    for path, items in base_by_path.items():
        head_items = head_by_path.get(path)
        if not head_items:
            continue
        left = keyed([item for item in items if item.key not in matched])
        right = keyed([item for item in head_items if item.key not in matched])
        for name, candidates in left.items():
            counterpart = list(right.get(name, []))
            if not counterpart:
                continue
            paired: list[tuple[Declaration, Declaration]] = []
            rest: list[Declaration] = []
            for item in candidates:
                same = next((c for c in counterpart if c.syntax_digest == item.syntax_digest), None)
                if same is None:
                    rest.append(item)
                else:
                    counterpart.remove(same)
                    paired.append((item, same))
            if len(rest) == len(counterpart):
                paired += zip(rest, counterpart, strict=True)
            for before, after in paired:
                builder.pair("stable_identity", "exact", before, after)
                matched.update((before.key, after.key))

    # Stage 1d: exact subtree moves (normalized syntax, unique compatible kind).
    all_base = [item for items in base_by_path.values() for item in items]
    all_head = [item for items in head_by_path.values() for item in items]
    base_digests = Counter((item.syntax_digest, kind_family(item.kind)) for item in all_base)
    head_digests = Counter((item.syntax_digest, kind_family(item.kind)) for item in all_head)
    matched_head_digests = {
        (item.syntax_digest, kind_family(item.kind)) for item in all_head if item.key in matched
    }
    unmatched_base = [item for item in all_base if item.key not in matched]
    unmatched_head = [item for item in all_head if item.key not in matched]
    head_by_digest: dict[tuple[str, str], list[Declaration]] = defaultdict(list)
    for item in unmatched_head:
        head_by_digest[(item.syntax_digest, kind_family(item.kind))].append(item)
    copied: set[str] = set()
    links: dict[str, list[Candidate]] = defaultdict(list)
    for item in unmatched_base:
        signature = (item.syntax_digest, kind_family(item.kind))
        heads = head_by_digest.get(signature, [])
        if len(heads) != 1 or base_digests[signature] != 1 or head_digests[signature] != 1:
            continue
        if item.name == heads[0].name or item.size >= MIN_MOVE_SIZE:
            builder.pair("exact_subtree_move", "exact", item, heads[0])
            matched.update((item.key, heads[0].key))
        else:
            for left_item, right_item in ((item, heads[0]), (heads[0], item)):
                builder.result.kinds[left_item.key] = "ambiguous"
                links[left_item.key] = [Candidate(key=right_item.key, score=1.0)]

    # Stage 1e: members of paired classes. Small methods are rarely unique on their own.
    by_parent: dict[tuple[str, str], list[Declaration]] = defaultdict(list)
    for item in all_head:
        if item.parent is not None and item.key not in matched:
            by_parent[(item.path, item.parent)].append(item)
    declared = {item.key: item for item in all_head}
    classes = {
        (item.path, item.qualified_name): declared[builder.result.head_for_base[item.key]]
        for item in all_base
        if item.kind == "class" and item.key in builder.result.head_for_base
    }
    for item in all_base:
        owner = classes.get((item.path, item.parent or ""))
        if owner is None or item.key in matched:
            continue
        same_member = [
            other
            for other in by_parent.get((owner.path, owner.qualified_name), [])
            if other.key not in matched
            and other.name == item.name
            and other.syntax_digest == item.syntax_digest
        ]
        if len(same_member) == 1:
            builder.pair("exact_subtree_move", "exact", item, same_member[0])
            matched.update((item.key, same_member[0].key))
    for item in unmatched_head:
        signature = (item.syntax_digest, kind_family(item.kind))
        if (
            item.key not in matched
            and (
                signature in matched_head_digests
                or head_digests[signature] > 1
                or base_digests[signature] > 1
            )
            and (base_digests[signature] or signature in matched_head_digests)
        ):
            copied.add(item.key)

    unmatched_base = [item for item in all_base if item.key not in matched]
    unmatched_head = [item for item in all_head if item.key not in matched]

    if mode == "calibrated" and unmatched_base and unmatched_head:
        index: dict[int, set[str]] = defaultdict(set)
        pool = {item.key: item for item in unmatched_head}
        for item in unmatched_head:
            for token in item.shingles:
                index[token].add(item.key)
        scores: dict[tuple[str, str], tuple[float, SignalScores]] = {}
        best_for_base: dict[str, list[tuple[float, str]]] = {}
        for base_item in unmatched_base:
            overlap: Counter[str] = Counter()
            for token in base_item.shingles:
                for key in index.get(token, ()):
                    overlap[key] += 1
            narrowed = [
                pool[key]
                for key, _ in overlap.most_common()
                if pool[key].language == base_item.language
                and kind_family(pool[key].kind) == kind_family(base_item.kind)
                and (
                    base_item.arity is None
                    or pool[key].arity is None
                    or abs((base_item.arity or 0) - (pool[key].arity or 0)) <= 1
                )
            ][:candidate_limit]
            ranked: list[tuple[float, str]] = []
            for head_item in narrowed:
                if builder.result.comparisons >= comparison_limit:
                    builder.result.capped = True
                    break
                builder.result.comparisons += 1
                scored = score(
                    base_item,
                    head_item,
                    base_files.get(base_item.path),
                    head_files.get(head_item.path),
                )
                scores[(base_item.key, head_item.key)] = scored
                ranked.append((scored[0], head_item.key))
            ranked.sort(key=lambda entry: (-entry[0], entry[1]))
            best_for_base[base_item.key] = ranked
            links[base_item.key] = [Candidate(key=key, score=value) for value, key in ranked[:20]]
        best_for_head: dict[str, list[tuple[float, str]]] = defaultdict(list)
        for (base_key, head_key), (value, _) in scores.items():
            best_for_head[head_key].append((value, base_key))
        for head_key, ranked in best_for_head.items():
            ranked.sort(key=lambda entry: (-entry[0], entry[1]))
            links[head_key] = [Candidate(key=key, score=value) for value, key in ranked[:20]]
        bases = {item.key: item for item in unmatched_base}
        split: set[str] = set()
        merged: set[str] = set()
        for base_key, ranked in best_for_base.items():
            if not ranked:
                continue
            top_value, head_key = ranked[0]
            reverse = best_for_head.get(head_key, [])
            lead = top_value - (ranked[1][0] if len(ranked) > 1 else 0.0)
            reverse_lead = top_value - (reverse[1][0] if len(reverse) > 1 else 0.0)
            signals = scores[(base_key, head_key)][1]
            if len([value for value, _ in ranked if value >= MATCH_THRESHOLD]) > 1:
                split.add(base_key)
            if len([value for value, _ in reverse if value >= MATCH_THRESHOLD]) > 1:
                merged.add(head_key)
            if (
                reverse
                and reverse[0][1] == base_key
                and top_value >= MATCH_THRESHOLD
                and lead >= MATCH_MARGIN
                and reverse_lead >= MATCH_MARGIN
                and signals.supporting() >= MATCH_MIN_SIGNALS
                and head_key not in copied
                and _same_entity(bases[base_key], pool[head_key])
            ):
                builder.pair(
                    "edited_move",
                    "calibrated",
                    bases[base_key],
                    pool[head_key],
                    score=top_value,
                    lead=round(min(lead, reverse_lead), 6),
                    signals=signals,
                    candidates=links[base_key],
                )
                matched.update((base_key, head_key))
        for item in unmatched_base:
            if item.key in matched:
                continue
            ranked = best_for_base.get(item.key, [])
            if item.key in split:
                builder.result.kinds[item.key] = "split"
            elif ranked and ranked[0][0] >= MATCH_THRESHOLD:
                builder.result.kinds[item.key] = "ambiguous"
        for item in unmatched_head:
            if item.key in matched:
                continue
            if item.key in merged:
                builder.result.kinds[item.key] = "merged"
            elif item.key in copied:
                builder.result.kinds[item.key] = "copied"
            elif links.get(item.key) and links[item.key][0].score >= MATCH_THRESHOLD:
                builder.result.kinds[item.key] = "ambiguous"
    else:
        for item in unmatched_head:
            if item.key in copied:
                builder.result.kinds[item.key] = "copied"

    # Everything still unmatched stays a separate removal or addition with candidate links.
    for item in all_base:
        if item.key not in matched:
            kind = builder.result.kinds.get(item.key, "removed")
            builder.single(
                kind if kind in {"ambiguous", "split"} else "removed", item, links.get(item.key, ())
            )
            builder.result.kinds.setdefault(item.key, "removed")
    for item in all_head:
        if item.key not in matched:
            kind = builder.result.kinds.get(item.key, "added")
            builder.single(
                kind if kind in {"ambiguous", "merged", "copied"} else "added",
                item,
                links.get(item.key, ()),
            )
            builder.result.kinds.setdefault(item.key, "added")
    return builder.result
