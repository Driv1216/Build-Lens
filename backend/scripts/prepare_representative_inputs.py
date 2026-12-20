"""Retrieve the exact template 0.9.0 locked ARM64/musl closure as inert data.

No host dependency installation, lifecycle hook, application import or build runs here.
This prepares inputs; only real sealed guest qualification can admit a service profile.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import re
import tomllib
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Lock

from packaging.markers import default_environment
from packaging.requirements import Requirement
from packaging.tags import compatible_tags, cpython_tags
from packaging.utils import canonicalize_name, parse_wheel_filename

if __package__:
    from .prepare_runtime_inputs import fetch
else:
    from prepare_runtime_inputs import fetch


def digest(path: Path) -> str:
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def requirements(path: Path) -> list[tuple[Requirement, set[str]]]:
    result = []
    group: list[str] = []
    for line in path.read_text().splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        group.append(line.strip().removesuffix("\\").strip())
        if line.rstrip().endswith("\\"):
            continue
        text = " ".join(group)
        expression = text.split(" --hash=")[0]
        result.append(
            (Requirement(expression), set(re.findall(r"--hash=sha256:([a-f0-9]{64})", text)))
        )
        group = []
    if group:
        raise ValueError("Truncated frozen requirement")
    return result


def platform_allowed(values: list[str], target: str) -> bool:
    if "!" + target in values:
        return False
    positive = [value for value in values if not value.startswith("!")]
    return not positive or target in positive


def closure(source: Path, exported: Path) -> tuple[list[dict], list[dict]]:
    environment = default_environment() | {
        "implementation_name": "cpython",
        "implementation_version": "3.12.16",
        "os_name": "posix",
        "platform_machine": "aarch64",
        "platform_system": "Linux",
        "platform_python_implementation": "CPython",
        "python_version": "3.12",
        "python_full_version": "3.12.16",
        "sys_platform": "linux",
    }
    platforms = ["musllinux_1_2_aarch64", "musllinux_1_1_aarch64"]
    tags = list(cpython_tags((3, 12), platforms=platforms))
    tags += list(compatible_tags((3, 12), interpreter="cp312", platforms=platforms))
    ranks = {tag: index for index, tag in enumerate(tags)}
    packages = tomllib.loads((source / "backend/uv.lock").read_text())["package"]
    artifacts = []
    for requirement, hashes in requirements(exported):
        if requirement.marker and not requirement.marker.evaluate(environment):
            continue
        versions = list(requirement.specifier)
        if len(versions) != 1 or versions[0].operator != "==":
            raise ValueError("Representative dependency is not exactly locked")
        version = versions[0].version
        matching = [
            p
            for p in packages
            if canonicalize_name(p["name"]) == canonicalize_name(requirement.name)
            and p["version"] == version
        ]
        if len(matching) != 1:
            raise ValueError("Export and committed lock disagree")
        choices = []
        for wheel in matching[0].get("wheels", []):
            filename = wheel["url"].rsplit("/", 1)[1]
            _, _, _, wheel_tags = parse_wheel_filename(filename)
            intersection = [ranks[tag] for tag in wheel_tags if tag in ranks]
            if intersection:
                choices.append((min(intersection), filename, wheel))
        if not choices:
            raise ValueError(
                "Required locked package lacks a CPython 3.12 ARM64/musl wheel: "
                f"{requirement.name}=={version}"
            )
        _, filename, wheel = min(choices, key=lambda item: item[:2])
        fingerprint = wheel["hash"].removeprefix("sha256:")
        if fingerprint not in hashes or len(fingerprint) != 64:
            raise ValueError("Selected wheel is not in the frozen committed lock")
        artifacts.append(
            {
                "kind": "python",
                "filename": filename,
                "url": wheel["url"],
                "sha256": fingerprint,
                "bytes": wheel["size"],
                "requirement": f"{requirement.name}=={version}",
            }
        )
    lock = json.loads((source / "frontend/package-lock.json").read_bytes())
    if lock.get("lockfileVersion") not in {2, 3}:
        raise ValueError("Unsupported committed npm lock version")
    excluded: list[dict] = []
    skipped: set[str] = set()
    npm_objects: dict[str, dict] = {}
    for path, row in sorted(
        lock["packages"].items(), key=lambda item: (item[0].count("/"), item[0])
    ):
        if not path:
            continue
        parent_skipped = any(path.startswith(parent + "/node_modules/") for parent in skipped)
        eligible = (
            not parent_skipped
            and platform_allowed(row.get("os", []), "linux")
            and platform_allowed(row.get("cpu", []), "arm64")
            and platform_allowed(row.get("libc", []), "musl")
        )
        if not eligible:
            skipped.add(path)
            excluded.append(
                {
                    "package_path": path,
                    "reason": "foreign_platform_or_parent",
                    "version": row.get("version"),
                }
            )
            continue
        if row.get("inBundle") and not row.get("resolved"):
            excluded.append({"package_path": path, "reason": "included_in_locked_parent_tarball"})
            continue
        integrity = row.get("integrity", "")
        if not integrity.startswith("sha512-") or not row.get("resolved"):
            raise ValueError("Unpinned or unsupported local representative npm input: " + path)
        expected = base64.b64decode(integrity[7:], validate=True)
        if len(expected) != 64:
            raise ValueError("Invalid committed npm integrity")
        key = hashlib.sha256(integrity.encode()).hexdigest()
        npm_objects.setdefault(
            key,
            {
                "kind": "npm",
                "filename": key + ".tgz",
                "url": row["resolved"],
                "integrity": integrity,
                "package_paths": [],
            },
        )["package_paths"].append(path)
    artifacts += list(npm_objects.values())
    if len(artifacts) > 1024:
        raise ValueError("Representative artifact count exceeded")
    return artifacts, excluded


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("exported_lock", type=Path)
    parser.add_argument("destination", type=Path)
    args = parser.parse_args()
    destination = args.destination
    if not destination.is_absolute() or destination.resolve() != destination:
        parser.error("Use a canonical private operator cache")
    destination.mkdir(mode=0o700, exist_ok=True)
    if (
        destination.is_symlink()
        or destination.stat().st_uid != os.getuid()
        or destination.stat().st_mode & 0o077
    ):
        parser.error("Cache must be owned and private")
    inputs = {
        name: digest(args.source / name)
        for name in (
            "frontend/package.json",
            "frontend/package-lock.json",
            "backend/pyproject.toml",
            "backend/uv.lock",
        )
    }
    artifacts, excluded = closure(args.source, args.exported_lock)
    for kind in ("python", "npm"):
        (destination / kind).mkdir(mode=0o700, exist_ok=True)

    accounting_lock = Lock()
    retained_bytes = 0
    exhausted = False

    def download(entry: dict) -> dict:
        nonlocal retained_bytes, exhausted
        with accounting_lock:
            if exhausted:
                raise ValueError("Representative closure byte limit exceeded")
        path = destination / entry["kind"] / entry["filename"]
        data = path.read_bytes() if path.exists() else fetch(entry["url"], 32 * 1024**2)
        fingerprint = hashlib.sha256(data).hexdigest()
        if entry["kind"] == "python":
            if fingerprint != entry["sha256"] or len(data) != entry["bytes"]:
                raise ValueError("Committed Python artifact identity changed")
        elif hashlib.sha512(data).digest() != base64.b64decode(
            entry["integrity"][7:], validate=True
        ):
            raise ValueError("Committed npm artifact identity changed")
        with accounting_lock:
            if exhausted or retained_bytes + len(data) > 1024**3:
                exhausted = True
                raise ValueError("Representative closure byte limit exceeded")
            retained_bytes += len(data)
        if not path.exists():
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            with os.fdopen(fd, "wb") as output:
                output.write(data)
                output.flush()
                os.fsync(output.fileno())
        return entry | {"sha256": fingerprint, "bytes": len(data)}

    with ThreadPoolExecutor(max_workers=3) as pool:
        completed = list(pool.map(download, artifacts))
    total = sum(item["bytes"] for item in completed)
    if total > 1024**3:
        raise ValueError("Representative closure exceeds profile preparation bound")
    requirements_text = (
        "\n".join(
            sorted(
                item["requirement"] + " --hash=sha256:" + item["sha256"]
                for item in completed
                if item["kind"] == "python"
            )
        )
        + "\n"
    )
    (destination / "python/requirements.txt").write_text(requirements_text)
    identity = {
        "version": "representative-closure.v1",
        "release": "0.9.0",
        "commit": "e4022a9502a6b61c857e3cbdaddc69e7219c9d53",
        "target": "linux-arm64-musl-cpython312",
        "inputs": inputs,
        "export": digest(args.exported_lock),
        "artifacts": completed,
        "excluded": excluded,
        "bytes": total,
        "status": "prepared_not_qualified",
        "host_application_execution": False,
    }
    (destination / "inputs.json").write_text(json.dumps(identity, sort_keys=True, indent=2) + "\n")
    print(
        json.dumps(
            {"status": "prepared_not_qualified", "artifacts": len(completed), "bytes": total}
        )
    )


if __name__ == "__main__":
    main()
