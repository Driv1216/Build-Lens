"""Disclosure lineage for outbound external content, reusing ``application/tool_policy.py``.

Classifications are derived from retained native evidence, never accepted from a caller.
Unknown or local-only provenance blocks outbound content; content the paired local operator
typed is disclosed only through the exact-content approval of its preview.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from uuid import UUID

from pydantic import JsonValue

from buildlens.application.tool_policy import Disclosure, combine
from buildlens.application.tools import Scope, ToolError
from buildlens.domain.external import ContentSource, ExternalError
from buildlens.domain.source import ContentRejectedError, digest, screen_value
from buildlens.domain.tools import Effect, Receipt


class ReceiptDisclosure:
    def __init__(
        self,
        receipt: Callable[[Scope, UUID], Receipt],
        effects: Callable[[Scope], Mapping[str, Effect]],
    ) -> None:
        self._receipt = receipt
        self._effects = effects

    def resolve(self, project: UUID, source: ContentSource, value: JsonValue) -> Disclosure:
        if source.kind in {"operator_input", "generated_review"}:
            return Disclosure(
                classification="approval_required",
                dependencies=[digest([f"external.{source.kind}", source.field])],
                content_digest=digest(value),
            )
        unknown = Disclosure(classification="unknown", content_digest=digest(value))
        if source.snapshot is None or source.invocation is None:
            return unknown
        scope = Scope(project, source.snapshot, "api")
        try:
            receipt = self._receipt(scope, source.invocation)
            effect = self._effects(scope).get(receipt.name)
        except (ToolError, LookupError, ValueError):
            return unknown
        if effect is None or receipt.outcome != "completed" or receipt.gaps:
            return unknown
        if receipt.integrity_digest is None:
            return unknown
        if effect == "live_read":
            return Disclosure(
                classification="local_only",
                dependencies=[receipt.integrity_digest],
                content_digest=digest(value),
            )
        if not receipt.authority or not all(receipt.authority.values()):
            return unknown
        return Disclosure(
            classification="approval_required",
            dependencies=[digest(receipt.authority), receipt.integrity_digest],
            content_digest=digest(value),
        )


def refuse_sensitive(value: object) -> None:
    """Approval covers exact content, but never content that holds a recognizable credential."""
    try:
        screen_value(value)
    except ContentRejectedError:
        raise ExternalError("denial", "EXTERNAL_CONTENT_SENSITIVE") from None


def outbound_disclosure(
    resolver: Callable[[UUID, ContentSource, JsonValue], Disclosure],
    project: UUID,
    fields: Mapping[str, JsonValue],
    sources: tuple[ContentSource, ...],
) -> Disclosure:
    """Every outbound content field needs lineage; one unknown or local-only source blocks."""
    refuse_sensitive(dict(fields))
    by_field: dict[str, list[ContentSource]] = {}
    for source in sources:
        by_field.setdefault(source.field, []).append(source)
    lineage: list[Disclosure] = []
    for name, value in fields.items():
        items = by_field.get(name)
        if not items:
            raise ExternalError("denial", "EXTERNAL_CONTENT_PROVENANCE_MISSING")
        lineage.extend(resolver(project, item, value) for item in items)
    combined = combine(lineage, dict(fields))
    if fields and not combined.external():
        raise ExternalError("denial", "EXTERNAL_CONTENT_NOT_DISCLOSABLE")
    return combined
