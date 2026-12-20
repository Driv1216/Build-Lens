"""Pinned JsonPlus wire format with fail-closed validation in both directions.

JsonPlus's default hook may return a constructor's arguments when a type is denied.
Preflight rejects the tag itself before invoking that hook. JSON revival, pickle,
bytes, arbitrary constructors, and application objects are never admitted.
"""

from __future__ import annotations

import math
from typing import Any, cast

import ormsgpack
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from langgraph.types import Interrupt

from buildlens.domain.agent_runtime import RuntimeConflict

MAX_PAYLOAD = 256 * 1024


def shape(value: Any, depth: int = 0, count: list[int] | None = None) -> None:
    count = [0] if count is None else count
    count[0] += 1
    if depth > 24 or count[0] > 16384:
        raise RuntimeConflict("RUNTIME_SERIALIZATION_SHAPE")
    if value is None or type(value) in {bool, int}:
        return
    if type(value) is float and math.isfinite(value):
        return
    if type(value) is str and len(value.encode("utf-8")) <= MAX_PAYLOAD:
        return
    if type(value) is Interrupt:
        shape(value.value, depth + 1, count)
        shape(value.id, depth + 1, count)
        return
    if type(value) in {list, tuple} and len(value) <= 2048:
        for item in value:
            shape(item, depth + 1, count)
        return
    if type(value) is dict and len(value) <= 2048:
        for key, item in value.items():
            if type(key) is not str or len(key) > 256:
                raise RuntimeConflict("RUNTIME_SERIALIZATION_KEY")
            shape(item, depth + 1, count)
        return
    raise RuntimeConflict("RUNTIME_SERIALIZATION_TYPE")


class RuntimeSerializer(JsonPlusSerializer):
    def __init__(self) -> None:
        super().__init__(
            pickle_fallback=False,
            allowed_json_modules=[],
            allowed_msgpack_modules=[("langgraph.types", "Interrupt")],
        )

    def dumps_typed(self, obj: Any) -> tuple[str, bytes]:
        shape(obj)
        encoded = super().dumps_typed(obj)
        self._preflight(encoded)
        return cast(tuple[str, bytes], encoded)

    def loads_typed(self, data: tuple[str, bytes]) -> Any:
        self._preflight(data)
        value = super().loads_typed(data)
        shape(value)
        return value

    @staticmethod
    def _preflight(data: tuple[str, bytes]) -> None:
        kind, payload = data
        if type(payload) is not bytes or len(payload) > MAX_PAYLOAD:
            raise RuntimeConflict("RUNTIME_SERIALIZATION_BYTES")
        if kind == "null" and payload == b"":
            return
        if kind != "msgpack":
            raise RuntimeConflict("RUNTIME_SERIALIZATION_ENCODING")

        def extension(code: int, raw: bytes) -> object:
            # Pinned JsonPlus uses tag 2 for a dataclass keyword constructor.
            fields = ormsgpack.unpackb(raw, ext_hook=extension)
            if (
                code != 2
                or type(fields) is not list
                or len(fields) != 3
                or fields[:2] != ["langgraph.types", "Interrupt"]
                or type(fields[2]) is not dict
                or set(fields[2]) != {"value", "id", "response_schema"}
                or fields[2]["response_schema"] is not None
            ):
                raise RuntimeConflict("RUNTIME_SERIALIZATION_TAG")
            shape(fields[2])
            return fields[2]

        try:
            decoded = ormsgpack.unpackb(payload, ext_hook=extension)
            shape(decoded)
        except (ValueError, TypeError, RecursionError) as error:
            raise RuntimeConflict("RUNTIME_SERIALIZATION_INVALID") from error
