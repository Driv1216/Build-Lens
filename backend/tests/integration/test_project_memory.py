"""Project memory: what an advisory request may carry, and one winner per review."""

import asyncio
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy import Engine

from buildlens.application.tools import ToolError
from buildlens.domain.knowledge import Assertion, Inquiry, MemoryInput, Reference, Review
from buildlens.infrastructure.persistence import knowledge_schema as k
from buildlens.infrastructure.persistence.project_memory import Memory, advisor
from tests.semantic_support import CatalogStack, write

pytestmark = pytest.mark.integration


class Desk:
    """Real claims about one admitted file; only the wording differs."""

    def __init__(self, engine: Engine, root: Path) -> None:
        write(root, {"example.py": "def calculate():\n    return 1\n"})
        self.stack = CatalogStack(engine, root)
        self.snapshot = UUID(str(self.stack.prepared().id))
        self.project = UUID(str(self.stack.project.id))
        self.advise = advisor(self.stack.factory)
        self.count = 0

    def call(self, name: str, *args: Any) -> Any:
        with self.stack.factory.begin() as session:
            return getattr(Memory(session, self.project), name)(*args)

    def remember(
        self, text: str, anchor: str = "verification", automatic: bool = False, **fields: Any
    ) -> dict[str, Any]:
        self.count += 1
        with self.stack.factory.begin() as session:
            memory = Memory(session, self.project)
            reference = memory.search(self.snapshot, "calculate")[0]
            fact = memory.resolve(reference).facts[0]
            claim = memory.inspect(
                Inquiry(
                    evidence=[reference],
                    statement=Assertion(text=f"Observation {self.count}", alternatives=[[fact]]),
                )
            )
            values = {"category": "lesson", "share": True} | fields
            return memory.create(
                MemoryInput(
                    claim=UUID(claim["claim"]),
                    text=text,
                    anchor=anchor,
                    snapshot=self.snapshot,
                    **values,
                ),
                automatic,
            )

    def review(self, item: dict[str, Any], action: str, target: str | None = None) -> Any:
        return self.call(
            "change",
            UUID(item["entry"]),
            Review(
                head=UUID(item["head"]),
                action=action,
                reason="Reviewed",
                target=UUID(target) if target else None,
            ),
        )


@pytest.fixture
def desk(pg_engine: Engine, tmp_path: Path) -> Desk:
    root = tmp_path / "source"
    root.mkdir()
    return Desk(pg_engine, root)


def test_repeated_lessons_cannot_crowd_out_what_the_owner_accepted(desk: Desk) -> None:
    accepted = desk.remember("Never skip the payment suite.", category="decision")
    desk.review(accepted, "accept")
    noted = desk.remember("The payment suite needs a seeded database.")
    for _ in range(14):
        desk.remember("Recheck the expected blob and checkpoint.", automatic=True)
    advice = desk.advise(desk.project, desk.snapshot, "Plan the verification of checkpoint blobs")
    assert [item["advice"] for item in advice] == [
        "Never skip the payment suite.",
        "The payment suite needs a seeded database.",
        "Recheck the expected blob and checkpoint.",
    ]
    assert [item["status"] for item in advice] == ["accepted", "provisional", "provisional"]
    assert {item["authority"] for item in advice} == {"untrusted advice only"}
    desk.review(noted, "retire")
    advice = desk.advise(desk.project, desk.snapshot, "verification")
    assert [item["status"] for item in advice] == ["accepted", "provisional"]


def test_unusable_entries_do_not_use_up_the_window(desk: Desk) -> None:
    wanted = desk.remember("Run the slow suite last.", category="decision")
    desk.review(wanted, "accept")
    for index in range(14):
        # Newer, provisional and shared, but not lessons: an advisory request never uses them.
        desk.remember(f"Suite convention number {index}.", category="convention", automatic=True)
        desk.remember(f"Other suite {index}.", anchor="elsewhere")
    advice = desk.advise(desk.project, desk.snapshot, "suite verification")
    assert [item["advice"] for item in advice] == ["Run the slow suite last."]


def test_private_and_unreviewed_memory_never_reaches_a_request(desk: Desk) -> None:
    desk.review(desk.remember("Private accepted note.", share=False), "accept")
    desk.remember("Unreviewed decision.", category="decision")
    assert desk.advise(desk.project, desk.snapshot, "verification") == []


def test_one_review_of_a_head_wins(desk: Desk) -> None:
    async def race() -> list[Any]:
        item = desk.remember("Check callers first.")
        return list(
            await asyncio.gather(
                *(asyncio.to_thread(desk.review, item, a) for a in ("accept", "reject", "retire")),
                return_exceptions=True,
            )
        )

    results = asyncio.run(race())
    assert sum(isinstance(item, dict) for item in results) == 1
    assert (
        sorted(str(r.code) for r in results if isinstance(r, ToolError))
        == ["MEMORY_HEAD_CHANGED"] * 2
    )


def test_two_reviews_that_name_each_other_do_not_deadlock(desk: Desk) -> None:
    async def race() -> list[Any]:
        one, two = desk.remember("Cache the result."), desk.remember("Never cache the result.")
        return list(
            await asyncio.gather(
                asyncio.to_thread(desk.review, one, "conflict", two["entry"]),
                asyncio.to_thread(desk.review, two, "conflict", one["entry"]),
                return_exceptions=True,
            )
        )

    for _ in range(6):
        results = asyncio.run(race())
        assert sum(isinstance(item, dict) for item in results) == 1
        assert [type(r) for r in results if not isinstance(r, dict)] == [ToolError]


def _observed(desk: Desk, text: str, runs: list[UUID], status: str = "provisional") -> list[str]:
    """Retained lessons whose claims cite these Build runs (synthetic records)."""
    entries = []
    with desk.stack.factory.begin() as session:
        memory = Memory(session, desk.project)
        for step, run in enumerate(runs):
            claim = memory.put(
                k.CLAIMS,
                Inquiry(evidence=[Reference(kind="build", id=run, step=step)]).model_dump(
                    mode="json"
                ),
                subject="build",
                origin="operator",
            )
            item = MemoryInput(
                claim=claim,
                category="lesson",
                text=text,
                anchor="verification",
                snapshot=desk.snapshot,
                share=True,
            )
            entries.append(str(memory._append(uuid4(), item, status, 1, "Seen", "native")["entry"]))
    return entries


def test_a_lesson_seen_in_several_runs_is_a_linked_provisional_group(desk: Desk) -> None:
    one, two = uuid4(), uuid4()
    entries = _observed(desk, "Recheck the blob.", [one, one, two])
    _observed(desk, "Only one run failed.", [one, one, one])
    _observed(desk, "Rejected by the owner.", [one, two], "rejected")
    desk.remember("Recheck the blob.")  # a note about source is not another occurrence
    groups = desk.call("recurrences")
    assert len(groups) == 1
    group = groups[0]
    assert group["advice"] == "Recheck the blob." and group["status"] == "provisional"
    assert group["distinct_runs"] == 2 and group["occurrences"] == 3
    assert {item["entry"] for item in group["entries"]} == set(entries)
    assert {item["source"]["id"] for item in group["entries"]} == {str(one), str(two)}
    assert "not" in group["authority"]


def test_repetition_never_changes_the_standing_of_a_lesson(desk: Desk) -> None:
    entries = _observed(desk, "Recheck the blob.", [uuid4() for _ in range(5)])
    desk.call("recurrences")
    assert {desk.call("history", UUID(e))[0]["status"] for e in entries} == {"provisional"}
