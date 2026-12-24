"""Direct APFS application with durable intent and retained displaced inodes.

This is not a multi-file transaction. Arbitrary editors cannot be locked out.
Application requires owner-declared quiescence; detected races stop recovery.
No failure path overwrites or deletes a displaced developer file.

``checkout-acceptance.v2`` also creates missing directories, parent first, and records the evidence
the owner accepted. A partial application is finished or undone by a separate previewed recovery,
``checkout-recovery.v1``. It touches only files that still hold the exact old or new content and
reports every other file as skipped. Emptied directories are left in place by an application.
v1 journals keep their meaning.
"""

import ctypes
import errno
import fcntl
import hashlib
import json
import os
import stat
import sys
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import Any, Literal, NoReturn, cast
from uuid import UUID, uuid4

from buildlens.application.tools import ToolError
from buildlens.domain.build_run import BuildRun
from buildlens.domain.build_verification_session import VerificationSession
from buildlens.domain.build_workspace import Checkpoint, Effect, File, _check_path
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


def _mkdir(parent: int, name: str) -> None:
    os.mkdir(name, 0o755, dir_fd=parent)


def _rmdir(parent: int, name: str) -> None:
    os.rmdir(name, dir_fd=parent)


@contextmanager
def _placement_unknown() -> Iterator[None]:
    """A path that cannot be read is simply not established. Recovery then reports it."""
    try:
        yield
    except OSError as error:
        if error.errno not in {errno.ENOENT, errno.ENOTDIR, errno.ELOOP}:
            raise
    except ToolError:
        pass


def _directory(parent: int, name: str) -> tuple[int, int] | None:
    try:
        descriptor = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
    except FileNotFoundError:
        return None
    except OSError as error:
        if error.errno in {errno.ENOTDIR, errno.ELOOP}:
            _fail("APPLICATION_PARENT_IS_NOT_A_DIRECTORY")
        raise
    try:
        info = os.fstat(descriptor)
        return (info.st_dev, info.st_ino) if info.st_uid == os.getuid() else None
    finally:
        os.close(descriptor)


def _ancestors(root: Path, path: str) -> tuple[list[tuple[int, int]], list[str]]:
    """Identities of the parents that exist, and the paths of those that do not."""
    parts = path.split("/")[:-1]
    descriptor = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    chain: list[tuple[int, int]] = []
    try:
        for count in range(len(parts) + 1):
            info = os.fstat(descriptor)
            chain.append((info.st_dev, info.st_ino))
            if count == len(parts):
                return chain, []
            try:
                child = os.open(
                    parts[count], os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=descriptor
                )
            except FileNotFoundError:
                missing = range(count + 1, len(parts) + 1)
                return chain, ["/".join(parts[:end]) for end in missing]
            except OSError as error:
                if error.errno in {errno.ENOTDIR, errno.ELOOP}:
                    _fail("APPLICATION_PARENT_IS_NOT_A_DIRECTORY")
                raise
            os.close(descriptor)
            descriptor = child
        raise AssertionError
    finally:
        os.close(descriptor)


def _image(value: dict[str, Any] | None) -> tuple[str, bool] | None:
    return (value["hash"], bool(value["mode"] & 0o111)) if value else None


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

    def _row(self, path: str, new: File | None, mode: int | None = None) -> dict[str, Any]:
        """One change from whatever is in the checkout now to ``new``."""
        chain, missing = _ancestors(self.root, path)
        current = None
        if not missing:
            with _parent(self.root, path) as (parent, leaf, _):
                current = _identity(parent, leaf)
        effect: Effect = "create" if current is None else "delete" if new is None else "replace"
        return {
            "path": path,
            "effect": effect,
            "before": current,
            "parents": chain,
            "missing": missing,
            "hash": new.fingerprint if new else None,
            "executable": new.executable if new else False,
            **({"mode": mode} if mode is not None else {}),
        }

    @staticmethod
    def _directories(rows: list[dict[str, Any]]) -> list[str]:
        return sorted(
            {path for row in rows for path in row["missing"]},
            key=lambda path: (path.count("/"), path),
        )

    def preview(
        self,
        state: BuildRun,
        baseline: Checkpoint,
        candidate: Checkpoint,
        verification: VerificationSession,
        evidence: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """``evidence`` is the acceptance basis the caller has already authenticated."""
        self._platform()
        if (
            state.status != "ready_for_verification"
            or verification.status != "complete"
            or verification.build_generation != state.generation
            or verification.project != state.grant.project
            or verification.run != state.grant.run
            or verification.scope.checkpoint != candidate.fingerprint
            or verification.report is None
            or verification.report.status not in {"verified", "partially_verified"}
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
            row = self._row(path, new)
            if old is None:
                if row["before"] is not None:
                    _fail("APPLICATION_DEVELOPER_FILE_WOULD_BE_DISPLACED")
            elif _image(row["before"]) != (old.fingerprint, old.executable):
                _fail("APPLICATION_BASELINE_DIVERGED")
            rows.append(row)
        proposal = {
            "contract": "checkout-acceptance.v2",
            "root": str(self.root),
            "project": str(state.grant.project),
            "run": str(state.grant.run),
            "generation": state.generation,
            "checkpoint": state.checkpoint,
            "session": str(verification.id),
            "verification": verification.fingerprint,
            "evidence": evidence or {"status": verification.report.status},
            "git": _git_identity(self.root),
            "directories": self._directories(rows),
            "rows": rows,
            "assumption": (
                "Owner must stop external editors and Git operations during application; "
                "displaced inodes remain retained"
            ),
        }
        # A JSON round trip gives the retained journal and this value one digest and one shape.
        proposal = json.loads(json.dumps(proposal))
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
        proposal = preview["proposal"]
        if (
            not quiescent
            or confirmation != digest(proposal)
            or proposal["checkpoint"] != candidate.fingerprint
            or proposal["root"] != str(self.root)
        ):
            _fail("APPLICATION_ACCEPTANCE_CHANGED")
        with self._lock():
            return self._begin(request, proposal, candidate.files, still_current)

    def _begin(
        self,
        request: UUID,
        proposal: dict[str, Any],
        contents: Mapping[str, File],
        still_current: Callable[[], bool],
    ) -> dict[str, Any]:
        directory = self.private_root / ("application-" + request.hex)
        confirmation = digest(proposal)
        try:
            retained = _load(directory)
        except FileNotFoundError:
            # The journal is written before anything else, so nothing has happened yet.
            directory.mkdir(mode=0o700, exist_ok=True)
        else:
            if retained["confirmation"] != confirmation:
                _fail("APPLICATION_IDEMPOTENCY_CONFLICT")
            return retained
        self._sync_directory(self.private_root)
        journal: dict[str, Any] = {
            "proposal": proposal,
            "confirmation": confirmation,
            "status": "preparing",
            "steps": [],
            "directories": [],
            "retained_versions": str(directory),
        }
        _save(directory, journal)
        escrow = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            self._stage(escrow, journal, contents)
            journal["status"] = "accepted"
            _save(directory, journal)  # Owner acceptance and all preimages precede mutation.
            self._create_directories(directory, journal, still_current)
            for row, step in zip(proposal["rows"], journal["steps"], strict=True):
                self._authorized(proposal, still_current)
                with _parent(self.root, row["path"]) as (parent, leaf, chain):
                    if (
                        chain != self._chain(journal, row)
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
            self._remove_directories(directory, journal, still_current)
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

    @staticmethod
    def _sync_directory(path: Path) -> None:
        descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            _sync(descriptor)
        finally:
            os.close(descriptor)

    def _authorized(self, proposal: dict[str, Any], still_current: Callable[[], bool]) -> None:
        if not still_current() or _git_identity(self.root) != proposal["git"]:
            _fail("APPLICATION_AUTHORITY_OR_GIT_CHANGED")

    def _stage(self, escrow: int, journal: dict[str, Any], contents: Mapping[str, File]) -> None:
        for index, row in enumerate(journal["proposal"]["rows"]):
            name = f"version-{index}"
            before = row["before"]
            if row["effect"] != "delete":
                source = contents[row["path"]]
                if source.fingerprint != row["hash"]:
                    _fail("APPLICATION_ACCEPTANCE_CHANGED")
                with suppress(FileNotFoundError):
                    os.unlink(name, dir_fd=escrow)
                fd = os.open(
                    name, os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=escrow
                )
                with os.fdopen(fd, "wb") as output:
                    output.write(source.content)
                    output.flush()
                    mode = row.get("mode") or (before["mode"] if before else 0o644)
                    mode = (mode | 0o111) if source.executable else (mode & ~0o111)
                    os.fchmod(output.fileno(), mode)
                    if before:
                        self._copy_metadata(row, output.fileno())
                    _sync(output.fileno())
            step = {
                "path": row["path"],
                "slot": name,
                "stage": _identity(escrow, name),
                "done": False,
            }
            journal["steps"].append(step)
            if before and row["effect"] != "delete" and step["stage"]["xattrs"] != before["xattrs"]:
                _fail("APPLICATION_METADATA_COPY_UNESTABLISHED")
        _sync(escrow)

    def _copy_metadata(self, row: dict[str, Any], output: int) -> None:
        with _parent(self.root, row["path"]) as (parent, leaf, _):
            original = os.open(leaf, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=parent)
            try:
                libc = ctypes.CDLL(None, use_errno=True)
                if libc.fcopyfile(original, output, None, 4) != 0:
                    _fail("APPLICATION_METADATA_COPY_UNESTABLISHED")
            finally:
                os.close(original)
        os.fchown(output, row["before"]["uid"], row["before"]["gid"])

    def _create_directories(
        self, directory: Path, journal: dict[str, Any], still_current: Callable[[], bool]
    ) -> None:
        proposal = journal["proposal"]
        for path in proposal.get("directories", []):
            self._authorized(proposal, still_current)
            row = next(item for item in proposal["rows"] if path in item["missing"])
            step: dict[str, Any] = {"path": path, "identity": None}
            with _parent(self.root, path) as (parent, leaf, chain):
                expected = self._chain(journal, row, path)
                if chain != expected or _directory(parent, leaf) is not None:
                    _fail("APPLICATION_CONCURRENT_CHANGE")
                journal["directories"].append(step)
                _save(directory, journal)
                _mkdir(parent, leaf)
                step["identity"] = _directory(parent, leaf)
                _sync(parent)
                _save(directory, journal)

    def _remove_directories(
        self, directory: Path, journal: dict[str, Any], still_current: Callable[[], bool]
    ) -> None:
        """Remove the empty directories a restored application had created."""
        proposal = journal["proposal"]
        for item in proposal.get("remove_directories", []):
            self._authorized(proposal, still_current)
            result = "removed"
            try:
                with _parent(self.root, item["path"]) as (parent, leaf, _):
                    found = _directory(parent, leaf)
                    if found is None:
                        result = "absent"
                    elif list(found) != item["identity"]:
                        result = "changed"
                    else:
                        _rmdir(parent, leaf)
                        _sync(parent)
            except FileNotFoundError:
                result = "absent"
            except (NotADirectoryError, ToolError):
                result = "changed"
            except OSError as error:
                if error.errno not in {errno.ENOTEMPTY, errno.EEXIST}:
                    raise
                result = "not_empty"
            journal.setdefault("removed_directories", []).append(
                {"path": item["path"], "result": result}
            )
            _save(directory, journal)

    @staticmethod
    def _chain(
        journal: dict[str, Any], row: dict[str, Any], until: str | None = None
    ) -> list[tuple[int, int]]:
        """Parent identities a path must have: those observed, then those this run created."""
        created = {item["path"]: item["identity"] for item in journal.get("directories", [])}
        chain = [tuple(item) for item in row["parents"]]
        for path in row.get("missing", []):
            if path == until:
                break
            chain.append(tuple(created.get(path) or ()))
        return cast(list[tuple[int, int]], chain)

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
        for item in journal.get("directories", []):
            if item["identity"] is None:
                # Stopped between creating the directory and recording it.
                with _placement_unknown(), _parent(self.root, item["path"]) as found:
                    item["identity"] = _directory(found[0], found[1])
        escrow = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            for row, step in zip(proposal["rows"], journal["steps"], strict=True):
                placed = False
                with _placement_unknown():
                    displaced = _identity(escrow, step["slot"])
                    retained = _same(
                        displaced, row["before"] if row["effect"] != "create" else None
                    )
                    try:
                        with _parent(self.root, row["path"]) as (parent, leaf, chain):
                            placed = chain == self._chain(journal, row) and _same(
                                _identity(parent, leaf),
                                step["stage"] if row["effect"] != "delete" else None,
                            )
                    except FileNotFoundError:
                        # A restore removes the directory it has just emptied.
                        placed = row["effect"] == "delete" and any(
                            row["path"].startswith(item["path"] + "/")
                            for item in journal.get("removed_directories", [])
                        )
                    placed = placed and retained
                established = placed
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
            if any(item["resolved"] for item in journal.get("recoveries", [])):
                return journal
            # Establish observed placement only. Never guess a rollback or
            # overwrite developer changes to finish an incomplete transaction.
            return self._establish(directory, journal, still_current)

    def recovery_preview(
        self,
        request: UUID,
        action: Literal["complete", "restore"],
        candidate: Checkpoint,
    ) -> dict[str, Any]:
        """Work out, from what is in the checkout now, how to finish or undo an application."""
        self._platform()
        journal = self._partial(request, candidate)
        rows, skipped, _ = self._recovery(request, journal, action, candidate)
        proposal = {
            "contract": "checkout-recovery.v1",
            "application": str(request),
            "action": action,
            "root": str(self.root),
            "project": journal["proposal"]["project"],
            "run": journal["proposal"]["run"],
            "generation": journal["proposal"]["generation"],
            "checkpoint": journal["proposal"]["checkpoint"],
            "journal": digest(journal),
            "git": _git_identity(self.root),
            "directories": self._directories(rows),
            "remove_directories": [
                item for item in reversed(journal.get("directories", [])) if item["identity"]
            ]
            if action == "restore"
            else [],
            "rows": rows,
            "skipped": skipped,
            "assumption": journal["proposal"]["assumption"],
        }
        proposal = json.loads(json.dumps(proposal))
        return {"proposal": proposal, "confirmation": digest(proposal)}

    def recover_partial(
        self,
        execution: UUID,
        preview: dict[str, Any],
        candidate: Checkpoint,
        confirmation: str,
        quiescent: bool,
        still_current: Callable[[], bool],
    ) -> dict[str, Any]:
        """Apply one previewed recovery and record its result in the original journal."""
        proposal = preview["proposal"]
        if not quiescent or confirmation != digest(proposal):
            _fail("APPLICATION_ACCEPTANCE_CHANGED")
        request = UUID(proposal["application"])
        with self._lock():
            original = self._partial(request, candidate)
            if digest(original) != proposal["journal"]:
                _fail("APPLICATION_RECOVERY_CHANGED")
            _, _, contents = self._recovery(request, original, proposal["action"], candidate)
            result = self._begin(execution, proposal, contents, still_current)
            return self._record(request, original, execution, result)

    def _record(
        self, request: UUID, original: dict[str, Any], execution: UUID, result: dict[str, Any]
    ) -> dict[str, Any]:
        proposal = result["proposal"]
        settled = result["status"] == "applied_under_quiescence" and not proposal["skipped"]
        original.setdefault("recoveries", []).append(
            {
                "execution": str(execution),
                "action": proposal["action"],
                "status": result["status"],
                "skipped": proposal["skipped"],
                "removed_directories": result.get("removed_directories", []),
                "resolved": settled,
            }
        )
        original["status"] = (
            "recovery_required"
            if not settled
            else "applied_under_quiescence"
            if proposal["action"] == "complete"
            else "restored"
        )
        _save(self.private_root / ("application-" + request.hex), original)
        return original

    def _partial(self, request: UUID, candidate: Checkpoint) -> dict[str, Any]:
        journal = self.inspect(request)
        proposal = journal["proposal"]
        if proposal["root"] != str(self.root) or not str(proposal["contract"]).startswith(
            "checkout-acceptance."
        ):
            _fail("APPLICATION_RECOVERY_CHANGED")
        if proposal["checkpoint"] != candidate.fingerprint:
            _fail("APPLICATION_RECOVERY_CHANGED")
        if journal["status"] in {"applied_under_quiescence", "restored"}:
            _fail("APPLICATION_RECOVERY_NOT_REQUIRED")
        return journal

    def _recovery(
        self,
        request: UUID,
        journal: dict[str, Any],
        action: str,
        candidate: Checkpoint,
    ) -> tuple[list[dict[str, Any]], list[dict[str, str]], dict[str, File]]:
        rows: list[dict[str, Any]] = []
        skipped: list[dict[str, str]] = []
        contents: dict[str, File] = {}
        steps = {item["path"]: item for item in journal["steps"]}
        for row in journal["proposal"]["rows"]:
            path, before = row["path"], row["before"]
            old = _image(before)
            new = (row["hash"], row["executable"]) if row["hash"] else None
            source, target = (old, new) if action == "complete" else (new, old)
            try:
                now = _image(self._row(path, None)["before"])
            except ToolError as error:
                skipped.append({"path": path, "reason": error.code})
                continue
            if now == target:
                continue
            if now != source:
                skipped.append({"path": path, "reason": "CONTENT_CHANGED_BY_SOMEONE_ELSE"})
                continue
            file: File | None = None
            if target is not None:
                file = (
                    candidate.files.get(path)
                    if action == "complete"
                    else self._preimage(request, steps.get(path), before)
                )
                if file is None or (file.fingerprint, file.executable) != target:
                    skipped.append({"path": path, "reason": "RETAINED_VERSION_CHANGED"})
                    continue
                contents[path] = file
            rows.append(self._row(path, file, before["mode"] if before else None))
        return rows, skipped, contents

    def _preimage(
        self, request: UUID, step: dict[str, Any] | None, before: dict[str, Any]
    ) -> File | None:
        if step is None:
            return None
        directory = self.private_root / ("application-" + request.hex)
        escrow = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            retained = _identity(escrow, step["slot"])
            if retained is None or retained["hash"] != before["hash"]:
                return None
            descriptor = os.open(step["slot"], os.O_RDONLY | os.O_NOFOLLOW, dir_fd=escrow)
            with os.fdopen(descriptor, "rb") as source:
                return File(source.read(8 * 1024**2 + 1), bool(before["mode"] & 0o111))
        finally:
            os.close(escrow)
