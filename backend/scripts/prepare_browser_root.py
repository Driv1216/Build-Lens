"""Prepare pinned public OCI inputs for the offline ARM64 browser root.

This downloads verified artifacts only. It neither runs image commands nor enables a profile.
The measured filesystem and real renderer/broker qualification are separate steps.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.request import Request, urlopen

VERSION = "1.64.1"
REGISTRY = "https://mcr.microsoft.com/v2/playwright/python"
ARM_MANIFEST = "e731c79aba1c9d777b77ed85f0c0111531cbaa24ecba90fe65ad7b7438e89c40"


def sha256(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def fetch(url: str, path: Path, expected: str, size: int) -> None:
    if path.exists():
        if path.is_symlink() or path.stat().st_size != size or sha256(path) != expected:
            raise ValueError("Cached browser artifact identity changed")
        return
    temporary = path.with_suffix(".partial")
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        observed = hashlib.sha256()
        length = 0
        request = Request(url, headers={"Accept": "application/vnd.oci.image.manifest.v1+json"})
        with os.fdopen(fd, "wb") as output, urlopen(request, timeout=120) as response:
            if not response.url.startswith("https://"):
                raise ValueError("Browser artifact redirected outside HTTPS")
            while data := response.read(1024**2):
                length += len(data)
                if length > size:
                    raise ValueError("Browser artifact exceeded pinned length")
                observed.update(data)
                output.write(data)
            output.flush()
            os.fsync(output.fileno())
        if length != size or observed.hexdigest() != expected:
            raise ValueError("Browser artifact digest mismatch")
        os.rename(temporary, path)
        print(json.dumps({"artifact": expected, "bytes": length}), flush=True)
    finally:
        temporary.unlink(missing_ok=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cache", type=Path)
    args = parser.parse_args()
    root = args.cache
    if not root.is_absolute() or root.resolve() != root:
        parser.error("Use a canonical absolute private cache path")
    root.mkdir(mode=0o700, exist_ok=True)
    if root.is_symlink() or root.stat().st_uid != os.getuid() or root.stat().st_mode & 0o077:
        parser.error("Browser cache must be private and owned by this operator")
    manifest_path = root / "arm64-manifest.json"
    fetch(REGISTRY + "/manifests/sha256:" + ARM_MANIFEST, manifest_path, ARM_MANIFEST, 1062)
    manifest = json.loads(manifest_path.read_bytes())
    entries = [manifest["config"], *manifest["layers"]]
    if len(entries) > 12 or sum(e["size"] for e in entries) > 4 * 1024**3:
        raise ValueError("Browser closure exceeds operator preparation bounds")

    def download(entry: dict) -> None:
        digest = entry["digest"]
        if (
            not digest.startswith("sha256:")
            or len(digest) != 71
            or any(c not in "0123456789abcdef" for c in digest[7:])
        ):
            raise ValueError("Unsupported browser artifact encoding")
        fetch(REGISTRY + "/blobs/" + digest, root / digest[7:], digest[7:], entry["size"])

    with ThreadPoolExecutor(max_workers=3) as pool:
        list(pool.map(download, entries))
    config = json.loads((root / manifest["config"]["digest"][7:]).read_bytes())
    if config["architecture"] != "arm64" or config["os"] != "linux":
        raise ValueError("Browser platform mismatch")
    identity = {
        "version": "browser-oci-inputs.v1",
        "playwright": VERSION,
        "platform": "linux-arm64",
        "registry": REGISTRY,
        "manifest": "sha256:" + ARM_MANIFEST,
        "artifacts": entries,
        "status": "downloaded_not_qualified",
        "network_execution": False,
    }
    (root / "inputs.json").write_text(json.dumps(identity, sort_keys=True, indent=2) + "\n")
    print(
        json.dumps({"status": "downloaded_not_qualified", "bytes": sum(e["size"] for e in entries)})
    )


if __name__ == "__main__":
    main()
