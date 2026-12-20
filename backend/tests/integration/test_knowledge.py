from pathlib import Path
from typing import Any, cast
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import Engine

from buildlens.api.main import create_app
from buildlens.core.config import Settings
from tests.semantic_support import CatalogStack
from tests.unit.test_build_agent import Provider

pytestmark = pytest.mark.integration


def test_operator_memory_approval_and_trace(
    pg_engine: Engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = tmp_path / "source"
    source.mkdir()
    private = tmp_path / "private"
    private.mkdir(mode=0o700)
    (source / "example.py").write_text("def calculate():\n    return 1\n")
    stack = CatalogStack(pg_engine, source)
    snapshot = str(stack.prepared().id)
    token = "p" * 40
    settings = Settings(
        database_url=pg_engine.url.render_as_string(hide_password=False),
        knowledge_enabled=True,
        knowledge_generation_enabled=True,
        build_enabled=True,
        build_operator_token=SecretStr(token),
        build_workspace_root=str(private),
    )
    base = f"/api/v1/projects/{stack.project.id}"
    provider = Provider()
    provider.body = dict(
        explanation="It declares calculate.",
        relationship="supports",
        citations=[cast(Any, 0)],
        caveat="No execution.",
        comprehension_question="What is known?",
    )
    monkeypatch.setattr("buildlens.api.knowledge_routes.semantic_generator", lambda _: provider)
    with TestClient(create_app(settings)) as client:
        assert client.get(base + "/knowledge/runs").status_code == 401
        client.headers.update({"Authorization": "Bearer " + token})

        def post(path: str, **kwargs: object) -> Any:
            response = client.post(base + path, json=kwargs)
            assert response.status_code == 200, response.text
            return response.json()

        w = post("/knowledge/search", snapshot=snapshot, query="calculate")[0]
        atom = w["facts"][0]
        claim = post(
            "/knowledge/claims",
            evidence=[w["ref"]],
            statement=dict(text="Declaration", alternatives=[[atom]]),
        )
        assert claim["assessment"]["status"] == "established"
        assert (
            post(
                "/knowledge/claims",
                evidence=[w["ref"]],
                statement=dict(text="Other", alternatives=[[dict(atom, value="different")]]),
            )["assessment"]["status"]
            == "unsupported"
        )
        lesson = post(
            "/knowledge/memory",
            claim=claim["claim"],
            category="lesson",
            text="Check callers of calculate.",
            anchor="calculate",
            snapshot=snapshot,
            share=True,
        )
        assert lesson["status"] == "provisional"
        from buildlens.infrastructure.persistence.project_memory import advisor

        advice = advisor(client.app.state.session_factory)
        assert advice(stack.project.id, snapshot, "calculate")
        inquiry = dict(snapshot=snapshot, question="calculate")
        ask = post("/knowledge/teach", **inquiry)
        assert "Check callers of calculate." in ask["exact"]
        edit = dict(action="reject", head=lesson["head"], reason="Not relevant")
        post("/knowledge/memory/" + lesson["entry"], **edit)
        assert (
            client.post(base + "/knowledge/memory/" + lesson["entry"], json=edit).status_code == 409
        )
        assert not advice(stack.project.id, snapshot, "calculate")
        assert (
            client.post(
                base + "/knowledge/teach",
                json=dict(**inquiry, attempt=ask["attempt"], confirmation=ask["confirmation"]),
            ).status_code
            == 409
        )
        assert len(client.get(base + "/knowledge/memory/" + lesson["entry"]).json()) == 2
        body = dict(claim=claim["claim"], question="What is declared?")
        preview = post("/knowledge/teach", **body)
        assert not provider.calls and "calculate" in preview["exact"]
        body.update(confirmation=preview["confirmation"], attempt=preview["attempt"])
        assert post("/knowledge/teach", **body)["interpretation"]["relationship"] == "supports"
        assert client.post(base + "/knowledge/teach", json=body).status_code == 409
        assert provider.calls == 1
        inv = post(
            "/investigations",
            intent=dict(
                snapshot_id=snapshot,
                question="Where is calculate declared?",
                locators=["example.py"],
            ),
            request_id=str(uuid4()),
        )
        for _ in range(8):
            if inv["status"] != "running":
                break
            inv = post(
                "/investigations/" + inv["id"] + "/slice",
                expected_checkpoint=inv["checkpoint"],
                request_id=str(uuid4()),
            )
        assert post("/knowledge/trace", kind="investigation", id=inv["id"])["timeline"]
        plan = post("/plans", intent=dict(snapshot_id=snapshot, objective="Change calculate"))["id"]
        path = "/plans/" + plan
        post(path + "/prepare")
        strategy = dict(
            premises=[
                dict(
                    claim="declaration",
                    observation=claim["claim"],
                    dependency="feasibility",
                    reason="Requires the declaration",
                )
            ],
            id="one",
            title="Change value",
            rationale="Requested",
            tasks=[dict(id="implement", title="Update", phase="implementation")],
        )
        post(
            path + "/draft",
            recommended="one",
            claims=[
                dict(
                    id="declaration",
                    text=" ".join([atom["subject"], atom["predicate"], atom["value"]]),
                    classification="inferred",
                ),
                dict(id="c", text="All callers accept it", classification="known"),
            ],
            strategies=[
                strategy,
                dict(
                    strategy,
                    id="two",
                    premises=[
                        dict(claim="c", dependency="correctness", reason="All clients rely on this")
                    ],
                ),
            ],
        )
        revision = post(path + "/publish")
        rid = revision["revision"]["id"]
        path += "/revisions/" + rid
        assert revision["revision"]["contract"] == "plan.v2"
        assert (
            client.post(base + path + "/approve", json=dict(digest=revision["digest"])).status_code
            >= 400
        )
        clean = post(path + "/review", strategy="one")
        risky = post(path + "/review", strategy="two")
        assert clean["assessments"]["declaration"]["status"] == "established"
        assert not clean["blockers"] and risky["blockers"]
        post(path + "/approve", strategy="one", decision=dict(review=clean["review"]))
        body2 = dict(
            plan=plan,
            revision=rid,
            revision_digest=revision["digest"],
            strategy="two",
            scope=dict(paths=["example.py"], effects=["replace"]),
        )
        assert client.post(base + "/builds/preview", json=body2).status_code == 403
        assert (
            client.post(
                base + path + "/approve",
                json=dict(strategy="two", decision=dict(review=risky["review"])),
            ).status_code
            == 403
        )
        post(
            path + "/approve",
            strategy="two",
            decision=dict(
                review=risky["review"],
                exceptions={key: "Owner will verify all clients" for key in risky["blockers"]},
            ),
        )
        grant = post("/builds/preview", **body2)
        assert grant["approval_generation"] == 1
        assert client.post(base + "/builds", json=dict(grant, strategy="one")).status_code == 403
        build = post("/builds", **grant)
        from buildlens.domain.build_run import BuildGrant

        build_path = "/builds/" + grant["run"]
        state = post(
            build_path + "/approve",
            generation=build["generation"],
            request=str(uuid4()),
            confirmation=BuildGrant.model_validate(grant).fingerprint,
        )
        fact = post(
            build_path + "/candidate-analysis", checkpoint=state["checkpoint"], paths=["example.py"]
        )["facts"][0]
        symbol = fact["symbols"][0]
        original = (source / "example.py").read_bytes()
        updated = post(
            build_path + "/edit",
            generation=state["generation"],
            request=str(uuid4()),
            task="implement",
            batch=dict(
                checkpoint=state["checkpoint"],
                operations=[
                    dict(
                        effect="replace",
                        path="example.py",
                        expected_blob=fact["blob"],
                        symbol=symbol["name"],
                        start=symbol["start"],
                        old=original[symbol["start"] : symbol["end"]].decode(),
                        text="def calculate():\n    return 2",
                    )
                ],
            ),
        )
        trace = post("/knowledge/trace", kind="build", id=build["grant"]["run"])
        focus = next(i for i, step in enumerate(trace["timeline"]) if step.get("before"))
        compare = dict(manifest=trace["manifest"], focus=focus)
        change = post("/knowledge/diff", **compare)
        assert "return 2" in change["after"] and "return 1" in change["before"]
        assert change["walkthrough"] and (source / "example.py").read_bytes() == original
        assert (
            client.post(
                base + "/knowledge/diff", json=dict(**compare, path="../escape")
            ).status_code
            == 403
        )
        next_review = post(path + "/review", strategy="two")
        post(
            path + "/approve",
            strategy="two",
            decision=dict(
                review=next_review["review"],
                exceptions={key: "Override" for key in next_review["blockers"]},
            ),
        )
        assert client.post(base + "/builds", json=grant).status_code == 403
        post(build_path + "/cancel", generation=updated["generation"], request=str(uuid4()))
        assert len([e for e in trace["timeline"] if e["title"] == "Selected strategy"]) == 1
        assert (
            client.get(f"/api/v1/projects/{uuid4()}/knowledge/claims/" + claim["claim"]).status_code
            >= 400
        )
