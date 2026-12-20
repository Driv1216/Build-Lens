"""Private Git object storage for candidate checkpoints."""

import fcntl
import json
import os
import stat
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from re import fullmatch
from threading import RLock
from types import MappingProxyType
from uuid import UUID

from buildlens.application.tools import Work
from buildlens.domain.build_workspace import Checkpoint, CheckpointIndex, File, FileIdentity
from buildlens.domain.source import digest
from buildlens.infrastructure.discovery.git import _git_bytes, _git_output
from buildlens.infrastructure.structural.reader import PosixSecureSourceReader

_MAX_FILES = 5000
_MAX_FILE_BYTES = 8 * 1024 * 1024
_MAX_TREE_BYTES = 64 * 1024 * 1024
_CONFIG = (
    "-c",
    "core.fsync=loose-object,reference",
    "-c",
    "core.attributesFile=/dev/null",
    "-c",
    "user.name=BuildLens",
    "-c",
    "user.email=buildlens@localhost",
    "-c",
    "commit.gpgsign=false",
)


class CheckpointStoreError(ValueError):
    pass


class GitCheckpoints:
    """Retain sealed trees under immutable refs without updating the approved run checkpoint."""

    def __init__(self, private_root: Path, run: UUID, max_storage_bytes: int = 2 * 1024**3) -> None:
        self._root = private_root / run.hex
        self._max_storage_bytes = max_storage_bytes
        self._mutex = RLock()
        self._depth = 0

    def initialize(self, work: Work) -> None:
        self._root.mkdir(mode=0o700)
        self._git(work, ["init", "--quiet", "--bare", "--template=", "--object-format=sha1"])

    def retain(self, checkpoint: Checkpoint, work: Work) -> str:
        with self._locked():
            return self._retain(checkpoint, work)

    def _retain(self, checkpoint: Checkpoint, work: Work) -> str:
        if len(checkpoint.files) > _MAX_FILES:
            raise CheckpointStoreError("CHECKPOINT_FILE_LIMIT")
        size = 0
        for file in checkpoint.files.values():
            work.remaining()
            size += len(file.content)
            if len(file.content) > _MAX_FILE_BYTES or size > _MAX_TREE_BYTES:
                raise CheckpointStoreError("CHECKPOINT_BYTE_LIMIT")
        snapshot = Checkpoint.from_files(checkpoint.files)
        if snapshot.fingerprint != checkpoint.fingerprint:
            raise CheckpointStoreError("CHECKPOINT_MANIFEST_MISMATCH")
        reference = self._reference(snapshot.fingerprint)
        retained = self._try_git(work, ["rev-parse", "--verify", reference])
        if retained is not None:
            # Reopening validates the manifest and all objects before dedup reuse.
            self.open(snapshot.fingerprint, work)
            self._store_index(snapshot, self._oid(retained.strip()), work)
            return self._oid(retained.strip())
        if self.storage_bytes(work) + size > self._max_storage_bytes:
            raise CheckpointStoreError("CHECKPOINT_STORAGE_QUOTA_EXHAUSTED")
        try:
            entries = self._write_entries(snapshot.files, work)
        except UnicodeError:
            raise CheckpointStoreError("CHECKPOINT_TEXT_ENCODING_UNSUPPORTED") from None
        tree = self._write_trees(entries, work)
        self._store_index(snapshot, tree, work)
        if self.storage_bytes(work) > self._max_storage_bytes:
            raise CheckpointStoreError("CHECKPOINT_STORAGE_QUOTA_EXHAUSTED")
        reference = self._reference(snapshot.fingerprint)
        retained = self._try_git(work, ["rev-parse", "--verify", reference])
        if retained is None:
            # The expected missing value prevents replacement by a concurrent writer.
            updated = self._try_git(work, ["update-ref", "--no-deref", reference, tree, "0" * 40])
            if updated is not None:
                return tree
            retained = self._try_git(work, ["rev-parse", "--verify", reference])
        if retained is None or retained.strip() != tree:
            raise CheckpointStoreError("CHECKPOINT_REFERENCE_CONFLICT")
        return tree

    def open(self, checkpoint: str, work: Work) -> Checkpoint:
        with self._locked():
            return self._open(checkpoint, work)

    def _open(self, checkpoint: str, work: Work) -> Checkpoint:
        reference = self._reference(checkpoint)
        rows = self._git(work, ["ls-tree", "--full-tree", "-rz", reference])
        entries = rows.split("\0")[:-1]
        if len(entries) > _MAX_FILES:
            raise CheckpointStoreError("CHECKPOINT_FILE_LIMIT")
        files: dict[str, File] = {}
        size = 0
        for row in entries:
            metadata, _, locator = row.partition("\t")
            parts = metadata.split(" ")
            if (
                len(parts) != 3
                or parts[0] not in {"100644", "100755"}
                or parts[1] != "blob"
                or locator in files
                or not locator
            ):
                raise CheckpointStoreError("CHECKPOINT_TREE_INVALID")
            oid = self._oid(parts[2])
            raw = self._blob(work, ["cat-file", "blob", oid], limit=_MAX_FILE_BYTES)
            size += len(raw)
            if size > _MAX_TREE_BYTES:
                raise CheckpointStoreError("CHECKPOINT_BYTE_LIMIT")
            files[locator] = File(raw, parts[0] == "100755")
        result = Checkpoint.from_files(files)
        if result.fingerprint != checkpoint:
            raise CheckpointStoreError("CHECKPOINT_MANIFEST_MISMATCH")
        return result

    def index(self, checkpoint: str, work: Work) -> CheckpointIndex:
        with self._locked():
            index, _ = self._index(checkpoint, work)
            return index

    def read(self, checkpoint: str, path: str, work: Work) -> File:
        with self._locked():
            index, objects = self._index(checkpoint, work)
            return self._read_entry(index, objects, path, work)

    def page(self, checkpoint: str, after: str, limit: int, work: Work) -> dict[str, File]:
        if not 1 <= limit <= 128:
            raise CheckpointStoreError("CHECKPOINT_PAGE_LIMIT_INVALID")
        with self._locked():
            index, objects = self._index(checkpoint, work)
            files: dict[str, File] = {}
            total = 0
            for path, identity in index.files.items():
                if path <= after:
                    continue
                if len(files) == limit or total + identity.size > work.source_limit:
                    break
                total += identity.size
                files[path] = self._read_entry(index, objects, path, work)
            if not files and any(path > after for path in index.files):
                raise CheckpointStoreError("CHECKPOINT_PAGE_BYTE_LIMIT")
            return files

    def _read_entry(
        self, index: CheckpointIndex, objects: dict[str, str], path: str, work: Work
    ) -> File:
        identity = index.files.get(path)
        if identity is None:
            raise CheckpointStoreError("CHECKPOINT_PATH_MISSING")
        work.charge(source_bytes=identity.size)
        raw = self._blob(work, ["cat-file", "blob", objects[path]], limit=_MAX_FILE_BYTES)
        result = File(raw, identity.executable)
        if len(raw) != identity.size or result.fingerprint != identity.fingerprint:
            raise CheckpointStoreError("CHECKPOINT_FILE_INTEGRITY_FAILED")
        return result

    def _store_index(self, checkpoint: Checkpoint, tree: str, work: Work) -> None:
        rows = self._tree_rows(tree, work)
        payload = {
            "contract": "build-candidate-index.v1",
            "tree": tree,
            "entries": [
                [path, file.fingerprint, file.executable, rows[path][1], len(file.content)]
                for path, file in sorted(checkpoint.files.items())
            ],
        }
        encoded = json.dumps(
            payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False
        ).encode()
        if len(encoded) > 4 * 1024**2:
            raise CheckpointStoreError("CHECKPOINT_INDEX_SIZE_LIMIT")
        oid = self._oid(
            self._blob(work, ["hash-object", "-w", "--no-filters", "--stdin"], input_data=encoded)
            .decode()
            .strip()
        )
        reference = "refs/buildlens/manifests/" + checkpoint.fingerprint
        existing = self._try_git(work, ["rev-parse", "--verify", reference])
        if existing is None:
            self._try_git(work, ["update-ref", "--no-deref", reference, oid, "0" * 40])
            existing = self._try_git(work, ["rev-parse", "--verify", reference])
        if existing is None or existing.strip() != oid:
            raise CheckpointStoreError("CHECKPOINT_INDEX_CONFLICT")

    def _index(self, checkpoint: str, work: Work) -> tuple[CheckpointIndex, dict[str, str]]:
        self._reference(checkpoint)
        raw = self._blob(
            work, ["show", "refs/buildlens/manifests/" + checkpoint], limit=4 * 1024**2
        )
        try:
            payload = json.loads(raw)
            if payload["contract"] != "build-candidate-index.v1" or not isinstance(
                payload["entries"], list
            ):
                raise ValueError()
            tree = self._oid(payload["tree"])
            if (
                self._git(work, ["rev-parse", "--verify", self._reference(checkpoint)]).strip()
                != tree
            ):
                raise ValueError()
            entries = payload["entries"]
            if len(entries) > _MAX_FILES or entries != sorted(entries, key=lambda row: row[0]):
                raise ValueError()
            identities: dict[str, FileIdentity] = {}
            objects: dict[str, str] = {}
            for path, blob, executable, oid, size in entries:
                if (
                    path in identities
                    or not isinstance(path, str)
                    or not fullmatch(r"[a-f0-9]{64}", blob)
                    or type(executable) is not bool
                    or type(size) is not int
                    or not 0 <= size <= _MAX_FILE_BYTES
                ):
                    raise ValueError()
                identities[path] = FileIdentity(blob, executable, size)
                objects[path] = self._oid(oid)
            Checkpoint.from_files({path: File(b"") for path in identities})
            if sum(item.size for item in identities.values()) > _MAX_TREE_BYTES:
                raise ValueError()
            expected = digest(
                {
                    "contract": "build-candidate-tree.v1",
                    "files": [
                        (path, item.fingerprint, item.executable)
                        for path, item in identities.items()
                    ],
                }
            )
            rows = self._tree_rows(tree, work)
            if (
                expected != checkpoint
                or len(rows) != len(identities)
                or any(
                    rows.get(path) != ("100755" if item.executable else "100644", objects[path])
                    for path, item in identities.items()
                )
            ):
                raise ValueError()
            return CheckpointIndex(checkpoint, MappingProxyType(identities)), objects
        except (ValueError, KeyError, TypeError):
            raise CheckpointStoreError("CHECKPOINT_INDEX_INTEGRITY_FAILED") from None

    def _tree_rows(self, tree: str, work: Work) -> dict[str, tuple[str, str]]:
        raw = self._git(work, ["ls-tree", "--full-tree", "-rz", self._oid(tree)])
        rows: dict[str, tuple[str, str]] = {}
        for row in raw.split("\0")[:-1]:
            metadata, _, path = row.partition("\t")
            mode, kind, oid = metadata.split(" ")
            if kind != "blob" or mode not in {"100644", "100755"} or path in rows:
                raise CheckpointStoreError("CHECKPOINT_TREE_INVALID")
            rows[path] = (mode, self._oid(oid))
        return rows

    def materialize(self, checkpoint: str, destination: Path, work: Work) -> Checkpoint:
        with self._locked():
            return self._materialize(checkpoint, destination, work)

    def _materialize(self, checkpoint: str, destination: Path, work: Work) -> Checkpoint:
        """Create a disposable detached worktree from a reverified private tree."""
        expected = self.open(checkpoint, work)
        reference = self._reference(checkpoint)
        tree = self._oid(self._git(work, ["rev-parse", "--verify", reference]).strip())
        commit = self._oid(
            self._git(
                work, ["commit-tree", tree], input_text=f"BuildLens checkpoint {checkpoint}\n"
            ).strip()
        )
        if not destination.is_absolute() or destination.exists():
            raise CheckpointStoreError("CHECKPOINT_DESTINATION_NOT_EMPTY")
        self._git(
            work,
            [
                "worktree",
                "add",
                "--detach",
                "--no-checkout",
                str(destination),
                commit,
            ],
        )
        try:
            # These are private objects in an empty target. No attributes or
            # executable filters from the developer's repository are inherited.
            result = _git_output(
                str(destination),
                ["read-tree", "--reset", "-u", commit],
                work.remaining(),
                configuration=_CONFIG,
                executable="/usr/bin/git",
                cancelled=work.cancelled,
            )
            work.remaining()
            if result is None:
                raise CheckpointStoreError("CHECKPOINT_MATERIALIZATION_FAILED")
            reader = PosixSecureSourceReader()
            root = destination.stat()
            for locator, file in expected.files.items():
                work.remaining()
                captured = reader.read(
                    str(destination), locator, _MAX_FILE_BYTES, (root.st_dev, root.st_ino)
                )
                executable = bool((destination / locator).stat().st_mode & 0o111)
                if captured.data != file.content or executable != file.executable:
                    raise CheckpointStoreError("CHECKPOINT_MATERIALIZATION_MISMATCH")
        except BaseException:
            # Keep the failed worktree registered so an operator can inspect
            # interruption. Removal belongs to the retention cleanup path.
            raise
        return expected

    def storage_bytes(self, work: Work) -> int:
        with self._locked():
            lines = self._git(work, ["count-objects", "-v"]).splitlines()
            values = dict(line.split(": ", 1) for line in lines)
            return (int(values["size"]) + int(values["size-pack"])) * 1024

    def collect(self, pins: frozenset[str], work: Work) -> dict[str, int]:
        """Collect only unpublished checkpoints. Accepted history stays pinned.

        The native owner supplies baseline, current, rollback and evidence pins.
        Registered worktrees prevent collection until their own cleanup succeeds.
        No developer Git directory or checkout is involved.
        """
        if not pins:
            raise CheckpointStoreError("CHECKPOINT_RETENTION_PINS_REQUIRED")
        with self._locked():
            for checkpoint in pins:
                self.open(checkpoint, work)
            worktrees = self._git(work, ["worktree", "list", "--porcelain", "-z"])
            if worktrees.count("worktree ") > 1:
                raise CheckpointStoreError("CHECKPOINT_WORKTREE_CLEANUP_REQUIRED")
            rows = self._git(
                work,
                [
                    "for-each-ref",
                    "--format=%(refname) %(objectname)",
                    "refs/buildlens/checkpoints/",
                    "refs/buildlens/manifests/",
                ],
            )
            removed = 0
            for line in rows.splitlines():
                reference, oid = line.split(" ", 1)
                checkpoint = reference.rsplit("/", 1)[-1]
                manifest_reference = "refs/buildlens/manifests/" + checkpoint
                if reference not in {self._reference(checkpoint), manifest_reference}:
                    raise CheckpointStoreError("CHECKPOINT_REFERENCE_INVALID")
                if checkpoint not in pins:
                    self._git(work, ["update-ref", "--no-deref", "-d", reference, self._oid(oid)])
                    removed += int(reference != manifest_reference)
            # All object writers and readers use the same OS lock. Reflogs are
            # disabled for this private store; pins are its retained authority.
            self._git(work, ["-c", "gc.reflogExpire=never", "gc", "--prune=now", "--quiet"])
            return {
                "removed_unpublished_checkpoints": removed,
                "storage_bytes": self.storage_bytes(work),
            }

    @contextmanager
    def _locked(self) -> Iterator[None]:
        with self._mutex:
            if self._depth:
                self._depth += 1
                try:
                    yield
                finally:
                    self._depth -= 1
                return
            directory = os.open(self._root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                info = os.fstat(directory)
                if info.st_uid != os.getuid() or info.st_mode & 0o077:
                    raise CheckpointStoreError("CHECKPOINT_STORE_PERMISSIONS")
                descriptor = os.open(
                    "buildlens.lock",
                    os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK,
                    0o600,
                    dir_fd=directory,
                )
                try:
                    lock_info = os.fstat(descriptor)
                    if (
                        not stat.S_ISREG(lock_info.st_mode)
                        or lock_info.st_uid != os.getuid()
                        or lock_info.st_nlink != 1
                        or lock_info.st_mode & 0o077
                    ):
                        raise CheckpointStoreError("CHECKPOINT_STORE_LOCK_UNSAFE")
                    # Bounded work operations should not block behind an unknown
                    # publisher or collection process.
                    try:
                        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    except BlockingIOError:
                        raise CheckpointStoreError("CHECKPOINT_STORE_BUSY") from None
                    self._depth = 1
                    try:
                        yield
                    finally:
                        self._depth = 0
                        fcntl.flock(descriptor, fcntl.LOCK_UN)
                finally:
                    os.close(descriptor)
            finally:
                os.close(directory)

    def _write_entries(self, files: Mapping[str, File], work: Work) -> dict[str, list[str]]:
        directories: dict[str, list[str]] = {"": []}
        objects: dict[str, str] = {}
        for locator, file in files.items():
            work.remaining()
            fingerprint = file.fingerprint
            if fingerprint not in objects:
                objects[fingerprint] = self._oid(
                    self._blob(
                        work,
                        ["hash-object", "-w", "--no-filters", "--stdin"],
                        input_data=file.content,
                    )
                    .decode("ascii")
                    .strip()
                )
            parent, _, name = locator.rpartition("/")
            mode = "100755" if file.executable else "100644"
            directories.setdefault(parent, []).append(f"{mode} blob {objects[fingerprint]}\t{name}")
            while parent:
                parent = parent.rpartition("/")[0]
                directories.setdefault(parent, [])
        return directories

    def _write_trees(self, directories: dict[str, list[str]], work: Work) -> str:
        for path in sorted(directories, key=lambda directory: directory.split("/"), reverse=True):
            records = "".join(record + "\0" for record in directories[path])
            tree = self._oid(self._git(work, ["mktree", "-z"], input_text=records).strip())
            if path == "":
                return tree
            parent, _, name = path.rpartition("/")
            directories[parent].append(f"040000 tree {tree}\t{name}")
        raise CheckpointStoreError("CHECKPOINT_TREE_MISSING")

    def _blob(
        self,
        work: Work,
        arguments: list[str],
        *,
        input_data: bytes | None = None,
        limit: int = 8 * 1024 * 1024,
    ) -> bytes:
        result: bytes | None = _git_bytes(
            str(self._root),
            arguments,
            work.remaining(),
            input_data,
            limit,
            _CONFIG,
            executable="/usr/bin/git",
            cancelled=work.cancelled,
            metadata=(str(self._root), str(self._root / "objects")),
        )
        work.remaining()
        if result is None:
            raise CheckpointStoreError("CHECKPOINT_GIT_UNAVAILABLE")
        return result

    def _git(
        self,
        work: Work,
        arguments: list[str],
        *,
        input_text: str | None = None,
        limit: int = 8 * 1024 * 1024,
    ) -> str:
        result = self._try_git(work, arguments, input_text=input_text, limit=limit)
        if result is None:
            raise CheckpointStoreError("CHECKPOINT_GIT_UNAVAILABLE")
        return result

    def _try_git(
        self,
        work: Work,
        arguments: list[str],
        *,
        input_text: str | None = None,
        limit: int = 8 * 1024 * 1024,
    ) -> str | None:
        result: str | None = _git_output(
            str(self._root),
            arguments,
            work.remaining(),
            input_text,
            limit,
            _CONFIG,
            executable="/usr/bin/git",
            cancelled=work.cancelled,
            metadata=(
                None if arguments[0] == "init" else (str(self._root), str(self._root / "objects"))
            ),
        )
        work.remaining()
        return result

    @staticmethod
    def _reference(checkpoint: str) -> str:
        if not fullmatch(r"[a-f0-9]{64}", checkpoint):
            raise CheckpointStoreError("CHECKPOINT_ID_INVALID")
        return f"refs/buildlens/checkpoints/{checkpoint}"

    @staticmethod
    def _oid(value: str) -> str:
        if not fullmatch(r"[a-f0-9]{40}", value):
            raise CheckpointStoreError("CHECKPOINT_GIT_OBJECT_INVALID")
        return value
