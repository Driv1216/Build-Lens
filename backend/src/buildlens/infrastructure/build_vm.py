"""Measured native helper execution, sealed inputs, cancellation and physical-stop fencing."""

import base64
import fcntl
import hashlib
import json
import os
import selectors
import shutil
import stat
import subprocess
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from time import monotonic
from uuid import UUID, uuid5

from buildlens.application.tools import ToolError, Work
from buildlens.domain.build_budget import VMBudget
from buildlens.domain.build_environment import SignedGuestImage
from buildlens.domain.build_execution import GuestJob
from buildlens.domain.build_verification import ExecutionReceipt, VerificationScope
from buildlens.domain.build_workspace import Checkpoint
from buildlens.domain.runtime_exploration import ServiceJob
from buildlens.domain.source import digest
from buildlens.infrastructure.build_artifacts import ArtifactCache
from buildlens.infrastructure.build_execution_fence import ExecutionFences
from buildlens.infrastructure.build_images import ImageVerifier
from buildlens.infrastructure.build_job_bundle import assemble


class NativeVM:
    def __init__(
        self,
        root: Path,
        helper: Path,
        helper_digest: str,
        image: SignedGuestImage,
        roots: dict[str, bytes],
        runtime_contract: str,
        cache: ArtifactCache,
    ) -> None:
        self.root, self.helper, self.helper_digest = root, helper, helper_digest
        self.image, self.cache = image, cache
        self.verifier = ImageVerifier(roots, runtime_contract)
        self._qualification_job: str | None = None
        self.fences = ExecutionFences(root)

    @property
    def environment(self) -> str:
        result: str = digest(
            {"image": self.image.manifest.fingerprint, "helper": self.helper_digest}
        )
        return result

    @property
    def resources(self) -> VMBudget:
        return self.image.manifest.policy.resources

    def admit_service(self, job: ServiceJob) -> None:
        from buildlens.infrastructure.build_runtime import read_private

        entries = [r for r in self.image.manifest.service_roots if r.id == job.profile]
        try:
            registration = read_private(self.root, "browser-profile.json")
        except FileNotFoundError:
            registration = None
        if (
            self.image.manifest.browser_root is None
            or len(entries) != 1
            or not isinstance(registration, dict)
            or registration.get("environment") != self.environment
            or registration.get("profile") != job.profile
            or registration.get("qualified") is not True
        ):
            raise ToolError("BROWSER_PROFILE_NOT_QUALIFIED", "unavailable")

        if job.scenario.visual and job.fingerprint != getattr(self, "_qualification_job", None):
            registration = self._visual_profile()
            if (
                registration.get("visual_protocol") != "visual-capture.v1"
                or registration.get("visual_qualified") is not True
                or type(registration.get("visual_attempt_seconds")) is not int
                or not 1 <= int(str(registration["visual_attempt_seconds"])) <= 150
            ):
                raise ToolError("VISUAL_PROFILE_NOT_QUALIFIED", "unavailable")
        if (
            job.scenario.exploration is not None
            or job.scenario.observation_mode != "standard"
            or job.scenario.capture
            or any(a.kind in {"http", "console", "network"} for a in job.scenario.actions)
        ):
            if registration.get("episode_protocol") != "browser-discrimination.v1":
                raise ToolError("BROWSER_EPISODE_IMAGE_UPGRADE_REQUIRED", "unavailable")
        if job.scenario.exploration is not None:
            from datetime import UTC, datetime

            if datetime.now(UTC) >= job.scenario.exploration.expires_at:
                raise ToolError("EXPLORATION_GRANT_EXPIRED", "denied")

    def _visual_profile(self) -> dict[str, object]:
        from buildlens.infrastructure.build_runtime import read_private

        try:
            registration = read_private(self.root, "visual-profile.json")
        except FileNotFoundError:
            raise ToolError("VISUAL_PROFILE_NOT_QUALIFIED", "unavailable") from None
        if (
            not isinstance(registration, dict)
            or registration.get("environment") != self.environment
        ):
            raise ToolError("VISUAL_PROFILE_NOT_QUALIFIED", "unavailable")
        return registration

    def visual_seconds(self) -> int:
        return int(str(self._visual_profile()["visual_attempt_seconds"]))

    def fence(self, scope: VerificationScope, execution: UUID) -> bool:
        stopped: bool = self.fences.fence(scope, execution)
        if stopped:
            from buildlens.infrastructure.build_runtime import read_private

            try:
                active = read_private(self.root, "active-vm.json")
            except FileNotFoundError:
                active = None
            if isinstance(active, dict) and active == {
                "scope": scope.model_dump(mode="json"),
                "execution": str(execution),
            }:
                (self.root / "active-vm.json").unlink()
                self._sync_root()
        return stopped

    def execute(
        self,
        scope: VerificationScope,
        execution: UUID,
        tree: Checkpoint,
        job: GuestJob | ServiceJob,
        work: Work,
        cancelled: Callable[[], bool] = lambda: False,
    ) -> dict[str, object]:
        with self._capacity():
            return self._execute(scope, execution, tree, job, work, cancelled)

    @contextmanager
    def _capacity(self) -> Iterator[None]:
        descriptor = os.open(self.root / "capacity", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        try:
            info = os.fstat(descriptor)
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_uid != os.getuid()
                or info.st_mode & 0o077
                or info.st_nlink != 1
            ):
                raise ToolError("VM_CAPACITY_STORE_UNSAFE", "denied")
            try:
                fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise ToolError("VM_CAPACITY_BUSY", "busy") from None
            try:
                if os.path.lexists(self.root / "active-vm.json"):
                    raise ToolError("VM_PHYSICAL_RECOVERY_REQUIRED", "busy")
                yield
            finally:
                fcntl.flock(descriptor, fcntl.LOCK_UN)
        finally:
            os.close(descriptor)

    def _execute(
        self,
        scope: VerificationScope,
        execution: UUID,
        tree: Checkpoint,
        job: GuestJob | ServiceJob,
        work: Work,
        cancelled: Callable[[], bool],
    ) -> dict[str, object]:
        if tree.fingerprint != scope.checkpoint or scope.input_manifest != tree.fingerprint:
            raise ToolError("VM_INPUT_SCOPE_CHANGED", "conflict")
        if scope.environment != self.environment:
            raise ToolError("VM_ENVIRONMENT_CHANGED", "conflict")
        manifest = self.verifier.admit(self.image, self.cache)
        service = None
        if isinstance(job, ServiceJob):
            self.admit_service(job)
            service = next(r for r in manifest.service_roots if r.id == job.profile)
        with self.fences.claim(scope, execution) as lease:
            directory = self.root / execution.hex
            launched = False
            stopped = False
            capacity_marked = False
            try:
                helper = directory / "native-runner"
                self._copy_helper(helper)
                files: list[str] = []
                for name, entry in (("kernel", manifest.kernel), ("modules", manifest.modules)):
                    destination = directory / name
                    with self.cache.open(entry) as source, destination.open("xb") as output:
                        shutil.copyfileobj(source, output, 1024**2)
                        output.flush()
                        os.fsync(output.fileno())
                    destination.chmod(0o400)
                    files.extend((str(destination), entry.fingerprint))
                image = directory / "input-initramfs"
                with self.cache.open(manifest.initramfs) as source, image.open("xb") as output:
                    assemble(
                        source,
                        output,
                        tree,
                        job,
                        memory_mib=max(128, min(16384, manifest.policy.resources.memory_mib // 2)),
                        cpus=manifest.policy.resources.vcpus,
                    )
                image.chmod(0o400)
                with image.open("rb") as source:
                    image_digest = hashlib.file_digest(source, "sha256").hexdigest()
                seconds = min(job.seconds, max(1, int(work.remaining())))
                config = {
                    "input_manifest": scope.input_manifest,
                    "environment": scope.environment,
                    "timeout": seconds,
                    "output_bytes": job.output_bytes,
                    "vcpus": manifest.policy.resources.vcpus,
                    "memory_mib": manifest.policy.resources.memory_mib,
                    "cancel_path": str(directory / "revoked"),
                }
                if service is not None and isinstance(job, ServiceJob):
                    config["service_profile"] = service.descriptor
                    if job.scenario.visual:
                        config["visual_protocol"] = job.scenario.visual.version
                    # Frozen actions are committed individually before the VM can
                    # dispatch any of them. The protected guest journals evidence-based
                    # selection before dispatch; losing that journal leaves the attempt uncertain.
                    actions = list(job.scenario.actions)
                    if job.scenario.exploration:
                        actions.extend(probe.action for probe in job.scenario.exploration.probes)
                    for action in actions:
                        self._retain(
                            directory / ("action-" + action.id + ".json"),
                            {
                                "id": str(uuid5(execution, action.id)),
                                "execution": str(execution),
                                "scope": scope.model_dump(mode="json"),
                                "action": action.model_dump(mode="json"),
                                "status": "intent",
                            },
                        )
                config_path = directory / "native-config.json"
                with config_path.open("x") as output:
                    json.dump(config, output, sort_keys=True)
                    output.flush()
                    os.fsync(output.fileno())
                config_path.chmod(0o600)
                work.remaining()
                if lease.revoked():
                    raise ToolError("EXECUTION_FENCED", "cancelled")
                self._retain(
                    self.root / "active-vm.json",
                    {
                        "scope": scope.model_dump(mode="json"),
                        "execution": str(execution),
                    },
                )
                capacity_marked = True
                command = [
                    str(helper),
                    "execute",
                    str(config_path),
                    *files[:2],
                    str(image),
                    image_digest,
                    *files[2:],
                ]
                if service is not None:
                    assert manifest.browser_root is not None
                    for artifact in (manifest.browser_root, service.artifact):
                        command.extend((str(self.cache._path(artifact)), artifact.fingerprint))
                    command.append(service.descriptor)
                launched = True
                process = subprocess.Popen(
                    command,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    env={"PATH": "/usr/bin:/bin", "TMPDIR": str(directory)},
                    start_new_session=True,
                )
                stdout, stderr = bytearray(), bytearray()
                assert process.stdout and process.stderr
                deadline = monotonic() + seconds + 25
                next_check = monotonic()
                revoked = False
                try:
                    with selectors.DefaultSelector() as selector:
                        for stream in (process.stdout, process.stderr):
                            os.set_blocking(stream.fileno(), False)
                            selector.register(stream, selectors.EVENT_READ)
                        while selector.get_map():
                            owner_cancelled = False
                            if not revoked and monotonic() >= next_check:
                                owner_cancelled = cancelled()
                                next_check = monotonic() + 0.5
                            if not revoked and (
                                work.cancelled.is_set()
                                or monotonic() >= work.expires
                                or owner_cancelled
                            ):
                                self.fences.fence(scope, execution)
                                revoked = True
                            if monotonic() > deadline:
                                raise ToolError("VM_PHYSICAL_STOP_UNCONFIRMED", "timeout")
                            for key, _ in selector.select(0.1):
                                data = os.read(key.fd, 65536)
                                if not data:
                                    selector.unregister(key.fileobj)
                                    continue
                                target = stdout if key.fileobj is process.stdout else stderr
                                target.extend(data)
                                if len(stdout) > 8 * 1024**2 or len(stderr) > 65536:
                                    raise ToolError("VM_HELPER_OUTPUT_LIMIT", "integrity_failed")
                        process.wait(timeout=max(0.001, deadline - monotonic()))
                    try:
                        result: dict[str, object] = json.loads(stdout)
                    except (ValueError, UnicodeError):
                        raise ToolError("VM_HELPER_PROTOCOL_INVALID", "integrity_failed") from None
                    stopped = isinstance(result, dict) and result.get("vm_stopped") is True
                    if stopped:
                        lease.observe_stopped()
                    if (
                        not stopped
                        or result.get("failed")
                        or process.returncode != 0
                        or result.get("input_manifest") != scope.input_manifest
                        or result.get("environment") != scope.environment
                        or result.get("descendants_stopped") is not True
                    ):
                        if stopped:
                            self._retain(
                                directory / "failure.json",
                                {
                                    "scope": scope.model_dump(mode="json"),
                                    "execution": str(execution),
                                    "native_observation": result,
                                    "helper_returncode": process.returncode,
                                },
                            )
                        raise ToolError("VM_EXECUTION_UNRESOLVED", "failed")
                    for name in ("stdout", "stderr"):
                        encoded = result.get(name, "")
                        if not isinstance(encoded, str):
                            raise ToolError("VM_CAPTURE_INVALID", "integrity_failed")
                        data = base64.b64decode(encoded, validate=True)
                        if len(data) > job.output_bytes:
                            raise ToolError("VM_CAPTURE_LIMIT", "integrity_failed")
                    result["sealed_image"] = image_digest
                    result["scope"] = scope.model_dump(mode="json")
                    result["job"] = job.model_dump(mode="json")
                    result["execution"] = str(execution)
                    self._retain(
                        directory / "private-diagnostic.json",
                        {"helper_stderr": base64.b64encode(stderr).decode("ascii")},
                    )
                    if (
                        isinstance(job, ServiceJob)
                        and job.scenario.capture
                        and result.get("outcome") == "exit"
                        and result.get("code") == 0
                    ):
                        from buildlens.application.runtime_reproduction import read_observation
                        from buildlens.infrastructure.runtime_artifacts import validate_png

                        capture = read_observation(job, result).get("capture")
                        if (
                            not isinstance(capture, dict)
                            or capture.get("masked") is not True
                            or capture.get("mime") != "image/png"
                        ):
                            raise ToolError("RUNTIME_CAPTURE_INVALID", "integrity_failed")
                        validate_png(
                            base64.b64decode(capture["data"], validate=True),
                            capture["digest"],
                            maximum=24576,
                        )
                    if (
                        isinstance(job, ServiceJob)
                        and job.scenario.visual
                        and result.get("outcome") == "exit"
                        and result.get("code") == 0
                    ):
                        from buildlens.application.visual_comparison import frame

                        frame(job, result)
                    self._retain(directory / "result.json", result)
                    for name in (
                        "native-runner",
                        "kernel",
                        "modules",
                        "input-initramfs",
                        "native-config.json",
                    ):
                        (directory / name).unlink()
                    return result
                finally:
                    if process.poll() is None:
                        self.fences.fence(scope, execution)
                        process.terminate()
                        try:
                            process.wait(timeout=3)
                        except subprocess.TimeoutExpired:
                            process.kill()
                            process.wait()
                    process.stdout.close()
                    process.stderr.close()
            finally:
                if not launched:
                    lease.observe_stopped()
                if stopped or not launched:
                    for name in (
                        "native-runner",
                        "kernel",
                        "modules",
                        "input-initramfs",
                        "native-config.json",
                    ):
                        (directory / name).unlink(missing_ok=True)
                    if capacity_marked:
                        (self.root / "active-vm.json").unlink(missing_ok=True)
                        self._sync_root()
                # Uncertain physical work leaves the durable lease unresolved.
                # Sealed input and capture files remain for explicit recovery.

    def _sync_root(self) -> None:
        descriptor = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)

    def retain_receipt(self, execution: UUID, receipt: ExecutionReceipt) -> None:
        self._retain(self.root / execution.hex / "receipt.json", receipt.model_dump(mode="json"))

    def _copy_helper(self, destination: Path) -> None:
        descriptor = os.open(self.helper, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(descriptor, "rb") as source, destination.open("xb") as output:
            info = os.fstat(source.fileno())
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_uid != os.getuid()
                or info.st_mode & 0o022
                or not 0 < info.st_size <= 32 * 1024**2
            ):
                raise ToolError("VM_HELPER_UNSAFE", "denied")
            checksum = hashlib.sha256()
            while chunk := source.read(1024**2):
                checksum.update(chunk)
                output.write(chunk)
            output.flush()
            os.fsync(output.fileno())
            if checksum.hexdigest() != self.helper_digest:
                raise ToolError("VM_HELPER_IDENTITY_CHANGED", "integrity_failed")
        destination.chmod(0o500)
        checked = subprocess.run(
            ["/usr/bin/codesign", "--verify", "--strict", str(destination)],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=5,
            env={"PATH": "/usr/bin:/bin"},
        )
        if checked.returncode:
            raise ToolError("VM_HELPER_SIGNATURE_INVALID", "integrity_failed")

    @staticmethod
    def _retain(path: Path, result: dict[str, object]) -> None:
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(descriptor, "w") as output:
            json.dump(result, output, sort_keys=True)
            output.flush()
            os.fsync(output.fileno())
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
