"""Flatten pinned OCI inputs without creating host symlinks or running image code.

The resulting root remains unqualified. Only the operator's measured image builder may
attach it read-only to a guest, and renderer/broker admission is a separate real-VM gate.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import tarfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

if __package__:
    from .prepare_browser_root import ARM_MANIFEST, VERSION, sha256
else:
    from prepare_browser_root import ARM_MANIFEST, VERSION, sha256

MAX_FILES = 180_000
MAX_BYTES = 8 * 1024**3


@dataclass(frozen=True)
class Entry:
    kind: str
    mode: int
    payload: str = ""
    size: int = 0


class Overlay:
    """Linux path semantics in memory; file content lives in flat private objects."""

    def __init__(self, objects: Path) -> None:
        self.objects = objects
        objects.mkdir(mode=0o700, exist_ok=True)
        self.entries: dict[str, Entry] = {}
        self.bytes = 0

    @staticmethod
    def name(raw: str) -> str:
        if "\x00" in raw or raw.startswith("/") or len(raw) > 4096:
            raise ValueError("Invalid OCI relative path")
        parts = PurePosixPath(raw).parts
        if ".." in parts:
            raise ValueError("OCI path escapes root")
        return "/".join(p for p in parts if p != ".")

    def resolve(self, raw: str, *, follow_final: bool = False) -> str:
        name = self.name(raw)
        parts = name.split("/") if name else []
        for _ in range(40):
            changed = False
            limit = len(parts) if follow_final else max(0, len(parts) - 1)
            for index in range(limit):
                key = "/".join(parts[: index + 1])
                entry = self.entries.get(key)
                if entry is None or entry.kind != "symlink":
                    continue
                target = PurePosixPath(entry.payload)
                resolved = [] if target.is_absolute() else parts[:index]
                for part in target.parts:
                    if part in ("/", "."):
                        continue
                    if part == "..":
                        if not resolved:
                            raise ValueError("OCI symlink escapes virtual root")
                        resolved.pop()
                    else:
                        resolved.append(part)
                parts = resolved + parts[index + 1 :]
                changed = True
                break
            if not changed:
                return "/".join(parts)
        raise ValueError("OCI symlink cycle")

    def remove(self, name: str, *, children_only: bool = False) -> None:
        for key in tuple(self.entries):
            if key.startswith(name + "/") or (key == name and not children_only):
                del self.entries[key]

    def layer(self, source: Path) -> None:
        # Whiteouts apply to the previous layer, never entries newly added by this one.
        whiteouts: list[tuple[str, bool]] = []
        with tarfile.open(source, "r|*") as archive:
            for item in archive:
                name = self.name(item.name)
                base = PurePosixPath(name).name
                if base.startswith(".wh."):
                    parent = str(PurePosixPath(name).parent)
                    parent = "" if parent == "." else self.resolve(parent, follow_final=True)
                    if base == ".wh..wh..opq":
                        whiteouts.append((parent, True))
                    else:
                        whiteouts.append(("/".join(filter(None, (parent, base[4:]))), False))
        for name, children_only in whiteouts:
            if name:
                self.remove(name, children_only=children_only)
            elif children_only:
                self.entries.clear()
        with tarfile.open(source, "r|*") as archive:
            for item in archive:
                name = self.name(item.name)
                if not name or PurePosixPath(name).name.startswith(".wh."):
                    continue
                name = self.resolve(name)
                mode = item.mode & 0o777  # No image-supplied setuid/setgid authority.
                if item.isdir():
                    existing = self.entries.get(name)
                    if existing is not None and existing.kind != "directory":
                        self.remove(name)
                    entry = Entry("directory", mode)
                elif item.issym():
                    if "\x00" in item.linkname or len(item.linkname) > 4096:
                        raise ValueError("Invalid OCI symlink")
                    self.remove(name)
                    entry = Entry("symlink", mode, item.linkname)
                elif item.islnk():
                    target = self.resolve(item.linkname, follow_final=True)
                    entry = self.entries.get(target)
                    if entry is None or entry.kind != "file":
                        raise ValueError("OCI hardlink target is not a regular file")
                    self.remove(name)
                elif item.isfile():
                    self.bytes += item.size
                    if item.size < 0 or self.bytes > MAX_BYTES:
                        raise ValueError("OCI expanded byte limit exceeded")
                    content = archive.extractfile(item)
                    if content is None:
                        raise ValueError("Missing OCI file content")
                    temporary = self.objects / "incoming"
                    observed = hashlib.sha256()
                    remaining = item.size
                    with temporary.open("xb") as output:
                        while remaining:
                            data = content.read(min(1024**2, remaining))
                            if not data:
                                raise ValueError("Truncated OCI file")
                            observed.update(data)
                            output.write(data)
                            remaining -= len(data)
                    key = observed.hexdigest()
                    destination = self.objects / key
                    if destination.exists():
                        temporary.unlink()
                    else:
                        temporary.rename(destination)
                    self.remove(name)
                    entry = Entry("file", mode, key, item.size)
                else:
                    # Device/FIFO/socket nodes are supplied by the protected guest, never OCI.
                    continue
                self.entries[name] = entry
                if len(self.entries) > MAX_FILES:
                    raise ValueError("OCI entry count exceeded")

    def add_tree(self, root: Path, destination: str) -> None:
        for source in sorted(root.rglob("*")):
            if source.is_symlink():
                raise ValueError("Operator overlay must contain no host symlinks")
            name = self.name(destination + "/" + source.relative_to(root).as_posix())
            if source.is_dir():
                self.entries[name] = Entry("directory", 0o755)
            elif source.is_file():
                size = source.stat().st_size
                self.bytes += size
                if self.bytes > MAX_BYTES:
                    raise ValueError("Operator overlay byte limit exceeded")
                key = sha256(source)
                target = self.objects / key
                if not target.exists():
                    with source.open("rb") as incoming, target.open("xb") as output:
                        while data := incoming.read(1024**2):
                            output.write(data)
                self.entries[name] = Entry("file", source.stat().st_mode & 0o755, key, size)
        if len(self.entries) > MAX_FILES:
            raise ValueError("Operator overlay entry limit exceeded")

    def write_tar(self, stream: object) -> None:
        # Linux symlink metadata is emitted directly into the builder pipe. The host
        # filesystem never resolves an image path, including absolute symlink targets.
        for name in tuple(self.entries):
            for parent in PurePosixPath(name).parents:
                if str(parent) != ".":
                    self.entries.setdefault(str(parent), Entry("directory", 0o755))
        with tarfile.open(fileobj=stream, mode="w|", format=tarfile.PAX_FORMAT) as archive:
            for name, entry in sorted(self.entries.items()):
                item = tarfile.TarInfo(name)
                item.uid = item.gid = item.mtime = 0
                item.mode = entry.mode
                if entry.kind == "directory":
                    item.type = tarfile.DIRTYPE
                    archive.addfile(item)
                elif entry.kind == "symlink":
                    item.type = tarfile.SYMTYPE
                    item.linkname = entry.payload
                    archive.addfile(item)
                else:
                    item.size = entry.size
                    with (self.objects / entry.payload).open("rb") as content:
                        archive.addfile(item, content)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cache", type=Path)
    parser.add_argument("--playwright-site", required=True, type=Path)
    parser.add_argument("--lock", required=True, type=Path)
    parser.add_argument("--mksquashfs", required=True, type=Path)
    args = parser.parse_args()
    root = args.cache
    if not root.is_absolute() or root.resolve() != root or root.stat().st_mode & 0o077:
        parser.error("Use a canonical private operator cache")
    if root.stat().st_uid != os.getuid():
        parser.error("Cache owner differs from operator")
    manifest_path = root / "arm64-manifest.json"
    if sha256(manifest_path) != ARM_MANIFEST:
        raise ValueError("Pinned OCI manifest changed")
    manifest = json.loads(manifest_path.read_bytes())
    overlay = Overlay(root / "objects")
    for layer in manifest["layers"]:
        key = layer["digest"].removeprefix("sha256:")
        source = root / key
        if source.stat().st_size != layer["size"] or sha256(source) != key:
            raise ValueError("OCI input identity changed")
        overlay.layer(source)
        print(json.dumps({"layer": key, "files": len(overlay.entries)}), flush=True)
    overlay.add_tree(args.playwright_site, "opt/buildlens/python")
    browser_paths = sorted(
        name
        for name in overlay.entries
        if name.endswith("/chrome") and name.startswith("ms-playwright/chromium-")
    )
    if len(browser_paths) != 1 or "usr/bin/python3.12" not in overlay.entries:
        raise ValueError("Pinned browser or Python ABI is missing")
    # Writable resources must be mounted privately by the supervisor over these roots.
    for name in ("dev", "proc", "run", "tmp", "sys"):
        overlay.remove(name)
        overlay.entries[name] = Entry("directory", 0o755)
    output = root / "browser-root.squashfs"
    if output.exists():
        raise ValueError("Refusing to replace an existing measured browser root")
    builder_hash = sha256(args.mksquashfs)
    process = subprocess.Popen(
        [
            str(args.mksquashfs),
            "-",
            str(output),
            "-tar",
            "-noappend",
            "-all-root",
            "-no-xattrs",
            "-no-progress",
            "-processors",
            "2",
            "-comp",
            "gzip",
            "-mem",
            "256M",
            "-mkfs-time",
            "0",
        ],
        stdin=subprocess.PIPE,
    )
    try:
        assert process.stdin is not None
        overlay.write_tar(process.stdin)
        process.stdin.close()
        if process.wait() != 0:
            raise ValueError("Read-only browser root builder failed")
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()
    identity = {
        "version": "browser-root.v1",
        "oci_manifest": ARM_MANIFEST,
        "playwright": VERSION,
        "playwright_lock": sha256(args.lock),
        "builder": builder_hash,
        "builder_script": sha256(Path(__file__)),
        "root": sha256(output),
        "bytes": output.stat().st_size,
        "browser": "/" + browser_paths[0],
        "python": "/usr/bin/python3.12",
        "adaptations": [
            "strip setuid/setgid",
            "omit special device nodes",
            "private writable runtime mountpoints",
            "locked Playwright wheel overlay",
        ],
        "status": "assembled_not_qualified",
    }
    (root / "browser-root.json").write_text(json.dumps(identity, sort_keys=True, indent=2) + "\n")
    output.chmod(0o400)
    (root / "browser-root.json").chmod(0o600)
    print(json.dumps(identity), flush=True)


if __name__ == "__main__":
    main()
