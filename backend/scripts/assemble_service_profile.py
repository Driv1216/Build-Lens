"""Seal exact template sources and prepared offline inputs into a read-only guest root.

This is an operator data transformation. It does not import, install or execute the
application or its packages on the host. The profile is qualification-only.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import tarfile
from pathlib import Path, PurePosixPath

if __package__:
    from .assemble_browser_root import Entry, Overlay
else:
    from assemble_browser_root import Entry, Overlay

ARCHIVE = "f7ab9220d25c804623677877d621d7c945ca7a78aaac31d66631b6ea759db23b"
COMMIT = "e4022a9502a6b61c857e3cbdaddc69e7219c9d53"


def hash_file(path: Path) -> str:
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("application_inputs", type=Path)
    parser.add_argument("platform_inputs", type=Path)
    parser.add_argument("destination", type=Path)
    parser.add_argument("--mksquashfs", required=True, type=Path)
    args = parser.parse_args()
    root = args.destination
    if not root.is_absolute() or root.resolve() != root:
        parser.error("Use a canonical private operator cache")
    root.mkdir(mode=0o700)
    if root.stat().st_uid != os.getuid() or root.stat().st_mode & 0o077:
        parser.error("Private operator root required")
    if hash_file(args.archive) != ARCHIVE:
        raise ValueError("Pinned representative source archive changed")
    application = json.loads((args.application_inputs / "inputs.json").read_bytes())
    platform = json.loads((args.platform_inputs / "inputs.json").read_bytes())
    if (
        application["commit"] != COMMIT
        or application["target"] != "linux-arm64-musl-cpython312"
        or platform["postgresql"] != "17.12"
        or platform["alpine"] != "3.23"
    ):
        raise ValueError("Prepared profile identities do not match the registered recipe")
    overlay = Overlay(root / "objects")
    inventory = []
    with tarfile.open(args.archive) as archive:
        items = archive.getmembers()
        if len(items) > 5000 or sum(item.size for item in items) > 64 * 1024**2:
            raise ValueError("Representative source bounds exceeded")
        prefix = PurePosixPath(items[0].name).parts[0]
        for item in items:
            parts = PurePosixPath(item.name).parts
            if not parts or parts[0] != prefix or ".." in parts or item.issym() or item.islnk():
                raise ValueError("Unsupported representative archive path")
            if len(parts) == 1 or item.isdir():
                continue
            if not item.isfile():
                raise ValueError("Unsupported representative archive object")
            relative = "/".join(parts[1:])
            stream = archive.extractfile(item)
            assert stream is not None
            data = stream.read()
            key = hashlib.sha256(data).hexdigest()
            object_path = overlay.objects / key
            if not object_path.exists():
                object_path.write_bytes(data)
            mode = 0o555 if item.mode & 0o111 else 0o444
            name = overlay.name("source/" + relative)
            if name in overlay.entries:
                raise ValueError("Repeated representative source path")
            overlay.entries[name] = Entry("file", mode, key, len(data))
            overlay.bytes += len(data)
            inventory.append([relative, key, bool(item.mode & 0o111)])
    for name, expected in application["inputs"].items():
        source = overlay.entries.get("source/" + name)
        if source is None or source.payload != expected:
            raise ValueError("Representative lock/input identity changed")
    for closure, base, directory in (
        (application, args.application_inputs, "artifacts"),
        (platform, args.platform_inputs, "platform"),
    ):
        for item in closure["artifacts"]:
            relative = (item["kind"] + "/" + item["filename"]) if "kind" in item else item["file"]
            source = base / relative
            if (
                source.is_symlink()
                or not source.is_file()
                or source.stat().st_size != item["bytes"]
                or hash_file(source) != item["sha256"]
            ):
                raise ValueError("Prepared service artifact identity changed")
            key = item["sha256"]
            destination = overlay.objects / key
            if not destination.exists():
                with source.open("rb") as incoming, destination.open("xb") as output:
                    while data := incoming.read(1024**2):
                        output.write(data)
            overlay.entries[directory + "/" + relative] = Entry("file", 0o444, key, item["bytes"])
            overlay.bytes += item["bytes"]
    required = args.application_inputs / "python/requirements.txt"
    data = required.read_bytes()
    key = hashlib.sha256(data).hexdigest()
    (overlay.objects / key).write_bytes(data)
    overlay.entries["artifacts/python/requirements.txt"] = Entry("file", 0o444, key, len(data))
    descriptor = {
        "version": "template09-service-profile.v1",
        "id": "template09",
        "purpose": "qualification_only",
        "commit": COMMIT,
        "source_archive": ARCHIVE,
        "source_inventory": hashlib.sha256(
            json.dumps(sorted(inventory), separators=(",", ":")).encode()
        ).hexdigest(),
        "application_closure": hash_file(args.application_inputs / "inputs.json"),
        "platform_closure": hash_file(args.platform_inputs / "inputs.json"),
        "python_requirements": key,
        "frontend_lock": application["inputs"]["frontend/package-lock.json"],
        "backend_lock": application["inputs"]["backend/uv.lock"],
        "postgresql": "17.12",
        "platform_packages": [item["file"] for item in platform["artifacts"]],
        "origins": {"frontend": "http://app.guest:8080", "backend": "http://api.guest:8000"},
        "topology": [["backend", "postgresql"]],
        "limits": {
            "vcpus": 2,
            "memory_mib": 4096,
            "services": 3,
            "browser_contexts": 1,
            "seconds": 120,
        },
        "adaptations": [
            "registered guest services replace Compose and ingress",
            "synthetic settings and seeded fixture",
            "VITE_API_URL binds the admitted backend guest origin",
            "offline frozen npm install with lifecycle hooks disabled",
        ],
        "uncovered": ["deployment ingress", "external mail", "optional external integrations"],
    }
    data = json.dumps(descriptor, sort_keys=True, separators=(",", ":")).encode()
    descriptor_hash = hashlib.sha256(data).hexdigest()
    (overlay.objects / descriptor_hash).write_bytes(data)
    overlay.entries["profile.json"] = Entry("file", 0o444, descriptor_hash, len(data))
    if overlay.bytes > 512 * 1024**2 or len(overlay.entries) > 10000:
        raise ValueError("Service-root preparation bounds exceeded")
    image = root / "service-root.squashfs"
    process = subprocess.Popen(
        [
            str(args.mksquashfs),
            "-",
            str(image),
            "-tar",
            "-noappend",
            "-all-root",
            "-no-xattrs",
            "-no-progress",
            "-processors",
            "2",
            "-mem",
            "256M",
            "-comp",
            "gzip",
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
            raise ValueError("Service-root builder failed")
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()
    identity = {
        "version": "service-root.v1",
        "id": "template09",
        "purpose": "qualification_only",
        "descriptor": descriptor_hash,
        "artifact": hash_file(image),
        "bytes": image.stat().st_size,
        "builder": hash_file(args.mksquashfs),
        "builder_script": hash_file(Path(__file__)),
        "source_archive": ARCHIVE,
        "application_closure": descriptor["application_closure"],
        "platform_closure": descriptor["platform_closure"],
        "status": "assembled_not_qualified",
        "host_application_execution": False,
    }
    with (root / "service-root.json").open("x") as output:
        json.dump(identity, output, sort_keys=True, indent=2)
    (root / "service-root.json").chmod(0o600)
    image.chmod(0o400)
    print(json.dumps(identity, sort_keys=True))


if __name__ == "__main__":
    main()
