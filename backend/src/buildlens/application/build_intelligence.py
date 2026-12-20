"""Lazy candidate declarations and explicitly bounded dependency invalidation."""

from collections import defaultdict, deque
from typing import Protocol
from uuid import UUID

from buildlens.application.build_queries import CandidateQueries
from buildlens.application.builds import BuildService
from buildlens.application.tools import ToolError, Work
from buildlens.domain.build_intelligence import CandidateFacts
from buildlens.domain.build_workspace import CheckpointIndex


class CandidateAnalyzer(Protocol):
    @property
    def contract(self) -> str: ...
    def analyze(self, path: str, raw: bytes, work: Work) -> CandidateFacts: ...


class CandidateFactStore(Protocol):
    def get(
        self, project: UUID, run: UUID, contract: str, path: str, blob: str
    ) -> CandidateFacts | None: ...
    def retain(self, project: UUID, run: UUID, checkpoint: str, facts: CandidateFacts) -> None: ...


class CandidateIntelligence:
    def __init__(
        self, builds: BuildService, store: CandidateFactStore, analyzer: CandidateAnalyzer
    ) -> None:
        self.builds, self.store, self.analyzer = builds, store, analyzer
        self.queries = CandidateQueries(builds)

    def runtime_sources(
        self, project: UUID, run: UUID, checkpoint: str, terms: tuple[str, ...], work: Work
    ) -> dict[str, object]:
        """Rank bounded source witnesses; a field match is not a causal attribution."""
        if len(terms) > 9 or any(not t.isidentifier() or len(t) > 80 for t in terms):
            raise ToolError("RUNTIME_SOURCE_TERMS_INVALID", "invalid")
        state = self.builds.store.get(project, run)
        tree = self.queries.index(project, run, checkpoint, work)
        baseline = self.builds.checkpoints(run).index(state.grant.baseline, work)
        changed = {p for p in tree.files if tree.files[p] != baseline.files.get(p)}
        selected = sorted(
            (p for p in tree.files if p.endswith((".py", ".pyi", ".ts", ".tsx", ".js", ".jsx"))),
            key=lambda p: (p not in changed, p),
        )[:24]
        remaining = 8 * 1024**2
        witnesses = []
        skipped = []
        for path in selected:
            if tree.files[path].size > min(remaining, 1024**2):
                skipped.append(path)
                continue
            raw = self.queries.read(project, run, checkpoint, path, work).content
            remaining -= len(raw)
            hits = [(raw.find(t.encode()), t) for t in terms if t.encode() in raw]
            if not hits:
                continue
            facts = self._file(project, run, tree, path, work)
            offset, term = min(hits)
            scopes = [s for s in facts.symbols if s.start <= offset < s.end]
            symbol = min(scopes, key=lambda s: s.end - s.start) if scopes else None
            witnesses.append(
                {
                    "checkpoint": checkpoint,
                    "path": path,
                    "blob": facts.blob,
                    "line": raw[:offset].count(b"\n") + 1,
                    "byte": offset,
                    "term": term,
                    "symbol": symbol.name if symbol else None,
                    "changed": path in changed,
                    "producer": facts.contract,
                    "kind": "compatible_source_witness",
                    "attribution": "unresolved",
                }
            )
        ranked = sorted(witnesses, key=lambda w: (not w["changed"], w["path"], w["byte"]))[:3]
        refreshed = self.reanalyze(
            project,
            run,
            checkpoint,
            tuple(str(w["path"]) for w in ranked),
            work,
            max_files=24,
            max_nodes=24,
            max_edges=128,
        )
        return {
            "ranked": ranked,
            "analysis": refreshed,
            "files_inspected": len(selected) - len(skipped),
            "unsearched_count": max(
                0,
                sum(p.endswith((".py", ".pyi", ".ts", ".tsx", ".js", ".jsx")) for p in tree.files)
                - len(selected),
            ),
            "skipped": skipped,
            "definitive_attribution": False,
            "coverage": "bounded_source_search",
        }

    def inspect(
        self,
        project: UUID,
        run: UUID,
        checkpoint: str,
        paths: tuple[str, ...],
        work: Work,
    ) -> tuple[CandidateFacts, ...]:
        if not 1 <= len(paths) <= 10 or len(set(paths)) != len(paths):
            raise ToolError("BUILD_ANALYSIS_PAGE_INVALID", "invalid")
        tree = self.queries.index(project, run, checkpoint, work)
        return tuple(self._file(project, run, tree, path, work) for path in paths)

    def _file(
        self,
        project: UUID,
        run: UUID,
        tree: CheckpointIndex,
        path: str,
        work: Work,
    ) -> CandidateFacts:
        work.remaining()
        file = tree.files.get(path)
        if file is None:
            raise ToolError("BUILD_CANDIDATE_PATH_MISSING", "invalid")
        cached = self.store.get(project, run, self.analyzer.contract, path, file.fingerprint)
        if cached is not None:
            return cached
        raw = self.queries.read(project, run, tree.fingerprint, path, work)
        facts = self.analyzer.analyze(path, raw.content, work)
        if (facts.path, facts.blob, facts.contract) != (
            path,
            file.fingerprint,
            self.analyzer.contract,
        ):
            raise ToolError("BUILD_ANALYSIS_IDENTITY_FAILED", "integrity_failed")
        self.store.retain(project, run, tree.fingerprint, facts)
        return facts

    def resolve(
        self,
        project: UUID,
        run: UUID,
        checkpoint: str,
        path: str,
        blob: str,
        symbol: str,
        work: Work,
    ) -> tuple[int, int] | None:
        facts = self.inspect(project, run, checkpoint, (path,), work)[0]
        if facts.blob != blob or facts.status != "observed":
            return None
        matches = [item for item in facts.symbols if item.name == symbol]
        return (matches[0].start, matches[0].end) if len(matches) == 1 else None

    def reanalyze(
        self,
        project: UUID,
        run: UUID,
        checkpoint: str,
        anchors: tuple[str, ...],
        work: Work,
        *,
        max_files: int = 64,
        max_nodes: int = 64,
        max_edges: int = 256,
    ) -> dict[str, object]:
        """Refresh supported facts using both sealed inventories and reverse dependencies.

        Deletions and renames are derived from blobs, not supplied changed-path claims.
        Baseline bindings are historical; only candidate bindings enter this result.
        """
        from pathlib import PurePosixPath

        from buildlens.domain.source import digest

        if not (1 <= max_files <= 128 and 1 <= max_nodes <= 128 and 1 <= max_edges <= 512):
            raise ToolError("BUILD_REANALYSIS_LIMIT_INVALID", "invalid")
        if len(anchors) > 16:
            raise ToolError("BUILD_RUNTIME_ANCHOR_LIMIT", "invalid")
        authority = self.builds.store.get(project, run)
        self.builds.store.approved_revision(authority.grant)
        candidate = self.queries.index(project, run, checkpoint, work)
        baseline = self.builds.checkpoints(run).index(authority.grant.baseline, work)
        paths = sorted(set(candidate.files) | set(baseline.files))
        changed = [p for p in paths if candidate.files.get(p) != baseline.files.get(p)]
        deleted = [p for p in changed if p not in candidate.files]
        created = [p for p in changed if p not in baseline.files]
        renames = []
        for old in deleted:
            matches = [
                p
                for p in created
                if candidate.files[p].fingerprint == baseline.files[old].fingerprint
            ]
            if (
                len(matches) == 1
                and sum(
                    baseline.files[p].fingerprint == baseline.files[old].fingerprint
                    for p in deleted
                )
                == 1
            ):
                renames.append({"from": old, "to": matches[0]})
        config_changed = any(
            PurePosixPath(p).name
            in {
                "pyproject.toml",
                "package.json",
                "package-lock.json",
                "uv.lock",
                "requirements.txt",
                "tsconfig.json",
                "vite.config.ts",
                "vite.config.js",
            }
            or PurePosixPath(p).name.startswith("tsconfig.")
            for p in changed
        )
        source_paths = [
            p for p in paths if p.endswith((".py", ".pyi", ".ts", ".tsx", ".js", ".jsx"))
        ]
        seeds = set(changed) | set(anchors)
        if config_changed:
            seeds.update(source_paths)
        prioritized = sorted(source_paths, key=lambda p: (p not in seeds, p))
        selected = prioritized[:max_files]
        reverse: dict[str, set[str]] = defaultdict(set)
        bindings = []
        inspected_edges = 0
        facts_by_path = {}
        unresolved = set(source_paths) - set(selected)
        facts: CandidateFacts | None
        for tree in (baseline, candidate):
            for path in selected:
                work.remaining()
                if path not in tree.files:
                    continue
                file = tree.files[path]
                if tree is candidate:
                    facts = self._file(project, run, tree, path, work)
                    facts_by_path[path] = facts
                else:
                    facts = self.store.get(
                        project, run, self.analyzer.contract, path, file.fingerprint
                    )
                    if facts is None:
                        raw = self.builds.checkpoints(run).read(tree.fingerprint, path, work)
                        facts = self.analyzer.analyze(path, raw.content, work)
                if facts.status != "observed":
                    unresolved.add(path)
                for dependency in facts.imports:
                    targets = _resolve(path, dependency.module, dependency.relative, tree)
                    inspected_edges += 1
                    if len(targets) != 1 or inspected_edges > max_edges:
                        unresolved.add(path)
                        continue
                    reverse[targets[0]].add(path)
                    if tree is candidate:
                        bindings.append(
                            [path, file.fingerprint, targets[0], tree.files[targets[0]].fingerprint]
                        )
        queue = deque(sorted(seeds))
        affected: set[str] = set()
        while queue and len(affected) < max_nodes:
            work.remaining()
            path = queue.popleft()
            if path in affected:
                continue
            affected.add(path)
            queue.extend(sorted(reverse.get(path, set()) - affected))
        # Rebuild cross-file import bindings from the current sealed inventory. A
        # path/blob cache never supplies a relation without fresh target witnesses.
        relations: list[dict[str, object]] = []
        for path in sorted(affected):
            facts = facts_by_path.get(path)
            if facts is None or facts.status != "observed":
                continue
            imports = facts.derived.get("binding_imports", [])
            if not isinstance(imports, list):
                unresolved.add(path)
                continue
            for item in imports:
                if not isinstance(item, dict) or item.get("scope") != "module":
                    continue
                module, relative = item.get("module"), item.get("relative")
                if not isinstance(module, str) or type(relative) is not int:
                    continue
                targets = _resolve(path, module, relative, candidate)
                name = item.get("name")
                if name and isinstance(name, str):
                    submodules = _resolve(path, module + "." + name, relative, candidate)
                    if len(submodules) == 1:
                        targets = submodules
                if (
                    len(targets) != 1
                    or targets[0] not in facts_by_path
                    or not item.get("unshadowed")
                    or len(relations) >= max_edges
                ):
                    unresolved.add(path)
                    continue
                target = facts_by_path[targets[0]]
                if target.status != "observed":
                    unresolved.add(path)
                    continue
                symbols = [
                    symbol.model_dump(mode="json")
                    for symbol in target.symbols
                    if symbol.name == name
                ]
                relations.append(
                    {
                        "kind": "candidate_import_binding",
                        "source": path,
                        "source_blob": facts.blob,
                        "target": target.path,
                        "target_blob": target.blob,
                        "alias": item.get("alias"),
                        "imported": name,
                        "symbols": symbols,
                        "producer": self.analyzer.contract,
                        "inventory": checkpoint,
                        "status": "current_syntax_binding",
                        "execution_claim": False,
                    }
                )
        refreshed = [
            facts_by_path[p].model_dump(mode="json") for p in sorted(affected) if p in facts_by_path
        ]
        current = self.builds.store.get(project, run)
        self.builds.store.approved_revision(current.grant)
        if current.generation != authority.generation or current.checkpoint != checkpoint:
            raise ToolError("BUILD_ANALYSIS_PUBLICATION_CHANGED", "conflict")
        return {
            "checkpoint": checkpoint,
            "generation": current.generation,
            "baseline": baseline.fingerprint,
            "changed": changed,
            "deleted": deleted,
            "renames": renames,
            "config_changed": config_changed,
            "affected": sorted(affected),
            "facts": refreshed,
            "relations": relations,
            "dependency_digest": digest(
                [
                    checkpoint,
                    self.analyzer.contract,
                    [(p, candidate.files[p].fingerprint) for p in sorted(candidate.files)],
                    bindings,
                    relations,
                ]
            ),
            "frontier": sorted(set(queue) - affected),
            "unindexed": sorted(unresolved),
            "supported_facts": [
                "declarations",
                "imports",
                "semantic_recognizers",
                "local_architecture_bindings",
                "candidate_import_bindings",
                "local_flow",
                "impact_syntax",
            ],
            "baseline_bindings": "historical",
            "authoritative_snapshot_publication": False,
            "gaps": ["CROSS_FILE_RELATIONSHIPS_REQUIRE_COMPLETE_BINDING_WITNESSES"],
            "material_impact_resolved": False,
        }

    def invalidate(
        self,
        project: UUID,
        run: UUID,
        checkpoint: str,
        changed: tuple[str, ...],
        work: Work,
        *,
        max_nodes: int = 128,
        max_edges: int = 512,
        max_files: int = 128,
        after: str = "",
    ) -> dict[str, object]:
        """Traverse observed imports; unknown coverage never becomes a closed blast radius.

        This deliberately performs no eager parsing or semantic regeneration. Cached
        facts remain reusable by (contract, path, blob); only derived dependencies are
        stale. Current bytes remain immediately available through literal search.
        """
        if (
            not 1 <= max_nodes <= 512
            or not 1 <= max_edges <= 2048
            or not 1 <= max_files <= 128
            or len(changed) > 128
        ):
            raise ToolError("BUILD_INVALIDATION_BUDGET_INVALID", "invalid")
        tree = self.queries.index(project, run, checkpoint, work)
        reverse: dict[str, set[str]] = defaultdict(set)
        unresolved: set[str] = set()
        uncached: list[str] = []
        edges = 0
        truncated = False
        inspected, last = 0, after
        for path, file in sorted(tree.files.items()):
            work.remaining()
            if not path.endswith((".py", ".pyi", ".ts", ".tsx", ".js", ".jsx")):
                continue
            if path <= after:
                continue
            if inspected == max_files:
                truncated = True
                break
            inspected, last = inspected + 1, path
            facts = self.store.get(project, run, self.analyzer.contract, path, file.fingerprint)
            if facts is None:
                uncached.append(path)
                continue
            if facts.status != "observed":
                unresolved.add(path)
            for dependency in facts.imports:
                targets = _resolve(path, dependency.module, dependency.relative, tree)
                if len(targets) != 1:
                    unresolved.add(path)
                    continue
                if edges == max_edges:
                    truncated = True
                    break
                reverse[targets[0]].add(path)
                edges += 1
            if truncated:
                break
        queue = deque(dict.fromkeys(changed))
        seen: set[str] = set()
        while queue and len(seen) < max_nodes:
            work.remaining()
            path = queue.popleft()
            if path in seen:
                continue
            seen.add(path)
            queue.extend(sorted(reverse.get(path, set()) - seen))
        return {
            "checkpoint": checkpoint,
            "affected": sorted(seen),
            "frontier": sorted(set(queue) - seen),
            "unknown_imports": sorted(unresolved)[:128],
            "unrefreshed": uncached[:128],
            "unrefreshed_count": len(uncached),
            "edges_inspected": edges,
            "files_inspected": inspected,
            "next": last if truncated else None,
            "coverage": "partial"
            if queue or uncached or unresolved or truncated
            else "observed_imports",
            "material_impact_resolved": False,
        }


def _resolve(path: str, module: str, relative: int, tree: CheckpointIndex) -> list[str]:
    # No package execution, tsconfig plugins, sys.path, or host module lookup.
    # Ambiguous roots, dynamic imports, aliases and external packages stay unknown.
    from pathlib import PurePosixPath

    parent = PurePosixPath(path).parent
    if path.endswith((".py", ".pyi")):
        name = module.replace(".", "/")
        if relative:
            for _ in range(relative - 1):
                if parent == PurePosixPath("."):
                    return []
                parent = parent.parent
            names = [str(parent / name)]
        else:
            names = [name]
        candidates = {
            suffix
            for base in names
            for suffix in (base + ".py", base + ".pyi", base + "/__init__.py")
        }
        return [
            entry
            for entry in tree.files
            if entry in candidates
            or (not relative and any(entry.endswith("/" + item) for item in candidates))
        ]
    if not module.startswith("."):
        return []
    parts = list(parent.parts)
    for item in module.split("/"):
        if item == "..":
            if not parts:
                return []
            parts.pop()
        elif item not in {".", ""}:
            parts.append(item)
    base = "/".join(parts)
    candidates = {
        base,
        *(base + suffix for suffix in (".ts", ".tsx", ".js", ".jsx", "/index.ts", "/index.js")),
    }
    return sorted(candidates.intersection(tree.files))
