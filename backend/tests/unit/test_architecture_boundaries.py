"""Layer, framework and cycle rules for every module, read from the source with ``ast``.

Known violations are listed below. The lists may only shrink: a new violation fails, and so does an
entry that no longer applies, so a repaired import cannot come back unnoticed.
"""

from __future__ import annotations

import ast
import sys
from collections.abc import Iterator
from functools import cache
from pathlib import Path

SOURCE = Path(__file__).resolve().parents[2] / "src" / "buildlens"
NETWORK = ("httpx", "requests", "urllib", "socket", "openai", "google", "http.client")

LAYERS: dict[str, set[str]] = {
    "domain": {"domain"},
    "core": {"core", "domain"},
    "application": {"application", "domain"},
    "infrastructure": {"infrastructure", "application", "domain", "core"},
    "api": {"api", "infrastructure", "application", "domain", "core"},
    "cli": {"cli", "infrastructure", "application", "domain", "core"},
}
# Everything else outside the standard library is a framework or an adapter.
LIBRARIES: dict[str, set[str]] = {
    "domain": {"pydantic"},
    "application": {"pydantic", "yaml"},
}
# Standard library modules that start processes or reach the network or a database.
EFFECTS = {"subprocess", "multiprocessing", "socket", "ssl", "sqlite3", "http.client"} | {
    "http.server",
    "urllib.request",
}

LAYER_EXCEPTIONS = {
    ("application.agent_runtime", "infrastructure.runtime_checkpoints"),
    ("application.build_diagnostics", "infrastructure.persistence.visual"),
    ("application.flow_explanation", "infrastructure.persistence.flow_explanation"),
    ("application.runtime_episode", "infrastructure.build_runtime"),
    ("application.visual_comparison", "infrastructure.runtime_artifacts"),
    ("cli.external_cli", "api.external_auth"),
    ("cli.external_cli", "api.external_schemas"),
    ("cli.onboard", "api.job_schemas"),
    ("cli.reviews_cli", "api.reviews_schemas"),
    ("cli.skills_cli", "api.skills_schemas"),
}
LIBRARY_EXCEPTIONS = {
    ("application.agent_runtime", "langgraph"),
    ("application.agent_runtime", "langsmith"),
    ("application.embeddings", "sqlalchemy"),
}
# Each group is a set of modules that import each other, all through imports inside functions.
CYCLE_EXCEPTIONS = {
    frozenset({"api.build_sessions", "api.planning_routes"}),
    frozenset({"domain.agent_runtime", "domain.runtime_exploration"}),
    frozenset({"infrastructure.build_runtime", "infrastructure.build_vm"}),
    frozenset({"infrastructure.build_candidate_parser", "infrastructure.structural.supervisor"}),
    frozenset(
        f"infrastructure.persistence.{name}"
        for name in (
            "build_verification",
            "builds",
            "evidence",
            "media",
            "media_schema",
            "strategy_gate",
            "visual",
        )
    ),
}


def _names(path: Path) -> Iterator[tuple[str, str | None]]:
    """(module, imported name) for every import in the file, at any depth."""
    package = path.relative_to(SOURCE.parent).parent.parts
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            yield from ((alias.name, None) for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            if node.level:
                parent = package[: len(package) - node.level + 1]
                base = ".".join((*parent, base) if base else parent)
            yield from ((base, alias.name) for alias in node.names)


@cache
def _modules() -> dict[str, Path]:
    found = {}
    for path in SOURCE.rglob("*.py"):
        parts = path.relative_to(SOURCE).with_suffix("").parts
        found[".".join(parts[:-1] if parts[-1] == "__init__" else parts)] = path
    return found


@cache
def _graph() -> tuple[dict[str, frozenset[str]], dict[str, frozenset[str]]]:
    """Internal modules and external module names each module imports."""
    internal, external = {}, {}
    for module, path in _modules().items():
        ours, theirs = set(), set()
        for base, name in _names(path):
            if base.split(".")[0] != "buildlens":
                theirs.add(f"{base}.{name}" if f"{base}.{name}" in EFFECTS else base)
                continue
            target = base.removeprefix("buildlens").removeprefix(".")
            deeper = f"{target}.{name}".removeprefix(".")
            ours.add(deeper if deeper in _modules() else target)
        internal[module], external[module] = frozenset(ours - {module}), frozenset(theirs)
    return internal, external


def _layer(module: str) -> str:
    return module.split(".")[0]


def _cycles(graph: dict[str, frozenset[str]]) -> set[frozenset[str]]:
    """Strongly connected groups of two or more modules (Tarjan)."""
    index: dict[str, int] = {}
    low: dict[str, int] = {}
    stack: list[str] = []
    groups = set()

    def visit(node: str) -> None:
        index[node] = low[node] = len(index)
        stack.append(node)
        for target in graph[node]:
            if target not in index:
                visit(target)
                low[node] = min(low[node], low[target])
            elif target in stack:
                low[node] = min(low[node], index[target])
        if low[node] == index[node]:
            position = stack.index(node)
            group = frozenset(stack[position:])
            del stack[position:]
            if len(group) > 1:
                groups.add(group)

    for node in graph:
        if node not in index:
            visit(node)
    return groups


def _compare(found: set[tuple[str, str]], allowed: set[tuple[str, str]], rule: str) -> None:
    new = sorted(f"{module} imports {target}" for module, target in found - allowed)
    unused = sorted(f"{module} imports {target}" for module, target in allowed - found)
    assert not new, f"{rule}: {new}"
    assert not unused, f"repaired; remove from the exception list: {unused}"


def test_modules_import_only_the_layers_they_may() -> None:
    internal, _ = _graph()
    assert len(internal) > 250
    assert {_layer(module) for module in internal} - {""} == set(LAYERS)
    found = {
        (module, target)
        for module, targets in internal.items()
        for target in targets
        # The root package holds only the version, which every layer may read.
        if module and target and _layer(target) not in LAYERS[_layer(module)]
    }
    _compare(found, LAYER_EXCEPTIONS, "a layer may import only the layers in LAYERS")


def test_domain_and_application_use_no_frameworks() -> None:
    _, external = _graph()
    found = set()
    for module, names in external.items():
        allowed = LIBRARIES.get(_layer(module))
        if allowed is None:
            continue
        for name in names:
            package = name.split(".")[0]
            if name in EFFECTS or package in EFFECTS:
                found.add((module, name))
            elif package not in allowed and package not in sys.stdlib_module_names:
                found.add((module, package))
    _compare(found, LIBRARY_EXCEPTIONS, "domain and application code stays framework-free")


def test_there_are_no_import_cycles_even_through_lazy_imports() -> None:
    found = _cycles(_graph()[0])
    new = [sorted(group) for group in found - CYCLE_EXCEPTIONS]
    changed = [sorted(group) for group in CYCLE_EXCEPTIONS - found]
    assert not new, f"these modules import each other: {new}"
    assert not changed, f"repaired; remove or shrink in CYCLE_EXCEPTIONS: {changed}"


def test_the_cycle_search_finds_cycles() -> None:
    graph = {"a": {"b"}, "b": {"c"}, "c": {"a", "d"}, "d": {"e"}, "e": {"d"}, "f": {"a"}}
    found = _cycles({key: frozenset(value) for key, value in graph.items()})
    assert found == {frozenset("abc"), frozenset("de")}


def test_architecture_code_has_no_network_or_provider_imports() -> None:
    """Stage 14: architecture intelligence works from stored evidence only."""
    files = [
        *SOURCE.glob("domain/architecture*.py"),
        *SOURCE.glob("application/architecture*.py"),
        SOURCE / "infrastructure" / "persistence" / "architecture.py",
        SOURCE / "api" / "architecture_routes.py",
        SOURCE / "cli" / "architecture.py",
    ]
    assert len(files) >= 8
    for path in files:
        for name, _ in _names(path):
            assert not name.startswith(NETWORK), (path, name)
            assert "generation" not in name and "outbound_gate" not in name, (path, name)
