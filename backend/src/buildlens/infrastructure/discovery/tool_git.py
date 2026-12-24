"""Narrow live Git observations. This adapter never supplies snapshot facts."""

import os
from difflib import unified_diff
from hashlib import sha256
from pathlib import Path
from re import fullmatch
from stat import S_ISDIR, S_ISREG
from tempfile import TemporaryDirectory

from buildlens.application.tool_sources import SourceTools, root_identity, safe_locator
from buildlens.application.tools import Observation, Scope, ToolError, Work, screen_data
from buildlens.domain.source import ContentRejectedError, screen_content
from buildlens.domain.tools import DiffArgs, GitArgs, GitResult, Json
from buildlens.infrastructure.discovery.git import _git_output

_CORE = {
    "bare",
    "repositoryformatversion",
    "filemode",
    "ignorecase",
    "precomposeunicode",
    "logallrefupdates",
    "symlinks",
    "autocrlf",
    "eol",
    "safecrlf",
}
_EXECUTABLES = ("/usr/bin/git", "/opt/homebrew/bin/git", "/usr/local/bin/git")
_BLOB_LIMIT = 16_384


class GitTools:
    def __init__(self, sources: SourceTools) -> None:
        self.sources = sources

    @staticmethod
    def _call(
        root: Path,
        argv: list[str],
        work: Work,
        size: int = 128 * 1024,
        shadow: Path | None = None,
    ) -> str:
        executable = next((value for value in _EXECUTABLES if Path(value).is_file()), None)
        if executable is None:
            raise ToolError("GIT_EXECUTABLE_UNAVAILABLE")
        result = _git_output(
            str(root),
            argv,
            work.remaining(),
            max_output=size,
            configuration=("-c", "core.attributesFile=/dev/null", "-c", "diff.renames=false"),
            executable=executable,
            cancelled=work.cancelled,
            metadata=(str(shadow), str(shadow / "objects")) if shadow else None,
        )
        work.remaining()
        if result is None:
            raise ToolError("GIT_OBSERVATION_INCOMPLETE")
        return result

    @staticmethod
    def _stamp(record: os.stat_result) -> tuple[int, ...]:
        return record.st_dev, record.st_ino, record.st_mtime_ns, record.st_ctime_ns, record.st_size

    def _capture_metadata(
        self, root: Path, identity: tuple[int, int], shadow: Path, work: Work
    ) -> str:
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY
        root_fd = os.open(root, flags)
        try:
            root_stat = os.fstat(root_fd)
            if (root_stat.st_dev, root_stat.st_ino) != identity:
                raise ToolError("GIT_INPUT_CHANGED", "conflict")
            metadata = os.open(".git", flags, dir_fd=root_fd)
            try:
                device = root_stat.st_dev
                if os.fstat(metadata).st_dev != device:
                    raise ToolError("GIT_LAYOUT_UNSUPPORTED")
                for name in ("commondir", "gitdir", "shallow"):
                    try:
                        os.stat(name, dir_fd=metadata, follow_symlinks=False)
                    except FileNotFoundError:
                        continue
                    raise ToolError("GIT_LAYOUT_UNSUPPORTED")
                seen = 0
                copied = 0

                def capture_tree(parent: int, name: str, destination: Path, depth: int) -> None:
                    nonlocal seen, copied
                    if depth > 8:
                        raise ToolError("GIT_LAYOUT_UNSUPPORTED")
                    directory = os.open(name, flags, dir_fd=parent)
                    try:
                        before = self._stamp(os.fstat(directory))
                        if before[0] != device:
                            raise ToolError("GIT_LAYOUT_UNSUPPORTED")
                        destination.mkdir()
                        with os.scandir(directory) as entries:
                            for entry in entries:
                                work.remaining()
                                seen += 1
                                if (
                                    seen > 30_000
                                    or entry.name in {"alternates", "http-alternates"}
                                    or entry.name.endswith(".promisor")
                                ):
                                    raise ToolError("GIT_LAYOUT_UNSUPPORTED")
                                record = entry.stat(follow_symlinks=False)
                                target = destination / entry.name
                                if S_ISDIR(record.st_mode):
                                    capture_tree(directory, entry.name, target, depth + 1)
                                elif not S_ISREG(record.st_mode) or record.st_dev != device:
                                    raise ToolError("GIT_LAYOUT_UNSUPPORTED")
                                else:
                                    limit = (
                                        128 * 1024 * 1024 - copied
                                        if destination.is_relative_to(shadow / "objects")
                                        else 8192
                                    )
                                    if record.st_size > limit:
                                        raise ToolError("GIT_METADATA_BYTE_LIMIT")
                                    self._capture_file(
                                        directory,
                                        entry.name,
                                        target,
                                        device,
                                        min(record.st_size, limit),
                                        work,
                                    )
                                    if destination.is_relative_to(shadow / "objects"):
                                        copied += target.stat().st_size
                        if before != self._stamp(os.fstat(directory)):
                            raise ToolError("GIT_INPUT_CHANGED", "conflict")
                    finally:
                        os.close(directory)

                capture_tree(metadata, "objects", shadow / "objects", 0)
                capture_tree(metadata, "refs", shadow / "refs", 0)
                for name, limit in (("HEAD", 8192), ("config", 131072), ("packed-refs", 2097152)):
                    destination = shadow / ("original-config" if name == "config" else name)
                    self._capture_file(
                        metadata,
                        name,
                        destination,
                        device,
                        limit,
                        work,
                        optional=name == "packed-refs",
                    )
                index = self._capture_file(
                    metadata,
                    "index",
                    shadow / "index",
                    device,
                    16 * 1024 * 1024,
                    work,
                    optional=True,
                )
                current = os.stat(".git", dir_fd=root_fd, follow_symlinks=False)
                pinned = os.fstat(metadata)
                if (current.st_dev, current.st_ino) != (pinned.st_dev, pinned.st_ino):
                    raise ToolError("GIT_INPUT_CHANGED", "conflict")
                return index
            finally:
                os.close(metadata)
        finally:
            os.close(root_fd)

    def _capture_file(
        self,
        parent: int,
        name: str,
        destination: Path,
        device: int,
        limit: int,
        work: Work,
        *,
        optional: bool = False,
    ) -> str:
        try:
            fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
        except FileNotFoundError:
            if optional:
                return "no-file"
            raise
        checksum = sha256()
        with os.fdopen(fd, "rb") as source, destination.open("xb") as target:
            record = os.fstat(source.fileno())
            if not S_ISREG(record.st_mode) or record.st_dev != device or record.st_size > limit:
                raise ToolError("GIT_LAYOUT_UNSUPPORTED")
            remaining = record.st_size
            while remaining:
                work.remaining()
                data = source.read(min(65536, remaining))
                if not data:
                    raise ToolError("GIT_INPUT_CHANGED", "conflict")
                target.write(data)
                checksum.update(data)
                remaining -= len(data)
            if self._stamp(record) != self._stamp(
                os.stat(name, dir_fd=parent, follow_symlinks=False)
            ):
                raise ToolError("GIT_INPUT_CHANGED", "conflict")
        # Git compares entries with the index's own time to notice same-size edits made in the
        # same tick; a fresh time on the copy would hide them.
        os.utime(destination, ns=(record.st_mtime_ns, record.st_mtime_ns))
        return checksum.hexdigest()

    def _validate_configuration(self, root: Path, shadow: Path, work: Work) -> None:
        configuration = self._call(
            root,
            [
                "config",
                "--file",
                str(shadow / "original-config"),
                "--no-includes",
                "--null",
                "--list",
            ],
            work,
            shadow=shadow,
        )
        for option in configuration.split("\0"):
            if not option:
                continue
            key, _, value = option.partition("\n")
            group, _, property_ = key.partition(".")
            if (
                group not in {"branch", "remote", "user", "core"}
                or (group == "core" and property_ not in _CORE)
                or key == "core.bare"
                and value.lower() != "false"
                or key == "core.repositoryformatversion"
                and value != "0"
                or key.endswith((".promisor", ".partialclonefilter"))
                or key == "core.autocrlf"
                and value.lower() != "false"
            ):
                raise ToolError("GIT_CONFIGURATION_UNSUPPORTED")

    def status(self, scope: Scope, args: GitArgs, work: Work) -> Observation:
        return self._observe(scope, args, work)

    def diff(self, scope: Scope, args: DiffArgs, work: Work) -> Observation:
        return self._observe(scope, args, work)

    def _observe(self, scope: Scope, args: GitArgs, work: Work) -> Observation:
        raw, identity = root_identity(self.sources.inventory.snapshot(scope))
        root = Path(raw)
        prefix = safe_locator(args.prefix) if args.prefix else "."
        path = safe_locator(args.locator) if isinstance(args, DiffArgs) and args.locator else None
        if path and prefix != "." and not (path == prefix or path.startswith(prefix + "/")):
            raise ToolError("GIT_PATH_OUTSIDE_SCOPE", "invalid")
        if isinstance(args, DiffArgs):
            argv = [
                "diff",
                "--name-status",
                "-z",
                "--no-ext-diff",
                "--no-textconv",
                "--no-renames",
                "--ignore-submodules=all",
            ]
        else:
            argv = [
                "status",
                "--porcelain=v1",
                "-z",
                "--no-renames",
                "--untracked-files=all",
                "--ignore-submodules=all",
            ]
        with TemporaryDirectory(prefix="buildlens-git-") as temporary:
            shadow = Path(temporary)
            try:
                index = self._capture_metadata(root, identity, shadow, work)
            except OSError:
                raise ToolError("GIT_LAYOUT_UNSUPPORTED") from None
            (shadow / "config").write_text("[core]\nrepositoryformatversion = 0\nbare = false\n")
            self._validate_configuration(root, shadow, work)
            head = self._call(root, ["rev-parse", "--verify", "HEAD"], work, 256, shadow).strip()
            if fullmatch(r"[0-9a-f]{40}", head) is None:
                raise ToolError("GIT_HEAD_UNAVAILABLE")
            if isinstance(args, DiffArgs) and args.mode == "staged":
                argv.extend(("--cached", head))
            result = self._changes(root, scope, args, path, prefix, head, index, argv, work, shadow)
            current = root.lstat()
            if (current.st_dev, current.st_ino) != identity:
                raise ToolError("GIT_INPUT_CHANGED", "conflict")
            return result

    def _changes(
        self,
        root: Path,
        scope: Scope,
        args: GitArgs,
        path: str | None,
        prefix: str,
        head: str,
        index: str,
        argv: list[str],
        work: Work,
        shadow: Path,
    ) -> Observation:
        value = self._call(root, [*argv, "--", path or prefix], work, shadow=shadow)
        fields = value.split("\0")[:-1]
        if isinstance(args, DiffArgs) and len(fields) % 2:
            raise ToolError("GIT_OBSERVATION_INCOMPLETE")
        pairs = (
            zip(fields[::2], fields[1::2], strict=True)
            if isinstance(args, DiffArgs)
            else ((field[:2], field[3:]) for field in fields)
        )
        items: list[Json] = []
        gaps = {"LIVE_GIT_ADVISORY"}
        omitted = False
        for status, locator in pairs:
            if len(items) >= args.limit:
                gaps.add("GIT_PAGE_LIMIT")
                omitted = True
                break
            try:
                self.sources.inventory.file(scope, safe_locator(locator))
            except ToolError:
                omitted = True
                continue
            if fullmatch(r"[ MADRCUT?!]{1,2}", status) is None:
                raise ToolError("GIT_OBSERVATION_INCOMPLETE")
            items.append({"status": status, "locator": locator})
        if omitted:
            gaps.add("GIT_PATHS_OMITTED")
        hunks, used = None, 0
        if isinstance(args, DiffArgs) and path and items:
            try:
                left = self._blob(root, head if args.mode == "staged" else None, path, work, shadow)
                if args.mode == "staged":
                    right = self._blob(root, None, path, work, shadow)
                elif any(item["status"] == "D" for item in items):
                    right = ""
                else:
                    artifact = self.sources.inventory.file(scope, path)
                    right, _, used = self.sources.bytes(
                        scope, artifact, work, _BLOB_LIMIT, snapshot=False
                    )
                    again, _, extra = self.sources.bytes(
                        scope, artifact, work, _BLOB_LIMIT, snapshot=False
                    )
                    used += extra
                    if again != right:
                        raise ToolError("GIT_INPUT_CHANGED", "conflict")
                if left.count("\n") > 250 or right.count("\n") > 250:
                    raise ToolError("GIT_HUNK_LINE_LIMIT")
                hunks = "".join(
                    unified_diff(
                        left.splitlines(keepends=True),
                        right.splitlines(keepends=True),
                        fromfile=f"a/{path}",
                        tofile=f"b/{path}",
                    )
                )
                screen_data(hunks)
            except ToolError as error:
                gaps.add(error.code)
        return Observation(
            GitResult(
                head=head, index_observation=index, items=items, omitted=omitted, hunks=hunks
            ),
            {"source": "live_git", "head": head, "index": index},
            gaps=sorted(gaps),
            source_bytes=used,
        )

    def _blob(self, root: Path, head: str | None, locator: str, work: Work, shadow: Path) -> str:
        if head:
            response = self._call(root, ["ls-tree", "-z", head, "--", locator], work, 4096, shadow)
        else:
            response = self._call(
                root, ["ls-files", "--stage", "-z", "--", locator], work, 4096, shadow
            )
        if not response:
            return ""
        if response.count("\0") != 1:
            raise ToolError("GIT_BLOB_IDENTITY_UNAVAILABLE")
        entry, _, name = response[:-1].partition("\t")
        mode, kind, oid = entry.split(" ")
        if not head:
            kind, oid = ("blob" if oid == "0" else ""), kind
        if (
            kind != "blob"
            or mode not in {"100644", "100755"}
            or name != locator
            or fullmatch(r"[a-f0-9]{40}", oid) is None
        ):
            raise ToolError("GIT_BLOB_IDENTITY_UNAVAILABLE")
        text = self._call(root, ["cat-file", "blob", oid], work, _BLOB_LIMIT, shadow)
        try:
            screen_content(text)
        except ContentRejectedError:
            raise ToolError("GIT_SENSITIVE_BLOB", "denied") from None
        if "\0" in text:
            raise ToolError("GIT_BINARY_BLOB")
        return text
