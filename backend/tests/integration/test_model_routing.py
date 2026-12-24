"""Stage 34 on PostgreSQL: routed previews and executions through the real call sites, with a
counting loopback stub instead of any model."""

from __future__ import annotations

import json
import time
from collections.abc import Iterator
from hashlib import sha256
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from alembic.config import Config
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import Engine, text
from sqlalchemy.exc import DBAPIError
from typer.testing import CliRunner

from alembic import command
from buildlens.api.main import create_app
from buildlens.application.semantic_generation import PlanSelection
from buildlens.cli.main import app as cli
from buildlens.core.config import Settings
from buildlens.domain.multimodal import Admission, Page, Span
from buildlens.domain.planning import Draft
from buildlens.domain.routing import CatalogDraft
from buildlens.infrastructure.persistence import media
from buildlens.infrastructure.runtime import LocalRuntime, semantic_generation_service
from tests.generation_support import StubModelServer, grounded_claims, package_of
from tests.integration.test_semantic_generation import _stack
from tests.routing_support import WEIGHTS, cloud, draft, loopback, pin
from tests.semantic_support import CatalogStack
from tests.unit.test_milestone_f import png

pytestmark = pytest.mark.integration
TOKEN = "r" * 40


def _reply(content: Any, model: str = "stub-model-1") -> Any:
    def answer(request: dict[str, Any]) -> tuple[int, dict[str, Any], dict[str, str]]:
        value = content(request) if callable(content) else content
        size = len(json.dumps(request["messages"], ensure_ascii=False).encode())
        return (
            200,
            {
                "model": model,
                "choices": [
                    {
                        "message": {
                            "content": value if isinstance(value, str) else json.dumps(value)
                        },
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"prompt_tokens": size // 4, "completion_tokens": 9},
            },
            {},
        )

    return answer


@pytest.fixture
def server() -> Iterator[StubModelServer]:
    value = StubModelServer()
    yield value
    value.close()


class Operator:
    """The terminal operator over HTTP."""

    def __init__(self, client: TestClient, project: Any, server: StubModelServer) -> None:
        self.client, self.base = client, f"/api/v1/projects/{project}"
        self.spec = loopback(
            server.url, capabilities=("json_schema", "image_input"), timeout_seconds=20
        )
        client.headers.update({"Authorization": "Bearer " + TOKEN})

    def post(self, path: str, status: int = 200, **body: Any) -> Any:
        found = self.client.post(path if path.startswith("/api") else self.base + path, json=body)
        assert found.status_code == status, found.text
        return found.json()

    def catalogue(self, *others: Any, expected: int = 0, ask: Any = None) -> Any:
        value = CatalogDraft(models=(self.spec, *others), ask=ask)
        return self.post(
            "/api/v1/models/catalog",
            catalog=value.model_dump(mode="json"),
            expected_revision=expected,
        )

    def pin(self, *rules: Any, expected: int = 0, mode: str = "active") -> Any:
        return self.post(
            "/routing/policy", policy=draft(*rules), mode=mode, expected_revision=expected
        )

    def decisions(self, task: str) -> list[dict[str, Any]]:
        found = self.client.get(self.base + "/routing/decisions", params={"task": task})
        items: list[dict[str, Any]] = found.json()["items"]
        return items


def _settings(engine: Engine, **changes: Any) -> Settings:
    values: dict[str, Any] = dict(
        _env_file=None,
        database_url=engine.url.render_as_string(hide_password=False),
        build_operator_token=SecretStr(TOKEN),
        model_routing_enabled=True,
    )
    return Settings(**(values | changes))


def test_routed_plan_generation_freezes_the_route_and_goes_stale(
    pg_engine: Engine, tmp_path: Path, server: StubModelServer
) -> None:
    (tmp_path / "target.py").write_text("def run():\n    return 'public'\n")
    stack = CatalogStack(pg_engine, tmp_path)
    snapshot = stack.prepared()
    server.reply = _reply(Draft(strategies=[]).model_dump(mode="json"))
    # The configured provider points nowhere: a routed plan must not use it.
    settings = _settings(pg_engine, plan_generation_enabled=True)
    with TestClient(create_app(settings)) as client:
        operator = Operator(client, stack.project.id, server)
        plan = operator.post(
            "/plans",
            intent={"objective": "Preserve the contract", "snapshot_id": str(snapshot.id)},
        )["id"]
        path = f"/plans/{plan}"
        operator.post(path + "/prepare")
        assert operator.post(path + "/preview", 409)["detail"]["code"] == "MODEL_CATALOG_REQUIRED"
        operator.catalogue()
        assert operator.post(path + "/preview", 409)["detail"]["code"] == "POLICY_MISSING"
        rule = pin("planning", operator.spec.key)
        operator.pin(rule)
        preview = operator.post(path + "/preview")
        assert preview["route"]["label"] == "operator choice, unqualified"
        assert preview["digest"] != preview["request_digest"]
        assert preview["destination"] == server.url and not server.requests
        operator.post(path + "/generate", 409, digest=preview["request_digest"])
        # A new policy revision with the same rules still ends the approval.
        operator.pin(rule, expected=1)
        stale = operator.post(path + "/generate", 409, digest=preview["digest"])
        assert stale["detail"]["code"] == "ROUTE_STALE" and not server.requests
        again = operator.post(path + "/preview")
        generated = operator.post(path + "/generate", digest=again["digest"])
        assert len(server.requests) == 1
        activity = generated["provider_activity"][-1]
        assert activity["status"] == "completed", activity
        assert activity["route"]["decision"] == again["route"]["decision"]
        used = operator.decisions("planning")[0]
        assert used["id"] == again["route"]["decision"]
        assert used["usage"][0]["output_tokens"] == 9 and used["usage"][0]["actual_usd"] is None
        detail = client.get(operator.base + "/routing/decisions/" + used["id"]).json()
        assert "unmeasured" in detail["note"]
        assert detail["candidates"][0]["qualification"] == "unqualified"


def test_routed_semantic_run_uses_only_the_approved_model(
    pg_engine: Engine, tmp_path: Path, server: StubModelServer
) -> None:
    import asyncio

    stack, snapshot = _stack(pg_engine, tmp_path)
    key = _any(stack, snapshot)
    server.reply = _reply(lambda request: grounded_claims(package_of(request)))
    settings = _settings(pg_engine, semantic_generation_enabled=True)
    with TestClient(create_app(settings)) as client:
        operator = Operator(client, stack.project.id, server)
        operator.catalogue()
        operator.pin(pin("semantic_claims", operator.spec.key))
        base = f"/api/v1/projects/{stack.project.id}/snapshots/{snapshot.id}/semantic"
        plan = operator.post(base + "/generation/plan", entity_keys=list(key))
        assert plan["caps"]["route"]["key"] == operator.spec.key
        assert plan["caps"]["request_timeout_seconds"] == 20 and not server.requests
        body: dict[str, Any] = dict(
            plan_id=plan["plan_id"], plan_digest=plan["plan_digest"], confirm=True
        )
        run = operator.post(base + "/generation", **body)
        assert run["state"] == "complete", run
        assert len(server.requests) == 1
        assert server.requests[0]["model"] == operator.spec.model
        assert len(operator.decisions("semantic_claims")[0]["usage"]) == 1
        # Routing switched off after the preview: the plan is refused, never sent elsewhere.
        other = operator.post(base + "/generation/plan", entity_keys=list(_any(stack, snapshot, 1)))
    runtime = LocalRuntime(
        _settings(pg_engine, semantic_generation_enabled=True, model_routing_enabled=False)
    )
    try:
        service = semantic_generation_service(runtime)
        from uuid import UUID

        from buildlens.application.routing import RouteStaleError

        with pytest.raises(RouteStaleError):
            service.execute(
                stack.project.id, snapshot.id, UUID(other["plan_id"]), other["plan_digest"], True
            )
        plain = service.plan(
            stack.project.id, snapshot.id, PlanSelection(entity_keys=_any(stack, snapshot, 1))
        )
        assert "route" not in plain.caps
    finally:
        asyncio.run(runtime.close())
    assert len(server.requests) == 1


def _any(stack: CatalogStack, snapshot: Any, index: int = 0) -> tuple[str, ...]:
    from buildlens.application.semantic_catalog import EntityFilters

    run = stack.catalog.select(stack.project.id, snapshot.id, None)[0]
    values, _ = stack.store.entity_page(run.id, EntityFilters(kind="symbol"), 500, 0)
    ready = [item.entity_key for item in values if item.context_coverage != "not_eligible"]
    return (ready[index],)


def test_routed_teaching_and_media_cover_the_route(
    pg_engine: Engine,
    tmp_path: Path,
    server: StubModelServer,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    (tmp_path / "example.py").write_text("def calculate():\n    return 1\n")
    stack = CatalogStack(pg_engine, tmp_path)
    snapshot = str(stack.prepared().id)
    settings = _settings(
        pg_engine,
        knowledge_enabled=True,
        knowledge_generation_enabled=True,
        ask_enabled=True,
        observability_enabled=True,
    )
    lesson = dict(
        explanation="It declares calculate.",
        relationship="supports",
        citations=[0],
        caveat="No execution.",
        comprehension_question="What is known?",
    )
    with TestClient(create_app(settings)) as client:
        operator = Operator(client, stack.project.id, server)
        operator.catalogue()
        operator.pin(pin("teaching", operator.spec.key), pin("media_vision", operator.spec.key))
        server.reply = _reply(lesson)
        inquiry: dict[str, Any] = dict(snapshot=snapshot, question="calculate")
        preview = operator.post("/knowledge/teach", **inquiry)
        assert preview["route"]["task"] == "teaching" and not server.requests
        approved: dict[str, Any] = dict(
            **inquiry, attempt=preview["attempt"], confirmation=preview["confirmation"]
        )
        answered = operator.post("/knowledge/teach", **approved)
        assert answered["interpretation"]["relationship"] == "supports"
        assert len(server.requests) == 1
        operator.post("/knowledge/teach", 409, **approved)

        # The media decoder is stubbed; evidence, routing, the gate and the receipt are real.
        data = png(390, 844)
        page = Page(
            width=390,
            height=844,
            sha=sha256(data).hexdigest(),
            ocr="applied",
            spans=(Span(text="Save", box=(2, 3, 60, 28), source="ocr", confidence=93),),
        )
        monkeypatch.setattr(media, "decode", lambda *_: ((page, data),))
        revision = media.Media(stack.factory, stack.project.id, settings).admit(
            Admission(
                purpose="design",
                consent=True,
                mime="image/png",
                sha=sha256(data).hexdigest(),
                classification="approval_required",
            ),
            data,
        )
        server.reply = _reply("The page shows a Save control (1.1).")
        ask = dict(
            search=dict(query="Save", revisions=[str(revision)], modality="lexical"),
            operation="generate",
            request=str(uuid4()),
        )
        review = operator.post("/media/ask", ask=ask)
        assert review["plan"]["route"]["key"] == operator.spec.key and len(server.requests) == 1
        done = operator.post("/media/ask", ask=ask | dict(approval=review["review"]))
        assert done["external"] and "Save" in done["interpretation"]
        assert done["provider"]["returned_model"] == "stub-model-1"
        assert done["provider"]["output_tokens"] == 9
        assert len(server.requests) == 2
        # An approval names one request, and that request can be sent only once.
        operator.post("/media/ask", 503, ask=ask | dict(approval=review["review"]))
        assert len(server.requests) == 2
        unseen = ask | dict(request=str(uuid4()), approval=review["review"])
        assert operator.post("/media/ask", 409, ask=unseen)["detail"]["code"] == "ROUTE_STALE"
        server.reply = lambda _: (500, None, {})
        failing = ask | dict(request=str(uuid4()))
        review = operator.post("/media/ask", ask=failing)
        lost = operator.post("/media/ask", 503, ask=failing | dict(approval=review["review"]))
        assert lost["detail"]["code"] == "MEDIA_DELIVERY_UNKNOWN"
        assert len(server.requests) == 3
        deadline = time.monotonic() + 5
        spans: list[Any] = []
        while time.monotonic() < deadline and len(spans) < 2:
            with pg_engine.connect() as connection:
                spans = list(
                    connection.execute(
                        text(
                            "SELECT payload FROM native_traces WHERE operation LIKE 'semantic_%'"
                            " OR payload::text LIKE '%media_vision.send%'"
                        )
                    ).scalars()
                )
            time.sleep(0.1)
        assert len(spans) == 2
        used = [e for s in spans for e in s["events"] if e["kind"] == "usage"]
        assert [event["attributes"]["output"] for event in used] == [9]
        assert "Save control" not in json.dumps(spans)


def test_api_authority_ask_route_shadow_replay_and_evidence(
    pg_engine: Engine, tmp_path: Path, server: StubModelServer
) -> None:
    (tmp_path / "target.py").write_text("def run():\n    return 1\n")
    stack = CatalogStack(pg_engine, tmp_path)
    stack.prepared()
    settings = _settings(pg_engine, ask_enabled=True, openai_api_key=SecretStr("k"))
    with TestClient(create_app(settings)) as client:
        body: dict[str, Any] = dict(
            catalog=CatalogDraft(models=(cloud("a"),)).model_dump(mode="json"), expected_revision=0
        )
        assert client.post("/api/v1/models/catalog", json=body).status_code == 401
        operator = Operator(client, stack.project.id, server)
        ask = pin("ask", "openai/gpt-6-luna")
        luna = cloud(
            "gpt-6-luna",
            capabilities=("json_schema", "token_count"),
            context_tokens=1_050_000,
            timeout_seconds=60,
        )
        assert client.get("/api/v1/generation").json()["enabled"] is False
        listed = operator.catalogue(luna, ask=ask)
        assert listed["models"][0]["locality_label"] == "loopback, not attested"
        operator.catalogue(luna, ask=ask, expected=1)
        conflict = operator.post(
            "/api/v1/models/catalog", 409, **(body | dict(expected_revision=1))
        )
        assert conflict["detail"]["code"] == "CATALOG_REVISION_CHANGED"
        # The settings name Gemini, but the catalog's Ask rule chooses the provider.
        status = client.get("/api/v1/generation").json()
        assert status["provider"] == "openai" and status["enabled"]
        assert status["route"]["label"] == "operator choice, unqualified"

        held = operator.post(
            f"/api/v1/models/{operator.spec.key}/attest",
            weights_digest=WEIGHTS,
            cloud_features_disabled=True,
        )
        described = client.get("/api/v1/models/catalog").json()["models"][0]
        assert described["locality_label"] == "operator-attested local"
        operator.post(f"/api/v1/models/attestations/{held['id']}/revoke")
        operator.post(f"/api/v1/models/attestations/{held['id']}/revoke", 404)

        operator.pin(pin("planning", operator.spec.key))
        operator.pin(pin("planning", luna.key), expected=1, mode="shadow")
        shown = client.get(operator.base + "/routing/policy").json()
        assert shown["active"]["revision"] == 1 and shown["shadow"]["revision"] == 2
        assert "unmeasured" in shown["note"]
        asked: dict[str, Any] = dict(
            task="planning", input_tokens_upper=1000, max_output_tokens=100
        )
        explained = operator.post("/routing/explain", **asked)
        assert explained["selected"] == operator.spec.key and explained["retained"] is False
        private = operator.post("/routing/explain", **asked, disclosure="local_only")
        assert private["selected"] is None
        assert not operator.decisions("planning")

        from buildlens.application.routing import need
        from buildlens.infrastructure.routing_runtime import routes

        found = routes(client.app.state)
        assert found is not None
        wanted = need("planning", "Follow.", 100, {"type": "object"}, 100)
        found.preview(stack.project.id, wanted)
        compared = client.get(operator.base + "/routing/shadow").json()
        assert compared["changes"][0]["after"] == luna.key
        replayed = operator.post("/routing/replay", policy=draft(pin("planning", "openai/none")))
        assert replayed["tasks"]["planning"]["newly_refused"] == 1
        assert "quality is not measured" in replayed["measures"]
        unknown = operator.post("/routing/evidence", 404, experiment=str(uuid4()))
        assert unknown["detail"]["code"] == "RECORD_NOT_FOUND"
        assert not server.requests


def test_cli_prepares_routing_while_it_is_off_and_downgrade_keeps_records(
    pg_engine: Engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from buildlens.core.config import get_settings

    (tmp_path / "target.py").write_text("def run():\n    return 1\n")
    stack = CatalogStack(pg_engine, tmp_path)
    project = str(stack.project.id)
    config = Config(str(Path(__file__).parents[2] / "alembic.ini"))
    config.set_main_option("script_location", str(Path(__file__).parents[2] / "alembic"))
    command.downgrade(config, "0046_build_applied")
    command.upgrade(config, "head")

    for name in ("SEMANTIC_PROVIDER", "SEMANTIC_MODEL", "GENERATION_PROVIDER"):
        monkeypatch.setenv("BUILDLENS_" + name, {"SEMANTIC_PROVIDER": "local"}.get(name, "gemini"))
    monkeypatch.setenv("BUILDLENS_SEMANTIC_MODEL", "coder")
    monkeypatch.setenv("BUILDLENS_SEMANTIC_BASE_URL", "http://127.0.0.1:9")
    get_settings.cache_clear()
    runner = CliRunner()
    refused = runner.invoke(cli, ["models", "import", "--from-settings"])
    assert refused.exit_code == 2 and "--context local/coder=TOKENS" in refused.output
    done = runner.invoke(
        cli,
        ["models", "import", "--from-settings", "--context", "local/coder=32768",
         "--server", "ollama", "--project", project],
    )  # fmt: skip
    assert done.exit_code == 0, done.output
    value = json.loads(done.output)
    assert value["routing_enabled"] is False and value["revision"] == 1
    assert not any(model["prices"] for model in value["models"])
    assert value["policy"]["active"]["rules"][0]["pinned"] == "local/coder"
    shown = runner.invoke(cli, ["route", "policy", project])
    assert shown.exit_code == 0 and "unmeasured" in shown.output
    assert runner.invoke(cli, ["route", "rebind", project]).exit_code == 0
    request = tmp_path / "request.json"
    request.write_text(
        json.dumps(dict(task="planning", input_tokens_upper=40_000, max_output_tokens=1000))
    )
    explained = runner.invoke(cli, ["route", "explain", project, str(request)])
    assert "CONTEXT_TOO_SMALL" in explained.output and explained.exit_code == 0
    with pytest.raises(DBAPIError, match="Refusing to discard"):
        command.downgrade(config, "0046_build_applied")


def test_investigation_route_is_retained_checked_and_skippable(
    pg_engine: Engine, tmp_path: Path, server: StubModelServer
) -> None:
    (tmp_path / "target.py").write_text("def run():\n    return 'public'\n")
    stack = CatalogStack(pg_engine, tmp_path)
    snapshot = stack.prepared()
    server.reply = _reply(
        {
            "hypotheses": [],
            "probes": [],
            "next_check": "",
            "runtime_probes": [],
            "runtime_intervention": None,
        }
    )
    settings = _settings(pg_engine, investigation_generation_enabled=True)
    with TestClient(create_app(settings)) as client:
        operator = Operator(client, stack.project.id, server)
        operator.catalogue()
        rule = pin("investigation", operator.spec.key)
        policy = operator.pin(rule, pin("build_edit", operator.spec.key))
        assert policy["active"]["inactive_tasks"] == []
        for stale in (True, False):
            created = operator.post(
                "/investigations",
                intent={
                    "snapshot_id": str(snapshot.id),
                    "question": "Why does run fail?",
                    "profile": "standard",
                    "model_opt_in": True,
                    "controller": "react",
                    "locators": ["target.py"],
                },
            )
            path = "/investigations/" + created["id"]
            state = operator.post(
                path + "/slice", request_id=str(uuid4()), expected_checkpoint=created["checkpoint"]
            )
            assert state["status"] == "awaiting_approval", state
            preview = client.get(operator.base + path + "/preview").json()
            assert preview["route"]["label"] == "operator choice, unqualified"
            assert preview["route"]["decision"] == state["pending"]["route"]["decision"]
            assert preview["digest"] == state["pending"]["digest"] != preview["request_digest"]
            checkpoint = state["checkpoint"]
            operator.post(
                path + "/approve",
                409,
                request_id=str(uuid4()),
                expected_checkpoint=checkpoint,
                digest=preview["request_digest"],
            )
            assert not server.requests
            if stale:
                operator.pin(rule, expected=1)
                refused = operator.post(
                    path + "/approve",
                    409,
                    request_id=str(uuid4()),
                    expected_checkpoint=checkpoint,
                    digest=preview["digest"],
                )
                assert refused["detail"]["reason"] == "POLICY_CHANGED" and not server.requests
                assert client.get(operator.base + path + "/preview").status_code == 409
                skipped = operator.post(
                    path + "/skip", request_id=str(uuid4()), expected_checkpoint=checkpoint
                )
                assert skipped["status"] == "running" and not skipped["usage"].get("model_attempts")
            else:
                approved = operator.post(
                    path + "/approve",
                    request_id=str(uuid4()),
                    expected_checkpoint=checkpoint,
                    digest=preview["digest"],
                )
                assert approved["usage"]["model_attempts"] == len(server.requests) == 1
        decisions = operator.decisions("investigation")
        assert len(decisions) == 2 and len(decisions[0]["usage"]) == 1
