"""Stage 34 composition: adapters for catalogued models, project routes and the Ask route."""

from __future__ import annotations

import logging
from dataclasses import asdict, dataclass
from threading import Lock
from typing import Any

from buildlens.application.grounded_prompt import PROMPT_VERSION
from buildlens.application.routing import RoutableAdapter, RouteNeed, Routes
from buildlens.application.tools import ToolError
from buildlens.core.config import Settings
from buildlens.domain.ask import GenerationPolicy
from buildlens.domain.routing import (
    ModelSpec,
    RouteBinding,
    TaskClass,
    contract_digest,
)
from buildlens.domain.semantic_generation import ProviderConfig
from buildlens.infrastructure.persistence.routing import SqlAlchemyRouting

_log = logging.getLogger(__name__)
_ask_lock = Lock()


class AskAdapter:
    """The Ask providers each serve one built-in model, so any other model is unconfigured."""

    def __init__(self, provider: Any, spec: ModelSpec) -> None:
        self.provider, self._spec = provider, spec
        self.policy = GenerationPolicy.for_provider(spec.provider)

    @property
    def config(self) -> ProviderConfig:
        contract = self.provider.contract
        return ProviderConfig(
            self._spec.provider,
            self._spec.model,
            asdict(self.policy),
            contract.adapter_version,
            {"sdk": contract.sdk_version},
        )

    def status(self) -> dict[str, object]:
        local = self.provider.status()
        return {
            "configured": self._spec.model == self.policy.model_id
            and bool(local["dependency_installed"])
            and bool(local["key_present"])
        }

    async def close(self) -> None:
        await self.provider.close()


class Unsupported:
    """A provider without an adapter for this task. It is never selected and cannot send."""

    def __init__(self, spec: ModelSpec) -> None:
        self._spec = spec

    @property
    def config(self) -> ProviderConfig:
        return ProviderConfig(
            self._spec.provider, self._spec.model, {}, "unsupported", {}, self._spec.base_url
        )

    def status(self) -> dict[str, object]:
        return {"configured": False}

    async def close(self) -> None:
        return None


def _key(settings: Settings, provider: str) -> str | None:
    secret = settings.gemini_api_key if provider == "gemini" else settings.openai_api_key
    return secret.get_secret_value() if secret else None


def ask_provider(settings: Settings, provider: str) -> Any:
    if provider == "gemini":
        from buildlens.infrastructure.generation.gemini import GeminiProvider

        return GeminiProvider(_key(settings, provider))
    from buildlens.infrastructure.generation.openai import OpenAIProvider

    return OpenAIProvider(_key(settings, provider))


def adapter_for(
    settings: Settings, task: TaskClass, spec: ModelSpec, max_output_tokens: int, inline: bool
) -> RoutableAdapter:
    """Construct (never contact) the adapter of one catalogued model."""
    from buildlens.infrastructure.generation.semantic_gemini import GeminiSemanticGenerator
    from buildlens.infrastructure.generation.semantic_local import LocalLimits, LoopbackGenerator
    from buildlens.infrastructure.generation.semantic_openai import OpenAISemanticGenerator
    from buildlens.infrastructure.media_vision import LoopbackVision, OpenAIVision

    if spec.provider == "local":
        if task == "ask":
            return Unsupported(spec)
        local = LoopbackVision if task == "media_vision" else LoopbackGenerator
        return local(
            spec.base_url,
            spec.model,
            max_output_tokens,
            limits=LocalLimits(spec.context_tokens),
        )
    if task == "ask":
        return AskAdapter(ask_provider(settings, spec.provider), spec)
    key = _key(settings, spec.provider)
    if spec.provider == "openai":
        cloud = OpenAIVision if task == "media_vision" else OpenAISemanticGenerator
        return cloud(key, spec.model, max_output_tokens)
    if task == "media_vision":
        return Unsupported(spec)
    return GeminiSemanticGenerator(key, spec.model, max_output_tokens, inline_schema=inline)


def routing_store(state: Any) -> SqlAlchemyRouting:
    return SqlAlchemyRouting(state.session_factory)


def route_evaluator(state: Any) -> Routes:
    """Routes for read-only explanation and replay, available while routing is off."""
    settings = state.settings
    return Routes(
        routing_store(state),
        lambda task, spec, tokens, inline: adapter_for(settings, task, spec, tokens, inline),
    )


def routes(state: Any) -> Routes | None:
    return route_evaluator(state) if state.settings.model_routing_enabled else None


@dataclass(frozen=True, slots=True)
class AskRoute:
    """The installation's Ask choice for this process, or why there is none."""

    provider: str | None
    status: dict[str, object]
    binding: RouteBinding | None = None


def ask_need(policy: GenerationPolicy) -> RouteNeed:
    """Ask counts every prompt exactly before sending, so its own input limit is the bound."""
    return RouteNeed(
        "ask",
        contract_digest("ask", PROMPT_VERSION, {}),
        policy.input_limit,
        policy.max_output_tokens,
        ("json_schema", "token_count"),
    )


def ask_route(state: Any) -> AskRoute | None:
    """Chosen once per process and retained. A catalog change needs a restart. A refusal turns
    Ask off; it never selects the provider from the settings instead."""
    found = routes(state)
    if found is None:
        return None
    with _ask_lock:
        cached: AskRoute | None = getattr(state, "ask_route_instance", None)
        if cached is not None:
            return cached
        try:
            chosen = found.preview(None, ask_need(GenerationPolicy()))
        except ToolError as error:
            if error.code == "MODEL_CATALOG_REQUIRED":
                return AskRoute(None, {"selected": None, "reason": error.code})
            route = AskRoute(None, {"selected": None, "reason": error.code})
        else:
            route = AskRoute(
                chosen.route.provider,
                {**chosen.route.model_dump(mode="json"), "label": chosen.route.label},
                chosen.route,
            )
        state.ask_route_instance = route
        return route
