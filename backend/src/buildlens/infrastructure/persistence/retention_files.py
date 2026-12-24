"""Count regular files below known private keys, without opening files or following links."""

from __future__ import annotations

import os
import stat
from pathlib import Path
from typing import Any

from sqlalchemy import Connection, text

from buildlens.core.config import Settings


def _raise(error: OSError) -> None:
    raise error


def private_files(db: Connection, settings: Settings) -> list[dict[str, Any]]:
    areas = [
        ("skill_quarantine", settings.skill_artifact_root, "SELECT id,id FROM projects"),
        (
            "build_checkpoints",
            settings.build_workspace_root,
            "SELECT project_id,id FROM build_runs",
        ),
    ]
    result = []
    for kind, root, query in areas:
        if not root:
            continue
        base = Path(root).expanduser()
        for project, key in db.execute(text(query + " ORDER BY 1,2")):
            directory = base / (key.hex if kind == "build_checkpoints" else str(key))
            entry: dict[str, Any] = {"kind": kind, "project_id": str(project)}
            if kind == "build_checkpoints":
                entry["run_id"] = str(key)
            try:
                if (
                    not base.is_absolute()
                    or base.is_symlink()
                    or directory.is_symlink()
                    or ".buildlens-eval" in directory.resolve().parts
                ):
                    entry["unmeasured"] = "unsafe_directory"
                elif not directory.exists():
                    continue
                else:
                    files = size = 0
                    for _, dirs, names, fd in os.fwalk(
                        directory, onerror=_raise, follow_symlinks=False
                    ):
                        dirs[:] = [d for d in dirs if d not in {".buildlens-eval", ".env"}]
                        for name in names:
                            if name == ".env":
                                continue
                            info = os.stat(name, dir_fd=fd, follow_symlinks=False)
                            if stat.S_ISREG(info.st_mode):
                                files += 1
                                size += info.st_size
                    entry.update(bytes=size, files=files)
            except (OSError, RuntimeError):
                entry["unmeasured"] = "unavailable"
            result.append(entry)
    return result
