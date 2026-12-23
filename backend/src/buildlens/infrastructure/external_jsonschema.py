"""JSON Schema validation for MCP tool schemas, restricted to supported dialects.

Uses ``jsonschema`` (pinned through the MCP SDK resolution in the ``integrations`` extra).
Remote references are refused: the registry has no retriever, so any non-local ``$ref`` fails
closed. Format assertions are disabled (no network or locale behavior). When the extra is not
installed, ``available()`` is false and MCP operations are reported unavailable.
"""

from __future__ import annotations

from itertools import islice
from typing import Any

from pydantic import JsonValue

from buildlens.application.external_catalog import ALLOWED_DIALECTS, schema_reasons
from buildlens.domain.external import Json

try:  # pragma: no cover - exercised only with the integrations extra installed
    import jsonschema
    import referencing

    _AVAILABLE = True
except ImportError:  # pragma: no cover
    jsonschema = None
    referencing = None
    _AVAILABLE = False


def _refuse(uri: str) -> Any:
    raise LookupError("Remote schema references are refused")


class JsonSchemaValidator:
    def available(self) -> bool:
        return _AVAILABLE

    def _cls(self, schema: Json) -> Any:
        assert jsonschema is not None
        dialect = schema.get("$schema")
        if dialect in {
            "http://json-schema.org/draft-07/schema#",
            "http://json-schema.org/draft-07/schema",
        }:
            return jsonschema.Draft7Validator
        return jsonschema.Draft202012Validator

    def _registry(self) -> Any:
        assert referencing is not None
        return referencing.Registry(retrieve=_refuse)

    def check_schema(self, schema: Json) -> list[str]:
        if not _AVAILABLE:
            return ["SCHEMA_VALIDATOR_UNAVAILABLE"]
        reasons = schema_reasons(schema)
        if reasons:
            return reasons
        dialect = schema.get("$schema")
        if dialect is not None and dialect not in ALLOWED_DIALECTS:
            return ["SCHEMA_DIALECT_UNSUPPORTED"]
        try:
            self._cls(schema).check_schema(schema)
        except Exception:
            return ["SCHEMA_INVALID"]
        return []

    def validate(self, schema: Json, instance: JsonValue) -> list[str]:
        if not _AVAILABLE:
            return ["SCHEMA_VALIDATOR_UNAVAILABLE"]
        if schema_reasons(schema):
            return ["SCHEMA_REFUSED"]
        try:
            validator = self._cls(schema)(schema, registry=self._registry())
            errors = list(islice(validator.iter_errors(instance), 16))
        except Exception:
            return ["SCHEMA_REF_UNRESOLVED"]
        return ["ARGUMENT_SCHEMA_VIOLATION"] if errors else []
