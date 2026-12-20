"""Real cancellation confirms stop and cannot redispatch the same execution identity."""

import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from time import monotonic, sleep
from uuid import uuid4

import pytest

from buildlens.application.tools import ToolError, Work
from buildlens.domain.build_execution import GuestJob
from buildlens.domain.build_verification import VerificationScope
from buildlens.domain.build_workspace import Checkpoint, File
from buildlens.domain.source import digest
from buildlens.infrastructure.build_runtime import load_runtime

pytestmark = pytest.mark.integration


def test_real_vm_cancellation_retains_exact_identity_and_confirms_stop() -> None:
    configured = os.getenv("BUILDLENS_TEST_NATIVE_RUNTIME")
    if not configured:
        pytest.skip("Requires the qualified native installation")
    assert configured is not None
    vm = load_runtime(Path(configured))
    tree = Checkpoint.from_files({"main.py": File(b"import time\ntime.sleep(25)\n")})
    job = GuestJob(recipe="python_script", target="main.py", seconds=30)
    scope = VerificationScope(
        project=uuid4(),
        run=uuid4(),
        checkpoint=tree.fingerprint,
        input_manifest=tree.fingerprint,
        environment=vm.environment,
        specification=digest(job.model_dump(mode="json")),
        material_impact_resolved=False,
    )
    execution = uuid4()
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(vm.execute, scope, execution, tree, job, Work(monotonic() + 50))
        deadline = monotonic() + 20
        while not (vm.root / execution.hex / "started").exists():
            assert monotonic() < deadline and not future.done()
            sleep(0.05)
        sleep(3)
        vm.fence(scope, execution)
        observed = future.result(timeout=35)
    assert observed["vm_stopped"] is True
    assert observed["outcome"] == "cancelled"
    assert vm.fence(scope, execution) is True
    assert not (vm.root / "active-vm.json").exists()
    # Replay either reopens the immutable result or refuses admission; it never launches a VM.
    before = (vm.root / execution.hex / "started").stat().st_mtime_ns
    try:
        replay = vm.execute(scope, execution, tree, job, Work(monotonic() + 5))
        assert replay == observed
    except ToolError:
        pass
    assert (vm.root / execution.hex / "started").stat().st_mtime_ns == before


def test_real_single_input_intervention_uses_the_updated_exact_traffic_envelope() -> None:
    from buildlens.application.runtime_reproduction import input_intervention, read_observation
    from buildlens.domain.eligibility import exclusion_reason
    from tests.integration.test_frozen_browser_workflow import representative_job

    configured, source = (
        os.getenv("BUILDLENS_TEST_NATIVE_RUNTIME"),
        os.getenv("BUILDLENS_TEST_SERVICE_SOURCE"),
    )
    if not configured or not source:
        pytest.skip("Requires the qualified image and exact representative source")
    assert configured is not None and source is not None
    root = Path(source)
    files = {
        p.relative_to(root).as_posix(): File(p.read_bytes(), bool(p.stat().st_mode & 0o111))
        for role in ("backend", "frontend")
        for p in (root / role).rglob("*")
        if p.is_file()
        and not p.is_symlink()
        and not exclusion_reason(p.relative_to(root).as_posix(), False)
    }
    path = "frontend/src/components/Items/columns.tsx"
    raw = files[path].content
    files[path] = File(raw.replace(b"{row.original.title}", b"{row.original.title.toLowerCase()}"))
    tree = Checkpoint.from_files(files)
    job = input_intervention(representative_job(), "description", "Short scoped value")
    vm = load_runtime(Path(configured))
    execution = uuid4()
    scope = VerificationScope(
        project=uuid4(),
        run=uuid4(),
        checkpoint=tree.fingerprint,
        input_manifest=tree.fingerprint,
        environment=vm.environment,
        specification=digest(["diagnostic.v1", job.fingerprint]),
        material_impact_resolved=False,
    )
    result = vm.execute(scope, execution, tree, job, Work(monotonic() + 120))
    observed = read_observation(job, result)
    assert observed["values"]["visible"] == "frozen scenario item"
    assert observed["values"]["adjacent"] == "Short scoped value"
    assert result["vm_stopped"] is True
