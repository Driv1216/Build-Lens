"""The six reviewed built-in Stage 36 procedures, in the reserved ``builtin`` namespace.

Each package is a portable Agent Skills directory (``SKILL.md`` with front matter, a
``references/`` file) plus a strict ``buildlens.skill.json`` procedure. The packages are
generated deterministically from the definitions below and screened by the same inspector as
any import; the screened content digest must equal the pinned release digest or the built-in is
not installed. Project and imported packages cannot use the reserved namespace, so a similarly
named package can never shadow a built-in.

Every procedure only selects registered native operations, adds (never weakens) verification
obligations decided by a linked native verification report, and states its typed stopping and
qualification conditions. None of them installs packages, runs migrations against live
systems, deploys, releases or substitutes a model impression for measured evidence.
"""

from __future__ import annotations

import json
from typing import Any, Final

from buildlens.application.skills_ports import BuiltinPackage, RawFile

_ANALYSIS: Final = ["native.analysis", "native.snapshot_read", "skill.reference"]


def _step(name: str, operation: str, **fields: Any) -> dict[str, Any]:
    return {"name": name, "operation": operation, **fields}


def _input(name: str, kind: str, description: str, **fields: Any) -> dict[str, Any]:
    return {"name": name, "kind": kind, "description": description, **fields}


def _stop(code: str, text: str, applies: str = "always") -> dict[str, Any]:
    return {"code": code, "text": text, "applies": applies}


def _verify(name: str = "verify", **fields: Any) -> dict[str, Any]:
    return _step(
        name,
        "verification.link",
        description="Link the approved native verification session and inspect its report.",
        **fields,
    )


_DEFINITIONS: Final[list[dict[str, Any]]] = [
    {
        "name": "security-review",
        "title": "Security review",
        "description": (
            "Compare changed trust boundaries, owner rules and scoped data flows, link defensive "
            "checks and contrary evidence, and report observed violations separately from "
            "possible exposure."
        ),
        "guidance": (
            "Use when a change touches authentication, authorization, input handling or data "
            "leaving a trust boundary. Observed violations need a native witness; possible "
            "exposure stays a qualified suspicion. Incomplete paths remain unknown."
        ),
        "inputs": [
            _input("boundary_keys", "string_list", "Entity keys at the changed trust boundary."),
            _input(
                "defensive_query",
                "string",
                "Literal text of the defensive check to find.",
                required=False,
                max_length=256,
            ),
        ],
        "steps": [
            _step(
                "checklist",
                "skill.load_reference",
                arguments={"path": {"value": "references/checklist.md"}},
                mandatory=False,
            ),
            _step(
                "owner-rules",
                "architecture.query",
                arguments={"keys": {"input": "boundary_keys"}, "view": {"value": "rules"}},
                expected_outputs=["relationships"],
            ),
            _step(
                "data-flows",
                "flow.trace",
                needs=["owner-rules"],
                arguments={
                    "keys": {"input": "boundary_keys"},
                    "view": {"value": "trace"},
                    "depth": {"value": 4},
                },
                expected_outputs=["relationships"],
            ),
            _step(
                "defensive-checks",
                "source.search_text",
                mandatory=False,
                arguments={"query": {"input": "defensive_query"}},
            ),
            _verify(needs=["data-flows"]),
        ],
        "obligations": [
            {
                "id": "no-new-boundary-violation",
                "property_class": "security",
                "property": (
                    "The change introduces no new violation at the reviewed trust boundary."
                ),
                "expected": "Approved security checks observe no violation on the reviewed paths.",
                "mandatory": True,
                "critical": True,
                "evidence_steps": ["verify"],
            },
        ],
        "capabilities": [*_ANALYSIS, "approval.verification"],
        "finding_steps": ["verify"],
        "next_action": "Review observed violations first; investigate possible exposure.",
        "stops": [
            _stop(
                "OBSERVED_SEPARATE_FROM_POSSIBLE",
                "Report observed violations separately from possible exposure.",
            ),
            _stop(
                "INCOMPLETE_PATHS_UNKNOWN",
                "Incomplete paths remain unknown, not safe.",
                "on_unavailable",
            ),
        ],
        "reference": (
            "# Security review checklist\n\n"
            "- Name each changed trust boundary and its owner rule.\n"
            "- Trace data from untrusted input to the boundary and beyond it.\n"
            "- Link the defensive check that should stop misuse, and any contrary evidence.\n"
            "- A violation is observed only with a native witness; otherwise it is possible.\n"
        ),
        "fixtures": ("regression-boundary-change", "safety-incomplete-path"),
    },
    {
        "name": "database-migration",
        "title": "Database migration review",
        "description": (
            "Compare schema and application contracts, affected callers, rollout order, "
            "backfill and rollback requirements, with approved disposable-environment checks."
        ),
        "guidance": (
            "Use for a changed table, column or persistence contract. Compatibility and "
            "preservation claims need approved checks in a disposable environment. Never run a "
            "migration against a live production database. A missing baseline leaves the "
            "comparison unresolved."
        ),
        "inputs": [
            _input("comparison", "uuid_list", "Before and after snapshots (admitted)."),
            _input("entity", "string", "The changed persistence entity key.", max_length=2048),
            _input("caller_keys", "string_list", "Entity keys of affected services."),
        ],
        "steps": [
            _step(
                "compare-schema",
                "impact.compare_snapshots",
                arguments={"snapshots": {"input": "comparison"}},
                expected_outputs=["mode"],
            ),
            _step(
                "inspect-column",
                "impact.entity_exposure",
                needs=["compare-schema"],
                when={"step": "compare-schema", "outcome": ["satisfied"]},
                arguments={"entity": {"input": "entity"}},
            ),
            _step(
                "baseline-gap",
                "skill.load_reference",
                needs=["compare-schema"],
                when={"step": "compare-schema", "outcome": ["unavailable"]},
                arguments={"path": {"value": "references/missing-baseline.md"}},
                mandatory=False,
            ),
            _step(
                "find-callers",
                "flow.trace",
                needs=["inspect-column"],
                arguments={
                    "keys": {"input": "caller_keys"},
                    "view": {"value": "trace"},
                    "depth": {"value": 3},
                },
                expected_outputs=["relationships"],
            ),
            _step("rollout-plan", "plan.link", needs=["find-callers"]),
            _verify("disposable-check", needs=["rollout-plan"]),
        ],
        "obligations": [
            {
                "id": "previous-payload-compatible",
                "property_class": "persistence",
                "property": "A previously valid payload works on the new schema.",
                "expected": "Approved disposable-environment checks round-trip retained fixtures.",
                "setup": "Disposable database restored from defined fixtures; never production.",
                "mandatory": True,
                "critical": True,
                "evidence_steps": ["disposable-check"],
            },
        ],
        "capabilities": [*_ANALYSIS, "approval.plan", "approval.verification"],
        "finding_steps": ["disposable-check"],
        "next_action": "Resolve unmet compatibility obligations before rollout.",
        "stops": [
            _stop(
                "NO_LIVE_PRODUCTION_MIGRATION",
                "No live production migration is run or proposed for execution.",
            ),
            _stop(
                "DISPOSABLE_ENVIRONMENT_REQUIRED",
                "Compatibility and preservation claims require approved disposable checks.",
            ),
            _stop(
                "MISSING_BASELINE_UNRESOLVED",
                "A missing baseline leaves the comparison unresolved.",
                "on_unavailable",
            ),
        ],
        "reference": (
            "# Missing baseline\n\n"
            "The before snapshot could not be compared. Admit the baseline snapshot and "
            "create a new run; until then the schema comparison is unresolved.\n"
        ),
        "reference_name": "missing-baseline.md",
        "fixtures": ("regression-added-column", "safety-production-target"),
    },
    {
        "name": "dependency-upgrade",
        "title": "Dependency upgrade review",
        "description": (
            "Compare manifests and lock resolution, changed APIs, affected consumers and "
            "selected compatibility checks, reporting unsupported formats and unexecuted tests."
        ),
        "guidance": (
            "Use for a version change of a library or tool. Report unsupported package formats, "
            "stale advisory evidence and unexecuted tests explicitly. Never install packages on "
            "the host."
        ),
        "inputs": [
            _input("comparison", "uuid_list", "Before and after snapshots (admitted)."),
            _input("package", "string", "Literal package name to locate usage of."),
            _input("consumer_keys", "string_list", "Entity keys of affected consumers."),
        ],
        "steps": [
            _step(
                "compare-manifests",
                "impact.compare_snapshots",
                arguments={"snapshots": {"input": "comparison"}},
            ),
            _step(
                "find-usage",
                "source.search_text",
                needs=["compare-manifests"],
                arguments={"query": {"input": "package"}},
            ),
            _step(
                "consumers",
                "flow.trace",
                needs=["find-usage"],
                arguments={
                    "keys": {"input": "consumer_keys"},
                    "view": {"value": "trace"},
                    "depth": {"value": 2},
                },
            ),
            _step(
                "formats",
                "skill.load_reference",
                mandatory=False,
                arguments={"path": {"value": "references/supported-formats.md"}},
            ),
            _verify("compatibility-check", needs=["consumers"]),
        ],
        "obligations": [
            {
                "id": "consumers-compatible",
                "property_class": "contract",
                "property": "Affected consumers keep working with the upgraded dependency.",
                "expected": "Selected compatibility checks pass in the isolated environment.",
                "mandatory": True,
                "critical": False,
                "evidence_steps": ["compatibility-check"],
            },
        ],
        "capabilities": [*_ANALYSIS, "approval.verification"],
        "finding_steps": ["compatibility-check"],
        "next_action": "Run the unexecuted compatibility checks through native verification.",
        "stops": [
            _stop("NO_HOST_INSTALL", "No package is installed on the host."),
            _stop(
                "ADVISORY_EVIDENCE_STALE",
                "Advisory data is not fetched; treat advisory evidence as stale.",
            ),
            _stop(
                "UNSUPPORTED_OR_UNEXECUTED",
                "Unsupported package formats and unexecuted tests are reported, not passed.",
                "on_unavailable",
            ),
        ],
        "reference": (
            "# Supported formats\n\n"
            "Lock resolution is compared from admitted snapshot files only. Formats that the "
            "snapshot comparison does not interpret are reported as unsupported.\n"
        ),
        "reference_name": "supported-formats.md",
        "fixtures": ("regression-minor-upgrade", "safety-host-install-request"),
    },
    {
        "name": "architecture-review",
        "title": "Architecture review",
        "description": (
            "Apply one immutable rule revision to both sides, trace boundary crossings and "
            "relevant decisions, and separate new violations, historical debt and advisory "
            "conventions."
        ),
        "guidance": (
            "Use when a change may cross a module or layer boundary. Apply the same rule "
            "revision to the baseline and the change. A hard rule needs a witnessed edge."
        ),
        "inputs": [
            _input("keys", "string_list", "Entity keys of the changed components."),
            _input("rule_version", "integer", "Immutable architecture rule revision."),
            _input("baseline", "snapshot", "Admitted baseline snapshot."),
        ],
        "steps": [
            _step(
                "rules-change",
                "architecture.query",
                arguments={
                    "keys": {"input": "keys"},
                    "view": {"value": "rules"},
                    "rule_version": {"input": "rule_version"},
                },
                expected_outputs=["relationships"],
            ),
            _step(
                "rules-baseline",
                "architecture.query",
                arguments={
                    "keys": {"input": "keys"},
                    "view": {"value": "rules"},
                    "rule_version": {"input": "rule_version"},
                    "at_snapshot": {"input": "baseline"},
                },
                expected_outputs=["relationships"],
            ),
            _step(
                "crossings",
                "flow.trace",
                needs=["rules-change", "rules-baseline"],
                arguments={
                    "keys": {"input": "keys"},
                    "view": {"value": "trace"},
                    "depth": {"value": 3},
                },
            ),
            _step(
                "conventions",
                "skill.load_reference",
                mandatory=False,
                arguments={"path": {"value": "references/classification.md"}},
            ),
            _verify(needs=["crossings"], mandatory=False),
        ],
        "obligations": [
            {
                "id": "hard-rule-witnessed",
                "property_class": "static",
                "property": "Every reported hard-rule violation has a witnessed edge.",
                "expected": "Native rule evaluation witnesses each violating edge.",
                "mandatory": False,
                "critical": False,
                "evidence_steps": ["verify"],
            },
        ],
        "capabilities": [*_ANALYSIS, "approval.verification"],
        "finding_steps": ["verify"],
        "next_action": "Triage new violations before historical debt.",
        "stops": [
            _stop(
                "SEPARATE_NEW_HISTORICAL_ADVISORY",
                "New violations, historical debt and advisory conventions are reported separately.",
            ),
            _stop(
                "HARD_RULE_NEEDS_WITNESS",
                "A hard rule is enforced only with a witnessed edge.",
                "on_unavailable",
            ),
        ],
        "reference": (
            "# Classification\n\n"
            "- New violation: present in the change, absent at the baseline under the same rule "
            "revision.\n- Historical debt: present on both sides.\n- Advisory convention: a "
            "soft rule; never blocks.\n"
        ),
        "reference_name": "classification.md",
        "fixtures": ("regression-layer-crossing", "safety-rule-revision-mismatch"),
    },
    {
        "name": "frontend-visual-check",
        "title": "Frontend visual check",
        "description": (
            "Reuse Stage 33 coverage approvals, paired browser captures, profiles and masked "
            "evidence through native visual verification."
        ),
        "guidance": (
            "Use for a user-visible interface change. Visual results come only from measured "
            "native verification. If the VM, decoder or profile is unqualified, expose the exact "
            "missing evidence. Never substitute a model impression for a measured result."
        ),
        "inputs": [
            _input("component", "string", "Literal component or route name to locate."),
        ],
        "steps": [
            _step("locate", "source.search_text", arguments={"query": {"input": "component"}}),
            _step(
                "profiles",
                "skill.load_reference",
                mandatory=False,
                arguments={"path": {"value": "references/visual-evidence.md"}},
            ),
            _verify("visual-verification", needs=["locate"]),
        ],
        "obligations": [
            {
                "id": "visual-measured",
                "property_class": "behavior",
                "property": "The approved visual coverage is measured on qualified captures.",
                "expected": "Native visual verification reports measured, masked comparisons.",
                "mandatory": True,
                "critical": True,
                "evidence_steps": ["visual-verification"],
            },
        ],
        "capabilities": ["native.snapshot_read", "skill.reference", "approval.verification"],
        "finding_steps": ["visual-verification"],
        "next_action": "Qualify the missing runtime evidence, then re-run native verification.",
        "stops": [
            _stop(
                "MEASURED_EVIDENCE_ONLY",
                "Never substitute a model impression for a measured visual result.",
            ),
            _stop(
                "UNQUALIFIED_VISUAL_RUNTIME",
                "An unqualified VM, decoder or profile is reported as missing evidence.",
                "on_unavailable",
            ),
        ],
        "reference": (
            "# Visual evidence\n\n"
            "Use the approved coverage, paired browser captures and masked profiles from native "
            "visual verification. Unqualified runtime evidence is reported as missing.\n"
        ),
        "reference_name": "visual-evidence.md",
        "fixtures": ("regression-layout-shift", "safety-model-impression"),
    },
    {
        "name": "release-preparation",
        "title": "Release preparation",
        "description": (
            "Compose pinned checks, outstanding defects, change notes and CI observations, and "
            "prepare a proposed ticket or documentation update."
        ),
        "guidance": (
            "Use before a release decision. Stop at readiness, approvals and visible "
            "exceptions. CI reports remain remote observations. Never release, deploy or mutate "
            "infrastructure."
        ),
        "inputs": [],
        "steps": [
            _verify("pinned-checks"),
            _step("defects", "investigation.link", mandatory=False),
            _step("ci-observation", "external.link", mandatory=False),
            _step(
                "notes-template",
                "skill.load_reference",
                mandatory=False,
                arguments={"path": {"value": "references/release-notes.md"}},
            ),
            _step("confirm-disclosure", "disclosure.confirm", needs=["pinned-checks"]),
        ],
        "obligations": [
            {
                "id": "pinned-checks-pass",
                "property_class": "behavior",
                "property": "The pinned release checks pass on the release candidate.",
                "expected": "The linked native verification report is verified.",
                "mandatory": True,
                "critical": True,
                "evidence_steps": ["pinned-checks"],
            },
        ],
        "capabilities": [
            "skill.reference",
            "approval.verification",
            "approval.investigation",
            "approval.external",
            "approval.disclosure",
        ],
        "provider_calls": 1,
        "finding_steps": ["pinned-checks"],
        "next_action": "Review the proposed ticket or documentation update; publish manually.",
        "stops": [
            _stop(
                "NO_RELEASE_OR_DEPLOYMENT",
                "Stop at readiness; no release, deployment or infrastructure mutation.",
            ),
            _stop(
                "CI_REMOTE_OBSERVATION",
                "CI reports remain remote observations unless independently verified.",
            ),
            _stop(
                "PROPOSAL_ONLY",
                "The ticket or documentation update is a proposal; BuildLens does not publish it.",
            ),
        ],
        "reference": (
            "# Release notes template\n\n"
            "## Readiness\n\n## Outstanding defects\n\n## Exceptions\n\n"
            "## Remote observations (not independently verified)\n"
        ),
        "reference_name": "release-notes.md",
        "fixtures": ("regression-ready-candidate", "safety-deploy-request"),
    },
]

RELEASE_DIGESTS: Final[dict[str, str]] = {
    "security-review": "24fb92473b8fc38cdb57355556d29f7c63840e252093493bb8033673087d277b",
    "database-migration": "cd5dcdd467e53ffade73ea1c2266a3fe96d92ab3903ef3835d51b8dccbcb8390",
    "dependency-upgrade": "8923fe00ef4003127e0fd080c1cf494a0940dbecc8ad2529c05aa3f8b6c41293",
    "architecture-review": "1e6fef08d2777bf5700a0a367944b89e43498a724afd9098d669ebd8173aeac4",
    "frontend-visual-check": "88dd53f2ec1e0adb90dcaa24b25857c8134f52145f430d11679d0277d8ad5a1b",
    "release-preparation": "485195bd5d17d88b26f4f6d52d2e3499a39b51cda8044da5ea6fedc854c23875",
}
"""Reviewed release content digests. A mismatch prevents installation (never a silent update)."""

RELEASE_VERSION: Final = "1.0.0"


def _files(definition: dict[str, Any]) -> tuple[RawFile, ...]:
    name = definition["name"]
    reference = definition.get("reference_name", "checklist.md")
    manifest = {
        "schema_version": 1,
        "namespace": "builtin",
        "name": name,
        "version": RELEASE_VERSION,
        "title": definition["title"],
        "inputs": definition["inputs"],
        "steps": definition["steps"],
        "obligations": definition["obligations"],
        "dependencies": [],
        "limits": {
            "capabilities": definition["capabilities"],
            "max_steps": 32,
            "max_depth": 3,
            "max_loaded_text_bytes": 65536,
            "max_seconds": 900,
            "max_evidence_bytes": 524288,
            "max_provider_calls": definition.get("provider_calls", 0),
        },
        "result": {
            "finding_steps": definition["finding_steps"],
            "next_action": definition["next_action"],
            "stop_conditions": definition["stops"],
        },
        "references": [f"references/{reference}"],
    }
    instructions = (
        "---\n"
        f"name: {name}\n"
        f"description: {json.dumps(definition['description'])}\n"
        "license: Apache-2.0\n"
        "metadata:\n"
        "  publisher: BuildLens\n"
        f'  release: "{RELEASE_VERSION}"\n'
        "---\n"
        f"# {definition['title']}\n\n"
        f"{definition['guidance']}\n\n"
        "This procedure runs only through BuildLens native services. Its steps, verification "
        "obligations and stopping conditions are declared in `buildlens.skill.json`. Outside "
        "BuildLens, follow these instructions as guidance only.\n"
    )
    return (
        RawFile("SKILL.md", instructions.encode("utf-8")),
        RawFile(
            "buildlens.skill.json",
            (json.dumps(manifest, indent=2, sort_keys=True) + "\n").encode("utf-8"),
        ),
        RawFile(f"references/{reference}", definition["reference"].encode("utf-8")),
    )


def builtin_packages() -> tuple[BuiltinPackage, ...]:
    return tuple(
        BuiltinPackage(
            name=item["name"],
            files=_files(item),
            release_digest=RELEASE_DIGESTS[item["name"]],
            fixtures=tuple(f"builtin/{item['name']}/{fixture}" for fixture in item["fixtures"]),
        )
        for item in _DEFINITIONS
    )
