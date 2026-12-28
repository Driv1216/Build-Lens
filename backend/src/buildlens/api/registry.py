"""The ordered list of HTTP routers. Add one line here to publish a new router."""

from importlib import import_module

from fastapi import APIRouter

# (module under buildlens.api, router attribute). Order is part of the OpenAPI document.
ROUTERS: tuple[tuple[str, str], ...] = (
    ("media_routes", "router"),
    ("observability_routes", "router"),
    ("routes", "router"),
    ("snapshot_routes", "router"),
    ("job_routes", "router"),
    ("job_routes", "runtime_router"),
    ("structural_routes", "router"),
    ("processing_routes", "router"),
    ("semantic_routes", "router"),
    ("architecture_routes", "router"),
    ("architecture_rule_routes", "router"),
    ("flow_routes", "router"),
    ("flow_reference_routes", "router"),
    ("impact_routes", "router"),
    ("investigation_routes", "router"),
    ("knowledge_routes", "router"),
    ("planning_routes", "plans"),
    ("planning_routes", "tools"),
    ("build_routes", "router"),
    ("build_completion_routes", "router"),
    ("verification_batch_routes", "router"),
    ("build_sessions", "router"),
    ("external_routes", "router"),
    ("external_routes", "callbacks"),
    ("skills_routes", "router"),
    ("reviews_routes", "router"),
    ("runtime_routes", "router"),
    ("semantic_generation_routes", "router"),
    ("semantic_generation_routes", "runtime_router"),
    ("retrieval_routes", "router"),
    ("context_routes", "router"),
    ("context_routes", "runtime_router"),
    ("ask_routes", "router"),
    ("ask_routes", "runtime_router"),
    ("chat_routes", "router"),
    ("routing_routes", "router"),
    ("lab_routes", "router"),
    ("lab_routes", "runtime_router"),
)


def routers() -> tuple[APIRouter, ...]:
    found = []
    for module, name in ROUTERS:
        router = getattr(import_module(f"buildlens.api.{module}"), name)
        if not isinstance(router, APIRouter):
            raise TypeError(f"{module}.{name} is not an APIRouter")
        found.append(router)
    return tuple(found)
