"""Immutable, hash-verified inputs for offline execution environments."""

import os
from collections.abc import Iterator
from contextlib import contextmanager
from hashlib import new as new_hash
from os import O_NOFOLLOW, O_NONBLOCK, O_RDONLY, fdopen, fstat, fsync
from os import open as open_fd
from pathlib import Path
from stat import S_ISREG
from typing import IO, BinaryIO
from uuid import uuid4

from buildlens.domain.build_environment import LockedArtifact, LockedEnvironment

__all__ = ["ArtifactCache", "ArtifactError", "LockedArtifact", "LockedEnvironment"]

_CHUNK_BYTES = 64 * 1024
_MAX_ARTIFACT_BYTES = 512 * 1024 * 1024


class ArtifactError(ValueError):
    pass


class ArtifactCache:
    """Only the host provisioning path may import artifact bytes."""

    def __init__(self, private_root: Path, max_artifact_bytes: int = _MAX_ARTIFACT_BYTES) -> None:
        if not 0 < max_artifact_bytes <= 8 * 1024**3:
            raise ArtifactError("ARTIFACT_POLICY_INVALID")
        self._root = private_root
        self._maximum = max_artifact_bytes

    @contextmanager
    def _directory(self) -> Iterator[int]:
        descriptor = open_fd(self._root, O_RDONLY | os.O_DIRECTORY | O_NOFOLLOW)
        try:
            info = fstat(descriptor)
            if info.st_uid != os.getuid() or info.st_mode & 0o077:
                raise ArtifactError("ARTIFACT_CACHE_ROOT_UNSAFE")
            yield descriptor
        finally:
            os.close(descriptor)

    def ingest(self, entry: LockedArtifact, source: BinaryIO) -> None:
        if entry.size > self._maximum:
            raise ArtifactError("ARTIFACT_POLICY_SIZE_LIMIT")
        destination = self._path(entry).name
        temporary = ".incoming-" + uuid4().hex
        with self._directory() as directory:
            descriptor = open_fd(
                temporary,
                os.O_WRONLY | os.O_CREAT | os.O_EXCL | O_NOFOLLOW,
                0o600,
                dir_fd=directory,
            )
            try:
                with fdopen(descriptor, "wb") as output:
                    self._consume(entry, source, output)
                    output.flush()
                    os.fchmod(output.fileno(), 0o400)
                    fsync(output.fileno())
                try:
                    os.link(
                        temporary,
                        destination,
                        src_dir_fd=directory,
                        dst_dir_fd=directory,
                        follow_symlinks=False,
                    )
                except FileExistsError:
                    with self.open(entry):
                        pass
            finally:
                os.unlink(temporary, dir_fd=directory)
                fsync(directory)

    @contextmanager
    def open(self, entry: LockedArtifact) -> Iterator[BinaryIO]:
        if entry.size > self._maximum:
            raise ArtifactError("ARTIFACT_POLICY_SIZE_LIMIT")
        with self._directory() as directory:
            fd = open_fd(
                self._path(entry).name, O_RDONLY | O_NOFOLLOW | O_NONBLOCK, dir_fd=directory
            )
        with fdopen(fd, "rb") as source:
            info = fstat(source.fileno())
            if (
                not S_ISREG(info.st_mode)
                or info.st_size != entry.size
                or info.st_uid != os.getuid()
                or info.st_nlink != 1
                or info.st_mode & 0o222
            ):
                raise ArtifactError("CACHED_ARTIFACT_INVALID")
            self._consume(entry, source)
            after = fstat(source.fileno())
            if (info.st_mtime_ns, info.st_ctime_ns, info.st_size, info.st_mode, info.st_nlink) != (
                after.st_mtime_ns,
                after.st_ctime_ns,
                after.st_size,
                after.st_mode,
                after.st_nlink,
            ):
                raise ArtifactError("CACHED_ARTIFACT_CHANGED")
            source.seek(0)
            yield source

    def _path(self, entry: LockedArtifact) -> Path:
        return self._root / f"{entry.algorithm}-{entry.fingerprint}"

    @staticmethod
    def _consume(entry: LockedArtifact, source: BinaryIO, output: IO[bytes] | None = None) -> None:
        checksum = new_hash(entry.algorithm)
        remaining = entry.size
        while remaining > 0:
            chunk = source.read(min(remaining, _CHUNK_BYTES))
            if not chunk or len(chunk) > min(remaining, _CHUNK_BYTES):
                raise ArtifactError("LOCKED_ARTIFACT_SIZE_MISMATCH")
            checksum.update(chunk)
            if output is not None:
                output.write(chunk)
            remaining -= len(chunk)
        if source.read(1):
            raise ArtifactError("LOCKED_ARTIFACT_SIZE_MISMATCH")
        if checksum.hexdigest() != entry.fingerprint:
            raise ArtifactError("LOCKED_ARTIFACT_DIGEST_MISMATCH")
