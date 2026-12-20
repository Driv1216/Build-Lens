from pathlib import Path
from uuid import uuid4

import pytest

from buildlens.application.tools import ToolError
from buildlens.domain.build_verification import VerificationScope
from buildlens.infrastructure.build_execution_fence import ExecutionFences


def scope() -> VerificationScope:
    return VerificationScope(
        project=uuid4(),
        run=uuid4(),
        checkpoint="a" * 64,
        input_manifest="a" * 64,
        environment="b" * 64,
        specification="c" * 64,
        material_impact_resolved=True,
    )


def test_recovery_before_worker_start_persistently_prevents_late_admission(tmp_path: Path) -> None:
    tmp_path.chmod(0o700)
    state, execution = scope(), uuid4()
    assert ExecutionFences(tmp_path).fence(state, execution)
    with pytest.raises(ToolError, match="EXECUTION_FENCED"):
        with ExecutionFences(tmp_path).claim(state, execution):
            pytest.fail("A recovered worker started physical execution")


def test_live_lease_requires_observed_stop_and_revocation_reaches_supervisor(
    tmp_path: Path,
) -> None:
    tmp_path.chmod(0o700)
    fences, state, execution = ExecutionFences(tmp_path), scope(), uuid4()
    with fences.claim(state, execution) as lease:
        assert not fences.fence(state, execution)
        assert lease.revoked()
        with pytest.raises(ToolError, match="EXECUTION_ALREADY_ACTIVE"):
            with fences.claim(state, execution):
                pytest.fail("A duplicate worker obtained the same execution")
        lease.observe_stopped()
        assert not fences.fence(state, execution)
    assert ExecutionFences(tmp_path).fence(state, execution)


def test_disappeared_worker_without_stop_evidence_remains_uncertain(tmp_path: Path) -> None:
    tmp_path.chmod(0o700)
    state, execution = scope(), uuid4()
    with pytest.raises(RuntimeError, match="helper disappeared"):
        with ExecutionFences(tmp_path).claim(state, execution):
            raise RuntimeError("helper disappeared")
    assert not ExecutionFences(tmp_path).fence(state, execution)
    with pytest.raises(ToolError, match="EXECUTION_FENCED"):
        with ExecutionFences(tmp_path).claim(state, execution):
            pytest.fail("Uncertain physical execution was restarted")


def test_execution_identity_cannot_be_rebound_and_unsafe_store_is_rejected(tmp_path: Path) -> None:
    tmp_path.chmod(0o700)
    state, execution = scope(), uuid4()
    assert ExecutionFences(tmp_path).fence(state, execution)
    with pytest.raises(ToolError, match="EXECUTION_STATE_CONFLICT"):
        ExecutionFences(tmp_path).fence(scope(), execution)
    tmp_path.chmod(0o755)
    with pytest.raises(ToolError, match="EXECUTION_STORE_UNSAFE"):
        ExecutionFences(tmp_path).fence(state, uuid4())


def test_uncertain_vm_blocks_new_capacity_and_unrelated_recovery_cannot_clear_it(
    tmp_path: Path,
) -> None:
    from buildlens.infrastructure.build_vm import NativeVM

    tmp_path.chmod(0o700)
    state, execution = scope(), uuid4()
    vm = NativeVM.__new__(NativeVM)
    vm.root, vm.fences = tmp_path, ExecutionFences(tmp_path)
    NativeVM._retain(
        tmp_path / "active-vm.json",
        {
            "scope": state.model_dump(mode="json"),
            "execution": str(execution),
        },
    )
    with pytest.raises(ToolError, match="EXECUTION_STOP_UNCONFIRMED"):
        with vm.fences.claim(state, execution):
            pass  # Simulates a disappeared worker with no observed VM shutdown.
    assert not vm.fence(state, execution)
    assert vm.fence(state, uuid4())  # A different, never-started job is safely fenced.
    with pytest.raises(ToolError, match="VM_PHYSICAL_RECOVERY_REQUIRED"):
        with vm._capacity():
            pytest.fail("Uncertain VM ownership must prevent another allocation")
    assert (tmp_path / "active-vm.json").exists()
