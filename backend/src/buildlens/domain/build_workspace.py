"""Validate and apply an edit batch to a private, immutable candidate manifest."""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from hashlib import sha256
from pathlib import PurePosixPath
from types import MappingProxyType
from typing import Annotated, Literal
from unicodedata import normalize

from pydantic import BaseModel, ConfigDict, Field

from buildlens.domain.eligibility import exclusion_reason
from buildlens.domain.source import ContentRejectedError, decode_source, digest, screen_content

_MAX_FILE_BYTES = 8 * 1024 * 1024
_MAX_BATCH_BYTES = 4 * 1024 * 1024
Locator = Annotated[str, Field(min_length=1, max_length=1024)]
Fingerprint = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
Effect = Literal["create", "replace", "delete", "rename"]


class EditRejected(ValueError):
    pass


class Edit(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    path: Locator


class Create(Edit):
    effect: Literal["create"]
    text: Annotated[str, Field(max_length=_MAX_FILE_BYTES, repr=False)]


class ExistingEdit(Edit):
    expected_blob: Fingerprint


class Replace(ExistingEdit):
    effect: Literal["replace"]
    start: Annotated[int, Field(ge=0, le=_MAX_FILE_BYTES)]
    old: Annotated[str, Field(max_length=_MAX_FILE_BYTES, repr=False)]
    text: Annotated[str, Field(max_length=_MAX_FILE_BYTES, repr=False)]
    symbol: Annotated[str, Field(min_length=1, max_length=300)] | None = None


class Delete(ExistingEdit):
    effect: Literal["delete"]


class Rename(ExistingEdit):
    effect: Literal["rename"]
    destination: Locator


Operation = Annotated[Create | Replace | Delete | Rename, Field(discriminator="effect")]


class EditBatch(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    checkpoint: Fingerprint
    operations: Annotated[tuple[Operation, ...], Field(min_length=1, max_length=64)]


@dataclass(frozen=True, slots=True)
class EditScope:
    paths: tuple[str, ...]
    directories: tuple[str, ...]
    effects: frozenset[Effect]
    protected: tuple[str, ...] = ()

    def permits(self, path: str, effect: Effect) -> bool:
        identity = _path_identity(path)
        if any(_within(identity, _path_identity(prefix)) for prefix in self.protected):
            return False
        return effect in self.effects and (
            path in self.paths or any(_within(path, prefix) for prefix in self.directories)
        )


@dataclass(frozen=True, slots=True)
class File:
    content: bytes
    executable: bool = False

    @property
    def fingerprint(self) -> str:
        return sha256(self.content).hexdigest()


@dataclass(frozen=True, slots=True)
class FileIdentity:
    fingerprint: str
    executable: bool
    size: int


@dataclass(frozen=True, slots=True)
class CheckpointIndex:
    fingerprint: str
    files: Mapping[str, FileIdentity]


@dataclass(frozen=True, slots=True)
class Checkpoint:
    fingerprint: str
    files: Mapping[str, File]

    @classmethod
    def from_files(cls, files: Mapping[str, File]) -> "Checkpoint":
        snapshot = dict(files)
        _check_layout(snapshot)
        fingerprint = digest(
            {
                "contract": "build-candidate-tree.v1",
                "files": [
                    (path, file.fingerprint, file.executable)
                    for path, file in sorted(snapshot.items())
                ],
            }
        )
        return cls(fingerprint, MappingProxyType(snapshot))


SymbolResolver = Callable[[str, str, str, str], tuple[int, int] | None]


def apply_batch(
    checkpoint: Checkpoint,
    batch: EditBatch,
    scope: EditScope,
    resolve_symbol: SymbolResolver | None = None,
) -> Checkpoint:
    if checkpoint.fingerprint != batch.checkpoint:
        raise EditRejected("STALE_CHECKPOINT")
    files = dict(checkpoint.files)
    edited_bytes = 0
    for operation in batch.operations:
        path = operation.path
        _check_path(path)
        if not scope.permits(path, operation.effect):
            raise EditRejected("EDIT_SCOPE_DENIED")
        if isinstance(operation, Create):
            if path in files:
                raise EditRejected("DESTINATION_EXISTS")
            content = _text_bytes(path, operation.text)
            files[path] = File(content)
            edited_bytes += len(content)
        else:
            existing = files.get(path)
            if existing is None or existing.fingerprint != operation.expected_blob:
                raise EditRejected("STALE_PREIMAGE")
            if isinstance(operation, Replace):
                content = _replacement(checkpoint, operation, existing, resolve_symbol)
                files[path] = File(content, existing.executable)
                edited_bytes += len(content)
            elif isinstance(operation, Rename):
                destination = operation.destination
                _check_path(destination)
                if not scope.permits(destination, operation.effect):
                    raise EditRejected("EDIT_SCOPE_DENIED")
                if destination in files or _path_identity(path) == _path_identity(destination):
                    raise EditRejected("DESTINATION_EXISTS")
                files[destination] = files.pop(path)
            else:
                del files[path]
        if edited_bytes > _MAX_BATCH_BYTES:
            raise EditRejected("EDIT_BATCH_BYTE_LIMIT")
    return Checkpoint.from_files(files)


def _replacement(
    checkpoint: Checkpoint,
    operation: Replace,
    file: File,
    resolve_symbol: SymbolResolver | None,
) -> bytes:
    path = operation.path
    old = _text_bytes(path, operation.old)
    new = _text_bytes(path, operation.text)
    start = operation.start
    end = start + len(old)
    if operation.symbol is not None:
        span = (
            resolve_symbol(checkpoint.fingerprint, path, operation.expected_blob, operation.symbol)
            if resolve_symbol is not None
            else None
        )
        if span is None or (start, end) != span:
            raise EditRejected("SYMBOL_ANCHOR_UNAVAILABLE")
    if end > len(file.content) or file.content[start:end] != old:
        raise EditRejected("STALE_TEXT_RANGE")
    result = file.content[:start] + new + file.content[end:]
    _screen(path, result)
    return result


def _within(path: str, prefix: str) -> bool:
    return path == prefix or path.startswith(prefix + "/")


def _path_identity(path: str) -> str:
    return normalize("NFC", normalize("NFC", path).casefold())


def _check_path(path: str) -> None:
    parts = path.split("/")
    if (
        len(path.encode("utf-8", errors="replace")) > 1024
        or len(parts) > 64
        or any(part in {"", ".", ".."} for part in parts)
        or "\\" in path
        or any(ord(character) < 32 or ord(character) == 127 for character in path)
        or exclusion_reason(path, False)
        or PurePosixPath(path).as_posix() != path
    ):
        raise EditRejected("UNSAFE_EDIT_PATH")
    try:
        path.encode("utf-8")
    except UnicodeEncodeError:
        raise EditRejected("UNSAFE_EDIT_PATH") from None


def _check_layout(files: Mapping[str, File]) -> None:
    entries: dict[str, str] = {}
    for path in files:
        _check_path(path)
        parts = path.split("/")
        for count in range(1, len(parts) + 1):
            prefix = "/".join(parts[:count])
            if count < len(parts) and prefix in files:
                raise EditRejected("EDIT_FILE_DIRECTORY_COLLISION")
            if entries.setdefault(_path_identity(prefix), prefix) != prefix:
                raise EditRejected("EDIT_PATH_ALIAS")


def _screen(path: str, data: bytes) -> None:
    if len(data) > _MAX_FILE_BYTES:
        raise EditRejected("EDIT_FILE_BYTE_LIMIT")
    try:
        value, encoding = decode_source(data, python=path.endswith((".py", ".pyi")))
        if encoding not in {"utf-8", "utf-8-sig"}:
            raise EditRejected("UNSUPPORTED_EDIT_ENCODING")
        screen_content(value)
    except (SyntaxError, UnicodeError, ContentRejectedError):
        raise EditRejected("UNSUPPORTED_OR_SENSITIVE_EDIT") from None


def _text_bytes(path: str, text: str) -> bytes:
    try:
        data = text.encode("utf-8")
    except UnicodeEncodeError:
        raise EditRejected("UNSUPPORTED_EDIT_ENCODING") from None
    _screen(path, data)
    return data
