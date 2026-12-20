"""Durable execution revocation, including workers that have not started yet.

Only the trusted host runner opens this private store. A held lease covers VM
admission through observed shutdown, not merely the helper process lifetime.
An abandoned lease remains uncertain even after its process lock disappears.
"""

import fcntl
import json
import os
import stat
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from uuid import UUID

from buildlens.application.tools import ToolError
from buildlens.domain.build_verification import VerificationScope
from buildlens.domain.source import digest


class ExecutionLease:
    def __init__(self, directory: int) -> None:
        self._directory = directory
        self._stopped = False

    def revoked(self) -> bool:
        return _read(self._directory, "revoked") is not None

    def observe_stopped(self) -> None:
        """Call only after native supervision confirms the VM is stopped.

        Closing a transport, a helper exit, a cancellation request, and a
        timeout alone do not establish this fact.
        """
        _publish(self._directory, "stopped", {"observed": True})
        self._stopped = True


class ExecutionFences:
    def __init__(self, root: Path) -> None:
        self.root = root

    @contextmanager
    def claim(self, scope: VerificationScope, execution: UUID) -> Iterator[ExecutionLease]:
        """The runner must hold this context across every physical operation."""
        with self._directory(execution) as directory:
            with _lock(directory, blocking=False) as held:
                if not held:
                    raise ToolError("EXECUTION_ALREADY_ACTIVE", "busy")
                _identity(directory, scope)
                if _read(directory, "revoked") is not None:
                    raise ToolError("EXECUTION_FENCED", "cancelled")
                if _read(directory, "started") is not None:
                    raise ToolError("EXECUTION_CANNOT_RESTART", "conflict")
                _publish(directory, "started", {"admitted": True})
                lease = ExecutionLease(directory)
                yield lease
                if not lease._stopped:
                    raise ToolError("EXECUTION_STOP_UNCONFIRMED", "integrity_failed")

    def fence(self, scope: VerificationScope, execution: UUID) -> bool:
        with self._directory(execution) as directory:
            # Publish before obtaining the lease lock. A live supervisor sees
            # the revocation and cancels; a late worker cannot obtain admission.
            _publish(directory, "revoked", {"scope": digest(scope.model_dump(mode="json"))})
            with _lock(directory, blocking=False) as held:
                if not held:
                    return False
                _identity(directory, scope)
                return _read(directory, "started") is None or _read(directory, "stopped") == {
                    "observed": True
                }

    def never_admitted(self, scope: VerificationScope, execution: UUID) -> bool:
        """Trusted proof that this exact revoked execution never passed native admission."""
        with self._directory(execution) as directory:
            with _lock(directory, blocking=False) as held:
                if not held:
                    return False
                _identity(directory, scope)
                return (
                    _read(directory, "revoked") is not None and _read(directory, "started") is None
                )

    @contextmanager
    def _directory(self, execution: UUID) -> Iterator[int]:
        root = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            _private(root, directory=True)
            try:
                os.mkdir(execution.hex, mode=0o700, dir_fd=root)
                os.fsync(root)
            except FileExistsError:
                pass
            directory = os.open(
                execution.hex, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=root
            )
            try:
                _private(directory, directory=True)
                yield directory
            finally:
                os.close(directory)
        finally:
            os.close(root)


def _identity(directory: int, scope: VerificationScope) -> None:
    _publish(directory, "identity", {"scope": digest(scope.model_dump(mode="json"))})
    revoked = _read(directory, "revoked")
    if revoked is not None and revoked != _read(directory, "identity"):
        raise ToolError("EXECUTION_SCOPE_CHANGED", "integrity_failed")


def _private(descriptor: int, *, directory: bool = False) -> None:
    info = os.fstat(descriptor)
    if (
        info.st_uid != os.getuid()
        or info.st_mode & 0o077
        or (directory and not stat.S_ISDIR(info.st_mode))
        or (not directory and (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1))
    ):
        raise ToolError("EXECUTION_STORE_UNSAFE", "integrity_failed")


@contextmanager
def _lock(directory: int, *, blocking: bool) -> Iterator[bool]:
    descriptor = os.open(
        "lease",
        os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK,
        0o600,
        dir_fd=directory,
    )
    try:
        _private(descriptor)
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB))
        except BlockingIOError:
            yield False
        else:
            try:
                yield True
            finally:
                fcntl.flock(descriptor, fcntl.LOCK_UN)
    finally:
        os.close(descriptor)


def _read(directory: int, name: str) -> dict[str, object] | None:
    try:
        descriptor = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    except FileNotFoundError:
        return None
    with os.fdopen(descriptor, "rb") as source:
        _private(source.fileno())
        data = source.read(4097)
    if len(data) > 4096:
        raise ToolError("EXECUTION_STATE_INVALID", "integrity_failed")
    try:
        value: object = json.loads(data)
    except ValueError:
        raise ToolError("EXECUTION_STATE_INVALID", "integrity_failed") from None
    if not isinstance(value, dict):
        raise ToolError("EXECUTION_STATE_INVALID", "integrity_failed")
    return value


def _publish(directory: int, name: str, payload: dict[str, object]) -> None:
    """Publish a complete record exclusively; never expose a partially written tombstone."""
    from uuid import uuid4

    temporary = ".record-" + uuid4().hex
    descriptor = os.open(
        temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=directory
    )
    try:
        with os.fdopen(descriptor, "wb") as output:
            output.write(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode())
            output.flush()
            os.fsync(output.fileno())
        try:
            os.link(
                temporary, name, src_dir_fd=directory, dst_dir_fd=directory, follow_symlinks=False
            )
        except FileExistsError:
            pass
    finally:
        os.unlink(temporary, dir_fd=directory)
    os.fsync(directory)
    if _read(directory, name) != payload:
        raise ToolError("EXECUTION_STATE_CONFLICT", "integrity_failed")
