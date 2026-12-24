"""Quoted-text edits, default path protection and next steps."""

import pytest
from pydantic import ValidationError

from buildlens.domain.build_protected import protected_by_default
from buildlens.domain.build_run import WriteScope
from buildlens.domain.build_workspace import (
    Checkpoint,
    EditBatch,
    EditBatchV2,
    EditRejected,
    File,
    apply_batch,
)

TEXT = b"def a():\n    return 1\n\n\ndef b():\n    return 1\n"
SCOPE = WriteScope(directories=("src",), effects=("create", "replace", "delete", "rename"))


def tree(content: bytes = TEXT, **more: bytes) -> Checkpoint:
    files = {"src/main.py": File(content, True)}
    return Checkpoint.from_files(files | {f"src/{k}.py": File(v) for k, v in more.items()})


def batch(checkpoint: Checkpoint, *operations: dict[str, object]) -> EditBatchV2:
    completed = [
        {
            "path": "src/main.py",
            **({} if item["effect"] == "create" else {"expected_blob": blob(checkpoint)}),
            **item,
        }
        for item in operations
    ]
    result: EditBatchV2 = EditBatchV2.model_validate(
        {
            "contract": "build-edit.v2",
            "checkpoint": checkpoint.fingerprint,
            "operations": completed,
        }
    )
    return result


def blob(checkpoint: Checkpoint, path: str = "src/main.py") -> str:
    return checkpoint.files[path].fingerprint


def replace(old: str, new: str, line: int | None = None) -> dict[str, object]:
    return {"effect": "replace_text", "old": old, "new": new, "start_line": line}


def apply(checkpoint: Checkpoint, *operations: dict[str, object]) -> Checkpoint:
    return apply_batch(checkpoint, batch(checkpoint, *operations), SCOPE.edits())


def refused(checkpoint: Checkpoint, *operations: dict[str, object]) -> EditRejected:
    with pytest.raises(EditRejected) as raised:
        apply(checkpoint, *operations)
    rejection: EditRejected = raised.value
    return rejection


def test_several_edits_to_one_file_all_refer_to_the_original() -> None:
    base = tree()
    result = apply(
        base,
        replace("    return 1\n", "    return 22222\n", 6),
        replace("def a():", "def alpha():"),
        replace("    return 1\n", "    return 3\n", 2),
    )
    file = result.files["src/main.py"]
    assert file.content == b"def alpha():\n    return 3\n\n\ndef b():\n    return 22222\n"
    assert file.executable
    moved = apply(
        base,
        replace("def a():", "def c():"),
        {"effect": "rename", "destination": "src/moved.py"},
    )
    assert list(moved.files) == ["src/moved.py"]
    assert moved.files["src/moved.py"].content.startswith(b"def c():")


def test_rejections_say_where_to_look() -> None:
    base = tree()
    ambiguous = refused(base, replace("return 1", "return 2"))
    assert (ambiguous.code, ambiguous.detail["lines"]) == ("ANCHOR_AMBIGUOUS", [2, 6])
    assert refused(base, replace("return 1", "return 2", 3)).code == "ANCHOR_AMBIGUOUS"
    missing = refused(base, replace("def a():\n  return 1", "x"))
    assert missing.code == "ANCHOR_MISSING" and missing.detail["whitespace_differs"] is True
    assert refused(base, replace("nowhere", "x")).detail["whitespace_differs"] is False
    overlap = refused(base, replace("def a():\n", ""), replace("a():\n    return", "b"))
    assert (overlap.code, overlap.detail["line"]) == ("EDITS_OVERLAP", 1)
    stale = refused(base, {**replace("def a", "def c"), "expected_blob": "0" * 64})
    assert (stale.code, stale.detail["blob"]) == ("STALE_PREIMAGE", blob(base))
    conflict = refused(base, replace("def a", "def c"), {"effect": "delete"})
    assert conflict.code == "EDITS_CONFLICT"
    exists = refused(base, {"effect": "create", "text": ""})
    assert exists.code == "DESTINATION_EXISTS"
    denied = refused(base, {"effect": "create", "path": "other.py", "text": ""})
    assert denied.code == "EDIT_SCOPE_DENIED" and denied.detail["path"] == "other.py"


def test_a_unique_quote_needs_no_line_and_touching_edits_are_separate() -> None:
    base = tree(b"abcabX\n")
    # Overlapping occurrences are all counted.
    assert refused(tree(b"aaa\n"), replace("aa", "b")).detail["matches"] == 2
    result = apply(base, replace("abc", "1", 9), replace("abX", "2"))
    assert result.files["src/main.py"].content == b"12\n"


def test_line_endings_and_final_newline_are_preserved() -> None:
    crlf = tree(b"one\r\ntwo\r\nthree")
    result = apply(crlf, replace("one\ntwo\n", "1\n2\n"))
    assert result.files["src/main.py"].content == b"1\r\n2\r\nthree"
    mixed = tree(b"one\r\ntwo\nthree\n")
    assert refused(mixed, replace("one\ntwo", "x")).code == "ANCHOR_MISSING"
    kept = apply(mixed, replace("one\r\ntwo", "x"))
    assert kept.files["src/main.py"].content == b"x\nthree\n"


def test_v1_batches_keep_their_own_shape() -> None:
    base = tree()
    payload = {
        "checkpoint": base.fingerprint,
        "operations": [
            {
                "effect": "replace",
                "path": "src/main.py",
                "expected_blob": blob(base),
                "start": 4,
                "old": "a",
                "text": "z",
            }
        ],
    }
    result = apply_batch(base, EditBatch.model_validate(payload), SCOPE.edits())
    assert result.files["src/main.py"].content.startswith(b"def z():")
    with pytest.raises(ValidationError):
        EditBatchV2.model_validate({**payload, "contract": "build-edit.v2"})


@pytest.mark.parametrize(
    "path",
    [
        ".github/workflows/ci.yml",
        ".GitHub/Workflows/ci.yml",
        ".husky/pre-commit",
        "packages/web/.husky/pre-push",
        ".envrc",
        "services/api/.envrc",
        ".gitlab-ci.yml",
        "Jenkinsfile",
        ".pre-commit-config.yaml",
        ".vscode/tasks.json",
    ],
)
def test_paths_that_run_unreviewed_are_protected_by_default(path: str) -> None:
    assert protected_by_default(path)
    everywhere = WriteScope(paths=(path,), directories=(path.split("/")[0],), effects=("create",))
    assert not everywhere.edits().permits(path, "create")
    lifted = everywhere.model_copy(update={"unprotected": (path,)})
    assert lifted.edits().permits(path, "create")
    owner = lifted.model_copy(update={"protected": (path,)})
    assert not owner.edits().permits(path, "create")


def test_ordinary_source_is_not_protected_and_exceptions_must_be_meaningful() -> None:
    for path in ("Makefile", "conftest.py", "package.json", ".github/ISSUE_TEMPLATE.md", "src/a"):
        assert not protected_by_default(path)
    assert "unprotected" not in SCOPE.model_dump(mode="json")
    with pytest.raises(ValidationError, match="protected by default"):
        WriteScope(effects=("create",), unprotected=("src",))
