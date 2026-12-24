"""The Git tool's private index copy must keep Git's own racy-edit protection."""

import os
import subprocess
from pathlib import Path
from time import monotonic

from buildlens.application.tools import Work
from buildlens.infrastructure.discovery.tool_git import GitTools


def _git(root: Path, *arguments: str) -> None:
    identity = ("-c", "user.name=t", "-c", "user.email=t@example.invalid")
    subprocess.run(["git", *identity, *arguments], cwd=root, check=True, capture_output=True)


def test_a_same_size_edit_in_the_index_tick_is_still_reported(tmp_path: Path) -> None:
    root = tmp_path / "repository"
    root.mkdir()
    source = root / "a.txt"
    source.write_text("one\n")
    stamp = 1_700_000_000_000_000_000
    os.utime(source, ns=(stamp, stamp))
    _git(root, "init", "-q")
    _git(root, "add", "a.txt")
    _git(root, "commit", "-qm", "first")
    # Same size, same inode, same time as both the recorded entry and the index file.
    source.write_text("two\n")
    os.utime(source, ns=(stamp, stamp))
    os.utime(root / ".git" / "index", ns=(stamp, stamp))

    shadow = tmp_path / "shadow"
    shadow.mkdir()
    work = Work(monotonic() + 30)
    record = root.stat()
    GitTools(None)._capture_metadata(  # type: ignore[arg-type]
        root, (record.st_dev, record.st_ino), shadow, work
    )
    changed = GitTools._call(
        root,
        ["-c", "core.trustctime=false", "status", "--porcelain"],
        work,
        shadow=shadow,
    )
    assert changed.split() == ["M", "a.txt"]
