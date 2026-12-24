"""Loopback endpoint adapter (OpenAI-compatible chat completions on 127.0.0.1 or ::1 only).

It is labelled "loopback endpoint": BuildLens cannot prove that a model behind it is local.
No redirects, no proxy environment, no retries, no health or ``/models`` probe, and a capped
streamed response. Construction and rendering make no request.

It serves Ollama, LM Studio, llama.cpp and MLX servers. Ollama can drop the start of an over-long
prompt and still answer, and MLX ignores the requested schema. So when a context window is
declared (``LocalLimits``), a request that may not fit is refused before it is sent, and a reply
is ``incomplete`` when its prompt count suggests truncation, its model is another one, or its
JSON does not satisfy the schema. The truncation check is a heuristic and can be wrong either way.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Literal
from urllib.parse import urlsplit

import httpx

from buildlens.application.outbound_gate import (
    CanonicalOutbound,
    GateTicket,
    ProviderCallError,
    ProviderResult,
    canonical_json,
)
from buildlens.application.routing import (
    ContextAdmissionError,
    MeasuredResult,
    input_tokens_upper,
    message_bytes,
)
from buildlens.application.tracing import metered, traced
from buildlens.domain.semantic_generation import ProviderConfig
from buildlens.infrastructure.generation.local_schema import conforms
from buildlens.infrastructure.generation.semantic_common import (
    SCHEMA_NAME,
    UNTRUSTED_PREFIX,
    generation_policy,
    package_version,
    retry_after,
)

ADAPTER_VERSION = "semantic-loopback-chat-completions.v1"
RESPONSE_CAP_BYTES = 1_048_576
_PATH = "/v1/chat/completions"
SUSPECT_BYTES_PER_TOKEN = 12
"""Fewer prompt tokens than bytes/12 is implausible for code or prose (about 3 to 4 bytes a
token), so part of the prompt was probably dropped."""


@dataclass(frozen=True, slots=True)
class LocalLimits:
    """The context window the operator declared for this server and model."""

    context_tokens: int


def normalize_base_url(value: str | None) -> str:
    """Accept only ``http://127.0.0.1:<port>`` or ``http://[::1]:<port>`` (no userinfo,
    query, fragment or path)."""
    if not value:
        raise ValueError("A loopback base URL is required.")
    parts = urlsplit(value.strip())
    if parts.scheme != "http" or parts.username or parts.password or "@" in parts.netloc:
        raise ValueError("The loopback base URL must be plain http without userinfo.")
    if parts.query or parts.fragment or parts.path not in {"", "/"}:
        raise ValueError("The loopback base URL must not carry a path, query or fragment.")
    try:
        port = parts.port
    except ValueError as error:
        raise ValueError("The loopback base URL has an invalid port.") from error
    host = parts.hostname
    if port is None or host not in {"127.0.0.1", "::1"}:
        raise ValueError("Only 127.0.0.1 or [::1] with an explicit port are allowed.")
    return f"http://{'[::1]' if host == '::1' else host}:{port}"


class LoopbackGenerator:
    def __init__(
        self,
        base_url: str | None,
        model: str,
        max_output_tokens: int,
        transport: httpx.AsyncBaseTransport | None = None,
        limits: LocalLimits | None = None,
    ) -> None:
        self._limits = limits
        self._error: str | None = None
        try:
            self._base_url: str | None = normalize_base_url(base_url)
        except ValueError as error:
            self._base_url, self._error = None, str(error)
        self._model, self._max_output_tokens = model, max_output_tokens
        self._transport = transport
        self._client: httpx.AsyncClient | None = None

    @property
    def config(self) -> ProviderConfig:
        return ProviderConfig(
            "local",
            self._model,
            generation_policy(self._max_output_tokens),
            ADAPTER_VERSION,
            {"httpx": package_version("httpx")},
            self._base_url,
        )

    def status(self) -> dict[str, object]:
        return {
            "label": "loopback endpoint",
            "base_url": self._base_url,
            "configured": self._base_url is not None and bool(self._model),
            "reason": self._error,
        }

    def render(
        self, instructions: str, data: str, schema: dict[str, Any], max_output_tokens: int
    ) -> CanonicalOutbound:
        return CanonicalOutbound(
            "local",
            self._model,
            {
                "messages": [
                    {"role": "system", "content": instructions},
                    {"role": "user", "content": UNTRUSTED_PREFIX + data},
                ],
                "response_format": {
                    "type": "json_schema",
                    "json_schema": {"name": SCHEMA_NAME, "strict": True, "schema": schema},
                },
            },
            {"temperature": 0, "max_tokens": max_output_tokens, "stream": False},
        )

    def admits(self, canonical: CanonicalOutbound) -> bool:
        """Whether the request certainly fits the declared window. Always true without one."""
        if self._limits is None:
            return True
        reserved = canonical.settings.get("max_tokens", self._max_output_tokens)
        return bool(input_tokens_upper(canonical) + reserved <= self._limits.context_tokens)

    def _findings(
        self,
        canonical: CanonicalOutbound,
        text: str,
        prompt_tokens: int | None,
        returned: str | None,
    ) -> tuple[str, ...]:
        if self._limits is None:
            return ()
        found = []
        if (
            prompt_tokens is None
            or prompt_tokens >= self._limits.context_tokens
            or prompt_tokens * SUSPECT_BYTES_PER_TOKEN < message_bytes(canonical)
        ):
            found.append("LOCAL_CONTEXT_SUSPECT")
        if returned is not None and _name(returned) != _name(canonical.model):
            found.append("LOCAL_MODEL_MISMATCH")
        requested = canonical.body.get("response_format")
        if requested and not conforms(text, requested["json_schema"]["schema"]):
            found.append("LOCAL_SCHEMA_INVALID")
        return tuple(found)

    def _get_client(self, timeout: float) -> httpx.AsyncClient:
        if self._base_url is None:
            raise ProviderCallError("configuration_invalid")
        if self._client is None:
            self._client = httpx.AsyncClient(
                base_url=self._base_url,
                trust_env=False,
                follow_redirects=False,
                transport=self._transport or httpx.AsyncHTTPTransport(retries=0),
                timeout=timeout,
            )
        return self._client

    @traced("semantic_local.send")
    async def send(
        self, canonical: CanonicalOutbound, ticket: GateTicket, timeout_seconds: float
    ) -> ProviderResult:
        ticket.redeem(canonical)
        if not self.admits(canonical):
            raise ContextAdmissionError
        client = self._get_client(timeout_seconds)
        payload = canonical_json({"model": canonical.model, **canonical.body, **canonical.settings})
        try:
            async with client.stream(
                "POST",
                _PATH,
                content=payload,
                headers={"Content-Type": "application/json"},
                timeout=timeout_seconds,
            ) as response:
                status = response.status_code
                headers = response.headers
                if status == 429:
                    raise ProviderCallError("rate_limited", retry_after(headers), status=status)
                if status == 503:
                    raise ProviderCallError(
                        "provider_unavailable", retry_after(headers), status=status
                    )
                if status in (400, 413):
                    raise ProviderCallError("context_rejected", status=status)
                if status in (401, 403, 404):
                    raise ProviderCallError("configuration_invalid", status=status)
                if status != 200:
                    raise ProviderCallError("provider_unavailable", status=status)
                body = bytearray()
                async for part in response.aiter_bytes():
                    body.extend(part)
                    if len(body) > RESPONSE_CAP_BYTES:
                        raise ProviderCallError("provider_unavailable", status=status)
        except httpx.TimeoutException as error:
            raise ProviderCallError("timeout", error=error) from error
        except httpx.HTTPError as error:
            raise ProviderCallError("provider_unavailable", error=error) from error
        try:
            parsed = json.loads(bytes(body))
            choice = parsed["choices"][0]
            text = choice["message"]["content"] or ""
        except (ValueError, KeyError, IndexError, TypeError) as error:
            raise ProviderCallError("provider_unavailable", status=200, error=error) from error
        finish = choice.get("finish_reason")
        usage = parsed.get("usage") or {}
        metered("local", parsed, usage)
        state: Literal["completed", "incomplete", "refused"] = (
            "completed"
            if finish == "stop"
            else "refused"
            if finish == "content_filter"
            else "incomplete"
        )
        text = text if isinstance(text, str) else ""
        returned = parsed.get("model") if isinstance(parsed.get("model"), str) else None
        incoming = _count(usage.get("prompt_tokens"))
        outgoing = _count(usage.get("completion_tokens"))
        findings = self._findings(canonical, text, incoming, returned)
        if findings and state == "completed":
            state = "incomplete"
        return MeasuredResult(
            text,
            state,
            returned,
            incoming,
            outgoing,
            finish_reason=finish if isinstance(finish, str) else None,
            billed_output_tokens=outgoing,
            diagnostics=findings,
        )

    async def close(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None


def _count(value: object) -> int | None:
    return value if type(value) is int else None


def _name(model: str) -> str:
    """Ollama reports an untagged model with or without its implied ``latest`` tag."""
    return model.removesuffix(":latest")
