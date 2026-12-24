"""Paired operations only. Never route media content through ordinary text transcripts."""

import asyncio
import base64
import json
import subprocess
from collections.abc import Callable
from typing import Any
from uuid import UUID, uuid4

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import Field
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from buildlens.api.build_sessions import authorize
from buildlens.api.planning_routes import _body, _error, _runtime
from buildlens.application.multimodal import (
    MAX_OUTPUT_TOKENS,
    Interpretation,
    MediaAsk,
    Search,
    answer,
)
from buildlens.application.outbound_gate import StructuredGenerator
from buildlens.application.routing import RouteNeed, RouteStaleError, route_of, routed_generator
from buildlens.application.tools import ToolError
from buildlens.application.tracing import separate_episode
from buildlens.application.visual_coverage import Coverage
from buildlens.domain.investigation import Intent
from buildlens.domain.multimodal import MAX_UPLOAD, Admission
from buildlens.domain.routing import RouteBinding
from buildlens.domain.tools import Contract
from buildlens.infrastructure.persistence.media import Media, blob, checked, put, revision
from buildlens.infrastructure.routing_runtime import routes

router = APIRouter(prefix="/api/v1/projects/{project}/media", tags=["private media"])


def access(request: Request, project: UUID) -> Media:
    authorize(request, project)
    return Media(request.app.state.session_factory, project, request.app.state.settings)


async def run(call: Callable[[], Any]) -> Any:
    try:
        return await asyncio.to_thread(call)
    except ToolError as error:
        raise _error(error) from None
    except (SQLAlchemyError, OSError, subprocess.SubprocessError):
        raise HTTPException(503, {"code": "MEDIA_UNAVAILABLE"}) from None
    except (ValueError, TypeError, KeyError, IndexError):
        raise HTTPException(422, {"code": "INVALID_MEDIA_EVIDENCE"}) from None


@router.post("/admit")
async def admit(request: Request, project: UUID) -> Any:
    db = access(request, project)
    raw = bytearray()
    try:
        async with asyncio.timeout(20):
            async for block in request.stream():
                if len(raw) + len(block) > MAX_UPLOAD * 4 // 3 + 4096:
                    raise HTTPException(413, {"code": "MEDIA_LIMIT"})
                raw.extend(block)
        obj = json.loads(raw)
        if not isinstance(obj, dict):
            raise ValueError()
        data = base64.b64decode(obj.pop("data"), validate=True)
        policy = Admission.model_validate(obj)
    except (ValueError, TimeoutError, KeyError, TypeError):
        raise HTTPException(422, {"code": "INVALID_MEDIA"}) from None
    return {"revision": await run(lambda: db.admit(policy, data))}


@router.get("")
async def listing(request: Request, project: UUID) -> Any:
    db = access(request, project)

    def read() -> Any:
        with db.sessions() as s:
            return [
                dict(id=r.id, state=r.state, created=r.created_at, **checked(r))
                for r in s.execute(
                    text("""SELECT id,state,created_at,payload,fingerprint FROM media_revisions
                    WHERE project_id=:p ORDER BY created_at DESC LIMIT 256"""),
                    dict(p=project),
                )
            ]

    return await run(read)


@router.get("/artifacts/{key}")
async def inspect(request: Request, project: UUID, key: UUID, page: int = 1) -> Any:
    db = access(request, project)

    def read() -> Any:
        with db.sessions() as s:
            info = revision(s, project, key)
            value = checked(
                s.execute(
                    text("""SELECT payload,fingerprint FROM media_extractions
                WHERE project_id=:p AND revision=:id"""),
                    dict(p=project, id=key),
                ).first()
            )
            if not 1 <= page <= len(value["pages"]):
                raise ToolError("PAGE_NOT_FOUND")
            return dict(
                info=info,
                total=len(value["pages"]),
                page=value["pages"][page - 1],
                regions=[r for r in value["regions"] if r["page"] == page],
                trace=[
                    checked(r)
                    for r in s.execute(
                        text("""SELECT payload,fingerprint FROM media_events
                    WHERE project_id=:p AND revision=:id
                    ORDER BY (payload->>'ordinal')::int,id LIMIT 32"""),
                        dict(p=project, id=key),
                    )
                ],
            )

    return await run(read)


@router.get("/artifacts/{key}/pages/{page}")
async def image(request: Request, project: UUID, key: UUID, page: int) -> Response:
    db = access(request, project)

    def read() -> bytes:
        if page < 1:
            raise ToolError("PAGE_NOT_FOUND")
        with db.sessions() as s:
            return blob(s, project, key, page)

    return Response(
        await run(read), media_type="image/png", headers={"X-Content-Type-Options": "nosniff"}
    )


@router.post("/reconcile")
async def reconcile(request: Request, project: UUID) -> Any:
    return await run(access(request, project).reconcile)


@router.post("/artifacts/{key}/process")
async def process(request: Request, project: UUID, key: UUID) -> Any:
    db = access(request, project)
    await run(lambda: db.process(key))
    return {"revision": key}


@router.post("/artifacts/{key}/index")
async def index(request: Request, project: UUID, key: UUID) -> Any:
    db = access(request, project)

    return await run(lambda: db.reindex(key))


class Association(Contract):
    snapshot: UUID
    locator: str = Field(min_length=1, max_length=1024)
    region: str = Field(pattern=r"^[0-9]+\.[0-9]+$")
    impact: str | None = Field(default=None, pattern="^[a-f0-9]{64}$")
    observation: UUID | None = None
    contradiction: bool = False


@router.post("/artifacts/{key}/relationships")
async def associate(request: Request, project: UUID, key: UUID) -> Any:
    db = access(request, project)
    payload = await _body(request, Association)
    return await run(lambda: db.associate(key, **payload.model_dump()))


class Ask(Contract):
    ask: MediaAsk
    snapshot: UUID | None = None
    native_claim: UUID | None = None


@router.post("/ask")
async def ask(request: Request, project: UUID) -> Any:
    db = access(request, project)
    payload = await _body(request, Ask)
    q = payload.ask

    def execute() -> Any:
        packed, lineage, png = db.search(q.search, snapshot=payload.snapshot)
        settings, model = db.settings, db.settings.media_vision_model
        key = q.search.revisions[0]
        routing = routes(request.app.state)
        chosen: list[StructuredGenerator] = []

        def legacy() -> StructuredGenerator:
            from buildlens.infrastructure.media_vision import OpenAIVision

            secret = settings.openai_api_key
            return OpenAIVision(
                secret.get_secret_value() if secret else None, model or "", MAX_OUTPUT_TOKENS
            )

        def route(need: RouteNeed) -> RouteBinding:
            """The approval is stateless, so the route is found by the caller's request ID."""
            assert routing is not None
            approved = routing.subject(project, "media_vision", q.request) if q.approval else None
            if q.approval and approved is None:
                raise RouteStaleError("DECISION_UNAVAILABLE")
            generator = routed_generator(
                routing,
                legacy,
                project,
                need=None if q.approval else need,
                route=approved,
                subject=q.request,
            )
            binding = route_of(generator)
            assert binding is not None
            chosen.append(generator)
            return binding

        def reserve(value: dict[str, Any]) -> None:
            with db.sessions.begin() as s:
                put(s, "media_interpretations", project, q.request, value, revision=key)

        def generate(prompt: str, image: bytes | None) -> Interpretation:
            from buildlens.infrastructure.media_vision import TIMEOUT_SECONDS, interpret, render

            sender = chosen[0] if chosen else legacy()
            binding = route_of(sender)
            canonical = render(
                sender.config.provider, binding.model if binding else model or "", prompt, image
            )
            # Media requests never enter the automatic capture, so this span is opened here. It
            # holds counts, timings and digests, never the prompt, the image or the answer.
            with separate_episode(
                getattr(request.app.state, "trace_writer", None),
                project,
                "media_vision.send",
                settings.trace_tariffs,
            ):
                return interpret(
                    sender,
                    q.request,
                    canonical,
                    binding.timeout_seconds if binding else TIMEOUT_SECONDS,
                )

        ready = settings.ask_enabled and (routing is not None or bool(settings.openai_api_key))

        result = answer(
            project,
            q,
            packed,
            lineage,
            png,
            model,
            generate if ready else None,
            reserve,
            route if routing is not None else None,
        )
        if q.operation == "generate" and not q.approval:
            return result
        if q.operation in {"remember", "investigate"} and not packed.items:
            raise ToolError("MEDIA_EVIDENCE_REQUIRED", "denied")
        if q.operation == "investigate":
            if not payload.snapshot:
                raise ToolError("SNAPSHOT_REQUIRED", "invalid")
            # Only a generic native task enters the unpaired Investigator transcript.
            native = _runtime(request).investigator.create(
                project,
                Intent(
                    question="Inspect implementation and report native source facts.",
                    snapshot_id=payload.snapshot,
                ),
                q.request,
            )
            result["investigation"] = str(native.id)
        with db.sessions.begin() as s:
            if q.operation == "remember":
                from buildlens.domain.knowledge import MemoryInput
                from buildlens.infrastructure.persistence.project_memory import Memory

                if not payload.native_claim or not payload.snapshot:
                    raise ToolError("REVALIDATED_CLAIM_REQUIRED", "denied")
                memory = Memory(s, project)
                claim = memory.reopen(payload.native_claim)
                if not any(
                    w["ref"]["kind"] == "media" and w["ref"]["id"] == str(key)
                    for w in claim["evidence"]
                ):
                    raise ToolError("MEDIA_CLAIM_BINDING_REQUIRED", "denied")
                result["memory"] = memory.create(
                    MemoryInput(
                        claim=payload.native_claim,
                        category="lesson",
                        text="Review the private supporting evidence locally.",
                        anchor="Private evidence",
                        snapshot=payload.snapshot,
                        share=False,
                    )
                )
            identifier = uuid4()
            result["receipt"] = str(identifier)
            put(s, "media_interpretations", project, identifier, result, revision=key)
        return result

    return await run(execute)


@router.get("/receipts/{key}")
async def receipt(request: Request, project: UUID, key: UUID) -> Any:
    db = access(request, project)

    def read() -> Any:
        with db.sessions() as s:
            return checked(
                s.execute(
                    text("""SELECT payload,fingerprint FROM media_interpretations
                WHERE project_id=:p AND id=:id"""),
                    dict(p=project, id=key),
                ).first()
            )

    return await run(read)


class ReferenceRequest(Contract):
    revision: UUID
    page: int = Field(ge=1, le=16)
    confirmation: str | None = None


@router.post("/references")
async def approve_reference(request: Request, project: UUID) -> Any:
    db = access(request, project)
    data = await _body(request, ReferenceRequest)

    def execute() -> Any:
        from buildlens.infrastructure.persistence.visual import approve

        with db.sessions.begin() as s:
            return approve(s, project, data.revision, data.page, data.confirmation)

    return await run(execute)


@router.post("/references/{key}/revoke")
async def revoke(request: Request, project: UUID, key: UUID) -> Any:
    db = access(request, project)

    def execute() -> Any:
        with db.sessions.begin() as s:
            if not s.scalar(
                text("""UPDATE visual_references SET revoked_at=now()
                WHERE project_id=:p AND id=:id AND revoked_at IS NULL RETURNING id"""),
                dict(p=project, id=key),
            ):
                raise ToolError("VISUAL_REFERENCE_NOT_FOUND")
            return dict(revoked=key)

    return await run(execute)


class Publish(Contract):
    coverage: Coverage
    plan: UUID | None = None
    parent: UUID | None = None


@router.post("/coverage")
async def attach(request: Request, project: UUID) -> Any:
    db = access(request, project)
    data = await _body(request, Publish)

    def execute() -> Any:
        from buildlens.infrastructure.persistence.visual import publish

        with db.sessions.begin() as s:
            return publish(s, project, data.coverage, data.plan, data.parent)

    return await run(execute)


@router.get("/coverage/{revision_id}")
async def coverage(request: Request, project: UUID, revision_id: UUID) -> Any:
    db = access(request, project)

    def read() -> Any:
        with db.sessions() as s:
            return checked(
                s.execute(
                    text("""SELECT payload,fingerprint FROM visual_coverage
                WHERE project_id=:p AND revision=:id"""),
                    dict(p=project, id=revision_id),
                ).one_or_none()
            )

    return await run(read)


@router.get("/observations")
async def observations(request: Request, project: UUID) -> Any:
    db = access(request, project)

    def read() -> Any:
        with db.sessions() as s:
            return [
                dict(id=row.id, run=row.run, created=row.created_at, **checked(row))
                for row in s.execute(
                    text("""SELECT id,run,created_at,payload,fingerprint FROM visual_observations
                    WHERE project_id=:p ORDER BY created_at DESC LIMIT 100"""),
                    dict(p=project),
                )
            ]

    return await run(read)


@router.get("/observations/{key}")
async def measurement(request: Request, project: UUID, key: UUID) -> Any:
    db = access(request, project)

    def read() -> Any:
        with db.sessions() as s:
            return checked(
                s.execute(
                    text("""SELECT payload,fingerprint FROM visual_measurements
                WHERE project_id=:p AND id=:id"""),
                    dict(p=project, id=key),
                ).first()
            )

    return await run(read)


@router.get("/observations/{key}/image")
async def screenshot(request: Request, project: UUID, key: UUID) -> Response:
    db = access(request, project)

    def read() -> bytes:
        from hashlib import sha256

        with db.sessions() as s:
            row = s.execute(
                text("""SELECT payload,fingerprint,capture FROM visual_observations
                WHERE project_id=:p AND id=:id"""),
                dict(p=project, id=key),
            ).first()
            info = checked(row)
            assert row
            data = bytes(row.capture)
            if sha256(data).hexdigest() != info["frame"]["digest"]:
                raise ToolError("VISUAL_CAPTURE_CHANGED", "integrity_failed")
            return data

    return Response(
        await run(read), media_type="image/png", headers={"X-Content-Type-Options": "nosniff"}
    )


class Debug(Contract):
    paths: tuple[str, ...] = Field(min_length=1, max_length=8)


@router.post("/observations/{key}/debug")
async def debug(request: Request, project: UUID, key: UUID) -> Any:
    from buildlens.api.build_routes import service, work_for
    from buildlens.application.visual_debug import hypotheses, producers

    db = access(request, project)
    payload = await _body(request, Debug)
    builds = service(request)

    def execute() -> Any:
        with db.sessions.begin() as s:
            args = dict(p=project, id=key)
            info = checked(
                s.execute(
                    text("""SELECT payload,fingerprint FROM visual_observations
                WHERE project_id=:p AND id=:id"""),
                    args,
                ).first()
            )
            measured = checked(
                s.execute(
                    text("""SELECT payload,fingerprint FROM visual_measurements
                WHERE project_id=:p AND id=:id"""),
                    args,
                ).first()
            )
            scope = info["scope"]
            run = UUID(scope["run"])
            state = builds.store.get(project, run)
            store = builds.checkpoints(run)
            work = work_for(request)
            baseline = store.index(state.grant.baseline, work)
            candidate = store.index(scope["checkpoint"], work)
            witnesses = []
            for path in payload.paths:
                if path not in candidate.files or candidate.files[path].size > 524288:
                    raise ToolError("VISUAL_SOURCE_NOT_ADMITTED", "denied")
                mapping = None
                if (
                    path + ".map" in candidate.files
                    and candidate.files[path + ".map"].size <= 524288
                ):
                    mapping = store.read(scope["checkpoint"], path + ".map", work).content
                witnesses.extend(
                    producers(
                        path,
                        store.read(scope["checkpoint"], path, work).content,
                        info["frame"]["pre"],
                        mapping,
                    )
                )
            report = hypotheses(
                scope["checkpoint"],
                measured,
                witnesses,
                [p for p in payload.paths if baseline.files.get(p) != candidate.files[p]],
            )
            report["disclosure"] = info["disclosure"]
            put(s, "visual_findings", project, uuid4(), report, observation=key)
            return report

    return await run(execute)


@router.get("/references")
async def references(request: Request, project: UUID) -> Any:
    db = access(request, project)

    def read() -> Any:
        with db.sessions() as s:
            return [
                dict(id=r.id, fingerprint=r.fingerprint, revoked=r.revoked_at, **checked(r))
                for r in s.execute(
                    text("""SELECT id,payload,fingerprint,revoked_at FROM visual_references
                    WHERE project_id=:p ORDER BY created_at DESC LIMIT 256"""),
                    dict(p=project),
                )
            ]

    return await run(read)


class Compile(Contract):
    snapshot: UUID
    job: dict[str, Any]
    plan: UUID | None = None
    parent: UUID | None = None
    strategy: str = "diagnostic"
    reference: UUID | None = None
    predicate: dict[str, Any] | None = None
    guards: tuple[dict[str, Any], ...] = Field(default=(), max_length=8)


@router.post("/compile")
async def compile_case(request: Request, project: UUID) -> Any:
    from buildlens.application.build_obligations import compile_obligations
    from buildlens.domain.runtime_exploration import ServiceJob
    from buildlens.domain.source import digest
    from buildlens.domain.visual import VisualPredicate
    from buildlens.infrastructure.build_native_verification import NativeCheck
    from buildlens.infrastructure.persistence.strategy_gate import load
    from buildlens.infrastructure.persistence.visual import reference

    db = access(request, project)
    data = await _body(request, Compile)

    def execute() -> Any:
        job = ServiceJob.model_validate(data.job)
        if not job.scenario.visual:
            raise ToolError("VISUAL_JOB_REQUIRED", "invalid")
        if not data.reference:
            if data.strategy != "diagnostic" or data.parent or data.plan or data.guards:
                raise ToolError("VISUAL_REFERENCE_REQUIRED", "invalid")
            return dict(
                coverage=Coverage(
                    snapshot=data.snapshot, strategy="diagnostic", diagnostic_job=job.fingerprint
                ),
                job=job,
            )
        if not data.plan or not data.parent or not data.predicate:
            raise ToolError("VISUAL_PLAN_REQUIRED", "invalid")
        with db.sessions.begin() as s:
            ref = reference(s, project, data.reference)
            prior, _ = load(s, project, data.plan, data.parent)
            if prior.intent.snapshot_id != data.snapshot:
                raise ToolError("VISUAL_SOURCE_CHANGED", "conflict")
            obligations = {o.id: o for o in compile_obligations(prior, data.strategy)}
            guards = [NativeCheck.model_validate(g) for g in data.guards]
            compiled = tuple(g.compile(obligations[g.obligation]) for g in guards)
            predicate = VisualPredicate.model_validate(
                {
                    **data.predicate,
                    "reference": data.reference,
                    "reference_digest": digest(ref),
                    "scenario": job.fingerprint,
                    "capture": job.scenario.visual,
                    "guards": tuple(g.fingerprint for g in compiled),
                }
            )
            check = NativeCheck(
                id=predicate.identity,
                obligation=predicate.identity,
                kind="visual",
                job=job,
                visual=predicate,
            )
            manifest = Coverage(
                snapshot=data.snapshot, strategy=data.strategy, predicates=(predicate,)
            )
            from buildlens.application.visual_coverage import enforce

            attachment = manifest.attachment()
            enforce(attachment, (*compiled, check.compile(attachment.compile()[0])))
            return dict(
                coverage=manifest, plan=data.plan, parent=data.parent, check=check, guards=guards
            )

    return await run(execute)


class Compare(Contract):
    other: UUID


@router.post("/observations/{key}/compare")
async def compare(request: Request, project: UUID, key: UUID) -> Any:
    from buildlens.application.visual_comparison import compare_observations

    db = access(request, project)
    payload = await _body(request, Compare)

    def execute() -> Any:
        with db.sessions.begin() as s:
            observations = []
            measurements = []
            images = []
            for item in (key, payload.other):
                args = dict(p=project, id=item)
                row = s.execute(
                    text("""SELECT payload,fingerprint,capture FROM visual_observations
                    WHERE project_id=:p AND id=:id"""),
                    args,
                ).one_or_none()
                observations.append(checked(row))
                assert row
                images.append(bytes(row.capture))
                measurements.append(
                    checked(
                        s.execute(
                            text("""SELECT payload,fingerprint
                    FROM visual_measurements WHERE project_id=:p AND observation=:id"""),
                            args,
                        ).one_or_none()
                    )
                )
            result = compare_observations(
                observations[0],
                observations[1],
                measurements[0],
                measurements[1],
                images[0],
                images[1],
            )
            result.update(before=str(key), after=str(payload.other))
            put(s, "visual_findings", project, uuid4(), result, observation=key)
            return result

    return await run(execute)


class SearchTool(Contract):
    snapshot: UUID
    search: Search


@router.post("/tools/media_search")
async def tool(request: Request, project: UUID) -> Any:
    from buildlens.infrastructure.persistence.media import search_tool

    db = access(request, project)
    data = await _body(request, SearchTool)
    return await run(lambda: search_tool(db, data.snapshot, data.search))
