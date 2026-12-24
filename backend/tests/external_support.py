"""A governed external service over real PostgreSQL with a counting, in-process transport.

Nothing here opens a socket. The adapter is synthetic; permits, store and service are real.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import Engine
from sqlalchemy.orm import sessionmaker

from buildlens.application.external_actions import (
    Actor,
    ConnectionRequest,
    ExternalService,
    ExternalSettings,
)
from buildlens.application.external_disclosure import ReceiptDisclosure
from buildlens.application.external_permits import PermitAuthority, PhysicalRequest
from buildlens.application.external_ports import (
    CheckResult,
    ReconcileResult,
    RemoteCheck,
    RemoteReconciliation,
    SubjectCheck,
    WireResponse,
)
from buildlens.domain.external import (
    ArgumentSpec,
    CredentialRef,
    ExternalAttempt,
    ExternalEffectResult,
    ExternalReadResult,
    ExternalRequestEnvelope,
    Json,
    OperationSpec,
    PreviewRequest,
    ProviderProfile,
)
from buildlens.infrastructure.external_secrets import TestSecretStore
from buildlens.infrastructure.persistence.external import SqlAlchemyExternalStore
from buildlens.infrastructure.persistence.models import ProjectRecord

TERMINAL = Actor("terminal", "t" * 64)
BROWSER = Actor("paired_browser", "b" * 64)
ORIGIN = "https://octo.atlassian.net"


class Crash(BaseException):
    """The process dies here. Application code must not catch it."""


class Clock:
    def __init__(self) -> None:
        self.at = datetime.now(UTC)

    def now(self) -> datetime:
        return self.at

    def epoch(self) -> float:
        return self.at.timestamp()

    def advance(self, seconds: float) -> None:
        self.at += timedelta(seconds=seconds)


COMMENT = OperationSpec(
    name="jira.comment",
    provider="jira",
    protocol="rest",
    effect="remote_mutation",
    description="Synthetic mutation",
    remote_name="POST /comment",
    arguments=(ArgumentSpec(name="issue", kind="string"), ArgumentSpec(name="text", kind="text")),
    target_fields=("issue",),
    reconciliation="remote_id",
)
FETCH = OperationSpec(
    name="jira.fetch",
    provider="jira",
    protocol="rest",
    effect="remote_read",
    description="Synthetic read",
    remote_name="GET /issue",
    arguments=(ArgumentSpec(name="issue", kind="string"),),
)


class Adapter:
    profile = ProviderProfile(
        provider="jira",
        title="Synthetic",
        protocols=("rest",),
        default_origins=(ORIGIN,),
        audience=ORIGIN,
        scopes=("write",),
        operations=(COMMENT, FETCH),
    )

    def __init__(self) -> None:
        self.reconciled = "confirmed_delivered"
        self.precheck: Callable[[WireResponse], CheckResult] | None = None
        self.postcheck: Callable[[WireResponse], CheckResult] | None = None
        self.interpret: Callable[[WireResponse], ExternalEffectResult] | None = None

    def request(self, connection: Any, name: str, kind: str, body: Json | None = None) -> Any:
        return ExternalRequestEnvelope(
            project=connection.project,
            connection=connection.id,
            grant_generation=connection.grant_generation,
            provider="jira",
            operation=name,
            effect="remote_mutation" if kind == "mutation" else "remote_read",
            kind=kind,
            method="POST" if kind == "mutation" else "GET",
            origin=ORIGIN,
            path="/" + name.replace("jira.", ""),
            resource=connection.resource,
            body=body,
        )

    def envelope(self, connection: Any, operation: OperationSpec, arguments: Json) -> Any:
        return (
            self.request(connection, operation.name, "mutation", dict(arguments))
            if operation is COMMENT
            else self.request(connection, operation.name, "read")
        )

    def interpret_read(
        self, operation: Any, response: WireResponse, limits: Any, arguments: Json
    ) -> ExternalReadResult:
        return ExternalReadResult(outcome="complete", operation=operation.name, items=({"a": 1},))

    def interpret_effect(
        self, operation: Any, response: WireResponse, arguments: Json
    ) -> ExternalEffectResult:
        if self.interpret:
            return self.interpret(response)
        if response.status >= 400:
            return ExternalEffectResult(state="provider_rejection", code="REJECTED")
        return ExternalEffectResult(state="succeeded", remote_ids={"comment": "77"})

    def precondition(self, connection: Any, operation: Any, arguments: Json) -> RemoteCheck | None:
        if self.precheck is None:
            return None
        return RemoteCheck(self.request(connection, "pre", "read"), self.precheck)

    def postcondition(
        self, connection: Any, operation: Any, arguments: Json, effect: Any
    ) -> RemoteCheck | None:
        if self.postcheck is None:
            return None
        return RemoteCheck(self.request(connection, "post", "read"), self.postcheck)

    def reconciliation(
        self, connection: Any, operation: Any, arguments: Json, attempt: ExternalAttempt
    ) -> RemoteReconciliation:
        return RemoteReconciliation(
            self.request(connection, "find", "read"),
            lambda _: ReconcileResult(self.reconciled, 1, "MATCH"),  # type: ignore[arg-type]
        )

    def subject_checks(self, connection: Any) -> tuple[SubjectCheck, ...]:
        check = RemoteCheck(
            self.request(connection, "myself", "read"),
            lambda _: CheckResult(True, "OK", {"subject": "operator"}),
        )
        return (SubjectCheck("primary", check),)

    def discovery(self, *_: object) -> None:
        return None

    def parse_discovery(self, *_: object) -> Any:
        raise AssertionError("REST profiles have no catalog")

    def discovery_stages(self, *_: object) -> tuple[str, ...]:
        return ()


@dataclass
class Sender:
    """Redeems the permit exactly as the guarded transport does, then counts the send."""

    permits: PermitAuthority
    sent: list[str]
    on: dict[str, Callable[[], Any]] = field(default_factory=dict)

    async def send(
        self, envelope: ExternalRequestEnvelope, permit: Any, credential: Any, limits: Any
    ) -> WireResponse:
        self.permits.redeem(
            permit,
            PhysicalRequest(
                method=envelope.method,
                origin=envelope.origin,
                path=envelope.path,
                query=envelope.query,
                header_names=tuple(sorted(name for name, _ in envelope.headers)),
                body_digest=envelope.body_digest,
                connection=envelope.connection,
                credential_generation=credential.generation if credential else 1,
            ),
        )
        self.sent.append(envelope.path)
        hook = self.on.get(envelope.path)
        result: Any = hook() if hook else None
        if hasattr(result, "__await__"):
            result = await result
        return result or WireResponse(200, "application/json", {})


class Faults:
    """Mixed into a production store: one hook before or after any single call, used once."""

    def __init__(self, sessions: Any) -> None:
        super().__init__(sessions)  # type: ignore[call-arg]
        self.before: dict[str, Callable[[], object]] = {}
        self.after: dict[str, Callable[[], object]] = {}

    def __getattribute__(self, name: str) -> Any:
        value = super().__getattribute__(name)
        if name.startswith("_") or name in {"before", "after"} or not callable(value):
            return value

        def call(*args: Any, **kwargs: Any) -> Any:
            if hook := self.before.pop(name, None):
                hook()
            result = value(*args, **kwargs)
            if hook := self.after.pop(name, None):
                hook()
            return result

        return call


class Store(Faults, SqlAlchemyExternalStore):
    """The production store with injectable faults."""


class World:
    """One project with an active connection. ``process()`` models a restart or second worker."""

    def __init__(self, engine: Engine) -> None:
        self.sessions = sessionmaker(engine)
        self.project = uuid4()
        with self.sessions.begin() as session:
            session.add(
                ProjectRecord(
                    id=self.project,
                    name="External",
                    root_path=f"/external-{self.project}",
                    updated_at=datetime.now(UTC),
                )
            )
        self.clock = Clock()
        self.adapter = Adapter()
        self.sent: list[str] = []
        self.secrets = TestSecretStore({("buildlens.external", "operator"): "synthetic"})
        self.process()

    @property
    def mutations(self) -> int:
        return self.sent.count("/comment")

    def process(self) -> ExternalService:
        self.store = Store(self.sessions)
        self.permits = PermitAuthority(clock=self.clock.epoch)
        self.sender = Sender(self.permits, self.sent)
        self.service = ExternalService(
            self.store,
            {"jira": self.adapter},
            self.sender,
            self.permits,
            self.secrets,
            ReceiptDisclosure(None, None),  # type: ignore[arg-type]
            ExternalSettings(connections_enabled=True, writes_enabled=True),
            clock=self.clock,
        )
        return self.service

    async def connect(self) -> Json:
        created = await self.service.create_connection(
            self.project,
            TERMINAL,
            ConnectionRequest(
                request_id=uuid4(),
                provider="jira",
                origin=ORIGIN,
                resource="OCTO",
                tenant="octo",
                credential_ref=CredentialRef(
                    store="test", service="buildlens.external", account="operator"
                ),
            ),
        )
        found = await self.service.discover(
            self.project, TERMINAL, UUID(str(created["id"])), 1, uuid4()
        )
        connection = found["connection"]
        assert isinstance(connection, dict) and connection["status"] == "active"
        self.sent.clear()
        self.connection = connection
        return connection

    async def preview(self, issue: str = "OCTO-1", operation: str = "jira.comment") -> Json:
        arguments: Json = {"issue": issue}
        if operation == "jira.comment":
            arguments["text"] = "hello"
        return await self.service.preview(
            self.project,
            BROWSER,
            PreviewRequest(
                request_id=uuid4(),
                connection=UUID(str(self.connection["id"])),
                operation=operation,
                arguments=arguments,
                expected_connection_revision=int(str(self.connection["revision"])),
            ),
        )

    async def approve(self, preview: Json, request: UUID | None = None) -> Json:
        return await self.service.approve(
            self.project,
            BROWSER,
            UUID(str(preview["id"])),
            str(preview["digest"]),
            request or uuid4(),
        )

    async def revoke(self, service: ExternalService | None = None, revision: int = 0) -> Json:
        return await (service or self.service).revoke(
            self.project,
            TERMINAL,
            UUID(str(self.connection["id"])),
            revision or int(str(self.connection["revision"])),
            uuid4(),
        )

    async def attempts(self) -> list[Json]:
        return list((await self.service.attempts(self.project, None, 50)).items)
