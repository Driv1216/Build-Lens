"""Restricted parsing and bounded quarantine inspection for Stage 36 skill packages.

Nothing here extracts to disk, imports package code or executes anything. Archives are read in
bounded private memory; limits apply while bytes are read, regardless of declared sizes. The
whole package (instructions, manifest, references, assets and inert scripts) is screened
together before any description can become visible. On rejection a caller retains only the
reason code and the archive digest.

* ``SKILL.md`` front matter: PyYAML event stream checked first (no aliases, anchors, explicit
  or custom tags, multiple documents, excessive nesting or nodes), then a safe construction
  that refuses duplicate and non-string keys, merge keys and non-JSON scalar types.
* ``buildlens.skill.json``: strict JSON (duplicate keys, NaN/Infinity and deep nesting refused)
  validated by :class:`~buildlens.domain.skills.SkillManifest`.
* ZIP: 128 files, 8 MiB compressed and expanded, 256 KiB per instruction file and a 50:1
  expansion ratio measured on the bytes actually decompressed. Links, devices, encrypted
  entries, nested archives, traversal, duplicates and case-folded or NFC-normalized
  collisions are rejected.
"""

from __future__ import annotations

import io
import json
import re
import stat
import unicodedata
import zipfile
from collections.abc import Sequence
from typing import Any, Final

import yaml
from pydantic import ValidationError

from buildlens.application.skills_ports import GithubObservation, Inspection, RawFile
from buildlens.domain.external import ImportBudget, bytes_digest
from buildlens.domain.skills import (
    INSTRUCTION_ROLES,
    INSTRUCTIONS_FILE,
    MANIFEST_FILE,
    MAX_FRONT_MATTER_BYTES,
    MAX_FRONT_MATTER_DEPTH,
    MAX_FRONT_MATTER_NODES,
    MAX_MANIFEST_BYTES,
    NESTED_ARCHIVE_SUFFIXES,
    SCRIPT_DIRECTORIES,
    SCRIPT_SUFFIXES,
    SKILL_IMPORT_BUDGET,
    TEXT_SUFFIXES,
    FileRole,
    PackageFile,
    ScreenedPackage,
    SkillFrontMatter,
    SkillManifest,
    safe_package_path,
    skill_error,
)
from buildlens.domain.source import ContentRejectedError, screen_content

_READ_CHUNK: Final = 64 * 1024
_RATIO_FLOOR: Final = 1024
"""Compressed bytes below this floor are rounded up before the ratio check (tiny entries)."""
_MAX_ENTRIES: Final = 512
"""Central-directory entries including directories."""
_JSON_DEPTH: Final = 16
_SCRIPT_MENTION = re.compile(r"(?<![A-Za-z0-9_./-])((?:scripts|hooks|bin)/[A-Za-z0-9_./-]{1,200})")
_SHA40 = re.compile(r"^[0-9a-f]{40}$")


# ------------------------------------------------------------------ restricted YAML


class _FrontMatterLoader(yaml.SafeLoader):
    """SafeLoader with duplicate-key, merge-key and non-string-key refusal."""


def _mapping(loader: _FrontMatterLoader, node: yaml.MappingNode) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key_node, value_node in node.value:
        if key_node.tag == "tag:yaml.org,2002:merge":
            raise skill_error("invalid", "SKILL_FRONT_MATTER_MERGE_KEY")
        key = loader.construct_object(key_node, deep=True)
        if not isinstance(key, str):
            raise skill_error("invalid", "SKILL_FRONT_MATTER_KEY_TYPE")
        if key in result:
            raise skill_error("invalid", "SKILL_FRONT_MATTER_DUPLICATE_KEY")
        result[key] = loader.construct_object(value_node, deep=True)
    return result


_FrontMatterLoader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _mapping)

_ALLOWED_TAGS: Final = frozenset(
    {
        "tag:yaml.org,2002:str",
        "tag:yaml.org,2002:int",
        "tag:yaml.org,2002:bool",
        "tag:yaml.org,2002:null",
        "tag:yaml.org,2002:map",
        "tag:yaml.org,2002:seq",
    }
)


def _json_value(value: object, depth: int = 0) -> None:
    if depth > MAX_FRONT_MATTER_DEPTH:
        raise skill_error("invalid", "SKILL_FRONT_MATTER_TOO_DEEP")
    if isinstance(value, dict):
        for item in value.values():
            _json_value(item, depth + 1)
    elif isinstance(value, list):
        for item in value:
            _json_value(item, depth + 1)
    elif value is not None and not isinstance(value, (str, int, bool)):
        raise skill_error("invalid", "SKILL_FRONT_MATTER_TYPE")


def load_front_matter(text: str) -> dict[str, Any]:
    """Parse a bounded YAML mapping with the restricted loader."""
    if len(text.encode("utf-8")) > MAX_FRONT_MATTER_BYTES:
        raise skill_error("exhausted_budget", "SKILL_FRONT_MATTER_TOO_LARGE")
    depth = nodes = documents = 0
    try:
        for event in yaml.parse(text, Loader=_FrontMatterLoader):
            if isinstance(event, yaml.AliasEvent):
                raise skill_error("invalid", "SKILL_FRONT_MATTER_ALIAS")
            if isinstance(event, yaml.NodeEvent) and event.anchor is not None:
                raise skill_error("invalid", "SKILL_FRONT_MATTER_ANCHOR")
            if isinstance(event, (yaml.ScalarEvent, yaml.CollectionStartEvent)):
                nodes += 1
                if nodes > MAX_FRONT_MATTER_NODES:
                    raise skill_error("exhausted_budget", "SKILL_FRONT_MATTER_TOO_MANY_NODES")
                if event.tag is not None:
                    # Any explicit tag, including standard ``!!str`` and custom ones.
                    raise skill_error("invalid", "SKILL_FRONT_MATTER_TAG")
            if isinstance(event, yaml.CollectionStartEvent):
                depth += 1
                if depth > MAX_FRONT_MATTER_DEPTH:
                    raise skill_error("invalid", "SKILL_FRONT_MATTER_TOO_DEEP")
            elif isinstance(event, yaml.CollectionEndEvent):
                depth -= 1
            elif isinstance(event, yaml.DocumentStartEvent):
                documents += 1
                if documents > 1:
                    raise skill_error("invalid", "SKILL_FRONT_MATTER_MULTIPLE_DOCUMENTS")
        node = yaml.compose(text, Loader=_FrontMatterLoader)
        if node is None or not isinstance(node, yaml.MappingNode):
            raise skill_error("invalid", "SKILL_FRONT_MATTER_NOT_MAPPING")
        _check_tags(node)
        loader = _FrontMatterLoader(text)
        try:
            value = loader.construct_document(node)
        finally:
            loader.dispose()
    except yaml.YAMLError:
        raise skill_error("invalid", "SKILL_FRONT_MATTER_INVALID") from None
    if not isinstance(value, dict):
        raise skill_error("invalid", "SKILL_FRONT_MATTER_NOT_MAPPING")
    _json_value(value)
    return value


def _check_tags(node: yaml.Node) -> None:
    if node.tag not in _ALLOWED_TAGS:
        raise skill_error("invalid", "SKILL_FRONT_MATTER_TAG")
    if isinstance(node, yaml.MappingNode):
        for key, value in node.value:
            _check_tags(key)
            _check_tags(value)
    elif isinstance(node, yaml.SequenceNode):
        for item in node.value:
            _check_tags(item)


def split_skill_md(text: str) -> tuple[str, str]:
    """Return (front matter, body). Front matter is mandatory for a portable skill."""
    normalized = text[1:] if text.startswith("\ufeff") else text
    if not normalized.startswith("---\n") and not normalized.startswith("---\r\n"):
        raise skill_error("invalid", "SKILL_FRONT_MATTER_MISSING")
    lines = normalized.splitlines(keepends=True)
    for index in range(1, len(lines)):
        if lines[index].rstrip("\r\n") == "---":
            return "".join(lines[1:index]), "".join(lines[index + 1 :])
    raise skill_error("invalid", "SKILL_FRONT_MATTER_UNTERMINATED")


# ------------------------------------------------------------------ strict JSON manifest


def _pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise skill_error("invalid", "SKILL_MANIFEST_DUPLICATE_KEY")
        result[key] = value
    return result


def _constant(value: str) -> Any:
    raise skill_error("invalid", "SKILL_MANIFEST_NON_FINITE")


def _depth(value: object, depth: int = 0) -> None:
    if depth > _JSON_DEPTH:
        raise skill_error("invalid", "SKILL_MANIFEST_TOO_DEEP")
    if isinstance(value, dict):
        for item in value.values():
            _depth(item, depth + 1)
    elif isinstance(value, list):
        for item in value:
            _depth(item, depth + 1)


def load_manifest(data: bytes) -> SkillManifest:
    if len(data) > MAX_MANIFEST_BYTES:
        raise skill_error("exhausted_budget", "SKILL_MANIFEST_TOO_LARGE")
    try:
        raw = json.loads(data.decode("utf-8"), object_pairs_hook=_pairs, parse_constant=_constant)
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError):
        raise skill_error("invalid", "SKILL_MANIFEST_INVALID_JSON") from None
    _depth(raw)
    try:
        manifest: SkillManifest = SkillManifest.model_validate(raw)
    except ValidationError as error:
        first = error.errors()[0] if error.errors() else {}
        if "template" in str(first.get("msg", "")).lower():
            raise skill_error("invalid", "SKILL_TEMPLATE_REJECTED") from None
        raise skill_error("invalid", "SKILL_MANIFEST_INVALID") from None
    return manifest


# ------------------------------------------------------------------ screening


def _collision_key(path: str) -> str:
    return unicodedata.normalize("NFC", path).casefold()


def _role(path: str, data: bytes, executable: bool) -> FileRole:
    if path == INSTRUCTIONS_FILE:
        return "instructions"
    if path == MANIFEST_FILE:
        return "manifest"
    head = path.split("/", 1)[0]
    lowered = path.lower()
    if (
        executable
        or head in SCRIPT_DIRECTORIES
        or lowered.endswith(SCRIPT_SUFFIXES)
        or (data.startswith(b"#!"))
    ):
        return "script"
    if head == "references" and lowered.endswith(TEXT_SUFFIXES):
        return "reference"
    return "asset"


_INVISIBLE: Final = frozenset({0x200B, 0x200C, 0x200D, 0x2060, 0xFEFF})


def _text(data: bytes, code: str) -> str:
    """Strict UTF-8 without control, bidirectional-override or invisible characters (a
    leading byte-order mark is tolerated)."""
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        raise skill_error("invalid", code) from None
    body = text[1:] if text.startswith("\ufeff") else text
    for char in body:
        value = ord(char)
        if (
            (value < 32 and char not in "\t\r\n")
            or value == 127
            or 0x202A <= value <= 0x202E
            or 0x2066 <= value <= 0x2069
            or value in _INVISIBLE
        ):
            raise skill_error("invalid", "SKILL_TEXT_CONTROL_CHARACTERS")
    return text


def _screen_secret(text: str) -> None:
    try:
        screen_content(text)
    except ContentRejectedError:
        raise skill_error("denial", "SKILL_SENSITIVE_CONTENT") from None


class SkillPackageInspector:
    """Implements :class:`~buildlens.application.skills_ports.PackageInspector`."""

    def __init__(self, budget: ImportBudget = SKILL_IMPORT_BUDGET) -> None:
        self.budget = budget

    # ------------------------------------------------------------------ ZIP

    def inspect_zip(self, data: bytes) -> Inspection:
        archive_digest = bytes_digest(data)
        files = self.read_zip(data)
        return self.inspect_files(files, root=None, archive_digest=archive_digest)

    def read_zip(self, data: bytes) -> list[RawFile]:
        budget = self.budget
        if not data or len(data) > budget.aggregate_bytes:
            raise skill_error("exhausted_budget", "SKILL_ARCHIVE_TOO_LARGE")
        try:
            archive = zipfile.ZipFile(io.BytesIO(data))
        except (zipfile.BadZipFile, zipfile.LargeZipFile, ValueError, OSError):
            raise skill_error("invalid", "SKILL_ARCHIVE_INVALID") from None
        files: list[RawFile] = []
        total = 0
        with archive:
            entries = archive.infolist()
            if len(entries) > _MAX_ENTRIES:
                raise skill_error("exhausted_budget", "SKILL_ARCHIVE_TOO_MANY_ENTRIES")
            names: set[str] = set()
            for info in entries:
                if info.filename in names:
                    raise skill_error("invalid", "SKILL_ARCHIVE_DUPLICATE_ENTRY")
                names.add(info.filename)
                if info.flag_bits & 0x1:
                    raise skill_error("invalid", "SKILL_ARCHIVE_ENCRYPTED")
                mode = (info.external_attr >> 16) & 0xFFFF if info.create_system == 3 else 0
                kind = stat.S_IFMT(mode) if mode else 0
                if kind == stat.S_IFLNK:
                    raise skill_error("invalid", "SKILL_ARCHIVE_SYMLINK")
                if kind in {stat.S_IFCHR, stat.S_IFBLK, stat.S_IFIFO, stat.S_IFSOCK}:
                    raise skill_error("invalid", "SKILL_ARCHIVE_DEVICE_ENTRY")
                directory = info.is_dir() or kind == stat.S_IFDIR
                name = info.filename.rstrip("/") if directory else info.filename
                safe_package_path(name)
                if directory:
                    if info.file_size:
                        raise skill_error("invalid", "SKILL_ARCHIVE_DIRECTORY_DATA")
                    continue
                if kind not in {0, stat.S_IFREG}:
                    raise skill_error("invalid", "SKILL_ARCHIVE_SPECIAL_ENTRY")
                if info.compress_type not in {zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED}:
                    raise skill_error("unsupported_contract", "SKILL_ARCHIVE_COMPRESSION")
                if len(files) >= budget.max_files:
                    raise skill_error("exhausted_budget", "SKILL_ARCHIVE_TOO_MANY_FILES")
                per_file = (
                    budget.per_blob_bytes if _instruction_like(name) else budget.aggregate_bytes
                )
                ratio_cap = budget.expansion_ratio * max(info.compress_size, _RATIO_FLOOR)
                content = bytearray()
                try:
                    with archive.open(info) as stream:
                        while True:
                            part = stream.read(_READ_CHUNK)
                            if not part:
                                break
                            content.extend(part)
                            total += len(part)
                            if len(content) > per_file:
                                raise skill_error("exhausted_budget", "SKILL_FILE_TOO_LARGE")
                            if total > budget.aggregate_bytes:
                                raise skill_error(
                                    "exhausted_budget", "SKILL_ARCHIVE_EXPANDED_TOO_LARGE"
                                )
                            if len(content) > ratio_cap or total > (
                                budget.expansion_ratio * max(len(data), _RATIO_FLOOR)
                            ):
                                raise skill_error(
                                    "exhausted_budget", "SKILL_ARCHIVE_EXPANSION_RATIO"
                                )
                except (zipfile.BadZipFile, EOFError, OSError, RuntimeError, ValueError):
                    raise skill_error("invalid", "SKILL_ARCHIVE_ENTRY_CORRUPT") from None
                if len(content) != info.file_size:
                    raise skill_error("invalid", "SKILL_ARCHIVE_SIZE_MISMATCH")
                executable = bool(mode & 0o111)
                files.append(RawFile(name, bytes(content), executable=executable))
        return files

    # ------------------------------------------------------------------ GitHub tree

    def github_files(self, observations: Sequence[GithubObservation], root: str) -> list[RawFile]:
        """Assemble a package from completed Stage 35 reads at one exact commit. Every listed
        directory must have its own complete listing and every listed file its own content
        read; anything truncated, partial or continued is a truncated tree."""
        root = safe_package_path(root.strip("/"))
        if not observations:
            raise skill_error("invalid", "SKILL_GITHUB_TREE_MISSING")
        refs = {item.ref for item in observations}
        connections = {(item.connection, item.resource) for item in observations}
        if len(refs) != 1 or len(connections) != 1:
            raise skill_error("invalid", "SKILL_GITHUB_MIXED_SOURCES")
        if not _SHA40.fullmatch(next(iter(refs))):
            raise skill_error("invalid", "SKILL_GITHUB_MUTABLE_REF")
        listings: dict[str, tuple[Any, ...]] = {}
        contents: dict[str, str] = {}
        for item in observations:
            path = safe_package_path(item.path.strip("/"))
            if path != root and not path.startswith(root + "/"):
                raise skill_error("invalid", "SKILL_GITHUB_PATH_OUTSIDE_ROOT")
            if item.outcome != "complete" or item.gaps or item.continuation:
                raise skill_error("invalid", "SKILL_GIT_TREE_TRUNCATED")
            if any(row.get("truncated") is True for row in item.items):
                raise skill_error("invalid", "SKILL_GIT_TREE_TRUNCATED")
            if len(item.items) == 1 and "text" in item.items[0]:
                text = item.items[0].get("text")
                if not isinstance(text, str) or path in contents:
                    raise skill_error("invalid", "SKILL_GITHUB_CONTENT_INVALID")
                contents[path] = text
            else:
                if path in listings:
                    raise skill_error("invalid", "SKILL_GITHUB_DUPLICATE_LISTING")
                listings[path] = item.items
        if root not in listings:
            raise skill_error("invalid", "SKILL_GITHUB_TREE_MISSING")
        expected_files: set[str] = set()
        pending = [root]
        seen_dirs: set[str] = set()
        while pending:
            directory = pending.pop()
            if directory in seen_dirs:
                raise skill_error("invalid", "SKILL_GITHUB_TREE_CYCLE")
            seen_dirs.add(directory)
            rows = listings.get(directory)
            if rows is None:
                raise skill_error("invalid", "SKILL_GIT_TREE_TRUNCATED")
            for row in rows:
                kind, path = row.get("type"), row.get("path")
                if not isinstance(path, str):
                    raise skill_error("invalid", "SKILL_GITHUB_LISTING_INVALID")
                path = safe_package_path(path.strip("/"))
                if not path.startswith(directory + "/"):
                    raise skill_error("invalid", "SKILL_GITHUB_PATH_OUTSIDE_ROOT")
                if kind == "dir":
                    pending.append(path)
                elif kind == "file":
                    expected_files.add(path)
                elif kind == "symlink":
                    raise skill_error("invalid", "SKILL_GITHUB_SYMLINK")
                elif kind == "submodule":
                    raise skill_error("invalid", "SKILL_GITHUB_SUBMODULE")
                else:
                    raise skill_error("invalid", "SKILL_GITHUB_ENTRY_TYPE")
        if set(listings) - seen_dirs:
            raise skill_error("invalid", "SKILL_GITHUB_UNREFERENCED_LISTING")
        if set(contents) != expected_files:
            raise skill_error("invalid", "SKILL_GIT_TREE_TRUNCATED")
        prefix = root + "/"
        return [
            RawFile(path[len(prefix) :], contents[path].encode("utf-8"))
            for path in sorted(expected_files)
        ]

    # ------------------------------------------------------------------ screening

    def inspect_files(
        self, files: Sequence[RawFile], *, root: str | None, archive_digest: str | None
    ) -> Inspection:
        budget = self.budget
        entries = [item for item in files if item.kind != "directory"]
        for item in files:
            if item.kind == "symlink":
                raise skill_error("invalid", "SKILL_SYMLINK_REJECTED")
            if item.kind == "submodule":
                raise skill_error("invalid", "SKILL_SUBMODULE_REJECTED")
            if item.kind == "device":
                raise skill_error("invalid", "SKILL_DEVICE_ENTRY_REJECTED")
        if not entries:
            raise skill_error("invalid", "SKILL_PACKAGE_EMPTY")
        if len(entries) > budget.max_files:
            raise skill_error("exhausted_budget", "SKILL_PACKAGE_TOO_MANY_FILES")
        stripped, inferred = _strip_root(entries)
        root_name = root or inferred
        contents: dict[str, bytes] = {}
        keys: dict[str, str] = {}
        total = 0
        for item in stripped:
            path = safe_package_path(item.path)
            if unicodedata.normalize("NFC", path) != path:
                raise skill_error("invalid", "SKILL_PATH_NOT_NORMALIZED")
            key = _collision_key(path)
            if key in keys:
                raise skill_error("invalid", "SKILL_PATH_COLLISION")
            keys[key] = path
            if path.lower().endswith(NESTED_ARCHIVE_SUFFIXES):
                raise skill_error("invalid", "SKILL_NESTED_ARCHIVE")
            total += len(item.data)
            if total > budget.aggregate_bytes:
                raise skill_error("exhausted_budget", "SKILL_PACKAGE_TOO_LARGE")
            contents[path] = item.data
        folded = set(keys)
        for key in folded:
            parts = key.split("/")
            for index in range(1, len(parts)):
                if "/".join(parts[:index]) in folded:
                    raise skill_error("invalid", "SKILL_PATH_AMBIGUOUS")
        executable = {item.path for item in stripped if item.executable}
        described: list[PackageFile] = []
        instructions_bytes = 0
        texts: dict[str, str] = {}
        for path, data in sorted(contents.items()):
            role = _role(path, data, path in executable)
            if role in INSTRUCTION_ROLES or (
                role == "asset" and path.lower().endswith(TEXT_SUFFIXES)
            ):
                if len(data) > budget.per_blob_bytes:
                    raise skill_error("exhausted_budget", "SKILL_INSTRUCTION_FILE_TOO_LARGE")
                text = _text(data, "SKILL_TEXT_NOT_UTF8")
                _screen_secret(text)
                texts[path] = text
                if role in INSTRUCTION_ROLES:
                    instructions_bytes += len(data)
            elif role == "script":
                # Inert: screened for embedded secrets when textual, never loaded or run.
                try:
                    _screen_secret(data.decode("utf-8"))
                except UnicodeDecodeError:
                    pass
            described.append(
                PackageFile(
                    path=path,
                    size=len(data),
                    digest=bytes_digest(data),
                    role=role,
                    executable=role == "script",
                )
            )
        if INSTRUCTIONS_FILE not in texts:
            raise skill_error("invalid", "SKILL_INSTRUCTIONS_MISSING")
        front_text, _body = split_skill_md(texts[INSTRUCTIONS_FILE])
        try:
            front = SkillFrontMatter.model_validate(load_front_matter(front_text))
        except ValidationError:
            raise skill_error("invalid", "SKILL_FRONT_MATTER_INVALID") from None
        if root_name is not None and front.name != root_name:
            raise skill_error("invalid", "SKILL_NAME_DIRECTORY_MISMATCH")
        manifest: SkillManifest | None = None
        if MANIFEST_FILE in contents:
            manifest = load_manifest(contents[MANIFEST_FILE])
            if manifest.name != front.name:
                raise skill_error("invalid", "SKILL_MANIFEST_NAME_MISMATCH")
            for reference in manifest.references:
                if reference not in texts:
                    raise skill_error("invalid", "SKILL_REFERENCE_UNRESOLVED")
        scripts = tuple(item.path for item in described if item.role == "script")
        mentioned: set[str] = set()
        for path, text in texts.items():
            if path == MANIFEST_FILE:
                continue
            for match in _SCRIPT_MENTION.finditer(text):
                candidate = match.group(1).rstrip(".,;:)")
                if candidate in contents:
                    mentioned.add(candidate)
        files_tuple = tuple(described)
        package = ScreenedPackage(
            root=front.name,
            front_matter=front,
            manifest=manifest,
            files=files_tuple,
            scripts=scripts,
            instructions_bytes=instructions_bytes,
            total_bytes=total,
            archive_digest=archive_digest,
            content_digest=ScreenedPackage.compute_digest(files_tuple),
        )
        return Inspection(package, contents, (), tuple(sorted(mentioned)))


def _instruction_like(path: str) -> bool:
    lowered = path.lower()
    return lowered.endswith((INSTRUCTIONS_FILE.lower(), MANIFEST_FILE)) or (
        "/references/" in "/" + lowered and lowered.endswith(TEXT_SUFFIXES)
    )


def _strip_root(files: Sequence[RawFile]) -> tuple[list[RawFile], str | None]:
    """Accept a package at the archive root or under exactly one top-level directory."""
    heads = {item.path.split("/", 1)[0] for item in files}
    if len(heads) == 1 and all("/" in item.path for item in files):
        head = next(iter(heads))
        return [
            RawFile(item.path[len(head) + 1 :], item.data, item.executable, item.kind)
            for item in files
        ], head
    return list(files), None
