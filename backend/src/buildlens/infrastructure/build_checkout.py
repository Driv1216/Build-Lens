"""Direct APFS application with durable intent and retained displaced inodes.

This is not a multi-file transaction. Arbitrary editors cannot be locked out.
Application requires owner-declared quiescence; detected races stop recovery.
No failure path overwrites or deletes a displaced developer file.
"""

import ctypes
import fcntl
import hashlib
import json
import os
import stat
import sys
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any, NoReturn, cast
from uuid import UUID, uuid4

from buildlens.application.tools import ToolError
from buildlens.domain.build_run import BuildRun
from buildlens.domain.build_verification_session import VerificationSession
from buildlens.domain.build_workspace import Checkpoint, Effect, _check_path
from buildlens.domain.source import digest
from buildlens.infrastructure.build_runtime import read_private


def _fail(code: str) -> NoReturn:
    raise ToolError(code, "conflict")


def _sync(fd: int) -> None:
    os.fsync(fd)
    if sys.platform == "darwin" and stat.S_ISREG(os.fstat(fd).st_mode):
        fcntl.fcntl(fd, 51)  # F_FULLFSYNC, required by the APFS application contract.


def _save(root: Path, payload: dict[str, Any]) -> None:
    data = json.dumps({"payload": payload, "digest": digest(payload)}, sort_keys=True).encode()
    temporary = root / ("journal.next-" + uuid4().hex)
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(descriptor, "wb") as output:
        output.write(data)
        _sync(output.fileno())
    os.replace(temporary, root / "journal.json")
    directory = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        _sync(directory)
    finally:
        os.close(directory)


def _load(root: Path) -> dict[str, Any]:
    wrapped = read_private(root, "journal.json", 8 * 1024**2)
    if not isinstance(wrapped, dict) or digest(wrapped.get("payload")) != wrapped.get("digest"):
        _fail("APPLICATION_JOURNAL_INTEGRITY_FAILED")
    return cast(dict[str, Any], wrapped["payload"])


@contextmanager
def _parent(root: Path, path: str) -> Iterator[tuple[int, str, list[tuple[int, int]]]]:
    _check_path(path)
    descriptor = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    identities = []
    try:
        info = os.fstat(descriptor)
        identities.append((info.st_dev, info.st_ino))
        for part in path.split("/")[:-1]:
            child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=descriptor)
            os.close(descriptor)
            descriptor = child
            info = os.fstat(descriptor)
            identities.append((info.st_dev, info.st_ino))
        yield descriptor, path.split("/")[-1], identities
    finally:
        os.close(descriptor)


def _identity(parent: int, name: str) -> dict[str, Any] | None:
    try:
        descriptor = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
    except FileNotFoundError:
        return None
    with os.fdopen(descriptor, "rb") as source:
        before = os.fstat(source.fileno())
        if (
            not stat.S_ISREG(before.st_mode)
            or before.st_nlink != 1
            or before.st_uid != os.getuid()
            or before.st_size > 8 * 1024**2
            or before.st_mode & 0o7000
            or getattr(before, "st_flags", 0)
        ):
            _fail("APPLICATION_UNSUPPORTED_FILE_METADATA")
        if sys.platform == "darwin":
            libc = ctypes.CDLL(None, use_errno=True)
            libc.flistxattr.restype = ctypes.c_ssize_t
            extended = libc.flistxattr(source.fileno(), None, 0, 0)
            if extended < 0:
                _fail("APPLICATION_EXTENDED_METADATA_UNESTABLISHED")
            attributes: dict[str, str] = {}
            if extended:
                if extended > 65536:
                    _fail("APPLICATION_EXTENDED_METADATA_REQUIRES_REVIEW")
                names = ctypes.create_string_buffer(extended)
                if libc.flistxattr(source.fileno(), names, extended, 0) != extended:
                    _fail("APPLICATION_EXTENDED_METADATA_UNESTABLISHED")
                for attribute_name in names.raw.rstrip(b"\0").split(b"\0"):
                    # Preserve the platform-created provenance attribute exactly.
                    # Other metadata (including quarantine) requires owner review.
                    if attribute_name != b"com.apple.provenance":
                        _fail("APPLICATION_EXTENDED_METADATA_REQUIRES_REVIEW")
                    libc.fgetxattr.restype = ctypes.c_ssize_t
                    size = libc.fgetxattr(source.fileno(), attribute_name, None, 0, 0, 0)
                    if not 0 <= size <= 65536:
                        _fail("APPLICATION_EXTENDED_METADATA_UNESTABLISHED")
                    value = ctypes.create_string_buffer(size)
                    if libc.fgetxattr(source.fileno(), attribute_name, value, size, 0, 0) != size:
                        _fail("APPLICATION_EXTENDED_METADATA_UNESTABLISHED")
                    attributes[attribute_name.decode()] = value.raw.hex()
            libc.acl_get_fd.restype = ctypes.c_void_p
            ctypes.set_errno(0)
            acl = libc.acl_get_fd(source.fileno())
            if not acl and ctypes.get_errno() != 2:
                _fail("APPLICATION_ACL_UNESTABLISHED")
            try:
                entry = ctypes.c_void_p()
                result = (
                    libc.acl_get_entry(ctypes.c_void_p(acl), 0, ctypes.byref(entry)) if acl else -1
                )
                if result != 0:  # macOS returns 0 for an entry, -1 at the end.
                    if ctypes.get_errno() not in {2, 22}:
                        _fail("APPLICATION_ACL_UNESTABLISHED")
                else:
                    _fail("APPLICATION_ACL_REQUIRES_REVIEW")
            finally:
                if acl:
                    libc.acl_free(ctypes.c_void_p(acl))
        checksum = hashlib.file_digest(source, "sha256").hexdigest()
        after = os.fstat(source.fileno())
        if any(
            getattr(before, name) != getattr(after, name)
            for name in (
                "st_dev",
                "st_ino",
                "st_mode",
                "st_uid",
                "st_gid",
                "st_size",
                "st_mtime_ns",
                "st_ctime_ns",
                "st_nlink",
            )
        ):
            _fail("APPLICATION_FILE_CHANGED_DURING_READ")
        return {
            "device": before.st_dev,
            "inode": before.st_ino,
            "hash": checksum,
            "mode": stat.S_IMODE(before.st_mode),
            "uid": before.st_uid,
            "gid": before.st_gid,
            "size": before.st_size,
            "mtime": before.st_mtime_ns,
            "ctime": before.st_ctime_ns,
            "birthtime": getattr(before, "st_birthtime", 0),
            "xattrs": attributes,
        }


def _same(left: dict[str, Any] | None, right: dict[str, Any] | None) -> bool:
    # rename itself changes ctime; every other relevant field must still match.
    return ({k: v for k, v in left.items() if k != "ctime"} if left else None) == (
        {k: v for k, v in right.items() if k != "ctime"} if right else None
    )


def _git_identity(root: Path) -> str:
    git = root / ".git"
    if not git.is_dir() or git.is_symlink():
        _fail("APPLICATION_REQUIRES_ORDINARY_GIT_CHECKOUT")
    records = {}
    head = b""
    for name in ("HEAD", "index", "packed-refs"):
        with _parent(git, name) as (parent, leaf, _):
            identity = _identity(parent, leaf)
            records[name] = identity
            if name == "HEAD":
                descriptor = os.open(leaf, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=parent)
                with os.fdopen(descriptor, "rb") as source:
                    head = source.read(4097)
    if len(head) > 4096:
        _fail("APPLICATION_GIT_HEAD_INVALID")
    if head.startswith(b"ref: "):
        reference = head[5:].decode("ascii").strip()
        if not reference.startswith("refs/"):
            _fail("APPLICATION_GIT_HEAD_INVALID")
        try:
            with _parent(git, reference) as (parent, leaf, _):
                records[reference] = _identity(parent, leaf)
        except FileNotFoundError:
            records[reference] = None
    result: str = digest(records)
    return result


def _rename(source_fd: int, source: str, target_fd: int, target: str, swap: bool) -> None:
    libc = ctypes.CDLL(None, use_errno=True)
    operation = libc.renameatx_np
    operation.argtypes = [
        ctypes.c_int,
        ctypes.c_char_p,
        ctypes.c_int,
        ctypes.c_char_p,
        ctypes.c_uint,
    ]
    operation.restype = ctypes.c_int
    if operation(source_fd, os.fsencode(source), target_fd, os.fsencode(target), 2 if swap else 4):
        raise OSError(ctypes.get_errno(), "Atomic checkout rename failed")


class CheckoutApplication:
    def __init__(self, private_root: Path, root: Path) -> None:
        self.private_root, self.root = private_root, root

    @contextmanager
    def _lock(self) -> Iterator[None]:
        name = self.private_root / ("apply-lock-" + digest(str(self.root)))
        descriptor = os.open(name, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        try:
            info = os.fstat(descriptor)
            if info.st_uid != os.getuid() or info.st_nlink != 1 or info.st_mode & 0o077:
                _fail("APPLICATION_LOCK_UNSAFE")
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            yield
        finally:
            os.close(descriptor)

    def _platform(self) -> None:
        if sys.platform != "darwin" or self.root.resolve() != self.root:
            _fail("APPLICATION_REQUIRES_CANONICAL_APFS_CHECKOUT")
        # Darwin's statfs64 ABI: f_fstypename follows the 72-byte prefix.
        # Use the filesystem syscall directly; DiskManagement requires a
        # desktop service that an otherwise valid local process may lack.
        descriptor = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            buffer = ctypes.create_string_buffer(4096)
            libc = ctypes.CDLL(None, use_errno=True)
            if libc.fstatfs64(descriptor, buffer) != 0:
                _fail("APPLICATION_FILESYSTEM_UNESTABLISHED")
            if buffer.raw[72:88].split(b"\0", 1)[0] != b"apfs":
                _fail("APPLICATION_REQUIRES_APFS")
        finally:
            os.close(descriptor)
        if self.root.stat().st_dev != self.private_root.stat().st_dev:
            _fail("APPLICATION_REQUIRES_SAME_VOLUME_ESCROW")

    def preview(
        self,
        state: BuildRun,
        baseline: Checkpoint,
        candidate: Checkpoint,
        verification: VerificationSession,
    ) -> dict[str, Any]:
        self._platform()
        if (
            state.status != "ready_for_verification"
            or verification.status != "complete"
            or verification.build_generation != state.generation
            or verification.project != state.grant.project
            or verification.run != state.grant.run
            or verification.scope.checkpoint != candidate.fingerprint
            or verification.report is None
            or verification.report.status != "verified"
            or verification.report.scope != verification.scope
            or baseline.fingerprint != state.grant.baseline
            or candidate.fingerprint != state.checkpoint
        ):
            _fail("APPLICATION_REQUIRES_CURRENT_VERIFIED_CANDIDATE")
        rows = []
        scope = state.grant.scope.edits()
        changed = [
            path
            for path in sorted(set(baseline.files) | set(candidate.files))
            if baseline.files.get(path) != candidate.files.get(path)
        ]
        if not changed or len(changed) > 128:
            _fail("APPLICATION_DELTA_REQUIRES_REVIEW")
        for path in changed:
            old, new = baseline.files.get(path), candidate.files.get(path)
            effect: Effect = "create" if old is None else "delete" if new is None else "replace"
            if not scope.permits(path, effect):
                # A byte-identical rename may be represented as create/delete.
                source = old or new
                counterparts = candidate.files if old else baseline.files
                paired = [
                    other
                    for other in changed
                    if other != path
                    and counterparts.get(other) == source
                    and scope.permits(other, "rename")
                ]
                if not scope.permits(path, "rename") or len(paired) != 1:
                    _fail("APPLICATION_DELTA_EXCEEDS_GRANT")
            with _parent(self.root, path) as (parent, leaf, chain):
                current = _identity(parent, leaf)
                if old is None:
                    if current is not None:
                        _fail("APPLICATION_DEVELOPER_FILE_WOULD_BE_DISPLACED")
                elif (
                    current is None
                    or current["hash"] != old.fingerprint
                    or bool(current["mode"] & 0o111) != old.executable
                ):
                    _fail("APPLICATION_BASELINE_DIVERGED")
                rows.append(
                    {
                        "path": path,
                        "effect": effect,
                        "before": current,
                        "parents": chain,
                        "hash": new.fingerprint if new else None,
                        "executable": new.executable if new else False,
                    }
                )
        proposal = {
            "contract": "checkout-acceptance.v1",
            "root": str(self.root),
            "project": str(state.grant.project),
            "run": str(state.grant.run),
            "generation": state.generation,
            "checkpoint": state.checkpoint,
            "verification": verification.fingerprint,
            "git": _git_identity(self.root),
            "rows": rows,
            "assumption": (
                "Owner must stop external editors and Git operations during application; "
                "displaced inodes remain retained"
            ),
        }
        return {"proposal": proposal, "confirmation": digest(proposal)}

    def apply(
        self,
        request: UUID,
        preview: dict[str, Any],
        candidate: Checkpoint,
        confirmation: str,
        quiescent: bool,
        still_current: Callable[[], bool],
    ) -> dict[str, Any]:
        if not quiescent or confirmation != digest(preview["proposal"]):
            _fail("APPLICATION_ACCEPTANCE_CHANGED")
        if preview["proposal"]["checkpoint"] != candidate.fingerprint or preview["proposal"][
            "root"
        ] != str(self.root):
            _fail("APPLICATION_ACCEPTANCE_CHANGED")
        with self._lock():
            directory = self.private_root / ("application-" + request.hex)
            if directory.exists():
                retained = _load(directory)
                if retained["confirmation"] != confirmation:
                    _fail("APPLICATION_IDEMPOTENCY_CONFLICT")
                return retained
            directory.mkdir(mode=0o700)
            parent = os.open(self.private_root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                _sync(parent)
            finally:
                os.close(parent)
            proposal = preview["proposal"]
            journal = {
                "proposal": proposal,
                "confirmation": confirmation,
                "status": "preparing",
                "steps": [],
                "retained_versions": str(directory),
            }
            _save(directory, journal)
            escrow = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                for index, row in enumerate(proposal["rows"]):
                    name = f"version-{index}"
                    if row["effect"] != "delete":
                        source = candidate.files[row["path"]]
                        fd = os.open(
                            name,
                            os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                            0o600,
                            dir_fd=escrow,
                        )
                        with os.fdopen(fd, "wb") as output:
                            output.write(source.content)
                            mode = row["before"]["mode"] if row["before"] else 0o644
                            mode = (mode | 0o111) if source.executable else (mode & ~0o111)
                            os.fchmod(output.fileno(), mode)
                            if row["before"]:
                                with _parent(self.root, row["path"]) as (parent, leaf, _):
                                    original = os.open(
                                        leaf, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=parent
                                    )
                                    try:
                                        libc = ctypes.CDLL(None, use_errno=True)
                                        if libc.fcopyfile(original, output.fileno(), None, 4) != 0:
                                            _fail("APPLICATION_METADATA_COPY_UNESTABLISHED")
                                    finally:
                                        os.close(original)
                                os.fchown(
                                    output.fileno(), row["before"]["uid"], row["before"]["gid"]
                                )
                            _sync(output.fileno())
                    journal["steps"].append(
                        {
                            "path": row["path"],
                            "slot": name,
                            "stage": _identity(escrow, name),
                            "done": False,
                        }
                    )
                    if (
                        row["before"]
                        and row["effect"] != "delete"
                        and (journal["steps"][-1]["stage"]["xattrs"] != row["before"]["xattrs"])
                    ):
                        _fail("APPLICATION_METADATA_COPY_UNESTABLISHED")
                _sync(escrow)
                journal["status"] = "accepted"
                _save(directory, journal)  # Owner acceptance and all preimages precede mutation.
                for row, step in zip(proposal["rows"], journal["steps"], strict=True):
                    if not still_current() or _git_identity(self.root) != proposal["git"]:
                        _fail("APPLICATION_AUTHORITY_OR_GIT_CHANGED")
                    with _parent(self.root, row["path"]) as (parent, leaf, chain):
                        if (
                            chain != [tuple(item) for item in row["parents"]]
                            or _identity(parent, leaf) != row["before"]
                        ):
                            _fail("APPLICATION_CONCURRENT_CHANGE")
                        step["intent"] = True
                        _save(directory, journal)
                        if row["effect"] == "delete":
                            _rename(parent, leaf, escrow, step["slot"], False)
                        else:
                            _rename(escrow, step["slot"], parent, leaf, row["effect"] == "replace")
                        _sync(parent)
                        _sync(escrow)
                        step["done"] = True
                        _save(directory, journal)
                return self._establish(directory, journal, still_current)
            except BaseException:
                journal["status"] = "recovery_required"
                try:
                    _save(directory, journal)
                except OSError:
                    pass  # The last durable intent remains authoritative.
                raise
            finally:
                os.close(escrow)

    def _establish(
        self,
        directory: Path,
        journal: dict[str, Any],
        still_current: Callable[[], bool],
    ) -> dict[str, Any]:
        proposal = journal["proposal"]
        if len(journal["steps"]) != len(proposal["rows"]):
            journal["status"] = "recovery_required"
            journal["reason"] = "Staging was interrupted; checkout placement cannot be established"
            _save(directory, journal)
            return journal
        complete = still_current() and _git_identity(self.root) == proposal["git"]
        escrow = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            for row, step in zip(proposal["rows"], journal["steps"], strict=True):
                with _parent(self.root, row["path"]) as (parent, leaf, chain):
                    destination, displaced = (
                        _identity(parent, leaf),
                        _identity(escrow, step["slot"]),
                    )
                    expected_destination = step["stage"] if row["effect"] != "delete" else None
                    expected_displaced = row["before"] if row["effect"] != "create" else None
                    established = (
                        chain == [tuple(item) for item in row["parents"]]
                        and _same(destination, expected_destination)
                        and _same(displaced, expected_displaced)
                    )
                    step["established"] = established
                    complete = complete and established
            journal["status"] = "applied_under_quiescence" if complete else "recovery_required"
            _save(directory, journal)
            return journal
        finally:
            os.close(escrow)

    def inspect(self, request: UUID) -> dict[str, Any]:
        return _load(self.private_root / ("application-" + request.hex))

    def recover(
        self, request: UUID, confirmation: str, still_current: Callable[[], bool]
    ) -> dict[str, Any]:
        with self._lock():
            directory = self.private_root / ("application-" + request.hex)
            journal = _load(directory)
            if confirmation != digest(journal) or journal["proposal"]["root"] != str(self.root):
                _fail("APPLICATION_RECOVERY_CHANGED")
            # Establish observed placement only. Never guess a rollback or
            # overwrite developer changes to finish an incomplete transaction.
            return self._establish(directory, journal, still_current)
