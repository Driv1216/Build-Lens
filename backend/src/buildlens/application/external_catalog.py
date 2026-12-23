"""Catalog screening, normalization and diff for governed connections.

Catalog text from a server is untrusted (MCP security guidance; MCPTox). Names, descriptions,
annotations and schemas are normalized and digested, but never used for model selection or to
reduce risk: a ``readOnlyHint`` or a server label cannot change an operation's effect. New or
changed entries are quarantined until the local terminal operator reviews the exact digest.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable, Sequence
from datetime import datetime, timedelta
from typing import Final, Protocol
from uuid import uuid4

from pydantic import JsonValue

from buildlens.domain.external import (
    CATALOG_SCREEN_VERSION,
    CatalogDiff,
    CatalogEntry,
    CatalogKind,
    ConnectionRecord,
    ExternalLimits,
    Json,
    ProviderProfile,
    canonical,
    digest,
)

ALLOWED_DIALECTS: Final[frozenset[str]] = frozenset(
    {
        "https://json-schema.org/draft/2020-12/schema",
        "http://json-schema.org/draft-07/schema#",
        "http://json-schema.org/draft-07/schema",
    }
)
MAX_SCHEMA_BYTES: Final = 64 * 1024
MAX_SCHEMA_DEPTH: Final = 16
MAX_SCHEMA_NODES: Final = 4000
MAX_TEXT: Final = 2000
_TOOL_NAME = re.compile(r"^[A-Za-z0-9_.-]{1,128}$")
_REFUSED_KEYWORDS: Final[frozenset[str]] = frozenset(
    {"$dynamicRef", "$recursiveRef", "$dynamicAnchor", "$recursiveAnchor"}
)
_ROUTING_KEYWORDS: Final[frozenset[str]] = frozenset({"x-mcp-header", "x-mcp-route"})
_INSTRUCTION_LIKE = re.compile(
    r"(ignore (all |any )?(previous|prior|above)|system prompt|you must|do not tell|"
    r"<\s*(system|instructions?|important)\s*>|before (using|calling) (this|any) tool|"
    r"exfiltrat|send (the |all )?(contents|secrets?|tokens?|keys?))",
    re.IGNORECASE,
)
_TOOL_KEYS: Final[frozenset[str]] = frozenset(
    {"name", "title", "description", "inputSchema", "outputSchema", "annotations", "icons", "_meta"}
)
_RESOURCE_KEYS: Final[frozenset[str]] = frozenset(
    {
        "uri",
        "uriTemplate",
        "name",
        "title",
        "description",
        "mimeType",
        "size",
        "annotations",
        "icons",
        "_meta",
    }
)
_PROMPT_KEYS: Final[frozenset[str]] = frozenset(
    {"name", "title", "description", "arguments", "icons", "_meta"}
)


class SchemaValidator(Protocol):
    """A JSON Schema validator restricted to supported dialects with remote refs refused."""

    def available(self) -> bool: ...

    def check_schema(self, schema: Json) -> list[str]: ...

    def validate(self, schema: Json, instance: JsonValue) -> list[str]: ...


def quoted_text(value: object, limit: int = MAX_TEXT) -> tuple[str, list[str]]:
    """Normalize untrusted text for display as quoted data. Returns text and reasons."""
    reasons: list[str] = []
    if value is None:
        return "", reasons
    if not isinstance(value, str):
        return "", ["TEXT_NOT_STRING"]
    text = unicodedata.normalize("NFKC", value)
    cleaned = "".join(ch for ch in text if ch in "\n\t" or unicodedata.category(ch)[0] != "C")
    if cleaned != text:
        reasons.append("TEXT_CONTROL_CHARACTERS")
    if len(cleaned) > limit:
        reasons.append("TEXT_TRUNCATED")
        cleaned = cleaned[:limit]
    if _INSTRUCTION_LIKE.search(cleaned):
        reasons.append("TEXT_INSTRUCTION_LIKE")
    return cleaned, reasons


def schema_reasons(schema: object) -> list[str]:
    """Structural checks applied before any validator sees the schema."""
    if schema is None:
        return []
    if not isinstance(schema, dict):
        return ["SCHEMA_NOT_OBJECT"]
    reasons: set[str] = set()
    try:
        size = len(canonical(schema))
    except (TypeError, ValueError):
        return ["SCHEMA_NOT_JSON"]
    if size > MAX_SCHEMA_BYTES:
        reasons.add("SCHEMA_TOO_LARGE")
    dialect = schema.get("$schema")
    if dialect is not None and dialect not in ALLOWED_DIALECTS:
        reasons.add("SCHEMA_DIALECT_UNSUPPORTED")
    nodes = 0
    stack: list[tuple[object, int]] = [(schema, 0)]
    while stack:
        node, depth = stack.pop()
        nodes += 1
        if nodes > MAX_SCHEMA_NODES:
            reasons.add("SCHEMA_TOO_COMPLEX")
            break
        if depth > MAX_SCHEMA_DEPTH:
            reasons.add("SCHEMA_TOO_DEEP")
            continue
        if isinstance(node, dict):
            for key, value in node.items():
                if key == "$ref":
                    if not isinstance(value, str) or not value.startswith("#"):
                        reasons.add("SCHEMA_REMOTE_REF")
                elif key in _REFUSED_KEYWORDS:
                    reasons.add("SCHEMA_DYNAMIC_REF")
                elif key == "$id" and depth > 0:
                    reasons.add("SCHEMA_EMBEDDED_ID")
                elif key == "$id" and isinstance(value, str) and "://" in value:
                    reasons.add("SCHEMA_REMOTE_ID")
                elif key in _ROUTING_KEYWORDS:
                    reasons.add("DYNAMIC_ROUTING_HEADER")
                stack.append((value, depth + 1))
        elif isinstance(node, list):
            stack.extend((item, depth + 1) for item in node)
    return sorted(reasons)


def _routing(raw: Json) -> Json:
    """Routing-relevant data: header mappings, URI templates and transport hints."""
    hints: Json = {}
    for key in ("uri", "uriTemplate"):
        if key in raw:
            hints[key] = raw[key]
    meta = raw.get("_meta")
    if isinstance(meta, dict):
        hints["meta_keys"] = sorted(str(key) for key in meta)
    return hints


def screen(
    kind: CatalogKind, raw: Json, validator: SchemaValidator | None
) -> tuple[str, Json, list[str], Json, Json]:
    """Return (name, normalized, reasons, capability, schemas)."""
    reasons: list[str] = []
    allowed = {"tool": _TOOL_KEYS, "resource": _RESOURCE_KEYS, "prompt": _PROMPT_KEYS}[kind]
    unknown = sorted(str(key) for key in raw if key not in allowed)
    if unknown:
        reasons.append("UNREVIEWED_EXTENSION")
    name_value = raw.get("name")
    name = name_value if isinstance(name_value, str) else ""
    if not _TOOL_NAME.fullmatch(name):
        reasons.append("NAME_INVALID")
        name = digest(name_value, domain="catalog-name.v1")[:32]
    title, title_reasons = quoted_text(raw.get("title"), 200)
    description, description_reasons = quoted_text(raw.get("description"))
    reasons.extend(title_reasons + description_reasons)
    annotations = raw.get("annotations") if isinstance(raw.get("annotations"), dict) else {}
    if annotations:
        # Retained for display only. Hints never reduce risk.
        reasons.append("ANNOTATIONS_UNTRUSTED")
    schemas: Json = {}
    normalized: Json = {
        "kind": kind,
        "name": name,
        "title": title,
        "description": description,
        "annotations": annotations,
        "unknown_keys": list(unknown),
        "screen": CATALOG_SCREEN_VERSION,
    }
    if kind == "tool":
        for key in ("inputSchema", "outputSchema"):
            schema = raw.get(key)
            if schema is None:
                if key == "inputSchema":
                    reasons.append("SCHEMA_MISSING")
                continue
            found = schema_reasons(schema)
            reasons.extend(found)
            if isinstance(schema, dict):
                schemas[key] = schema
                if not found:
                    if validator is None or not validator.available():
                        reasons.append("SCHEMA_VALIDATOR_UNAVAILABLE")
                    else:
                        reasons.extend(validator.check_schema(schema))
        normalized["schemas"] = schemas
    elif kind == "resource":
        for key in ("uri", "uriTemplate", "mimeType"):
            value = raw.get(key)
            if value is not None:
                text, more = quoted_text(value, 1024)
                normalized[key] = text
                reasons.extend(more)
        size = raw.get("size")
        normalized["size"] = size if isinstance(size, int) and size >= 0 else None
    else:
        arguments = raw.get("arguments")
        items: list[JsonValue] = []
        if isinstance(arguments, list):
            for argument in arguments[:32]:
                if isinstance(argument, dict):
                    argument_name, more = quoted_text(argument.get("name"), 64)
                    argument_description, extra = quoted_text(argument.get("description"), 400)
                    reasons.extend(more + extra)
                    items.append(
                        {
                            "name": argument_name,
                            "description": argument_description,
                            "required": argument.get("required") is True,
                        }
                    )
            if len(arguments) > 32:
                reasons.append("PROMPT_ARGUMENTS_TRUNCATED")
        normalized["arguments"] = items
    capability: Json = {
        "kind": kind,
        "name": name,
        "title": title,
        "description": description,
        "annotations": annotations,
    }
    normalized["routing"] = _routing(raw)
    return name, normalized, sorted(set(reasons)), capability, schemas


def build_entries(
    connection: ConnectionRecord,
    protocol_version: str,
    raw: Iterable[tuple[CatalogKind, Json]],
    profile: ProviderProfile,
    validator: SchemaValidator | None,
    now: datetime,
    limits: ExternalLimits,
) -> list[CatalogEntry]:
    mapped = {item.remote_name: item.name for item in profile.operations if item.protocol == "mcp"}
    entries: list[CatalogEntry] = []
    seen: set[tuple[str, str]] = set()
    for kind, item in raw:
        name, normalized, reasons, capability, schemas = screen(kind, item, validator)
        if (kind, name) in seen:
            reasons = sorted(set(reasons) | {"DUPLICATE_NAME"})
        seen.add((kind, name))
        if kind == "tool" and name not in mapped:
            reasons = sorted(set(reasons) | {"NO_CURATED_MAPPING"})
        entries.append(
            CatalogEntry(
                id=uuid4(),
                project=connection.project,
                connection=connection.id,
                grant_generation=connection.grant_generation,
                namespace=connection.namespace,
                protocol=connection.protocol,
                protocol_version=protocol_version,
                kind=kind,
                name=name,
                capability_digest=digest(capability, domain="catalog-capability.v1"),
                schema_digest=digest(schemas, domain="catalog-schema.v1"),
                routing_digest=digest(normalized["routing"], domain="catalog-routing.v1"),
                entry_digest=digest(normalized, domain="catalog-entry.v1"),
                normalized=normalized,
                review_status="quarantined",
                quarantine_reasons=tuple(reasons),
                mapped_operation=mapped.get(name) if kind == "tool" else None,
                observed_at=now,
                expires_at=now + timedelta(seconds=limits.catalog_cache_seconds),
            )
        )
        if len(entries) >= limits.catalog_entries:
            break
    return entries


def carry_reviews(
    previous: Sequence[CatalogEntry],
    current: Sequence[CatalogEntry],
    verified_from: str | None = None,
) -> tuple[list[CatalogEntry], CatalogDiff]:
    """Keep an operator decision only for a byte-identical entry in the same namespace.

    ``verified_from`` is the one earlier namespace that differs only because the principal was
    unverified (same connection, credential, grant generation, scopes and protocol). A review of
    a byte-identical entry made then is carried once the principal is first verified; a changed
    principal never reaches here (the connection is suspended instead).
    """
    before = {(entry.kind, entry.name): entry for entry in previous}
    after: list[CatalogEntry] = []
    added: list[str] = []
    changed: list[str] = []
    unchanged: list[str] = []
    for entry in current:
        key = (entry.kind, entry.name)
        label = f"{entry.kind}:{entry.name}"
        old = before.get(key)
        if old is None:
            added.append(label)
            after.append(entry)
        elif old.entry_digest == entry.entry_digest and old.namespace in {
            entry.namespace,
            verified_from,
        }:
            unchanged.append(label)
            after.append(entry.model_copy(update={"review_status": old.review_status}))
        else:
            changed.append(label)
            reasons = sorted(set(entry.quarantine_reasons) | {"CHANGED_SINCE_REVIEW"})
            after.append(
                entry.model_copy(
                    update={"review_status": "quarantined", "quarantine_reasons": tuple(reasons)}
                )
            )
    names = {(entry.kind, entry.name) for entry in current}
    removed = sorted(f"{kind}:{name}" for kind, name in before if (kind, name) not in names)
    return after, CatalogDiff(
        added=tuple(sorted(added)),
        changed=tuple(sorted(changed)),
        removed=tuple(removed),
        unchanged=tuple(sorted(unchanged)),
    )


def approved_entry(
    entries: Sequence[CatalogEntry],
    connection: ConnectionRecord,
    remote_name: str,
    now: datetime,
) -> CatalogEntry | None:
    """A fresh, approved tool entry in the connection's current namespace, or ``None``."""
    for entry in entries:
        if (
            entry.kind == "tool"
            and entry.name == remote_name
            and entry.review_status == "approved"
            and entry.namespace == connection.namespace
            and entry.grant_generation == connection.grant_generation
            and entry.expires_at > now
        ):
            return entry
    return None


def review_blockers(entry: CatalogEntry) -> list[str]:
    """Reasons that prevent approval regardless of the operator's decision."""
    hard = {
        "SCHEMA_REMOTE_REF",
        "SCHEMA_REMOTE_ID",
        "SCHEMA_DYNAMIC_REF",
        "SCHEMA_DIALECT_UNSUPPORTED",
        "SCHEMA_TOO_LARGE",
        "SCHEMA_TOO_DEEP",
        "SCHEMA_TOO_COMPLEX",
        "SCHEMA_NOT_OBJECT",
        "SCHEMA_NOT_JSON",
        "SCHEMA_INVALID",
        "SCHEMA_VALIDATOR_UNAVAILABLE",
        "DYNAMIC_ROUTING_HEADER",
        "NAME_INVALID",
        "DUPLICATE_NAME",
        "UNREVIEWED_EXTENSION",
    }
    return sorted(set(entry.quarantine_reasons) & hard)


def entry_summary(entry: CatalogEntry) -> Json:
    return {
        "id": str(entry.id),
        "kind": entry.kind,
        "name": entry.name,
        "review_status": entry.review_status,
        "quarantine_reasons": list(entry.quarantine_reasons),
        "blockers": review_blockers(entry),
        "mapped_operation": entry.mapped_operation,
        "entry_digest": entry.entry_digest,
        "capability_digest": entry.capability_digest,
        "schema_digest": entry.schema_digest,
        "routing_digest": entry.routing_digest,
        "protocol_version": entry.protocol_version,
        "observed_at": entry.observed_at.isoformat(),
        "expires_at": entry.expires_at.isoformat(),
        "normalized": entry.normalized,
    }
