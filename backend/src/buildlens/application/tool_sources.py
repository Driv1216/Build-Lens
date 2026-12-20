"""Snapshot source tools over a narrow inventory and secure-reader port."""

from collections.abc import Callable
from hashlib import sha256
from pathlib import PurePosixPath
from typing import Protocol
from uuid import UUID

from buildlens.application.source_ports import SourceRead, SourceReadError
from buildlens.application.tools import Observation, Scope, ToolError, Work, screen_data
from buildlens.domain.eligibility import exclusion_reason
from buildlens.domain.entities import Artifact, ProjectVersion
from buildlens.domain.source import ContentRejectedError, decode_source, screen_content
from buildlens.domain.tools import (
    Evidence,
    FileText,
    InventoryArgs,
    ItemPage,
    Json,
    ReadArgs,
    Receipt,
    TextArgs,
    TextPage,
)


class Inventory(Protocol):
    def snapshot(self, scope: Scope) -> ProjectVersion: ...
    def files(
        self,
        scope: Scope,
        prefix: str,
        after: str,
        limit: int,
        *,
        fingerprint_status: str | None = None,
    ) -> list[Artifact]: ...
    def file(self, scope: Scope, locator: str, artifact_id: UUID | None = None) -> Artifact: ...
    def receipt(self, scope: Scope, invocation: UUID) -> Receipt: ...


class Reader(Protocol):
    def read_with_timeout(
        self,
        root: str,
        locator: str,
        max_bytes: int,
        expected_root_identity: tuple[int, int],
        timeout: float,
    ) -> SourceRead: ...
    def close(self) -> None: ...


def safe_locator(value: str) -> str:
    path = PurePosixPath(value)
    if (
        not value
        or path.is_absolute()
        or path.as_posix() != value
        or value == "."
        or ".." in path.parts
        or "\\" in value
        or any(ord(char) < 32 or ord(char) == 127 for char in value)
        or exclusion_reason(value, False)
    ):
        raise ToolError("LOCATOR_NOT_ADMITTED", "denied")
    screen_data(value)
    return value


def root_identity(snapshot: ProjectVersion) -> tuple[str, tuple[int, int]]:
    metadata = snapshot.root_observation or {}
    device, inode = metadata.get("device"), metadata.get("inode")
    if not snapshot.canonical_root or type(device) is not int or type(inode) is not int:
        raise ToolError("ROOT_IDENTITY_UNAVAILABLE")
    return snapshot.canonical_root, (device, inode)


class SourceTools:
    def __init__(self, inventory: Inventory, reader: Callable[[], Reader], max_bytes: int) -> None:
        self.inventory = inventory
        self.reader = reader
        self.max_bytes = max_bytes

    def list_files(self, scope: Scope, args: InventoryArgs, work: Work) -> Observation:
        prefix = safe_locator(args.prefix) if args.prefix else ""
        if args.after:
            safe_locator(args.after)
        rows = self.inventory.files(
            scope,
            prefix,
            args.after,
            args.limit + 1,
            fingerprint_status=args.fingerprint_status,
        )
        snapshot = self.inventory.snapshot(scope)
        work.remaining()
        items: list[Json] = [
            {
                "id": str(row.id),
                "locator": safe_locator(row.locator),
                "identity": str(row.stable_identity_id) if row.stable_identity_id else None,
                "fingerprint_status": row.fingerprint_status,
                "size": row.metadata.size_bytes if row.metadata else None,
            }
            for row in rows[: args.limit]
        ]
        more = len(rows) > args.limit
        gaps = []
        if more:
            gaps.append("INVENTORY_PAGE_LIMIT")
        if snapshot.scan_status != "complete" or snapshot.legacy_unverified:
            gaps.append("INVENTORY_INCOMPLETE")
        return Observation(
            ItemPage(items=items, next=rows[args.limit - 1].locator if more else None),
            {},
            gaps=gaps,
        )

    def bytes(
        self, scope: Scope, artifact: Artifact, work: Work, limit: int, *, snapshot: bool = True
    ) -> tuple[str, str, int]:
        locator = safe_locator(artifact.locator)
        root, identity = root_identity(self.inventory.snapshot(scope))
        expected = artifact.content_fingerprint
        if snapshot and (expected is None or artifact.fingerprint_status != "fingerprinted"):
            raise ToolError("SOURCE_FINGERPRINT_UNAVAILABLE")
        work.charge(files=1, worker_launches=1)
        bound = min(limit, self.max_bytes)
        reservation = None
        if work.ledger is not None:
            bound = min(bound, work.ledger.remaining("source_bytes"))
            if bound <= 0:
                raise ToolError("WORK_LIMIT_SOURCE_BYTES")
            reservation = work.ledger.reserve(source_bytes=bound)
        reader = self.reader()
        try:
            value = reader.read_with_timeout(
                root,
                locator,
                bound - 1 if reservation is not None else bound,
                identity,
                work.remaining(),
            )
        except SourceReadError as error:
            if reservation is not None:
                reservation.settle({"source_bytes": min(bound, error.bytes_consumed)})
            failure = ToolError(
                error.code, "timeout" if error.code == "ARTIFACT_TIMEOUT" else "unavailable"
            )
            failure.bytes_consumed = error.bytes_consumed
            raise failure from None
        finally:
            reader.close()
        if reservation is not None:
            reservation.settle({"source_bytes": value.size_bytes})
        fingerprint = sha256(value.data).hexdigest()
        if snapshot and expected and fingerprint != expected.digest:
            failure = ToolError("SOURCE_CHANGED", "conflict")
            failure.bytes_consumed = value.size_bytes
            raise failure
        try:
            text, _ = decode_source(value.data, python=locator.endswith(".py"))
            screen_content(text)
        except (ContentRejectedError, UnicodeError, SyntaxError, LookupError):
            failure = ToolError("SOURCE_SCREENING_OR_ENCODING_REJECTED", "denied")
            failure.bytes_consumed = value.size_bytes
            raise failure from None
        return text, fingerprint, value.size_bytes

    def read_file(self, scope: Scope, args: ReadArgs, work: Work) -> Observation:
        if bool(args.locator) == bool(args.artifact_id):
            raise ToolError("ONE_SOURCE_SELECTOR_REQUIRED", "invalid")
        artifact = self.inventory.file(
            scope, safe_locator(args.locator) if args.locator else "", args.artifact_id
        )
        text, fingerprint, size = self.bytes(scope, artifact, work, work.source_limit)
        lines = text.splitlines(keepends=True)
        start = args.start_line - 1
        if start >= len(lines) and (lines or start):
            failure = ToolError("LINE_OUT_OF_RANGE", "invalid")
            failure.bytes_consumed = size
            raise failure
        end = min(len(lines), start + args.lines)
        return Observation(
            FileText(
                locator=artifact.locator,
                start_line=args.start_line,
                end_line=end,
                text="".join(lines[start:end]),
                digest=fingerprint,
            ),
            {"source_window_complete": start == 0 and end == len(lines)},
            evidence=[
                Evidence(
                    kind="artifact",
                    key=str(artifact.id),
                    digest=fingerprint,
                    locator=artifact.locator,
                    line=args.start_line,
                    replay="matching_bytes",
                    authority={"snapshot": str(scope.snapshot)},
                )
            ],
            source_bytes=size,
        )

    def search_text(self, scope: Scope, args: TextArgs, work: Work) -> Observation:
        prefix = safe_locator(args.prefix) if args.prefix else ""
        if args.after:
            safe_locator(args.after)
        if "\n" in args.query or "\r" in args.query:
            raise ToolError("LITERAL_LINE_QUERY_REQUIRED", "invalid")
        rows = self.inventory.files(scope, prefix, args.after, args.max_files + 1)
        if args.resume_locator:
            locator = safe_locator(args.resume_locator)
            if prefix and locator != prefix and not locator.startswith(prefix + "/"):
                raise ToolError("RESUME_LOCATOR_OUTSIDE_SCOPE", "invalid")
            if not rows or rows[0].locator != locator:
                raise ToolError("RESUME_LOCATOR_CHANGED", "conflict")
        snapshot = self.inventory.snapshot(scope)
        gaps = (
            {"INVENTORY_INCOMPLETE"}
            if (snapshot.scan_status != "complete" or snapshot.legacy_unverified)
            else set()
        )
        items: list[Json] = []
        after = args.after
        consumed = 0
        frontier: Json | None = None
        for artifact in rows[: args.max_files]:
            if consumed >= work.source_limit:
                gaps.add("SOURCE_BYTE_LIMIT")
                break
            if work.remaining() < 0.12:
                gaps.add("SEARCH_TIME_LIMIT")
                break
            try:
                source, fingerprint, size = self.bytes(
                    scope,
                    artifact,
                    work.child(max(0.01, work.remaining() - 0.08)),
                    work.source_limit - consumed,
                )
                consumed += size
            except ToolError as error:
                if error.outcome == "cancelled":
                    raise
                consumed += error.bytes_consumed
                gaps.add(error.code)
                after = artifact.locator
                continue
            start_line = args.resume_line if artifact.locator == args.resume_locator else 1
            lines = source.splitlines()
            for line, text in enumerate(lines[start_line - 1 :], start_line):
                start = (
                    args.resume_column - 1
                    if artifact.locator == args.resume_locator and line == start_line
                    else 0
                )
                column = text.find(args.query, start)
                while column >= 0:
                    if len(items) >= args.limit:
                        frontier = {
                            "after": after,
                            "resume_locator": artifact.locator,
                            "resume_line": line,
                            "resume_column": column + 1,
                        }
                        gaps.add("MATCH_LIMIT")
                        break
                    items.append(
                        {
                            "locator": artifact.locator,
                            "line": line,
                            "column": column + 1,
                            "digest": fingerprint,
                            "artifact": str(artifact.id),
                        }
                    )
                    column = text.find(args.query, column + len(args.query))
                if frontier:
                    break
            if frontier:
                break
            after = artifact.locator
        if frontier or rows and after != rows[-1].locator:
            gaps.add("UNSEARCHED_FRONTIER")
        return Observation(
            TextPage.model_validate(
                {
                    "items": items,
                    "next": after if "UNSEARCHED_FRONTIER" in gaps else None,
                    "frontier": frontier,
                }
            ),
            {},
            gaps=sorted(gaps),
            source_bytes=consumed,
        )
