"""Bounded Git observations that never load a repository's own configuration.

Git runs programs named by configuration: clean and process filters, fsmonitor hooks, textconv
and diff drivers, credential helpers. Overriding those keys one by one is not a boundary, because a
subsection name may contain any character and includes or worktree configuration add more keys.
``observe_repository`` therefore gives Git a private metadata directory holding a generated
configuration of checked literal values, plus copies of HEAD, the index and the branch reference.
Only the object database is read in place, and it holds data, not configuration.

Limits: attributes still apply, but a named filter or driver has no command and does nothing, so
a file whose filter would normalise it can be reported as modified. Settings reached through
``include`` are ignored. Git itself still parses hostile object and index bytes.
"""

from __future__ import annotations

import os
import re
import selectors
import signal
import subprocess
import time
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from stat import S_ISDIR, S_ISREG
from tempfile import TemporaryDirectory
from threading import Event
from typing import Literal


def _git_bytes(
    root: str,
    arguments: list[str],
    timeout: float,
    input_data: bytes | None = None,
    max_output: int = 8 * 1024 * 1024,
    configuration: tuple[str, ...] = (),
    *,
    executable: str = "git",
    cancelled: Event | None = None,
    metadata: tuple[str, str] | None = None,
) -> bytes | None:
    command = [
        executable,
        "-c",
        f"core.excludesFile={os.devnull}",
        "-c",
        "core.fsmonitor=false",
        "-c",
        f"core.hooksPath={os.devnull}",
        "-c",
        "core.untrackedCache=false",
        "-c",
        "submodule.recurse=false",
        *configuration,
        "-C",
        root,
        *arguments,
    ]
    env = {
        "PATH": os.pathsep.join(
            entry for entry in os.environ.get("PATH", "").split(os.pathsep) if os.path.isabs(entry)
        ),
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_OPTIONAL_LOCKS": "0",
        "GIT_NO_LAZY_FETCH": "1",
        "GIT_NO_REPLACE_OBJECTS": "1",
        "GIT_TERMINAL_PROMPT": "0",
        "LC_ALL": "C",
    }
    if cancelled is not None:
        env["GIT_LITERAL_PATHSPECS"] = "1"
        env["PATH"] = "/usr/bin:/bin"
    if metadata is not None:
        env["GIT_DIR"], env["GIT_OBJECT_DIRECTORY"] = metadata
        env["GIT_WORK_TREE"] = root
    process = None
    try:
        process = subprocess.Popen(
            command,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env=env,
            start_new_session=True,
        )
        assert process.stdin and process.stdout
        payload = input_data or b""
        sent = 0
        chunks: list[bytes] = []
        size = 0
        deadline = time.monotonic() + timeout
        with selectors.DefaultSelector() as selector:
            os.set_blocking(process.stdin.fileno(), False)
            os.set_blocking(process.stdout.fileno(), False)
            selector.register(process.stdout, selectors.EVENT_READ)
            if payload:
                selector.register(process.stdin, selectors.EVENT_WRITE)
            else:
                process.stdin.close()
            while selector.get_map():
                remaining = deadline - time.monotonic()
                if remaining <= 0 or (cancelled is not None and cancelled.is_set()):
                    return None
                for key, _ in selector.select(min(remaining, 0.1)):
                    if key.fileobj is process.stdin:
                        sent += os.write(process.stdin.fileno(), payload[sent : sent + 65536])
                        if sent == len(payload):
                            selector.unregister(process.stdin)
                            process.stdin.close()
                    else:
                        chunk = os.read(process.stdout.fileno(), 65536)
                        if not chunk:
                            selector.unregister(process.stdout)
                        else:
                            size += len(chunk)
                            if size > max_output:
                                return None
                            chunks.append(chunk)
            process.wait(timeout=max(0.001, deadline - time.monotonic()))
        if process.returncode == 0 or (
            arguments[0] in {"check-ignore", "config"} and process.returncode == 1
        ):
            return b"".join(chunks)
        return None
    except (OSError, UnicodeError, subprocess.TimeoutExpired):
        return None
    finally:
        if process is not None:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            process.wait()
            if process.stdin:
                process.stdin.close()
            if process.stdout:
                process.stdout.close()


def _git_output(
    root: str,
    arguments: list[str],
    timeout: float,
    input_text: str | None = None,
    max_output: int = 8 * 1024 * 1024,
    configuration: tuple[str, ...] = (),
    *,
    executable: str = "git",
    cancelled: Event | None = None,
    metadata: tuple[str, str] | None = None,
) -> str | None:
    try:
        input_data = input_text.encode("utf-8") if input_text is not None else None
    except UnicodeError:
        return None
    result = _git_bytes(
        root,
        arguments,
        timeout,
        input_data,
        max_output,
        configuration,
        executable=executable,
        cancelled=cancelled,
        metadata=metadata,
    )
    if result is None:
        return None
    try:
        return result.decode("utf-8")
    except UnicodeError:
        return None


_CONTROL_LIMIT = 8192
_CONFIG_LIMIT = 1024 * 1024
_REFERENCES_LIMIT = 64 * 1024 * 1024
_INDEX_LIMIT = 512 * 1024 * 1024
_OBJECT_ID = re.compile(rb"[0-9a-f]{40}(?:[0-9a-f]{24})?")
_SHARED_INDEX = re.compile(r"sharedindex\.[0-9a-f]{40}(?:[0-9a-f]{24})?")
_BOOLEANS = {"true": "true", "yes": "true", "on": "true", "1": "true"} | {
    "false": "false",
    "no": "false",
    "off": "false",
    "0": "false",
    "": "false",
}
# The only repository settings that reach Git, each with its complete set of accepted values.
_SETTINGS: dict[str, Mapping[str, str]] = {
    "core.filemode": _BOOLEANS,
    "core.ignorecase": _BOOLEANS,
    "core.precomposeunicode": _BOOLEANS,
    "core.symlinks": _BOOLEANS,
    "core.trustctime": _BOOLEANS,
    "core.checkstat": {"default": "default", "minimal": "minimal"},
    "core.autocrlf": {**_BOOLEANS, "input": "input"},
    "core.eol": {"lf": "lf", "crlf": "crlf", "native": "native"},
    "extensions.objectformat": {"sha1": "sha1", "sha256": "sha256"},
    "extensions.refstorage": {"files": "files", "reftable": "reftable"},
}
# Extensions that change nothing this observation depends on.
_INERT_EXTENSIONS = {"noop", "partialclone", "preciousobjects", "relativeworktrees"}


@dataclass(frozen=True, slots=True)
class RepositoryObservation:
    state: Literal["available", "not_repository", "unavailable"]
    top: str | None = None
    branch: str | None = None
    head: str | None = None
    dirty: bool | None = None


class _Unsupported(Exception):
    """The repository layout cannot be observed without trusting it."""


def _read(path: Path, limit: int, *, optional: bool = False) -> bytes | None:
    """Read one bounded regular file; a device, pipe or oversized file is refused."""
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC)
    except (FileNotFoundError, NotADirectoryError):
        if optional:
            return None
        raise
    with os.fdopen(descriptor, "rb") as stream:
        record = os.fstat(stream.fileno())
        if not S_ISREG(record.st_mode) or record.st_size > limit:
            raise _Unsupported
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise _Unsupported
    return data


def _copy(source: Path, target: Path, limit: int) -> None:
    data = _read(source, limit, optional=True)
    if data is None:
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)
    # Git treats entries as new as the index itself as possibly modified; keep that comparison.
    stamp = os.stat(source).st_mtime_ns
    os.utime(target, ns=(stamp, stamp))


def _is_metadata(path: Path) -> bool:
    try:
        return (
            path.stat().st_uid == os.geteuid()
            and (path / "HEAD").is_file()
            and ((path / "objects").is_dir() or (path / "commondir").is_file())
        )
    except OSError:
        return False


def _locate(root: Path) -> tuple[Path, Path] | None:
    """Return the work tree and metadata directory that Git would discover for a directory."""
    device = root.stat().st_dev
    for top in (root, *root.parents):
        if top.stat().st_dev != device:
            return None
        entry = top / ".git"
        try:
            mode = entry.stat().st_mode
        except OSError:
            continue
        if S_ISDIR(mode):
            if _is_metadata(entry):
                return top, entry
        elif S_ISREG(mode):
            pointer = _read(entry, _CONTROL_LIMIT) or b""
            if not pointer.startswith(b"gitdir: "):
                return None
            target = top / os.fsdecode(pointer[8:].rstrip(b"\r\n"))
            return (top, target) if _is_metadata(target) else None
    return None


def _capture_references(metadata: Path, common: Path, shadow: Path) -> None:
    """Copy HEAD, packed references and the loose reference chain HEAD resolves through."""
    value = (_read(metadata / "HEAD", _CONTROL_LIMIT) or b"").strip()
    target = shadow / "HEAD"
    for _ in range(5):
        if _OBJECT_ID.fullmatch(value):
            target.write_bytes(value + b"\n")
            break
        name = os.fsdecode(value.removeprefix(b"ref:").strip())
        if (
            not value.startswith(b"ref:")
            or not name.startswith("refs/")
            or any(part in {"", ".", ".."} for part in name.split("/"))
            or any(ord(character) < 33 for character in name)
        ):
            raise _Unsupported
        target.write_bytes(b"ref: " + os.fsencode(name) + b"\n")
        try:
            loose = _read(common / name, _CONTROL_LIMIT, optional=True)
        except IsADirectoryError:
            loose = None
        if loose is None:
            break
        value = loose.strip()
        target = shadow / name
        target.parent.mkdir(parents=True, exist_ok=True)
    else:
        raise _Unsupported
    _copy(common / "packed-refs", shadow / "packed-refs", _REFERENCES_LIMIT)


def _capture_settings(metadata: Path, common: Path, shadow: Path, timeout: float) -> None:
    """Write a new configuration from checked literals; no repository text is carried over."""
    accepted: dict[str, str] = {}
    captured = shadow / "original-config"
    for source in (common / "config", metadata / "config.worktree"):
        data = _read(source, _CONFIG_LIMIT, optional=True)
        if data is None:
            continue
        captured.write_bytes(data)
        listing = _git_output(
            str(shadow),
            ["config", "--file", str(captured), "--no-includes", "--null", "--list"],
            timeout,
            metadata=(str(shadow), str(shadow / "objects")),
        )
        if listing is None:
            raise _Unsupported
        worktree = False
        for option in listing.split("\0"):
            key, assigned, value = option.partition("\n")
            value = value.lower() if assigned else "true"
            if key in _SETTINGS:
                if value not in _SETTINGS[key]:
                    raise _Unsupported
                accepted[key] = _SETTINGS[key][value]
            elif key == "extensions.worktreeconfig":
                worktree = _BOOLEANS.get(value) == "true"
            elif key == "core.repositoryformatversion" and value not in {"0", "1"}:
                raise _Unsupported
            elif (
                key.startswith("extensions.")
                and key.removeprefix("extensions.") not in _INERT_EXTENSIONS
            ):
                raise _Unsupported
        if not worktree:
            break
    version = int(any(key.startswith("extensions.") for key in accepted))
    lines = [f"[core]\n\trepositoryformatversion = {version}\n\tbare = false\n"]
    for key, value in sorted(accepted.items()):
        section, _, name = key.partition(".")
        lines.append(f"[{section}]\n\t{name} = {value}\n")
    (shadow / "config").write_text("".join(lines))


def _capture(metadata: Path, shadow: Path, timeout: float) -> Path:
    """Populate a private metadata directory; return the object database Git may read."""
    pointer = _read(metadata / "commondir", _CONTROL_LIMIT, optional=True)
    common = metadata / os.fsdecode(pointer.rstrip(b"\r\n")) if pointer else metadata
    (shadow / "refs").mkdir()
    (shadow / "objects").mkdir()
    (shadow / "config").write_text("[core]\n\trepositoryformatversion = 0\n\tbare = false\n")
    (shadow / "HEAD").write_text("ref: refs/heads/unknown\n")
    _capture_settings(metadata, common, shadow, timeout)
    _capture_references(metadata, common, shadow)
    _copy(metadata / "index", shadow / "index", _INDEX_LIMIT)
    for name in ("info/exclude", "info/attributes"):
        _copy(common / name, shadow / name, _CONFIG_LIMIT)
    for entry in os.scandir(metadata):
        if _SHARED_INDEX.fullmatch(entry.name):
            _copy(metadata / entry.name, shadow / entry.name, _INDEX_LIMIT)
    if (metadata / "reftable").is_dir():
        if common != metadata:
            raise _Unsupported
        for index, entry in enumerate(os.scandir(metadata / "reftable")):
            if index >= 256:
                raise _Unsupported
            _copy(Path(entry.path), shadow / "reftable" / entry.name, _REFERENCES_LIMIT)
    return common / "objects"


def observe_repository(root: str, timeout: float) -> RepositoryObservation:
    """Observe branch, HEAD and dirtiness of the repository containing a canonical directory."""
    try:
        located = _locate(Path(root))
    except (OSError, ValueError, _Unsupported):
        located = None
    if located is None:
        return RepositoryObservation("not_repository")
    top, metadata = located
    branch = head = None
    try:
        with TemporaryDirectory(prefix="buildlens-git-") as temporary:
            shadow = Path(os.path.realpath(temporary))
            objects = _capture(metadata, shadow, timeout)

            def call(*arguments: str) -> str | None:
                value = _git_output(
                    str(top),
                    list(arguments),
                    timeout,
                    configuration=("-c", f"core.attributesFile={os.devnull}"),
                    metadata=(str(shadow), str(objects)),
                )
                return value.strip() if value is not None else None

            branch = call("symbolic-ref", "--short", "HEAD")
            head = call("rev-parse", "HEAD")
            status = call(
                "--literal-pathspecs",
                "status",
                "--porcelain",
                "--untracked-files=normal",
                "--ignore-submodules=all",
                "--",
                os.path.relpath(root, top),
            )
    except (OSError, ValueError, _Unsupported):
        return RepositoryObservation("unavailable", str(top), branch, head)
    if status is None:
        return RepositoryObservation("unavailable", str(top), branch, head)
    return RepositoryObservation("available", str(top), branch, head, bool(status))
