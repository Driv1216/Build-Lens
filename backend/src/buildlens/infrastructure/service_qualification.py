"""Fixed operator qualification of a signed, inert service-root registration."""

import hashlib
import json
import subprocess
from pathlib import Path
from uuid import UUID, uuid4

from buildlens.application.tools import ToolError
from buildlens.domain.build_verification import VerificationScope
from buildlens.domain.source import digest
from buildlens.infrastructure.build_runtime import load_runtime


def register_qualified_profile(installation: Path, profile: str) -> dict[str, object]:
    """Operator registration requires both real gates on this exact image/helper."""
    from buildlens.infrastructure.build_runtime import read_private

    vm = load_runtime(installation)
    vm.verifier.admit(vm.image, vm.cache)
    proofs: dict[str, str] = {}
    episode_protocol = None
    with vm._capacity():
        for directory in vm.root.iterdir():
            if not directory.is_dir() or len(directory.name) != 32:
                continue
            for name in ("qualification.json", "service-preparation.json"):
                try:
                    record = read_private(directory, name)
                except FileNotFoundError:
                    continue
                if not isinstance(record, dict) or not isinstance(record.get("scope"), dict):
                    continue
                if (
                    record["scope"].get("environment") != vm.environment
                    or record.get("vm_stopped") is not True
                ):
                    continue
                if record.get("status") == "passed" and record.get("mode") in {
                    "supervisor",
                    "browser-gate",
                }:
                    proofs[str(record["mode"])] = str(record["execution"])
                if record.get("status") == "passed_stack_smoke":
                    roots = [r for r in vm.image.manifest.service_roots if r.id == profile]
                    observation = record.get("protected_observation")
                    if (
                        len(roots) == 1
                        and isinstance(observation, dict)
                        and observation.get("profile") == roots[0].descriptor
                    ):
                        proofs["stack"] = str(record["execution"])
                        episode_protocol = observation.get("episode_protocol")
        if set(proofs) != {"supervisor", "browser-gate", "stack"}:
            raise ToolError("BROWSER_PROFILE_QUALIFICATION_INCOMPLETE", "denied")
        registration = {
            "environment": vm.environment,
            "profile": profile,
            "qualified": True,
            "episode_protocol": episode_protocol,
            "proofs": proofs,
        }
        vm._retain(vm.root / "browser-profile.json", registration)
        return registration


def prepare_services(
    installation: Path, profile: str, *, stack_smoke: bool = False
) -> dict[str, object]:
    vm = load_runtime(installation)
    manifest = vm.verifier.admit(vm.image, vm.cache)
    entries = [entry for entry in manifest.service_roots if entry.id == profile]
    if (
        manifest.version != "buildlens-guest-image.v2"
        or manifest.browser_root is None
        or len(entries) != 1
    ):
        raise ToolError("SERVICE_ROOT_NOT_REGISTERED", "denied")
    entry = entries[0]
    if entry.purpose != "qualification_only":
        raise ToolError("SERVICE_QUALIFICATION_SCOPE_INVALID", "denied")
    execution = uuid4()
    identity = digest(
        [
            "template-stack-smoke.v2" if stack_smoke else "service-preparation.v1",
            manifest.fingerprint,
            entry.model_dump(mode="json"),
        ]
    )
    scope = VerificationScope(
        project=UUID(int=0),
        run=execution,
        checkpoint=manifest.fingerprint,
        input_manifest=manifest.fingerprint,
        environment=vm.environment,
        specification=identity,
        material_impact_resolved=False,
    )
    with vm._capacity(), vm.fences.claim(scope, execution) as lease:
        directory = vm.root / execution.hex
        helper = directory / "native-runner"
        vm._copy_helper(helper)
        arguments = [str(helper), "stack-smoke" if stack_smoke else "services-gate"]
        for artifact in (
            manifest.kernel,
            manifest.initramfs,
            manifest.modules,
            manifest.browser_root,
            entry.artifact,
        ):
            arguments.extend(
                (
                    str(installation / "cache" / ("sha256-" + artifact.fingerprint)),
                    artifact.fingerprint,
                )
            )
        arguments.append(entry.descriptor)
        vm._retain(
            vm.root / "active-vm.json",
            {"scope": scope.model_dump(mode="json"), "execution": str(execution)},
        )
        result = subprocess.run(
            arguments,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=145,
            env={"PATH": "/usr/bin:/bin", "TMPDIR": str(directory)},
        )
        if len(result.stdout) > 32768 or len(result.stderr) > 16384:
            raise ToolError("SERVICE_QUALIFICATION_OUTPUT_LIMIT", "integrity_failed")
        values = [json.loads(line) for line in result.stdout.splitlines()]
        stopped = bool(
            values and isinstance(values[-1], dict) and values[-1].get("vm_stopped") is True
        )
        record: dict[str, object] = {
            "identity": identity,
            "scope": scope.model_dump(mode="json"),
            "execution": str(execution),
            "vm_stopped": stopped,
            "exit_code": result.returncode,
            "stdout_digest": hashlib.sha256(result.stdout).hexdigest(),
            "stderr_digest": hashlib.sha256(result.stderr).hexdigest(),
        }
        if stopped:
            lease.observe_stopped()
            (vm.root / "active-vm.json").unlink()
            vm._sync_root()
        else:
            vm._retain(
                directory / "service-preparation.json",
                record | {"status": "physical_recovery_required"},
            )
            raise ToolError("VM_PHYSICAL_STOP_UNCONFIRMED", "integrity_failed")
        if result.returncode != 0:
            vm._retain(directory / "service-preparation.json", record | {"status": "failed"})
            # Raw guest diagnostics remain private; they are never a model projection.
            output = directory / "private-diagnostic.txt"
            output.write_bytes(result.stderr)
            output.chmod(0o600)
            raise ToolError("SERVICE_QUALIFICATION_FAILED", "failed")
        if (
            len(values) != 2
            or values[-1].get(
                "authenticated_service_stack_smoke"
                if stack_smoke
                else "authenticated_service_preparation_gate"
            )
            is not True
        ):
            raise ToolError("SERVICE_QUALIFICATION_REPORT_INVALID", "integrity_failed")
        observation = values[0]
        if (
            not isinstance(observation, dict)
            or observation.get("version")
            != (
                "template09-stack-smoke-gate.v2"
                if stack_smoke
                else "template09-preparation-gate.v1"
            )
            or observation.get("profile") != entry.descriptor
            or observation.get("frontend_build") is not True
            or observation.get("python_imports") is not True
        ):
            raise ToolError("SERVICE_QUALIFICATION_REPORT_INVALID", "integrity_failed")
        if stack_smoke and any(
            observation.get(key) is not True
            for key in (
                "stack_smoke",
                "migrations",
                "authentication",
                "data_operations",
                "frontend_ready",
                "browser_login_view",
                "browser_item_write",
            )
        ):
            raise ToolError("SERVICE_QUALIFICATION_REPORT_INVALID", "integrity_failed")
        status = "passed_stack_smoke" if stack_smoke else "passed_preparation_only"
        record["protected_observation"] = observation
        vm._retain(directory / "service-preparation.json", record | {"status": status})
        return {
            "status": status,
            "execution": str(execution),
            "identity": identity,
            "profile": profile,
            "observation": observation,
            "application_profile_enabled": False,
        }
