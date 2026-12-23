"""Milestone G Stage 36: reusable engineering skills.

Immutable, provider-independent contracts. No FastAPI, SDK, SQLAlchemy or LangGraph types
appear here. A skill is a versioned, declarative procedure that selects registered native
operations and states the evidence needed to finish. It cannot grant access, weaken a Plan
obligation or declare its own checks passed.

Packages follow the portable Agent Skills layout (``SKILL.md`` with YAML front matter plus
optional ``references/``, ``assets/`` and ``scripts/``). A strict companion
``buildlens.skill.json`` (:class:`SkillManifest`, schema version 1) carries the executable
procedure. Without it a package is guidance only. Bundled scripts are always inert: they are
inventoried and excluded from every prompt, model payload and execution path.

Procedure completion (:data:`RunState`) is reported separately from the verification outcome
(:data:`VerificationOutcome`). A completed procedure can report a demonstrated failure.
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Annotated, Final, Literal
from uuid import UUID

from pydantic import AfterValidator, ConfigDict, Field, JsonValue, field_validator, model_validator

from buildlens.domain.build_verification import PropertyClass, VerificationObligation
from buildlens.domain.external import (
    OPERATOR_TRUST,
    Contract,
    ExternalError,
    ImportBudget,
    Json,
    canonical,
    digest,
)

SKILLS_VERSION: Final = "skills.v1"
MANIFEST_SCHEMA: Final = 1
MANIFEST_FILE: Final = "buildlens.skill.json"
INSTRUCTIONS_FILE: Final = "SKILL.md"
RESERVED_NAMESPACE: Final = "builtin"
PROJECT_NAMESPACE: Final = "project"
DEFAULT_SKILL_DIRECTORY: Final = ".agents/skills/"
SNAPSHOT_ARGUMENT: Final = "at_snapshot"
"""Selects which admitted run snapshot scopes a native step (never a new snapshot)."""

MAX_STEPS: Final = 32
"""Expanded steps across the whole dependency closure."""
MAX_DEPTH: Final = 3
"""Root procedure is depth 1; each included dependency adds one level."""
MAX_LOADED_TEXT: Final = 64 * 1024
"""Instructions plus referenced text loaded into a run."""
MAX_DEPENDENCIES: Final = 8
MAX_MANIFEST_BYTES: Final = 64 * 1024
MAX_FRONT_MATTER_BYTES: Final = 16 * 1024
MAX_FRONT_MATTER_DEPTH: Final = 4
MAX_FRONT_MATTER_NODES: Final = 256
MAX_UPLOAD_CHUNKS: Final = 64
UPLOAD_SECONDS: Final = 900
MAX_RUN_SECONDS: Final = 3600
MAX_EVIDENCE_BYTES: Final = 1024 * 1024
MAX_PROVIDER_CALLS: Final = 16

SKILL_IMPORT_BUDGET: Final = ImportBudget()
"""128 files, 8 MiB expanded (and compressed), 256 KiB per instruction file, 50:1 ratio."""

RESERVED_TOOLS: Final[frozenset[str]] = frozenset({"run_test", "git_status", "git_diff"})
"""Native tools a skill can never select: reserved target execution and live reads."""

NESTED_ARCHIVE_SUFFIXES: Final[tuple[str, ...]] = (
    ".zip",
    ".jar",
    ".war",
    ".whl",
    ".egg",
    ".apk",
    ".tar",
    ".tgz",
    ".gz",
    ".bz2",
    ".tbz",
    ".tbz2",
    ".xz",
    ".txz",
    ".lz",
    ".lzma",
    ".zst",
    ".7z",
    ".rar",
    ".cab",
    ".iso",
    ".dmg",
    ".pkg",
    ".deb",
    ".rpm",
    ".ar",
    ".cpio",
    ".z",
)
SCRIPT_SUFFIXES: Final[tuple[str, ...]] = (
    ".sh",
    ".bash",
    ".zsh",
    ".fish",
    ".py",
    ".pyc",
    ".js",
    ".mjs",
    ".cjs",
    ".ts",
    ".rb",
    ".pl",
    ".php",
    ".ps1",
    ".psm1",
    ".bat",
    ".cmd",
    ".exe",
    ".dll",
    ".so",
    ".dylib",
    ".bin",
    ".lua",
    ".go",
    ".rs",
    ".java",
    ".class",
    ".jl",
    ".r",
    ".swift",
    ".kts",
)
SCRIPT_DIRECTORIES: Final[frozenset[str]] = frozenset({"scripts", "hooks", "bin"})
TEXT_SUFFIXES: Final[tuple[str, ...]] = (".md", ".txt", ".json", ".yaml", ".yml", ".csv")
INSTRUCTION_ROLES: Final[frozenset[str]] = frozenset({"instructions", "manifest", "reference"})

TEMPLATE_MARKERS: Final[tuple[str, ...]] = ("{{", "}}", "{%", "%}", "${", "$(", "<%", "%>", "`")
"""Executable template or expression syntax; rejected in every manifest string."""

_SLUG = r"^[a-z0-9]([a-z0-9-]{0,62}[a-z0-9])?$"
_STEP = r"^[a-z][a-z0-9-]{0,47}$"
_FIELD = r"^[a-z_][a-z0-9_]{0,63}$"
_SEMVER = r"^(0|[1-9][0-9]{0,5})\.(0|[1-9][0-9]{0,5})\.(0|[1-9][0-9]{0,5})(-[0-9a-z.-]{1,32})?$"
_SHA64 = r"^[0-9a-f]{64}$"
_CODE = r"^[A-Z][A-Z0-9_]{1,79}$"


def _slug(value: str) -> str:
    if "--" in value:
        raise ValueError("Names cannot contain consecutive hyphens")
    return value


Slug = Annotated[str, Field(pattern=_SLUG), AfterValidator(_slug)]
StepName = Annotated[str, Field(pattern=_STEP)]
FieldName = Annotated[str, Field(pattern=_FIELD)]
Sha64 = Annotated[str, Field(pattern=_SHA64)]
Code = Annotated[str, Field(pattern=_CODE)]

SourceKind = Literal["builtin", "project", "third_party"]
TrustStatus = Literal["quarantined", "approved", "rejected", "revoked"]
TrustDecision = Literal["approved", "guidance_only", "rejected", "revoked", "rolled_back"]
RunState = Literal[
    "ready",
    "waiting_approval",
    "running",
    "completed",
    "failed",
    "blocked",
    "partial",
    "cancelled",
]
TERMINAL_RUN_STATES: Final[frozenset[str]] = frozenset(
    {"completed", "failed", "blocked", "partial", "cancelled"}
)
VerificationOutcome = Literal["passed", "failed", "unverified", "unavailable"]
NativeOutcome = Literal["satisfied", "failed", "unavailable"]
StepStatus = Literal[
    "pending",
    "dispatching",
    "waiting_approval",
    "satisfied",
    "failed",
    "unavailable",
    "blocked",
    "not_taken",
    "cancelled",
]
SETTLED_STEPS: Final[frozenset[str]] = frozenset(
    {"satisfied", "failed", "unavailable", "blocked", "not_taken", "cancelled"}
)
ImportState = Literal["open", "complete", "committed", "rejected", "expired"]
FileRole = Literal["instructions", "manifest", "reference", "asset", "script"]
OriginKind = Literal["builtin", "zip", "github", "project_snapshot"]

OperationKind = Literal["native_tool", "reference", "link", "confirm", "include"]
Capability = Literal[
    "native.snapshot_read",
    "native.analysis",
    "skill.reference",
    "skill.include",
    "approval.disclosure",
    "approval.plan",
    "approval.build",
    "approval.verification",
    "approval.investigation",
    "approval.external",
]
CAPABILITIES: Final[tuple[Capability, ...]] = (
    "native.snapshot_read",
    "native.analysis",
    "skill.reference",
    "skill.include",
    "approval.disclosure",
    "approval.plan",
    "approval.build",
    "approval.verification",
    "approval.investigation",
    "approval.external",
)
LinkKind = Literal["plan", "build", "verification", "investigation", "external"]
InputKind = Literal[
    "string",
    "text",
    "integer",
    "boolean",
    "uuid",
    "snapshot",
    "sha",
    "digest",
    "path",
    "enum",
    "string_list",
    "uuid_list",
]
SkillErrorKind = Literal[
    "invalid",
    "not_found",
    "revision_conflict",
    "stale_authority",
    "unsupported_contract",
    "exhausted_budget",
    "denial",
    "disabled",
    "unavailable",
    "duplicate_intent",
    "terminal_auth_required",
    "audit_unavailable",
]


def skill_error(kind: SkillErrorKind, code: str) -> ExternalError:
    """Stage 36 reuses the Stage 35 typed error (stable code, HTTP-mapped kind)."""
    return ExternalError(kind, code)


def skill_digest(value: object, *, domain: str = SKILLS_VERSION) -> str:
    result: str = digest(value, domain=domain)
    return result


def _no_templates(value: object, where: str = "manifest") -> None:
    """Reject executable templates and expression syntax anywhere in a contract."""
    if isinstance(value, str):
        if any(marker in value for marker in TEMPLATE_MARKERS):
            raise ValueError(f"Executable template syntax is not allowed in {where}")
    elif isinstance(value, dict):
        for key, item in value.items():
            _no_templates(key, where)
            _no_templates(item, where)
    elif isinstance(value, (list, tuple)):
        for item in value:
            _no_templates(item, where)


def safe_package_path(path: str) -> str:
    """A canonical, relative package path. Absolute paths, backslashes, dot segments, control
    characters and empty segments are refused (the archive and tree inspectors call this)."""
    if not path or len(path) > 512 or "\\" in path or "\0" in path or path.startswith("/"):
        raise skill_error("invalid", "SKILL_PATH_UNSAFE")
    if re.match(r"^[A-Za-z]:", path) or any(ord(char) < 32 or ord(char) == 127 for char in path):
        raise skill_error("invalid", "SKILL_PATH_UNSAFE")
    parts = path.split("/")
    if any(part in {"", ".", ".."} for part in parts):
        raise skill_error("invalid", "SKILL_PATH_UNSAFE")
    return path


# ------------------------------------------------------------------ operation registry


class OperationDefinition(Contract):
    """A registered operation. Only these identifiers can appear in a manifest step."""

    id: str = Field(pattern=r"^[a-z][a-z0-9_]*\.[a-z][a-z0-9_]*$")
    kind: OperationKind
    capability: Capability
    description: str = Field(max_length=300)
    tool: str | None = None
    fixed: Json = Field(default_factory=dict)
    """Arguments BuildLens binds itself; a manifest cannot override them."""
    arguments: tuple[FieldName, ...] = ()
    """Argument names a manifest may bind."""
    link: LinkKind | None = None
    remote_observation: bool = False
    """Consumes a remote observation (charged to ``max_provider_calls``)."""

    @model_validator(mode="after")
    def _shape(self) -> OperationDefinition:
        if self.tool in RESERVED_TOOLS:
            raise ValueError("Reserved native tools cannot back a skill operation")
        if (self.kind == "native_tool") != (self.tool is not None):
            raise ValueError("Only native tool operations name a tool")
        if (self.kind == "link") != (self.link is not None):
            raise ValueError("Only link operations name a linked record kind")
        if set(self.fixed) & set(self.arguments):
            raise ValueError("Fixed arguments cannot also be bindable")
        if self.fixed.get("mode") == "hypothesis":
            raise ValueError("Write-capable impact variants are not skill operations")
        return self


def _op(
    ident: str,
    kind: OperationKind,
    capability: Capability,
    description: str,
    *,
    tool: str | None = None,
    fixed: Json | None = None,
    arguments: tuple[str, ...] = (),
    link: LinkKind | None = None,
    remote: bool = False,
) -> OperationDefinition:
    return OperationDefinition(
        id=ident,
        kind=kind,
        capability=capability,
        description=description,
        tool=tool,
        fixed=fixed or {},
        arguments=arguments,
        link=link,
        remote_observation=remote,
    )


OPERATIONS: Final[dict[str, OperationDefinition]] = {
    item.id: item
    for item in (
        _op(
            "source.list_files",
            "native_tool",
            "native.snapshot_read",
            "Page the admitted snapshot inventory.",
            tool="list_files",
            arguments=("prefix", "limit"),
        ),
        _op(
            "source.read_file",
            "native_tool",
            "native.snapshot_read",
            "Read a verified source window.",
            tool="read_file",
            arguments=("locator", "start_line", "lines"),
        ),
        _op(
            "source.search_text",
            "native_tool",
            "native.snapshot_read",
            "Search admitted source literally.",
            tool="search_text",
            arguments=("query", "prefix", "max_files"),
        ),
        _op(
            "symbols.search",
            "native_tool",
            "native.analysis",
            "Resolve declarations by literal name.",
            tool="search_symbols",
            arguments=("name", "exact", "kind", "prefix"),
        ),
        _op(
            "knowledge.retrieve",
            "native_tool",
            "native.analysis",
            "Retrieve published source evidence.",
            tool="retrieve_knowledge",
            arguments=("query", "mode", "locator", "limit"),
        ),
        _op(
            "entity.inspect",
            "native_tool",
            "native.analysis",
            "Open a semantic entity and verified facts.",
            tool="inspect_entity",
            arguments=("key", "limit", "direction"),
        ),
        _op(
            "architecture.query",
            "native_tool",
            "native.analysis",
            "Read scoped architecture relationships or one immutable rule revision.",
            tool="query_architecture",
            arguments=("keys", "view", "rule_version", "relations", "direction", "limit", "depth"),
        ),
        _op(
            "flow.trace",
            "native_tool",
            "native.analysis",
            "Read scoped flow relationships or a bounded trace.",
            tool="trace_flow",
            arguments=("keys", "view", "depth", "relations", "direction", "limit"),
        ),
        _op(
            "impact.compare_snapshots",
            "native_tool",
            "native.analysis",
            "Compare two admitted snapshots through the Impact service.",
            tool="analyze_impact",
            fixed={"mode": "snapshots"},
            arguments=("snapshots", "locators"),
        ),
        _op(
            "impact.entity_exposure",
            "native_tool",
            "native.analysis",
            "Read the exposure of one entity through the Impact service.",
            tool="analyze_impact",
            fixed={"mode": "entity"},
            arguments=("entity", "locators"),
        ),
        _op(
            "impact.retained_report",
            "native_tool",
            "native.analysis",
            "Read a retained confirmed impact report.",
            tool="analyze_impact",
            fixed={"mode": "retained"},
            arguments=("report",),
        ),
        _op(
            "skill.load_reference",
            "reference",
            "skill.reference",
            "Load one referenced package file under the same trust digest.",
            arguments=("path",),
        ),
        _op(
            "skill.include",
            "include",
            "skill.include",
            "Expand a pinned, trusted dependency procedure in place.",
        ),
        _op(
            "disclosure.confirm",
            "confirm",
            "approval.disclosure",
            "Pause until the operator confirms the exact evidence digest to disclose.",
        ),
        _op(
            "plan.link",
            "link",
            "approval.plan",
            "Pause until an approved Plan revision is linked; compile its obligations.",
            link="plan",
        ),
        _op(
            "build.link",
            "link",
            "approval.build",
            "Pause until an authorized Build run is linked and inspect its state.",
            link="build",
        ),
        _op(
            "verification.link",
            "link",
            "approval.verification",
            "Pause until a native verification session is linked; inspect its report.",
            link="verification",
        ),
        _op(
            "investigation.link",
            "link",
            "approval.investigation",
            "Pause until an Investigator run is linked; inspect its qualified report.",
            link="investigation",
        ),
        _op(
            "external.link",
            "link",
            "approval.external",
            "Pause until an approved external read attempt is linked (remote observation).",
            link="external",
            remote=True,
        ),
    )
}
assert not any(item.tool in RESERVED_TOOLS for item in OPERATIONS.values())


def operation(ident: str) -> OperationDefinition:
    found = OPERATIONS.get(ident)
    if found is None:
        raise skill_error("unsupported_contract", "SKILL_OPERATION_UNKNOWN")
    return found


# ------------------------------------------------------------------ manifest contracts

Scalar = str | int | bool


class ValueBinding(Contract):
    value: Scalar | tuple[Scalar, ...]

    @field_validator("value")
    @classmethod
    def _bounded(cls, value: Scalar | tuple[Scalar, ...]) -> Scalar | tuple[Scalar, ...]:
        items = value if isinstance(value, tuple) else (value,)
        if len(items) > 16 or any(isinstance(item, str) and len(item) > 2048 for item in items):
            raise ValueError("Literal argument exceeds its bounds")
        return value


class InputBinding(Contract):
    input: FieldName


class StepBinding(Contract):
    """A typed reference to one top-level scalar field of an earlier step's output. This is
    a lookup, not an expression; nested paths and computation are not supported."""

    step: StepName
    field: FieldName


Binding = ValueBinding | InputBinding | StepBinding


class InputSpec(Contract):
    name: FieldName
    kind: InputKind
    description: str = Field(default="", max_length=300)
    required: bool = True
    max_length: int = Field(default=256, ge=1, le=4096)
    choices: tuple[str, ...] = Field(default=(), max_length=32)
    default: Scalar | None = None

    @model_validator(mode="after")
    def _shape(self) -> InputSpec:
        if (self.kind == "enum") != bool(self.choices):
            raise ValueError("Only enum inputs declare choices")
        if self.default is not None and self.required:
            raise ValueError("A required input has no default")
        return self


class Condition(Contract):
    """A typed branch on a native outcome of an earlier step."""

    step: StepName
    outcome: tuple[NativeOutcome, ...] = Field(min_length=1, max_length=3)


class StepSpec(Contract):
    name: StepName
    operation: str = Field(max_length=80)
    description: str = Field(default="", max_length=300)
    needs: tuple[StepName, ...] = Field(default=(), max_length=8)
    when: Condition | None = None
    arguments: dict[FieldName, Binding] = Field(default_factory=dict, max_length=16)
    expected_outputs: tuple[FieldName, ...] = Field(default=(), max_length=16)
    mandatory: bool = True
    include: Slug | None = None
    """Dependency alias, only for ``skill.include``."""

    @model_validator(mode="after")
    def _shape(self) -> StepSpec:
        if (self.operation == "skill.include") != (self.include is not None):
            raise ValueError("Only skill.include steps name a dependency alias")
        if self.when is not None and self.when.step not in self.needs:
            raise ValueError("A branch condition must name a needed step")
        if len(set(self.needs)) != len(self.needs) or self.name in self.needs:
            raise ValueError("Step dependencies must be unique and not self-referential")
        return self


class ObligationSpec(Contract):
    """An additive verification obligation. It can never replace or weaken a Plan check."""

    id: Annotated[str, Field(pattern=r"^[a-z][a-z0-9-]{0,62}$")]
    property_class: PropertyClass
    property: str = Field(min_length=1, max_length=2000)
    expected: str = Field(default="", max_length=4000)
    target: str = Field(default="", max_length=300)
    setup: str = Field(default="", max_length=4000)
    mandatory: bool = True
    critical: bool = False
    evidence_steps: tuple[StepName, ...] = Field(min_length=1, max_length=8)


class DependencySpec(Contract):
    alias: Slug
    namespace: Slug
    name: Slug
    version: str = Field(pattern=_SEMVER)
    content_digest: Sha64
    """Exact pinned content; mutable names or ranges are not a trust identity."""


class SkillLimits(Contract):
    capabilities: tuple[Capability, ...] = Field(min_length=1, max_length=len(CAPABILITIES))
    max_steps: int = Field(default=MAX_STEPS, ge=1, le=MAX_STEPS)
    max_depth: int = Field(default=MAX_DEPTH, ge=1, le=MAX_DEPTH)
    max_loaded_text_bytes: int = Field(default=MAX_LOADED_TEXT, ge=0, le=MAX_LOADED_TEXT)
    max_seconds: int = Field(default=900, ge=1, le=MAX_RUN_SECONDS)
    max_evidence_bytes: int = Field(default=512 * 1024, ge=1024, le=MAX_EVIDENCE_BYTES)
    max_provider_calls: int = Field(default=0, ge=0, le=MAX_PROVIDER_CALLS)

    @field_validator("capabilities")
    @classmethod
    def _unique(cls, value: tuple[Capability, ...]) -> tuple[Capability, ...]:
        if len(set(value)) != len(value):
            raise ValueError("Capabilities must be unique")
        return tuple(sorted(value))


class StopCondition(Contract):
    """A typed stopping or qualification condition reported with the result."""

    code: Code
    text: str = Field(min_length=1, max_length=400)
    applies: Literal["always", "on_failed", "on_unavailable", "on_partial"] = "always"


class ResultSpec(Contract):
    finding_steps: tuple[StepName, ...] = Field(default=(), max_length=32)
    """Steps whose ``failed`` outcome is reported as a demonstrated finding."""
    next_action: str = Field(default="", max_length=400)
    stop_conditions: tuple[StopCondition, ...] = Field(default=(), max_length=16)


class SkillManifest(Contract):
    """``buildlens.skill.json``, schema version 1. Identity digests are computed by BuildLens
    at import; a manifest cannot assert its own digest, trust, policy or verdict."""

    schema_version: Literal[1]
    namespace: Slug
    name: Slug
    version: str = Field(pattern=_SEMVER)
    title: str = Field(min_length=1, max_length=120)
    inputs: tuple[InputSpec, ...] = Field(default=(), max_length=16)
    steps: tuple[StepSpec, ...] = Field(min_length=1, max_length=MAX_STEPS)
    obligations: tuple[ObligationSpec, ...] = Field(default=(), max_length=32)
    dependencies: tuple[DependencySpec, ...] = Field(default=(), max_length=MAX_DEPENDENCIES)
    limits: SkillLimits
    result: ResultSpec = Field(default_factory=ResultSpec)
    references: tuple[str, ...] = Field(default=(), max_length=32)
    """Package files a run may load on demand (``references/`` or ``assets/`` text only)."""

    @model_validator(mode="after")
    def _structure(self) -> SkillManifest:
        _no_templates(self.model_dump(mode="json"))
        for label, names in (
            ("step", [item.name for item in self.steps]),
            ("input", [item.name for item in self.inputs]),
            ("obligation", [item.id for item in self.obligations]),
            ("dependency", [item.alias for item in self.dependencies]),
            ("reference", list(self.references)),
        ):
            if len(set(names)) != len(names):
                raise ValueError(f"Duplicate {label} identifiers")
        for path in self.references:
            safe_package_path(path)
            if path.split("/", 1)[0] not in {"references", "assets"} or not path.endswith(
                TEXT_SUFFIXES
            ):
                raise ValueError("References must be text files under references/ or assets/")
        return self


class SkillFrontMatter(Contract):
    """Agent Skills ``SKILL.md`` front matter (specification fields only)."""

    name: Slug
    description: str = Field(min_length=1, max_length=1024)
    license: str | None = Field(default=None, max_length=200)
    compatibility: str | None = Field(default=None, max_length=500)
    metadata: dict[Annotated[str, Field(max_length=64)], Annotated[str, Field(max_length=512)]] = (
        Field(default_factory=dict, max_length=32)
    )
    allowed_tools: str | None = Field(default=None, max_length=1024, alias="allowed-tools")
    """Experimental client hint; recorded as a publisher claim and never granted."""

    model_config = ConfigDict(extra="forbid", frozen=True, populate_by_name=True)


# ------------------------------------------------------------------ package screening


class PackageFile(Contract):
    path: str = Field(max_length=512)
    size: int = Field(ge=0)
    digest: Sha64
    role: FileRole
    executable: bool = False
    """Recorded from mode bits or file type. Executable content is never loaded or run."""


class ScreenedPackage(Contract):
    """The outcome of screening an entire package (every file, including secondary
    references) before any description becomes visible."""

    root: Slug
    front_matter: SkillFrontMatter
    manifest: SkillManifest | None
    files: tuple[PackageFile, ...] = Field(min_length=1, max_length=128)
    scripts: tuple[str, ...] = ()
    instructions_bytes: int = Field(ge=0)
    total_bytes: int = Field(ge=0)
    archive_digest: Sha64 | None = None
    content_digest: Sha64

    @staticmethod
    def compute_digest(files: tuple[PackageFile, ...]) -> str:
        return skill_digest(
            sorted([item.path, item.digest, item.role, item.executable] for item in files),
            domain="skill-content.v1",
        )


class Provenance(Contract):
    origin: OriginKind
    publisher_claim: str | None = Field(default=None, max_length=200)
    verified_origin: bool = False
    signer_verification: Literal["unavailable", "verified", "failed"] = "unavailable"
    """Signing is not supported in this deployment; a digest pins content, not the author."""
    details: Json = Field(default_factory=dict)
    """Opaque identifiers and digests only (connection, commit, snapshot, archive digest)."""
    gaps: tuple[str, ...] = ()


class ArtifactRef(Contract):
    """Screened private bytes held in bounded quarantine storage outside every checkout."""

    key: Sha64
    bytes: int = Field(ge=0)
    files: int = Field(ge=0)
    retained: bool = True


class DependencyPin(Contract):
    alias: Slug
    version: UUID
    namespace: Slug
    name: Slug
    semver: str
    content_digest: Sha64
    closure_digest: Sha64
    depth: int = Field(ge=2, le=MAX_DEPTH)


class SkillPackage(Contract):
    id: UUID
    project: UUID
    source: SourceKind
    namespace: Slug
    name: Slug
    current_version: UUID | None = None
    created_at: datetime
    revision: int = Field(default=1, ge=1)

    @model_validator(mode="after")
    def _reserved(self) -> SkillPackage:
        if (self.source == "builtin") != (self.namespace == RESERVED_NAMESPACE):
            raise ValueError("Only built-in packages use the reserved namespace")
        return self


class SkillVersion(Contract):
    id: UUID
    project: UUID
    package: UUID
    source: SourceKind
    namespace: Slug
    name: Slug
    version: str
    title: str
    description: str = Field(max_length=1024)
    manifest: SkillManifest | None
    front_matter: SkillFrontMatter
    content_digest: Sha64
    closure_digest: Sha64
    source_revision: str | None = None
    provenance: Provenance
    license: str | None = None
    files: tuple[PackageFile, ...]
    scripts: tuple[str, ...] = ()
    requested_operations: tuple[str, ...] = ()
    unsupported_steps: tuple[str, ...] = ()
    guidance_only: bool
    dependencies: tuple[DependencyPin, ...] = ()
    artifact: ArtifactRef
    trust_status: TrustStatus = "quarantined"
    previous_version: UUID | None = None
    regression_fixtures: tuple[str, ...] = ()
    created_at: datetime
    revision: int = Field(default=1, ge=1)

    @property
    def qualified_name(self) -> str:
        return f"{self.namespace}/{self.name}"

    @property
    def executable(self) -> bool:
        return (
            self.trust_status == "approved"
            and not self.guidance_only
            and self.manifest is not None
            and not self.unsupported_steps
        )


def closure_digest(content: str, pins: tuple[DependencyPin, ...]) -> str:
    return skill_digest(
        [content, sorted([pin.alias, pin.content_digest, pin.closure_digest] for pin in pins)],
        domain="skill-closure.v1",
    )


class TrustEvent(Contract):
    id: UUID
    project: UUID
    version: UUID
    decision: TrustDecision
    closure_digest: Sha64
    previous_status: TrustStatus
    actor: str
    auth_channel: Literal["terminal"]
    operator_trust: Literal["local_operator_is_project_owner"] = OPERATOR_TRUST
    note: str | None = Field(default=None, max_length=400)
    at: datetime


class ImportSession(Contract):
    id: UUID
    project: UUID
    request_id: UUID
    session_digest: str
    state: ImportState = "open"
    expected_total_bytes: int = Field(ge=1, le=SKILL_IMPORT_BUDGET.aggregate_bytes)
    expected_digest: Sha64
    """SHA-256 of the exact archive bytes."""
    received_bytes: int = Field(default=0, ge=0)
    next_offset: int = Field(default=0, ge=0)
    chunks: int = Field(default=0, ge=0, le=MAX_UPLOAD_CHUNKS)
    publisher_claim: str | None = Field(default=None, max_length=200)
    expires_at: datetime
    committed_version: UUID | None = None
    rejection_reason: Code | None = None
    rejection_digest: Sha64 | None = None
    created_at: datetime
    revision: int = Field(default=1, ge=1)


class SkillAuditEvent(Contract):
    id: UUID
    project: UUID
    at: datetime
    actor: str
    auth_channel: Literal["terminal", "paired_browser", "system"]
    operator_trust: Literal["local_operator_is_project_owner"] = OPERATOR_TRUST
    action: str = Field(pattern=r"^[a-z][a-z0-9_.]{0,79}$")
    subject_kind: Literal["import", "package", "version", "trust", "run", "step", "discovery"]
    subject_id: UUID | None
    decision: Literal["allowed", "denied", "recorded"]
    code: str = Field(pattern=r"^[A-Z0-9_]{1,80}$")
    references: Json = Field(default_factory=dict)
    """Digests, counts and opaque IDs only; never package text, paths of private files or
    remote payloads."""


# ------------------------------------------------------------------ runs


class RunBudget(Contract):
    """The smallest applicable allowance across the procedure and its whole closure."""

    max_steps: int = Field(ge=1, le=MAX_STEPS)
    max_loaded_text_bytes: int = Field(ge=0, le=MAX_LOADED_TEXT)
    max_seconds: int = Field(ge=1, le=MAX_RUN_SECONDS)
    max_evidence_bytes: int = Field(ge=1024, le=MAX_EVIDENCE_BYTES)
    max_provider_calls: int = Field(ge=0, le=MAX_PROVIDER_CALLS)


class RunUsage(Contract):
    steps_executed: int = Field(default=0, ge=0)
    loaded_text_bytes: int = Field(default=0, ge=0)
    evidence_bytes: int = Field(default=0, ge=0)
    provider_calls: int = Field(default=0, ge=0)
    active_seconds: float = Field(default=0, ge=0)


class ResolvedBinding(Contract):
    """A binding after expansion: a literal, a root input or one field of an earlier
    expanded step (by ordinal)."""

    kind: Literal["value", "input", "step"]
    value: Scalar | tuple[Scalar, ...] | None = None
    input: str | None = None
    ordinal: int | None = Field(default=None, ge=0, lt=MAX_STEPS)
    field: str | None = None

    @model_validator(mode="after")
    def _shape(self) -> ResolvedBinding:
        expected = {
            "value": self.value is not None and self.input is None and self.ordinal is None,
            "input": self.input is not None and self.value is None and self.ordinal is None,
            "step": self.ordinal is not None and self.field is not None and self.input is None,
        }
        if not expected[self.kind]:
            raise ValueError("Resolved binding shape does not match its kind")
        return self


class ExpandedStep(Contract):
    """One step of the bounded acyclic graph produced from the procedure and its pins."""

    ordinal: int = Field(ge=0, lt=MAX_STEPS)
    name: str = Field(max_length=160)
    """Qualified as ``alias.step`` inside included dependencies."""
    origin: str = Field(max_length=140)
    """``namespace/name@version`` of the procedure that declared it."""
    depth: int = Field(ge=1, le=MAX_DEPTH)
    operation: str
    capability: Capability
    mandatory: bool
    needs: tuple[int, ...] = ()
    when: tuple[int, tuple[NativeOutcome, ...]] | None = None
    arguments: dict[str, ResolvedBinding] = Field(default_factory=dict)
    expected_outputs: tuple[str, ...] = ()
    available: bool = True
    unavailable_reason: str | None = None


class SkillRunStep(Contract):
    project: UUID
    run: UUID
    ordinal: int = Field(ge=0, lt=MAX_STEPS)
    generation: int = Field(default=0, ge=0)
    spec: ExpandedStep
    status: StepStatus = "pending"
    outcome: NativeOutcome | None = None
    code: str | None = None
    inputs: Json = Field(default_factory=dict)
    """Resolved arguments at admission (scalars only)."""
    pending_native_request_id: UUID | None = None
    dispatch_deadline: float | None = None
    attempt_ref: str | None = None
    result_ref: str | None = None
    output_digest: Sha64 | None = None
    output: Json | None = None
    gaps: tuple[str, ...] = ()
    loaded_ref_ids: tuple[str, ...] = ()
    bytes_loaded: int = Field(default=0, ge=0)
    evidence_bytes: int = Field(default=0, ge=0)
    waiting: Json | None = None
    link: Json | None = None
    updated_at: datetime


class Finding(Contract):
    step: str
    operation: str
    kind: Literal["demonstrated_failure", "missing_evidence", "remote_observation"]
    code: str | None = None
    evidence_ref: str | None = None


class SkillResult(Contract):
    completion: RunState
    verification: VerificationOutcome
    findings: tuple[Finding, ...] = ()
    unmet_obligations: tuple[str, ...] = ()
    next_action: str = ""
    evidence_refs: tuple[str, ...] = ()
    qualifications: tuple[StopCondition, ...] = ()
    digest: Sha64


class PlanBinding(Contract):
    plan: UUID
    revision: UUID
    strategy: str = Field(max_length=120)
    revision_digest: Sha64


class SkillRun(Contract):
    id: UUID
    project: UUID
    request_id: UUID
    version: UUID
    package: UUID
    qualified_name: str
    content_digest: Sha64
    closure_digest: Sha64
    pinned_versions: tuple[UUID, ...]
    """The root version and every dependency version, rechecked on every advance."""
    snapshot: UUID
    snapshots: tuple[UUID, ...] = ()
    authority_digest: Sha64
    inputs: Json = Field(default_factory=dict)
    plan: PlanBinding | None = None
    base_obligations: tuple[VerificationObligation, ...] = ()
    obligations: tuple[VerificationObligation, ...] = ()
    obligation_steps: dict[str, tuple[int, ...]] = Field(default_factory=dict)
    state: RunState = "ready"
    verification_outcome: VerificationOutcome = "unverified"
    code: str | None = None
    budget: RunBudget
    usage: RunUsage = Field(default_factory=RunUsage)
    deadline_epoch: float
    correlation_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    pending_native_request_id: UUID | None = None
    result: SkillResult | None = None
    session_digest: str
    created_at: datetime
    updated_at: datetime
    revision: int = Field(default=1, ge=1)


LINK_FIELDS: Final[dict[str, tuple[str, ...]]] = {
    "plan": ("plan", "revision"),
    "build": ("run",),
    "verification": ("run", "session"),
    "investigation": ("run",),
    "external": ("attempt",),
    "disclosure": (),
}


class StepLink(Contract):
    """Operator input that resumes one paused step: an existing authorized record to inspect,
    or the exact disclosure digest being confirmed."""

    ordinal: int = Field(ge=0, lt=MAX_STEPS)
    kind: Literal["plan", "build", "verification", "investigation", "external", "disclosure"]
    record: dict[FieldName, UUID] = Field(default_factory=dict, max_length=2)
    digest: Sha64 | None = None

    @model_validator(mode="after")
    def _shape(self) -> StepLink:
        if set(self.record) != set(LINK_FIELDS[self.kind]):
            raise ValueError("Link record fields do not match the link kind")
        if (self.kind == "disclosure") != (self.digest is not None):
            raise ValueError("Only a disclosure confirmation carries a digest")
        return self


class StoredResponse(Contract):
    request_id: UUID
    operation: str
    content_hash: str
    response: Json


def bounded_json(value: JsonValue, limit: int) -> int:
    """Canonical byte size of a JSON value (used for evidence accounting)."""
    size = len(canonical(value))
    if size > limit:
        raise skill_error("exhausted_budget", "SKILL_EVIDENCE_BUDGET_EXHAUSTED")
    return size
