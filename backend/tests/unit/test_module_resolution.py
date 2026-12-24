"""``import-resolution.v2``: every expectation below was derived by hand from the language rules."""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any
from uuid import uuid4

import pytest

from buildlens.application.module_resolution import (
    ExportResolver,
    ImportBinding,
    ImportResolution,
    ModuleConfigs,
    ModuleResolver,
    ModuleSurface,
    config_text,
    is_module_config,
    parse_module_config,
    surface_from_rows,
)
from buildlens.application.processors import process_source, processor_route


def _resolver(files: Mapping[str, str | None]) -> ModuleResolver:
    return ModuleResolver(
        files,
        ModuleConfigs.from_texts({k: v for k, v in files.items() if is_module_config(k)}),
    )


def _brief(value: ImportResolution) -> tuple[Any, ...]:
    return value.status, value.reason, value.locator or value.candidates


PYPROJECT = '[project]\nname = "acme"\ndependencies = ["requests>=2", "PyYAML", "redis"]\n'


# --------------------------------------------------------------------------- Python


def test_python_roots_relative_imports_and_packages() -> None:
    resolver = _resolver(
        {
            "backend/pyproject.toml": PYPROJECT,
            "backend/src/app/__init__.py": "",
            "backend/src/app/db.py": "",
            "backend/src/app/sub/__init__.py": "",
            "backend/src/app/sub/mod.py": "",
            "backend/src/app/both.py": "",
            "backend/src/app/both/__init__.py": "",
            "util.py": "",
        }
    )
    here = "backend/src/app/sub/mod.py"
    db = resolver.python(here, module="app", name="db")
    assert (db.status, db.locator, db.submodule, db.tier) == (
        "resolved", "backend/src/app/db.py", True, "derived",
    )  # fmt: skip
    assert resolver.python(here, module="db", name="Session", level=2).locator == db.locator
    assert resolver.python(here, module="", name="mod", level=1).locator == here
    assert resolver.python(here, module="util").locator == "util.py"
    # A package directory wins over a module of the same name.
    assert resolver.python(here, module="app.both").locator == "backend/src/app/both/__init__.py"
    assert _brief(resolver.python(here, module="app.missing"))[:2] == (
        "unresolved", "MODULE_NOT_FOUND",
    )  # fmt: skip
    outside = resolver.python(here, module="x", name="y", level=9)
    assert outside.reason == "OUTSIDE_REPOSITORY"


def test_external_needs_positive_evidence() -> None:
    resolver = _resolver({"pyproject.toml": PYPROJECT, "app/__init__.py": "", "app/main.py": ""})
    main = "app/main.py"
    assert _brief(resolver.python(main, module="os.path"))[:2] == ("external", "STANDARD_LIBRARY")
    declared = resolver.python(main, module="requests.adapters", name="HTTPAdapter")
    assert (declared.status, declared.package, declared.basis) == (
        "external", "requests", ("pyproject.toml",),
    )  # fmt: skip
    assert resolver.python(main, module="yaml").status == "external"  # distribution PyYAML
    unknown = resolver.python(main, module="starlette.routing")
    assert (unknown.status, unknown.reason, unknown.package) == (
        "unresolved", "PACKAGE_NOT_DECLARED", "starlette",
    )  # fmt: skip
    # No file or directory of that name exists, so no repository module can be meant.
    assert not unknown.may_target(["app/main.py"])


def test_standard_library_beside_a_module_of_the_same_name() -> None:
    """Audit A9: ``import logging`` beside ``app/logging.py`` is the standard library."""
    resolver = _resolver({"app/__init__.py": "", "app/logging.py": "", "app/main.py": ""})
    assert resolver.python("app/main.py", module="logging").status == "external"
    assert resolver.python("app/main.py", module="logging", level=1).locator == "app/logging.py"
    assert resolver.python("app/main.py", module="", name="logging", level=1).locator == (
        "app/logging.py"
    )


def test_standard_library_shadowed_at_a_root_is_ambiguous_not_guessed() -> None:
    resolver = _resolver({"queue.py": "", "platform/__init__.py": "", "platform/users.py": "",
                          "logging/config.py": "", "main.py": ""})  # fmt: skip
    shadowed = resolver.python("main.py", module="queue")
    assert _brief(shadowed) == ("ambiguous", "STANDARD_LIBRARY_SHADOWED", ("queue.py",))
    assert shadowed.may_target(["queue.py"]) and not shadowed.may_target(["main.py"])
    # The standard ``platform`` is a module, so it has no submodule ``users``.
    assert resolver.python("main.py", module="platform.users").locator == "platform/users.py"
    # A directory without __init__ never hides a regular package.
    assert resolver.python("main.py", module="logging.config").status == "external"


def test_script_directory_import() -> None:
    """Audit A2: a sibling of a script is an inferred repository import, never external."""
    resolver = _resolver({"scripts/tool.py": "", "scripts/helpers.py": "", "scripts/redis.py": "",
                          "pyproject.toml": PYPROJECT})  # fmt: skip
    found = resolver.python("scripts/tool.py", module="helpers", name="hh")
    assert (found.status, found.locator, found.tier, found.conditions) == (
        "resolved", "scripts/helpers.py", "inferred", ("SCRIPT_DIRECTORY_IMPORT",),
    )  # fmt: skip
    # Declared and beside the script: which one loads depends on how the program is started.
    both = resolver.python("scripts/tool.py", module="redis")
    assert _brief(both) == ("ambiguous", "DECLARED_PACKAGE_SHADOWED", ("scripts/redis.py",))
    # A script never imports itself.
    assert resolver.python("scripts/redis.py", module="redis").status == "external"


def test_package_siblings_do_not_shadow_declared_packages() -> None:
    files: dict[str, str | None] = {"app/__init__.py": "", "app/redis.py": "", "app/main.py": ""}
    declared = _resolver({**files, "requirements.txt": "redis==5.0\n"})
    assert declared.python("app/main.py", module="redis").status == "external"
    undeclared = _resolver(files).python("app/main.py", module="redis")
    assert _brief(undeclared) == ("ambiguous", "SIBLING_OR_INSTALLED_PACKAGE", ("app/redis.py",))


def test_ancestor_directory_and_nearest_project() -> None:
    resolver = _resolver(
        {
            "service/app/main.py": "", "service/app/models.py": "",
            "a/setup.py": "", "a/tests/__init__.py": "", "a/tests/util.py": "",
            "b/setup.py": "", "b/tests/__init__.py": "", "b/tests/util.py": "",
        }
    )  # fmt: skip
    models = resolver.python("service/app/main.py", module="app.models", name="User")
    assert (models.locator, models.conditions) == (
        "service/app/models.py", ("ANCESTOR_DIRECTORY_IMPORT",),
    )  # fmt: skip
    near = resolver.python("a/tests/test_x.py", module="tests.util")
    assert (near.locator, near.conditions) == ("a/tests/util.py", ("NEAREST_PROJECT_ROOT",))
    far = resolver.python("service/app/main.py", module="tests.util")
    assert _brief(far) == (
        "ambiguous", "SEVERAL_PYTHON_ROOTS", ("a/tests/util.py", "b/tests/util.py"),
    )  # fmt: skip


def test_a_name_found_elsewhere_in_the_repository_is_unresolved_with_candidates() -> None:
    resolver = _resolver({"tools/shared/lib.py": "", "app/main.py": "", "pyproject.toml": ""})
    value = resolver.python("app/main.py", module="shared.lib")
    assert _brief(value) == ("unresolved", "OUTSIDE_PYTHON_ROOTS", ("tools/shared/lib.py",))
    assert value.may_target(["tools/shared/lib.py"]) and not value.may_target(["app/main.py"])


def test_namespace_directory_does_not_hide_a_declared_package() -> None:
    resolver = _resolver(
        {"backend/pyproject.toml": '[project]\ndependencies = ["alembic"]\n',
         "backend/alembic/env.py": "", "backend/src/app/__init__.py": ""}
    )  # fmt: skip
    for name in ("op", "env"):
        value = resolver.python("backend/alembic/env.py", module="alembic", name=name)
        assert value.status == "external"


@pytest.mark.parametrize(
    ("locator", "text"),
    [
        ("pyproject.toml", '[tool.setuptools.package-dir]\n"" = "lib"\n'),
        ("pyproject.toml", '[tool.setuptools.packages.find]\nwhere = ["lib"]\n'),
        ("pyproject.toml", '[tool.pytest.ini_options]\npythonpath = ["lib"]\n'),
        ("pyproject.toml", '[tool.poetry]\npackages = [{include = "pkg", from = "lib"}]\n'),
        ("pyproject.toml", '[tool.hatch.build.targets.wheel]\npackages = ["lib/pkg"]\n'),
        ("setup.cfg", "[options]\npackage_dir =\n    = lib\n"),
    ],
)
def test_declared_source_roots(locator: str, text: str) -> None:
    resolver = _resolver({locator: text, "lib/pkg/__init__.py": "", "lib/pkg/m.py": "", "x.py": ""})
    found = resolver.python("x.py", module="pkg.m")
    assert (found.locator, found.tier) == ("lib/pkg/m.py", "derived")


def test_dependency_declarations_are_read_from_every_supported_file() -> None:
    def names(locator: str, text: str) -> list[str]:
        value = parse_module_config(locator, text)
        assert value is not None and value.readable
        return list(value.facts["dependencies"])

    assert names(
        "pyproject.toml",
        '[project.optional-dependencies]\nx = ["a[b]>1"]\n[dependency-groups]\nd = ["c"]\n'
        "[tool.poetry.group.dev.dependencies]\ne = '*'\npython = '^3'\n",
    ) == ["a", "c", "e"]
    assert names("requirements/dev.txt", "-r base.txt\n# x\nflask>=2 ; extra\n") == ["flask"]
    assert names("setup.cfg", "[options]\ninstall_requires =\n    six\n    attrs>1\n") == [
        "attrs", "six",
    ]  # fmt: skip
    broken = parse_module_config("pyproject.toml", "[")
    assert broken is not None and not broken.readable
    assert parse_module_config("src/data.json", "{}") is None


@pytest.mark.parametrize(
    ("locator", "text"),
    [
        ("package.json", '{\n  "name": "web",\n  "dependencies": {"react": "^19", "a": "1"}\n}\n'),
        ("tsconfig.json", '{"compilerOptions": {"paths": {"@/*": ["./src/*"]}}, "files": []}'),
        ("package.json", "{}"),
        ("pyproject.toml", '# note\n[project]\nname = "x"\ndependencies = [\n  "a",\n  "b",\n]\n'
         "\n[tool.uv]\npackage = true\n"),
        ("requirements.txt", "flask>=2\n\n# c\nredis\n" + "x" * 20_000 + "\nlast==1\n"),
        ("setup.cfg", "[metadata]\nname = x\n\n[options]\ninstall_requires =\n    six\n"),
    ],
)  # fmt: skip
def test_configuration_text_survives_chunking(locator: str, text: str) -> None:
    chunks, _, _ = process_source(text, locator.rsplit(".", 1)[1], uuid4(), "a", (), 1000, 30)
    rows = [
        {
            "unit_anchor": c.unit_anchor,
            "part_index": c.part_index,
            "content": c.content,
            "content_hash": c.content_hash,
            "start_offset": c.span.start_offset,
            "end_offset": c.span.end_offset,
        }
        for c in chunks
    ]
    assert parse_module_config(locator, config_text(rows)) == parse_module_config(locator, text)
    rows[-1] = {**rows[-1], "content": "tampered"}
    assert config_text(rows) is None
    assert config_text([]) is None


# --------------------------------------------------------------------------- TypeScript


def test_relative_specifiers() -> None:
    resolver = _resolver(
        {"web/a.ts": "", "web/a.tsx": "", "web/b.ts": "", "web/b.js": "", "web/lib/index.ts": "",
         "web/lib.ts": "", "web/logo.svg": "", "web/m.mts": ""}
    )  # fmt: skip
    here = "web/x.ts"
    expected = {
        "./a": "web/a.ts",
        "./b.js": "web/b.ts",
        "./lib": "web/lib.ts",
        "./lib/": "web/lib/index.ts",
        "./logo.svg?url": "web/logo.svg",
        "./m.mjs": "web/m.mts",
    }
    for specifier, locator in expected.items():
        assert resolver.typescript(here, specifier).locator == locator, specifier
    assert resolver.typescript("web/x.js", "./b.js").locator == "web/b.js"
    assert resolver.typescript("web/lib/y.ts", ".").locator == "web/lib/index.ts"
    assert resolver.typescript(here, "./missing").reason == "MODULE_NOT_FOUND"
    assert resolver.typescript(here, "../../escape").reason == "OUTSIDE_REPOSITORY"
    assert resolver.typescript(here, None).stored_status == "not_attempted"


MONOREPO: dict[str, str | None] = {
    "package.json": '{"name": "root", "workspaces": ["apps/*", "packages/*"]}',
    "tsconfig.base.json": '{"compilerOptions": {"baseUrl": ".", "paths": '
    '{"@shared/*": ["packages/shared/src/*"]}}}',
    "apps/web/package.json": '{"name": "web", "dependencies": {"@acme/db": "workspace:*", '
    '"react": "^19", "@types/estree": "1"}, "imports": {"#env": "./src/env.ts"}}',
    # Comments and a trailing comma are legal in a tsconfig.
    "apps/web/tsconfig.json": '{\n  // app\n  "extends": "../../tsconfig.base.json",\n}',
    "apps/web/src/page.ts": "",
    "apps/web/src/env.ts": "",
    "packages/shared/src/date.ts": "",
    "packages/db/package.json": '{"name": "@acme/db", "main": "src/index.ts"}',
    "packages/db/src/index.ts": "",
    "packages/ui/package.json": '{"name": "@acme/ui", "exports": '
    '{".": {"types": "./dist/index.d.ts", "import": "./dist/index.js"}, "./*": "./src/*.tsx"}}',
    "packages/ui/src/index.ts": "",
    "packages/ui/src/button.tsx": "",
}


def test_workspace_packages_aliases_and_externals() -> None:
    """Audit A1: a workspace package is a repository import, never an external package."""
    resolver = _resolver(MONOREPO)
    page = "apps/web/src/page.ts"

    def got(specifier: str) -> tuple[Any, ...]:
        value = resolver.typescript(page, specifier)
        return value.status, value.locator, value.tier, value.conditions

    assert got("@acme/db") == (
        "resolved", "packages/db/src/index.ts", "derived", ("WORKSPACE_PACKAGE_SOURCE",),
    )  # fmt: skip
    assert got("@acme/ui") == (
        "resolved", "packages/ui/src/index.ts", "inferred", ("WORKSPACE_DIST_TO_SOURCE_ASSUMED",),
    )  # fmt: skip
    assert got("@acme/ui/button")[1] == "packages/ui/src/button.tsx"
    assert got("@shared/date") == (
        "resolved", "packages/shared/src/date.ts", "derived", ("TSCONFIG_PATHS_TRUSTED",),
    )  # fmt: skip
    assert got("#env")[:2] == ("resolved", "apps/web/src/env.ts")
    assert got("react/jsx-runtime")[0] == got("estree")[0] == got("node:fs")[0] == "external"
    assert got("fs/promises")[0] == got("https://esm.sh/x")[0] == "external"
    missing = resolver.typescript(page, "@shared/none")
    assert (missing.status, missing.reason) == ("unresolved", "ALIAS_TARGET_NOT_FOUND")
    assert missing.may_target(["packages/shared/src/date.ts"])
    absent = resolver.typescript(page, "@acme/db/deep")
    assert absent.reason == "WORKSPACE_PACKAGE_NOT_RESOLVED"
    assert resolver.typescript(page, "lodash").reason == "PACKAGE_NOT_DECLARED"
    assert resolver.typescript(page, "~/x").stored_status == "not_attempted"


def test_base_url_solution_files_and_catch_all_paths() -> None:
    resolver = _resolver(
        {
            "web/package.json": '{"dependencies": {"react": "1"}}',
            "web/tsconfig.json": '{"files": [], "references": [{"path": "./tsconfig.app.json"}]}',
            "web/tsconfig.app.json": '{"compilerOptions": {"baseUrl": ".", '
            '"paths": {"@/*": ["./src/*"], "*": ["./types/*"]}}}',
            "web/src/api/client.ts": "", "web/src/a.ts": "", "web/types/legacy.d.ts": "",
        }
    )  # fmt: skip
    here = "web/src/a.ts"
    assert resolver.typescript(here, "src/api/client").conditions == ("TSCONFIG_BASEURL_TRUSTED",)
    assert resolver.typescript(here, "@/api/client").locator == "web/src/api/client.ts"
    assert resolver.typescript(here, "legacy").locator == "web/types/legacy.d.ts"
    assert resolver.typescript(here, "react").status == "external"
    assert resolver.typescript(here, "nothing").reason == "PACKAGE_NOT_DECLARED"


def test_unreadable_configuration_is_a_gap_not_an_absence() -> None:
    resolver = _resolver({"package.json": '{"dependencies": {"react": "1"}}',
                          "tsconfig.json": None, "src/a.ts": "", "src/b.ts": ""})  # fmt: skip
    assert resolver.typescript("src/a.ts", "react").status == "external"
    value = resolver.typescript("src/a.ts", "@/b")
    assert (value.status, value.reason) == ("unresolved", "MODULE_CONFIG_UNREADABLE")
    assert value.may_target(["src/b.ts"])


def test_directory_manifest_cycles_terminate() -> None:
    resolver = _resolver({"a/package.json": json.dumps({"main": "../a"}), "x.ts": ""})
    assert resolver.typescript("x.ts", "./a").status == "unresolved"


# --------------------------------------------------------------------------- exported names


def _exports(
    files: dict[str, tuple[list[str], list[dict[str, Any]], list[dict[str, Any]]]],
) -> ExportResolver:
    surfaces = {
        locator: surface_from_rows(
            python=locator.endswith(".py"), declarations=names, imports=imports, exports=exports
        )
        for locator, (names, imports, exports) in files.items()
    }
    return ExportResolver(ModuleResolver(files), surfaces)


def _from(module: str, name: str, alias: str | None = None, level: int = 0) -> dict[str, Any]:
    return {"form": "from", "from_module": module, "name": name, "alias": alias, "level": level}


def _export(kind: str, name: str, local: str | None = None, source: str | None = None) -> Any:
    return {"kind": kind, "name": name, "local_name": local, "source_module": source}


def test_renamed_exports_bind_the_local_name() -> None:
    """Audit A10: ``export { Alpha as Beta }`` beside an unrelated local ``Beta``."""
    exports = _exports(
        {
            "cards.tsx": (["Alpha", "Beta"], [], [_export("named", "Beta", "Alpha")]),
            "index.ts": ([], [], [_export("reexport", "Card", "Beta", "./cards")]),
            "all.ts": ([], [], [_export("reexport_all", "*", None, "./index")]),
            "local.ts": (
                [],
                [{"form": "es_import", "from_module": "./cards", "name": "Beta", "alias": "B"}],
                [_export("named", "Out", "B"), _export("default", "default", "B")],
            ),
        }
    )
    for locator, name in (
        ("cards.tsx", "Beta"), ("index.ts", "Card"), ("all.ts", "Card"),
        ("local.ts", "Out"), ("local.ts", "default"),
    ):  # fmt: skip
        found = exports.symbol(locator, name)
        assert (found.status, found.locator, found.name) == ("resolved", "cards.tsx", "Alpha")
    assert exports.symbol("all.ts", "Card").hops == ("all.ts", "index.ts", "cards.tsx")
    # Not exported, although a declaration of that name exists.
    assert exports.symbol("cards.tsx", "Alpha").reason == "NAME_NOT_FOUND"
    # A star never re-exports the default.
    assert exports.symbol("all.ts", "default").reason == "NAME_NOT_FOUND"


def test_conflicting_and_opaque_star_exports() -> None:
    star = [_export("reexport_all", "*", None, "./a"), _export("reexport_all", "*", None, "./b")]
    named = [_export("named", "X", "X")]
    exports = _exports(
        {"a.ts": (["X"], [], named), "b.ts": (["X"], [], named), "both.ts": ([], [], star),
         "opaque.ts": ([], [], [star[0], _export("reexport_all", "*", None, "react")]),
         "loop.ts": ([], [], [_export("reexport_all", "*", None, "./loop")])}
    )  # fmt: skip
    assert exports.symbol("both.ts", "X").status == "ambiguous"
    opaque = exports.symbol("opaque.ts", "X")
    assert (opaque.locator, opaque.tier) == ("a.ts", "inferred")
    assert exports.symbol("loop.ts", "X").status == "unresolved"


def test_python_initialisers_stars_and_submodules() -> None:
    exports = _exports(
        {
            "pkg/__init__.py": ([], [_from("impl", "A", level=1), _from("more", "*", level=1)], []),
            "pkg/impl.py": (["A"], [], []),
            "pkg/more.py": (["C", "_hidden"], [], []),
            "pkg/sub.py": ([], [], []),
            "pkg/twice.py": (["A"], [_from("pkg.impl", "A")], []),
        }
    )
    a = exports.symbol("pkg/__init__.py", "A")
    assert (a.locator, a.name, a.hops) == ("pkg/impl.py", "A", ("pkg/__init__.py", "pkg/impl.py"))
    assert exports.symbol("pkg/__init__.py", "C").locator == "pkg/more.py"
    assert exports.symbol("pkg/__init__.py", "_hidden").reason == "NAME_NOT_FOUND"
    sub = exports.symbol("pkg/__init__.py", "sub")
    assert (sub.locator, sub.name) == ("pkg/sub.py", None)
    # Declared and imported: which binding survives depends on control flow.
    assert exports.symbol("pkg/twice.py", "A").status == "ambiguous"


def test_surface_ignores_function_local_imports() -> None:
    row = {**_from("os", "path"), "owner_symbol_id": "f"}
    surface = surface_from_rows(
        python=True, declarations=["f"], imports=[row, {"form": "import", "name": "a.b"}]
    )
    assert surface == ModuleSurface(
        True, frozenset({"f"}), {"a": (ImportBinding("a", None),)}, (), ()
    )


def test_a_commented_tsconfig_survives_chunking() -> None:
    source = (
        '{\n  // app\n  "compilerOptions": {"baseUrl": ".", "paths": {"@/*": ["src/*"],}},\n}\n'
    )
    route = processor_route("web/tsconfig.json", "JSON")
    assert route is not None
    chunks, diagnostics, _ = process_source(source, route.token, uuid4(), "a", (), 100, 5)
    assert not diagnostics
    text = config_text(
        {
            "unit_anchor": chunk.unit_anchor,
            "part_index": chunk.part_index,
            "content": chunk.content,
            "content_hash": chunk.content_hash,
            "start_offset": chunk.span.start_offset,
            "end_offset": chunk.span.end_offset,
        }
        for chunk in chunks
    )
    assert text == source
    config = parse_module_config("web/tsconfig.json", text)
    assert config is not None and config.readable
    assert config.facts["paths"] == {"@/*": ["src/*"]}
