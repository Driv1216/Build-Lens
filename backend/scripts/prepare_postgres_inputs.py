"""Prepare fixed Alpine 3.23 PostgreSQL 17 artifacts for guest-only signature checks.

This reads a frozen APKINDEX and checks dependency coverage against the admitted
Milestone B base. It does not install or execute any package on the host.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import tarfile
from pathlib import Path
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

PACKAGES = (
    "postgresql17",
    "postgresql17-client",
    "postgresql17-contrib",
    "libuuid",
    "postgresql-common",
    "tzdata",
    "libldap",
    "libsasl",
    "libpq",
    "libxml2",
    "lz4-libs",
)
REGISTRY = "https://dl-cdn.alpinelinux.org/alpine/v3.23/main/aarch64/"


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args: object, **kwargs: object) -> None:
        return None


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("index", type=Path)
    parser.add_argument("base_manifest", type=Path)
    parser.add_argument("destination", type=Path)
    parser.add_argument("--extra-index", type=Path)
    args = parser.parse_args()
    root = args.destination
    if not root.is_absolute() or root.resolve() != root:
        parser.error("Use a canonical private operator cache")
    root.mkdir(mode=0o700, exist_ok=True)
    if root.is_symlink() or root.stat().st_uid != os.getuid() or root.stat().st_mode & 0o077:
        parser.error("Cache must be owned and private")
    rows = {}
    indexes = [args.index] + ([args.extra_index] if args.extra_index else [])
    for index in indexes:
        if index.stat().st_size > 16 * 1024**2:
            raise ValueError("APKINDEX size bound")
        with tarfile.open(index) as archive:
            member = archive.getmember("APKINDEX")
            if not 0 < member.size <= 32 * 1024**2:
                raise ValueError("Expanded APKINDEX size bound")
            stream = archive.extractfile(member)
            assert stream is not None
            contents = stream.read().decode()
        for block in contents.split("\n\n"):
            fields = dict(line.split(":", 1) for line in block.splitlines() if ":" in line)
            if fields.get("A") == "aarch64":
                rows.setdefault(fields["P"], fields)
    base = json.loads(args.base_manifest.read_bytes())["packages"]
    installed = []
    for name, row in rows.items():
        if f"{name}-{row['V']}.apk" in base:
            installed.append(row)
    if len(installed) != len(base):
        raise ValueError("Frozen index does not cover the exact admitted base")
    selected = [rows[name] for name in PACKAGES]
    if rows["postgresql17"]["V"] != "17.12-r0":
        raise ValueError("Pinned managed PostgreSQL version changed")
    provided = {"/bin/sh"}
    for row in installed + selected:
        provided.add(row["P"])
        provided.update(token.split("=", 1)[0] for token in row.get("p", "").split())
    for row in selected:
        for dependency in row.get("D", "").split():
            if any(char in dependency for char in "<>~|"):
                raise ValueError("Unsupported package constraint requires operator resolution")
            name = dependency.split("=", 1)[0]
            if name not in provided:
                raise ValueError(f"Missing managed-service dependency: {row['P']} -> {dependency}")
    artifacts = []
    opener = build_opener(ProxyHandler({}), NoRedirect())
    for row in selected:
        filename = f"{row['P']}-{row['V']}.apk"
        if not re.fullmatch(r"[A-Za-z0-9_.+~-]+\.apk", filename):
            raise ValueError("Unsafe package name")
        path = root / filename
        size = int(row["S"])
        if not 0 < size <= 16 * 1024**2:
            raise ValueError("Managed package byte bound")
        if path.exists():
            if path.is_symlink():
                raise ValueError("Unsafe package cache")
            data = path.read_bytes()
        else:
            with opener.open(
                Request(
                    REGISTRY + filename, headers={"User-Agent": "BuildLens-profile-preparation/1"}
                ),
                timeout=30,
            ) as response:
                data = response.read(size + 1)
            if len(data) != size:
                raise ValueError("Pinned package length changed")
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            with os.fdopen(fd, "wb") as output:
                output.write(data)
                output.flush()
                os.fsync(output.fileno())
        if len(data) != size:
            raise ValueError("Cached package length changed")
        artifacts.append(
            {
                "name": row["P"],
                "version": row["V"],
                "file": filename,
                "bytes": size,
                "sha256": hashlib.sha256(data).hexdigest(),
                "url": REGISTRY + filename,
                "dependencies": row.get("D", "").split(),
            }
        )
    identity = {
        "version": "managed-postgres-inputs.v1",
        "target": "linux-arm64-musl",
        "postgresql": "17.12",
        "alpine": "3.23",
        "indexes": [hashlib.sha256(index.read_bytes()).hexdigest() for index in indexes],
        "base_manifest": hashlib.sha256(args.base_manifest.read_bytes()).hexdigest(),
        "artifacts": artifacts,
        "status": "prepared_vendor_signatures_not_yet_guest_verified",
        "host_package_execution": False,
    }
    with (root / "inputs.json").open("x") as output:
        json.dump(identity, output, sort_keys=True, indent=2)
    (root / "inputs.json").chmod(0o600)
    print(
        json.dumps(
            {
                "status": identity["status"],
                "packages": len(artifacts),
                "bytes": sum(row["bytes"] for row in artifacts),
            }
        )
    )


if __name__ == "__main__":
    main()
