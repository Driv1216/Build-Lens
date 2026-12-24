"""A skill service over real PostgreSQL with a counting, in-process native dispatcher.

The package, trust records, store and run engine are the production ones. Native results are
synthetic, so nothing here says anything about the quality of an analysis.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import Engine
from sqlalchemy.orm import sessionmaker

from buildlens.application.skills_ports import BuiltinPackage, LinkInspection, RawFile
from buildlens.application.skills_service import SkillService, SkillSettings
from buildlens.domain.external import Json
from buildlens.domain.skills import StepLink
from buildlens.domain.tools import Receipt, Result
from buildlens.infrastructure.persistence.models import ProjectRecord
from buildlens.infrastructure.persistence.skills import SqlAlchemySkillStore
from buildlens.infrastructure.skills_runtime import FileQuarantine, SkillPackageInspector
from tests.external_support import TERMINAL, Clock, Faults

STEPS: list[Json] = [
    {
        "name": "first",
        "operation": "source.search_text",
        "arguments": {"query": {"input": "term"}},
    },
    {
        "name": "second",
        "operation": "source.search_text",
        "arguments": {"query": {"input": "term"}},
    },
    {
        "name": "notes",
        "operation": "skill.load_reference",
        "mandatory": False,
        "arguments": {"path": {"value": "references/notes.md"}},
    },
    {"name": "check", "operation": "verification.link", "needs": ["first"]},
]
FIRST, SECOND, NOTES, CHECK = range(4)


def package() -> BuiltinPackage:
    manifest = {
        "schema_version": 1,
        "namespace": "builtin",
        "name": "demo",
        "version": "1.0.0",
        "title": "Demo",
        "inputs": [{"name": "term", "kind": "string", "description": "Literal text."}],
        "steps": STEPS,
        "obligations": [
            {
                "id": "checked",
                "property_class": "behavior",
                "property": "The change is verified.",
                "expected": "The linked report is verified.",
                "mandatory": True,
                "critical": True,
                "evidence_steps": ["check"],
            }
        ],
        "dependencies": [],
        "limits": {
            "capabilities": ["native.snapshot_read", "skill.reference", "approval.verification"],
            "max_steps": 8,
            "max_depth": 1,
            "max_loaded_text_bytes": 65536,
            "max_seconds": 900,
            "max_evidence_bytes": 65536,
            "max_provider_calls": 0,
        },
        "result": {
            "finding_steps": ["check"],
            "next_action": "Read the report.",
            "stop_conditions": [],
        },
        "references": ["references/notes.md"],
    }
    files = (
        RawFile("SKILL.md", b"---\nname: demo\ndescription: Demo procedure.\n---\n# Demo\n"),
        RawFile("buildlens.skill.json", json.dumps(manifest).encode()),
        RawFile("references/notes.md", b"# Notes\n"),
    )
    inspected = SkillPackageInspector().inspect_files(files, root="demo", archive_digest=None)
    return BuiltinPackage("demo", files, inspected.package.content_digest, ())


class Native:
    """Counts every native invocation that starts."""

    def __init__(self, calls: list[int]) -> None:
        self.calls = calls
        self.on: dict[int, Callable[[], object]] = {}

    def available(self, tool: str) -> tuple[bool, str | None]:
        return True, None

    def authority(self, project: UUID, snapshot: UUID) -> Json:
        return {"snapshot": str(snapshot)}

    def invoke(
        self,
        project: UUID,
        snapshot: UUID,
        snapshots: tuple[UUID, ...],
        tool: str,
        arguments: Json,
        *,
        run: UUID,
        fence: int,
        checkpoint: int,
        seconds: float,
    ) -> Result:
        self.calls.append(checkpoint)
        if hook := self.on.get(checkpoint):
            hook()
        return Result(
            receipt=Receipt(
                invocation_id=uuid4(),
                attempt_id=uuid4(),
                name=tool,
                version=1,
                project_id=project,
                snapshot_id=snapshot,
                caller="api",
                outcome="completed",
                elapsed_ms=1,
                observed_at="2026-12-20T00:00:00Z",
            ),
            data={"items": []},
            complete=True,
        )

    def list_files(self, *_: object) -> Any:
        raise AssertionError("discovery is not exercised here")

    def read_text(self, *_: object) -> Any:
        raise AssertionError("discovery is not exercised here")


class Links:
    def __init__(self) -> None:
        self.on: Callable[[], object] | None = None

    def available(self, kind: str) -> tuple[bool, str | None]:
        return True, None

    async def inspect(self, project: UUID, kind: str, record: Any) -> LinkInspection:
        if self.on:
            self.on()
        return LinkInspection("satisfied", "VERIFICATION_VERIFIED", "verification:1")

    def plan_obligations(self, *_: object) -> Any:
        raise AssertionError("no plan is bound here")


class SkillStore(Faults, SqlAlchemySkillStore):
    """The production store with injectable faults."""


class SkillWorld:
    """One project with the demo procedure trusted. ``process()`` models another worker."""

    def __init__(self, engine: Engine, root: Path) -> None:
        self.sessions = sessionmaker(engine)
        self.project, self.snapshot = uuid4(), uuid4()
        with self.sessions.begin() as session:
            session.add(
                ProjectRecord(
                    id=self.project,
                    name="Skills",
                    root_path=f"/skills-{self.project}",
                    updated_at=datetime.now(UTC),
                )
            )
        root.chmod(0o700)
        self.quarantine = FileQuarantine(str(root))
        self.clock = Clock()
        self.calls: list[int] = []
        self.package = package()
        self.process()

    def process(self) -> SkillService:
        self.store = SkillStore(self.sessions)
        self.native = Native(self.calls)
        self.links = Links()
        self.service = SkillService(
            self.store,
            self.quarantine,
            SkillPackageInspector(),
            self.native,
            self.links,
            SkillSettings(enabled=True),
            builtins=(self.package,),
            clock=self.clock,
        )
        return self.service

    async def start(self) -> Json:
        await self.service.ensure_builtins(self.project)
        listed = await self.service.inventory(self.project, None, 10)
        self.version = await self.service.version(self.project, UUID(str(listed.items[0]["id"])))
        self.run = await self.service.create_run(
            self.project,
            TERMINAL,
            uuid4(),
            UUID(str(self.version["id"])),
            str(self.version["closure_digest"]),
            self.snapshot,
            (),
            {"term": "needle"},
            None,
        )
        return self.run

    async def view(self) -> Json:
        self.run = await self.service.run(self.project, UUID(str(self.run["id"])))
        return self.run

    async def advance(self, link: StepLink | None = None, request: UUID | None = None) -> Json:
        revision = int(str((await self.view())["revision"]))
        self.run = await self.service.advance(
            self.project, TERMINAL, UUID(str(self.run["id"])), request or uuid4(), revision, link
        )
        return self.run

    async def cancel(self) -> Json:
        revision = int(str((await self.view())["revision"]))
        return await self.service.cancel(
            self.project, TERMINAL, UUID(str(self.run["id"])), uuid4(), revision
        )

    async def revoke(self) -> Json:
        return await self.service.revoke(
            self.project,
            TERMINAL,
            UUID(str(self.version["id"])),
            uuid4(),
            str(self.version["closure_digest"]),
            int(str(self.version["revision"])),
            None,
        )

    async def finish(self) -> Json:
        """Advance until the run is terminal, linking a report when one is asked for."""
        for _ in range(12):
            view = await self.view()
            if view["result"] is not None:
                return view
            waiting = view["pending_decisions"]
            assert isinstance(waiting, list)
            link = (
                StepLink(
                    ordinal=CHECK,
                    kind="verification",
                    record={"run": uuid4(), "session": uuid4()},
                )
                if waiting and not [s for s in states(view) if s == "pending"]
                else None
            )
            await self.advance(link)
        raise AssertionError("the run did not finish")


def states(view: Json) -> list[str]:
    steps = view["steps"]
    assert isinstance(steps, list)
    return [str(step["status"]) for step in steps if isinstance(step, dict)]


def codes(view: Json) -> list[object]:
    steps = view["steps"]
    assert isinstance(steps, list)
    return [step["code"] for step in steps if isinstance(step, dict)]
