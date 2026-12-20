"""Append the trusted supervisor and its init script to an Alpine initramfs."""

import argparse
import gzip
import hashlib
import json
import re
import shutil
from pathlib import Path

_MAX_FIXTURE = 32 * 1024 * 1024


def newc_entry(name: str, data: bytes, *, index: int, mode: int) -> bytes:
    filename = name.encode("ascii") + b"\0"
    metadata = (
        index,
        mode,
        0,
        0,
        1,
        0,
        len(data),
        0,
        0,
        0,
        0,
        len(filename),
        0,
    )
    header = b"070701" + b"".join(f"{value:08x}".encode("ascii") for value in metadata)
    path = header + filename
    return path + bytes(-len(path) % 4) + data + bytes(-len(data) % 4)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("base_initramfs", type=Path)
    parser.add_argument("supervisor", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--packages", type=Path)
    parser.add_argument("--inputs", type=Path)
    parser.add_argument("--manifest", type=Path)
    args = parser.parse_args()
    for path in (args.base_initramfs, args.supervisor):
        if not path.is_file() or not 0 < path.stat().st_size <= _MAX_FIXTURE:
            parser.error("each input must be a regular file within the fixture size limit")
    init = Path(__file__).resolve().parent.parent / "runner" / "guest" / "probe-init.sh"
    records = [
        newc_entry("buildlens-init", init.read_bytes(), index=1, mode=0o100755),
        newc_entry("buildlens-supervisor", args.supervisor.read_bytes(), index=2, mode=0o100755),
    ]
    packages: list[Path] = []
    if args.packages is not None:
        records.extend(
            (
                newc_entry("provision", b"", index=3, mode=0o40700),
                newc_entry("provision/packages", b"", index=4, mode=0o40700),
            )
        )
        packages = sorted(args.packages.iterdir())
        if not 1 <= len(packages) <= 100:
            parser.error("package fixture must contain between one and 100 artifacts")
        total = 0
        for index, package in enumerate(packages, start=5):
            if (
                package.is_symlink()
                or not package.is_file()
                or not re.fullmatch(r"[A-Za-z0-9_.+~-]+\.apk", package.name)
            ):
                parser.error("package fixture contains an unsupported artifact")
            total += package.stat().st_size
            if package.stat().st_size > _MAX_FIXTURE or total > 64 * 1024**2:
                parser.error("package fixture exceeds the input byte limit")
            records.append(
                newc_entry(
                    "provision/packages/" + package.name,
                    package.read_bytes(),
                    index=index,
                    mode=0o100400,
                )
            )
    inputs: list[Path] = []
    if args.inputs is not None:
        records.extend(
            (
                newc_entry("provision", b"", index=1000, mode=0o40700),
                newc_entry("provision/inputs", b"", index=1001, mode=0o40555),
            )
        )
        inputs = sorted(args.inputs.rglob("*"))
        if len(inputs) > 100:
            parser.error("dependency input fixture exceeds file limit")
        total = 0
        for index, path in enumerate(inputs, start=1002):
            relative = path.relative_to(args.inputs).as_posix()
            if path.is_symlink() or not re.fullmatch(r"[A-Za-z0-9_./-]+", relative):
                parser.error("dependency input fixture contains an unsafe path")
            if path.is_dir():
                records.append(
                    newc_entry("provision/inputs/" + relative, b"", index=index, mode=0o40555)
                )
            elif path.is_file():
                total += path.stat().st_size
                if path.stat().st_size > 16 * 1024**2 or total > 32 * 1024**2:
                    parser.error("dependency input fixture exceeds byte limit")
                records.append(
                    newc_entry(
                        "provision/inputs/" + relative,
                        path.read_bytes(),
                        index=index,
                        mode=0o100444,
                    )
                )
            else:
                parser.error("dependency input fixture contains a special file")
    records.append(newc_entry("TRAILER!!!", b"", index=0, mode=0))
    with args.output.open("xb") as output, args.base_initramfs.open("rb") as source:
        shutil.copyfileobj(source, output)
        with gzip.GzipFile(filename="", mode="wb", fileobj=output, mtime=0) as overlay:
            for record in records:
                overlay.write(record)
    if args.manifest is not None:

        def fingerprint(path: Path) -> str:
            checksum = hashlib.sha256()
            with path.open("rb") as source:
                for chunk in iter(lambda: source.read(1024 * 1024), b""):
                    checksum.update(chunk)
            return checksum.hexdigest()

        manifest = {
            "contract": "buildlens-supervisor-fixture.v1",
            "architecture": "linux-arm64",
            "base_initramfs": fingerprint(args.base_initramfs),
            "supervisor": fingerprint(args.supervisor),
            "init": fingerprint(init),
            "output": fingerprint(args.output),
            "packages": {path.name: fingerprint(path) for path in packages}
            if args.packages is not None
            else {},
            "dependency_inputs": {
                path.relative_to(args.inputs).as_posix(): fingerprint(path)
                for path in inputs
                if path.is_file()
            },
        }
        with args.manifest.open("x", encoding="utf-8") as output:
            json.dump(manifest, output, sort_keys=True, indent=2)
            output.write("\n")


if __name__ == "__main__":
    main()
