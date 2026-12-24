"""Stage 34 model routing: catalog, policy, decisions, replay and shadow comparison.

Reads and ``explain`` send nothing and work while routing is off. Every change needs the terminal
operator. No answer claims a model is good: qualification is reported next to each route.
"""

import asyncio
from collections.abc import Callable
from typing import Any, Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import Field, ValidationError
from sqlalchemy.exc import SQLAlchemyError

from buildlens.api.external_auth import Gate, terminal
from buildlens.api.planning_routes import _body, _error
from buildlens.application.tools import ToolError
from buildlens.domain.routing import CatalogDraft, Contract, PolicyDraft, TaskClass
from buildlens.infrastructure.routing_desk import Explain, RoutingDesk

router = APIRouter(prefix="/api/v1", tags=["model-routing"])
ROUTING = Gate(
    lambda request: bool(request.app.state.settings.model_routing_enabled), "ROUTING_DISABLED"
)
_INSTALLATION = UUID(int=0)
"""Installation-wide changes belong to no project, so no paired browser session covers them."""


class CatalogImport(Contract):
    catalog: CatalogDraft
    expected_revision: int = Field(ge=0)


class PolicyChange(Contract):
    policy: PolicyDraft
    mode: Literal["active", "shadow"]
    expected_revision: int = Field(ge=0)


class Attest(Contract):
    weights_digest: str = Field(pattern=r"^(sha256:)?[0-9a-f]{12,64}$")
    cloud_features_disabled: Literal[True]


class Evidence(Contract):
    experiment: UUID


class Replay(Contract):
    policy: PolicyDraft | None = None


async def _call(request: Request, action: Callable[[RoutingDesk], Any]) -> Any:
    try:
        return await asyncio.to_thread(lambda: action(RoutingDesk(request.app.state)))
    except ToolError as error:
        raise _error(error) from None
    except ValidationError:
        raise HTTPException(422, {"code": "INVALID_ROUTING_REQUEST"}) from None
    except SQLAlchemyError:
        raise HTTPException(503, {"code": "ROUTING_DATABASE_UNAVAILABLE"}) from None


@router.get("/models/catalog")
async def catalog(request: Request) -> Any:
    return await _call(request, lambda desk: desk.models())


@router.post("/models/catalog")
async def import_catalog(request: Request) -> Any:
    actor = terminal(request, _INSTALLATION, gate=ROUTING)
    body = await _body(request, CatalogImport)
    return await _call(
        request,
        lambda desk: desk.import_catalog(body.catalog, actor.channel, body.expected_revision),
    )


@router.post("/models/attestations/{attestation}/revoke")
async def revoke(request: Request, attestation: UUID) -> Any:
    terminal(request, _INSTALLATION, gate=ROUTING)

    def action(desk: RoutingDesk) -> Any:
        desk.store.revoke(attestation)
        return desk.models()

    return await _call(request, action)


@router.post("/models/{key:path}/attest")
async def attest(request: Request, key: str) -> Any:
    """Record the operator's statement. BuildLens does not verify that inference is local."""
    actor = terminal(request, _INSTALLATION, gate=ROUTING)
    body = await _body(request, Attest)
    return await _call(
        request,
        lambda desk: desk.store.attest(key, body.weights_digest, actor.channel).model_dump(
            mode="json"
        ),
    )


@router.post("/models/{key:path}/probe")
async def probe(request: Request, key: str) -> Any:
    """Ask one registered loopback server what it serves. No project content is sent."""
    terminal(request, _INSTALLATION, gate=ROUTING)
    try:
        return await RoutingDesk(request.app.state).probe(key)
    except ToolError as error:
        raise _error(error) from None
    except SQLAlchemyError:
        raise HTTPException(503, {"code": "ROUTING_DATABASE_UNAVAILABLE"}) from None


@router.get("/projects/{project}/routing/policy")
async def policy(request: Request, project: UUID) -> Any:
    return await _call(request, lambda desk: desk.policy(project))


@router.post("/projects/{project}/routing/policy")
async def set_policy(request: Request, project: UUID) -> Any:
    terminal(request, project, gate=ROUTING)
    body = await _body(request, PolicyChange)
    return await _call(
        request,
        lambda desk: desk.set_policy(project, body.policy, body.mode, body.expected_revision),
    )


@router.post("/projects/{project}/routing/shadow/stop")
async def stop_shadow(request: Request, project: UUID) -> Any:
    terminal(request, project, gate=ROUTING)
    return await _call(request, lambda desk: desk.stop_shadow(project))


@router.get("/projects/{project}/routing/shadow")
async def shadow(request: Request, project: UUID) -> Any:
    return await _call(request, lambda desk: desk.shadow(project))


@router.post("/projects/{project}/routing/explain")
async def explain(request: Request, project: UUID) -> Any:
    body = await _body(request, Explain)
    return await _call(request, lambda desk: desk.explain(project, body))


@router.post("/projects/{project}/routing/replay")
async def replay(request: Request, project: UUID) -> Any:
    body = await _body(request, Replay)
    return await _call(request, lambda desk: desk.replay(project, body.policy))


@router.get("/projects/{project}/routing/decisions")
async def decisions(
    request: Request,
    project: UUID,
    task: TaskClass | None = None,
    shadow: bool | None = None,
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
) -> Any:
    return await _call(request, lambda desk: desk.decisions(project, task, shadow, limit, offset))


@router.get("/projects/{project}/routing/decisions/{decision}")
async def decision(request: Request, project: UUID, decision: UUID) -> Any:
    return await _call(request, lambda desk: desk.decision(project, decision))


@router.get("/projects/{project}/routing/evidence")
async def evidence(request: Request, project: UUID) -> Any:
    return await _call(request, lambda desk: desk.evidence_view(project))


@router.post("/projects/{project}/routing/evidence")
async def import_evidence(request: Request, project: UUID) -> Any:
    terminal(request, project, gate=ROUTING)
    body = await _body(request, Evidence)
    return await _call(request, lambda desk: desk.import_evidence(project, body.experiment))
