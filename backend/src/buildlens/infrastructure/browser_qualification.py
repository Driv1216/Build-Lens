"""Operator-only real-image qualification; this confers no application authority."""

import base64
import hashlib
import json
import os
import stat
import subprocess
from pathlib import Path
from typing import NoReturn
from uuid import UUID, uuid4

from buildlens.application.tools import ToolError
from buildlens.domain.build_verification import VerificationScope
from buildlens.domain.source import digest
from buildlens.infrastructure.build_runtime import _private, load_runtime, read_private
from buildlens.infrastructure.runtime_artifacts import validate_png


def validate_browser_report(report: object) -> tuple[dict[str, object], bytes]:
    """Accept only the measured single-browser qualification's bounded observations."""

    def reject() -> NoReturn:
        raise ToolError("BROWSER_QUALIFICATION_REPORT_INVALID", "integrity_failed")

    if not isinstance(report, dict):
        reject()
    assert isinstance(report, dict)
    if (
        report.get("version") != "browser-renderer-gate.v1"
        or report.get("renderer_isolation") is not True
        or report.get("traffic_confined") is not True
        or report.get("private_pipe") is not True
        or report.get("browser_children_stopped") is not True
        or report.get("network_interfaces") != ["lo"]
    ):
        reject()
    baseline = report.get("browser_baseline_filters")
    renderers = report.get("renderers")
    if (
        type(baseline) is not int
        or baseline < 1
        or not isinstance(renderers, list)
        or not 1 <= len(renderers) <= 16
        or report.get("renderer_count") != len(renderers)
    ):
        reject()
    for renderer in renderers:
        if (
            not isinstance(renderer, dict)
            or type(renderer.get("uid")) is not int
            or renderer.get("uid") != 65533
            or type(renderer.get("capabilities")) is not int
            or renderer.get("capabilities") != 0
            or renderer.get("no_new_privs") is not True
            or type(renderer.get("seccomp")) is not int
            or renderer.get("seccomp") != 2
            or type(renderer.get("filters")) is not int
            or renderer["filters"] <= baseline
        ):
            reject()
    events = report.get("traffic_events")
    if not isinstance(events, list) or not 1 <= len(events) <= 128:
        reject()
    assert isinstance(events, list)
    for url in (
        "http://blocked.guest/pixel",
        "http://blocked.guest/background",
        "http://forbidden.guest/secret",
    ):
        target = hashlib.sha256(url.encode()).hexdigest()
        if not any(
            isinstance(event, dict)
            and event.get("TargetDigest") == target
            and event.get("Status") == 403
            and event.get("Allowed") is False
            for event in events
        ):
            reject()
    if not any(isinstance(e, dict) and e.get("Status") == 502 for e in events):
        reject()
    capture = report.get("capture")
    if (
        not isinstance(capture, dict)
        or capture.get("format") != "png"
        or capture.get("mask_policy") != "private-fields.v1"
        or capture.get("masked_elements") != 1
        or not isinstance(capture.get("data"), str)
        or len(capture["data"]) > 11000
        or not isinstance(capture.get("digest"), str)
    ):
        reject()
    try:
        image = base64.b64decode(capture["data"], validate=True)
    except ValueError:
        reject()
        raise AssertionError("unreachable") from None
    png = validate_png(image, capture["digest"], maximum=8192)
    if (png.width, png.height, png.bytes) != (480, 240, capture.get("bytes")):
        reject()
    sanitized: dict[str, object] = dict(report)
    sanitized["capture"] = {key: value for key, value in capture.items() if key != "data"}
    return sanitized, image


def qualify(installation: Path, browser_bundle: Path) -> dict[str, object]:
    """Use the installation capacity lease and physical-stop fencing for fixed probes.

    No project, repository, command, selector or oracle can be supplied to this gate.
    A missing trusted VM-stop observation retains the installation capacity fence.
    """
    _private(browser_bundle)
    descriptor = read_private(browser_bundle, "browser-root.json")
    if not isinstance(descriptor, dict) or descriptor.get("version") != "browser-root.v1":
        raise ToolError("BROWSER_ROOT_IDENTITY_INVALID", "invalid")
    root = browser_bundle / "browser-root.squashfs"
    fd = os.open(root, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as source:
        observed = os.fstat(source.fileno())
        if (
            not stat.S_ISREG(observed.st_mode)
            or observed.st_uid != os.getuid()
            or observed.st_nlink != 1
            or not 0 < observed.st_size <= 3 * 1024**3
            or observed.st_size != descriptor.get("bytes")
            or hashlib.file_digest(source, "sha256").hexdigest() != descriptor.get("root")
        ):
            raise ToolError("BROWSER_ROOT_IDENTITY_CHANGED", "integrity_failed")
    vm = load_runtime(installation)
    manifest = vm.verifier.admit(vm.image, vm.cache)
    if (
        manifest.browser_root is not None
        and manifest.browser_root.fingerprint != descriptor["root"]
    ):
        raise ToolError("BROWSER_ROOT_IDENTITY_CHANGED", "integrity_failed")
    identity = digest(
        {"image": manifest.fingerprint, "helper": vm.helper_digest, "browser": descriptor}
    )
    receipts = []
    with vm._capacity():
        for mode in ("supervisor", "browser-gate"):
            execution = uuid4()
            scope = VerificationScope(
                project=UUID(int=0),
                run=execution,
                checkpoint=manifest.fingerprint,
                input_manifest=manifest.fingerprint,
                environment=vm.environment,
                specification=digest(["fixed-browser-qualification.v1", mode, identity]),
                material_impact_resolved=False,
            )
            with vm.fences.claim(scope, execution) as lease:
                directory = vm.root / execution.hex
                helper = directory / "native-runner"
                vm._copy_helper(helper)
                arguments = [str(helper), mode]
                for entry in (manifest.kernel, manifest.initramfs, manifest.modules):
                    arguments.extend(
                        (
                            str(installation / "cache" / ("sha256-" + entry.fingerprint)),
                            entry.fingerprint,
                        )
                    )
                if mode == "browser-gate":
                    arguments.extend((str(root), str(descriptor["root"])))
                marker = {"scope": scope.model_dump(mode="json"), "execution": str(execution)}
                vm._retain(vm.root / "active-vm.json", marker)
                result = subprocess.run(
                    arguments,
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    timeout=110,
                    env={"PATH": "/usr/bin:/bin", "TMPDIR": str(directory)},
                )
                if len(result.stdout) > 32768 or len(result.stderr) > 16384:
                    raise ToolError("BROWSER_QUALIFICATION_OUTPUT_LIMIT", "integrity_failed")
                values = [json.loads(line) for line in result.stdout.splitlines()]
                stopped = bool(
                    values and isinstance(values[-1], dict) and values[-1].get("vm_stopped") is True
                )
                record: dict[str, object] = {
                    "mode": mode,
                    "scope": scope.model_dump(mode="json"),
                    "identity": identity,
                    "execution": str(execution),
                    "exit_code": result.returncode,
                    "vm_stopped": stopped,
                    "stdout_digest": hashlib.sha256(result.stdout).hexdigest(),
                    "stderr_digest": hashlib.sha256(result.stderr).hexdigest(),
                }
                if stopped:
                    lease.observe_stopped()
                    (vm.root / "active-vm.json").unlink()
                    vm._sync_root()
                else:
                    vm._retain(
                        directory / "qualification.json",
                        record | {"status": "physical_recovery_required"},
                    )
                    raise ToolError("VM_PHYSICAL_STOP_UNCONFIRMED", "integrity_failed")
                if result.returncode != 0:
                    vm._retain(directory / "qualification.json", record | {"status": "failed"})
                    raise ToolError("BROWSER_QUALIFICATION_FAILED", "failed")
                if mode == "browser-gate":
                    if (
                        len(values) != 2
                        or values[-1].get("authenticated_browser_renderer_gate") is not True
                    ):
                        raise ToolError("BROWSER_QUALIFICATION_REPORT_INVALID", "integrity_failed")
                    report, image = validate_browser_report(values[0])
                    output = os.open(
                        directory / "masked-capture.png",
                        os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW,
                        0o600,
                    )
                    with os.fdopen(output, "wb") as stream:
                        stream.write(image)
                        stream.flush()
                        os.fsync(stream.fileno())
                    record["protected_observation"] = report
                elif (
                    len(values) != 1 or values[0].get("authenticated_supervisor_probe") is not True
                ):
                    raise ToolError("BROWSER_QUALIFICATION_REPORT_INVALID", "integrity_failed")
                vm._retain(directory / "qualification.json", record | {"status": "passed"})
                receipts.append({"execution": str(execution), "mode": mode, "status": "passed"})
    return {
        "status": "component_gate_passed",
        "identity": identity,
        "receipts": receipts,
        "application_profile_enabled": False,
        "native_compatibility_gate": "required_separately",
    }
