"""Local check of a loopback server's JSON against the requested schema.

A server may ignore ``response_format`` (``mlx_lm.server`` does) or approximate it, so BuildLens
never relies on the claim. This covers the keywords BuildLens schemas use. Other keywords are not
enforced here; the calling task still parses the result with its own typed contract.
"""

from __future__ import annotations

import json
import re
from typing import Any

_MAX_DEPTH = 48
_TYPES: dict[str, tuple[type, ...]] = {
    "object": (dict,),
    "array": (list,),
    "string": (str,),
    "boolean": (bool,),
    "null": (type(None),),
}


def conforms(text: str, schema: dict[str, Any]) -> bool:
    try:
        value = json.loads(text)
    except (ValueError, RecursionError):
        return False
    return _valid(value, schema, schema, 0)


def _typed(value: object, name: str) -> bool:
    if name == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if name == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    return isinstance(value, _TYPES.get(name, ()))


def _resolve(root: dict[str, Any], reference: str) -> object:
    node: object = root
    if not reference.startswith("#/"):
        return None
    for part in reference[2:].split("/"):
        node = (
            node.get(part.replace("~1", "/").replace("~0", "~")) if isinstance(node, dict) else None
        )
    return node


def _valid(value: Any, schema: object, root: dict[str, Any], depth: int) -> bool:
    if schema is True:
        return True
    if not isinstance(schema, dict) or depth > _MAX_DEPTH:
        return False

    def nested(item: Any, part: object) -> bool:
        return _valid(item, part, root, depth + 1)

    if "$ref" in schema and not nested(value, _resolve(root, str(schema["$ref"]))):
        return False
    if "anyOf" in schema and not any(nested(value, part) for part in schema["anyOf"]):
        return False
    if "oneOf" in schema and sum(nested(value, part) for part in schema["oneOf"]) != 1:
        return False
    if "allOf" in schema and not all(nested(value, part) for part in schema["allOf"]):
        return False
    if "const" in schema and not _same(value, schema["const"]):
        return False
    if "enum" in schema and not any(_same(value, item) for item in schema["enum"]):
        return False
    declared = schema.get("type")
    if declared is not None:
        names = declared if isinstance(declared, list) else [declared]
        if not any(_typed(value, str(name)) for name in names):
            return False
    if isinstance(value, dict):
        return _object(value, schema, nested)
    if isinstance(value, list):
        items = schema.get("items")
        return _within(len(value), schema, "minItems", "maxItems") and (
            items is None or all(nested(item, items) for item in value)
        )
    if isinstance(value, str):
        pattern = schema.get("pattern")
        return _within(len(value), schema, "minLength", "maxLength") and (
            pattern is None or re.search(pattern, value) is not None
        )
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return _within(value, schema, "minimum", "maximum")
    return True


def _object(value: dict[str, Any], schema: dict[str, Any], nested: Any) -> bool:
    properties = schema.get("properties", {})
    if any(name not in value for name in schema.get("required", ())):
        return False
    extra = schema.get("additionalProperties", True)
    for name, item in value.items():
        if name in properties:
            if not nested(item, properties[name]):
                return False
        elif extra is False or isinstance(extra, dict) and not nested(item, extra):
            return False
    return True


def _within(size: float, schema: dict[str, Any], low: str, high: str) -> bool:
    return bool(schema.get(low, size) <= size <= schema.get(high, size))


def _same(left: object, right: object) -> bool:
    return isinstance(left, bool) == isinstance(right, bool) and left == right
