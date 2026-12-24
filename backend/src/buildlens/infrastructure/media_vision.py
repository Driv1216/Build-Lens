"""Send a single, previously authorized image request through the native outbound gate.

The senders are the ordinary semantic adapters; only the canonical request differs. There is no
retry: after a possible send the outcome is reported as unknown, never as "not sent"."""

import asyncio
import base64
from typing import Any
from uuid import UUID, uuid4

from buildlens.application.multimodal import MAX_OUTPUT_TOKENS, Interpretation
from buildlens.application.outbound_gate import (
    CanonicalOutbound,
    OutboundGate,
    ProviderCallError,
    ProviderResult,
    SensitiveOutboundError,
    StructuredGenerator,
)
from buildlens.application.routing import ContextAdmissionError, MeasuredResult
from buildlens.application.tools import ToolError
from buildlens.domain.semantic_generation import ProviderConfig
from buildlens.infrastructure.generation.semantic_common import package_version
from buildlens.infrastructure.generation.semantic_local import LoopbackGenerator
from buildlens.infrastructure.generation.semantic_openai import OpenAISemanticGenerator

ADAPTER_VERSION = "media-vision.v1"
TIMEOUT_SECONDS = 30.0


def _data_url(image: bytes) -> str:
    return "data:image/png;base64," + base64.b64encode(image).decode()


def render(provider: str, model: str, prompt: str, image: bytes | None) -> CanonicalOutbound:
    if provider == "local":
        content: list[dict[str, Any]] = [dict(type="text", text=prompt)]
        if image:
            content.append(dict(type="image_url", image_url=dict(url=_data_url(image))))
        return CanonicalOutbound(
            "local",
            model,
            dict(messages=[dict(role="user", content=content)]),
            dict(max_tokens=MAX_OUTPUT_TOKENS, stream=False, temperature=0),
        )
    parts = [dict(type="input_text", text=prompt)]
    if image:
        parts.append(dict(type="input_image", image_url=_data_url(image)))
    return CanonicalOutbound(
        "openai",
        model,
        dict(input=[dict(role="user", content=parts)]),
        dict(max_output_tokens=MAX_OUTPUT_TOKENS, store=False),
    )


class OpenAIVision(OpenAISemanticGenerator):
    @property
    def config(self) -> ProviderConfig:
        return ProviderConfig(
            "openai",
            self._model,
            {"max_output_tokens": self._max_output_tokens, "store": False, "images": True},
            ADAPTER_VERSION,
            {"openai": package_version("openai")},
        )


class LoopbackVision(LoopbackGenerator):
    @property
    def config(self) -> ProviderConfig:
        return ProviderConfig(
            "local",
            self._model,
            {"max_output_tokens": self._max_output_tokens, "temperature": 0, "images": True},
            ADAPTER_VERSION,
            {"httpx": package_version("httpx")},
            self._base_url,
        )


def interpret(
    sender: StructuredGenerator, request: UUID, canonical: CanonicalOutbound, timeout_seconds: float
) -> Interpretation:
    """Send once, from a worker thread. Codes separate what was certainly not sent."""
    gate = OutboundGate(request, uuid4())
    ticket = gate.mint(request, canonical.digest)

    async def run() -> ProviderResult:
        try:
            return await gate.send(sender, canonical, ticket, timeout_seconds)
        finally:
            await sender.close()

    try:
        result = asyncio.run(run())
    except SensitiveOutboundError:
        raise ToolError("MEDIA_SENSITIVE_CONTENT", "denied") from None
    except ContextAdmissionError:
        raise ToolError("CONTEXT_TOO_SMALL", "denied") from None
    except ProviderCallError as error:
        code = {
            "rate_limited": "MEDIA_PROVIDER_RATE_LIMITED",
            "configuration_invalid": "MEDIA_PROVIDER_CONFIGURATION_INVALID",
            "context_rejected": "MEDIA_PROVIDER_CONTEXT_REJECTED",
        }.get(error.code, "MEDIA_DELIVERY_UNKNOWN")
        raise ToolError(code, "failed") from None
    extra = result if isinstance(result, MeasuredResult) else None
    return Interpretation(
        result.raw_text,
        dict(
            state=result.state,
            returned_model=result.returned_model,
            input_tokens=result.input_tokens,
            output_tokens=result.output_tokens,
            cached_tokens=extra.cached_tokens if extra else None,
            reasoning_tokens=extra.reasoning_tokens if extra else None,
            finish_reason=extra.finish_reason if extra else None,
            diagnostics=list(extra.diagnostics) if extra else [],
        ),
    )
