"""Operator operations on model routing, shared by the API and the CLI. Only ``probe`` opens a
connection, to a registered loopback server. Nothing here sends project content."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from pydantic import Field

from buildlens.application.routing import RouteNeed, StoredDecision, quality_note
from buildlens.application.routing_replay import evidence_of, replay, shadow_comparison
from buildlens.application.tools import ToolError
from buildlens.core.config import Settings
from buildlens.domain.ask import GenerationPolicy
from buildlens.domain.investigation import profile
from buildlens.domain.routing import (
    Capabilities,
    CatalogDraft,
    CatalogRevision,
    Contract,
    DatedPrice,
    DisclosureClass,
    ModelSpec,
    PolicyDraft,
    PolicyState,
    RouteDecision,
    RoutingPolicy,
    Server,
    TaskClass,
    TaskRule,
)
from buildlens.infrastructure.routing_runtime import route_evaluator, routing_store

ROUTED_TASKS: tuple[TaskClass, ...] = (
    "ask",
    "semantic_claims",
    "flow_explanation",
    "planning",
    "teaching",
    "media_vision",
    "build_edit",
    "investigation",
)
"""Call sites that consult routing. Rules for other tasks are stored but have no effect yet."""
REPLAY_LIMIT = 500


class Explain(Contract):
    task: TaskClass
    input_tokens_upper: int = Field(ge=0, le=100_000_000)
    max_output_tokens: int = Field(ge=1, le=10_000_000)
    needs: Capabilities = ("json_schema",)
    disclosure: DisclosureClass = "approval_required"
    policy: PolicyDraft | None = None
    """A proposed policy. Omit it to use the active one."""


class RoutingDesk:
    def __init__(self, state: Any) -> None:
        self.state, self.settings = state, state.settings
        self.store, self.routes = routing_store(state), route_evaluator(state)

    # ------------------------------------------------------------- catalog

    def models(self) -> dict[str, Any]:
        catalog = self.store.catalog()
        result: dict[str, Any] = dict(
            routing_enabled=self.settings.model_routing_enabled,
            routed_tasks=list(ROUTED_TASKS),
            revision=catalog.revision if catalog else 0,
            digest=catalog.digest if catalog else None,
            ask=catalog.ask.model_dump(mode="json") if catalog and catalog.ask else None,
            models=[],
            note="Prices and context windows are operator records, not checked by BuildLens.",
        )
        if catalog is None:
            return result
        attested = {item.model_key: item for item in self.store.attestations(catalog.digest)}
        today = datetime.now(UTC)
        for spec in catalog.models:
            found = attested.get(spec.key)
            held = found is not None and found.holds(spec, catalog.digest)
            result["models"].append(
                spec.model_dump(mode="json")
                | dict(
                    priced_today=any(item.covers(today.date(), 0) for item in spec.prices),
                    locality_label="operator-attested local"
                    if held
                    else "loopback, not attested"
                    if spec.provider == "local"
                    else "cloud",
                    attestation=found.model_dump(mode="json") if found and held else None,
                )
            )
        return result

    def import_catalog(self, draft: CatalogDraft, author: str, expected: int) -> dict[str, Any]:
        self.store.add_catalog(draft, author, expected)
        return self.models()

    def spec(self, key: str) -> ModelSpec:
        catalog = self.store.catalog()
        spec = catalog.spec(key) if catalog else None
        if spec is None:
            raise ToolError("MODEL_NOT_FOUND")
        return spec

    async def probe(self, key: str) -> dict[str, Any]:
        import asyncio

        from buildlens.infrastructure.generation.local_probe import probe

        return await probe(await asyncio.to_thread(self.spec, key))

    # ------------------------------------------------------------- policy

    def policy(self, project: UUID) -> dict[str, Any]:
        revision = self.store.policy_revision(project)
        catalog = self.store.catalog()
        active, shadow = self.store.policy(project), self.store.policy(project, "shadow")
        return dict(
            routing_enabled=self.settings.model_routing_enabled,
            revision=revision,
            routed_tasks=list(ROUTED_TASKS),
            catalog_digest=catalog.digest if catalog else None,
            active=_policy(active, catalog),
            shadow=_policy(shadow, catalog),
            note=quality_note(self.store.evidence(project)),
        )

    def set_policy(
        self, project: UUID, draft: PolicyDraft, state: PolicyState, expected: int
    ) -> dict[str, Any]:
        self.store.add_policy(project, draft, state, expected)
        return self.policy(project)

    def stop_shadow(self, project: UUID) -> dict[str, Any]:
        self.store.stop_shadow(project)
        return self.policy(project)

    # ------------------------------------------------------------- decisions

    def _proposed(
        self, draft: PolicyDraft | None, catalog: CatalogRevision
    ) -> RoutingPolicy | None:
        if draft is None:
            return None
        return RoutingPolicy(revision=1, catalog_digest=catalog.digest, rules=draft.rules)

    def explain(self, project: UUID, request: Explain) -> dict[str, Any]:
        """Decide without sending or retaining anything. Quality evidence is matched to the
        contract of the newest retained decision for the task, when there is one."""
        catalog = self.routes.catalog()
        earlier = self.store.decisions(project, task=request.task, shadow=False, limit=1)
        need = RouteNeed(
            request.task,
            earlier[0].decision.request.contract_digest if earlier else "0" * 64,
            request.input_tokens_upper,
            request.max_output_tokens,
            request.needs,
            request.disclosure,
        )
        decision = self.routes.evaluate(
            None if request.task == "ask" else project,
            need,
            policy=self._proposed(request.policy, catalog),
            catalog=catalog,
        )
        return decision_view(decision) | dict(retained=False, sent=False)

    def decisions(
        self, project: UUID, task: str | None, shadow: bool | None, limit: int, offset: int
    ) -> dict[str, Any]:
        rows = self.store.decisions(project, task=task, shadow=shadow, limit=limit, offset=offset)
        return dict(
            items=[stored_view(row, brief=True) for row in rows], limit=limit, offset=offset
        )

    def decision(self, project: UUID, key: UUID) -> dict[str, Any]:
        found = self.store.decision(project, key)
        if found is None:
            raise ToolError("ROUTE_DECISION_NOT_FOUND")
        return stored_view(found)

    def replay(self, project: UUID, draft: PolicyDraft | None) -> dict[str, Any]:
        """Re-decide the newest retained requests now, under ``draft`` or the active policy."""
        catalog = self.routes.catalog()
        policy = self._proposed(draft, catalog)

        def redecide(before: RouteDecision) -> RouteDecision:
            request = before.request
            need = RouteNeed(
                request.task,
                request.contract_digest,
                request.input_tokens_upper,
                request.max_output_tokens,
                request.needs,
                request.disclosure,
            )
            return self.routes.evaluate(project, need, policy=policy, catalog=catalog)

        rows = self.store.decisions(project, shadow=False, limit=REPLAY_LIMIT)
        return replay(rows, redecide) | dict(
            limit=REPLAY_LIMIT, truncated=len(rows) == REPLAY_LIMIT
        )

    def shadow(self, project: UUID) -> dict[str, Any]:
        shadows = self.store.decisions(project, shadow=True, limit=REPLAY_LIMIT)
        base = self.store.decisions_by_id(
            project, [item.shadow_of for item in shadows if item.shadow_of]
        )
        return shadow_comparison(base, shadows) | dict(
            limit=REPLAY_LIMIT, truncated=len(shadows) == REPLAY_LIMIT
        )

    # ------------------------------------------------------------- quality evidence

    def import_evidence(self, project: UUID, experiment: UUID) -> dict[str, Any]:
        """Read one finished Stage 31 experiment. The model comes from the registered arms, never
        from the caller. No experiment design varies the generation model yet."""
        from buildlens.infrastructure.evaluation.platform import Platform
        from buildlens.infrastructure.persistence import observability_schema as db

        with self.state.session_factory() as session:
            platform = Platform(session, project)
            row = platform.get(db.EXPERIMENTS, experiment)
            registration = row.payload["contract"]["registration"]
            split = platform.get(db.DATASETS, row.dataset).payload["split"]
            value = evidence_of(
                experiment,
                registration,
                split,
                platform.analysis(experiment, None),
                datetime.now(UTC),
            )
        return self.evidence_view(project, [self.store.add_evidence(project, value)])

    def evidence_view(self, project: UUID, rows: Sequence[Any] | None = None) -> dict[str, Any]:
        found = list(rows) if rows is not None else self.store.evidence(project)
        return dict(
            items=[item.model_dump(mode="json") | dict(passes=item.passes) for item in found],
            note=quality_note(found),
        )


def _policy(policy: RoutingPolicy | None, catalog: CatalogRevision | None) -> Any:
    if policy is None:
        return None
    return policy.model_dump(mode="json") | dict(
        digest=policy.digest,
        catalog_changed=catalog is None or policy.catalog_digest != catalog.digest,
        inactive_tasks=[rule.task for rule in policy.rules if rule.task not in ROUTED_TASKS],
    )


def decision_view(decision: RouteDecision) -> dict[str, Any]:
    qualified = any(item.qualification == "qualified" for item in decision.candidates)
    view: dict[str, Any] = decision.model_dump(mode="json")
    return view | dict(digest=decision.digest, note=quality_note(qualified))


def stored_view(item: StoredDecision, *, brief: bool = False) -> dict[str, Any]:
    decision = item.decision
    head = dict(
        id=str(item.id),
        created_at=item.created_at.isoformat() if item.created_at else None,
        shadow_of=str(item.shadow_of) if item.shadow_of else None,
        usage=[usage.model_dump(mode="json") for usage in item.usage],
    )
    if not brief:
        return head | decision_view(decision)
    chosen = decision.candidate(decision.selected)
    return head | dict(
        task=decision.request.task,
        selected=decision.selected,
        reason=decision.reason,
        qualification=chosen.qualification if chosen else None,
        ceiling_usd=str(chosen.ceiling_usd) if chosen and chosen.ceiling_usd is not None else None,
    )


# ------------------------------------------------------------------ settings import


def from_settings(
    settings: Settings,
    contexts: Mapping[str, int],
    prices: Mapping[str, Sequence[DatedPrice]],
    server: Server = "other",
) -> tuple[CatalogDraft, PolicyDraft]:
    """The configured models as a catalog plus a policy that pins them, so routing keeps the
    same models. It can still refuse a request that may not fit a declared window. No price is
    invented, and a context window unknown to this repository must be supplied."""
    from buildlens.infrastructure.generation.semantic_gemini import DEFAULT_MODEL as GEMINI
    from buildlens.infrastructure.generation.semantic_openai import DEFAULT_MODEL as OPENAI

    builtin = {"openai": OPENAI, "gemini": GEMINI, "local": "local"}
    known = {
        f"{name}/{policy.model_id}": policy.context_limit
        for name in ("openai", "gemini")
        for policy in (GenerationPolicy.for_provider(name),)
    }
    text = settings.semantic_model or builtin[settings.semantic_provider]
    ask = GenerationPolicy.for_provider(settings.generation_provider)
    wanted: dict[str, tuple[str, str, set[str]]] = {}

    def want(provider: str, model: str, *capabilities: str) -> str:
        key = f"{provider}/{model}"
        wanted.setdefault(key, (provider, model, set()))[2].update(capabilities)
        return key

    ask_key = want(settings.generation_provider, ask.model_id, "json_schema", "token_count")
    text_key = want(settings.semantic_provider, text, "json_schema")
    pins: dict[TaskClass, str] = {
        "semantic_claims": text_key,
        "flow_explanation": text_key,
        "planning": text_key,
        "teaching": text_key,
        "investigation": text_key,
        "build_edit": text_key,
    }
    if settings.media_vision_model:
        pins["media_vision"] = want("openai", settings.media_vision_model, "image_input")
    unknown = sorted((set(contexts) | set(prices)) - set(wanted))
    if unknown:
        raise ValueError("Not a configured model: " + ", ".join(unknown))
    models = []
    for key, (provider, model, capabilities) in wanted.items():
        local = provider == "local"
        context = contexts.get(key) or (
            settings.semantic_context_tokens if local else known.get(key)
        )
        if context is None:
            raise ValueError(f"Supply the context window: --context {key}=TOKENS")
        models.append(
            ModelSpec.model_validate(
                dict(
                    key=key,
                    provider=provider,
                    model=model,
                    capabilities=tuple(sorted(capabilities)),
                    context_tokens=context,
                    # The most BuildLens is configured to ask for, not the model's own maximum.
                    max_output_tokens=max(
                        settings.semantic_max_output_tokens,
                        settings.plan_max_output_tokens,
                        settings.build_max_output_tokens,
                        profile("local").output_tokens,
                        ask.max_output_tokens,
                    ),
                    locality="loopback_unattested" if local else "cloud",
                    base_url=settings.semantic_base_url if local else None,
                    server=server if local else None,
                    prices=tuple(prices.get(key, ())),
                    timeout_seconds=max(
                        settings.semantic_request_timeout_seconds,
                        settings.plan_timeout_seconds,
                        ask.generation_timeout_seconds,
                    ),
                    enabled=True,
                )
            )
        )

    def pin(task: TaskClass, key: str) -> TaskRule:
        return TaskRule(task=task, allowed=(key,), pinned=key, allow_unqualified=True)

    return (
        CatalogDraft(models=tuple(models), ask=pin("ask", ask_key)),
        PolicyDraft(rules=tuple(pin(task, key) for task, key in pins.items())),
    )


def read_prices(data: bytes) -> dict[str, tuple[DatedPrice, ...]]:
    """``{"provider/model": [dated price, ...]}`` as written by the operator."""
    raw = json.loads(data)
    if not isinstance(raw, dict):
        raise ValueError("Prices must be an object keyed by model")
    return {key: tuple(DatedPrice.model_validate(row) for row in rows) for key, rows in raw.items()}
