"""What a coding model is shown, assembled from current candidate bytes and retained facts.

Contract ``build-agent-context.v2``. The two latest observations are shown whole. Older ones, and
any whose files changed since, are reduced to their kind, outcome and digest, so a long run neither
repeats stale text nor hides that it already looked. Text that fails screening is withheld one file
or one observation at a time. Earlier rationales are labelled as claims.
"""

import json
from typing import cast
from uuid import uuid4

from pydantic import JsonValue

from buildlens.application.build_intelligence import CandidateIntelligence
from buildlens.application.build_obligations import compile_obligations
from buildlens.application.build_queries import CandidateQueries
from buildlens.application.builds import BuildService
from buildlens.application.tool_policy import Disclosure
from buildlens.application.tools import Dispatcher, Scope, ToolError, Work, screen_output
from buildlens.domain.build_agent import AgentObservation, BaselineQuery, ReadRange
from buildlens.domain.build_run import BuildRun
from buildlens.domain.build_workspace import CheckpointIndex
from buildlens.domain.tools import Json

LINE_BYTES = 8192
READ_BYTES = 24 * 1024
LEVELS = 4


def _argument_pairs(items: list[tuple[str, JsonValue]]) -> Json:
    value = dict(items)
    if len(value) != len(items):
        raise ValueError("Repeated native argument key")
    return value


def _clean(value: object) -> bool:
    try:
        screen_output(value)
    except ToolError:
        return False
    return True


def _segments(line: bytes) -> list[bytes]:
    """Split one long line on character boundaries. The same line always splits the same way."""
    parts, start = [], 0
    while start < len(line):
        end = min(start + LINE_BYTES, len(line))
        while end < len(line) and line[end] & 0xC0 == 0x80:
            end -= 1
        parts.append(line[start:end])
        start = end
    return parts


def read_lines(content: bytes, item: ReadRange, allowance: int) -> Json:
    """Whole lines up to the allowance, with the position to continue from."""
    lines = _lines(content)
    total = len(lines)
    result: Json = {"first_line": item.start_line, "total_lines": total, "next_line": None}
    if item.start_line > max(total, 1):
        raise ToolError("BUILD_READ_RANGE_OUTSIDE_FILE", "invalid")
    first = item.start_line - 1
    if first < total and len(lines[first]) > LINE_BYTES:
        parts = _segments(lines[first])
        if item.segment >= len(parts):
            raise ToolError("BUILD_READ_RANGE_OUTSIDE_FILE", "invalid")
        following = item.segment + 1 < len(parts)
        return result | {
            "last_line": item.start_line,
            "segment": item.segment,
            "segments": len(parts),
            "next_segment": item.segment + 1 if following else None,
            "next_line": None if following or item.start_line == total else item.start_line + 1,
            "text": parts[item.segment].decode("utf-8"),
        }
    if item.segment:
        raise ToolError("BUILD_READ_RANGE_OUTSIDE_FILE", "invalid")
    chosen: list[bytes] = []
    size = 0
    for line in lines[first : first + item.max_lines]:
        if len(line) > LINE_BYTES or size + len(line) > allowance:
            break
        chosen.append(line)
        size += len(line)
    last = first + len(chosen)
    return result | {
        "last_line": last,
        "next_line": last + 1 if last < total else None,
        "text": b"".join(chosen).decode("utf-8"),
    }


def _lines(content: bytes) -> list[bytes]:
    """Only ``\\n`` ends a line, so numbers here match the editing contract's."""
    parts = content.split(b"\n")
    return [part + b"\n" for part in parts[:-1]] + ([parts[-1]] if parts[-1] else [])


class AgentInputs:
    def __init__(
        self, builds: BuildService, intelligence: CandidateIntelligence, dispatcher: Dispatcher
    ) -> None:
        self.builds, self.intelligence, self.dispatcher = builds, intelligence, dispatcher
        self.queries = CandidateQueries(builds)

    def index(self, state: BuildRun, work: Work) -> CheckpointIndex:
        return self.queries.index(state.grant.project, state.grant.run, state.checkpoint, work)

    def require_paths(self, state: BuildRun, paths: tuple[str, ...], work: Work) -> None:
        """Refuse an unknown path before anything is reserved for it."""
        if len(paths) > 6 or len(set(paths)) != len(paths):
            raise ToolError("BUILD_AGENT_READ_PAGE_INVALID", "invalid")
        if paths and not set(paths) <= self.index(state, work).files.keys():
            raise ToolError("BUILD_CANDIDATE_PATH_MISSING", "invalid")

    def context(self, state: BuildRun, paths: tuple[str, ...], allowance: int, work: Work) -> Json:
        revision = self.builds.store.approved_revision(state.grant)
        strategy = next(
            item for item in revision.draft.strategies if item.id == state.grant.strategy
        )
        implemented = {item.id for item in state.tasks if item.status == "implemented"}
        selected = next(
            (
                item
                for item in strategy.tasks
                if item.id not in implemented
                and all(prerequisite.task in implemented for prerequisite in item.prerequisites)
            ),
            None,
        )
        if selected is None:
            raise ToolError("BUILD_AGENT_NO_READY_TASK", "conflict")
        index = self.index(state, work)
        if not paths:
            named = [
                *(
                    item.locator
                    for item in strategy.changes
                    if item.id in selected.changes and item.locator
                ),
                *revision.intent.locators,
            ]
            # A plan can name a file this Build has yet to create.
            paths = tuple(path for path in dict.fromkeys(named) if path in index.files)[:6]
        context: Json = {
            "contract": "build-agent-context.v2",
            "grant": state.grant.fingerprint,
            "checkpoint": state.checkpoint,
            "authorization_nonce": str(uuid4()),
            "intent": revision.intent.model_dump(mode="json"),
            "task": selected.model_dump(mode="json"),
            "progress": [item.model_dump(mode="json") for item in state.tasks],
            "obligations": [
                item.model_dump(mode="json")
                for item in compile_obligations(revision, strategy.id)
                if not revision.visual or item.id not in revision.visual.obligations
            ],
            "write_scope": {
                "paths": list(state.grant.scope.paths),
                "directories": list(state.grant.scope.directories),
                "effects": list(state.grant.scope.effects),
            },
            "baseline": {
                "snapshot": str(revision.intent.snapshot_id),
                "revision": state.grant.revision_digest,
                "authority": revision.authority,
                "receipt_ids": [str(item) for item in revision.receipts],
                "analyses": [
                    item
                    for item in revision.analysis[:8]
                    if len(str(item).encode()) <= 8192 and _clean(item)
                ],
                "qualification": "Baseline evidence requires candidate reconciliation",
            },
            "candidate": self.read_ranges(
                state, tuple(ReadRange(path=path) for path in paths), work, allowance
            )
            if paths
            else {"files": []},
            "observations": [],
            "history": [],
            "gaps": ["INDEPENDENT_VERIFICATION_REQUIRED"],
        }
        if revision.visual:
            # Give the model only independently authorized source context.
            context.pop("grant", None)
            cast(Json, context["baseline"]).pop("revision", None)
        if state.agent:
            self._history(state, index, context)
        screen_output(context)
        return context

    @staticmethod
    def _current(state: BuildRun, index: CheckpointIndex, item: AgentObservation) -> bool:
        if item.kind == "query_baseline" or item.checkpoint == state.checkpoint:
            return True
        return bool(item.blobs) and all(
            path in index.files and index.files[path].fingerprint == blob
            for path, blob in item.blobs.items()
        )

    def _history(self, state: BuildRun, index: CheckpointIndex, context: Json) -> None:
        assert state.agent is not None
        shown: list[JsonValue] = []
        history: list[JsonValue] = []
        repair: JsonValue = None
        for item in reversed(state.agent.observations):
            # Local-only native observations are described without their content.
            payload = {k: v for k, v in item.payload.items() if k != "outbound_allowed"}
            sendable = item.payload.get("outbound_allowed") is True and _clean(payload)
            current = self._current(state, index, item)
            entry: Json = {
                "kind": item.kind,
                "digest": item.fingerprint,
                "outcome": item.outcome,
                "current": current,
            }
            if item.kind == "verification_failure" and sendable:
                if repair is None:
                    repair = entry | {"payload": payload}
            elif sendable and current and len(shown) < 2:
                shown.append(entry | {"payload": payload})
            else:
                history.append(entry | ({"paths": sorted(item.blobs)} if item.blobs else {}))
        context["observations"] = shown[::-1]
        context["history"] = history[::-1]
        if repair is not None:
            context["repair"] = repair
        claims = [item for item in state.agent.claims if _clean(item)]
        if claims:
            context["earlier_model_claims"] = {"basis": "unverified_claim", "claims": claims}

    def read(
        self, state: BuildRun, paths: tuple[str, ...], work: Work, allowance: int = 32768
    ) -> Json:
        """The v1 read: the first 8 KiB of each file. Kept for actions retained under v1."""
        if not 1 <= len(paths) <= 6 or len(set(paths)) != len(paths):
            raise ToolError("BUILD_AGENT_READ_PAGE_INVALID", "invalid")
        tree = self.index(state, work)
        files: list[JsonValue] = []
        remaining = allowance
        for path in paths:
            work.remaining()
            file = tree.files.get(path)
            if file is None:
                raise ToolError("BUILD_CANDIDATE_PATH_MISSING", "invalid")
            content = self.queries.read(
                state.grant.project, state.grant.run, state.checkpoint, path, work
            ).content
            raw = content[: min(8192, remaining)]
            remaining -= len(raw)
            try:
                text = raw.decode("utf-8")
                if "\0" in text:
                    raise UnicodeError()
            except UnicodeError:
                files.append(
                    {
                        "path": path,
                        "blob": file.fingerprint,
                        "coverage": "binary_or_encoding_unavailable",
                    }
                )
                continue
            files.append(
                {
                    "path": path,
                    "blob": file.fingerprint,
                    "text": text,
                    "truncated": len(raw) != len(content),
                }
            )
        return {"checkpoint": tree.fingerprint, "files": files, "outbound_allowed": True}

    def read_ranges(
        self,
        state: BuildRun,
        ranges: tuple[ReadRange, ...],
        work: Work,
        allowance: int = READ_BYTES,
    ) -> Json:
        tree = self.index(state, work)
        if any(item.path not in tree.files for item in ranges):
            raise ToolError("BUILD_CANDIDATE_PATH_MISSING", "invalid")
        contents: dict[str, bytes] = {}
        files: list[JsonValue] = []
        remaining = min(allowance, READ_BYTES)
        for position, item in enumerate(ranges):
            work.remaining()
            if item.path not in contents:
                contents[item.path] = self.queries.read(
                    state.grant.project, state.grant.run, state.checkpoint, item.path, work
                ).content
            entry: Json = {"path": item.path, "blob": tree.files[item.path].fingerprint}
            content = contents[item.path]
            try:
                content.decode("utf-8")
                if b"\0" in content:
                    raise UnicodeError()
            except UnicodeError:
                files.append(entry | {"coverage": "binary_or_encoding_unavailable"})
                continue
            page = read_lines(content, item, remaining // (len(ranges) - position))
            if not _clean(page["text"]):
                files.append(entry | {"coverage": "withheld_sensitive"})
                continue
            remaining -= len(str(page["text"]).encode())
            files.append(entry | page)
        return {"checkpoint": tree.fingerprint, "files": files, "outbound_allowed": True}

    def query(self, state: BuildRun, action: BaselineQuery, work: Work) -> Json:
        revision = self.builds.store.approved_revision(state.grant)
        scope = Scope(
            state.grant.project,
            revision.intent.snapshot_id,
            "build",
            purpose="build_baseline_context",
            run_id=state.grant.run,
            fence=state.generation,
        )
        try:
            arguments = json.loads(action.arguments_json, object_pairs_hook=_argument_pairs)
            if not isinstance(arguments, dict):
                raise ValueError()
        except ValueError:
            raise ToolError("BUILD_AGENT_NATIVE_ARGUMENTS_INVALID", "invalid") from None
        result = self.dispatcher.invoke(scope, action.tool, arguments, work)
        outbound = (
            result.disclosure is not None
            and Disclosure.model_validate(result.disclosure).external()
        )
        return {
            "basis": "baseline_snapshot",
            "checkpoint": state.checkpoint,
            "result": result.model_dump(mode="json"),
            "outbound_allowed": outbound,
        }


def reduced(context: Json, level: int) -> Json:
    """Drop the least useful parts first. Task, repair failure and preimages are kept."""
    if level == 0:
        return context
    value = dict(context)
    value["gaps"] = [*cast(list[JsonValue], context["gaps"]), "CONTEXT_REDUCED"]
    value["history"] = cast(list[JsonValue], context["history"])[-(8 // level) :]
    value["baseline"] = {**cast(Json, context["baseline"]), "analyses": []}
    value["candidate"] = _shortened(cast(Json, context["candidate"]), 6144 // level)
    if level >= 2:
        value["observations"] = cast(list[JsonValue], context["observations"])[-1:]
        value.pop("earlier_model_claims", None)
        value.pop("untrusted_project_advice", None)
    if level >= 3:
        value["obligations"] = [
            {key: item[key] for key in ("id", "property", "mandatory")}
            for item in cast(list[Json], context["obligations"])
        ]
        value["observations"] = [
            item
            if len(json.dumps(item).encode()) <= 12288
            else {key: field for key, field in item.items() if key != "payload"}
            for item in cast(list[Json], value["observations"])
        ]
    return value


def _shortened(candidate: Json, maximum: int) -> Json:
    files: list[JsonValue] = []
    for item in cast(list[Json], candidate["files"]):
        text = item.get("text")
        if not isinstance(text, str) or len(text.encode()) <= maximum or "segment" in item:
            files.append(item)
            continue
        kept = text.encode()[:maximum].decode("utf-8", errors="ignore")
        kept = kept[: kept.rfind("\n") + 1]
        last = cast(int, item["first_line"]) + kept.count("\n") - 1
        files.append({**item, "text": kept, "last_line": last, "next_line": last + 1})
    return {**candidate, "files": files}
