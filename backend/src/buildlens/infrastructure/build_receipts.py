"""Host-held Ed25519 receipt keys and separately distributable verification roots."""

import os
import stat
from collections.abc import Mapping
from hashlib import sha256
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Literal
from uuid import uuid4

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

from buildlens.domain.build_verification import (
    CheckSpec,
    Classification,
    EvidenceBasis,
    ExecutionReceipt,
    Observation,
    VerificationScope,
)


class ReceiptKeyError(ValueError):
    pass


class HostReceiptKey:
    """Constructed only by trusted host composition. Workloads receive the public key."""

    def __init__(
        self,
        private_directory: Path,
        *,
        purpose: Literal["receipts", "images"] = "receipts",
        create: bool = True,
    ) -> None:
        key_name = "receipt-ed25519" if purpose == "receipts" else "image-ed25519"
        directory = os.open(private_directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            info = os.fstat(directory)
            if info.st_uid != os.getuid() or info.st_mode & 0o077:
                raise ReceiptKeyError("RECEIPT_KEY_DIRECTORY_UNSAFE")
            try:
                descriptor = os.open(
                    key_name,
                    os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                    dir_fd=directory,
                )
            except FileNotFoundError:
                if not create:
                    raise ReceiptKeyError("RECEIPT_KEY_UNAVAILABLE") from None
                seed = Ed25519PrivateKey.generate().private_bytes_raw()
                temporary: Path | None = None
                try:
                    with NamedTemporaryFile(
                        dir=private_directory, prefix=".key-", delete=False
                    ) as f:
                        temporary = Path(f.name)
                        f.write(seed)
                        f.flush()
                        os.fsync(f.fileno())
                    try:
                        os.link(
                            temporary,
                            key_name,
                            dst_dir_fd=directory,
                            follow_symlinks=False,
                        )
                    except FileExistsError:
                        pass
                    os.fsync(directory)
                finally:
                    if temporary is not None:
                        temporary.unlink(missing_ok=True)
                descriptor = os.open(
                    key_name,
                    os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                    dir_fd=directory,
                )
            with os.fdopen(descriptor, "rb") as source:
                key_info = os.fstat(source.fileno())
                if (
                    not stat.S_ISREG(key_info.st_mode)
                    or key_info.st_uid != os.getuid()
                    or key_info.st_mode & 0o077
                    or key_info.st_nlink != 1
                    or key_info.st_size != 32
                ):
                    raise ReceiptKeyError("RECEIPT_KEY_UNSAFE")
                seed = source.read(33)
                if len(seed) != 32:
                    raise ReceiptKeyError("RECEIPT_KEY_INVALID")
            self._key = Ed25519PrivateKey.from_private_bytes(seed)
        finally:
            os.close(directory)
        self.public_key = self._key.public_key().public_bytes_raw()
        self.key_id = sha256(self.public_key).hexdigest()

    def issue(
        self,
        scope: VerificationScope,
        check: CheckSpec,
        outcome: Observation,
        termination: Literal["completed", "timeout", "cancelled", "resource_limit", "unknown"],
        observations: str,
        basis: EvidenceBasis,
        classification: Classification | None = None,
    ) -> ExecutionReceipt:
        receipt = ExecutionReceipt(
            version="build-execution.v2" if classification else "build-execution.v1",
            id=uuid4(),
            scope=scope,
            check=check.fingerprint,
            evidence_kind=check.evidence_kind,
            outcome=outcome,
            termination=termination,
            observations=observations,
            basis=basis,
            classification=classification,
            key_id=self.key_id,
            signature="pending",
        )
        signed: ExecutionReceipt = receipt.model_copy(
            update={
                "signature": self._key.sign(receipt.signing_payload()).hex(),
            }
        )
        return signed


class ReceiptVerifier:
    def __init__(self, trusted_roots: Mapping[str, bytes]) -> None:
        self._roots = dict(trusted_roots)
        for key_id, public in self._roots.items():
            if len(public) != 32 or key_id != sha256(public).hexdigest():
                raise ReceiptKeyError("RECEIPT_VERIFICATION_ROOT_INVALID")

    def authenticate(self, receipt: ExecutionReceipt) -> bool:
        public = self._roots.get(receipt.key_id)
        if public is None:
            return False
        try:
            signature = bytes.fromhex(receipt.signature)
            if len(signature) != 64:
                return False
            Ed25519PublicKey.from_public_bytes(public).verify(signature, receipt.signing_payload())
        except (ValueError, InvalidSignature):
            return False
        return True
