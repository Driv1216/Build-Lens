"""Category A invariants and Category B deterministic fixtures, no provider or VM."""

import base64
import json
import struct
import zlib
from hashlib import sha256
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest

from buildlens.application.multimodal import MediaAsk, Search, answer, pack
from buildlens.application.tool_policy import Disclosure
from buildlens.application.tools import ToolError
from buildlens.application.visual_comparison import frame, measure
from buildlens.application.visual_coverage import Coverage, enforce
from buildlens.application.visual_debug import producers, source_map
from buildlens.domain.build_verification import VerificationObligation
from buildlens.domain.multimodal import Evidence, Page, Span, layout, topology
from buildlens.domain.planning import Draft, Intent, Revision
from buildlens.domain.runtime_exploration import BrowserScenario, ServiceJob
from buildlens.domain.source import digest
from buildlens.domain.visual import Capture, VisualPredicate
from buildlens.infrastructure.build_native_verification import NativeCheck
from buildlens.infrastructure.media_decoder import decode
from buildlens.infrastructure.runtime_artifacts import rgb, validate_png, validate_visual_png
from tests.unit.test_frozen_browser import browser_check


def png(w: int, h: int, first: bytes = b"\xff\xff\xff") -> bytes:
    def chunk(kind: bytes, data: bytes) -> bytes:
        return (
            struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
        )

    row = b"\0" + b"\xff" * (w * 3)
    image = b"\0" + first + row[4:] + row * (h - 1)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(image))
        + chunk(b"IEND", b"")
    )


def test_historical_bytes() -> None:
    u = UUID(int=1)
    r = Revision(
        contract="plan.v2",
        plan_id=u,
        id=u,
        intent=Intent(snapshot_id=u, objective="Probe"),
        authority={},
        evidence=[],
        analysis=[],
        receipts=[],
        draft=Draft(),
        obligations=[],
        assertions=[],
        order={},
        checks=[],
        gaps=[],
        completeness="qualified",
        analytical_validity="qualified",
    )
    assert sha256(r.model_dump_json().encode()).hexdigest() == (
        "a15b8f88775eefd85b7e1dafc98457f3fd49b2c37a8f5db78f2d6b50f2a644e2"
    )
    assert "visual" not in browser_check().model_dump_json()


def test_decoder_boundary() -> None:
    with pytest.raises(ToolError, match="UNQUALIFIED"):
        decode(b"%PDF-", "image:latest --network=host")


def test_document_structure() -> None:
    def span(text: str, x: int, y: int) -> Span:
        return Span(text=text, box=(x, y, x + 90, y + 10), source="native", confidence=100)

    page = Page(
        width=480,
        height=480,
        sha="a" * 64,
        ocr="unused",
        spans=(span("1. Requirements", 8, 2), span("Save must fill available width", 8, 20)),
    )
    next_page = page.model_copy(
        update={
            "spans": (
                span("except in compact dialogs.", 8, 1),
                span("A -> B <- C", 8, 21),
                span("Figure 2", 8, 41),
                span("Name", 8, 60),
                span("State", 240, 60),
                span("Save", 8, 80),
                span("Ready", 240, 80),
            )
        }
    )
    regions = layout((page, next_page))
    assert ("exception_to", "1.2") in regions[4].links
    assert regions[6].links == (("caption_of", "2.2"),)
    assert [r.kind for r in regions[-5:]] == ["table", "cell", "cell", "cell", "cell"]
    assert regions[-1].links[1] == ("column", regions[-3].key)
    assert topology("A -> B <- C") == [("A", "B", "directed"), ("C", "B", "directed")]


@pytest.mark.parametrize("policy", ["rrf", "weighted"])
def test_pack_exception_and_disclosure(policy: Any) -> None:
    key = uuid4()
    q = Search(query="Save", revisions=(key,), policy=policy)
    a = Evidence(revision=key, key="1.1", role="intent", page=1, box=(0, 0, 20, 20), text="Save")
    b = a.model_copy(
        update=dict(key="2.1", page=2, text="except in dialogs", links=(("exception_to", "1.1"),))
    )
    packed = pack(q, [a, b, a.model_copy(update={"key": "crop"})], {a.identity: 1})
    assert packed.items == (a, b) and packed.missing == ("observation",)
    ask = MediaAsk(search=q, operation="generate", request=uuid4())
    calls: list[Any] = []

    def generate(prompt: str, image: bytes | None) -> str:
        calls.append(prompt)
        return "inference"

    local = Disclosure(classification="local_only", dependencies=["private"], content_digest="a")
    approved = local.model_copy(update={"classification": "approval_required"})
    preview = answer(key, ask, packed, [approved], None, "vision", generate, calls.append)
    assert not calls and preview["plan"]["remote_counts"] == 0
    authorized = ask.model_copy(update={"approval": preview["review"]})
    with pytest.raises(ToolError):
        answer(key, authorized, packed, [approved, local], None, "vision", generate, calls.append)
    assert not calls
    assert answer(key, authorized, packed, [approved], None, "vision", generate, calls.append)[
        "external"
    ]
    assert len(calls) == 2


@pytest.mark.parametrize(("w", "h"), [(1440, 900), (1170, 2532)])
def test_new_envelope_preserves_legacy(w: int, h: int) -> None:
    data = png(w, h)
    sha = sha256(data).hexdigest()
    with pytest.raises(ToolError):
        validate_png(data, sha)
    validate_visual_png(data, sha, w, h)
    with pytest.raises(ToolError):
        validate_visual_png(data, sha, h, w)
    assert rgb(data) == (w, h, b"\xff" * w * h * 3)
    original = browser_check().job
    assert isinstance(original, ServiceJob)
    with pytest.raises(ValueError):
        ServiceJob(scenario=original.scenario, output_bytes=393216)


def job(width: int) -> ServiceJob:
    original = browser_check().job
    assert isinstance(original, ServiceJob)
    v = Capture(width=width, height=844, dsf=1, target="read", state="home")
    return ServiceJob(
        scenario=BrowserScenario(actions=original.scenario.actions, visual=v), output_bytes=393216
    )


def test_frozen_coverage_and_guards(tmp_path: Path) -> None:
    original = browser_check()
    guard = original.compile(
        VerificationObligation(
            id=original.obligation,
            origin="plan",
            property_class="behavior",
            property="dashboard visible",
        )
    )
    jobs = [job(w) for w in (390, 768, 1280)]
    reference = uuid4()
    cases = tuple(
        VisualPredicate(
            reference=reference,
            reference_digest="b" * 64,
            scenario=j.fingerprint,
            capture=Capture.model_validate(j.scenario.visual),
            property="containment",
            guards=(guard.fingerprint,),
        )
        for j in jobs
    )
    attachment = Coverage(snapshot=uuid4(), strategy="fix", predicates=cases).attachment()
    checks = tuple(
        NativeCheck(id=v.identity, obligation=v.identity, visual=v, job=j, kind="visual").compile(o)
        for v, j, o in zip(cases, jobs, attachment.compile(), strict=True)
    )
    enforce(attachment, (*checks, guard))
    from buildlens.domain.build_verification import (
        EvidenceBasis,
        VerificationScope,
        assess,
        specification_digest,
    )
    from buildlens.infrastructure.build_receipts import HostReceiptKey, ReceiptVerifier

    keys = tmp_path / "keys"
    keys.mkdir(mode=0o700)
    signer = HostReceiptKey(keys)
    authenticate = ReceiptVerifier({signer.key_id: signer.public_key}).authenticate
    specs = (*checks, guard)
    obligations = tuple(c.obligation for c in specs)
    scope = VerificationScope(
        project=uuid4(),
        run=uuid4(),
        checkpoint="e" * 64,
        input_manifest="e" * 64,
        environment="f" * 64,
        specification=specification_digest(obligations, specs),
        material_impact_resolved=True,
    )
    receipts = tuple(
        signer.issue(
            scope,
            check,
            "violated" if check == guard else "satisfied",
            "completed",
            "a" * 64,
            EvidenceBasis(
                observation_source="host",
                assertion_source="host_oracle",
                oracle=check.oracle,
                candidate_controls_oracle=False,
                boundary="browser",
            ),
        )
        for check in specs
    )
    assert assess(scope, obligations, specs, receipts, authenticate).status == "failed"
    assert assess(scope, obligations, specs, receipts[:-1], authenticate).status == "partial"
    for bad in (checks, checks[1:] + (guard,), (*checks, checks[0], guard)):
        with pytest.raises(ToolError, match="INCOMPLETE"):
            enforce(attachment, bad)
    with pytest.raises(ValueError):
        NativeCheck(
            id="alias", obligation=cases[0].identity, job=jobs[0], kind="visual", visual=cases[0]
        )


def test_projection_masks_and_instability() -> None:
    j = job(390)
    v = j.scenario.visual
    assert v
    data = png(390, 844)
    pre = dict(
        masks=[],
        viewport=[390, 844, 1],
        present=True,
        box=[10, 10, 200, 40],
        boxes=True,
        visible=True,
        pointer=True,
        disabled=False,
        hit=[False] * 9,
        opacity=0,
    )
    cap = dict(
        version=v.version,
        mime="image/png",
        masked=True,
        policy=v.policy,
        target=v.target,
        state=v.state,
        mask=v.mask,
        width=390,
        height=844,
        elapsed_ms=100,
        pre=pre,
        post=pre,
        stable=True,
        digest=sha256(data).hexdigest(),
        data=base64.b64encode(data).decode(),
    )

    def result() -> dict[str, Any]:
        obs = dict(
            version="protected-browser-observation.v1",
            observer="protected_browser",
            renderer_isolation=True,
            browser_children_stopped=True,
            completed_actions=["login", "read"],
            values={},
            capture=cap,
        )
        return dict(
            outcome="exit",
            code=0,
            truncated=False,
            vm_stopped=True,
            descendants_stopped=True,
            stdout=base64.b64encode(json.dumps(obs).encode()).decode(),
        )

    f, raw = frame(j, result())
    predicate = VisualPredicate(
        reference=uuid4(),
        reference_digest="b" * 64,
        scenario=j.fingerprint,
        capture=v,
        property="painted",
        guards=("a" * 64,),
    )
    a = measure(v, f, raw, data, predicate)
    assert a["pixel"]["changed"] == 0 and a["browser"]["containment"]
    assert a["browser"]["occlusion"] and a["browser"]["pointer"] is False
    assert a["specification"]["matched"] is False and a["browser"]["functional"] is None
    b = measure(
        v, f.model_copy(update={"elapsed_ms": 110}), raw, png(390, 844, b"\0\0\0"), predicate
    )
    assert b["pixel"]["bounds"] == [0, 0, 1, 1] and a["comparison"] == b["comparison"]
    assert a["audit"] != b["audit"]
    missing = f.pre.model_copy(update={"present": None})
    pixels = predicate.model_copy(update={"property": "pixels", "expected": 0})
    unresolved = measure(
        v, f.model_copy(update={"pre": missing, "post": missing}), raw, data, pixels
    )
    assert unresolved["specification"]["matched"] is None
    from buildlens.application.visual_comparison import compare_observations

    record = dict(
        target="target",
        snapshot="snapshot",
        scope=dict(environment="env", checkpoint="a"),
        profile=v.model_dump(mode="json"),
        frame=f.model_dump(mode="json"),
        journey="same",
        disclosure=dict(dependencies=["capture"]),
    )
    paired = compare_observations(record, record, a, a, data, data)
    assert paired["pixel"]["changed"] == 0 and not paired["structural"]
    with pytest.raises(ToolError):
        compare_observations(record, record | dict(target="other"), a, a, data, data)
    cap["post"] = pre | dict(opacity=1)
    assert measure(v, *frame(j, result()), data, predicate)["specification"]["matched"] is None
    cap["post"] = pre
    pre["masks"] = [[0, 0, 20, 20]]
    with pytest.raises(ToolError):
        frame(j, result())
    pre["masks"] = []
    pre["password"] = "private"
    with pytest.raises(ToolError):
        frame(j, result())


def test_css_is_a_witness_not_a_cause() -> None:
    source = b".save { width: 50px; } .save { width: 45px; }"
    witnesses = producers(
        "button.css", source, dict(declarations=[digest([".save", "width", "50px"])])
    )
    assert witnesses[0]["selector_matches"] and witnesses[0]["survives_cascade"] is None
    assert witnesses[1]["applicable"] is None
    assert source_map(b'{"version":3,"sources":["Button.tsx"],"mappings":"AAAA"}', 0, 1) == dict(
        source="Button.tsx", line=1, column=0
    )


def test_private_route_fences_before_database() -> None:
    from fastapi.testclient import TestClient

    from buildlens.api.main import create_app
    from buildlens.core.config import Settings

    app = create_app(
        Settings(database_url="postgresql+psycopg://test@127.0.0.1:1/test", knowledge_enabled=True)
    )
    project = uuid4()
    url = f"/api/v1/projects/{project}/media"
    with TestClient(app) as client:
        assert client.get(url).status_code == 401
        issued = app.state.build_sessions.issue(project)
        activation = client.post("/api/v1/build-sessions/activate", json={"code": issued})
        assert activation.status_code == 200
        assert client.get(f"/api/v1/projects/{uuid4()}/media").status_code == 403
        assert client.post(url + "/admit", json={}).status_code == 403
        assert (
            client.post(
                url + "/admit", json={}, headers={"X-Build-CSRF": activation.json()["csrf"]}
            ).status_code
            == 422
        )
        assert client.get(url, headers={"Origin": "https://example.org"}).status_code == 403


def test_diagnostics_do_not_confer_edit_authority_or_allow_job_substitution(tmp_path: Path) -> None:
    from time import monotonic
    from unittest.mock import Mock

    from buildlens.application.build_diagnostics import Diagnostics
    from buildlens.application.tools import Work
    from buildlens.domain.build_run import WriteScope
    from buildlens.domain.build_workspace import EditBatch, Replace
    from tests.unit.test_build_runs import setup_service

    builds, initial, store, baseline = setup_service(tmp_path)
    project, run = initial.grant.project, initial.grant.run
    allowed = job(390)
    manifest = Coverage(
        snapshot=store.revision.intent.snapshot_id,
        strategy="chosen",
        diagnostic_job=allowed.fingerprint,
    )
    store.revision = store.revision.model_copy(update=dict(visual=manifest.attachment()))
    grant = initial.grant.model_copy(
        update=dict(
            scope=WriteScope(effects=()),
            revision_digest=digest(store.revision.model_dump(mode="json")),
        )
    )
    ready = store.create(initial.changed(grant=grant, status="ready"))
    work = Work(monotonic() + 10)
    batch = EditBatch(
        checkpoint=baseline.fingerprint,
        operations=(
            Replace(
                effect="replace",
                path="src/main.py",
                expected_blob=baseline.files["src/main.py"].fingerprint,
                start=4,
                old="1",
                text="2",
            ),
        ),
    )
    with pytest.raises(ToolError, match="DIAGNOSTIC_READ_ONLY"):
        builds.edit(project, run, ready.generation, uuid4(), "source", batch, work)
    executor = Mock()
    diagnostics = Diagnostics(builds, executor, Mock())
    with pytest.raises(ToolError, match="DIAGNOSTIC_JOB_NOT_APPROVED"):
        diagnostics.run(project, run, ready.generation, uuid4(), job(768), work)
    executor.visual_seconds.return_value = 60
    with pytest.raises(ToolError, match="VISUAL_DEADLINE_INSUFFICIENT"):
        diagnostics.run(project, run, ready.generation, uuid4(), allowed, work)
    executor.execute.assert_not_called()
    assert store.get(project, run) == ready
