"""An installation-owned runtime root is outside every repository and workload."""

import hashlib
import json
import os
import stat
from pathlib import Path

from buildlens.application.tools import ToolError
from buildlens.domain.build_budget import SMALL, VMBudget
from buildlens.domain.build_environment import (
    GuestImageManifest,
    GuestImagePolicy,
    LockedArtifact,
    ServiceRoot,
    SignedGuestImage,
)
from buildlens.domain.source import digest
from buildlens.infrastructure.build_artifacts import ArtifactCache
from buildlens.infrastructure.build_images import HostImageKey
from buildlens.infrastructure.build_vm import NativeVM

RUNTIME_CONTRACT = digest(
    {
        "runtime": "sealed-job-protocol-restart-static.v3",
        "network": "none",
        "shares": "none",
        "control": "hmac-vsock.v1",
        "child": "uid65534-chroot-seccomp-cgroup",
    }
)


def _private(root: Path) -> None:
    if not root.is_absolute() or root.resolve() != root:
        raise ToolError("RUNTIME_ROOT_UNSAFE", "denied")
    info = root.stat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise ToolError("RUNTIME_ROOT_UNSAFE", "denied")


def read_private(root: Path, name: str, maximum: int = 2 * 1024**2) -> object:
    _private(root)
    descriptor = os.open(root / name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(descriptor, "rb") as source:
        info = os.fstat(source.fileno())
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.getuid()
            or info.st_mode & 0o077
            or info.st_nlink != 1
            or info.st_size > maximum
        ):
            raise ToolError("RUNTIME_CONFIG_UNSAFE", "denied")
        return json.loads(source.read())


def load_runtime(root: Path) -> NativeVM:
    installation = read_private(root, "installation.json")
    if not isinstance(installation, dict):
        raise ToolError("RUNTIME_CONFIG_INVALID", "invalid")
    image = SignedGuestImage.model_validate(read_private(root, "image.json"))
    roots = {key: bytes.fromhex(value) for key, value in installation["roots"].items()}
    _private(root / "jobs")
    _private(root / "cache")
    return NativeVM(
        root / "jobs",
        Path(installation["helper"]),
        installation["helper_digest"],
        image,
        roots,
        RUNTIME_CONTRACT,
        ArtifactCache(
            root / "cache",
            max_artifact_bytes=(
                3 * 1024**3
                if image.manifest.version == "buildlens-guest-image.v2"
                else 512 * 1024**2
            ),
        ),
    )


def install_runtime(
    root: Path,
    kernel: Path,
    initramfs: Path,
    modules: Path,
    supervisor: Path,
    helper: Path,
    release: str,
    resources: VMBudget = SMALL.vm,
    *,
    browser_root: Path | None = None,
    service_roots: tuple[tuple[str, Path, str], ...] = (),
) -> str:
    if (
        resources.vcpus > 8
        or not 512 <= resources.memory_mib <= 16384
        or resources.writable_disk_mib < resources.memory_mib
    ):
        raise ToolError("RUNTIME_RESOURCE_PROFILE_UNSUPPORTED", "invalid")
    if (service_roots and browser_root is None) or len(service_roots) > 8:
        raise ToolError("RUNTIME_SERVICE_PROFILE_INVALID", "invalid")
    if browser_root is not None and (resources.vcpus != 2 or resources.memory_mib != 4096):
        raise ToolError("RUNTIME_BROWSER_STANDARD_PROFILE_REQUIRED", "invalid")
    root.mkdir(mode=0o700)
    _private(root)
    for name in ("cache", "jobs", "keys"):
        (root / name).mkdir(mode=0o700)
    cache = ArtifactCache(
        root / "cache", max_artifact_bytes=(3 * 1024**3 if browser_root else 512 * 1024**2)
    )

    def ingest(path: Path) -> LockedArtifact:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(descriptor, "rb") as source:
            info = os.fstat(source.fileno())
            if not stat.S_ISREG(info.st_mode):
                raise ToolError("RUNTIME_ARTIFACT_INVALID", "invalid")
            entry = LockedArtifact(
                algorithm="sha256",
                fingerprint=hashlib.file_digest(source, "sha256").hexdigest(),
                size=info.st_size,
            )
            source.seek(0)
            cache.ingest(entry, source)
            return entry

    kernel_entry, init_entry, module_entry, supervisor_entry = (
        ingest(path) for path in (kernel, initramfs, modules, supervisor)
    )
    descriptor = os.open(helper, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(descriptor, "rb") as source:
        helper_hash = hashlib.file_digest(source, "sha256").hexdigest()
    key = HostImageKey(root / "keys")
    browser_entry = ingest(browser_root) if browser_root is not None else None
    registered_roots = tuple(
        ServiceRoot(id=name, artifact=ingest(path), descriptor=descriptor)
        for name, path, descriptor in service_roots
    )
    manifest = GuestImageManifest(
        version="buildlens-guest-image.v2"
        if browser_root is not None
        else "buildlens-guest-image.v1",
        browser_root=browser_entry,
        service_roots=registered_roots,
        release=release,
        policy=GuestImagePolicy(runtime_contract=RUNTIME_CONTRACT, resources=resources),
        kernel=kernel_entry,
        initramfs=init_entry,
        modules=module_entry,
        supervisor=supervisor_entry,
        source_manifest=digest([supervisor_entry.fingerprint, init_entry.fingerprint]),
        platform_packages=(),
        toolchains=init_entry.fingerprint,
    )

    def save(name: str, value: object) -> None:
        descriptor = os.open(
            root / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600
        )
        with os.fdopen(descriptor, "w") as output:
            json.dump(value, output, sort_keys=True)
            output.flush()
            os.fsync(output.fileno())

    save("image.json", key.attest(manifest).model_dump(mode="json"))
    save(
        "installation.json",
        {
            "helper": str(helper.resolve()),
            "helper_digest": helper_hash,
            "roots": {key.key_id: key.public_key.hex()},
        },
    )
    result: str = manifest.fingerprint
    return result
