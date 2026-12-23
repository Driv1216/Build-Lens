"""Six reviewed provider contracts over the guarded transport and permit port.

Every adapter builds envelopes and evaluates responses purely, so deterministic contract tests
run offline against a counting transport double. Curated operation descriptions (not server
catalog text) are used for selection. Result fields are allowlisted; everything else is dropped.

* GitHub: MCP reads (pull request, changed files with the 3,000-file cap reported as a gap,
  reviews, selected content, ``get_me``); a native REST review with an explicit ``COMMENT`` or
  ``REQUEST_CHANGES`` event against an exact commit (never approve, merge or pending).
* GitHub Actions: REST workflow, runs, run and jobs; dispatch and failed-job rerun only under an
  approved CI execution profile, with post-dispatch SHA and attempt checks.
* Jira: REST project, issue and transitions; create, comment and expected-status transition.
* Confluence: REST v2 space, page and versions; versioned update of a simple page.
* Grafana Cloud: dashboards and alert summary for one folder and time range (read only).
* Google Cloud: MCP ``list_instances`` for one project and zone (name, status, machine type).

Adaptation: Jira and Confluence use reviewed native REST adapters (selected before preview)
because they guard expected status/version and return verifiable receipts; Atlassian MCP tenant
catalog validation is deferred. Grafana Cloud uses its read-only HTTP API with folder-scoped
endpoints rather than arbitrary query channels.
"""

from __future__ import annotations

import html
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Final, Literal, cast
from urllib.parse import quote

from pydantic import JsonValue

from buildlens.application.external_ports import (
    CheckResult,
    DiscoveryPage,
    ReconcileResult,
    RemoteCheck,
    RemoteReconciliation,
    SubjectCheck,
    WireResponse,
)
from buildlens.domain.external import (
    ArgumentSpec,
    ConnectionRecord,
    ExternalAttempt,
    ExternalEffectResult,
    ExternalError,
    ExternalLimits,
    ExternalReadResult,
    ExternalRequestEnvelope,
    Json,
    OperationSpec,
    Provider,
    ProviderProfile,
    canonical,
    digest,
)
from buildlens.infrastructure import external_mcp as mcp

Extract = Callable[[JsonValue, Json, ExternalLimits], tuple[list[JsonValue], list[str], str | None]]
EffectFn = Callable[[WireResponse, Json], ExternalEffectResult]
Builder = Callable[[ConnectionRecord, Json], object]
GITHUB_API: Final = "https://api.github.com"
GITHUB_MCP: Final = "https://api.githubcopilot.com"
GCP_COMPUTE: Final = "https://compute.googleapis.com"
_GITHUB_HEADERS: Final = (
    ("accept", "application/vnd.github+json"),
    ("x-github-api-version", "2022-11-28"),
)
_JSON_HEADERS: Final = (("accept", "application/json"),)
_TEXT_LIMIT: Final = 4000


def _now() -> datetime:
    return datetime.now(UTC)


def _segment(value: object) -> str:
    text = str(value)
    if not text or text in {".", ".."} or "/" in text or "\\" in text:
        raise ExternalError("invalid", "EXTERNAL_PATH_SEGMENT_INVALID")
    return quote(text, safe="")


def _owner_repo(connection: ConnectionRecord) -> tuple[str, str]:
    owner, _, repo = connection.resource.partition("/")
    return _segment(owner), _segment(repo)


def pick(value: JsonValue, path: str) -> JsonValue:
    current = value
    for part in path.split("."):
        if not isinstance(current, dict):
            return None
        current = current.get(part)
    return current


def project(value: JsonValue, fields: tuple[str, ...]) -> Json:
    """Allowlisted projection. Strings are bounded; nested containers are dropped."""
    out: Json = {}
    for name in fields:
        item = pick(value, name)
        if item is None:
            continue
        if isinstance(item, str):
            out[name] = item[:_TEXT_LIMIT]
        elif isinstance(item, bool | int | float):
            out[name] = item
        elif isinstance(item, list) and all(isinstance(entry, str) for entry in item):
            out[name] = [entry[:200] for entry in item[:50] if isinstance(entry, str)]
    return out


def _status_failure(response: WireResponse) -> ExternalEffectResult:
    if response.status in {401, 403}:
        return ExternalEffectResult(state="provider_rejection", code="PROVIDER_DENIED")
    if 300 <= response.status < 400:
        return ExternalEffectResult(state="provider_rejection", code="REDIRECT_NOT_FOLLOWED")
    if response.status == 404:
        return ExternalEffectResult(state="provider_rejection", code="TARGET_NOT_FOUND")
    if response.status == 409:
        return ExternalEffectResult(state="provider_rejection", code="REVISION_CONFLICT")
    if response.status in {400, 422}:
        return ExternalEffectResult(state="provider_rejection", code="VALIDATION_FAILED")
    if response.status == 429:
        return ExternalEffectResult(state="provider_rejection", code="RATE_LIMITED")
    # 5xx and anything unexpected: the provider may have applied the effect.
    return ExternalEffectResult(state="delivery_unknown", code="PROVIDER_UNCERTAIN")


def _age_seconds(attempt: ExternalAttempt) -> float:
    return (_now() - (attempt.observed_at or attempt.updated_at)).total_seconds()


def _not_seen(attempt: ExternalAttempt, quiet_seconds: float, code: str) -> ReconcileResult:
    if _age_seconds(attempt) > quiet_seconds:
        return ReconcileResult("confirmed_not_delivered", 0, code)
    return ReconcileResult("pending", 0, "EVENTUAL_CONSISTENCY_WINDOW")


def _items(key: str | None, fields: tuple[str, ...]) -> Extract:
    def extract(
        value: JsonValue, arguments: Json, limits: ExternalLimits
    ) -> tuple[list[JsonValue], list[str], str | None]:
        rows = pick(value, key) if key else value
        if isinstance(rows, dict):
            rows = [rows]
        if not isinstance(rows, list):
            raise ValueError("Unexpected result shape")
        return [project(row, fields) for row in rows if isinstance(row, dict)], [], None

    return extract


@dataclass(frozen=True)
class Route:
    spec: OperationSpec
    method: Literal["GET", "POST", "PUT", "PATCH"] = "GET"
    path: Callable[[ConnectionRecord, Json], str] | None = None
    query: Callable[[ConnectionRecord, Json], tuple[tuple[str, str], ...]] | None = None
    body: Builder | None = None
    tool: Callable[[ConnectionRecord, Json], Json] | None = None
    extract: Extract | None = None
    effect: EffectFn | None = None
    origin: str | None = None
    headers: tuple[tuple[str, str], ...] = _JSON_HEADERS
    scheme: Literal["bearer", "basic"] = "bearer"
    precondition: Callable[[ConnectionRecord, Json], RemoteCheck] | None = None
    postcondition: Callable[[ConnectionRecord, Json, ExternalEffectResult], RemoteCheck | None] | (
        None
    ) = None
    reconcile: Callable[[ConnectionRecord, Json, ExternalAttempt], RemoteReconciliation] | None = (
        None
    )


@dataclass
class Adapter:
    """Generic reviewed adapter over a fixed operation table."""

    profile: ProviderProfile
    routes: Mapping[str, Route]
    subjects: Callable[[Adapter, ConnectionRecord], tuple[SubjectCheck, ...]]
    rest_scheme: Literal["bearer", "basic"] = "bearer"
    rest_headers: tuple[tuple[str, str], ...] = _JSON_HEADERS

    # -------------------------------------------------------------- envelopes

    def rest(
        self,
        connection: ConnectionRecord,
        operation: str,
        method: Literal["GET", "POST", "PUT", "PATCH"],
        path: str,
        *,
        query: tuple[tuple[str, str], ...] = (),
        body: JsonValue = None,
        origin: str | None = None,
        kind: Literal["read", "mutation", "discovery"] = "read",
        headers: tuple[tuple[str, str], ...] | None = None,
        credential: bool = True,
    ) -> ExternalRequestEnvelope:
        base = headers if headers is not None else self.rest_headers
        if body is not None:
            base = (*base, ("content-type", "application/json"))
        return ExternalRequestEnvelope(
            project=connection.project,
            connection=connection.id,
            grant_generation=connection.grant_generation,
            provider=connection.provider,
            operation=operation,
            effect="remote_mutation"
            if kind == "mutation"
            else ("discovery" if kind == "discovery" else "remote_read"),
            kind=kind,
            method=method,
            origin=origin or connection.origin,
            path=path,
            query=query,
            headers=tuple(base),
            credential_header="authorization" if credential else None,
            credential_scheme=self.rest_scheme,
            resource=connection.resource,
            body=body,
        )

    def envelope(
        self, connection: ConnectionRecord, operation: OperationSpec, arguments: Json
    ) -> ExternalRequestEnvelope:
        route = self.routes.get(operation.name)
        if route is None or route.spec != operation:
            raise ExternalError("unsupported_contract", "EXTERNAL_OPERATION_UNMAPPED")
        kind: Literal["read", "mutation"] = (
            "mutation" if operation.effect == "remote_mutation" else "read"
        )
        if operation.protocol == "mcp":
            assert route.tool is not None
            return mcp.envelope(
                connection,
                self.profile,
                "tools/call",
                {"name": operation.remote_name, "arguments": route.tool(connection, arguments)},
                operation=operation.name,
                effect=operation.effect,
                kind=kind,
            )
        assert route.path is not None
        body = route.body(connection, arguments) if route.body else None
        return self.rest(
            connection,
            operation.name,
            route.method,
            route.path(connection, arguments),
            query=route.query(connection, arguments) if route.query else (),
            body=_json(body),
            origin=route.origin,
            kind=kind,
            headers=route.headers,
        )

    # ----------------------------------------------------------- interpretation

    def interpret_read(
        self,
        operation: OperationSpec,
        response: WireResponse,
        limits: ExternalLimits,
        arguments: Json,
    ) -> ExternalReadResult:
        route = self.routes[operation.name]
        gaps: list[str] = []
        if operation.protocol == "mcp":
            try:
                value, is_error, wire_gaps = mcp.tool_payload(response)
            except mcp.McpWireError as error:
                outcome: Literal["denied", "unavailable"] = (
                    "denied" if error.code in {"DENIED", "AUTH_CHALLENGE"} else "unavailable"
                )
                return ExternalReadResult(
                    outcome=outcome,
                    operation=operation.name,
                    code=error.code
                    if error.code in {"JSON_RPC_ERROR", "MALFORMED_RESPONSE"}
                    else "PROVIDER_REJECTION",
                )
            if is_error:
                return ExternalReadResult(
                    outcome="unavailable",
                    operation=operation.name,
                    code="TOOL_ERROR",
                    gaps=tuple(wire_gaps),
                )
            gaps.extend(wire_gaps)
        else:
            if response.status in {401, 403}:
                return ExternalReadResult(
                    outcome="denied", operation=operation.name, code="PROVIDER_DENIED"
                )
            if response.status != 200:
                return ExternalReadResult(
                    outcome="unavailable", operation=operation.name, code="PROVIDER_REJECTION"
                )
            value = response.body
            if value is None:
                return ExternalReadResult(
                    outcome="unavailable", operation=operation.name, code="MALFORMED_RESPONSE"
                )
        assert route.extract is not None
        try:
            rows, more, continuation = route.extract(value, arguments, limits)
        except (ValueError, TypeError, LookupError):
            return ExternalReadResult(
                outcome="unavailable", operation=operation.name, code="MALFORMED_RESPONSE"
            )
        gaps.extend(more)
        items: list[Json] = [row for row in rows if isinstance(row, dict)]
        size = 0
        kept: list[Json] = []
        for row in items:
            size += len(canonical(row))
            if size > operation.max_result_bytes:
                gaps.append("RESULT_BYTES_TRUNCATED")
                break
            kept.append(row)
        outcome_value: Literal["empty", "partial", "complete"] = (
            "empty" if not kept else "partial" if gaps or continuation else "complete"
        )
        return ExternalReadResult(
            outcome=outcome_value,
            operation=operation.name,
            items=tuple(kept),
            gaps=tuple(sorted(set(gaps))),
            continuation=continuation,
            bytes_observed=response.bytes_read,
            result_digest=digest(kept, domain="external-result.v1"),
        )

    def interpret_effect(
        self, operation: OperationSpec, response: WireResponse, arguments: Json
    ) -> ExternalEffectResult:
        route = self.routes[operation.name]
        assert route.effect is not None
        return route.effect(response, arguments)

    # ---------------------------------------------------------------- checks

    def precondition(
        self, connection: ConnectionRecord, operation: OperationSpec, arguments: Json
    ) -> RemoteCheck | None:
        route = self.routes[operation.name]
        return route.precondition(connection, arguments) if route.precondition else None

    def postcondition(
        self,
        connection: ConnectionRecord,
        operation: OperationSpec,
        arguments: Json,
        effect: ExternalEffectResult,
    ) -> RemoteCheck | None:
        route = self.routes[operation.name]
        return route.postcondition(connection, arguments, effect) if route.postcondition else None

    def reconciliation(
        self,
        connection: ConnectionRecord,
        operation: OperationSpec,
        arguments: Json,
        attempt: ExternalAttempt,
    ) -> RemoteReconciliation | None:
        route = self.routes[operation.name]
        return route.reconcile(connection, arguments, attempt) if route.reconcile else None

    def subject_checks(self, connection: ConnectionRecord) -> tuple[SubjectCheck, ...]:
        return self.subjects(self, connection)

    # --------------------------------------------------------------- discovery

    def discovery(
        self, connection: ConnectionRecord, cursor: str | None, page: int, stage: str
    ) -> ExternalRequestEnvelope | None:
        if connection.protocol != "mcp":
            return None
        method = {
            "discover": "server/discover",
            "tools": "tools/list",
            "resources": "resources/list",
            "prompts": "prompts/list",
        }.get(stage)
        if method is None:
            return None
        params: Json = {"cursor": cursor} if cursor else {}
        return mcp.envelope(
            connection,
            self.profile,
            method,
            params,
            operation=f"{connection.provider}.discovery",
            effect="discovery",
            kind="discovery",
        )

    def parse_discovery(self, response: WireResponse, stage: str) -> DiscoveryPage:
        try:
            if stage == "discover":
                return mcp.parse_discover(response)
            return mcp.parse_list(response, stage)
        except mcp.McpWireError as error:
            raise ExternalError("unsupported_contract", "MCP_" + error.code) from None

    def discovery_stages(self, connection: ConnectionRecord, capabilities: Json) -> tuple[str, ...]:
        return tuple(stage for stage in ("tools", "resources", "prompts") if stage in capabilities)


def _json(value: object) -> JsonValue:
    if value is None or isinstance(value, str | int | float | bool | list | dict):
        return cast(JsonValue, value)
    raise ExternalError("invalid", "EXTERNAL_BODY_NOT_JSON")


def _spec(
    name: str,
    provider: Provider,
    protocol: Literal["mcp", "rest"],
    effect: Literal["remote_read", "remote_mutation"],
    remote: str,
    description: str,
    arguments: tuple[ArgumentSpec, ...] = (),
    **options: object,
) -> OperationSpec:
    return cast(
        OperationSpec,
        OperationSpec.model_validate(
            {
                "name": name,
                "provider": provider,
                "protocol": protocol,
                "effect": effect,
                "remote_name": remote,
                "description": description,
                "arguments": [item.model_dump() for item in arguments],
                **options,
            }
        ),
    )


def _arg(name: str, kind: str, **options: object) -> ArgumentSpec:
    return cast(ArgumentSpec, ArgumentSpec.model_validate({"name": name, "kind": kind, **options}))


PR_NUMBER = _arg("pull_number", "integer", minimum=1, maximum=10**9)
SHA = _arg("commit_id", "sha", max_length=40)
RUN_ID = _arg("run_id", "integer", minimum=1, maximum=10**15)
WORKFLOW = _arg(
    "workflow", "string", injected=True, pattern=r"[A-Za-z0-9_.-]+\.ya?ml", max_length=128
)
EXPECTED_COMMIT = _arg("expected_commit", "sha", injected=True, max_length=40)
CORRELATION = _arg("correlation", "string", injected=True, pattern=r"[0-9a-f]{24}", max_length=24)
ISSUE_KEY = _arg("issue_key", "string", pattern=r"[A-Z][A-Z0-9_]{1,30}-[0-9]{1,9}", max_length=48)
PAGE_ID = _arg("page_id", "string", pattern=r"[0-9]{1,20}", max_length=20)
ISO = r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(\.[0-9]{1,6})?Z"


# =============================================================== GitHub (MCP + REST)


def _github() -> Adapter:
    def tool(
        method: str, **extra: Callable[[Json], JsonValue]
    ) -> Callable[[ConnectionRecord, Json], Json]:
        def build(connection: ConnectionRecord, arguments: Json) -> Json:
            owner, _, repo = connection.resource.partition("/")
            data: Json = {
                "method": method,
                "owner": owner,
                "repo": repo,
                "pullNumber": arguments["pull_number"],
            }
            for key, getter in extra.items():
                value = getter(arguments)
                if value is not None:
                    data[key] = value
            return data

        return build

    pr_fields = (
        "number",
        "state",
        "title",
        "draft",
        "merged",
        "head.sha",
        "head.ref",
        "base.sha",
        "base.ref",
        "changed_files",
        "additions",
        "deletions",
        "user.login",
    )
    file_fields = (
        "filename",
        "status",
        "additions",
        "deletions",
        "changes",
        "previous_filename",
        "sha",
    )

    def files(
        value: JsonValue, arguments: Json, limits: ExternalLimits
    ) -> tuple[list[JsonValue], list[str], str | None]:
        rows = value if isinstance(value, list) else pick(value, "files")
        if not isinstance(rows, list):
            raise ValueError("files")
        page = arguments.get("page", 1)
        page = page if isinstance(page, int) else 1
        gaps: list[str] = []
        continuation = str(page + 1) if len(rows) >= 100 else None
        if page * 100 >= limits.github_file_list_cap:
            # GitHub lists at most 3,000 files for a pull request; later files are a gap.
            gaps.append("GITHUB_FILE_LIST_CAP_REACHED")
            continuation = None
        return (
            [project(row, file_fields) for row in rows if isinstance(row, dict)],
            gaps,
            (continuation),
        )

    def content(
        value: JsonValue, arguments: Json, limits: ExternalLimits
    ) -> tuple[list[JsonValue], list[str], str | None]:
        if isinstance(value, dict) and "text" in value:
            text = value.get("text")
            return (
                [{"path": arguments.get("path"), "text": str(text)[:_TEXT_LIMIT]}],
                (
                    ["CONTENT_TRUNCATED"]
                    if isinstance(text, str) and len(text) > _TEXT_LIMIT
                    else []
                ),
                None,
            )
        return _items(None, ("name", "path", "sha", "size", "type"))(value, arguments, limits)

    specs = {
        "github.pull_request": _spec(
            "github.pull_request",
            "github",
            "mcp",
            "remote_read",
            "pull_request_read",
            "Read one pull request in the approved repository: state, title, head and base.",
            (PR_NUMBER,),
            result_fields=pr_fields,
            safe_retry=True,
            permission_group="github_read",
        ),
        "github.pull_request_files": _spec(
            "github.pull_request_files",
            "github",
            "mcp",
            "remote_read",
            "pull_request_read",
            "List changed files of one pull request (GitHub caps the list at 3,000 files).",
            (PR_NUMBER, _arg("page", "integer", required=False, minimum=1, maximum=30)),
            result_fields=file_fields,
            safe_retry=True,
            permission_group="github_read",
        ),
        "github.reviews": _spec(
            "github.reviews",
            "github",
            "mcp",
            "remote_read",
            "pull_request_read",
            "List reviews of one pull request.",
            (PR_NUMBER,),
            result_fields=("id", "state", "commit_id", "user.login", "submitted_at"),
            safe_retry=True,
            permission_group="github_read",
        ),
        "github.file_contents": _spec(
            "github.file_contents",
            "github",
            "mcp",
            "remote_read",
            "get_file_contents",
            "Read one file at an exact commit of the approved repository.",
            (
                _arg("path", "path", max_length=1024, outbound_content=True),
                _arg("ref", "sha", max_length=40),
            ),
            safe_retry=True,
            permission_group="github_read",
        ),
        "github.me": _spec(
            "github.me",
            "github",
            "mcp",
            "remote_read",
            "get_me",
            "Identify the authenticated GitHub user behind the MCP consent.",
            result_fields=("login", "id"),
            safe_retry=True,
            permission_group="github_read",
        ),
        "github.create_review": _spec(
            "github.create_review",
            "github",
            "rest",
            "remote_mutation",
            "POST /repos/{owner}/{repo}/pulls/{pull_number}/reviews",
            "Publish one review (COMMENT or REQUEST_CHANGES) against an explicit commit.",
            (
                PR_NUMBER,
                SHA,
                _arg("event", "enum", choices=("COMMENT", "REQUEST_CHANGES")),
                _arg("body", "text", max_length=65_536, outbound_content=True),
            ),
            target_fields=("pull_number",),
            revision_field="commit_id",
            reconciliation="remote_id",
            permission_group="github_review",
        ),
    }

    def pull(
        connection: ConnectionRecord, number: JsonValue, operation: str
    ) -> ExternalRequestEnvelope:
        owner, repo = _owner_repo(connection)
        return adapter.rest(
            connection,
            operation,
            "GET",
            f"/repos/{owner}/{repo}/pulls/{_segment(number)}",
            origin=GITHUB_API,
            headers=_GITHUB_HEADERS,
        )

    def head_check(connection: ConnectionRecord, arguments: Json) -> RemoteCheck:
        def evaluate(response: WireResponse) -> CheckResult:
            body = response.body
            if response.status != 200 or not isinstance(body, dict):
                return CheckResult(False, "PULL_REQUEST_UNAVAILABLE")
            if pick(body, "state") != "open":
                return CheckResult(False, "PULL_REQUEST_NOT_OPEN")
            full = pick(body, "base.repo.full_name")
            if not isinstance(full, str) or full.lower() != connection.resource.lower():
                return CheckResult(False, "PULL_REQUEST_REPOSITORY_MISMATCH")
            if pick(body, "head.sha") != arguments.get("commit_id"):
                return CheckResult(False, "PULL_REQUEST_HEAD_MOVED")
            return CheckResult(True, "HEAD_MATCHES")

        return RemoteCheck(
            pull(connection, arguments["pull_number"], "github.create_review"), evaluate
        )

    def review_effect(response: WireResponse, arguments: Json) -> ExternalEffectResult:
        if response.status != 200:
            return _status_failure(response)
        body = response.body
        if not isinstance(body, dict) or not isinstance(body.get("id"), int):
            return ExternalEffectResult(state="malformed_response", code="MALFORMED_RESPONSE")
        state = body.get("state")
        if state not in {"COMMENTED", "CHANGES_REQUESTED"}:
            # Never a pending or approving review: anything else is an uncertain outcome.
            return ExternalEffectResult(state="malformed_response", code="REVIEW_STATE_UNEXPECTED")
        return ExternalEffectResult(
            state="succeeded",
            remote_ids={"review_id": body["id"]},
            observed={"state": state, "commit_id": body.get("commit_id")},
        )

    def post_head(
        connection: ConnectionRecord, arguments: Json, effect: ExternalEffectResult
    ) -> RemoteCheck:
        def evaluate(response: WireResponse) -> CheckResult:
            head = pick(response.body, "head.sha") if response.status == 200 else None
            if head == arguments.get("commit_id"):
                return CheckResult(True, "HEAD_UNCHANGED")
            # A concurrent push: published against an older revision; never republished.
            return CheckResult(
                False,
                "REVIEW_RACE_HEAD_MOVED",
                {
                    "published_against_older_revision": True,
                    "current_head": head if isinstance(head, str) else None,
                },
            )

        return RemoteCheck(
            pull(connection, arguments["pull_number"], "github.create_review"), evaluate
        )

    def reconcile_review(
        connection: ConnectionRecord, arguments: Json, attempt: ExternalAttempt
    ) -> RemoteReconciliation:
        owner, repo = _owner_repo(connection)
        expected = "COMMENTED" if arguments.get("event") == "COMMENT" else "CHANGES_REQUESTED"

        def evaluate(response: WireResponse) -> ReconcileResult:
            rows = response.body
            if response.status != 200 or not isinstance(rows, list):
                return ReconcileResult("ambiguous", 0, "REVIEWS_UNAVAILABLE")
            matches = [
                row
                for row in rows
                if isinstance(row, dict)
                and row.get("commit_id") == arguments.get("commit_id")
                and row.get("state") == expected
                and row.get("body") == arguments.get("body")
            ]
            if len(matches) == 1 and isinstance(matches[0].get("id"), int):
                return ReconcileResult(
                    "confirmed_delivered",
                    1,
                    "REVIEW_MATCHED",
                    remote_id=str(matches[0]["id"]),
                    remote_ids={"review_id": matches[0]["id"]},
                )
            if len(matches) > 1:
                return ReconcileResult("ambiguous", len(matches), "MULTIPLE_CANDIDATES")
            if len(rows) >= 100:
                return ReconcileResult("ambiguous", 0, "REVIEW_LIST_INCOMPLETE")
            return _not_seen(attempt, 120, "REVIEW_NOT_FOUND")

        return RemoteReconciliation(
            adapter.rest(
                connection,
                "github.create_review",
                "GET",
                f"/repos/{owner}/{repo}/pulls/{_segment(arguments['pull_number'])}/reviews",
                query=(("per_page", "100"),),
                origin=GITHUB_API,
                headers=_GITHUB_HEADERS,
            ),
            evaluate,
        )

    routes = {
        "github.pull_request": Route(
            specs["github.pull_request"], tool=tool("get"), extract=_items(None, pr_fields)
        ),
        "github.pull_request_files": Route(
            specs["github.pull_request_files"],
            tool=tool("get_files", page=lambda a: a.get("page", 1), perPage=lambda a: 100),
            extract=files,
        ),
        "github.reviews": Route(
            specs["github.reviews"],
            tool=tool("get_reviews"),
            extract=_items(None, ("id", "state", "commit_id", "user.login", "submitted_at")),
        ),
        "github.file_contents": Route(
            specs["github.file_contents"],
            tool=lambda connection, arguments: {
                "owner": connection.resource.partition("/")[0],
                "repo": connection.resource.partition("/")[2],
                "path": arguments["path"],
                "ref": arguments["ref"],
            },
            extract=content,
        ),
        "github.me": Route(
            specs["github.me"],
            tool=lambda connection, arguments: {},
            extract=_items(None, ("login", "id")),
        ),
        "github.create_review": Route(
            specs["github.create_review"],
            method="POST",
            path=lambda connection, arguments: "/repos/{}/{}/pulls/{}/reviews".format(
                *_owner_repo(connection), _segment(arguments["pull_number"])
            ),
            body=lambda connection, arguments: {
                "commit_id": arguments["commit_id"],
                "event": arguments["event"],
                "body": arguments["body"],
            },
            effect=review_effect,
            origin=GITHUB_API,
            headers=_GITHUB_HEADERS,
            precondition=head_check,
            postcondition=post_head,
            reconcile=reconcile_review,
        ),
    }
    profile = ProviderProfile(
        provider="github",
        title="GitHub",
        protocols=("mcp", "rest"),
        default_origins=(GITHUB_API, GITHUB_MCP),
        audience=GITHUB_MCP + "/mcp/",
        scopes=("read:user", "repo"),
        permission_groups=("github_read", "github_review"),
        operations=tuple(specs.values()),
        mcp_path="/mcp/",
    )
    adapter = Adapter(profile, routes, _github_subjects, rest_headers=_GITHUB_HEADERS)
    return adapter


def _installation_check(adapter: Adapter, connection: ConnectionRecord) -> RemoteCheck:
    def evaluate(response: WireResponse) -> CheckResult:
        body = response.body
        if response.status != 200 or not isinstance(body, dict):
            return CheckResult(False, "INSTALLATION_UNVERIFIED")
        if body.get("repository_selection") != "selected":
            return CheckResult(False, "INSTALLATION_NOT_RESTRICTED_TO_SELECTED_REPOSITORIES")
        rows = body.get("repositories")
        names = (
            sorted(
                str(row.get("full_name")).lower()
                for row in rows or []
                if isinstance(row, dict) and isinstance(row.get("full_name"), str)
            )
            if isinstance(rows, list)
            else []
        )
        if connection.resource.lower() not in names:
            return CheckResult(False, "INSTALLATION_REPOSITORY_NOT_GRANTED")
        return CheckResult(
            True,
            "INSTALLATION_VERIFIED",
            {
                "subject": "github-installation:" + digest(names, domain="gh-installation.v1")[:24],
                "repositories": len(names),
            },
        )

    return RemoteCheck(
        adapter.rest(
            connection,
            f"{connection.provider}.subject",
            "GET",
            "/installation/repositories",
            query=(("per_page", "100"),),
            origin=GITHUB_API,
            kind="discovery",
            headers=_GITHUB_HEADERS,
        ),
        evaluate,
    )


def _github_subjects(adapter: Adapter, connection: ConnectionRecord) -> tuple[SubjectCheck, ...]:
    checks: list[SubjectCheck] = []
    if connection.installation_credential_ref is not None:
        checks.append(SubjectCheck("installation", _installation_check(adapter, connection)))
    me = adapter.profile.operation("github.me")

    def evaluate(response: WireResponse) -> CheckResult:
        result = adapter.interpret_read(me, response, ExternalLimits(), {})
        login = result.items[0].get("login") if result.items else None
        if result.outcome not in {"complete", "partial"} or not isinstance(login, str):
            return CheckResult(False, "GITHUB_USER_UNVERIFIED")
        return CheckResult(True, "GITHUB_USER_VERIFIED", {"subject": "github-user:" + login})

    checks.append(
        SubjectCheck(
            "primary",
            RemoteCheck(adapter.envelope(connection, me, {}), evaluate),
            catalog_tool="get_me",
        )
    )
    return tuple(checks)


# ===================================================================== GitHub Actions


def _actions() -> Adapter:
    run_fields = (
        "id",
        "name",
        "head_sha",
        "status",
        "conclusion",
        "run_attempt",
        "event",
        "path",
        "created_at",
    )
    job_fields = ("id", "name", "status", "conclusion", "run_attempt", "head_sha")
    specs = {
        "github_actions.workflow": _spec(
            "github_actions.workflow",
            "github_actions",
            "rest",
            "remote_read",
            "GET /repos/{owner}/{repo}/actions/workflows/{workflow}",
            "Read one workflow definition record.",
            (_arg("workflow_file", "string", pattern=r"[A-Za-z0-9_.-]+\.ya?ml", max_length=128),),
            result_fields=("id", "name", "path", "state"),
            safe_retry=True,
            permission_group="actions_read",
        ),
        "github_actions.runs": _spec(
            "github_actions.runs",
            "github_actions",
            "rest",
            "remote_read",
            "GET /repos/{owner}/{repo}/actions/workflows/{workflow}/runs",
            "List recent runs of one workflow.",
            (
                _arg("workflow_file", "string", pattern=r"[A-Za-z0-9_.-]+\.ya?ml", max_length=128),
                _arg("page", "integer", required=False, minimum=1, maximum=10),
            ),
            result_fields=run_fields,
            safe_retry=True,
            permission_group="actions_read",
        ),
        "github_actions.run": _spec(
            "github_actions.run",
            "github_actions",
            "rest",
            "remote_read",
            "GET /repos/{owner}/{repo}/actions/runs/{run_id}",
            "Read one workflow run.",
            (RUN_ID,),
            result_fields=run_fields,
            safe_retry=True,
            permission_group="actions_read",
        ),
        "github_actions.jobs": _spec(
            "github_actions.jobs",
            "github_actions",
            "rest",
            "remote_read",
            "GET /repos/{owner}/{repo}/actions/runs/{run_id}/attempts/{attempt}/jobs",
            "List jobs of one run attempt (screened summaries only).",
            (RUN_ID, _arg("attempt", "integer", minimum=1, maximum=10)),
            result_fields=job_fields,
            safe_retry=True,
            permission_group="actions_read",
        ),
        "github_actions.dispatch": _spec(
            "github_actions.dispatch",
            "github_actions",
            "rest",
            "remote_mutation",
            "POST /repos/{owner}/{repo}/actions/workflows/{workflow}/dispatches",
            "Dispatch the reviewed test workflow on its protected tag.",
            (
                _arg("inputs", "object", required=False, max_length=8192),
                WORKFLOW,
                _arg(
                    "ref",
                    "string",
                    injected=True,
                    max_length=200,
                    pattern=r"[A-Za-z0-9_./-]{1,200}",
                ),
                EXPECTED_COMMIT,
            ),
            target_fields=("workflow",),
            reconciliation="remote_id",
            requires_ci_profile=True,
            permission_group="actions_dispatch",
        ),
        "github_actions.rerun_failed": _spec(
            "github_actions.rerun_failed",
            "github_actions",
            "rest",
            "remote_mutation",
            "POST /repos/{owner}/{repo}/actions/runs/{run_id}/rerun-failed-jobs",
            "Rerun failed jobs of one run of the reviewed workflow (original actor privileges).",
            (
                RUN_ID,
                _arg("expected_attempt", "integer", minimum=1, maximum=10),
                WORKFLOW,
                EXPECTED_COMMIT,
                _arg("max_attempt", "integer", injected=True, minimum=1, maximum=10),
            ),
            target_fields=("run_id",),
            revision_field="expected_attempt",
            reconciliation="revision",
            requires_ci_profile=True,
            permission_group="actions_dispatch",
        ),
    }

    def repo_path(connection: ConnectionRecord, suffix: str) -> str:
        owner, repo = _owner_repo(connection)
        return f"/repos/{owner}/{repo}{suffix}"

    def get(
        connection: ConnectionRecord,
        operation: str,
        suffix: str,
        query: tuple[tuple[str, str], ...] = (),
    ) -> ExternalRequestEnvelope:
        return adapter.rest(
            connection,
            operation,
            "GET",
            repo_path(connection, suffix),
            query=query,
            origin=GITHUB_API,
            headers=_GITHUB_HEADERS,
        )

    def run_view(body: JsonValue) -> Json:
        return project(
            body, ("id", "head_sha", "path", "run_attempt", "event", "status", "conclusion")
        )

    def tag_check(connection: ConnectionRecord, arguments: Json) -> RemoteCheck:
        def evaluate(response: WireResponse) -> CheckResult:
            body = response.body
            if response.status != 200 or not isinstance(body, dict):
                return CheckResult(False, "CI_TAG_UNAVAILABLE")
            if pick(body, "object.type") != "commit":
                return CheckResult(False, "CI_TAG_NOT_LIGHTWEIGHT_COMMIT")
            if pick(body, "object.sha") != arguments.get("expected_commit"):
                return CheckResult(False, "CI_TAG_MOVED")
            return CheckResult(True, "CI_TAG_MATCHES")

        return RemoteCheck(
            get(
                connection,
                "github_actions.dispatch",
                f"/git/ref/tags/{quote(str(arguments['ref']), safe='/')}",
            ),
            evaluate,
        )

    def dispatch_effect(response: WireResponse, arguments: Json) -> ExternalEffectResult:
        if response.status == 204:
            return ExternalEffectResult(
                state="succeeded", observed={"gaps": ["RUN_ID_UNAVAILABLE"]}
            )
        if response.status != 200:
            return _status_failure(response)
        run = pick(response.body, "workflow_run_id")
        if not isinstance(run, int):
            return ExternalEffectResult(state="malformed_response", code="MALFORMED_RESPONSE")
        return ExternalEffectResult(state="succeeded", remote_ids={"run_id": run})

    def observe_run(
        connection: ConnectionRecord, arguments: Json, effect: ExternalEffectResult
    ) -> RemoteCheck | None:
        run = effect.remote_ids.get("run_id") or arguments.get("run_id")
        if not isinstance(run, int):
            return None

        def evaluate(response: WireResponse) -> CheckResult:
            if response.status != 200 or not isinstance(response.body, dict):
                return CheckResult(False, "CI_RUN_UNOBSERVED")
            view = run_view(response.body)
            expected = arguments.get("expected_attempt")
            if isinstance(expected, int) and view.get("run_attempt") != expected + 1:
                return CheckResult(False, "CI_RERUN_ATTEMPT_UNEXPECTED", {"run": view})
            return CheckResult(True, "CI_RUN_OBSERVED", {"run": view})

        return RemoteCheck(get(connection, "github_actions.run", f"/actions/runs/{run}"), evaluate)

    def reconcile_dispatch(
        connection: ConnectionRecord, arguments: Json, attempt: ExternalAttempt
    ) -> RemoteReconciliation:
        since = (attempt.updated_at - timedelta(seconds=10)).isoformat()

        def evaluate(response: WireResponse) -> ReconcileResult:
            rows = pick(response.body, "workflow_runs") if response.status == 200 else None
            if not isinstance(rows, list):
                return ReconcileResult("ambiguous", 0, "RUNS_UNAVAILABLE")
            matches = [
                row
                for row in rows
                if isinstance(row, dict)
                and row.get("head_sha") == arguments.get("expected_commit")
                and row.get("event") == "workflow_dispatch"
                and isinstance(row.get("created_at"), str)
                and row["created_at"] >= since[:19]
            ]
            if len(matches) == 1 and isinstance(matches[0].get("id"), int):
                return ReconcileResult(
                    "confirmed_delivered",
                    1,
                    "RUN_MATCHED",
                    remote_id=str(matches[0]["id"]),
                    remote_ids={"run_id": matches[0]["id"]},
                )
            if matches:
                return ReconcileResult("ambiguous", len(matches), "MULTIPLE_CANDIDATES")
            return _not_seen(attempt, 300, "RUN_NOT_FOUND")

        return RemoteReconciliation(
            get(
                connection,
                "github_actions.runs",
                f"/actions/workflows/{_segment(arguments['workflow'])}/runs",
                (
                    ("event", "workflow_dispatch"),
                    ("head_sha", str(arguments["expected_commit"])),
                    ("per_page", "20"),
                ),
            ),
            evaluate,
        )

    def rerun_check(connection: ConnectionRecord, arguments: Json) -> RemoteCheck:
        def evaluate(response: WireResponse) -> CheckResult:
            body = response.body
            if response.status != 200 or not isinstance(body, dict):
                return CheckResult(False, "CI_RUN_UNAVAILABLE")
            path = body.get("path")
            if body.get("head_sha") != arguments.get("expected_commit"):
                return CheckResult(False, "CI_RUN_SHA_MISMATCH")
            if not isinstance(path, str) or path.split("@", 1)[0].rsplit("/", 1)[-1] != (
                arguments.get("workflow")
            ):
                return CheckResult(False, "CI_RUN_WORKFLOW_MISMATCH")
            if body.get("status") != "completed" or body.get("conclusion") != "failure":
                return CheckResult(False, "CI_RUN_NOT_FAILED")
            attempt = body.get("run_attempt")
            maximum = arguments.get("max_attempt")
            if attempt != arguments.get("expected_attempt"):
                return CheckResult(False, "CI_RUN_ATTEMPT_CHANGED")
            if not isinstance(attempt, int) or not isinstance(maximum, int) or attempt >= maximum:
                return CheckResult(False, "CI_RERUN_LIMIT_REACHED")
            return CheckResult(True, "CI_RUN_RERUNNABLE")

        return RemoteCheck(
            get(connection, "github_actions.run", f"/actions/runs/{arguments['run_id']}"), evaluate
        )

    def rerun_effect(response: WireResponse, arguments: Json) -> ExternalEffectResult:
        if response.status == 201:
            return ExternalEffectResult(state="succeeded")
        return _status_failure(response)

    def reconcile_rerun(
        connection: ConnectionRecord, arguments: Json, attempt: ExternalAttempt
    ) -> RemoteReconciliation:
        def evaluate(response: WireResponse) -> ReconcileResult:
            body = response.body
            if response.status != 200 or not isinstance(body, dict):
                return ReconcileResult("ambiguous", 0, "RUN_UNAVAILABLE")
            value = body.get("run_attempt")
            expected = arguments.get("expected_attempt")
            if isinstance(value, int) and isinstance(expected, int) and value > expected:
                return ReconcileResult(
                    "confirmed_delivered", 1, "RERUN_OBSERVED", revision=str(value)
                )
            if value == expected and body.get("status") == "completed":
                return _not_seen(attempt, 300, "RERUN_NOT_STARTED")
            return ReconcileResult("pending", 0, "RUN_STATE_TRANSITIONAL")

        return RemoteReconciliation(
            get(connection, "github_actions.run", f"/actions/runs/{arguments['run_id']}"),
            evaluate,
        )

    routes = {
        "github_actions.workflow": Route(
            specs["github_actions.workflow"],
            path=lambda c, a: repo_path(c, f"/actions/workflows/{_segment(a['workflow_file'])}"),
            extract=_items(None, ("id", "name", "path", "state")),
            origin=GITHUB_API,
            headers=_GITHUB_HEADERS,
        ),
        "github_actions.runs": Route(
            specs["github_actions.runs"],
            path=lambda c, a: repo_path(
                c, f"/actions/workflows/{_segment(a['workflow_file'])}/runs"
            ),
            query=lambda c, a: (("page", str(a.get("page", 1))), ("per_page", "20")),
            extract=_items("workflow_runs", run_fields),
            origin=GITHUB_API,
            headers=_GITHUB_HEADERS,
        ),
        "github_actions.run": Route(
            specs["github_actions.run"],
            path=lambda c, a: repo_path(c, f"/actions/runs/{a['run_id']}"),
            extract=_items(None, run_fields),
            origin=GITHUB_API,
            headers=_GITHUB_HEADERS,
        ),
        "github_actions.jobs": Route(
            specs["github_actions.jobs"],
            path=lambda c, a: repo_path(
                c, f"/actions/runs/{a['run_id']}/attempts/{a['attempt']}/jobs"
            ),
            query=lambda c, a: (("per_page", "100"),),
            extract=_items("jobs", job_fields),
            origin=GITHUB_API,
            headers=_GITHUB_HEADERS,
        ),
        "github_actions.dispatch": Route(
            specs["github_actions.dispatch"],
            method="POST",
            path=lambda c, a: repo_path(
                c, f"/actions/workflows/{_segment(a['workflow'])}/dispatches"
            ),
            body=lambda c, a: {
                "ref": a["ref"],
                "inputs": a.get("inputs") or {},
                "return_run_details": True,
            },
            effect=dispatch_effect,
            origin=GITHUB_API,
            headers=_GITHUB_HEADERS,
            precondition=tag_check,
            postcondition=observe_run,
            reconcile=reconcile_dispatch,
        ),
        "github_actions.rerun_failed": Route(
            specs["github_actions.rerun_failed"],
            method="POST",
            path=lambda c, a: repo_path(c, f"/actions/runs/{a['run_id']}/rerun-failed-jobs"),
            body=lambda c, a: {"enable_debug_logging": False},
            effect=rerun_effect,
            origin=GITHUB_API,
            headers=_GITHUB_HEADERS,
            precondition=rerun_check,
            postcondition=observe_run,
            reconcile=reconcile_rerun,
        ),
    }
    profile = ProviderProfile(
        provider="github_actions",
        title="GitHub Actions",
        protocols=("rest",),
        default_origins=(GITHUB_API,),
        audience=GITHUB_API,
        scopes=("actions:write", "contents:read", "metadata:read"),
        permission_groups=("actions_read", "actions_dispatch"),
        operations=tuple(specs.values()),
    )
    adapter = Adapter(
        profile,
        routes,
        lambda a, c: (SubjectCheck("primary", _installation_check(a, c)),),
        rest_headers=_GITHUB_HEADERS,
    )
    return adapter


# ============================================================================ Jira


def _adf(text: str) -> Json:
    paragraphs: list[JsonValue] = [
        {"type": "paragraph", "content": [{"type": "text", "text": line}]}
        for line in text.split("\n")
        if line.strip()
    ]
    return {"type": "doc", "version": 1, "content": paragraphs}


def _jira() -> Adapter:
    issue_fields = (
        "key",
        "id",
        "fields.summary",
        "fields.status.name",
        "fields.issuetype.name",
        "fields.project.key",
        "fields.updated",
    )
    specs = {
        "jira.project": _spec(
            "jira.project",
            "jira",
            "rest",
            "remote_read",
            "GET /rest/api/3/project/{key}",
            "Read the approved Jira project.",
            (),
            result_fields=("id", "key", "name", "projectTypeKey"),
            safe_retry=True,
            permission_group="jira",
        ),
        "jira.issue": _spec(
            "jira.issue",
            "jira",
            "rest",
            "remote_read",
            "GET /rest/api/3/issue/{key}",
            "Read one issue's summary and state in the approved project.",
            (ISSUE_KEY,),
            result_fields=issue_fields,
            safe_retry=True,
            permission_group="jira",
        ),
        "jira.transitions": _spec(
            "jira.transitions",
            "jira",
            "rest",
            "remote_read",
            "GET /rest/api/3/issue/{key}/transitions",
            "List valid transitions of one issue.",
            (ISSUE_KEY,),
            result_fields=("id", "name", "to.name"),
            safe_retry=True,
            permission_group="jira",
        ),
        "jira.create_issue": _spec(
            "jira.create_issue",
            "jira",
            "rest",
            "remote_mutation",
            "POST /rest/api/3/issue",
            "Create one issue in the approved project.",
            (
                _arg("summary", "text", max_length=255, outbound_content=True),
                _arg(
                    "description", "text", required=False, max_length=32_000, outbound_content=True
                ),
                _arg("issue_type", "enum", choices=("Task", "Bug", "Story")),
                CORRELATION,
            ),
            target_fields=("correlation",),
            reconciliation="correlation",
            permission_group="jira",
        ),
        "jira.add_comment": _spec(
            "jira.add_comment",
            "jira",
            "rest",
            "remote_mutation",
            "POST /rest/api/3/issue/{key}/comment",
            "Add one comment to an issue.",
            (
                ISSUE_KEY,
                _arg("body", "text", max_length=32_000, outbound_content=True),
                CORRELATION,
            ),
            target_fields=("issue_key",),
            reconciliation="correlation",
            permission_group="jira",
        ),
        "jira.transition": _spec(
            "jira.transition",
            "jira",
            "rest",
            "remote_mutation",
            "POST /rest/api/3/issue/{key}/transitions",
            "Perform one allowed transition from an expected status.",
            (
                ISSUE_KEY,
                _arg("transition_id", "string", pattern=r"[0-9]{1,10}", max_length=10),
                _arg("expected_status", "string", max_length=80),
                _arg("target_status", "string", max_length=80),
            ),
            target_fields=("issue_key",),
            revision_field="expected_status",
            reconciliation="revision",
            permission_group="jira",
        ),
    }

    def issue_path(connection: ConnectionRecord, arguments: Json, suffix: str = "") -> str:
        key = str(arguments["issue_key"])
        if not key.startswith(connection.resource + "-"):
            raise ExternalError("denial", "EXTERNAL_ISSUE_OUTSIDE_PROJECT")
        return f"/rest/api/3/issue/{_segment(key)}{suffix}"

    def get(
        connection: ConnectionRecord,
        operation: str,
        path: str,
        query: tuple[tuple[str, str], ...] = (),
    ) -> ExternalRequestEnvelope:
        return adapter.rest(connection, operation, "GET", path, query=query)

    def project_check(connection: ConnectionRecord, arguments: Json) -> RemoteCheck:
        def evaluate(response: WireResponse) -> CheckResult:
            ok = response.status == 200 and pick(response.body, "key") == connection.resource
            return CheckResult(ok, "PROJECT_PRESENT" if ok else "PROJECT_UNAVAILABLE")

        return RemoteCheck(
            get(connection, "jira.project", f"/rest/api/3/project/{_segment(connection.resource)}"),
            evaluate,
        )

    def issue_check(connection: ConnectionRecord, arguments: Json) -> RemoteCheck:
        def evaluate(response: WireResponse) -> CheckResult:
            ok = (
                response.status == 200
                and pick(response.body, "fields.project.key") == connection.resource
            )
            return CheckResult(ok, "ISSUE_IN_PROJECT" if ok else "ISSUE_UNAVAILABLE")

        return RemoteCheck(
            get(
                connection,
                "jira.issue",
                issue_path(connection, arguments),
                (("fields", "project"),),
            ),
            evaluate,
        )

    def transition_check(connection: ConnectionRecord, arguments: Json) -> RemoteCheck:
        def evaluate(response: WireResponse) -> CheckResult:
            body = response.body
            if response.status != 200 or not isinstance(body, dict):
                return CheckResult(False, "ISSUE_UNAVAILABLE")
            if pick(body, "fields.project.key") != connection.resource:
                return CheckResult(False, "ISSUE_OUTSIDE_PROJECT")
            if pick(body, "fields.status.name") != arguments.get("expected_status"):
                return CheckResult(False, "ISSUE_STATUS_CHANGED")
            transitions = body.get("transitions")
            allowed = isinstance(transitions, list) and any(
                isinstance(item, dict)
                and str(item.get("id")) == arguments.get("transition_id")
                and pick(item, "to.name") == arguments.get("target_status")
                for item in transitions
            )
            return CheckResult(
                allowed, "TRANSITION_ALLOWED" if allowed else "TRANSITION_NOT_AVAILABLE"
            )

        return RemoteCheck(
            get(
                connection,
                "jira.issue",
                issue_path(connection, arguments),
                (("expand", "transitions"), ("fields", "status,project")),
            ),
            evaluate,
        )

    def created(response: WireResponse, arguments: Json) -> ExternalEffectResult:
        if response.status != 201:
            return _status_failure(response)
        key, ident = pick(response.body, "key"), pick(response.body, "id")
        if not isinstance(key, str) or not isinstance(ident, str):
            return ExternalEffectResult(state="malformed_response", code="MALFORMED_RESPONSE")
        return ExternalEffectResult(
            state="succeeded", remote_ids={"issue_id": ident, "issue_key": key}
        )

    def commented(response: WireResponse, arguments: Json) -> ExternalEffectResult:
        if response.status != 201:
            return _status_failure(response)
        ident = pick(response.body, "id")
        if not isinstance(ident, str):
            return ExternalEffectResult(state="malformed_response", code="MALFORMED_RESPONSE")
        return ExternalEffectResult(state="succeeded", remote_ids={"comment_id": ident})

    def transitioned(response: WireResponse, arguments: Json) -> ExternalEffectResult:
        if response.status == 204:
            return ExternalEffectResult(state="succeeded")
        return _status_failure(response)

    def reconcile_issue(
        connection: ConnectionRecord, arguments: Json, attempt: ExternalAttempt
    ) -> RemoteReconciliation:
        label = "buildlens-" + str(arguments["correlation"])

        def evaluate(response: WireResponse) -> ReconcileResult:
            rows = pick(response.body, "issues") if response.status == 200 else None
            if not isinstance(rows, list):
                return ReconcileResult("ambiguous", 0, "SEARCH_UNAVAILABLE")
            if len(rows) == 1 and isinstance(rows[0], dict):
                return ReconcileResult(
                    "confirmed_delivered",
                    1,
                    "CORRELATION_MATCHED",
                    remote_id=str(rows[0].get("key")),
                    remote_ids={"issue_key": rows[0].get("key"), "issue_id": rows[0].get("id")},
                )
            if rows:
                return ReconcileResult("ambiguous", len(rows), "MULTIPLE_CANDIDATES")
            return _not_seen(attempt, 120, "CORRELATION_NOT_FOUND")

        jql = f'project = "{connection.resource}" AND labels = "{label}"'
        return RemoteReconciliation(
            get(
                connection,
                "jira.issue",
                "/rest/api/3/search/jql",
                (("jql", jql), ("fields", "key"), ("maxResults", "5")),
            ),
            evaluate,
        )

    def reconcile_comment(
        connection: ConnectionRecord, arguments: Json, attempt: ExternalAttempt
    ) -> RemoteReconciliation:
        def evaluate(response: WireResponse) -> ReconcileResult:
            rows = pick(response.body, "comments") if response.status == 200 else None
            if not isinstance(rows, list):
                return ReconcileResult("ambiguous", 0, "COMMENTS_UNAVAILABLE")
            matches = [
                row
                for row in rows
                if isinstance(row, dict)
                and any(
                    isinstance(prop, dict)
                    and prop.get("key") == "buildlens"
                    and pick(prop, "value.correlation") == arguments.get("correlation")
                    for prop in row.get("properties") or []
                )
            ]
            if len(matches) == 1:
                return ReconcileResult(
                    "confirmed_delivered",
                    1,
                    "CORRELATION_MATCHED",
                    remote_id=str(matches[0].get("id")),
                    remote_ids={"comment_id": matches[0].get("id")},
                )
            if matches:
                return ReconcileResult("ambiguous", len(matches), "MULTIPLE_CANDIDATES")
            if len(rows) >= 100:
                return ReconcileResult("ambiguous", 0, "COMMENT_LIST_INCOMPLETE")
            return _not_seen(attempt, 120, "CORRELATION_NOT_FOUND")

        return RemoteReconciliation(
            get(
                connection,
                "jira.issue",
                issue_path(connection, arguments, "/comment"),
                (("expand", "properties"), ("maxResults", "100"), ("orderBy", "-created")),
            ),
            evaluate,
        )

    def reconcile_transition(
        connection: ConnectionRecord, arguments: Json, attempt: ExternalAttempt
    ) -> RemoteReconciliation:
        def evaluate(response: WireResponse) -> ReconcileResult:
            status = pick(response.body, "fields.status.name") if response.status == 200 else None
            if status == arguments.get("target_status"):
                return ReconcileResult(
                    "confirmed_delivered", 1, "STATUS_REACHED", revision=str(status)
                )
            if status == arguments.get("expected_status"):
                return _not_seen(attempt, 120, "STATUS_UNCHANGED")
            return ReconcileResult("ambiguous", 0, "STATUS_CHANGED_ELSEWHERE")

        return RemoteReconciliation(
            get(
                connection, "jira.issue", issue_path(connection, arguments), (("fields", "status"),)
            ),
            evaluate,
        )

    routes = {
        "jira.project": Route(
            specs["jira.project"],
            path=lambda c, a: f"/rest/api/3/project/{_segment(c.resource)}",
            extract=_items(None, ("id", "key", "name", "projectTypeKey")),
            scheme="basic",
        ),
        "jira.issue": Route(
            specs["jira.issue"],
            path=lambda c, a: issue_path(c, a),
            query=lambda c, a: (("fields", "summary,status,issuetype,project,updated"),),
            extract=_items(None, issue_fields),
            scheme="basic",
        ),
        "jira.transitions": Route(
            specs["jira.transitions"],
            path=lambda c, a: issue_path(c, a, "/transitions"),
            extract=_items("transitions", ("id", "name", "to.name")),
            scheme="basic",
        ),
        "jira.create_issue": Route(
            specs["jira.create_issue"],
            method="POST",
            path=lambda c, a: "/rest/api/3/issue",
            body=lambda c, a: {
                "fields": {
                    "project": {"key": c.resource},
                    "summary": a["summary"],
                    "issuetype": {"name": a["issue_type"]},
                    **(
                        {"description": _adf(str(a["description"]))} if a.get("description") else {}
                    ),
                    "labels": ["buildlens-" + str(a["correlation"])],
                }
            },
            effect=created,
            scheme="basic",
            precondition=project_check,
            reconcile=reconcile_issue,
        ),
        "jira.add_comment": Route(
            specs["jira.add_comment"],
            method="POST",
            path=lambda c, a: issue_path(c, a, "/comment"),
            body=lambda c, a: {
                "body": _adf(str(a["body"])),
                "properties": [{"key": "buildlens", "value": {"correlation": a["correlation"]}}],
            },
            effect=commented,
            scheme="basic",
            precondition=issue_check,
            reconcile=reconcile_comment,
        ),
        "jira.transition": Route(
            specs["jira.transition"],
            method="POST",
            path=lambda c, a: issue_path(c, a, "/transitions"),
            body=lambda c, a: {"transition": {"id": a["transition_id"]}},
            effect=transitioned,
            scheme="basic",
            precondition=transition_check,
            reconcile=reconcile_transition,
        ),
    }
    profile = ProviderProfile(
        provider="jira",
        title="Jira",
        protocols=("rest",),
        default_origins=(),
        audience="jira",
        scopes=("read:jira-work", "write:jira-work"),
        permission_groups=("jira",),
        operations=tuple(specs.values()),
    )

    adapter = Adapter(profile, routes, _atlassian_subjects("jira"), rest_scheme="basic")
    return adapter


# ====================================================================== Confluence


def _storage(text: str) -> str:
    return "".join(f"<p>{html.escape(line)}</p>" for line in text.split("\n") if line.strip())


_MACRO = re.compile(r"<\s*(ac|ri):", re.IGNORECASE)


def _confluence() -> Adapter:
    page_fields = ("id", "title", "status", "spaceId", "version.number", "body.storage.value")
    specs = {
        "confluence.space": _spec(
            "confluence.space",
            "confluence",
            "rest",
            "remote_read",
            "GET /wiki/api/v2/spaces/{id}",
            "Read the approved Confluence space.",
            (),
            result_fields=("id", "key", "name", "type", "status"),
            safe_retry=True,
            permission_group="confluence",
        ),
        "confluence.page": _spec(
            "confluence.page",
            "confluence",
            "rest",
            "remote_read",
            "GET /wiki/api/v2/pages/{id}",
            "Read one page and its current version.",
            (PAGE_ID,),
            result_fields=page_fields,
            safe_retry=True,
            permission_group="confluence",
        ),
        "confluence.versions": _spec(
            "confluence.versions",
            "confluence",
            "rest",
            "remote_read",
            "GET /wiki/api/v2/pages/{id}/versions",
            "List recent versions of one page.",
            (PAGE_ID,),
            result_fields=("number", "createdAt", "authorId", "message"),
            safe_retry=True,
            permission_group="confluence",
        ),
        "confluence.update_page": _spec(
            "confluence.update_page",
            "confluence",
            "rest",
            "remote_mutation",
            "PUT /wiki/api/v2/pages/{id}",
            "Replace the body of one simple page at an expected version.",
            (
                PAGE_ID,
                _arg("title", "text", max_length=255, outbound_content=True),
                _arg("body", "text", max_length=65_536, outbound_content=True),
                _arg("expected_version", "integer", minimum=1, maximum=10**7),
                CORRELATION,
            ),
            target_fields=("page_id",),
            revision_field="expected_version",
            reconciliation="correlation",
            permission_group="confluence",
        ),
    }

    def page_get(
        connection: ConnectionRecord, arguments: Json, body: bool
    ) -> ExternalRequestEnvelope:
        return adapter.rest(
            connection,
            "confluence.page",
            "GET",
            f"/wiki/api/v2/pages/{_segment(arguments['page_id'])}",
            query=(("body-format", "storage"),) if body else (),
        )

    def page_check(connection: ConnectionRecord, arguments: Json) -> RemoteCheck:
        def evaluate(response: WireResponse) -> CheckResult:
            body = response.body
            if response.status != 200 or not isinstance(body, dict):
                return CheckResult(False, "PAGE_UNAVAILABLE")
            if body.get("status") != "current":
                return CheckResult(False, "PAGE_NOT_CURRENT")
            if str(body.get("spaceId")) != connection.resource:
                return CheckResult(False, "PAGE_OUTSIDE_SPACE")
            if pick(body, "version.number") != arguments.get("expected_version"):
                return CheckResult(False, "PAGE_VERSION_STALE")
            storage = pick(body, "body.storage.value")
            if not isinstance(storage, str) or _MACRO.search(storage):
                return CheckResult(False, "PAGE_NOT_SIMPLE")
            return CheckResult(True, "PAGE_CURRENT")

        return RemoteCheck(page_get(connection, arguments, True), evaluate)

    def updated(response: WireResponse, arguments: Json) -> ExternalEffectResult:
        if response.status != 200:
            return _status_failure(response)
        number = pick(response.body, "version.number")
        if not isinstance(number, int):
            return ExternalEffectResult(state="malformed_response", code="MALFORMED_RESPONSE")
        return ExternalEffectResult(
            state="succeeded",
            remote_ids={"page_id": pick(response.body, "id"), "version": number},
            observed={"version": number},
        )

    def reconcile_page(
        connection: ConnectionRecord, arguments: Json, attempt: ExternalAttempt
    ) -> RemoteReconciliation:
        def evaluate(response: WireResponse) -> ReconcileResult:
            body = response.body
            if response.status != 200 or not isinstance(body, dict):
                return ReconcileResult("ambiguous", 0, "PAGE_UNAVAILABLE")
            number = pick(body, "version.number")
            message = pick(body, "version.message")
            expected = arguments.get("expected_version")
            if not isinstance(number, int) or not isinstance(expected, int):
                return ReconcileResult("ambiguous", 0, "PAGE_VERSION_UNKNOWN")
            if (
                number == expected + 1
                and isinstance(message, str)
                and str(arguments.get("correlation")) in message
            ):
                return ReconcileResult(
                    "confirmed_delivered",
                    1,
                    "VERSION_MATCHED",
                    revision=str(number),
                    remote_ids={"page_id": arguments.get("page_id"), "version": number},
                )
            if number == expected:
                return _not_seen(attempt, 120, "VERSION_UNCHANGED")
            return ReconcileResult("ambiguous", 0, "VERSION_CHANGED_ELSEWHERE")

        return RemoteReconciliation(page_get(connection, arguments, False), evaluate)

    routes = {
        "confluence.space": Route(
            specs["confluence.space"],
            path=lambda c, a: f"/wiki/api/v2/spaces/{_segment(c.resource)}",
            extract=_items(None, ("id", "key", "name", "type", "status")),
        ),
        "confluence.page": Route(
            specs["confluence.page"],
            path=lambda c, a: f"/wiki/api/v2/pages/{_segment(a['page_id'])}",
            query=lambda c, a: (("body-format", "storage"),),
            extract=_items(None, page_fields),
        ),
        "confluence.versions": Route(
            specs["confluence.versions"],
            path=lambda c, a: f"/wiki/api/v2/pages/{_segment(a['page_id'])}/versions",
            query=lambda c, a: (("limit", "25"),),
            extract=_items("results", ("number", "createdAt", "authorId", "message")),
        ),
        "confluence.update_page": Route(
            specs["confluence.update_page"],
            method="PUT",
            path=lambda c, a: f"/wiki/api/v2/pages/{_segment(a['page_id'])}",
            body=lambda c, a: {
                "id": a["page_id"],
                "status": "current",
                "title": a["title"],
                "spaceId": c.resource,
                "body": {"representation": "storage", "value": _storage(str(a["body"]))},
                "version": {
                    "number": int(str(a["expected_version"])) + 1,
                    "message": "BuildLens " + str(a["correlation"]),
                },
            },
            effect=updated,
            precondition=page_check,
            reconcile=reconcile_page,
        ),
    }
    profile = ProviderProfile(
        provider="confluence",
        title="Confluence",
        protocols=("rest",),
        default_origins=(),
        audience="confluence",
        scopes=("read:page:confluence", "write:page:confluence"),
        permission_groups=("confluence",),
        operations=tuple(specs.values()),
    )

    adapter = Adapter(profile, routes, _atlassian_subjects("confluence"), rest_scheme="basic")
    return adapter


# =================================================================== Grafana Cloud


def _grafana() -> Adapter:
    specs = {
        "grafana.dashboards": _spec(
            "grafana.dashboards",
            "grafana_cloud",
            "rest",
            "remote_read",
            "GET /api/search",
            "List dashboard titles in the approved folder (read only).",
            (_arg("page", "integer", required=False, minimum=1, maximum=10),),
            result_fields=("uid", "title", "folderUid", "tags"),
            safe_retry=True,
        ),
        "grafana.alerts": _spec(
            "grafana.alerts",
            "grafana_cloud",
            "rest",
            "remote_read",
            "GET /api/prometheus/grafana/api/v1/rules",
            "Summarize alert rule states in the approved folder for a time range (read only).",
            (
                _arg("from_time", "string", pattern=ISO, max_length=40),
                _arg("to_time", "string", pattern=ISO, max_length=40),
            ),
            result_fields=("name", "state", "health", "alerts_in_range"),
            safe_retry=True,
        ),
    }

    def dashboards(
        value: JsonValue, arguments: Json, limits: ExternalLimits
    ) -> tuple[list[JsonValue], list[str], str | None]:
        if not isinstance(value, list):
            raise ValueError("search")
        rows = [
            project(row, ("uid", "title", "folderUid", "tags"))
            for row in value
            if isinstance(row, dict) and row.get("type") == "dash-db"
        ]
        page = arguments.get("page", 1)
        return rows, [], str(int(str(page)) + 1) if len(value) >= 100 else None

    def alerts(
        value: JsonValue, arguments: Json, limits: ExternalLimits
    ) -> tuple[list[JsonValue], list[str], str | None]:
        groups = pick(value, "data.groups")
        if not isinstance(groups, list):
            raise ValueError("rules")
        start, end = str(arguments.get("from_time", "")), str(arguments.get("to_time", "~"))
        rows: list[JsonValue] = []
        for group in groups:
            for rule in (group.get("rules") or []) if isinstance(group, dict) else []:
                if not isinstance(rule, dict):
                    continue
                active = [
                    item
                    for item in rule.get("alerts") or []
                    if isinstance(item, dict)
                    and isinstance(item.get("activeAt"), str)
                    and start <= item["activeAt"] <= end
                ]
                rows.append(
                    project(rule, ("name", "state", "health")) | {"alerts_in_range": len(active)}
                )
        return rows, [], None

    routes = {
        "grafana.dashboards": Route(
            specs["grafana.dashboards"],
            path=lambda c, a: "/api/search",
            query=lambda c, a: (
                ("type", "dash-db"),
                ("folderUIDs", c.resource),
                ("limit", "100"),
                ("page", str(a.get("page", 1))),
            ),
            extract=dashboards,
        ),
        "grafana.alerts": Route(
            specs["grafana.alerts"],
            path=lambda c, a: "/api/prometheus/grafana/api/v1/rules",
            query=lambda c, a: (("folder_uid", c.resource),),
            extract=alerts,
        ),
    }
    profile = ProviderProfile(
        provider="grafana_cloud",
        title="Grafana Cloud",
        protocols=("rest",),
        default_origins=(),
        audience="grafana",
        scopes=("dashboards:read", "alert.rules:read"),
        operations=tuple(specs.values()),
        read_only=True,
    )
    return Adapter(profile, routes, _grafana_subjects)


def _grafana_subjects(a: Adapter, connection: ConnectionRecord) -> tuple[SubjectCheck, ...]:
    def evaluate(response: WireResponse) -> CheckResult:
        ident = pick(response.body, "id") if response.status == 200 else None
        if not isinstance(ident, int):
            return CheckResult(False, "GRAFANA_ACCOUNT_UNVERIFIED")
        return CheckResult(True, "GRAFANA_ACCOUNT_VERIFIED", {"subject": f"grafana:{ident}"})

    return (
        SubjectCheck(
            "primary",
            RemoteCheck(
                a.rest(connection, "grafana.subject", "GET", "/api/user", kind="discovery"),
                evaluate,
            ),
        ),
    )


# ==================================================================== Google Cloud


def _gcp() -> Adapter:
    spec = _spec(
        "google_cloud.list_instances",
        "google_cloud",
        "mcp",
        "remote_read",
        "list_instances",
        "List Compute Engine instances in the approved project and zone (name, status, type).",
        (
            _arg("max_results", "integer", required=False, minimum=1, maximum=100),
            _arg(
                "page_token",
                "string",
                required=False,
                max_length=512,
                pattern=r"[A-Za-z0-9_=+/-]{1,512}",
            ),
        ),
        result_fields=("name", "status", "machine_type"),
        safe_retry=True,
    )

    def instances(
        value: JsonValue, arguments: Json, limits: ExternalLimits
    ) -> tuple[list[JsonValue], list[str], str | None]:
        rows = pick(value, "instances")
        if rows is None:
            rows = pick(value, "items")
        if rows is None:
            rows = []
        if not isinstance(rows, list):
            raise ValueError("instances")
        out: list[JsonValue] = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            machine = row.get("machineType")
            out.append(
                {
                    "name": str(row.get("name", ""))[:200],
                    "status": str(row.get("status", ""))[:40],
                    "machine_type": machine.rsplit("/", 1)[-1][:120]
                    if isinstance(machine, str)
                    else None,
                }
            )
        token = pick(value, "nextPageToken")
        return out, [], token if isinstance(token, str) and len(token) <= 512 else None

    def tool(connection: ConnectionRecord, arguments: Json) -> Json:
        project_id, _, zone = connection.resource.partition("/")
        data: Json = {
            "project": project_id,
            "zone": zone,
            "maxResults": arguments.get("max_results", 50),
        }
        if arguments.get("page_token"):
            data["pageToken"] = arguments["page_token"]
        return data

    profile = ProviderProfile(
        provider="google_cloud",
        title="Google Cloud (Compute Engine)",
        protocols=("mcp",),
        default_origins=(GCP_COMPUTE,),
        audience=GCP_COMPUTE + "/",
        scopes=("https://www.googleapis.com/auth/compute.readonly",),
        operations=(spec,),
        mcp_path="/mcp",
        read_only=True,
    )
    return Adapter(
        profile,
        {spec.name: Route(spec, tool=tool, extract=instances)},
        lambda adapter, connection: (),
    )


def default_adapters() -> dict[Provider, Adapter]:
    """The six built-in reviewed provider contracts."""
    adapters = (_github(), _actions(), _jira(), _confluence(), _grafana(), _gcp())
    return {adapter.profile.provider: adapter for adapter in adapters}


def _atlassian_subjects(
    kind: Literal["jira", "confluence"],
) -> Callable[[Adapter, ConnectionRecord], tuple[SubjectCheck, ...]]:
    path = "/rest/api/3/myself" if kind == "jira" else "/wiki/rest/api/user/current"

    def subjects(a: Adapter, connection: ConnectionRecord) -> tuple[SubjectCheck, ...]:
        def evaluate(response: WireResponse) -> CheckResult:
            account = pick(response.body, "accountId") if response.status == 200 else None
            if not isinstance(account, str):
                return CheckResult(False, "ATLASSIAN_ACCOUNT_UNVERIFIED")
            return CheckResult(
                True, "ATLASSIAN_ACCOUNT_VERIFIED", {"subject": "atlassian:" + account}
            )

        return (
            SubjectCheck(
                "primary",
                RemoteCheck(
                    a.rest(connection, f"{kind}.subject", "GET", path, kind="discovery"), evaluate
                ),
            ),
        )

    return subjects


def origin_allowed(origin: str) -> bool:
    """Egress allowlist: built-in profile and OAuth origins plus approved tenant patterns."""
    from buildlens.domain.external import TENANT_ORIGIN
    from buildlens.infrastructure.external_oauth import OAUTH_ORIGINS

    return origin in {GITHUB_API, GITHUB_MCP, GCP_COMPUTE} | OAUTH_ORIGINS or bool(
        TENANT_ORIGIN.fullmatch(origin)
    )
