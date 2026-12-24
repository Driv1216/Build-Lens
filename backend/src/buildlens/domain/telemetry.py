"""Native timing and billing reconciliation. Null never means zero."""

from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

from pydantic import Field

from buildlens.domain.tools import Contract


class Tariff(Contract):
    revision: str = Field(pattern=r"^[a-zA-Z0-9_.-]{1,64}$")
    input_usd_per_million: Decimal = Field(ge=0, allow_inf_nan=False)
    cached_usd_per_million: Decimal = Field(ge=0, allow_inf_nan=False)
    output_usd_per_million: Decimal = Field(ge=0, allow_inf_nan=False)
    # Optional inclusive UTC window. Outside it the price is unknown, not extrapolated.
    effective_from: date | None = Field(default=None, exclude_if=lambda v: v is None)
    effective_until: date | None = Field(default=None, exclude_if=lambda v: v is None)

    @property
    def windowed(self) -> bool:
        return self.effective_from is not None or self.effective_until is not None

    def in_force(self, day: date) -> bool:
        return (self.effective_from is None or self.effective_from <= day) and (
            self.effective_until is None or day <= self.effective_until
        )


def price(usage: dict[str, Any], tariff: Tariff | None, day: date | None = None) -> str | None:
    if not tariff or (tariff.windowed and not tariff.in_force(day or datetime.now(UTC).date())):
        return None
    incoming, outgoing, cached = usage.get("input"), usage.get("output"), usage.get("cached")
    if type(incoming) is not int or incoming < 0:
        return None
    if type(outgoing) is not int or outgoing < 0:
        return None
    if cached is None and tariff.input_usd_per_million == tariff.cached_usd_per_million:
        cached = 0
    if type(cached) is not int or not 0 <= cached <= incoming:
        return None
    reasoning = usage.get("reasoning")
    if reasoning is not None and not 0 <= reasoning <= outgoing:
        return None
    return str(
        (
            tariff.input_usd_per_million * (incoming - cached)
            + tariff.cached_usd_per_million * cached
            + tariff.output_usd_per_million * outgoing
        )
        / Decimal(1_000_000)
    )


def decompose(spans: list[dict[str, Any]]) -> None:
    children: dict[str, list[dict[str, Any]]] = {}
    for span in spans:
        children.setdefault(span["parent"], []).append(span)
    for span in spans:
        span["exclusive_ns"] = None
        direct = children.get(span["id"], [])
        if span["duration_ns"] is None or any(s["duration_ns"] is None for s in direct):
            continue
        start = span["offset_ns"]
        end = start + span["duration_ns"]
        cursor, covered = start, 0
        for child in sorted(direct, key=lambda s: s["offset_ns"]):
            left = max(cursor, child["offset_ns"])
            right = min(end, child["offset_ns"] + child["duration_ns"])
            covered += max(0, right - left)
            cursor = max(cursor, right)
        span["exclusive_ns"] = span["duration_ns"] - covered
