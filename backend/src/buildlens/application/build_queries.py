"""Checkpoint-qualified candidate search without semantic regeneration."""

from uuid import UUID

from buildlens.application.builds import BuildService
from buildlens.application.tools import ToolError, Work, screen_output
from buildlens.domain.build_workspace import Checkpoint, CheckpointIndex, File

CONTRACT = "candidate-search.v2"
FILE_HITS = 5
SNIPPET = 160


def _hits(path: str, blob: str, text: str, query: str) -> tuple[list[dict[str, object]], int]:
    """The first few matches in one file, and how many there are."""
    found: list[dict[str, object]] = []
    count = 0
    position = text.find(query)
    while position >= 0:
        count += 1
        if len(found) < FILE_HITS:
            begin = text.rfind("\n", 0, position) + 1
            end = text.find("\n", position)
            line = text[begin : len(text) if end < 0 else end].rstrip("\r")
            offset = max(0, min(position - begin - SNIPPET // 4, len(line) - SNIPPET))
            hit: dict[str, object] = {
                "path": path,
                "blob": blob,
                "line": text.count("\n", 0, position) + 1,
                "column": position - begin + 1,
            }
            try:
                # The whole line is screened, so a cut cannot hide part of a credential.
                screen_output(line)
                hit["snippet"] = line[offset : offset + SNIPPET]
            except ToolError:
                hit["withheld"] = "sensitive_text"
            found.append(hit)
        position = text.find(query, position + len(query))
    return found, count


class CandidateQueries:
    def __init__(self, builds: BuildService) -> None:
        self.builds = builds

    def checkpoint(self, project: UUID, run: UUID, expected: str, work: Work) -> Checkpoint:
        state = self.builds.store.get(project, run)
        if state.checkpoint != expected:
            raise ToolError("BUILD_CHECKPOINT_CHANGED", "conflict")
        return self.builds.checkpoints(run).open(expected, work)

    def index(self, project: UUID, run: UUID, expected: str, work: Work) -> CheckpointIndex:
        state = self.builds.store.get(project, run)
        if state.checkpoint != expected:
            raise ToolError("BUILD_CHECKPOINT_CHANGED", "conflict")
        return self.builds.checkpoints(run).index(expected, work)

    def read(self, project: UUID, run: UUID, expected: str, path: str, work: Work) -> File:
        state = self.builds.store.get(project, run)
        if state.checkpoint != expected:
            raise ToolError("BUILD_CHECKPOINT_CHANGED", "conflict")
        return self.builds.checkpoints(run).read(expected, path, work)

    def search(
        self,
        project: UUID,
        run: UUID,
        expected: str,
        query: str,
        work: Work,
        *,
        after: str = "",
        limit: int = 25,
        max_files: int = 100,
    ) -> dict[str, object]:
        """Literal search in path order. A page never splits a file, so ``next`` is a path."""
        if not 1 <= len(query) <= 256 or not 1 <= limit <= 100 or not 1 <= max_files <= 100:
            raise ToolError("BUILD_SEARCH_ARGUMENT_INVALID", "invalid")
        checkpoint = self.index(project, run, expected, work)
        page = self.builds.checkpoints(run).page(expected, after, max_files, work)
        found: list[dict[str, object]] = []
        more: dict[str, int] = {}
        inspected = 0
        unsearchable = 0
        last = after
        complete = not any(path > max(page, default=after) for path in checkpoint.files)
        for path, file in sorted(page.items()):
            if path <= after:
                continue
            if inspected == max_files or len(found) >= limit:
                complete = False
                break
            work.remaining()
            inspected += 1
            last = path
            try:
                text = file.content.decode("utf-8")
            except UnicodeDecodeError:
                unsearchable += 1
                continue
            if "\0" in text:
                unsearchable += 1
                continue
            hits, count = _hits(path, file.fingerprint, text, query)
            found.extend(hits)
            if count > len(hits):
                more[path] = count - len(hits)
        return {
            "contract": CONTRACT,
            "checkpoint": checkpoint.fingerprint,
            "matches": found,
            "further_matches": more,
            "next": last if not complete else None,
            "complete": complete,
            "files_inspected": inspected,
            "bytes_loaded": sum(len(file.content) for file in page.values()),
            "unsearchable_files": unsearchable,
            "coverage": "partial" if unsearchable else "searched_text",
            "kind": "literal_text",
        }
