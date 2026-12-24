"""Every recognised source file is either analysed, labelled syntax-only or counted as uncovered."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine

from buildlens.api.main import create_app
from buildlens.core.config import Settings
from tests.semantic_support import CatalogStack, write

pytestmark = pytest.mark.integration

GO = (
    "package main\n\n"
    "type A struct{}\ntype B struct{}\n\n"
    "func (a A) Do() int { return 1 }\n\n"
    "func (b B) Do() int { return 2 }\n"
)
FILES = {
    "app/main.py": "from .util import f\n\n\ndef run():\n    return f()\n",
    "app/util.py": "def f():\n    return 1\n",
    "app/util.pyi": "def f() -> int: ...\n",
    "web/a.mjs": 'import { b } from "./b.mjs";\nexport function a() { return b(); }\n',
    "web/b.mjs": "export function b() { return 1; }\n",
    "web/types.d.mts": "export interface T { x: number }\n",
    "web/app.min.mjs": "function x(){}\n",
    "svc/main.go": GO,
    "include/x.h": "int add(int a, int b);\n",
    "db/schema.sql": "CREATE TABLE users (id int);\n",
    "package-lock.json": '{"lockfileVersion": 3}\n',
}


def test_added_languages_are_analysed_and_reach_the_catalog(
    pg_engine: Engine, tmp_path: Path
) -> None:
    write(tmp_path, FILES)
    stack = CatalogStack(pg_engine, tmp_path)
    snapshot = stack.prepared()
    run = stack.structural.latest_analysis(stack.project.id, snapshot.id)
    assert run is not None and run.outcome == "complete" and run.coverage is not None
    assert {
        key: run.coverage[key]
        for key in (
            "parsed",
            "syntax_only_artifacts",
            "syntax_only_by_language",
            "unsupported_source_artifacts",
            "generated_excluded",
            "activation",
        )
    } == {
        "parsed": 9,
        "syntax_only_artifacts": 3,
        "syntax_only_by_language": {"C": 1, "Go": 1, "SQL": 1},
        "unsupported_source_artifacts": 0,
        "generated_excluded": 1,
        "activation": "eligible",
    }
    stored = stack.structure_store.aggregate(stack.project.id, snapshot.id, run.id)
    assert stored is not None
    symbols = {
        (item.locator, symbol.qualified_name)
        for item in stored.artifact_analyses
        for symbol in item.symbols
    }
    assert {
        ("svc/main.go", "A.Do"),
        ("svc/main.go", "B.Do"),
        ("include/x.h", "add"),
        ("db/schema.sql", "users"),
        ("web/a.mjs", "a"),
        ("web/types.d.mts", "T"),
        ("app/util.pyi", "f"),
    } <= symbols
    assert stack.catalog.build(stack.project.id, snapshot.id).catalog_digest


def test_methods_on_different_receivers_keep_separate_identities(
    pg_engine: Engine, tmp_path: Path
) -> None:
    write(tmp_path, {"main.go": GO})
    stack = CatalogStack(pg_engine, tmp_path)

    def observe() -> dict[str, object]:
        snapshot = stack.snapshots.create(stack.project.id)
        run = stack.structural.analyse(stack.project.id, snapshot.id)
        return {
            symbol.qualified_name: symbol.stable_identity_id
            for item in run.artifact_analyses
            for symbol in item.symbols
        }

    first = observe()
    # Both bodies change, so only the receiver tells the two declarations apart.
    write(
        tmp_path, {"main.go": GO.replace("return 1", "return 10").replace("return 2", "return 20")}
    )
    assert observe() == first and len(set(first.values())) == 4


def test_unsupported_languages_make_the_run_partial_and_are_counted(
    pg_engine: Engine, tmp_path: Path
) -> None:
    write(
        tmp_path,
        {
            "app.py": "def f():\n    return 1\n",
            "A.kt": "class A\n",
            "B.kt": "class B\n",
            "App.vue": "<template></template>\n",
        },
    )
    app = create_app(Settings(database_url=pg_engine.url.render_as_string(hide_password=False)))
    with TestClient(app) as client:
        project = client.post(
            "/api/v1/projects", json={"name": "Coverage", "root_path": str(tmp_path)}
        ).json()["id"]
        base = f"/api/v1/projects/{project}/snapshots"
        scope = f"{base}/{client.post(base, json={}).json()['id']}/structure"
        response = client.post(f"{scope}?accept_coverage_loss=false", json={})
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["outcome"] == "partial"
        assert body["coverage"]["unsupported_source_artifacts"] == 3
        assert body["coverage"]["unsupported_by_language"] == {"Kotlin": 2, "Vue": 1}
        assert client.get(f"{scope}/status").json()["active_run"]["coverage"] == body["coverage"]
        skipped = client.get(f"{scope}/artifacts?outcome=skipped").json()
        assert skipped["total"] == 3
        assert {item["diagnostics"][0]["code"] for item in skipped["items"]} == {
            "UNSUPPORTED_LANGUAGE"
        }
