"""CI execution boundary for GitHub Actions dispatch and failed-job reruns.

GitHub reruns retain the original actor's privileges and may run dependent jobs; review and
workflow completion events can launch privileged follow-up jobs. Only an owner-reviewed,
revision-bound profile on a protected immutable tag with isolated runners and no production
secrets, cloud identity, privileged follow-up or deploy path can be admitted. A post-send check
only detects drift: a mismatched run SHA or attempt suspends the operation for investigation.
"""

from __future__ import annotations

import re
from typing import Final

from pydantic import JsonValue

from buildlens.domain.external import CIExecutionProfile, ConnectionRecord, Json

PRIVILEGED_DOWNSTREAM: Final[frozenset[str]] = frozenset(
    {
        "workflow_run",
        "deployment",
        "deployment_status",
        "release",
        "registry_package",
        "push",
        "pull_request_target",
        "repository_dispatch",
        "check_suite",
        "page_build",
    }
)
REVIEWABLE_DOWNSTREAM: Final[frozenset[str]] = frozenset(
    {
        "check_run",
        "workflow_job",
        "pull_request_review",
        "pull_request_review_comment",
        "issue_comment",
        "status",
    }
)
_INPUT_NAME = re.compile(r"^[a-z][a-z0-9_-]{0,63}$")
_DEPLOY_COMMANDS = re.compile(
    r"(^|\s)(/deploy|/merge|/approve|/lgtm|/ship|/release|/rollout|/promote|/automerge|"
    r"bors r\+|bors merge|@dependabot (merge|squash and merge|rebase)|@mergifyio|"
    r"/retest-all|/run-deploy|/terraform apply|/atlantis apply|atlantis apply)\b",
    re.IGNORECASE | re.MULTILINE,
)


def profile_reasons(profile: CIExecutionProfile, connection: ConnectionRecord) -> list[str]:
    """Static admission checks for an owner-proposed profile."""
    reasons: set[str] = set()
    if connection.provider != "github_actions":
        reasons.add("CI_CONNECTION_PROVIDER_MISMATCH")
    if connection.project != profile.project or connection.id != profile.connection:
        reasons.add("CI_CONNECTION_SCOPE_MISMATCH")
    if connection.resource.lower() != profile.repository.lower():
        reasons.add("CI_REPOSITORY_NOT_APPROVED")
    if profile.production_secrets:
        reasons.add("CI_PRODUCTION_SECRETS")
    if profile.cloud_identity:
        reasons.add("CI_CLOUD_IDENTITY")
    if profile.privileged_followup:
        reasons.add("CI_PRIVILEGED_FOLLOWUP")
    if profile.deploy_path:
        reasons.add("CI_DEPLOY_PATH")
    if profile.token_permissions.get("id-token", "none") != "none":
        reasons.add("CI_OIDC_IDENTITY")
    if any(
        value != "none"
        for key, value in profile.token_permissions.items()
        if key in {"deployments", "packages", "actions", "administration", "environments"}
    ):
        reasons.add("CI_PRIVILEGED_TOKEN_SCOPE")
    privileged = sorted(set(profile.downstream_events) & PRIVILEGED_DOWNSTREAM)
    if privileged:
        reasons.add("CI_PRIVILEGED_DOWNSTREAM_EVENT")
    unknown = set(profile.downstream_events) - PRIVILEGED_DOWNSTREAM - REVIEWABLE_DOWNSTREAM
    if unknown:
        reasons.add("CI_UNKNOWN_DOWNSTREAM_AUTOMATION")
    if profile.downstream_events and not profile.downstream_reviewed:
        reasons.add("CI_DOWNSTREAM_UNREVIEWED")
    if len(profile.job_graph) > profile.limits.max_jobs:
        reasons.add("CI_JOB_GRAPH_EXCEEDS_LIMIT")
    if len(set(profile.job_graph)) != len(profile.job_graph):
        reasons.add("CI_JOB_GRAPH_DUPLICATE")
    for name in profile.allowed_inputs:
        if not _INPUT_NAME.fullmatch(name):
            reasons.add("CI_INPUT_NAME_INVALID")
    for spec in profile.allowed_inputs.values():
        if spec.kind == "choice" and not spec.choices:
            reasons.add("CI_INPUT_CHOICES_MISSING")
    pinned = [item.uses for item in (*profile.actions, *profile.reusable_workflows)]
    if len(set(pinned)) != len(pinned):
        reasons.add("CI_DUPLICATE_PIN")
    return sorted(reasons)


def input_reasons(profile: CIExecutionProfile, inputs: JsonValue) -> list[str]:
    if inputs is None:
        return []
    if not isinstance(inputs, dict):
        return ["CI_INPUTS_NOT_OBJECT"]
    reasons: set[str] = set()
    for name, value in inputs.items():
        spec = profile.allowed_inputs.get(name)
        if spec is None:
            reasons.add("CI_INPUT_NOT_ALLOWED")
            continue
        if spec.kind == "boolean":
            if value not in {"true", "false"}:
                reasons.add("CI_INPUT_TYPE_MISMATCH")
        elif not isinstance(value, str) or len(value) > spec.max_length:
            reasons.add("CI_INPUT_TYPE_MISMATCH")
        elif spec.kind == "choice" and value not in spec.choices:
            reasons.add("CI_INPUT_CHOICE_INVALID")
        elif _DEPLOY_COMMANDS.search(value):
            reasons.add("CI_INPUT_DEPLOYMENT_COMMAND")
    return sorted(reasons)


def run_reasons(profile: CIExecutionProfile, observed: Json) -> list[str]:
    """Post-dispatch drift detection over an observed run (never a preflight guarantee)."""
    reasons: set[str] = set()
    if observed.get("head_sha") != profile.resolved_commit:
        reasons.add("CI_RUN_SHA_MISMATCH")
    path = observed.get("path")
    if isinstance(path, str) and path.split("@", 1)[0] != profile.workflow_path:
        reasons.add("CI_RUN_WORKFLOW_MISMATCH")
    attempt = observed.get("run_attempt")
    if attempt is not None and (
        not isinstance(attempt, int) or attempt < 1 or attempt > 1 + profile.limits.max_reruns
    ):
        reasons.add("CI_RUN_ATTEMPT_UNEXPECTED")
    jobs = observed.get("jobs")
    if isinstance(jobs, list):
        names = {job for job in jobs if isinstance(job, str)}
        if not names <= set(profile.job_graph):
            reasons.add("CI_UNDECLARED_JOB")
    return sorted(reasons)


def deployment_command_reasons(text: str) -> list[str]:
    """Outbound comments and tickets can trigger downstream automation."""
    return ["DEPLOYMENT_COMMAND_IN_CONTENT"] if _DEPLOY_COMMANDS.search(text) else []
