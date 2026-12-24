"""Process death at every journal, directory and rename step, then a previewed recovery."""

import multiprocessing
import os
import subprocess
import sys
from collections.abc import Callable
from functools import partial
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest

from buildlens.application.tools import ToolError
from buildlens.domain.build_run import WriteScope
from buildlens.domain.build_verification import VerificationReport, VerificationScope
from buildlens.domain.build_verification_session import VerificationSession
from buildlens.domain.build_workspace import Checkpoint, File
from buildlens.domain.source import digest
from buildlens.infrastructure import build_checkout
from buildlens.infrastructure.build_checkout import CheckoutApplication
from tests.unit.test_build_runs import setup_service

pytestmark = pytest.mark.skipif(sys.platform != "darwin", reason="APFS application contract")

BEFORE = {"src/main.py": File(b"x = 1\n"), "src/old.py": File(b"old\n", True)}
AFTER = {
    "src/main.py": File(b"x = 2\n"),
    "src/new/deep/a.py": File(b"a\n"),
    "src/new/b.py": File(b"b\n"),
}
HOOKS = ("_save", "_rename", "_mkdir", "_rmdir")


class Case:
    def __init__(self, directory: Path) -> None:
        directory.mkdir()
        self.root = directory / "checkout"
        for name, file in BEFORE.items():
            target = self.root / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(file.content)
            target.chmod(0o755 if file.executable else 0o644)
        subprocess.run(["/usr/bin/git", "init", "-q", str(self.root)], check=True)
        (directory / "setup").mkdir()
        _, initial, _, _ = setup_service(directory / "setup")
        baseline = Checkpoint.from_files(BEFORE)
        self.candidate = Checkpoint.from_files(AFTER)
        scope = WriteScope(directories=("src",), effects=("create", "replace", "delete"))
        self.state = initial.changed(
            status="ready_for_verification",
            checkpoint=self.candidate.fingerprint,
            grant=initial.grant.model_copy(
                update={"scope": scope, "baseline": baseline.fingerprint}
            ),
        )
        checked = VerificationScope(
            project=self.state.grant.project,
            run=self.state.grant.run,
            checkpoint=self.candidate.fingerprint,
            input_manifest=self.candidate.fingerprint,
            environment="a" * 64,
            specification="b" * 64,
            material_impact_resolved=True,
        )
        session = VerificationSession(
            id=uuid4(),
            project=self.state.grant.project,
            run=self.state.grant.run,
            build_generation=self.state.generation,
            scope=checked,
            obligations=(),
            checks=(),
            status="complete",
            report=VerificationReport(scope=checked, status="verified", obligations=()),
        )
        self.application = CheckoutApplication(directory, self.root)
        self.preview = self.application.preview(self.state, baseline, self.candidate, session)
        self.execution = uuid4()

    def apply(self) -> dict[str, Any]:
        return self.application.apply(
            self.execution,
            self.preview,
            self.candidate,
            self.preview["confirmation"],
            True,
            lambda: True,
        )

    def tree(self) -> dict[str, File]:
        return {
            str(path.relative_to(self.root)): File(
                path.read_bytes(), bool(path.stat().st_mode & 0o111)
            )
            for path in self.root.rglob("*")
            if path.is_file() and ".git" not in path.relative_to(self.root).parts
        }

    def recover(self, action: Any, execution: UUID | None = None) -> dict[str, Any]:
        preview = self.application.recovery_preview(self.execution, action, self.candidate)
        return self.application.recover_partial(
            execution or uuid4(),
            preview,
            self.candidate,
            preview["confirmation"],
            True,
            lambda: True,
        )


def dies(work: Callable[[], object], call: int, after: bool) -> bool:
    """Run ``work`` in a child that dies at the numbered durable step. False if it finished."""

    def child() -> None:
        count = 0

        def wrap(original: Callable[..., None]) -> Callable[..., None]:
            def hooked(*arguments: Any) -> None:
                nonlocal count
                count += 1
                if count == call and not after:
                    os._exit(73)
                original(*arguments)
                if count == call:
                    os._exit(73)

            return hooked

        for name in HOOKS:
            setattr(build_checkout, name, wrap(getattr(build_checkout, name)))
        work()
        os._exit(0)

    process = multiprocessing.get_context("fork").Process(target=child)
    process.start()
    process.join(30)
    assert process.exitcode in {0, 73}
    return process.exitcode == 73


@pytest.mark.parametrize("after", [False, True])
@pytest.mark.parametrize("action", ["complete", "restore"])
def test_every_interrupted_application_can_be_completed_or_restored(
    tmp_path: Path, action: str, after: bool
) -> None:
    for call in range(1, 60):
        case = Case(tmp_path / str(call))
        if not dies(case.apply, call, after):
            break
        try:
            journal = case.application.inspect(case.execution)
        except FileNotFoundError:
            # Nothing was recorded, so nothing was changed and the same request may start.
            assert case.tree() == BEFORE
            assert case.apply()["status"] == "applied_under_quiescence"
            continue
        observed = case.application.recover(case.execution, digest(journal), lambda: True)
        if observed["status"] == "applied_under_quiescence":
            assert case.tree() == AFTER
            continue
        result = case.recover(action)
        assert result["recoveries"][-1]["skipped"] == []
        assert result["status"] == (
            "applied_under_quiescence" if action == "complete" else "restored"
        )
        assert case.tree() == (AFTER if action == "complete" else BEFORE)
        # A directory whose creation was never recorded is left alone, not guessed at.
        assert action == "complete" or not (case.root / "src/new/deep").exists() or call < 12
        with pytest.raises(ToolError, match="APPLICATION_RECOVERY_NOT_REQUIRED"):
            case.application.recovery_preview(case.execution, "restore", case.candidate)
    else:
        pytest.fail("the application never finished")
    assert call > 15


@pytest.mark.parametrize("after", [False, True])
def test_an_interrupted_recovery_can_itself_be_recovered(tmp_path: Path, after: bool) -> None:
    for call in range(1, 60):
        case = Case(tmp_path / str(call))
        assert dies(case.apply, 17, True)
        assert case.tree() not in (BEFORE, AFTER)
        if not dies(partial(case.recover, "restore"), call, after):
            break
        if case.application.inspect(case.execution)["status"] != "restored":
            case.recover("restore")
        assert case.tree() == BEFORE
    else:
        pytest.fail("the recovery never finished")


def test_recovery_skips_and_reports_a_file_someone_else_changed(tmp_path: Path) -> None:
    case = Case(tmp_path / "case")
    assert dies(case.apply, 17, True)
    (case.root / "src/main.py").write_bytes(b"developer\n")
    result = case.recover("restore")
    assert result["status"] == "recovery_required"
    assert result["recoveries"][-1]["skipped"] == [
        {"path": "src/main.py", "reason": "CONTENT_CHANGED_BY_SOMEONE_ELSE"}
    ]
    assert (case.root / "src/main.py").read_bytes() == b"developer\n"
    assert {**case.tree(), "src/main.py": BEFORE["src/main.py"]} == BEFORE


def test_restore_keeps_a_created_directory_that_gained_another_file(tmp_path: Path) -> None:
    case = Case(tmp_path / "case")
    assert dies(case.apply, 17, True)
    (case.root / "src/new/deep/mine.txt").write_bytes(b"mine\n")
    result = case.recover("restore")
    assert result["status"] == "restored"
    assert {
        item["path"]: item["result"] for item in result["recoveries"][-1]["removed_directories"]
    } == {"src/new/deep": "not_empty", "src/new": "not_empty"}
    assert case.tree() == {**BEFORE, "src/new/deep/mine.txt": File(b"mine\n")}


def test_changed_acceptance_and_a_blocking_parent_fail_before_mutation(tmp_path: Path) -> None:
    case = Case(tmp_path / "case")
    (case.root / "src/new").write_bytes(b"a file where a directory is needed\n")
    with pytest.raises(ToolError):
        case.apply()
    assert case.tree() == {**BEFORE, "src/new": File(b"a file where a directory is needed\n")}
