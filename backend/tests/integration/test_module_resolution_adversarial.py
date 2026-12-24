"""The analysis audit's adversarial repositories (A1, A2, A10), with truth derived by hand.

Each expectation follows from the languages' own import and scope rules, never from running
BuildLens: a workspace package is found through its ``package.json``, a script's directory leads
``sys.path``, an exported name is the declaration it was exported from, the last Python definition
of a name wins, and a parameter hides a module-level name.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import Engine

from buildlens.application.architecture_queries import ArchitectureQueries
from buildlens.application.architecture_rules import ArchitectureRulesService, _evaluate
from buildlens.application.semantic_catalog import EntityFilters
from buildlens.infrastructure.persistence.architecture_rules import SqlAlchemyArchitectureRuleStore
from tests.integration.test_architecture import architecture
from tests.semantic_support import CatalogStack, write

pytestmark = pytest.mark.integration

JSONC_CONFIG = (
    '{\n  // paths\n  "compilerOptions": {"paths": {"~/*": ["../../packages/db/src/*"]}},\n}\n'
)
MODULES = {
    "package.json": '{"name": "root", "private": true, "workspaces": ["apps/*", "packages/*"]}',
    "packages/db/package.json": '{"name": "@acme/db", "main": "src/index.ts"}',
    "packages/db/src/index.ts": "export function query() { return 1; }\n",
    "packages/ui/package.json": '{"name": "@acme/ui", "main": "src/index.ts"}',
    "packages/ui/src/index.ts": "export const ui = 1;\n",
    "apps/web/package.json": '{"name": "web", "dependencies": {"@acme/db": "workspace:*"}}',
    "apps/web/src/page.ts": (
        'import { query } from "@acme/db";\nexport function page() { return query(); }\n'
    ),
    "apps/admin/package.json": '{"name": "admin", "dependencies": {"left-pad": "^1"}}',
    "apps/admin/tsconfig.json": JSONC_CONFIG,
    "apps/admin/src/main.ts": 'import { query } from "~/index";\nexport const x = query;\n',
    "apps/broken/package.json": '{"name": "broken", "dependencies": {"left-pad": "^1"}}',
    "apps/broken/tsconfig.json": '{"compilerOptions": {"paths": ',
    "apps/broken/src/main.ts": 'import { query } from "~/index";\nexport const w = query;\n',
    "apps/site/package.json": '{"name": "site", "dependencies": {"left-pad": "^1"}}',
    "apps/site/src/main.ts": 'import pad from "left-pad";\nexport const y = pad;\n',
    "apps/loose/package.json": '{"name": "loose"}',
    "apps/loose/src/main.ts": 'import db from "db-alias";\nexport const z = db;\n',
    "scripts/helpers.py": "def hh():\n    return 1\n",
    "scripts/tool.py": "from helpers import hh\n\n\ndef main():\n    return hh()\n",
    "jobs/run.py": "import undeclared_package\n",
    "svc_a/pyproject.toml": '[project]\nname = "svc-a"\n',
    "svc_a/common.py": "NAME = 'a'\n",
    "svc_a/jobs/main.py": "import common\n",
    "svc_b/pyproject.toml": '[project]\nname = "svc-b"\n',
    "svc_b/common.py": "NAME = 'b'\n",
    "services/pay/main.go": "package main\n\nfunc Pay(id string) error { return nil }\n",
    "services/pay/lib/lib.go": "package lib\n\ntype Card struct{}\n",
    "db/schema.sql": "CREATE TABLE cards (id int);\n",
    "apps/view/App.vue": '<script>\nimport "../../packages/db/src/index"\n</script>\n',
    "apps/node/main.mts": 'import { load } from "./load.mjs";\nload();\n',
    "apps/node/load.mts": "export function load() { return 1; }\n",
    "app/__init__.py": "",
    "app/logging.py": "LEVEL = 1\n",
    "app/service.py": "import logging\n\nlog = logging.getLogger()\n",
}


def _forbid(name: str, source: str, target: str) -> dict[str, Any]:
    return {"name": name, "kind": "forbid", "from": [source], "to": [target]}


RULES = [
    _forbid("workspace package", "apps/web/**", "packages/db/**"),
    _forbid("other workspace package", "apps/web/**", "packages/ui/**"),
    _forbid("script sibling", "scripts/tool.py", "scripts/helpers.py"),
    _forbid("commented config", "apps/admin/**", "packages/db/**"),
    _forbid("unreadable config", "apps/broken/**", "packages/db/**"),
    _forbid("declared package", "apps/site/**", "packages/db/**"),
    _forbid("undeclared npm package", "apps/loose/**", "packages/db/**"),
    _forbid("undeclared python package", "jobs/**", "app/**"),
    _forbid("own project", "svc_a/jobs/**", "svc_a/common.py"),
    _forbid("other project", "svc_a/jobs/**", "svc_b/**"),
    _forbid("go to go", "services/pay/main.go", "services/pay/lib/**"),
    _forbid("go to typescript", "services/**", "packages/**"),
    _forbid("sql", "db/**", "**"),
    _forbid("vue", "apps/view/**", "packages/db/**"),
    _forbid("mts", "apps/node/main.mts", "apps/node/load.mts"),
    _forbid("stdlib beside a namesake", "app/service.py", "app/logging.py"),
]


def test_forbidden_dependency_rules_see_every_import_form(
    pg_engine: Engine, tmp_path: Path
) -> None:
    write(tmp_path, MODULES)
    stack = CatalogStack(pg_engine, tmp_path, "Adversarial modules")
    snapshot = stack.prepared()
    catalog = stack.catalog.build(stack.project.id, snapshot.id)
    service = architecture(stack)
    service.build(stack.project.id, snapshot.id)
    rules = ArchitectureRulesService(
        SqlAlchemyArchitectureRuleStore(stack.factory), ArchitectureQueries(service)
    )
    rules.declare(stack.project.id, RULES)
    evaluated = rules.evaluate(stack.project.id, snapshot.id, None, None)
    outcomes = {
        item.rule.name: (item.outcome, item.witness_min_tier, item.coverage_qualifier)
        for item in evaluated.results
    }
    satisfied = ("satisfied_in_observed_graph", None, ())
    unresolved = ("not_determinable", None, ("UNRESOLVED_IMPORTS",))
    assert outcomes == {
        "workspace package": ("not_satisfied", "derived", ()),
        "other workspace package": satisfied,
        # ``sys.path`` depends on how the script is started, so the edge is inferred, not hidden.
        "script sibling": ("not_satisfied", "inferred", ()),
        "commented config": ("not_satisfied", "derived", ()),
        "unreadable config": unresolved,
        "declared package": satisfied,
        # A bundler alias this repository does not state could still point into packages/db.
        "undeclared npm package": unresolved,
        "undeclared python package": satisfied,
        "own project": ("not_satisfied", "inferred", ()),
        # The nearest project is the likely ``common``; svc_b's stays possible.
        "other project": ("not_determinable", None, ("INFERRED_IMPORT_TARGET",)),
        # Go declarations are read, Go imports are not: only another Go file could be hidden.
        "go to go": ("not_determinable", None, ("FILE_SYNTAX_ONLY",)),
        "go to typescript": satisfied,
        "sql": satisfied,
        "vue": ("not_determinable", None, ("FILE_UNSUPPORTED_LANGUAGE",)),
        "mts": ("not_satisfied", "derived", ()),
        "stdlib beside a namesake": satisfied,
    }
    loaded = service.graph(stack.project.id, snapshot.id, None)[2]
    states = {node.locator: node.coverage_state for node in loaded.nodes.values() if node.locator}
    assert states["services/pay/main.go"] == "partial"
    assert states["apps/view/App.vue"] == "not_analysed"
    codes = {(item.code, item.subjects) for item in loaded.stored.diagnostics}
    assert ("IMPORTS_NOT_EXTRACTED", ("module:services/pay/main.go",)) in codes
    assert ("FILE_NOT_ANALYSED", ("module:apps/view/App.vue",)) in codes
    assert ("PARTIAL_PARSE", ("module:services/pay/main.go",)) not in codes
    gaps = {
        "recorded": True,
        "unsupported_source_artifacts": 1,
        "unsupported_by_language": {"Vue": 1},
        "syntax_only_artifacts": 3,
        "syntax_only_by_language": {"Go": 2, "SQL": 1},
    }
    assert evaluated.run.coverage["structure"] == gaps
    assert catalog.coverage["structure"] == gaps
    _, _, items, _ = stack.catalog.entity_page(
        stack.project.id, snapshot.id, None, EntityFilters(), 200, 0
    )
    pay = next(item for item in items if item.name == "Pay")
    facts = stack.catalog.entity(stack.project.id, snapshot.id, pay.entity_key).facts
    texts = [fact.rendered_text for fact in facts if fact.fact_kind == "signature"]
    # Parameters were never read, so an empty parameter list must not be shown.
    assert len(texts) == 1 and texts[0].endswith("(Go; signature not extracted)")
    external = {key for key, node in loaded.nodes.items() if node.kind == "external_package"}
    # Positive evidence only: the standard library and manifest-declared packages.
    assert "external:python:logging" in external and "external:npm:left-pad" in external
    assert not [key for key in external if "undeclared" in key or "db-alias" in key]
    # Runs built before ``import-resolution.v2`` guessed "external", so they prove nothing here.
    declared = next(item.rule for item in evaluated.results if item.rule.name == "declared package")
    legacy = _evaluate(loaded, declared, False)
    assert legacy.outcome == "not_determinable"
    assert legacy.coverage_qualifier == ("EXTERNAL_IMPORTS_NOT_PROVEN",)
    assert service.integrity(stack.project.id, snapshot.id, None)["structure"] == "verified"


BINDINGS = {
    "pyproject.toml": '[project]\nname = "bindings"\n',
    "web/cards.tsx": (
        "function Alpha() { return <div/>; }\n"
        "function Beta() { return <span/>; }\n"
        "export { Alpha as Beta };\n"
    ),
    "web/index.ts": 'export { Beta } from "./cards";\n',
    "web/App.tsx": 'import { Beta } from "./cards";\nexport function App() { return <Beta/>; }\n',
    "web/App2.tsx": 'import { Beta } from "./index";\nexport function App2() { return <Beta/>; }\n',
    "web/Card.tsx": (
        "export function Card() { return <div/>; }\n"
        "Card.Header = function Header() { return <b/>; };\n"
    ),
    "web/Member.tsx": (
        'import { Card } from "./Card";\nexport function Member() { return <Card.Header/>; }\n'
    ),
    "pkg/__init__.py": "from pkg.impl import A\n",
    "pkg/impl.py": "class A:\n    pass\n\n\nclass B:\n    pass\n",
    "pkg/use.py": "from pkg import A\n\n\nclass C(A):\n    pass\n",
    "pkg/m.py": (
        "def dup():\n    return 1\n\n\n"
        "def dup():\n    return 2\n\n\n"
        "def shadowed(dup):\n    return dup()\n\n\n"
        "def caller():\n    return dup()\n"
    ),
}


def test_relations_bind_exported_and_scoped_names(pg_engine: Engine, tmp_path: Path) -> None:
    write(tmp_path, BINDINGS)
    stack = CatalogStack(pg_engine, tmp_path, "Adversarial bindings")
    snapshot = stack.prepared()
    stack.catalog.build(stack.project.id, snapshot.id)
    _, _, items, _ = stack.catalog.entity_page(
        stack.project.id, snapshot.id, None, EntityFilters(), 200, 0
    )
    by_key = {item.entity_key: item for item in items}
    relations = set()
    for item in items:
        detail = stack.catalog.entity(stack.project.id, snapshot.id, item.entity_key)
        assert detail.integrity_errors == ()
        for relation in detail.outgoing:
            target = by_key.get(relation.target_entity_key or "")
            relations.add(
                (
                    item.locator,
                    item.name,
                    relation.kind,
                    (target.locator, target.name, target.start_line) if target else None,
                )
            )
    alpha = ("web/cards.tsx", "Alpha", 1)
    assert ("web/App.tsx", "App", "renders", alpha) in relations  # the renamed export
    assert ("web/App2.tsx", "App2", "renders", alpha) in relations  # through the barrel
    assert ("pkg/use.py", "C", "inherits", ("pkg/impl.py", "A", 1)) in relations
    bound = {(item[0], item[1], item[3]) for item in relations if item[3] and item[2] != "contains"}
    last = ("pkg/m.py", "dup", 5)
    assert ("pkg/m.py", "caller", last) in bound
    # Neither the discarded definition, the shadowing parameter, the private ``Beta`` nor a
    # static member may be reported as the module-level name.
    targets = {item[2] for item in bound}
    assert ("pkg/m.py", "dup", 1) not in targets
    assert ("web/cards.tsx", "Beta", 2) not in targets
    assert not [item for item in bound if item[1] in {"shadowed", "Member"}]
