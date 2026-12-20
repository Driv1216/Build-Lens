"""Pinned environment identities and signed guest-image provenance."""

from hashlib import new as new_hash
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from buildlens.domain.build_budget import VMBudget
from buildlens.domain.source import digest

Fingerprint = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]


class Contract(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class LockedArtifact(Contract):
    algorithm: Literal["sha256", "sha512"]
    fingerprint: Annotated[str, Field(pattern=r"^[a-f0-9]+$", max_length=128)]
    size: Annotated[int, Field(ge=0, le=8 * 1024**3)]

    @model_validator(mode="after")
    def check_width(self) -> "LockedArtifact":
        if len(self.fingerprint) != new_hash(self.algorithm).digest_size * 2:
            raise ValueError("Artifact digest has the wrong length")
        return self


class LockedEnvironment(Contract):
    architecture: Literal["linux-arm64"] = "linux-arm64"
    runner: Fingerprint
    supervisor: Fingerprint
    image_manifest: Fingerprint
    toolchain: Fingerprint
    dependency_resolution: Fingerprint
    workspace_packages: Fingerprint
    fixtures: Fingerprint
    environment_allowlist: Fingerprint
    artifacts: tuple[LockedArtifact, ...] = Field(max_length=4096)

    @model_validator(mode="after")
    def unique_artifacts(self) -> "LockedEnvironment":
        keys = {(entry.algorithm, entry.fingerprint) for entry in self.artifacts}
        if len(keys) != len(self.artifacts):
            raise ValueError("Duplicate environment artifact")
        return self

    @property
    def fingerprint(self) -> str:
        identity = self.model_dump(mode="json", exclude={"artifacts"})
        identity["artifacts"] = [
            entry.model_dump(mode="json")
            for entry in sorted(
                self.artifacts,
                key=lambda entry: (entry.algorithm, entry.fingerprint, entry.size),
            )
        ]
        return str(digest(identity))


class GuestImagePolicy(Contract):
    architecture: Literal["linux-arm64"] = "linux-arm64"
    network: Literal["none"] = "none"
    host_shares: Literal["none"] = "none"
    device_passthrough: Literal["none"] = "none"
    supervisor_uid: Literal[0] = 0
    workload_uid: Literal[65534] = 65534
    bootstrap: Literal["host_initiated_authenticated_vsock.v1"] = (
        "host_initiated_authenticated_vsock.v1"
    )
    runtime_contract: Fingerprint
    resources: VMBudget


class ServiceRoot(Contract):
    id: str = Field(pattern=r"^[a-z][a-z0-9_-]{0,39}$")
    artifact: LockedArtifact
    descriptor: Fingerprint
    purpose: Literal["qualification_only"] = "qualification_only"


class GuestImageManifest(Contract):
    version: Literal["buildlens-guest-image.v1", "buildlens-guest-image.v2"] = (
        "buildlens-guest-image.v1"
    )
    release: Annotated[str, Field(min_length=1, max_length=120)]
    policy: GuestImagePolicy
    kernel: LockedArtifact
    initramfs: LockedArtifact
    modules: LockedArtifact
    supervisor: LockedArtifact
    source_manifest: Fingerprint
    platform_packages: tuple[LockedArtifact, ...] = Field(max_length=512)
    toolchains: Fingerprint
    browser_root: LockedArtifact | None = None
    service_roots: tuple[ServiceRoot, ...] = Field(default=(), max_length=8)

    @model_validator(mode="after")
    def boot_hashes(self) -> "GuestImageManifest":
        if any(
            entry.algorithm != "sha256" or entry.size == 0
            for entry in (self.kernel, self.initramfs, self.modules, self.supervisor)
        ):
            raise ValueError("Guest boot artifacts require sha256")
        if self.version == "buildlens-guest-image.v1":
            if self.browser_root is not None or self.service_roots:
                raise ValueError("Legacy images cannot confer browser or service-root authority")
        else:
            browser = self.browser_root
            if (
                browser is None
                or browser.algorithm != "sha256"
                or not 0 < browser.size <= 3 * 1024**3
                or self.policy.resources.vcpus != 2
                or self.policy.resources.memory_mib != 4096
            ):
                raise ValueError("Browser images require the measured Standard ARM64 profile")
            if len({root.id for root in self.service_roots}) != len(self.service_roots):
                raise ValueError("Duplicate registered service root")
            if any(
                root.artifact.algorithm != "sha256" or not 0 < root.artifact.size <= 512 * 1024**2
                for root in self.service_roots
            ):
                raise ValueError("Service roots require bounded measured read-only artifacts")
        return self

    @property
    def fingerprint(self) -> str:
        identity = self.model_dump(mode="json")
        if self.version == "buildlens-guest-image.v1":
            # Preserve signed installed images and every existing environment binding.
            identity.pop("browser_root")
            identity.pop("service_roots")
        return str(digest(identity))


class SignedGuestImage(Contract):
    manifest: GuestImageManifest
    key_id: Fingerprint
    signature: Annotated[str, Field(pattern=r"^[a-f0-9]{128}$")]

    def signing_payload(self) -> bytes:
        version = "v1" if self.manifest.version == "buildlens-guest-image.v1" else "v2"
        return ("buildlens/guest-image/" + version + ":" + self.manifest.fingerprint).encode(
            "ascii"
        )
