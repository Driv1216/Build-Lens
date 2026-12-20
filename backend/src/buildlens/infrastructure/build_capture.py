"""Capture the exact admitted snapshot bytes for a private candidate baseline."""

import os
import stat
from hashlib import sha256

from buildlens.application.tool_sources import Inventory, Reader, root_identity
from buildlens.application.tools import Scope, ToolError, Work
from buildlens.domain.build_workspace import Checkpoint, File
from buildlens.domain.source import screen_content
from buildlens.infrastructure.structural.reader import directory_at


def capture_snapshot(inventory: Inventory, reader: Reader, scope: Scope, work: Work) -> Checkpoint:
    snapshot = inventory.snapshot(scope)
    if snapshot.scan_status != "complete" or snapshot.legacy_unverified:
        raise ToolError("BUILD_SNAPSHOT_INCOMPLETE", "denied")
    root, identity = root_identity(snapshot)
    files: dict[str, File] = {}
    after = ""
    total = 0
    root_fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        observed = os.fstat(root_fd)
        if (observed.st_dev, observed.st_ino) != identity:
            raise ToolError("BUILD_ROOT_CHANGED", "conflict")
        while True:
            work.remaining()
            page = inventory.files(scope, "", after, 100)
            if not page:
                break
            for artifact in page:
                if artifact.locator <= after:
                    raise ToolError("BUILD_CAPTURE_CURSOR_INVALID", "integrity_failed")
                expected = artifact.content_fingerprint
                if expected is None or artifact.fingerprint_status != "fingerprinted":
                    raise ToolError("BUILD_INPUT_FINGERPRINT_REQUIRED", "denied")
                if len(files) >= 5000:
                    raise ToolError("BUILD_CAPTURE_FILE_LIMIT", "denied")
                parent, _, name = artifact.locator.rpartition("/")
                descriptor = directory_at(root_fd, parent)
                try:
                    before = os.stat(name, dir_fd=descriptor, follow_symlinks=False)
                    if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1:
                        raise ToolError("BUILD_INPUT_TYPE_UNSUPPORTED", "denied")
                    data = reader.read_with_timeout(
                        root,
                        artifact.locator,
                        min(8 * 1024**2, 64 * 1024**2 - total),
                        identity,
                        work.remaining(),
                    ).data
                    after_read = os.stat(name, dir_fd=descriptor, follow_symlinks=False)
                    fields = (
                        "st_dev",
                        "st_ino",
                        "st_size",
                        "st_mode",
                        "st_mtime_ns",
                        "st_ctime_ns",
                    )
                    if any(
                        getattr(before, field) != getattr(after_read, field) for field in fields
                    ):
                        raise ToolError("BUILD_SOURCE_CHANGED", "conflict")
                finally:
                    os.close(descriptor)
                total += len(data)
                if sha256(data).hexdigest() != expected.digest:
                    raise ToolError("BUILD_SOURCE_CHANGED", "conflict")
                # Preserve opaque assets and declared source encodings in the
                # sealed input. Text edits retain the stricter decoding policy.
                screen_content(data.decode("utf-8", errors="ignore"))
                files[artifact.locator] = File(data, executable=bool(before.st_mode & 0o111))
                after = artifact.locator
    finally:
        reader.close()
        os.close(root_fd)
    return Checkpoint.from_files(files)
