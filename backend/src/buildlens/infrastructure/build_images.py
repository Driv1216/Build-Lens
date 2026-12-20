"""Authenticate guest provenance against installation roots, never roots from a workload."""

from collections.abc import Mapping
from hashlib import sha256
from pathlib import Path

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from pydantic import ValidationError

from buildlens.domain.build_environment import GuestImageManifest, SignedGuestImage
from buildlens.infrastructure.build_artifacts import ArtifactCache
from buildlens.infrastructure.build_receipts import HostReceiptKey


class ImageProvenanceError(ValueError):
    pass


class HostImageKey(HostReceiptKey):
    """Trusted image-building composition only; separate key and signature domain."""

    def __init__(self, private_directory: Path) -> None:
        super().__init__(private_directory, purpose="images")

    def attest(self, manifest: GuestImageManifest) -> SignedGuestImage:
        statement = SignedGuestImage(manifest=manifest, key_id=self.key_id, signature="0" * 128)
        signed: SignedGuestImage = statement.model_copy(
            update={
                "signature": self._key.sign(statement.signing_payload()).hex(),
            }
        )
        return signed


class ImageVerifier:
    def __init__(self, installation_roots: Mapping[str, bytes], runtime_contract: str) -> None:
        self._roots = dict(installation_roots)
        self._contract = runtime_contract
        if len(runtime_contract) != 64:
            raise ImageProvenanceError("IMAGE_RUNTIME_CONTRACT_INVALID")
        for key, public in self._roots.items():
            if len(public) != 32 or key != sha256(public).hexdigest():
                raise ImageProvenanceError("IMAGE_TRUST_ROOT_INVALID")

    def admit(self, statement: SignedGuestImage, cache: ArtifactCache) -> GuestImageManifest:
        try:
            # Do not trust model_copy/construct to have run version/authority validation.
            validated: GuestImageManifest = GuestImageManifest.model_validate(
                statement.manifest.model_dump(mode="json")
            )
        except ValidationError:
            raise ImageProvenanceError("IMAGE_MANIFEST_INVALID") from None
        public = self._roots.get(statement.key_id)
        if public is None:
            raise ImageProvenanceError("IMAGE_TRUST_ROOT_NOT_ADMITTED")
        try:
            Ed25519PublicKey.from_public_bytes(public).verify(
                bytes.fromhex(statement.signature),
                statement.signing_payload(),
            )
        except (InvalidSignature, ValueError):
            raise ImageProvenanceError("IMAGE_SIGNATURE_INVALID") from None
        manifest = validated
        if manifest.policy.runtime_contract != self._contract:
            raise ImageProvenanceError("IMAGE_RUNTIME_CONTRACT_CHANGED")
        for entry in (
            manifest.kernel,
            manifest.initramfs,
            manifest.modules,
            manifest.supervisor,
            *manifest.platform_packages,
            *((manifest.browser_root,) if manifest.browser_root is not None else ()),
            *(root.artifact for root in manifest.service_roots),
        ):
            with cache.open(entry):
                pass
        return manifest
