"""Validate and apply an edit batch to a private, immutable candidate manifest.

``build-edit.v2`` batches replace text by quoting it. Every operation refers to the file as it was
in the named checkpoint, so several edits to one file need no offset arithmetic. Batches without a
contract are v1: byte offsets, applied one after another.
"""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from hashlib import sha256
from pathlib import PurePosixPath
from types import MappingProxyType
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, JsonValue

from buildlens.domain.build_protected import path_identity as _path_identity
from buildlens.domain.build_protected import protected_by_default
from buildlens.domain.eligibility import exclusion_reason
from buildlens.domain.source import ContentRejectedError, decode_source, digest, screen_content

_MAX_FILE_BYTES = 8 * 1024 * 1024
_MAX_BATCH_BYTES = 4 * 1024 * 1024
Locator = Annotated[str, Field(min_length=1, max_length=1024)]
Fingerprint = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
Effect = Literal["create", "replace", "delete", "rename"]


class EditRejected(ValueError):
    """A stable code, and paths, lines or digests that help repair the edit. Never file text."""

    def __init__(self, code: str, **detail: JsonValue) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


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


class ReplaceText(ExistingEdit):
    """Replace one quoted passage. ``start_line`` is needed only when the passage repeats."""

    effect: Literal["replace_text"]
    old: Annotated[str, Field(min_length=1, max_length=_MAX_FILE_BYTES, repr=False)]
    new: Annotated[str, Field(max_length=_MAX_FILE_BYTES, repr=False)]
    start_line: Annotated[int, Field(ge=1, le=_MAX_FILE_BYTES)] | None = None


OperationV2 = Annotated[Create | ReplaceText | Delete | Rename, Field(discriminator="effect")]


class EditBatchV2(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    contract: Literal["build-edit.v2"]
    checkpoint: Fingerprint
    operations: Annotated[tuple[OperationV2, ...], Field(min_length=1, max_length=64)]


AnyEditBatch = EditBatchV2 | EditBatch


@dataclass(frozen=True, slots=True)
class EditScope:
    paths: tuple[str, ...]
    directories: tuple[str, ...]
    effects: frozenset[Effect]
    protected: tuple[str, ...] = ()
    unprotected: tuple[str, ...] = ()

    def protects(self, path: str) -> bool:
        """Owner-named paths always win. Built-in ones yield only to an explicit exception."""
        identity = _path_identity(path)
        if any(_within(identity, _path_identity(prefix)) for prefix in self.protected):
            return True
        return protected_by_default(path) and not any(
            _within(identity, _path_identity(prefix)) for prefix in self.unprotected
        )

    def permits(self, path: str, effect: Effect) -> bool:
        if self.protects(path):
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
    batch: AnyEditBatch,
    scope: EditScope,
    resolve_symbol: SymbolResolver | None = None,
) -> Checkpoint:
    if checkpoint.fingerprint != batch.checkpoint:
        raise EditRejected("STALE_CHECKPOINT", checkpoint=checkpoint.fingerprint)
    if isinstance(batch, EditBatchV2):
        return _apply_v2(checkpoint, batch, scope)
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


def _apply_v2(checkpoint: Checkpoint, batch: EditBatchV2, scope: EditScope) -> Checkpoint:
    original = checkpoint.files
    texts: dict[str, list[ReplaceText]] = {}
    moves: dict[str, str] = {}
    deleted: set[str] = set()
    created: dict[str, File] = {}
    for operation in batch.operations:
        path = operation.path
        _check_path(path)
        _permit(scope, path, "replace" if operation.effect == "replace_text" else operation.effect)
        if isinstance(operation, Create):
            if path in original or path in created:
                raise EditRejected("DESTINATION_EXISTS", path=path)
            created[path] = File(_text_bytes(path, operation.text))
            continue
        existing = original.get(path)
        if existing is None:
            raise EditRejected("STALE_PREIMAGE", path=path, blob=None)
        if existing.fingerprint != operation.expected_blob:
            raise EditRejected("STALE_PREIMAGE", path=path, blob=existing.fingerprint)
        if isinstance(operation, ReplaceText):
            texts.setdefault(path, []).append(operation)
        elif isinstance(operation, Rename):
            _check_path(operation.destination)
            _permit(scope, operation.destination, "rename")
            if path in moves:
                raise EditRejected("EDITS_CONFLICT", path=path)
            moves[path] = operation.destination
        elif path in deleted:
            raise EditRejected("EDITS_CONFLICT", path=path)
        else:
            deleted.add(path)
    conflicting = deleted & (texts.keys() | moves.keys())
    if conflicting:
        raise EditRejected("EDITS_CONFLICT", path=min(conflicting))
    destinations = list(moves.values())
    for source, destination in moves.items():
        if (
            destination in original
            or destination in created
            or destinations.count(destination) > 1
            or _path_identity(source) == _path_identity(destination)
        ):
            raise EditRejected("DESTINATION_EXISTS", path=destination)
    edited = {path: _edited(path, original[path], items) for path, items in texts.items()}
    if sum(len(file.content) for file in (*edited.values(), *created.values())) > _MAX_BATCH_BYTES:
        raise EditRejected("EDIT_BATCH_BYTE_LIMIT", maximum=_MAX_BATCH_BYTES)
    files = {
        moves.get(path, path): edited.get(path, file)
        for path, file in original.items()
        if path not in deleted
    }
    return Checkpoint.from_files(files | created)


def _permit(scope: EditScope, path: str, effect: Effect) -> None:
    if not scope.permits(path, effect):
        raise EditRejected(
            "EDIT_SCOPE_DENIED", path=path, effect=effect, protected=scope.protects(path)
        )


def _edited(path: str, file: File, operations: list[ReplaceText]) -> File:
    content = file.content
    breaks = content.count(b"\n")
    crlf = breaks > 0 and content.count(b"\r\n") == breaks
    spans: list[tuple[int, int, bytes]] = []
    for operation in operations:
        old, new = _encoded(operation.old, crlf), _encoded(operation.new, crlf)
        start = _anchor(path, content, old, operation.start_line)
        spans.append((start, start + len(old), new))
    spans.sort(key=lambda item: item[:2])
    for before, after in zip(spans, spans[1:], strict=False):
        if after[0] < before[1]:
            raise EditRejected("EDITS_OVERLAP", path=path, line=_line(content, after[0]))
    parts: list[bytes] = []
    position = 0
    for start, end, new in spans:
        parts += [content[position:start], new]
        position = end
    result = b"".join((*parts, content[position:]))
    _screen(path, result)
    return File(result, file.executable)


def _encoded(text: str, crlf: bool) -> bytes:
    """A file that uses CRLF throughout keeps it when an edit quotes plain line breaks."""
    try:
        data = text.encode("utf-8")
    except UnicodeEncodeError:
        raise EditRejected("UNSUPPORTED_EDIT_ENCODING") from None
    return data.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n") if crlf else data


def _line(content: bytes, offset: int) -> int:
    return content.count(b"\n", 0, offset) + 1


def _anchor(path: str, content: bytes, old: bytes, start_line: int | None) -> int:
    found: list[int] = []
    position = content.find(old)
    while position >= 0:
        found.append(position)
        position = content.find(old, position + 1)
    if not found:
        raise EditRejected(
            "ANCHOR_MISSING",
            path=path,
            whitespace_differs=b" ".join(old.split()) in b" ".join(content.split()),
        )
    if len(found) == 1:
        return found[0]
    lines = [_line(content, offset) for offset in found]
    if lines.count(start_line or 0) != 1:
        raise EditRejected(
            "ANCHOR_AMBIGUOUS",
            path=path,
            matches=len(lines),
            lines=list(dict.fromkeys(lines))[:20],
        )
    return found[lines.index(start_line or 0)]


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
