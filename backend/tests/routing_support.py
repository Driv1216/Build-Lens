"""Stage 34 fixtures: catalog builders and an in-memory store with the real store's contract."""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from buildlens.application.routing import StoredDecision
from buildlens.domain.routing import (
    Attestation,
    CatalogRevision,
    DatedPrice,
    ModelSpec,
    PolicyDraft,
    QualityEvidence,
    RouteDecision,
    RouteUsage,
    RoutingPolicy,
    TaskClass,
    TaskRule,
)
from buildlens.domain.telemetry import Tariff

NOW = datetime(2026, 12, 23, 12, tzinfo=UTC)
WEIGHTS = "ab" * 32


def price(
    incoming: str = "1",
    outgoing: str = "2",
    *,
    start: date = date(2026, 1, 1),
    end: date | None = None,
    tier: int | None = None,
    write: str | None = None,
) -> DatedPrice:
    return DatedPrice(
        tariff=Tariff(
            revision="test",
            input_usd_per_million=Decimal(incoming),
            cached_usd_per_million=Decimal(incoming) / 10,
            output_usd_per_million=Decimal(outgoing),
        ),
        cache_write_usd_per_million=Decimal(write) if write else None,
        max_input_tokens=tier,
        effective_from=start,
        effective_until=end,
        source_url="https://example.com/pricing",
        observed_on=date(2026, 12, 23),
    )


def cloud(model: str = "one", provider: str = "openai", **changes: Any) -> ModelSpec:
    values: dict[str, Any] = dict(
        key=f"{provider}/{model}",
        provider=provider,
        model=model,
        capabilities=("json_schema",),
        context_tokens=100_000,
        max_output_tokens=8_000,
        locality="cloud",
        timeout_seconds=30,
        enabled=True,
    )
    found: ModelSpec = ModelSpec.model_validate(values | changes)
    return found


def loopback(url: str = "http://127.0.0.1:11434", **changes: Any) -> ModelSpec:
    values: dict[str, Any] = dict(
        key="local/stub-model-1",
        provider="local",
        model="stub-model-1",
        capabilities=("json_schema",),
        context_tokens=100_000,
        max_output_tokens=8_000,
        locality="loopback_unattested",
        base_url=url,
        server="ollama",
        weights_digest=WEIGHTS,
        timeout_seconds=30,
        enabled=True,
    )
    found: ModelSpec = ModelSpec.model_validate(values | changes)
    return found


def pin(task: TaskClass, key: str, **changes: Any) -> TaskRule:
    values: dict[str, Any] = dict(task=task, allowed=(key,), pinned=key, allow_unqualified=True)
    found: TaskRule = TaskRule.model_validate(values | changes)
    return found


def catalog(*models: ModelSpec, revision: int = 1) -> CatalogRevision:
    return CatalogRevision(revision=revision, author="test", models=models)


def policy(book: CatalogRevision, *rules: TaskRule, revision: int = 1) -> RoutingPolicy:
    return RoutingPolicy(revision=revision, catalog_digest=book.digest, rules=rules)


class MemoryStore:
    def __init__(self, book: CatalogRevision, active: RoutingPolicy | None) -> None:
        self.book: CatalogRevision | None = book
        self.policies = {"active": active}
        self.attested: list[Attestation] = []
        self.proofs: list[QualityEvidence] = []
        self.rows: dict[UUID, StoredDecision] = {}
        self.usages: list[RouteUsage] = []

    def catalog(self) -> CatalogRevision | None:
        return self.book

    def policy(self, project: UUID, state: str = "active") -> RoutingPolicy | None:
        return self.policies.get(state)

    def attestations(self, catalog_digest: str) -> list[Attestation]:
        return [item for item in self.attested if item.catalog_digest == catalog_digest]

    def evidence(self, project: UUID) -> list[QualityEvidence]:
        return self.proofs

    def add_decision(
        self,
        project: UUID | None,
        key: UUID,
        decision: RouteDecision,
        *,
        subject: UUID | None = None,
        shadow_of: UUID | None = None,
    ) -> None:
        self.rows[key] = StoredDecision(key, decision, subject, shadow_of)

    def decision(self, project: UUID | None, key: UUID) -> StoredDecision | None:
        return self.rows.get(key)

    def subject_decision(
        self, project: UUID, task: TaskClass, subject: UUID
    ) -> StoredDecision | None:
        found = [r for r in self.rows.values() if r.subject == subject and not r.shadow_of]
        return found[-1] if found else None

    def add_usage(self, project: UUID | None, usage: RouteUsage) -> None:
        self.usages.append(usage)


def draft(*rules: TaskRule) -> dict[str, Any]:
    found: dict[str, Any] = PolicyDraft(rules=rules).model_dump(mode="json")
    return found
