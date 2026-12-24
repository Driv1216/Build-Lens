"""The Alembic chain is one line, and ``alembic/env.py`` loads every table the code declares."""

from __future__ import annotations

import ast
import subprocess
import sys
from pathlib import Path

from alembic.config import Config
from alembic.script import ScriptDirectory

ALEMBIC = Path(__file__).resolve().parents[2] / "alembic"
_ALL_MODULES = """
from importlib import import_module
from pkgutil import iter_modules
from buildlens.infrastructure import persistence
for item in iter_modules(persistence.__path__, persistence.__name__ + "."):
    import_module(item.name)
"""
_PRINT_TABLES = """
from buildlens.infrastructure.persistence.models import Base
print("\\n".join(sorted(Base.metadata.tables)))
"""


def test_the_migration_chain_has_one_root_one_head_and_no_branches() -> None:
    config = Config()
    config.set_main_option("script_location", str(ALEMBIC).replace("%", "%%"))
    scripts = ScriptDirectory.from_config(config)
    assert len(scripts.get_heads()) == 1, f"merge or renumber: {scripts.get_heads()}"
    assert len(scripts.get_bases()) == 1
    revisions = list(scripts.walk_revisions())
    branching = [item.revision for item in revisions if len(item.nextrev) > 1]
    assert not branching, f"more than one migration follows {branching}"
    files = {path for path in (ALEMBIC / "versions").glob("*.py") if path.name != "__init__.py"}
    assert {Path(item.path) for item in revisions} == files
    for item in revisions:
        assert Path(item.path).stem == item.revision or Path(item.path).name.startswith(
            item.revision.split("_")[0]
        ), f"{item.path} declares revision {item.revision}"


def _tables(code: str) -> set[str]:
    done = subprocess.run(
        [sys.executable, "-c", code + _PRINT_TABLES], capture_output=True, text=True, check=False
    )
    assert done.returncode == 0, done.stderr[-2000:]
    return set(done.stdout.split())


def test_the_migration_environment_loads_every_table() -> None:
    tree = ast.parse((ALEMBIC / "env.py").read_text(encoding="utf-8"))
    imports = "\n".join(
        ast.unparse(node)
        for node in tree.body
        if isinstance(node, ast.ImportFrom)
        and (node.module or "").startswith("buildlens.infrastructure.persistence")
    )
    missing = _tables(_ALL_MODULES) - _tables(imports)
    assert not missing, f"import the schema modules of these tables in alembic/env.py: {missing}"
