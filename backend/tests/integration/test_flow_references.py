"""Who uses a symbol: the reference index, and the answers built on the same relations (backward
traces and Impact). A use is found, or the reason it may be missing is stated."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, delete, text

from buildlens.api.main import create_app
from buildlens.application.flow import FlowIntegrityError, FlowNotFoundError
from buildlens.application.flow_references import FlowReferenceService
from buildlens.application.flow_trace_service import FlowTraceService, TraceGraphCache
from buildlens.application.impact import (
    AnalysisRequest,
    ImpactService,
    PrepareRequest,
    SnapshotSelection,
)
from buildlens.core.config import Settings
from buildlens.domain.flow_trace import TraceQuery
from buildlens.infrastructure.persistence.flow_references import SqlAlchemyFlowReferenceStore
from buildlens.infrastructure.persistence.impact import SqlAlchemyImpactStore
from buildlens.infrastructure.persistence.models import FlowReferenceIndexRecord
from buildlens.infrastructure.structural.impact import syntax_contract
from buildlens.infrastructure.structural.supervisor import SupervisedSourceReader
from tests.flow_support import FlowStack
from tests.integration.test_flow_model import Graph
from tests.integration.test_flow_resolution import TYPESCRIPT

pytestmark = pytest.mark.integration

FILES = {
    **TYPESCRIPT,
    "src/lonely.mts": "export function lonely() { return 1; }\n",
    "src/legacy.cjs": "function old() {}\nmodule.exports = { old };\n",
    "src/named.cjs": "function named() {}\nexports.direct = named;\n",
    "src/loader.cjs": (
        "const { lonely } = require('./lonely.mjs');\nconst legacy = require('./legacy.cjs');\n"
        "legacy.old();\nrequire('./named.cjs').direct();\nmodule.exports = lonely();\n"
    ),
    "tools/main.go": "package main\n\nfunc Launch() {}\n\nfunc main() { Launch() }\n",
}


def test_uses_are_listed_with_tiers_witnesses_and_what_may_be_missing(
    pg_engine: Engine, tmp_path: Path
) -> None:
    stack = FlowStack(pg_engine, tmp_path, FILES)
    run = stack.build()
    g = Graph(stack, run)
    ids = (stack.project_id, stack.snapshot_id)
    service = FlowReferenceService(
        stack.flow, SqlAlchemyFlowReferenceStore(stack.stack.factory, stack.store)
    )

    # A language that is only read for declarations never reads as covered.
    assert run.outcome == "partial"
    assert run.coverage["uncovered_languages"] == {"Go": 1}
    assert run.coverage["diagnostics"]["LANGUAGE_NOT_COVERED"] == 1

    card = service.find(*ids, None, "Base")
    app, panel = g.scope("src/App.tsx", "App"), "render"
    assert {(i["label"], i["kind"]) for i in card["items"]} >= {
        ("App", "renders"),
        (panel, "renders"),
    }
    assert card["counts"]["renders"] == {"derived": 2}
    assert all(i["edges"] and i["edge_count"] >= len(i["edges"]) for i in card["items"])
    assert card["completeness"]["verdict"] == "incomplete"
    assert "LANGUAGE_NOT_COVERED:Go" in card["completeness"]["reasons"]
    # The same symbol by its catalog identity, and paging without loss.
    again = service.find(*ids, None, f"symbol:{card['symbol']['identity']}")
    assert again["items"] == card["items"]
    first = service.find(*ids, None, "Base", limit=1)
    rest = service.find(*ids, None, "Base", limit=50, after=first["next"])
    assert first["items"] + rest["items"] == card["items"]
    # What App uses, a CommonJS caller of an .mts module, and kinds and tiers as filters.
    used = service.find(*ids, None, app, incoming=False, kinds=("renders",))
    assert {i["label"] for i in used["items"]} == {"Panel", panel, "Item", "Base"}
    assert [i["kind"] for i in service.find(*ids, None, "lonely", tier="inferred")["items"]] == [
        "calls"
    ]
    for name in ("old", "named"):
        [caller] = service.find(*ids, None, name, kinds=("calls",))["items"]
        assert (caller["locator"], caller["sites"]) == ("src/loader.cjs", 1)
    assert service.find(*ids, None, "save")["candidates"]  # three methods: no list is guessed
    # A Go function has no callers to report: a gap, not an empty answer.
    go = service.find(*ids, None, "Launch")
    assert go["symbol"] is None and go["items"] == []
    assert go["completeness"]["reasons"] == ["LANGUAGE_NOT_COVERED:Go"]
    with pytest.raises(FlowNotFoundError):
        service.find(*ids, None, "nothing_has_this_name")

    # Backward traces and Impact follow the same relations and state the same gap.
    trace = FlowTraceService(stack.flow, stack.store, cache=TraceGraphCache()).trace(
        *ids, None, TraceQuery(g.scope("src/ui/Card.tsx", "Base"), "backward")
    )
    assert {"App", "render"} <= {h["label"] for h in trace["hops"]}
    timer = FlowTraceService(stack.flow, stack.store, cache=TraceGraphCache()).trace(
        *ids, None, TraceQuery(g.scope("src/store.ts", "start"), "backward")
    )
    assert timer["status"] == "incomplete_evidence"
    assert timer["absence"][0]["verdict"] == "ABSENCE_NOT_DETERMINABLE"
    assert "LANGUAGE_NOT_COVERED:Go" in timer["gaps"][0]["reasons"]
    _impact(pg_engine, stack, g)

    # A run without an index is projected from its edges; a changed index fails integrity.
    assert stack.store.integrity(run)["verified"]
    with pg_engine.begin() as connection:
        connection.execute(text("UPDATE flow_symbol_references SET edges = '[\"x\"]'::jsonb"))
    with pytest.raises(FlowIntegrityError):
        service.find(*ids, None, "Base")
    with pg_engine.begin() as connection:
        connection.execute(delete(FlowReferenceIndexRecord))
    assert service.find(*ids, None, "Base")["items"] == card["items"]

    app_ = create_app(Settings(database_url=pg_engine.url.render_as_string(hide_password=False)))
    with TestClient(app_) as client:
        url = f"/api/v1/projects/{ids[0]}/snapshots/{ids[1]}/references"
        body = client.get(url, params={"symbol": "Base", "kind": "renders"}).json()
        assert {i["label"] for i in body["items"]} == {"App", "render"}
        assert client.get(url, params={"symbol": "Base", "kind": "nope"}).status_code == 422
        assert client.get(url, params={"symbol": "nothing"}).status_code == 404


def _impact(engine: Engine, stack: FlowStack, g: Graph) -> None:
    service = ImpactService(
        SqlAlchemyImpactStore(engine), SupervisedSourceReader, syntax_contract()
    )
    selection = SnapshotSelection(snapshot_id=stack.snapshot_id)
    prepared = service.prepare(
        stack.project_id,
        PrepareRequest(
            selection=selection, locators=["src/lonely.mts", "tools/main.go"], seal_flow=True
        ),
    )
    assert [c["locator"] for c in prepared["completed"]] == ["src/lonely.mts"]
    assert {"locator": "tools/main.go", "reason": "LANGUAGE_NOT_COVERED"} in prepared["gaps"]

    def report(entity: str) -> dict[str, Any]:
        return service.analyze(
            stack.project_id, AnalysisRequest(mode="entity", before=selection, entity=entity)
        )

    card = report(g.scope("src/ui/Card.tsx", "Base"))
    mechanisms = {f["entity"]: f["mechanism"] for f in card["findings"]}
    assert mechanisms[g.scope("src/App.tsx", "App")] == "structural"  # it renders the component
    assert "LANGUAGE_NOT_COVERED:Go" in card["gaps"]
    # Holding a function as a value is weaker than running it.
    tick = {
        f["entity"]: f["mechanism"] for f in report(g.scope("src/store.ts", "onTick"))["findings"]
    }
    assert tick["scope:src/store.ts#m"] == "reference"
    # A TypeScript class is an entity of its own, by the identity the catalog uses.
    repo = "tsclass:src/store.ts#SqlRepo"
    named = report(f"symbol:{g.nodes[repo].attributes['identity']}")
    assert named["entity"] == repo and named["findings"]
