from hashlib import sha256
from io import BytesIO
from pathlib import Path

import pytest
from pydantic import ValidationError

from buildlens.domain.build_budget import SMALL
from buildlens.domain.build_environment import GuestImageManifest, GuestImagePolicy, LockedArtifact
from buildlens.infrastructure.build_artifacts import ArtifactCache, ArtifactError
from buildlens.infrastructure.build_images import HostImageKey, ImageProvenanceError, ImageVerifier
from buildlens.infrastructure.build_receipts import HostReceiptKey


def test_image_admission_requires_pinned_root_contract_and_every_artifact(tmp_path: Path) -> None:
    keys, directory = tmp_path / "keys", tmp_path / "cache"
    keys.mkdir(mode=0o700)
    directory.mkdir(mode=0o700)
    key = HostImageKey(keys)
    assert HostReceiptKey(keys).key_id != key.key_id
    cache = ArtifactCache(directory)
    entries = []
    for content in (b"kernel", b"initramfs", b"modules", b"supervisor"):
        entry = LockedArtifact(
            algorithm="sha256", fingerprint=sha256(content).hexdigest(), size=len(content)
        )
        cache.ingest(entry, BytesIO(content))
        entries.append(entry)
    manifest = GuestImageManifest(
        release="synthetic-provenance-test",
        policy=GuestImagePolicy(runtime_contract="a" * 64, resources=SMALL.vm),
        kernel=entries[0],
        initramfs=entries[1],
        modules=entries[2],
        supervisor=entries[3],
        source_manifest="b" * 64,
        platform_packages=(),
        toolchains="c" * 64,
    )
    statement = key.attest(manifest)
    verifier = ImageVerifier({key.key_id: key.public_key}, "a" * 64)
    assert verifier.admit(statement, cache) == manifest
    with pytest.raises(ImageProvenanceError, match="ROOT_NOT_ADMITTED"):
        ImageVerifier({}, "a" * 64).admit(statement, cache)
    changed = statement.model_copy(
        update={"manifest": manifest.model_copy(update={"release": "different"})}
    )
    with pytest.raises(ImageProvenanceError, match="SIGNATURE_INVALID"):
        verifier.admit(changed, cache)
    with pytest.raises(ImageProvenanceError, match="CONTRACT_CHANGED"):
        ImageVerifier({key.key_id: key.public_key}, "d" * 64).admit(statement, cache)
    path = directory / ("sha256-" + entries[0].fingerprint)
    path.chmod(0o600)
    path.write_bytes(b"broken")
    path.chmod(0o400)
    with pytest.raises(ArtifactError, match="DIGEST_MISMATCH"):
        verifier.admit(statement, cache)
    with pytest.raises(ValidationError):
        GuestImagePolicy(runtime_contract="a" * 64, resources=SMALL.vm, network="enabled")


def test_artifact_permissions_and_configured_size_ceiling_are_enforced(tmp_path: Path) -> None:
    tmp_path.chmod(0o700)
    entry = LockedArtifact(algorithm="sha256", fingerprint=sha256(b"ab").hexdigest(), size=2)
    with pytest.raises(ArtifactError, match="POLICY_SIZE_LIMIT"):
        ArtifactCache(tmp_path, max_artifact_bytes=1).ingest(entry, BytesIO(b"ab"))
    cache = ArtifactCache(tmp_path)
    cache.ingest(entry, BytesIO(b"ab"))
    path = tmp_path / ("sha256-" + entry.fingerprint)
    path.chmod(0o644)
    with pytest.raises(ArtifactError, match="CACHED_ARTIFACT_INVALID"):
        with cache.open(entry):
            pytest.fail("A mutable artifact was admitted")
    path.chmod(0o400)
    tmp_path.chmod(0o755)
    with pytest.raises(ArtifactError, match="ROOT_UNSAFE"):
        with cache.open(entry):
            pytest.fail("A shared artifact cache was admitted")


def test_installed_legacy_signature_and_identity_remain_unchanged(tmp_path: Path) -> None:
    import json

    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

    from buildlens.domain.build_environment import SignedGuestImage

    fixtures = Path(__file__).parents[1] / "fixtures/runtime"
    image = SignedGuestImage.model_validate_json((fixtures / "legacy-image.json").read_bytes())
    roots = json.loads((fixtures / "legacy-image-roots.json").read_bytes())
    assert (
        image.manifest.fingerprint
        == "92732812a6b2883a6a84575bcbf65bfd3423469f26c33556d24d58e5961b3593"
    )
    Ed25519PublicKey.from_public_bytes(bytes.fromhex(roots[image.key_id])).verify(
        bytes.fromhex(image.signature), image.signing_payload()
    )
    # model_copy cannot smuggle authority outside the legacy signature domain.
    forged = image.model_copy(
        update={
            "manifest": image.manifest.model_copy(update={"browser_root": image.manifest.kernel})
        }
    )
    with pytest.raises(ImageProvenanceError, match="MANIFEST_INVALID"):
        ImageVerifier(
            {image.key_id: bytes.fromhex(roots[image.key_id])},
            image.manifest.policy.runtime_contract,
        ).admit(forged, ArtifactCache(tmp_path))


def test_v2_signature_binds_every_read_only_root_and_qualification_purpose(tmp_path: Path) -> None:
    from buildlens.domain.build_budget import STANDARD
    from buildlens.domain.build_environment import ServiceRoot

    keys, directory = tmp_path / "keys", tmp_path / "cache"
    keys.mkdir(mode=0o700)
    directory.mkdir(mode=0o700)
    key = HostImageKey(keys)
    cache = ArtifactCache(directory)
    entries = []
    for content in (b"kernel", b"init", b"modules", b"supervisor", b"glibc", b"service"):
        entry = LockedArtifact(
            algorithm="sha256", fingerprint=sha256(content).hexdigest(), size=len(content)
        )
        cache.ingest(entry, BytesIO(content))
        entries.append(entry)
    image = GuestImageManifest(
        version="buildlens-guest-image.v2",
        release="synthetic-service-root-boundary",
        policy=GuestImagePolicy(runtime_contract="a" * 64, resources=STANDARD.vm),
        kernel=entries[0],
        initramfs=entries[1],
        modules=entries[2],
        supervisor=entries[3],
        source_manifest="b" * 64,
        platform_packages=(),
        toolchains="c" * 64,
        browser_root=entries[4],
        service_roots=(ServiceRoot(id="template09", artifact=entries[5], descriptor="d" * 64),),
    )
    signed = key.attest(image)
    assert signed.signing_payload().startswith(b"buildlens/guest-image/v2:")
    verifier = ImageVerifier({key.key_id: key.public_key}, "a" * 64)
    assert verifier.admit(signed, cache).service_roots[0].purpose == "qualification_only"
    mutated = image.model_copy(update={"service_roots": ()})
    with pytest.raises(ImageProvenanceError, match="SIGNATURE_INVALID"):
        verifier.admit(signed.model_copy(update={"manifest": mutated}), cache)
    path = directory / ("sha256-" + entries[5].fingerprint)
    path.chmod(0o600)
    path.write_bytes(b"changed")
    path.chmod(0o400)
    with pytest.raises(ArtifactError, match="SIZE_MISMATCH|DIGEST_MISMATCH"):
        verifier.admit(signed, cache)
