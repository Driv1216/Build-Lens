"""Downstream impact and affected test selection for one review slice (``review-impact.v2``).

``build_graph`` binds every import, call and name read of the analysed files
(``reviews_binding``) and keeps the reverse edges. Reverse dependency traversal is seeded from
changed declarations in *both* versions. Edge direction, scope and producer are preserved, visited
nodes are tracked, and baseline exposure is kept distinct from current reachability. Traversal is
bounded (three hops, 256 nodes and 1,024 edges per slice by default). Each reached unchanged
caller gets a minimal witness path.

What is missing is split in two. The *frontier* lists places that may use a changed contract but
could not be bound; it keeps impact coverage partial. Hop limits are listed with it but do not:
callers further away than three hops are a depth choice, not lost evidence. Calls that are known to
leave the repository are neither.

Test relevance predicts a useful test. It is never execution evidence.
"""

from __future__ import annotations

import re
from collections import deque
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import Literal

from buildlens.application.module_resolution import ImportResolution, ModuleResolver
from buildlens.application.reviews_binding import RECEIVERS, Binder, Binding
from buildlens.domain.reviews import (
    CallSite,
    Declaration,
    FileFacts,
    ImpactSummary,
    ImportFact,
    ReviewLimits,
    WitnessPath,
)

Side = Literal["base", "head"]
_TEST = re.compile(
    r"(^|/)(tests?|__tests__|spec)/|(^|/)test_[^/]+\.py$|_test\.py$|(^|/)conftest\.py$|"
    r"\.(test|spec)\.[cm]?[jt]sx?$"
)


def is_test(path: str) -> bool:
    return bool(_TEST.search(path))


def module_names(path: str) -> set[str]:
    """Dotted module names a Python file can be imported as (every package suffix)."""
    pure = PurePosixPath(path)
    if pure.suffix not in {".py", ".pyi"}:
        return set()
    parts = list(pure.with_suffix("").parts)
    if parts and parts[-1] == "__init__":
        parts = parts[:-1]
    return {".".join(parts[index:]) for index in range(len(parts)) if parts[index:]}


@dataclass(frozen=True, slots=True)
class Reference:
    """One place that reads a name: an import, a call or any other use."""

    path: str
    line: int
    owner: str
    """Node of the enclosing declaration, or of the file."""
    kind: Literal["import", "use"]
    name: str
    """As written; for an import, the imported name or module."""
    binding: Binding
    guarded: bool = False
    within: str | None = None
    fact: ImportFact | None = None


@dataclass
class SideGraph:
    side: Side
    files: Mapping[str, FileFacts]
    producer: str
    declarations: dict[str, Declaration] = field(default_factory=dict)
    callers: dict[str, set[str]] = field(default_factory=dict)
    """Reverse adjacency: used node -> nodes that use it (direction preserved)."""
    edge_kind: dict[tuple[str, str], str] = field(default_factory=dict)
    sites: dict[tuple[str, str], list[CallSite]] = field(default_factory=dict)
    """(receiving function, caller) -> calls. A call of a class is listed under its constructor."""
    assumed: set[tuple[str, str]] = field(default_factory=set)
    """Pairs of ``sites`` whose target rests on an assumption."""
    imports: dict[str, set[str]] = field(default_factory=dict)
    """file path -> resolved file paths it imports."""
    definitions: dict[str, set[str]] = field(default_factory=dict)
    """file path -> files that define the names it uses, re-exports followed."""
    resolutions: dict[str, list[tuple[ImportFact, ImportResolution]]] = field(default_factory=dict)
    references: list[Reference] = field(default_factory=list)
    unresolved: dict[str, set[str]] = field(default_factory=dict)
    """node -> called names whose target is not known."""
    binder: Binder = field(default_factory=lambda: Binder({}))

    @staticmethod
    def file_node(path: str) -> str:
        return "file:" + path

    def owner(self, node: str) -> str | None:
        if node.startswith("file:"):
            return node[5:]
        item = self.declarations.get(node)
        return item.path if item else None

    def _edge(self, used: str, user: str, kind: str) -> None:
        if used == user:
            return
        self.callers.setdefault(used, set()).add(user)
        if kind == "calls" or (used, user) not in self.edge_kind:
            self.edge_kind[(used, user)] = kind


def build_graph(
    side: Side,
    files: Mapping[str, FileFacts],
    producer: str,
    resolver: ModuleResolver | None = None,
    *,
    complete: bool = False,
) -> SideGraph:
    """``resolver`` should be built from the side's whole tree and its configuration files.
    ``complete`` says the tree listing is complete, which an absent module needs."""
    graph = SideGraph(side, files, producer)
    graph.binder = Binder(files, resolver, complete=complete)
    for facts in files.values():
        for item in facts.declarations:
            graph.declarations[item.key] = item
    for path, facts in files.items():
        _bind_imports(graph, path, facts)
        _bind_calls(graph, path, facts)
        _bind_uses(graph, path, facts)
    return graph


def _owner_nodes(facts: FileFacts) -> dict[str, str]:
    nodes: dict[str, str] = {}
    for item in facts.declarations:
        nodes.setdefault(item.qualified_name, item.key)
    return nodes


def _bind_imports(graph: SideGraph, path: str, facts: FileFacts) -> None:
    binder, node = graph.binder, graph.file_node(path)
    owners = _owner_nodes(facts)
    targets = graph.imports.setdefault(path, set())
    defined = graph.definitions.setdefault(path, set())
    for fact in facts.imports:
        names: list[str | None] = [item.name for item in fact.bindings()]
        if fact.star or not names:
            names.append(None)
        for name in names:
            found = binder.target(path, fact, name)
            graph.resolutions.setdefault(path, []).append((fact, found))
            if found.locator is not None and found.locator != path:
                targets.add(found.locator)
                graph._edge(graph.file_node(found.locator), node, "imports")
        for bound in fact.bindings():
            value = binder.imported(path, fact, bound.name, [])
            owner = owners.get(fact.within or "", node)
            graph.references.append(
                Reference(
                    path,
                    fact.line,
                    owner,
                    "import",
                    bound.name or fact.module,
                    value,
                    guarded=fact.condition is not None,
                    within=fact.within,
                    fact=fact,
                )
            )
            if value.locator is not None and value.bound:
                defined.add(value.locator)
            if value.declaration is not None:
                graph._edge(value.declaration.key, owner, "imports")


def _bind_calls(graph: SideGraph, path: str, facts: FileFacts) -> None:
    binder = graph.binder
    owners: list[tuple[str, str | None, tuple[CallSite, ...]]] = [
        (item.key, item.qualified_name, item.calls) for item in facts.declarations if item.calls
    ]
    owners.append((graph.file_node(path), None, facts.module_calls))
    seen: set[tuple[int, int, str]] = set()
    for owner, within, calls in owners:
        for site in calls:
            place = (site.line, site.column, site.name)
            if site.column and place in seen:
                continue
            seen.add(place)
            if site.shadowed:
                parent, _, method = site.name.partition(".")
                found = (
                    binder.inherited(path, within, method)
                    if parent == "super" and method and "." not in method
                    else Binding("local", exact=False)
                )
            else:
                found = binder.resolve(path, site.name, within)
            item = found.declaration
            if item is None:
                if found.status in {"unknown", "local"}:
                    graph.unresolved.setdefault(owner, set()).add(site.name)
                continue
            graph._edge(item.key, owner, "calls")
            if item.kind == "class":
                receiver = binder.constructor(item)
                if isinstance(receiver, Declaration):
                    graph._edge(receiver.key, owner, "calls")
                    item = receiver
            elif found.member and _through_class(site, item):
                continue
            graph.sites.setdefault((item.key, owner), []).append(site)
            if not found.exact:
                graph.assumed.add((item.key, owner))


def _through_class(site: CallSite, item: Declaration) -> bool:
    """``Type.method(value)`` passes the receiver itself, so its arguments are shifted by one."""
    root = site.name.split(".")[0]
    bound = {name.rsplit(".", 1)[-1] for name in item.decorators} & {"classmethod", "staticmethod"}
    return root not in RECEIVERS and root != "super" and not bound


def _bind_uses(graph: SideGraph, path: str, facts: FileFacts) -> None:
    if facts.module_facts is None:
        return
    owners = _owner_nodes(facts)
    for use in facts.module_facts.uses:
        found = graph.binder.resolve(path, use.name, use.within)
        owner = owners.get(use.within or "", graph.file_node(path))
        graph.references.append(
            Reference(path, use.line, owner, "use", use.name, found, use.guarded, use.within)
        )
        if found.declaration is not None:
            graph._edge(found.declaration.key, owner, "references")


# ------------------------------------------------------------------ traversal


@dataclass
class Traversal:
    side: Side
    witnesses: dict[str, list[WitnessPath]] = field(default_factory=dict)
    exposure: set[str] = field(default_factory=set)
    frontier: set[str] = field(default_factory=set)
    """Possible uses of a changed contract that could not be bound."""
    distant: set[str] = field(default_factory=set)
    """Nodes at the hop limit that have further callers."""
    caps: set[str] = field(default_factory=set)
    nodes: int = 0
    edges: int = 0


def possible_callers(graph: SideGraph, contracts: Iterable[Declaration]) -> set[str]:
    """Calls that may reach a changed contract through a value of unknown type. A module-level
    function is reached that way only through its own name."""
    methods = {item.name for item in contracts if item.parent is not None}
    functions = {item.name for item in contracts if item.parent is None}
    found: set[str] = set()
    for owner, names in graph.unresolved.items():
        for name in names:
            head, _, tail = name.rpartition(".")
            receiver = head.split(".")[0] in RECEIVERS
            if (head and tail in methods) or (tail in functions and not receiver and not head):
                where = graph.owner(owner) or ""
                found.add(f"{graph.side}:possible_caller:{tail}:{where}"[:300])
    return found


def traverse(
    graph: SideGraph,
    seeds: Iterable[str],
    unchanged: set[str],
    limits: ReviewLimits,
    contracts: Iterable[str] | None = None,
) -> Traversal:
    """Bounded reverse BFS from each changed declaration. A shortest path is the minimal
    witness; visited nodes are shared so total work stays within the slice caps.

    ``contracts`` are the seeds that were removed or whose signature changed. Only those can break
    a caller, so only those put unbound calls on the frontier. ``None`` treats every seed so."""
    result = Traversal(graph.side)
    visited_total: set[str] = set()
    ordered = sorted(key for key in set(seeds) if key in graph.declarations)
    changed = set(ordered) if contracts is None else set(contracts)
    result.frontier |= possible_callers(
        graph, [graph.declarations[key] for key in changed if key in graph.declarations]
    )
    for seed in ordered:
        parents: dict[str, tuple[str, str] | None] = {seed: None}
        queue: deque[tuple[str, int]] = deque([(seed, 0)])
        while queue:
            node, depth = queue.popleft()
            if node not in visited_total:
                visited_total.add(node)
                result.nodes += 1
                if result.nodes > limits.nodes:
                    result.caps.add("REVIEW_NODE_CAP")
                    break
            callers = sorted(graph.callers.get(node, ()))
            if depth >= limits.hops:
                if callers:
                    result.distant.add(f"{graph.side}:hop_limit:{node[:80]}")
                continue
            for caller in callers:
                result.edges += 1
                if result.edges > limits.edges:
                    result.caps.add("REVIEW_EDGE_CAP")
                    break
                if caller in parents:
                    continue
                parents[caller] = (node, graph.edge_kind.get((node, caller), "calls"))
                queue.append((caller, depth + 1))
                owner = graph.owner(caller)
                caller_unchanged = caller in unchanged or (
                    caller.startswith("file:") and owner is not None and owner in unchanged
                )
                path_nodes = [caller]
                path_edges: list[str] = []
                step = parents[caller]
                while step is not None:
                    path_nodes.append(step[0])
                    path_edges.append(step[1])
                    step = parents[step[0]]
                if caller_unchanged:
                    result.exposure.add(caller)
                bucket = result.witnesses.setdefault(seed, [])
                if len(bucket) < 8:
                    bucket.append(
                        WitnessPath(
                            side=graph.side,
                            changed=seed,
                            nodes=tuple(path_nodes[:4]),
                            edges=tuple(path_edges[:3]),
                            producer=graph.producer,
                            caller_unchanged=caller_unchanged,
                        )
                    )
            if result.caps:
                break
        if result.caps:
            break
    return result


def affected_tests(
    graph: SideGraph, changed_paths: set[str], changed_keys: set[str]
) -> list[dict[str, object]]:
    """Tests that use a changed declaration or a module that changed, re-exports followed, or
    that reach one through at most three calls."""
    selected: dict[str, dict[str, object]] = {}
    indirect: set[str] = set(changed_keys)
    edge = set(changed_keys)
    for _ in range(3):
        edge = {user for key in edge for user in graph.callers.get(key, ())} - indirect
        indirect |= edge
    for path, facts in graph.files.items():
        if not is_test(path):
            continue
        reasons: list[str] = []
        if path in changed_paths:
            reasons.append("test_changed")
        reached = graph.imports.get(path, set()) | graph.definitions.get(path, set())
        if reached & changed_paths:
            reasons.append("imports_changed_module")
        owners = {item.key for item in facts.declarations} | {graph.file_node(path)}
        if any(owners & graph.callers.get(key, set()) for key in changed_keys):
            reasons.append("direct_reference")
        elif owners & indirect:
            reasons.append("indirect_reference")
        if reasons:
            selected[path] = {
                "path": path,
                "reasons": reasons,
                "relevance": "predicted",
                "execution": "not_observed",
                "note": "Relevance predicts a useful test; it is not an observed outcome.",
            }
    return [selected[key] for key in sorted(selected)][:128]


def summarize(
    base: Traversal,
    head: Traversal,
    tests: list[dict[str, object]],
    analyzed_all: bool,
    unread: Iterable[str] = (),
) -> ImpactSummary:
    """``unread`` names evidence of possible callers that no traversal could look at."""
    witnesses = [
        *[item for items in base.witnesses.values() for item in items],
        *[item for items in head.witnesses.values() for item in items],
    ][:256]
    caps = sorted(base.caps | head.caps)
    # Callers in the baseline that the candidate no longer has cannot break, so only the
    # candidate's own unbound calls count.
    gating = sorted(head.frontier | set(unread))
    frontier = [*gating, *sorted(base.distant | head.distant)][:256]
    coverage: Literal["complete", "partial", "none"] = (
        "complete" if analyzed_all and not caps and not gating else "partial"
    )
    return ImpactSummary(
        baseline_exposure=len(base.exposure),
        current_reachability=len(head.exposure),
        witnesses=tuple(witnesses),
        frontier=tuple(frontier),
        affected_tests=tuple(tests),
        coverage=coverage,
        caps_reached=tuple(caps),
    )
