"""Downstream impact and affected test selection for one review slice (Stage 37, section 3).

Reverse dependency traversal is seeded from changed declarations in *both* versions. Edge
direction, scope and producer are preserved, visited nodes are tracked, and baseline exposure
is kept distinct from current reachability. Traversal is bounded (three hops, 256 nodes and
1,024 edges per slice by default). Each reached unchanged caller gets a minimal witness path;
references that do not resolve uniquely stay in the unresolved frontier, never guessed.

Test relevance predicts a useful test. It is never execution evidence.
"""

from __future__ import annotations

import re
from collections import deque
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import Literal

from buildlens.domain.reviews import (
    CallSite,
    Declaration,
    FileFacts,
    ImpactSummary,
    ReviewLimits,
    WitnessPath,
)

Side = Literal["base", "head"]
_TEST = re.compile(
    r"(^|/)(tests?|__tests__|spec)/|(^|/)test_[^/]+\.py$|_test\.py$|\.(test|spec)\.[jt]sx?$"
)
_SCRIPT_SUFFIXES = (".ts", ".tsx", ".js", ".jsx", "/index.ts", "/index.tsx", "/index.js")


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


@dataclass
class SideGraph:
    side: Side
    files: Mapping[str, FileFacts]
    producer: str
    declarations: dict[str, Declaration] = field(default_factory=dict)
    callers: dict[str, set[str]] = field(default_factory=dict)
    """Reverse adjacency: callee node -> caller nodes (direction preserved)."""
    edge_kind: dict[tuple[str, str], str] = field(default_factory=dict)
    sites: dict[tuple[str, str], list[CallSite]] = field(default_factory=dict)
    imports: dict[str, set[str]] = field(default_factory=dict)
    """file path -> resolved file paths it imports."""
    unresolved: dict[str, set[str]] = field(default_factory=dict)
    """node -> names that did not resolve uniquely."""

    @staticmethod
    def file_node(path: str) -> str:
        return "file:" + path

    def owner(self, node: str) -> str | None:
        if node.startswith("file:"):
            return node[5:]
        item = self.declarations.get(node)
        return item.path if item else None


def _resolve_python(
    module: str, level: int, path: str, modules: Mapping[str, set[str]]
) -> str | None:
    if level:
        package = list(PurePosixPath(path).parent.parts)
        if level > 1:
            package = package[: len(package) - (level - 1)] if level - 1 <= len(package) else []
        target = ".".join([*package, *([module] if module else [])])
        candidates = modules.get(target, set())
    else:
        candidates = modules.get(module, set())
    return next(iter(candidates)) if len(candidates) == 1 else None


def _resolve_script(module: str, path: str, files: Iterable[str]) -> str | None:
    if not module.startswith("."):
        return None
    base = PurePosixPath(path).parent
    joined = PurePosixPath(*(base.parts + PurePosixPath(module).parts))
    parts: list[str] = []
    for part in joined.parts:
        if part == "..":
            if parts:
                parts.pop()
        elif part != ".":
            parts.append(part)
    stem = "/".join(parts)
    known = set(files)
    for suffix in ("", *_SCRIPT_SUFFIXES):
        candidate = stem + suffix
        if candidate in known:
            return candidate
    return None


def build_graph(side: Side, files: Mapping[str, FileFacts], producer: str) -> SideGraph:
    graph = SideGraph(side, files, producer)
    modules: dict[str, set[str]] = {}
    for path in files:
        for name in module_names(path):
            modules.setdefault(name, set()).add(path)
    by_name: dict[str, dict[str, list[Declaration]]] = {}
    for path, facts in files.items():
        names: dict[str, list[Declaration]] = {}
        for item in facts.declarations:
            graph.declarations[item.key] = item
            names.setdefault(item.name, []).append(item)
        by_name[path] = names

    for path, facts in files.items():
        imported_names: dict[str, str] = {}
        aliases: dict[str, str] = {}
        resolved_files: set[str] = set()
        for item in facts.imports:
            target = (
                _resolve_python(item.module, item.level, path, modules)
                if facts.language == "python"
                else _resolve_script(item.module, path, files)
            )
            if target is None and facts.language == "python" and item.names:
                # ``from package import module`` imports a module, not a name.
                for name in item.names:
                    nested = _resolve_python(
                        f"{item.module}.{name}" if item.module else name,
                        item.level,
                        path,
                        modules,
                    )
                    if nested is not None:
                        resolved_files.add(nested)
                        aliases[name] = nested
            if target is None:
                continue
            resolved_files.add(target)
            for name in item.names:
                imported_names[name] = target
            if not item.names:
                aliases[item.module.rsplit(".", 1)[-1]] = target
                aliases[item.module] = target
        graph.imports[path] = resolved_files
        for target in resolved_files:
            callee, caller = graph.file_node(target), graph.file_node(path)
            if callee != caller:
                graph.callers.setdefault(callee, set()).add(caller)
                graph.edge_kind[(callee, caller)] = "imports"

        def resolve(
            name: str,
            aliases: dict[str, str] = aliases,
            imported_names: dict[str, str] = imported_names,
            path: str = path,
        ) -> Declaration | None:
            head, _, tail = name.rpartition(".")
            short = tail or name
            if head:
                prefix = head.split(".")[-1]
                if head in aliases or prefix in aliases:
                    module = aliases.get(head) or aliases[prefix]
                    found = by_name.get(module, {}).get(short, [])
                    return found[0] if len(found) == 1 else None
                if prefix in {"self", "cls", "this"}:
                    found = by_name[path].get(short, [])
                    methods = [item for item in found if item.parent is not None]
                    return methods[0] if len(methods) == 1 else None
                return None
            local = [item for item in by_name[path].get(short, []) if item.parent is None]
            if len(local) == 1:
                return local[0]
            source = imported_names.get(short)
            if source is not None:
                found = [
                    item for item in by_name.get(source, {}).get(short, []) if item.parent is None
                ]
                return found[0] if len(found) == 1 else None
            return None

        owners: list[tuple[str, tuple[CallSite, ...]]] = [
            (item.key, item.calls)
            for item in facts.declarations
            if item.role == "callable" or item.kind == "class"
        ]
        owners.append((graph.file_node(path), facts.module_calls))
        for owner, calls in owners:
            for site in calls:
                resolved = resolve(site.name)
                if resolved is None:
                    if site.name.split(".")[0] not in {"self", "cls", "this"} and (
                        site.name not in _BUILTINS
                    ):
                        graph.unresolved.setdefault(owner, set()).add(site.name[:200])
                    continue
                if resolved.key == owner:
                    continue
                graph.callers.setdefault(resolved.key, set()).add(owner)
                graph.edge_kind[(resolved.key, owner)] = "calls"
                graph.sites.setdefault((resolved.key, owner), []).append(site)
    return graph


_BUILTINS = frozenset(
    {
        "len",
        "str",
        "int",
        "float",
        "bool",
        "list",
        "dict",
        "set",
        "tuple",
        "print",
        "range",
        "isinstance",
        "getattr",
        "setattr",
        "hasattr",
        "super",
        "min",
        "max",
        "sum",
        "any",
        "all",
        "sorted",
        "enumerate",
        "zip",
        "map",
        "filter",
        "repr",
        "type",
        "open",
        "iter",
        "next",
        "ValueError",
        "TypeError",
        "KeyError",
        "RuntimeError",
        "Exception",
        "Error",
        "console.log",
        "JSON.stringify",
        "JSON.parse",
        "Object.keys",
        "Promise",
        "Array.isArray",
    }
)


@dataclass
class Traversal:
    side: Side
    witnesses: dict[str, list[WitnessPath]] = field(default_factory=dict)
    exposure: set[str] = field(default_factory=set)
    frontier: set[str] = field(default_factory=set)
    caps: set[str] = field(default_factory=set)
    nodes: int = 0
    edges: int = 0


def traverse(
    graph: SideGraph, seeds: Iterable[str], unchanged: set[str], limits: ReviewLimits
) -> Traversal:
    """Bounded reverse BFS from each changed declaration. A shortest path is the minimal
    witness; visited nodes are shared so total work stays within the slice caps."""
    result = Traversal(graph.side)
    visited_total: set[str] = set()
    for seed in sorted(set(seeds)):
        if seed not in graph.declarations:
            continue
        seed_file = graph.file_node(graph.declarations[seed].path)
        starts = [seed, seed_file] if seed_file in graph.callers else [seed]
        parents: dict[str, tuple[str, str] | None] = {start: None for start in starts}
        queue: deque[tuple[str, int]] = deque((start, 0) for start in starts)
        for node in graph.unresolved.get(seed, ()):
            result.frontier.add(f"{graph.side}:unresolved:{node}")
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
                    result.frontier.add(f"{graph.side}:hop_limit:{node[:80]}")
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
                cursor = caller
                while parents.get(cursor) is not None:
                    previous, kind = parents[cursor]  # type: ignore[misc]
                    path_edges.append(kind)
                    path_nodes.append(previous)
                    cursor = previous
                if seed not in path_nodes:
                    path_nodes.append(seed)
                if len(path_nodes) > 4:
                    continue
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
    """Tests that directly reference a changed declaration or import a changed module."""
    selected: dict[str, dict[str, object]] = {}
    for path, facts in graph.files.items():
        if not is_test(path):
            continue
        reasons: list[str] = []
        if path in changed_paths:
            reasons.append("test_changed")
        if graph.imports.get(path, set()) & changed_paths:
            reasons.append("imports_changed_module")
        owners = {item.key for item in facts.declarations} | {graph.file_node(path)}
        if any(owners & graph.callers.get(key, set()) for key in changed_keys):
            reasons.append("direct_reference")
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
    base: Traversal, head: Traversal, tests: list[dict[str, object]], analyzed_all: bool
) -> ImpactSummary:
    witnesses = [
        *[item for items in base.witnesses.values() for item in items],
        *[item for items in head.witnesses.values() for item in items],
    ][:256]
    caps = sorted(base.caps | head.caps)
    frontier = sorted(base.frontier | head.frontier)[:256]
    coverage: Literal["complete", "partial", "none"] = (
        "complete" if analyzed_all and not caps and not frontier else "partial"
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
