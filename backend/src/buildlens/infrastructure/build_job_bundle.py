"""Append a sealed, data-only candidate layer to an admitted guest initramfs."""

import base64
import gzip
import json
import os
import shutil
from collections.abc import Iterator
from typing import BinaryIO

from buildlens.domain.build_execution import GuestJob
from buildlens.domain.build_workspace import Checkpoint
from buildlens.domain.runtime_exploration import ServiceJob


def _entry(name: str, content: bytes, ordinal: int, mode: int) -> Iterator[bytes]:
    filename = name.encode("utf-8") + b"\0"
    numbers = (ordinal, mode, 0, 0, 1, 0, len(content), 0, 0, 0, 0, len(filename), 0)
    header = b"070701" + b"".join(f"{value:08x}".encode("ascii") for value in numbers) + filename
    yield header + bytes(-len(header) % 4)
    yield content
    yield bytes(-len(content) % 4)


def assemble(
    base: BinaryIO,
    output: BinaryIO,
    checkpoint: Checkpoint,
    job: GuestJob | ServiceJob,
    *,
    memory_mib: int,
    cpus: int,
    pids: int = 96,
) -> None:
    job.validate_candidate(checkpoint)
    verified = Checkpoint.from_files(checkpoint.files)
    if verified.fingerprint != checkpoint.fingerprint or len(verified.files) > 5000:
        raise ValueError("EXECUTION_MANIFEST_INVALID")
    if sum(len(file.content) for file in verified.files.values()) > 64 * 1024**2:
        raise ValueError("EXECUTION_SOURCE_LIMIT")
    manifest = json.dumps(
        {
            "contract": "build-candidate-tree.v1",
            "files": [
                (path, file.fingerprint, file.executable)
                for path, file in sorted(verified.files.items())
            ],
        },
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )
    descriptor = {
        "manifest": manifest,
        "recipe": job.recipe,
        "target": job.target,
        "stdin": ""
        if isinstance(job, ServiceJob)
        else base64.b64encode(job.stdin.encode()).decode(),
        "seconds": job.seconds,
        "output_bytes": job.output_bytes,
        "memory_mib": memory_mib,
        "pids": pids,
        "cpu": cpus,
        "dependencies": "none" if isinstance(job, ServiceJob) else job.dependencies,
        "lock_path": "" if isinstance(job, ServiceJob) else job.lock_path,
    }
    if isinstance(job, ServiceJob):
        descriptor["service"] = job.model_dump(mode="json")
    elif job.probes:
        descriptor["probes"] = [item.model_dump(mode="json") for item in job.probes]
        descriptor["restart_between_probes"] = job.restart_between_probes
    shutil.copyfileobj(base, output, 1024**2)
    with gzip.GzipFile(filename="", fileobj=output, mode="wb", mtime=0) as layer:
        ordinal = 1

        def write(name: str, data: bytes, mode: int) -> None:
            nonlocal ordinal
            for chunk in _entry(name, data, ordinal, mode):
                layer.write(chunk)
            ordinal += 1

        write("buildlens-job", b"", 0o40700)
        write("buildlens-job/source", b"", 0o40700)
        write(
            "buildlens-job/job.json",
            json.dumps(descriptor, sort_keys=True, separators=(",", ":")).encode(),
            0o100400,
        )
        directories: set[str] = set()
        for path, file in sorted(verified.files.items()):
            parent = path.rpartition("/")[0]
            needed = []
            while parent:
                needed.append(parent)
                parent = parent.rpartition("/")[0]
            for parent in reversed(needed):
                if parent not in directories:
                    write("buildlens-job/source/" + parent, b"", 0o40700)
                    directories.add(parent)
            write("buildlens-job/source/" + path, file.content, 0o100400)
        write("TRAILER!!!", b"", 0)
    output.flush()
    os.fsync(output.fileno())
