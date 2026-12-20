"""Real APFS mutation, non-cooperating writers and process-crash placement recovery."""

import multiprocessing
import os
import subprocess
import sys
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from buildlens.application.tools import ToolError
from buildlens.domain.build_verification import VerificationReport, VerificationScope
from buildlens.domain.build_verification_session import VerificationSession
from buildlens.domain.build_workspace import Checkpoint, File
from buildlens.domain.source import digest
from buildlens.infrastructure import build_checkout
from buildlens.infrastructure.build_checkout import CheckoutApplication
from tests.unit.test_build_runs import setup_service

pytestmark = pytest.mark.skipif(sys.platform != "darwin", reason="APFS application contract")


def fixture(tmp_path: Path):  # type: ignore[no-untyped-def]
    _, initial, _, baseline = setup_service(tmp_path)
    root = tmp_path / "checkout"
    root.mkdir()
    (root / "src").mkdir()
    (root / "src/main.py").write_bytes(baseline.files["src/main.py"].content)
    subprocess.run(["/usr/bin/git", "init", "-q", str(root)], check=True)
    candidate = Checkpoint.from_files({"src/main.py": File(b"x = 2\n")})
    state = initial.changed(status="ready_for_verification", checkpoint=candidate.fingerprint)
    scope = VerificationScope(
        project=state.grant.project,
        run=state.grant.run,
        checkpoint=candidate.fingerprint,
        input_manifest=candidate.fingerprint,
        environment="a" * 64,
        specification="b" * 64,
        material_impact_resolved=True,
    )
    verification = VerificationSession(
        id=uuid4(),
        project=state.grant.project,
        run=state.grant.run,
        build_generation=state.generation,
        scope=scope,
        obligations=(),
        checks=(),
        status="complete",
        report=VerificationReport(scope=scope, status="verified", obligations=()),
    )
    application = CheckoutApplication(tmp_path, root)
    preview = application.preview(state, baseline, candidate, verification)
    return application, candidate, preview, root


def test_apply_retains_displaced_inode_and_never_writes_index(tmp_path: Path) -> None:
    application, candidate, preview, root = fixture(tmp_path)
    before = (root / "src/main.py").stat()
    original = os.open(root / "src/main.py", os.O_RDWR)
    try:
        execution = uuid4()
        result = application.apply(
            execution, preview, candidate, preview["confirmation"], True, lambda: True
        )
        assert result["status"] == "applied_under_quiescence"
        assert (root / "src/main.py").read_bytes() == b"x = 2\n"
        retained = Path(result["retained_versions"]) / "version-0"
        assert retained.stat().st_ino == before.st_ino
        assert not (root / ".git/index").exists()
        os.pwrite(original, b"developer late edit\n", 0)
        assert retained.read_bytes() == b"developer late edit\n"
        recovered = application.recover(execution, digest(result), lambda: True)
        assert recovered["status"] == "recovery_required"
        assert (root / "src/main.py").read_bytes() == b"x = 2\n"
    finally:
        os.close(original)


def test_external_change_and_unsupported_metadata_fail_without_overwrite(tmp_path: Path) -> None:
    application, candidate, preview, root = fixture(tmp_path)
    (root / "src/main.py").write_bytes(b"developer edit\n")
    execution = uuid4()
    with pytest.raises(ToolError, match="APPLICATION_CONCURRENT_CHANGE"):
        application.apply(
            execution, preview, candidate, preview["confirmation"], True, lambda: True
        )
    assert (root / "src/main.py").read_bytes() == b"developer edit\n"
    journal = application.inspect(execution)
    assert journal["status"] == "recovery_required"
    assert (
        application.recover(execution, digest(journal), lambda: True)["status"]
        == "recovery_required"
    )
    subprocess.run(
        ["/usr/bin/xattr", "-w", "com.buildlens.test", "preserve", str(root / "src/main.py")],
        check=True,
    )
    with build_checkout._parent(root, "src/main.py") as (parent, leaf, _):
        with pytest.raises(ToolError, match="EXTENDED_METADATA"):
            build_checkout._identity(parent, leaf)
    assert (
        subprocess.check_output(
            ["/usr/bin/xattr", "-p", "com.buildlens.test", str(root / "src/main.py")]
        ).strip()
        == b"preserve"
    )


def test_crash_after_atomic_swap_recovers_from_durable_intent(tmp_path: Path) -> None:
    application, candidate, preview, root = fixture(tmp_path)
    execution = uuid4()

    def worker() -> None:
        save = build_checkout._save

        def crash(root: Path, payload: dict[str, Any]) -> None:
            if any(step.get("done") for step in payload["steps"]):
                os._exit(73)
            save(root, payload)

        build_checkout._save = crash
        application.apply(
            execution, preview, candidate, preview["confirmation"], True, lambda: True
        )

    child = multiprocessing.get_context("fork").Process(target=worker)
    child.start()
    child.join(15)
    assert child.exitcode == 73
    interrupted = application.inspect(execution)
    assert interrupted["steps"][0]["intent"] and not interrupted["steps"][0]["done"]
    result = application.recover(execution, digest(interrupted), lambda: True)
    assert result["status"] == "applied_under_quiescence"
    assert (root / "src/main.py").read_bytes() == b"x = 2\n"
    assert (Path(result["retained_versions"]) / "version-0").read_bytes() == b"x = 1\n"
