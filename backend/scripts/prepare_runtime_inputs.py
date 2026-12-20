"""Prepare fixed, digest-locked dependency inputs for the ARM64 feasibility fixture.

This host provisioning script only retrieves data. Dependency installation and
package execution happen inside the non-root, networkless guest workload.
These HTTPS-sourced development fixtures are not signed release images.
"""

import argparse
import base64
import hashlib
import json
import re
from pathlib import Path
from urllib.parse import quote, urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args: object, **kwargs: object) -> None:
        return None


def fetch(url: str, maximum: int) -> bytes:
    parsed = urlsplit(url)
    if (
        parsed.scheme != "https"
        or parsed.hostname
        not in {
            "registry.npmjs.org",
            "pypi.org",
            "files.pythonhosted.org",
        }
        or parsed.port is not None
        or parsed.username
        or parsed.password
        or parsed.fragment
        or parsed.query
    ):
        raise ValueError("Fixture input URL is outside approved registries")
    with build_opener(ProxyHandler({}), NoRedirect()).open(
        Request(url, headers={"User-Agent": "BuildLens-feasibility-provisioner/1"}),
        timeout=30,
    ) as response:
        data = response.read(maximum + 1)
    if len(data) > maximum:
        raise ValueError("Fixture input exceeds byte limit")
    return data


def npm_metadata(name: str, version: str) -> dict[str, object]:
    result = json.loads(
        fetch("https://registry.npmjs.org/" + quote(name, safe="") + "/" + version, 4 * 1024**2)
    )
    if result["name"] != name or result["version"] != version:
        raise ValueError("Registry returned a different package")
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", type=Path)
    args = parser.parse_args()
    root = args.destination
    root.mkdir(mode=0o700)
    (root / "python").mkdir()
    (root / "npm").mkdir()
    manifest: dict[str, object] = {
        "contract": "buildlens-offline-input-fixture.v1",
        "artifacts": {},
    }
    artifacts = manifest["artifacts"]
    assert isinstance(artifacts, dict)
    requirements: list[str] = []
    for name, version, platform in (
        ("Jinja2", "3.1.6", "py3-none-any"),
        ("MarkupSafe", "3.0.2", "cp312-cp312-musllinux_1_2_aarch64"),
    ):
        metadata = json.loads(fetch(f"https://pypi.org/pypi/{name}/{version}/json", 4 * 1024**2))
        choices = [
            item for item in metadata["urls"] if item["filename"].endswith("-" + platform + ".whl")
        ]
        if len(choices) != 1:
            raise ValueError("Expected one locked ARM64-compatible wheel")
        entry = choices[0]
        filename = entry["filename"]
        if not re.fullmatch(r"[A-Za-z0-9_.-]+\.whl", filename):
            raise ValueError("Unsafe wheel filename")
        data = fetch(entry["url"], 4 * 1024**2)
        fingerprint = hashlib.sha256(data).hexdigest()
        if fingerprint != entry["digests"]["sha256"] or len(data) != entry["size"]:
            raise ValueError("Wheel digest or size mismatch")
        (root / "python" / filename).write_bytes(data)
        artifacts["python/" + filename] = {
            "sha256": fingerprint,
            "url": entry["url"],
            "bytes": len(data),
        }
        requirements.append(f"{name}=={version} --hash=sha256:{fingerprint}")
    (root / "python" / "requirements.txt").write_text("\n".join(requirements) + "\n")
    pins = {
        "chalk": "4.1.2",
        "ansi-styles": "4.3.0",
        "color-convert": "2.0.1",
        "color-name": "1.1.4",
        "supports-color": "7.2.0",
        "has-flag": "4.0.0",
        "esbuild": "0.25.12",
        "@esbuild/linux-arm64": "0.25.12",
    }
    root_package = {
        "name": "probe",
        "version": "1.0.0",
        "private": True,
        "workspaces": ["packages/shared"],
        "dependencies": {
            "@buildlens/shared": "file:packages/shared",
            "chalk": "4.1.2",
            "esbuild": "0.25.12",
        },
    }
    packages = {
        "": root_package,
        "node_modules/@buildlens/shared": {"resolved": "packages/shared", "link": True},
        "packages/shared": {"name": "@buildlens/shared", "version": "1.0.0"},
    }
    for name, version in pins.items():
        metadata = npm_metadata(name, version)
        dist = metadata["dist"]
        assert isinstance(dist, dict)
        integrity = dist["integrity"]
        algorithm, encoded = integrity.split("-", 1)
        if algorithm != "sha512":
            raise ValueError("Fixture requires sha512 npm integrity")
        data = fetch(dist["tarball"], 16 * 1024**2)
        if hashlib.sha512(data).digest() != base64.b64decode(encoded, validate=True):
            raise ValueError("npm artifact integrity mismatch")
        filename = name.replace("/", "_").replace("@", "") + "-" + version + ".tgz"
        (root / "npm" / filename).write_bytes(data)
        artifacts["npm/" + filename] = {
            "sha256": hashlib.sha256(data).hexdigest(),
            "integrity": integrity,
            "url": dist["tarball"],
            "bytes": len(data),
        }
        row = {"version": version, "resolved": dist["tarball"], "integrity": integrity}
        for field in ("dependencies", "optionalDependencies", "os", "cpu", "bin", "engines"):
            if field in metadata:
                row[field] = metadata[field]
        if name.startswith("@esbuild/"):
            row["optional"] = True
        packages["node_modules/" + name] = row
        if name == "esbuild":
            # Keep all platform records in the frozen lock. Only Linux ARM64
            # tarballs enter this image; npm must skip incompatible records.
            for optional, selected in metadata["optionalDependencies"].items():
                if optional in pins:
                    continue
                other = npm_metadata(optional, selected)
                other_dist = other["dist"]
                packages["node_modules/" + optional] = {
                    "version": selected,
                    "resolved": other_dist["tarball"],
                    "integrity": other_dist["integrity"],
                    "optional": True,
                    "cpu": other["cpu"],
                    "os": other["os"],
                }
    (root / "package.json").write_text(json.dumps(root_package, sort_keys=True) + "\n")
    (root / "package-lock.json").write_text(
        json.dumps(
            {
                "name": "probe",
                "version": "1.0.0",
                "lockfileVersion": 3,
                "requires": True,
                "packages": packages,
            },
            sort_keys=True,
        )
        + "\n"
    )
    (root / "inputs-manifest.json").write_text(
        json.dumps(manifest, sort_keys=True, indent=2) + "\n"
    )
    print(
        json.dumps(
            {
                "locked_python_packages": 2,
                "npm_artifacts": len(pins),
                "npm_lock_records": len(packages),
            }
        )
    )


if __name__ == "__main__":
    main()
