"""Frozen exploration contracts. These values confer no execution authority by themselves."""

from datetime import UTC, datetime
from typing import Literal, cast
from urllib.parse import urlsplit
from uuid import UUID

from pydantic import Field, model_serializer, model_validator

from buildlens.domain.agent_runtime import Contract
from buildlens.domain.build_verification import Digest
from buildlens.domain.source import digest
from buildlens.domain.visual import Capture


class ServiceRecipe(Contract):
    id: str = Field(pattern=r"^[a-z][a-z0-9_-]{0,39}$")
    runtime: Literal["python_fastapi", "node_vite_production", "postgresql", "sqlite_application"]
    recipe: Digest
    dependencies: tuple[str, ...] = Field(default=(), max_length=2)
    alias: str = Field(pattern=r"^[a-z][a-z0-9-]{0,39}$")
    fixture: Digest
    environment: Digest
    readiness: Digest


class ServiceProfile(Contract):
    version: Literal["service-profile.v1"] = "service-profile.v1"
    image: Digest
    offline_closure: Digest
    services: tuple[ServiceRecipe, ...] = Field(min_length=1, max_length=3)
    browser_root: Digest | None = None
    vcpus: Literal[2] = 2
    memory_mib: Literal[4096] = 4096
    browser_contexts: Literal[1] = 1
    probe_selections: int = Field(default=6, ge=1, le=6)
    episode_seconds: int = Field(default=120, ge=1, le=120)

    @model_validator(mode="after")
    def topology(self) -> "ServiceProfile":
        names = {item.id for item in self.services}
        if len(names) != len(self.services) or len({s.alias for s in self.services}) != len(names):
            raise ValueError("Service names and guest aliases must be unique")
        finished: set[str] = set()
        for _ in self.services:
            for service in self.services:
                if service.id in service.dependencies or not set(service.dependencies) <= names:
                    raise ValueError("Unregistered service dependency")
                if set(service.dependencies) <= finished:
                    finished.add(service.id)
        if finished != names:
            raise ValueError("Service dependency cycle")
        return self

    @property
    def fingerprint(self) -> str:
        return str(digest(self.model_dump(mode="json")))


class TrafficRule(Contract):
    origin: str = Field(max_length=256)
    method: Literal["GET", "POST", "PUT", "DELETE", "PATCH", "HEAD"]
    path: str = Field(pattern=r"^/[^\r\n?#]*$", max_length=1024)
    request_body: Digest
    request_bytes: int = Field(default=4096, ge=0, le=65536)
    response_bytes: int = Field(default=65536, ge=0, le=1024**2)
    requests: int = Field(default=1, ge=1, le=64)

    @model_validator(mode="after")
    def guest_origin(self) -> "TrafficRule":
        value = urlsplit(self.origin)
        if (
            value.scheme != "http"
            or not value.hostname
            or not value.hostname.endswith(".guest")
            or value.username
            or value.password
            or value.path
            or value.query
            or value.fragment
        ):
            raise ValueError("Use an exact registered HTTP guest origin")
        return self


ProbeKind = Literal[
    "http", "navigate", "click", "fill", "select", "dom", "console", "network", "wait"
]


class Probe(Contract):
    id: str = Field(pattern=r"^[A-Za-z0-9_.:-]{1,120}$")
    kind: ProbeKind
    service: str = Field(max_length=40)
    action: Digest
    selectors: Digest
    expected_guard: Digest | None = None
    optional: bool = False
    cost: int = Field(default=1, ge=1, le=100)


class ExplorationGrant(Contract):
    version: Literal["exploration-grant.v1"] = "exploration-grant.v1"
    id: UUID
    project: UUID
    revision: Digest
    profile: Digest
    fixture: Digest
    allowed_probes: tuple[ProbeKind, ...] = Field(min_length=1, max_length=9)
    actions: tuple[Digest, ...] = Field(min_length=1, max_length=64)
    traffic: tuple[TrafficRule, ...] = Field(default=(), max_length=64)
    exposed_state: Digest
    effects: Digest
    expires_at: datetime
    max_attempts: int = Field(default=1, ge=1, le=4)
    max_probes: int = Field(default=6, ge=1, le=6)
    max_seconds: int = Field(default=120, ge=1, le=120)
    capture_bytes: int = Field(default=1024**2, ge=0, le=4 * 1024**2)
    repeatable_prefix: tuple[Digest, ...] = Field(default=(), max_length=32)
    prefix_guards: tuple[Digest, ...] = Field(default=(), max_length=32)

    @model_validator(mode="after")
    def guarded_prefix(self) -> "ExplorationGrant":
        if len(self.repeatable_prefix) != len(self.prefix_guards):
            raise ValueError("Each reconstructed prefix action needs an approved observation guard")
        if self.expires_at.tzinfo is None:
            raise ValueError("Expiry requires a timezone")
        return self

    def admit(
        self,
        project: UUID,
        revision: str,
        profile: ServiceProfile,
        fixture: str,
        probe: Probe,
        used: int,
        seconds: float,
        now: datetime | None = None,
    ) -> None:
        if (
            self.project != project
            or self.revision != revision
            or self.profile != profile.fingerprint
            or self.fixture != fixture
            or (now or datetime.now(UTC)) >= self.expires_at
            or probe.kind not in self.allowed_probes
            or probe.action not in self.actions
            or probe.service not in {s.id for s in profile.services}
            or used >= min(self.max_probes, profile.probe_selections)
            or seconds >= min(self.max_seconds, profile.episode_seconds)
        ):
            raise ValueError("EXPLORATION_CONCRETE_OPERATION_DENIED")


class Scenario(Contract):
    version: Literal["runtime-scenario.v1"] = "runtime-scenario.v1"
    profile: Digest
    fixture: Digest
    setup: Digest
    actions: tuple[Probe, ...] = Field(min_length=1, max_length=32)
    traffic: tuple[TrafficRule, ...] = Field(default=(), max_length=64)
    cleanup: Digest
    gaps: tuple[str, ...] = Field(default=(), max_length=32)

    @model_validator(mode="after")
    def unique_steps(self) -> "Scenario":
        if len({p.id for p in self.actions}) != len(self.actions):
            raise ValueError("Scenario step identities must be unique")
        return self

    @property
    def fingerprint(self) -> str:
        return str(digest(self.model_dump(mode="json")))


class FrozenOracle(Contract):
    version: Literal["runtime-oracle.v1"] = "runtime-oracle.v1"
    scenario: Digest
    properties: Digest
    expected: Digest
    comparisons: Digest
    baseline: Digest
    candidate: Digest
    environment: Digest
    browser: Digest | None = None
    fixture: Digest
    repetitions: Literal[2] = 2
    order: tuple[Literal["baseline", "candidate"], ...] = (
        "baseline",
        "candidate",
        "candidate",
        "baseline",
    )

    @model_validator(mode="after")
    def fixed_comparison(self) -> "FrozenOracle":
        if self.order != ("baseline", "candidate", "candidate", "baseline"):
            raise ValueError("Comparison order is independently bound")
        return self

    @property
    def fingerprint(self) -> str:
        return str(digest(self.model_dump(mode="json")))


class RuntimeObservation(Contract):
    id: UUID
    attempt: UUID
    revision: Digest
    environment: Digest
    step: str = Field(max_length=120)
    sequence: int = Field(ge=1)
    service: str = Field(max_length=40)
    service_generation: UUID
    observer: Literal["browser", "supervisor", "workload", "host"]
    digest: Digest
    property: str = Field(max_length=120)
    value_digest: Digest
    relationship: UUID | None = None
    authenticated: bool = False


class RuntimeAttempt(Contract):
    id: UUID
    project: UUID
    revision: Digest
    environment: Digest
    grant: UUID
    fixture: Digest
    seed: Digest
    observations: tuple[RuntimeObservation, ...] = Field(default=(), max_length=256)
    effect_outcome: Literal["complete", "not_dispatched", "uncertain"]
    physical_disposition: Literal["stopped", "fenced", "unknown"]

    @model_validator(mode="after")
    def provenance(self) -> "RuntimeAttempt":
        if any(
            (o.attempt, o.revision, o.environment) != (self.id, self.revision, self.environment)
            for o in self.observations
        ):
            raise ValueError("Attempt observation scope changed")
        sequences = [o.sequence for o in self.observations]
        if sequences != sorted(set(sequences)):
            raise ValueError("Observer sequence must be unique and monotone")
        return self


class BrowserLocator(Contract):
    by: Literal["role", "label", "text"]
    name: str = Field(default="", max_length=160)
    role: Literal["button", "link", "textbox", "cell", "status", "heading", "combobox"] = "button"
    index: int | None = Field(default=None, ge=0, le=31)
    count: int = Field(default=1, ge=1, le=32)

    @model_validator(mode="after")
    def exact_selection(self) -> "BrowserLocator":
        if (
            (not self.name and (self.by != "role" or self.index is None))
            or (self.index is not None and self.index >= self.count)
            or (self.index is None and self.count != 1)
        ):
            raise ValueError("Bind a named unique target or a guarded semantic ordinal")
        return self


class BrowserAction(Contract):
    id: str = Field(pattern=r"^[a-z][a-z0-9_-]{0,39}$")
    kind: Literal[
        "fixture_login",
        "navigate",
        "click",
        "fill",
        "select",
        "dom",
        "wait",
        "http",
        "console",
        "network",
    ]
    locator: BrowserLocator | None = None
    value: str = Field(default="", max_length=512)

    @model_validator(mode="after")
    def concrete_action(self) -> "BrowserAction":
        if self.kind in {"http", "console", "network"}:
            if self.locator is not None:
                raise ValueError("Observation probes do not accept locators")
            if self.kind == "http":
                if (
                    not self.value.startswith("/api/v1/items/")
                    or ".." in self.value
                    or any(c in self.value for c in "?#\\\r\n")
                ):
                    raise ValueError("Direct checks use the admitted item API")
            elif self.value:
                raise ValueError("Event probes have no input")
            return self
        if self.kind in {"fixture_login", "navigate"}:
            if self.locator is not None:
                raise ValueError("This action has no locator")
            if self.kind == "fixture_login" and self.value:
                raise ValueError("Fixture credentials belong to the protected controller")
            if self.kind == "navigate" and (
                not self.value.startswith("/")
                or self.value.startswith("//")
                or any(c in self.value for c in "\r\n\\#")
            ):
                raise ValueError("Navigate within the admitted guest application")
        elif self.locator is None:
            raise ValueError("A semantic locator is required")
        elif self.kind not in {"fill", "select"} and self.value:
            raise ValueError("This action has no input value")
        return self


class BrowserTraffic(Contract):
    path: str = Field(pattern=r"^/[A-Za-z0-9_./-]*$", max_length=200)
    method: Literal["GET", "POST", "PUT", "DELETE", "PATCH", "OPTIONS"]
    query: str = Field(default="", max_length=1024)
    body_digest: Digest
    request_bytes: int = Field(default=0, ge=0, le=65536)
    response_bytes: int = Field(default=65536, ge=0, le=1024**2)
    requests: int = Field(default=4, ge=1, le=8)
    authenticated: bool = False


class BrowserScenario(Contract):
    visual: Capture | None = Field(default=None, exclude_if=lambda v: v is None)
    version: Literal["template09-browser-scenario.v1"] = "template09-browser-scenario.v1"
    fixture: Literal["template09.synthetic-owner.v1"] = "template09.synthetic-owner.v1"
    actions: tuple[BrowserAction, ...] = Field(min_length=1, max_length=32)
    traffic: tuple[BrowserTraffic, ...] = Field(default=(), max_length=24)
    restart: Literal["none", "application", "datastore"] = "none"
    readback_title: str = Field(default="", max_length=128)
    exploration: "BrowserExploration | None" = None
    capture: bool = False
    observation_mode: Literal["standard", "fastapi_boundary.v1"] = "standard"

    @model_serializer(mode="wrap")
    def legacy_bytes(self, handler: object) -> dict[str, object]:
        result = handler(self)  # type: ignore[operator]
        if self.exploration is None:
            result.pop("exploration", None)
        if not self.capture:
            result.pop("capture", None)
        if self.observation_mode == "standard":
            result.pop("observation_mode", None)
        return cast(dict[str, object], result)

    @model_validator(mode="after")
    def frozen_steps(self) -> "BrowserScenario":
        if self.visual:
            v = self.visual
            target = next((a for a in self.actions if a.id == v.target), None)
            if (
                self.capture
                or self.exploration
                or self.observation_mode != "standard"
                or self.restart != "none"
                or not target
                or target.kind != "dom"
                or not target.locator
                or target.locator.by != "role"
                or target.locator.count != 1
                or target.locator.role not in {"button", "link", "heading", "status", "cell"}
                or v.event
                and v.event != self.actions[-1].id
                or any(
                    a.kind not in {"fixture_login", "navigate", "dom", "click", "wait"}
                    or "?" in a.value
                    for a in self.actions
                )
                or any(t.query for t in self.traffic)
            ):
                raise ValueError("Visual scenario requires protected roles and frozen actions")
        if self.actions[0].kind != "fixture_login":
            raise ValueError("Begin with the registered fresh login setup")
        if len({a.id for a in self.actions}) != len(self.actions):
            raise ValueError("Action IDs must be unique")
        if any(a.id == "datastore" for a in self.actions):
            raise ValueError("The datastore observation has a reserved identity")
        if self.restart == "none":
            if self.readback_title:
                raise ValueError("Readback requires an admitted relevant restart")
        elif not self.readback_title or any(ord(c) < 32 for c in self.readback_title):
            raise ValueError("Restart requires a registered independent readback target")
        if not any(a.kind == "dom" for a in self.actions):
            raise ValueError("A frozen scenario needs a protected DOM observation")
        for rule in self.traffic:
            if not rule.path.startswith("/api/v1/") or ".." in rule.path:
                raise ValueError("Use the registered API boundary")
            if rule.path in {"/api/v1/login/access-token", "/api/v1/users/me"}:
                raise ValueError("Authentication traffic is fixed by the fixture")
        if self.exploration:
            all_ids = [a.id for a in self.actions] + [a.action.id for a in self.exploration.probes]
            if len(set(all_ids)) != len(all_ids):
                raise ValueError("Setup and probe identities must be distinct")
            for probe in self.exploration.probes:
                if probe.action.kind == "fixture_login":
                    raise ValueError("A probe cannot reset fixture authority")
            if len(self.exploration.prefix_guards) > len(self.actions):
                raise ValueError("Prefix guards must bind existing setup actions")
        return self


class BrowserPrediction(Contract):
    hypothesis: str = Field(pattern=r"^[a-z][a-z0-9_-]{0,39}$")
    value: Digest
    strength: int = Field(default=1, ge=0, le=3)


class BrowserProbe(Contract):
    action: BrowserAction
    predictions: tuple[BrowserPrediction, ...] = Field(default=(), max_length=8)
    cost: int = Field(default=1, ge=1, le=100)
    optional: bool = True

    @model_validator(mode="after")
    def unique_predictions(self) -> "BrowserProbe":
        if len({p.hypothesis for p in self.predictions}) != len(self.predictions):
            raise ValueError("Each hypothesis has one prediction per probe")
        return self


class BrowserExploration(Contract):
    version: Literal["browser-discrimination.v1"] = "browser-discrimination.v1"
    expires_at: datetime
    probes: tuple[BrowserProbe, ...] = Field(min_length=1, max_length=24)
    max_probes: int = Field(default=6, ge=1, le=6)
    prefix_guards: tuple[Digest, ...] = Field(default=(), max_length=32)

    @model_validator(mode="after")
    def bounded(self) -> "BrowserExploration":
        if self.expires_at.tzinfo is None or len({p.action.id for p in self.probes}) != len(
            self.probes
        ):
            raise ValueError("Bind expiry and unique concrete probes")
        return self


class ServiceJob(Contract):
    recipe: Literal["browser_scenario"] = "browser_scenario"
    profile: Literal["template09"] = "template09"
    target: Literal["backend/app/main.py"] = "backend/app/main.py"
    scenario: BrowserScenario
    seconds: int = Field(default=120, ge=1, le=120)
    output_bytes: int = Field(default=65536, ge=8192, le=393216)

    @model_validator(mode="after")
    def transport(self) -> "ServiceJob":
        if (
            self.scenario.visual
            and self.output_bytes != 393216
            or not self.scenario.visual
            and self.output_bytes > 65536
        ):
            raise ValueError("Output does not match the admitted protocol")
        return self

    @property
    def fingerprint(self) -> str:
        return str(digest(self.model_dump(mode="json")))

    def validate_candidate(self, checkpoint: object) -> None:
        from buildlens.domain.build_workspace import Checkpoint

        if (
            not isinstance(checkpoint, Checkpoint)
            or not {
                self.target,
                "backend/uv.lock",
                "frontend/package-lock.json",
                "frontend/package.json",
            }
            <= checkpoint.files.keys()
        ):
            raise ValueError("SERVICE_SOURCE_OR_LOCK_MISSING")


class RuntimePropertyBinding(Contract):
    name: str = Field(pattern=r"^[a-z][a-z0-9_.-]{0,79}$")
    input_step: str = Field(min_length=1, max_length=40)
    observed_step: str = Field(min_length=1, max_length=40)
    source_terms: tuple[str, ...] = Field(default=(), max_length=3)
    request_step: str | None = Field(default=None, min_length=1, max_length=40)
    field: Literal["title", "description"] | None = None

    @model_serializer(mode="wrap")
    def legacy_binding(self, handler: object) -> dict[str, object]:
        result = handler(self)  # type: ignore[operator]
        if self.request_step is None:
            result.pop("request_step", None)
            result.pop("field", None)
        return cast(dict[str, object], result)

    @model_validator(mode="after")
    def literal_terms(self) -> "RuntimePropertyBinding":
        if any(not term.isidentifier() or len(term) > 80 for term in self.source_terms):
            raise ValueError("Source terms must be bounded field or symbol identifiers")
        if (self.request_step is None) != (self.field is None):
            raise ValueError("Boundary correlation requires both a request step and field")
        return self


BrowserScenario.model_rebuild()
