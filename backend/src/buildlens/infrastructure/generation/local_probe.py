"""Explicit, read-only inspection of one registered loopback server.

It runs only when an operator asks for it. It never sends project content and proves nothing
about where inference happens; it compares what the server reports with what was registered.
"""

from __future__ import annotations

import json
from typing import Any

import httpx

from buildlens.application.tools import ToolError
from buildlens.domain.routing import ModelSpec
from buildlens.infrastructure.generation.semantic_local import normalize_base_url

_CAP_BYTES = 1_048_576
_TIMEOUT_SECONDS = 5.0


async def probe(
    spec: ModelSpec, transport: httpx.AsyncBaseTransport | None = None
) -> dict[str, Any]:
    if spec.provider != "local":
        raise ToolError("MODEL_NOT_LOOPBACK", "invalid")
    async with httpx.AsyncClient(
        base_url=normalize_base_url(spec.base_url),
        trust_env=False,
        follow_redirects=False,
        transport=transport or httpx.AsyncHTTPTransport(retries=0),
        timeout=_TIMEOUT_SECONDS,
    ) as client:
        gaps: list[str] = []
        listing = await _get(client, "/v1/models", gaps)
        rows = listing.get("data") if isinstance(listing, dict) else None
        names = [str(row["id"]) for row in _rows(rows) if "id" in row][:200]
        weights, context = None, None
        if spec.server == "ollama":
            for row in _rows((await _get(client, "/api/tags", gaps) or {}).get("models")):
                if _is(row, spec.model):
                    weights = row.get("digest")
            for row in _rows((await _get(client, "/api/ps", gaps) or {}).get("models")):
                if _is(row, spec.model):
                    context = row.get("context_length")
        elif spec.server == "llama_cpp":
            settings = (await _get(client, "/props", gaps) or {}).get("default_generation_settings")
            context = settings.get("n_ctx") if isinstance(settings, dict) else None
    context = context if type(context) is int else None
    found = [name for name in names if name.removesuffix(":latest") == _plain(spec.model)]
    return {
        "key": spec.key,
        "server": spec.server,
        "reported_models": names,
        "model_listed": bool(found),
        "reported_weights_digest": weights if isinstance(weights, str) else None,
        "weights_match": _match(weights, spec.weights_digest),
        "reported_context_tokens": context,
        "declared_context_tokens": spec.context_tokens,
        "context_covers_declaration": None if context is None else context >= spec.context_tokens,
        "gaps": gaps,
        "qualification": "Reported by the server. This does not prove that inference is local.",
    }


def _plain(name: str) -> str:
    return name.removesuffix(":latest")


def _is(row: dict[str, Any], model: str) -> bool:
    return _plain(model) in {_plain(str(row.get("name"))), _plain(str(row.get("model")))}


def _rows(value: object) -> list[dict[str, Any]]:
    return [row for row in value if isinstance(row, dict)] if isinstance(value, list) else []


def _match(reported: object, declared: str | None) -> bool | None:
    if not isinstance(reported, str) or declared is None:
        return None
    return reported.removeprefix("sha256:") == declared.removeprefix("sha256:")


async def _get(client: httpx.AsyncClient, path: str, gaps: list[str]) -> Any:
    try:
        async with client.stream("GET", path) as response:
            body = bytearray()
            async for part in response.aiter_bytes():
                body.extend(part)
                if len(body) > _CAP_BYTES:
                    raise ValueError("Probe response limit")
            if response.status_code != 200:
                gaps.append(f"{path}:HTTP_{response.status_code}")
                return None
        value = json.loads(bytes(body))
        if not isinstance(value, dict):
            raise ValueError("Unexpected probe response")
        return value
    except (httpx.HTTPError, ValueError) as error:
        gaps.append(f"{path}:{type(error).__name__}")
        return None
