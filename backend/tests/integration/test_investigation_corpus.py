"""Frozen local capability cases; IDs and oracles are never passed to production runtime."""

import asyncio
import importlib.util
import json
import os
from pathlib import Path
from time import monotonic
from typing import Any
from uuid import uuid4

import pytest
from sqlalchemy import Engine

from buildlens.application.investigation_agenda import Agenda
from buildlens.application.tools import Work
from buildlens.application.work_ledger import Ledger
from buildlens.core.config import Settings
from buildlens.domain.investigation import Intent
from buildlens.infrastructure.planning_runtime import planning_runtime
from buildlens.infrastructure.runtime import LocalRuntime
from tests.semantic_support import CatalogStack, write

spec = importlib.util.spec_from_file_location(
    "investigation_evaluation", Path(__file__).parents[2] / "scripts/investigation_evaluation.py"
)
assert spec and spec.loader
corpus = importlib.util.module_from_spec(spec)
spec.loader.exec_module(corpus)
pytestmark = pytest.mark.integration


@pytest.mark.parametrize("case_id", list(corpus.FIXTURES))
def test_frozen_local_capability(pg_engine: Engine, tmp_path: Path, case_id: str) -> None:
    case = corpus.FIXTURES[case_id]
    frozen = json.loads(
        (Path(__file__).parents[1] / "fixtures/investigations/corpus.json").read_text()
    )
    assert frozen == corpus.freeze(), "Corpus must be frozen before scoring"
    write(tmp_path, case.get("before", case["files"]))
    stack = CatalogStack(pg_engine, tmp_path)
    baseline = stack.prepared() if "before" in case else None
    if baseline:
        write(tmp_path, case["files"])
    snapshot = stack.prepared()
    runtime = LocalRuntime(
        Settings(database_url=pg_engine.url.render_as_string(hide_password=False))
    )
    try:
        service = planning_runtime(runtime)
        intent = Intent(
            snapshot_id=snapshot.id,
            baseline_id=baseline.id if baseline else None,
            question=case["question"],
            locators=case["locators"],
        )
        state = service.investigator.create(stack.project.id, intent, uuid4())
        # Freeze the recipe before observing any results. Same starting agenda,
        # rules, tool dispatcher and ceilings; no observation-driven expansion.
        recipe = service.investigator.create(stack.project.id, intent, uuid4())
        actions = list(recipe.agenda)
        ledger = Ledger(recipe.effective_profile.work_limits(), dict(recipe.usage))
        for offset in range(0, len(actions[:12]), 3):
            recipe, finished = service.investigator.store.claim(
                recipe.project, recipe.id, recipe.checkpoint, uuid4()
            )
            ledger.merge(recipe.usage)
            if finished:
                break
            ledger.charge(active_ms=min(1000, ledger.remaining("active_ms")))
            slice_deadline = monotonic() + min(
                19, max(0, (ledger.remaining("active_ms") - 5000) / 1000)
            )
            charged_until = monotonic()
            try:
                for action in actions[offset : offset + 3]:
                    if ledger.remaining("store_batches") <= 6 or ledger.remaining("rows") <= 96:
                        break
                    recipe.usage = ledger.snapshot()
                    allowances = service.investigator.allowances(ledger, slice_deadline)
                    recipe.outstanding = allowances
                    recipe = service.investigator.store.commit(
                        recipe, recipe.checkpoint, uuid4(), "recipe_work_reserved"
                    )
                    ledger.merge(recipe.usage)
                    work = Work(
                        slice_deadline,
                        source_limit=allowances["source_bytes"],
                        ledger=ledger.child(allowances),
                    )
                    try:
                        result = service.dispatcher.invoke(
                            service.investigator._scope(recipe), action.tool, action.arguments, work
                        )
                        recipe.receipts.append(result.receipt.invocation_id)
                        if result.receipt.integrity_digest:
                            recipe.receipt_digests[str(result.receipt.invocation_id)] = (
                                result.receipt.integrity_digest
                            )
                        Agenda.accept(recipe, action, result, work)
                    except Exception as error:
                        if type(error).__name__ not in {"ToolError", "WorkLimit"}:
                            raise
                    ledger.charge(
                        active_ms=min(
                            ledger.remaining("active_ms"),
                            max(0, int((monotonic() - charged_until) * 1000)),
                        )
                    )
                    charged_until = monotonic()
                    recipe.usage = ledger.snapshot()
                    recipe.outstanding = {}
                    recipe = service.investigator.store.commit(
                        recipe, recipe.checkpoint, uuid4(), "recipe_observation"
                    )
                    ledger.merge(recipe.usage)
            finally:
                service.investigator.store.release(recipe.project, recipe.id, recipe.fence)
        if recipe.status == "running":
            recipe, finished = service.investigator.store.claim(
                recipe.project, recipe.id, recipe.checkpoint, uuid4()
            )
            ledger.merge(recipe.usage)
            if not finished:
                try:
                    recipe.usage = ledger.snapshot()
                    recipe.limits.append("FROZEN_RECIPE_WITHOUT_ADAPTIVE_EXPANSION")
                    Agenda.finalize(recipe, "frozen_recipe_complete")
                    recipe = service.investigator.store.commit(
                        recipe, recipe.checkpoint, uuid4(), "recipe_terminal_report"
                    )
                    ledger.merge(recipe.usage)
                finally:
                    service.investigator.store.release(recipe.project, recipe.id, recipe.fence)
        for _ in range(8):
            if state.status != "running":
                break
            state = service.investigator.slice(
                stack.project.id, state.id, state.checkpoint, uuid4()
            )
        assert state.status == "completed"
        supported = [
            assessment
            for card in state.hypotheses
            if card.interpretation.status == "supported_conditional"
            for assessment in card.mechanical
            if assessment.outcome == "established"
        ]
        gold = corpus.ORACLES[case_id]
        if gold["diagnosable"]:
            assert any(item.proposition.property == gold["predicate"] for item in supported), state
        else:
            assert supported == []
        assert state.report and state.report.runtime_verification == "unavailable"
        destination = os.getenv("BUILDLENS_INVESTIGATION_EVALUATION_DIR")
        if destination:
            target = Path(destination)
            target.mkdir(parents=True, exist_ok=True)

            def retained(run: Any) -> dict[str, Any]:
                return {
                    "checkpoint": run.model_dump(mode="json"),
                    "events": service.investigator.store.events(run.project, run.id),
                    "receipts": [
                        service.inventory.receipt(
                            service.investigator._scope(run), invocation
                        ).model_dump(mode="json")
                        for invocation in run.receipts
                    ],
                }

            (target / (case_id + ".json")).write_text(
                json.dumps(
                    {
                        "corpus_digest": frozen["digest"],
                        "investigator": retained(state),
                        "recipe": retained(recipe),
                    },
                    sort_keys=True,
                    indent=2,
                )
                + "\n"
            )
        print(
            json.dumps(
                {
                    "case": case_id,
                    "report_digest": state.report.integrity_digest,
                    "usage": state.usage,
                    "scoped_diagnosis": bool(supported),
                    "recipe_hypotheses": len(recipe.hypotheses),
                    "recipe_usage": ledger.snapshot(),
                },
                sort_keys=True,
            )
        )
    finally:
        asyncio.run(runtime.close())
