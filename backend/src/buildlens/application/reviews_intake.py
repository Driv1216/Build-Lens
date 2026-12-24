"""Freeze one comparison and build its path manifest (Stage 37, section 1).

Each origin uses its existing authority:

* a pair of admitted local snapshots;
* a sealed Build baseline and a checkpoint retained by the same run;
* an exact Stage 16 patch over an admitted snapshot, parsed and applied by the unchanged
  ``domain/impact_patch.py`` authority (its eight-file, 256 KiB, same-path limits stay);
* a GitHub pull request observed through completed Stage 35 reads.

Evidence boundary: provider file lists guide selection only. A pull request side becomes
authoritative only through a clean local snapshot recording the exact commit. Where trees
cannot be reconciled the review records a remote observation only and disables introduction
claims. A truncated or unobserved provider list marks the remaining paths unknown and can never
produce an unqualified clean result.
"""

from __future__ import annotations

import base64
import hashlib
import json
import re
from collections import defaultdict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from uuid import UUID

from buildlens.application.module_resolution import ModuleConfigs, is_module_config
from buildlens.application.reviews_impact import is_test
from buildlens.application.reviews_ports import (
    FilePage,
    PullRequestObservation,
    SideTree,
    SourceBytes,
    TreeEntry,
)
from buildlens.domain.external import ExternalError
from buildlens.domain.reviews import (
    CAUSE_VERSION,
    DETECTORS_VERSION,
    GITHUB_FILE_CAP,
    IMPACT_VERSION,
    MATCHER_VERSION,
    POLICY_EVALUATION_VERSION,
    ChangeKind,
    FrozenComparison,
    ManifestCompleteness,
    PathRow,
    PathStatus,
    PullRequestBinding,
    ReviewLimits,
    SideRef,
    review_digest,
    review_error,
)
from buildlens.domain.tools import Json

_CONFIG_FILES = 200
_CONFIG_BYTES = 256 * 1024
Reader = Callable[[str, int], SourceBytes]
_BINARY = (
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".webp",
    ".ico",
    ".pdf",
    ".zip",
    ".gz",
    ".tar",
    ".jar",
    ".woff",
    ".woff2",
    ".ttf",
    ".otf",
    ".mp3",
    ".mp4",
    ".mov",
    ".wasm",
    ".so",
    ".dylib",
    ".dll",
    ".exe",
    ".bin",
    ".pyc",
    ".class",
    ".sqlite",
    ".db",
)
_GENERATED = re.compile(
    r"(^|/)(package-lock\.json|yarn\.lock|pnpm-lock\.yaml|poetry\.lock|uv\.lock|Cargo\.lock|"
    r"Pipfile\.lock|composer\.lock)$|\.min\.(js|css)$|_pb2(_grpc)?\.pyi?$|\.generated\.|"
    r"(^|/)(dist|build|node_modules|__generated__|\.next|coverage)/|\.snap$"
)
_PROVIDER_STATUS: dict[str, ChangeKind] = {
    "added": "added",
    "removed": "removed",
    "modified": "modified",
    "renamed": "renamed",
    "changed": "modified",
    "copied": "added",
    "unchanged": "modified",
}


def tree_digest(tree: SideTree | None) -> str | None:
    if tree is None:
        return None
    return review_digest(
        [[path, entry.fingerprint, entry.mode] for path, entry in sorted(tree.entries.items())],
        domain="review-tree.v1",
    )


def git_blob_sha(data: bytes) -> str:
    """The Git object ID of a blob (SHA-1 over ``blob <size>\\0`` and the bytes)."""
    return hashlib.sha1(b"blob %d\0" % len(data) + data, usedforsecurity=False).hexdigest()


@dataclass
class Intake:
    comparison: FrozenComparison
    rows: list[PathRow]
    base: SideTree | None
    head: SideTree | None
    renames: dict[str, str] = field(default_factory=dict)
    """Added head path -> removed base path for unique exact file moves."""
    base_reader: Reader | None = None
    head_reader: Reader | None = None
    provider_blobs: dict[str, str] = field(default_factory=dict)
    unknown_paths: bool = False
    observed_total: int | None = None


# ------------------------------------------------------------------ manifest


def _classify(
    path: str, entry: TreeEntry | None, other: TreeEntry | None
) -> tuple[PathStatus | None, str | None]:
    present = entry or other
    if present is None:
        return None, None
    if (entry is not None and entry.excluded) or (other is not None and other.excluded):
        return "excluded", (entry.reason if entry and entry.reason else None) or (
            other.reason if other and other.reason else None
        ) or "INVENTORY_EXCLUDED"
    if (entry is not None and entry.fingerprint is None) or (
        other is not None and other.fingerprint is None
    ):
        return "unavailable", "FINGERPRINT_UNAVAILABLE"
    if path.lower().endswith(_BINARY) or any(
        item is not None and item.content == "binary" for item in (entry, other)
    ):
        return "binary", "BINARY_CONTENT"
    if _GENERATED.search(path):
        return "generated", "GENERATED_CONTENT"
    return None, None


def local_manifest(
    base: SideTree,
    head: SideTree,
    *,
    language: Callable[[str], str | None],
    limits: ReviewLimits,
    source: str,
) -> tuple[list[PathRow], dict[str, str], bool]:
    """``(rows, renames, capped)`` for two authoritative trees."""
    removed: list[str] = []
    added: list[str] = []
    changed: list[tuple[str, ChangeKind]] = []
    for path in sorted(set(base.entries) | set(head.entries)):
        before, after = base.entries.get(path), head.entries.get(path)
        if before is not None and after is not None:
            if (
                before.fingerprint is not None
                and before.fingerprint == after.fingerprint
                and before.mode == after.mode
            ):
                continue
            changed.append((path, "modified"))
        elif before is not None:
            removed.append(path)
        else:
            added.append(path)
    by_removed: dict[tuple[str | None, str | None], list[str]] = defaultdict(list)
    by_added: dict[tuple[str | None, str | None], list[str]] = defaultdict(list)
    for path in removed:
        entry = base.entries[path]
        if entry.fingerprint:
            by_removed[(entry.fingerprint, entry.mode)].append(path)
    for path in added:
        entry = head.entries[path]
        if entry.fingerprint:
            by_added[(entry.fingerprint, entry.mode)].append(path)
    renames: dict[str, str] = {}
    for key, paths in by_added.items():
        sources = by_removed.get(key, [])
        if len(paths) == 1 and len(sources) == 1:
            renames[paths[0]] = sources[0]
    moved_from = set(renames.values())
    items: list[tuple[str, ChangeKind, str | None]] = [
        *[(path, kind, None) for path, kind in changed],
        *[(path, "removed", None) for path in removed if path not in moved_from],
        *[(path, "renamed" if path in renames else "added", renames.get(path)) for path in added],
    ]
    items.sort(key=lambda item: item[0])
    rows: list[PathRow] = []
    capped = len(items) > limits.manifest_rows
    for path, change, previous in items[: limits.manifest_rows]:
        before = base.entries.get(previous or path)
        after = head.entries.get(path)
        status, gap = _classify(path, after, before)
        lang = language(path)
        eligible = (
            status is None
            and lang is not None
            and all(
                entry is None or entry.size is None or entry.size <= limits.file_bytes
                for entry in (before, after)
            )
        )
        if status is None and lang is not None and not eligible:
            gap = "SOURCE_TOO_LARGE"
        rows.append(
            PathRow(
                ordinal=len(rows),
                path=path[:1024],
                previous_path=previous,
                change=change,
                status=status or change,
                before_fingerprint=before.fingerprint if before and change != "added" else None,
                after_fingerprint=after.fingerprint if after else None,
                before_mode=before.mode if before and change != "added" else None,
                after_mode=after.mode if after else None,
                language=lang,
                eligibility="eligible" if eligible else "ineligible",
                proof_coverage="unassessed" if eligible else "not_applicable",
                source=source,
                gap_reason=gap if not eligible else None,
            )
        )
    return rows, renames, capped


def remote_rows(
    pages: Sequence[FilePage], language: Callable[[str], str | None]
) -> tuple[list[PathRow], dict[str, str]]:
    """Provider-listed rows: remote observations that guide selection only."""
    rows: list[PathRow] = []
    blobs: dict[str, str] = {}
    for page in pages:
        for item in page.rows:
            path = item.get("filename")
            if not isinstance(path, str) or not path or len(path) > 1024:
                continue
            kind = _PROVIDER_STATUS.get(str(item.get("status")), "modified")
            sha = item.get("sha")
            if isinstance(sha, str) and re.fullmatch(r"[0-9a-f]{40}", sha):
                blobs[path] = sha
            previous = item.get("previous_filename")
            status: PathStatus | None = None
            gap: str | None = None
            if path.lower().endswith(_BINARY):
                status, gap = "binary", "BINARY_CONTENT"
            elif _GENERATED.search(path):
                status, gap = "generated", "GENERATED_CONTENT"
            rows.append(
                PathRow(
                    ordinal=len(rows),
                    path=path,
                    previous_path=previous if isinstance(previous, str) else None,
                    change=kind,
                    status=status or kind,
                    after_fingerprint=("git:" + sha) if isinstance(sha, str) else None,
                    language=language(path),
                    eligibility="unknown",
                    proof_coverage="listed_only",
                    source="remote_observation",
                    gap_reason=gap or "REMOTE_OBSERVATION_ONLY",
                )
            )
    return rows, blobs


def reconcile_provider(rows: list[PathRow], remote: list[PathRow]) -> list[PathRow]:
    """Mark local rows outside the provider list and add provider rows absent locally."""
    listed = {row.path for row in remote}
    local = {row.path for row in rows}
    result = [
        row
        if row.path in listed
        else row.model_copy(update={"gap_reason": row.gap_reason or "OUTSIDE_PROVIDER_MANIFEST"})
        for row in rows
    ]
    for row in remote:
        if row.path not in local:
            result.append(
                row.model_copy(
                    update={
                        "ordinal": len(result),
                        "status": "unavailable",
                        "gap_reason": "PROVIDER_LISTED_NOT_LOCAL",
                    }
                )
            )
    return result


# ------------------------------------------------------------------ pull requests


def pull_request_binding(
    observation: PullRequestObservation,
    pages: Sequence[FilePage],
    connection: UUID,
    pull_number: int,
    resource: str,
    producer: str,
    merge_base: str | None = None,
) -> PullRequestBinding:
    """``merge_base`` is the common ancestor of the two observed commits, read from a local clone
    that has both. The provider's file list does not name it."""
    if observation.connection != connection or observation.pull_number != pull_number:
        raise review_error("invalid", "REVIEW_PULL_REQUEST_ATTEMPT_MISMATCH")
    if not re.fullmatch(r"[0-9a-f]{40}", observation.head_commit) or not re.fullmatch(
        r"[0-9a-f]{40}", observation.base_tip
    ):
        raise review_error("invalid", "REVIEW_PULL_REQUEST_COMMITS_UNOBSERVED")
    gaps: list[str] = [
        *(() if merge_base else ("MERGE_BASE_UNOBSERVED",)),
        "FORK_IDENTITY_UNOBSERVED",
        "REPOSITORY_ID_UNOBSERVED",
    ]
    numbers = [page.page for page in pages]
    if numbers != list(range(1, len(pages) + 1)):
        raise review_error("invalid", "REVIEW_FILE_PAGES_NOT_CONTIGUOUS")
    for page in pages:
        if page.connection != connection or page.pull_number != pull_number:
            raise review_error("invalid", "REVIEW_FILE_PAGE_MISMATCH")
    listed = sum(len(page.rows) for page in pages)
    capped = any("GITHUB_FILE_LIST_CAP_REACHED" in page.gaps for page in pages) or (
        listed >= GITHUB_FILE_CAP
    )
    unfinished = pages[-1].continuation is not None and not capped
    total = observation.changed_files
    truncated = capped or unfinished or (total is not None and listed < total)
    if capped:
        gaps.append("GITHUB_FILE_LIST_CAP_REACHED")
    if unfinished:
        gaps.append("FILE_PAGES_INCOMPLETE")
    if total is None:
        gaps.append("OBSERVED_TOTAL_UNAVAILABLE")
    elif listed > total:
        gaps.append("LISTED_EXCEEDS_OBSERVED_TOTAL")
    manifest = review_digest(
        [
            [row.get("filename"), row.get("status"), row.get("sha"), row.get("previous_filename")]
            for page in pages
            for row in page.rows
        ],
        domain="review-pr-manifest.v1",
    )
    return PullRequestBinding(
        connection=observation.connection,
        repository=resource[:200],
        pull_number=pull_number,
        base_tip=observation.base_tip,
        merge_base=merge_base,
        head_commit=observation.head_commit,
        state=observation.state[:40],
        observed_total=total,
        listed=listed,
        pages=len(pages),
        truncated=truncated,
        manifest_digest=manifest,
        attempts=(observation.attempt, *(page.attempt for page in pages)),
        producer=producer[:200],
        gaps=tuple(gaps),
    )


def side_ref(
    tree: SideTree | None,
    *,
    authority: str | None = None,
    commit: str | None = None,
    gaps: Sequence[str] = (),
) -> SideRef:
    if tree is None:
        return SideRef(authority=authority or "missing", commit=commit, gaps=tuple(gaps))
    return SideRef(
        authority=tree.authority,
        identifier=tree.identifier[:200],
        tree_digest=tree_digest(tree),
        commit=tree.commit if tree.commit and re.fullmatch(r"[0-9a-f]{40}", tree.commit) else None,
        files=len(tree.entries),
        gaps=tuple(tree.gaps) + tuple(gaps),
    )


def reconcile_side(tree: SideTree | None, commit: str, label: str) -> tuple[bool, list[str]]:
    """A local snapshot is authoritative for a PR side only if it is clean and records the
    exact observed commit."""
    if tree is None:
        return False, [f"{label}_SNAPSHOT_NOT_SUPPLIED"]
    if tree.commit is None:
        return False, [f"{label}_SNAPSHOT_COMMIT_UNKNOWN"]
    if tree.commit != commit:
        return False, [f"{label}_SNAPSHOT_COMMIT_MISMATCH"]
    if tree.dirty is not False:
        return False, [f"{label}_SNAPSHOT_NOT_CLEAN"]
    return True, []


def freeze(
    origin: str,
    origin_payload: Json,
    base: SideRef,
    head: SideRef,
    *,
    manifest: ManifestCompleteness,
    pull_request: PullRequestBinding | None,
    producers: Mapping[str, str],
    gaps: Sequence[str],
) -> FrozenComparison:
    metadata_only = not head.available
    introduction = base.available and head.available
    if pull_request is not None and (
        pull_request.merge_base is None or pull_request.merge_base != base.commit
    ):
        # Compared with the tip, commits the branch never had look like removals it made.
        introduction = False
        if base.available and pull_request.merge_base is not None:
            gaps = [*gaps, "BASE_SNAPSHOT_IS_NOT_MERGE_BASE"]
    origin_digest = review_digest(origin_payload, domain="review-origin.v1")
    producer_map = dict(producers) | {
        "matcher": MATCHER_VERSION,
        "impact": IMPACT_VERSION,
        "detectors": DETECTORS_VERSION,
        "cause": CAUSE_VERSION,
        "policy_eval": POLICY_EVALUATION_VERSION,
    }
    body: Json = {
        "origin": origin,
        "origin_digest": origin_digest,
        "base": base.model_dump(mode="json"),
        "head": head.model_dump(mode="json"),
        "pull_request": pull_request.model_dump(mode="json") if pull_request else None,
        "manifest": "metadata_only" if metadata_only else manifest,
        "producers": producer_map,
    }
    return FrozenComparison(
        origin=origin,
        origin_digest=origin_digest,
        base=base,
        head=head,
        pull_request=pull_request,
        manifest="metadata_only" if metadata_only else manifest,
        metadata_only=metadata_only,
        introduction_claims=introduction,
        producers=producer_map,
        gaps=tuple(dict.fromkeys(gaps)),
        digest=review_digest(body, domain="review-comparison.v1"),
    )


# ------------------------------------------------------------------ slices and cursors


def encode_cursor(comparison: str, offset: int) -> str:
    raw = json.dumps(["review-slice.v1", comparison, offset]).encode()
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def decode_cursor(cursor: str) -> tuple[str, int]:
    try:
        raw = base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4))
        kind, comparison, offset = json.loads(raw)
        if (
            kind != "review-slice.v1"
            or not isinstance(comparison, str)
            or not isinstance(offset, int)
            or offset < 0
        ):
            raise ValueError("cursor")
        return comparison, offset
    except (ValueError, TypeError):
        raise review_error("invalid", "REVIEW_CURSOR_INVALID") from None


def select_slice(
    rows: Sequence[PathRow], offset: int, limit: int
) -> tuple[list[PathRow], int | None]:
    """Eligible changed rows in priority order: production sources before tests, then path.
    Returns the slice and the next offset (``None`` when the slice reaches the end)."""
    eligible = sorted(
        (row for row in rows if row.eligibility == "eligible"),
        key=lambda row: (is_test(row.path), row.path),
    )
    chosen = eligible[offset : offset + limit]
    following = offset + limit if offset + limit < len(eligible) else None
    return chosen, following


def module_configs(tree: SideTree | None, reader: Reader | None) -> ModuleConfigs:
    """The files that say how imports resolve (``pyproject.toml``, ``package.json``,
    ``tsconfig.json`` and the like). An unreadable one is recorded as unreadable."""
    if tree is None or reader is None:
        return ModuleConfigs()
    texts: dict[str, str | None] = {}
    for index, path in enumerate(sorted(item for item in tree.entries if is_module_config(item))):
        entry = tree.entries[path]
        if index >= _CONFIG_FILES or entry.excluded or entry.fingerprint is None:
            texts[path] = None
            continue
        try:
            data = reader(path, _CONFIG_BYTES).data
            texts[path] = (
                data.decode("utf-8")
                if hashlib.sha256(data).hexdigest() == entry.fingerprint
                else None
            )
        except (ExternalError, UnicodeDecodeError):
            texts[path] = None
    return ModuleConfigs.from_texts(texts)
