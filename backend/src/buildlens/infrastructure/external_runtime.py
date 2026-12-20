"""Composition for Stage 35 governed integrations (constructed lazily, never contacting a
provider at construction). One permit authority, guarded transport and service per process."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from buildlens.application.external_actions import ExternalService, ExternalSettings
from buildlens.application.external_disclosure import ReceiptDisclosure
from buildlens.application.external_permits import PermitAuthority
from buildlens.application.external_ports import SecretStore
from buildlens.application.external_trace import ExternalTrace
from buildlens.application.tools import Scope
from buildlens.core.config import Settings
from buildlens.domain.external import DEFAULT_LIMITS
from buildlens.domain.tools import Effect
from buildlens.infrastructure.external_jsonschema import JsonSchemaValidator
from buildlens.infrastructure.external_oauth import OAuthFlows
from buildlens.infrastructure.external_providers import default_adapters, origin_allowed
from buildlens.infrastructure.external_secrets import KeychainSecretStore, TestSecretStore
from buildlens.infrastructure.external_transport import GuardedSender, GuardedTransport
from buildlens.infrastructure.persistence.external import SqlAlchemyExternalStore


@dataclass
class ExternalRuntime:
    service: ExternalService
    sender: GuardedSender
    permits: PermitAuthority
    secrets: SecretStore

    async def close(self) -> None:
        await self.sender.close()


def external_settings(settings: Settings) -> ExternalSettings:
    return ExternalSettings(
        connections_enabled=settings.external_connections_enabled,
        writes_enabled=settings.external_writes_enabled,
        ci_enabled=settings.external_ci_enabled,
        review_publication_enabled=settings.external_review_publication_enabled,
        limits=DEFAULT_LIMITS,
    )


def secret_store(settings: Settings) -> SecretStore:
    if settings.external_secret_store == "test":
        return TestSecretStore()
    return KeychainSecretStore()


def build_external_runtime(state: Any) -> ExternalRuntime:
    from buildlens.infrastructure.planning_runtime import planning_runtime

    settings: Settings = state.settings
    permits = PermitAuthority()
    transport = GuardedTransport(permits, origin_allowed=origin_allowed)
    sender = GuardedSender(transport)
    secrets = secret_store(settings)

    def receipt(scope: Scope, invocation: Any) -> Any:
        return planning_runtime(state).inventory.receipt(scope, invocation)

    def effects(scope: Scope) -> Mapping[str, Effect]:
        descriptors = planning_runtime(state).dispatcher.discover(scope)
        return {item.name: item.effect for item in descriptors}

    service = ExternalService(
        SqlAlchemyExternalStore(state.session_factory),
        default_adapters(),
        sender,
        permits,
        secrets,
        ReceiptDisclosure(receipt, effects),
        external_settings(settings),
        schema=JsonSchemaValidator(),
        oauth=OAuthFlows(sender, permits, secrets, DEFAULT_LIMITS),
        trace=ExternalTrace(getattr(state, "trace_writer", None)),
    )
    return ExternalRuntime(service, sender, permits, secrets)


def external_runtime(state: Any) -> ExternalRuntime:
    with state.external_lock:
        box: list[Any] = state.external_runtime_box
        if not box:
            box.append(build_external_runtime(state))
        runtime: ExternalRuntime = box[0]
        return runtime
