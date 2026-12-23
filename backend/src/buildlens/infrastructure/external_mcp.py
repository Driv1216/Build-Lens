"""MCP 2026-07-28 Streamable HTTP client adapter beneath the guarded transport.

Each governed MCP call is exactly one JSON-RPC POST carrying the modern per-request envelope
(``io.modelcontextprotocol/protocolVersion``, ``clientInfo`` and ``clientCapabilities`` in
``_meta``, with matching ``mcp-protocol-version``, ``mcp-method`` and ``mcp-name`` headers).
``server/discover`` is required for onboarding. The 2025-11-25 ``initialize``/``initialized``
handshake is only reachable through a profile that explicitly enables it; none of the six
Stage 35 profiles does, so it is refused (``MCP_LEGACY_HANDSHAKE_NOT_ENABLED``) and never
negotiated by replaying a write.

BuildLens declares no client capabilities: sampling, roots, elicitation, subscriptions,
server-directed jobs (tasks) and unreviewed extensions are disabled. Server-initiated requests in
a response stream are never answered. Standalone legacy SSE (GET streams), session termination
DELETEs and automatic local stdio launches are not used.

Adaptation: the official SDK (``mcp==2.4.0``) issues its own discovery probes, GET streams and
DELETEs, so a single approved call cannot be bound to one physical send through its session API.
BuildLens therefore frames the single request itself and validates the result subset it consumes;
``GuardedSender.client()`` still exposes the guarded transport for SDK use, under which every
physical send must redeem a permit. ``sdk_status()`` reports the installed SDK's version registry.
"""

from __future__ import annotations

from typing import Final

from pydantic import JsonValue

from buildlens import __version__
from buildlens.application.external_ports import DiscoveryPage, WireResponse
from buildlens.domain.external import (
    MCP_LEGACY_PROTOCOL,
    MCP_PROTOCOL,
    ConnectionRecord,
    ExternalError,
    ExternalRequestEnvelope,
    Json,
    PermitKind,
    ProviderProfile,
    RemoteEffect,
)

PROTOCOL_KEY: Final = "io.modelcontextprotocol/protocolVersion"
CLIENT_INFO_KEY: Final = "io.modelcontextprotocol/clientInfo"
CAPABILITIES_KEY: Final = "io.modelcontextprotocol/clientCapabilities"
CLIENT_INFO: Final[Json] = {"name": "buildlens", "version": __version__}
CLIENT_CAPABILITIES: Final[Json] = {}
NAME_BEARING: Final[dict[str, str]] = {
    "tools/call": "name",
    "prompts/get": "name",
    "resources/read": "uri",
}
REQUEST_ID: Final = 1
_SERVER_EXTENSION_KEYS: Final[frozenset[str]] = frozenset({"experimental", "extensions", "tasks"})


def sdk_status() -> Json:
    """Report the installed MCP SDK and whether it knows the pinned protocol version."""
    try:
        from mcp_types.version import MODERN_PROTOCOL_VERSIONS
    except ImportError:
        return {"installed": False, "protocol": MCP_PROTOCOL, "known": False}
    from importlib.metadata import PackageNotFoundError, version

    try:
        installed = version("mcp")
    except PackageNotFoundError:
        installed = "unknown"
    return {
        "installed": True,
        "version": installed,
        "protocol": MCP_PROTOCOL,
        "known": MCP_PROTOCOL in MODERN_PROTOCOL_VERSIONS,
    }


class McpWireError(Exception):
    def __init__(self, code: str, rpc_code: int | None = None) -> None:
        super().__init__(code)
        self.code = code
        self.rpc_code = rpc_code


def envelope(
    connection: ConnectionRecord,
    profile: ProviderProfile,
    method: str,
    params: Json,
    *,
    operation: str,
    effect: RemoteEffect,
    kind: PermitKind,
) -> ExternalRequestEnvelope:
    if profile.mcp_path is None:
        raise ExternalError("unsupported_contract", "MCP_PATH_UNCONFIGURED")
    if connection.protocol_version not in {None, MCP_PROTOCOL}:
        if connection.protocol_version == MCP_LEGACY_PROTOCOL and profile.legacy_handshake_allowed:
            raise ExternalError("unsupported_contract", "MCP_LEGACY_HANDSHAKE_NOT_ENABLED")
        raise ExternalError("unsupported_contract", "MCP_PROTOCOL_DOWNGRADE_REFUSED")
    body_params: Json = dict(params)
    body_params["_meta"] = {
        PROTOCOL_KEY: MCP_PROTOCOL,
        CLIENT_INFO_KEY: CLIENT_INFO,
        CAPABILITIES_KEY: CLIENT_CAPABILITIES,
    }
    headers: list[tuple[str, str]] = [
        ("accept", "application/json, text/event-stream"),
        ("content-type", "application/json"),
        ("mcp-protocol-version", MCP_PROTOCOL),
        ("mcp-method", method),
    ]
    name_key = NAME_BEARING.get(method)
    if name_key is not None:
        value = params.get(name_key)
        if not isinstance(value, str) or not value.isascii() or len(value) > 512:
            raise ExternalError("invalid", "MCP_NAME_HEADER_INVALID")
        if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value):
            raise ExternalError("invalid", "MCP_NAME_HEADER_INVALID")
        headers.append(("mcp-name", value))
    return ExternalRequestEnvelope(
        project=connection.project,
        connection=connection.id,
        grant_generation=connection.grant_generation,
        provider=connection.provider,
        operation=operation,
        effect=effect,
        kind=kind,
        method="POST",
        origin=connection.origin,
        path=profile.mcp_path,
        headers=tuple(headers),
        credential_header="authorization" if connection.credential_ref else None,
        resource=connection.resource,
        body={"jsonrpc": "2.0", "id": REQUEST_ID, "method": method, "params": body_params},
    )


def result(response: WireResponse) -> tuple[Json, list[str]]:
    """The JSON-RPC result for request ``1`` from a JSON or bounded SSE response."""
    gaps: list[str] = []
    if response.status in {401, 403}:
        raise McpWireError("AUTH_CHALLENGE" if response.status == 401 else "DENIED")
    if 300 <= response.status < 400:
        raise McpWireError("REDIRECT_NOT_FOLLOWED")
    if response.status == 404:
        raise McpWireError("ENDPOINT_NOT_FOUND")
    if response.status >= 400:
        raise McpWireError("PROVIDER_REJECTION")
    messages: list[JsonValue]
    if response.content_type == "application/json":
        messages = [response.body]
    elif response.content_type == "text/event-stream":
        messages = list(response.events)
    else:
        raise McpWireError("MALFORMED_RESPONSE")
    answer: Json | None = None
    for message in messages:
        if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
            raise McpWireError("MALFORMED_RESPONSE")
        if "method" in message:
            # Server-initiated requests (sampling, roots, elicitation) are never answered.
            gaps.append(
                "SERVER_REQUEST_REFUSED" if "id" in message else "SERVER_NOTIFICATION_IGNORED"
            )
            continue
        if message.get("id") != REQUEST_ID:
            raise McpWireError("MALFORMED_RESPONSE")
        if answer is not None:
            raise McpWireError("MALFORMED_RESPONSE")
        answer = message
    if answer is None:
        raise McpWireError("MALFORMED_RESPONSE")
    error = answer.get("error")
    if error is not None:
        code = error.get("code") if isinstance(error, dict) else None
        raise McpWireError("JSON_RPC_ERROR", code if isinstance(code, int) else None)
    value = answer.get("result")
    if not isinstance(value, dict):
        raise McpWireError("MALFORMED_RESPONSE")
    if value.get("resultType") == "input_required":
        raise McpWireError("INPUT_REQUIRED_UNSUPPORTED")
    return value, sorted(set(gaps))


def parse_discover(response: WireResponse) -> DiscoveryPage:
    value, gaps = result(response)
    versions = value.get("supportedVersions")
    capabilities = value.get("capabilities")
    if not isinstance(versions, list) or not isinstance(capabilities, dict):
        raise ExternalError("unsupported_contract", "MCP_DISCOVER_MALFORMED")
    supported = [item for item in versions if isinstance(item, str)]
    if MCP_PROTOCOL not in supported:
        raise ExternalError("unsupported_contract", "MCP_PROTOCOL_DOWNGRADE_REFUSED")
    if value.get("instructions"):
        # Server instructions are untrusted and never become system instructions.
        gaps.append("SERVER_INSTRUCTIONS_IGNORED")
    reviewed: Json = {}
    for key, item in capabilities.items():
        if key in _SERVER_EXTENSION_KEYS:
            gaps.append("UNREVIEWED_EXTENSIONS_IGNORED")
        elif key in {"tools", "resources", "prompts"} and isinstance(item, dict):
            reviewed[key] = {"listChanged": item.get("listChanged") is True}
        elif key in {"logging", "completions"}:
            gaps.append("CAPABILITY_" + key.upper() + "_UNUSED")
    return DiscoveryPage(
        entries=(reviewed,),
        cursor=None,
        protocol_version=MCP_PROTOCOL,
        gaps=tuple(sorted(set(gaps))),
    )


def parse_list(response: WireResponse, key: str) -> DiscoveryPage:
    value, gaps = result(response)
    items = value.get(key)
    if not isinstance(items, list):
        raise ExternalError("unsupported_contract", "MCP_LIST_MALFORMED")
    cursor = value.get("nextCursor")
    if cursor is not None and (not isinstance(cursor, str) or len(cursor) > 1024):
        raise ExternalError("unsupported_contract", "MCP_CURSOR_INVALID")
    entries = tuple(item for item in items if isinstance(item, dict))
    if len(entries) != len(items):
        gaps.append("MCP_LIST_ENTRY_MALFORMED")
    return DiscoveryPage(entries=entries, cursor=cursor, gaps=tuple(sorted(set(gaps))))


def tool_payload(response: WireResponse) -> tuple[JsonValue, bool, list[str]]:
    """``(value, is_error, gaps)`` for a ``tools/call``. Structured content is preferred;
    otherwise a single JSON text block is parsed. Free text is untrusted quoted evidence."""
    import json

    value, gaps = result(response)
    is_error = value.get("isError") is True
    structured = value.get("structuredContent")
    if structured is not None:
        return structured, is_error, gaps
    content = value.get("content")
    if not isinstance(content, list):
        raise McpWireError("MALFORMED_RESPONSE")
    texts: list[JsonValue] = []
    for item in content:
        if not isinstance(item, dict):
            gaps.append("CONTENT_MALFORMED")
        elif item.get("type") == "text":
            texts.append(item.get("text"))
        elif item.get("type") == "resource" and isinstance(item.get("resource"), dict):
            embedded = item["resource"]
            assert isinstance(embedded, dict)
            if isinstance(embedded.get("text"), str):
                texts.append(embedded["text"])
            else:
                gaps.append("BINARY_RESOURCE_DROPPED")
        else:
            gaps.append("NON_TEXT_CONTENT_DROPPED")
    if len(texts) == 1 and isinstance(texts[0], str):
        try:
            parsed: JsonValue = json.loads(texts[0])
            return parsed, is_error, gaps
        except ValueError:
            gaps.append("TEXT_CONTENT_UNSTRUCTURED")
            return {"text": texts[0][:4000]}, is_error, gaps
    joined = "\n".join(item for item in texts if isinstance(item, str))
    return {"text": joined[:4000]}, is_error, gaps
