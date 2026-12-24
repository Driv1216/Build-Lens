"""``.env.example`` and docs/CONFIGURATION.md describe exactly the settings the code has."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Literal, get_args, get_origin

from annotated_types import Ge, Gt, Le, Lt
from pydantic import BaseModel
from pydantic.fields import FieldInfo
from pydantic_core import PydanticUndefined

from buildlens.core.config import Settings
from buildlens.core.env_file import OTHER_VARIABLES, PREFIX, TEST_PREFIX

ROOT = Path(__file__).resolve().parents[3]
FIELDS = Settings.model_fields
_ROW = re.compile(r"^\| `(BUILDLENS_\w+)` \| (.*?) \| (.*?) \| (.*?) \|$", re.M)
_LINE = re.compile(r"^(# )?(BUILDLENS_\w+)=(.*)$", re.M)


def variable(name: str) -> str:
    return PREFIX + name.upper()


def default_text(field: FieldInfo) -> str | None:
    """The default as it is written in an environment file, or None when there is none."""
    value: Any = field.get_default(call_default_factory=True)
    if value is PydanticUndefined or value is None:
        return None
    if isinstance(value, BaseModel):
        return str(value.model_dump_json())
    if isinstance(value, bool | dict | set):
        return json.dumps(sorted(value) if isinstance(value, set) else value)
    return str(value)


def values_text(field: FieldInfo) -> str:
    """The accepted range or choices, or a dash for free text."""
    if field.annotation is bool:
        return "true, false"
    if get_origin(field.annotation) is Literal:
        return ", ".join(get_args(field.annotation))
    low = next((str(m.ge) for m in field.metadata if isinstance(m, Ge)), None)
    low = low or next((f"over {m.gt}" for m in field.metadata if isinstance(m, Gt)), None)
    high = next((str(m.le) for m in field.metadata if isinstance(m, Le)), None)
    high = high or next((f"under {m.lt}" for m in field.metadata if isinstance(m, Lt)), None)
    return f"{low} to {high}" if low and high else "-"


def document_row(name: str, purpose: str = "<what it does>") -> str:
    field = FIELDS[name]
    default = default_text(field)
    shown = f"`{default}`" if default is not None else "required" if field.is_required() else "-"
    return f"| `{variable(name)}` | {shown} | {values_text(field)} | {purpose} |"


def example_line(name: str) -> str:
    return f"# {variable(name)}={default_text(FIELDS[name]) or ''}"


def _numeric(field: FieldInfo) -> bool:
    kinds = {field.annotation, *get_args(field.annotation)}
    return bool(kinds & {int, float}) and get_origin(field.annotation) is not Literal


def test_every_numeric_setting_is_bounded() -> None:
    unbounded = [
        name for name, field in FIELDS.items() if _numeric(field) and values_text(field) == "-"
    ]
    assert not unbounded, (
        "core/config.py: give these settings a lower and an upper bound, for example "
        f"Field(default=..., ge=1, le=...): {', '.join(unbounded)}"
    )


def test_environment_example_lists_every_setting() -> None:
    text = (ROOT / ".env.example").read_text(encoding="utf-8")
    found: dict[str, tuple[bool, str]] = {}
    repeated = []
    for comment, name, value in _LINE.findall(text):
        repeated += [name] if name in found else []
        found[name] = (bool(comment), value)
    wrong = []
    for name, field in FIELDS.items():
        default = default_text(field)
        entry = found.get(variable(name))
        if entry is None:
            wrong.append(f"add: a '# <what it does>' comment and\n  {example_line(name)}")
        elif default is not None and entry[1] != default:
            wrong.append(f"change the value to the default:\n  {example_line(name)}")
        elif default is None and not field.is_required() and not entry[0]:
            wrong.append(f"comment it out, it has no default:\n  # {variable(name)}={entry[1]}")
    unknown = sorted(set(found) - {variable(name) for name in FIELDS} - OTHER_VARIABLES)
    wrong += [f"remove, nothing reads it: {name}" for name in unknown]
    wrong += [f"listed twice: {name}" for name in repeated]
    assert not wrong, ".env.example:\n" + "\n".join(wrong)


def test_configuration_document_lists_every_setting() -> None:
    text = (ROOT / "docs" / "CONFIGURATION.md").read_text(encoding="utf-8")
    rows = {match[1]: match for match in _ROW.finditer(text)}
    wrong = []
    for name in FIELDS:
        row = rows.get(variable(name))
        purpose = row[4].strip() if row else ""
        if row is None or purpose in {"", "<what it does>"}:
            wrong.append(f"add this row with its purpose:\n  {document_row(name)}")
        elif row[0] != document_row(name, purpose):
            wrong.append(f"replace the row with:\n  {document_row(name, purpose)}")
    unknown = sorted(set(rows) - {variable(name) for name in FIELDS})
    wrong += [f"remove, it is not a setting: {name}" for name in unknown]
    assert not wrong, "docs/CONFIGURATION.md:\n" + "\n".join(wrong)


def test_every_variable_the_source_names_exists() -> None:
    known = {variable(name) for name in FIELDS} | OTHER_VARIABLES
    stray = {
        f"{path.relative_to(ROOT)}: {name}"
        for path in (ROOT / "backend" / "src").rglob("*.py")
        for name in re.findall(r"\bBUILDLENS_[A-Z0-9_]+\b", path.read_text(encoding="utf-8"))
        if name not in known and not name.startswith(TEST_PREFIX) and not name.endswith("_")
    }
    assert not stray, (
        "not a setting; correct the name, or add it to OTHER_VARIABLES in core/env_file.py if a "
        f"command reads it directly: {sorted(stray)}"
    )
