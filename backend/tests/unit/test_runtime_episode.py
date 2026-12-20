"""The real protected selector, native journal validation, and conservative localization."""

import base64
import importlib.util
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast
from uuid import uuid4

import pytest

from buildlens.application.runtime_localization import browser_divergences
from buildlens.application.runtime_reproduction import freeze, read_observation
from buildlens.application.tools import ToolError
from buildlens.domain.runtime_exploration import (
    BrowserAction,
    BrowserExploration,
    BrowserLocator,
    BrowserPrediction,
    BrowserProbe,
    BrowserScenario,
    RuntimePropertyBinding,
    ServiceJob,
)
from buildlens.domain.source import digest


def policy_module() -> Any:
    spec = importlib.util.spec_from_file_location(
        "protected_policy", Path(__file__).parents[2] / "runner/guest/browser_policy.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def job() -> ServiceJob:
    return ServiceJob(
        scenario=BrowserScenario(
            actions=(
                BrowserAction(id="login", kind="fixture_login"),
                BrowserAction(
                    id="visible", kind="dom", locator=BrowserLocator(by="text", name="Value")
                ),
            ),
            exploration=BrowserExploration(
                expires_at=datetime.now(UTC) + timedelta(minutes=5),
                max_probes=2,
                probes=(
                    BrowserProbe(action=BrowserAction(id="console", kind="console"), cost=1),
                    BrowserProbe(
                        action=BrowserAction(id="direct", kind="http", value="/api/v1/items/"),
                        cost=2,
                        predictions=(
                            BrowserPrediction(hypothesis="server", value=digest("bad")),
                            BrowserPrediction(hypothesis="view", value=digest("good")),
                        ),
                    ),
                ),
            ),
        )
    )


def test_protected_selector_writes_before_dispatch_and_native_freeze_validates(
    tmp_path: Path,
) -> None:
    original = job()
    episode = policy_module().Episode(
        original.scenario.model_dump(mode="json"), str(tmp_path / "journal")
    )
    values = {"visible": "Value", "direct": "good", "console": []}
    for action in original.scenario.actions:
        episode.admit(action.model_dump(mode="json"))
        assert json.loads((tmp_path / "journal").read_text().splitlines()[-1])["kind"] == "intent"
        episode.observed(action.model_dump(mode="json"), values.get(action.id))
    first = episode.next()
    assert first["id"] == "direct"  # distinguishes explanations despite its higher cost
    for expected in ("direct", "console"):
        action = episode.next()
        assert action["id"] == expected
        episode.admit(action, True)
        episode.observed(action, values[expected])
    assert episode.next() is None
    assert episode.surviving == {"view"}
    observed = {
        "observer": "protected_browser",
        "renderer_isolation": True,
        "browser_children_stopped": True,
        "completed_actions": ["login", "visible", "direct", "console"],
        "values": values,
        "journal": episode.journal,
        "surviving": ["view"],
    }
    capture = {
        "vm_stopped": True,
        "outcome": "exit",
        "code": 0,
        "truncated": False,
        "stdout": base64.b64encode(json.dumps(observed).encode()).decode(),
    }
    frozen = freeze(original, capture)
    assert frozen.scenario.exploration is None
    assert [a.id for a in frozen.scenario.actions] == observed["completed_actions"]
    assert "expected" not in frozen.model_dump(mode="json")
    episode.journal[4]["request"] = "f" * 64
    capture["stdout"] = base64.b64encode(json.dumps(observed).encode()).decode()
    with pytest.raises(ToolError, match="RUNTIME_JOURNAL_INVALID"):
        read_observation(original, capture)


def test_expiry_duplicate_intent_and_prefix_guard_stop_without_extra_dispatch(
    tmp_path: Path,
) -> None:
    original = job().scenario.model_dump(mode="json")
    episode = policy_module().Episode(original, str(tmp_path / "journal"))
    action = original["actions"][0]
    episode.admit(action)
    with pytest.raises(ValueError, match="outside grant"):
        episode.admit(action)
    with pytest.raises(ValueError, match="prefix"):
        episode.policy["prefix_guards"] = [digest("expected")]
        episode.prefix(0, "different")
    episode.policy["expires_at"] = "2000-01-01T00:00:00Z"
    with pytest.raises(ValueError, match="expired"):
        episode.next()
    assert len(episode.journal) == 1


def test_first_boundary_requires_protected_request_response_pair_and_order() -> None:
    actions = (
        BrowserAction(id="login", kind="fixture_login"),
        BrowserAction(
            id="input", kind="fill", value="Title", locator=BrowserLocator(by="label", name="Title")
        ),
        BrowserAction(id="save", kind="click", locator=BrowserLocator(by="role", name="Save")),
        BrowserAction(id="read", kind="dom", locator=BrowserLocator(by="text", name="title")),
    )
    original = ServiceJob(scenario=BrowserScenario(actions=actions))
    observed = {
        "observer": "protected_browser",
        "renderer_isolation": True,
        "completed_actions": [a.id for a in actions],
        "values": {"read": "title"},
        "value_sequences": {"input": 2, "read": 8},
        "boundaries": [
            {
                "boundary": "request",
                "step": "save",
                "relationship": "request-3",
                "sequence": 3,
                "fields": {"title": digest("Title")},
            },
            {
                "boundary": "response",
                "step": "save",
                "relationship": "request-3",
                "sequence": 5,
                "fields": {"title": digest("title")},
            },
        ],
    }
    capture = {
        "scope": {"checkpoint": "a" * 64, "environment": "b" * 64},
        "execution": str(uuid4()),
        "vm_stopped": True,
        "outcome": "exit",
        "code": 0,
        "stdout": base64.b64encode(json.dumps(observed).encode()).decode(),
    }
    bindings = (
        RuntimePropertyBinding(
            name="title",
            input_step="input",
            observed_step="read",
            request_step="save",
            field="title",
        ),
    )
    result = cast(
        list[dict[str, Any]], browser_divergences(original, bindings, capture)["properties"]
    )[0]
    assert result["first_supported"] is True
    by_id = {o["id"]: o["property"] for o in result["observations"]}
    assert (by_id[result["from"]], by_id[result["to"]]) == ("request", "response")
    boundaries = cast(list[dict[str, Any]], observed["boundaries"])
    boundaries[1]["relationship"] = "another-request"
    capture["stdout"] = base64.b64encode(json.dumps(observed).encode()).decode()
    result = cast(
        list[dict[str, Any]], browser_divergences(original, bindings, capture)["properties"]
    )[0]
    assert not result["first_supported"]
    assert result["attribution"] == "unresolved"


def test_uncertain_native_episode_retains_parent_reservation_and_never_redispatches() -> None:
    from types import SimpleNamespace

    from buildlens.application.runtime_episode import InvestigationEpisodes
    from buildlens.domain.agent_runtime import InvestigationEpisode, Workflow, WorkflowSpec
    from buildlens.domain.investigation import profile

    project, run, snapshot, build_run = uuid4(), uuid4(), uuid4(), uuid4()
    parent = SimpleNamespace(
        id=run,
        checkpoint=0,
        status="running",
        runtime_execution=None,
        runtime_results={},
        usage={},
        effective_profile=profile("standard"),
        fence=1,
    )
    build = SimpleNamespace(
        grant=SimpleNamespace(run=build_run),
        checkpoint="a" * 64,
        generation=0,
        status="ready",
        diagnostics=[],
    )

    def reserve(*args: Any) -> Any:
        parent.runtime_execution = args[3]
        parent.usage["active_ms"] = args[5] * 1000
        return parent

    investigator = SimpleNamespace(
        store=SimpleNamespace(get=lambda *_: parent, reserve_runtime=reserve)
    )
    calls: list[tuple[Any, ...]] = []

    def dispatch(*args: Any) -> Any:
        calls.append(args)
        raise ToolError("LOST_ACKNOWLEDGEMENT", "conflict")

    builds = SimpleNamespace(
        store=SimpleNamespace(
            get=lambda *_: build,
            approved_revision=lambda *_: SimpleNamespace(
                intent=SimpleNamespace(snapshot_id=snapshot)
            ),
        )
    )
    diagnostics = SimpleNamespace(
        builds=builds,
        run=dispatch,
        executor=SimpleNamespace(
            environment="b" * 64, admit_service=lambda *_: None, fence=lambda *_: False
        ),
    )
    service = InvestigationEpisodes(investigator, diagnostics)
    workflow = Workflow(
        id=uuid4(),
        project=project,
        version="runtime.v3",
        spec=WorkflowSpec(
            definition="investigation",
            native_run=run,
            revision=str(snapshot),
            exploration=InvestigationEpisode(
                build_run=build_run,
                checkpoint="a" * 64,
                environment="b" * 64,
                job=job().model_dump(mode="json"),
            ),
        ),
    )
    preview = service.preview(workflow)
    inputs = {"confirmation": preview["confirmation"], "seconds": preview["body"]["seconds"]}
    operation = uuid4()
    with pytest.raises(ToolError, match="LOST_ACKNOWLEDGEMENT"):
        service.execute(workflow, operation, inputs)
    assert parent.runtime_execution == operation and parent.usage["active_ms"] > 0
    with pytest.raises(ToolError, match="RUNTIME_RECOVERY_REQUIRED"):
        service.execute(workflow, operation, inputs)
    assert service.reconcile(workflow, operation, inputs) is False
    assert len(calls) == 1


def test_minimization_and_input_variants_require_a_bounded_exact_change() -> None:
    from buildlens.application.runtime_reproduction import input_intervention, minimization_variants

    original = ServiceJob(
        scenario=BrowserScenario(
            actions=(
                BrowserAction(id="login", kind="fixture_login"),
                BrowserAction(
                    id="input",
                    kind="fill",
                    value="A",
                    locator=BrowserLocator(by="label", name="Title *"),
                ),
                BrowserAction(
                    id="wait", kind="wait", locator=BrowserLocator(by="text", name="Ready")
                ),
                BrowserAction(
                    id="read", kind="dom", locator=BrowserLocator(by="text", name="Result")
                ),
            )
        )
    )
    with pytest.raises(ToolError, match="INTERVENTION_UNSUPPORTED"):
        input_intervention(original, "input", "A")
    assert input_intervention(original, "input", "B").scenario.actions[1].value == "B"
    from hashlib import sha256

    from buildlens.domain.runtime_exploration import BrowserTraffic

    original = original.model_copy(
        update={
            "scenario": original.scenario.model_copy(
                update={
                    "traffic": (
                        BrowserTraffic(
                            path="/api/v1/items/",
                            method="POST",
                            body_digest=sha256(b'{"title":"A"}').hexdigest(),
                            request_bytes=4096,
                        ),
                    )
                }
            )
        }
    )
    changed = input_intervention(original, "input", "B")
    assert changed.scenario.traffic[0].body_digest == sha256(b'{"title":"B"}').hexdigest()

    assert len(minimization_variants(original, ("wait",))[0].scenario.actions) == 3
    with pytest.raises(ToolError, match="REQUIRED_STEP"):
        minimization_variants(original, ("read",))
    with pytest.raises(ToolError, match="MINIMIZATION_LIMIT"):
        minimization_variants(original, ("a", "b", "c", "d"))
