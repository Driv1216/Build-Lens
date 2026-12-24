"""Bounded LangSmith API delivery. No global instrumentation, ambient SDK or automatic retries."""

import json
from datetime import UTC, datetime, timedelta
from http.client import HTTPSConnection
from math import isfinite
from time import monotonic
from typing import Any
from uuid import UUID, uuid4, uuid5

from sqlalchemy import select

from buildlens.application.tool_policy import Disclosure, combine
from buildlens.application.tools import ToolError
from buildlens.application.trace_export import Dispatch, Preview, experiment_runs, native_runs, otlp
from buildlens.core.config import Settings
from buildlens.domain.source import ContentRejectedError, digest, screen_value
from buildlens.infrastructure.evaluation.platform import Platform
from buildlens.infrastructure.persistence import observability_schema as db
from buildlens.infrastructure.persistence.observatory import Data

HOSTS = {"us": "https://api.smith.langchain.com", "eu": "https://eu.api.smith.langchain.com"}


def destination(settings: Settings) -> Data:
    if not (
        settings.langsmith_export_enabled
        and settings.langsmith_workspace
        and settings.langsmith_project
        and settings.langsmith_api_key
        and settings.langsmith_api_key.get_secret_value()
    ):
        raise ToolError("LANGSMITH_DISABLED", "denied")
    return dict(
        host=HOSTS[settings.langsmith_region],
        workspace=str(UUID(settings.langsmith_workspace)),
        project=settings.langsmith_project,
    )


def sensitive(value: object) -> bool:
    try:
        screen_value(value)
    except ContentRejectedError:
        return True
    return False


def preview(store: Platform, settings: Settings, request: Preview) -> Data:
    if str(store.project) not in settings.langsmith_metadata_projects:
        raise ToolError("OPERATIONAL_METADATA_LOCAL_ONLY", "denied")
    target = destination(settings)
    # A repeated preview cannot bypass an ambiguous delivery by minting fresh remote IDs.
    key = uuid5(store.project, digest(["export.v1", target, request.purpose, str(request.source)]))
    existing = store.s.scalar(select(db.EXPORTS.c.id).filter_by(project_id=store.project, id=key))
    if existing:
        row = store.get(db.EXPORTS, key, True)
        data = row.payload
        previous = data["proposal"]
        if row.state in {"revoked", "partial", "rejected"}:
            raise ToolError("EXPORT_CLOSED", "conflict")
        if (
            datetime.now(UTC) < datetime.fromisoformat(previous["expires"])
            or row.state == "sending"
        ):
            return dict(id=str(key), **data)
        renewal = {
            **previous,
            "request": request.model_dump(mode="json"),
            "expires": (datetime.now(UTC) + timedelta(hours=1)).isoformat(),
        }
        resume = data.get("resume") if row.state == "preview" else row.state
        store.put(
            db.ATTEMPTS,
            dict(
                previous_digest=data["digest"],
                previous_expiry=previous["expires"],
                cursor=data["cursor"],
                action="renew",
            ),
            export_id=key,
            state="preview",
        )
        store.advance(
            db.EXPORTS,
            row,
            "preview",
            proposal=renewal,
            digest=digest(renewal),
            resume=resume,
            approved_at=None,
        )
        renewed = store.get(db.EXPORTS, key)
        return dict(id=str(key), **renewed.payload)
    namespace = uuid5(key, digest(target))
    if request.purpose == "experiment":
        run = store.get(db.EXPERIMENTS, request.source)
        if run.state != "complete":
            raise ToolError("EXPERIMENT_INCOMPLETE", "denied")
        dataset, _ = store.design(run)
        if any(case.media for case in dataset.cases):
            raise ToolError("MEDIA_EXPORT_DENIED", "denied")
        rows = store.trials(run.id)
        if len(rows) != run.payload["contract"]["expected"]:
            raise ToolError("TRIAL_COUNT_INVALID", "integrity_failed")
        calls = experiment_runs(namespace, run.payload, [r.payload for r in rows])
        basis = digest([run.fingerprint, [r.fingerprint for r in rows]])
    else:
        trace = store.get(db.TRACES, request.source)
        if trace.payload.get("disclosure", {}).get("classification") == "local_only":
            raise ToolError("MEDIA_EXPORT_DENIED", "denied")
        if any(
            event.get("attributes", {}).get("kind") == "media"
            for event in trace.payload.get("events", [])
        ):
            raise ToolError("MEDIA_EXPORT_DENIED", "denied")
        generate = native_runs if request.purpose == "trace" else otlp
        calls = generate(trace.payload, namespace, target["project"])
        basis = trace.fingerprint
    if not calls or len(calls) > 2048 or len(json.dumps(calls)) > 1_500_000:
        raise ToolError("EXPORT_SIZE_LIMIT", "invalid")
    if sensitive(calls):
        raise ToolError("SENSITIVE_CONTENT", "denied")
    # Independent operational facts only. Source content and derived evidence are ineligible.
    policy = combine(
        [
            Disclosure(
                classification="approval_required",
                dependencies=["operational-metadata.v1", basis],
                content_digest=digest(calls),
            )
        ],
        calls,
    )
    if not policy.external():
        raise ToolError("DISCLOSURE_DENIED", "denied")
    proposal = dict(
        request=request.model_dump(mode="json"),
        target=target,
        policy=policy.model_dump(mode="json"),
        calls=calls,
        expires=(datetime.now(UTC) + timedelta(hours=1)).isoformat(),
    )
    data = dict(proposal=proposal, digest=digest(proposal), cursor=0, state="preview")
    store.put(db.EXPORTS, data, key, state="preview", purpose=request.purpose)
    return dict(id=str(key), **data)


def reserve(store: Platform, settings: Settings, command: Dispatch) -> Data:
    row = store.get(db.EXPORTS, command.export, True)
    data = row.payload
    proposal = data["proposal"]
    if (
        command.digest != digest(proposal)
        or command.cursor != data["cursor"]
        or data["digest"] != command.digest
    ):
        raise ToolError("EXPORT_PREVIEW_CHANGED", "conflict")
    now = datetime.now(UTC)
    action = command.action
    if action == "revoke" and row.state not in {"sending", "revoked"}:
        store.put(
            db.ATTEMPTS,
            dict(cursor=command.cursor, action="revoke", previous=row.state),
            export_id=row.id,
            state="revoked",
        )
        store.advance(db.EXPORTS, row, "revoked")
        return dict(state="revoked")
    if (
        action == "recover"
        and row.state == "sending"
        and now > datetime.fromisoformat(data["until"])
    ):
        recovered = "delivered" if data.get("action") == "feedback" else "unknown"
        store.advance(db.EXPORTS, row, recovered)
        return dict(state=recovered)
    policy = Disclosure.model_validate(proposal["policy"])
    if (
        str(store.project) not in settings.langsmith_metadata_projects
        or destination(settings) != proposal["target"]
        or not policy.external()
        or policy.content_digest != digest(proposal["calls"])
        or now >= datetime.fromisoformat(proposal["expires"])
    ):
        raise ToolError("EXPORT_AUTHORITY_INVALID", "denied")
    if action == "approve" and row.state == "preview":
        resume = data.get("resume") or "approved"
        if resume not in {"approved", "unknown", "delivered"}:
            raise ToolError("EXPORT_STATE_CONFLICT", "conflict")
        store.advance(db.EXPORTS, row, resume, approved_at=now.isoformat(), resume=None)
        store.put(
            db.ATTEMPTS,
            dict(digest=command.digest, cursor=command.cursor, action="approve"),
            export_id=row.id,
            state=resume,
        )
        return dict(state=resume)
    if (
        action == "send"
        and row.state == "approved"
        or action == "reconcile"
        and row.state == "unknown"
        or action == "feedback"
        and row.state == "delivered"
    ):
        cursor = data["cursor"]
        if action == "feedback":
            runs = [c for c in proposal["calls"] if c["path"] == "/runs"]
            if not runs:
                raise ToolError("NO_EXPORTED_RUNS", "invalid")
            call = runs[data.get("feedback_cursor", 0) % len(runs)]
        else:
            call = proposal["calls"][cursor]
        if action == "reconcile" and "id" not in call["body"]:
            raise ToolError("MANUAL_RECONCILIATION_REQUIRED", "denied")
        token = uuid4()
        store.advance(
            db.EXPORTS,
            row,
            "sending",
            fence=str(token),
            until=(now + timedelta(minutes=2)).isoformat(),
            action=action,
        )
        store.put(
            db.ATTEMPTS,
            dict(cursor=cursor, fence=str(token), action=action),
            export_id=row.id,
            state="reserved",
        )
        return dict(token=token, call=call, target=proposal["target"])
    raise ToolError("EXPORT_STATE_CONFLICT", "conflict")


def matches(expected: object, actual: object) -> bool:
    if isinstance(expected, dict):
        return (
            isinstance(actual, dict)
            and expected.keys() == actual.keys()
            and all(isinstance(k, str) and matches(v, actual[k]) for k, v in expected.items())
        )
    if isinstance(expected, list):
        return (
            isinstance(actual, list)
            and len(expected) == len(actual)
            and all(matches(a, b) for a, b in zip(expected, actual, strict=True))
        )
    if expected is None or isinstance(expected, bool):
        return actual is expected
    if isinstance(expected, str):
        return isinstance(actual, str) and actual == expected
    if type(expected) in (int, float) and type(actual) in (int, float):
        return expected == actual and (not isinstance(expected, float) or isfinite(expected))
    return False


def exchange(settings: Settings, job: Data, action: str) -> Data:
    call, target = job["call"], job["target"]
    body = call["body"]
    if target != destination(settings) or settings.langsmith_api_key is None:
        raise ToolError("INVALID_DESTINATION", "denied")
    # An approved proposal may predate the current detector; a refusal here is final and unsent.
    if action == "send" and sensitive(body):
        return {"result": "rejected", "reason": "SENSITIVE_CONTENT_NOT_SENT"}
    headers = {
        "x-api-key": settings.langsmith_api_key.get_secret_value(),
        "x-tenant-id": target["workspace"],
        "Content-Type": "application/json",
    }
    if call["path"].startswith("/otel/"):
        headers["Langsmith-Project"] = target["project"]
    path = call["path"]
    if action == "feedback":
        path = "/feedback?limit=100&run=" + str(UUID(body["id"]))
    elif action == "reconcile":
        path += "/" + str(UUID(body["id"]))
    method = "POST" if action == "send" else "GET"
    # Fixed service hosts, standard TLS verification and no proxy or redirect handling.
    host = target["host"].removeprefix("https://")
    client = HTTPSConnection(host, timeout=8)
    try:
        content = (
            json.dumps(body, allow_nan=False, separators=(",", ":")).encode()
            if method == "POST"
            else None
        )
        client.request(method, path, body=content, headers=headers)
        response = client.getresponse()
        if not 200 <= response.status < 300:
            rejected = response.status in {400, 401, 403, 413, 422}
            return {
                "result": "rejected" if rejected and method == "POST" else "unknown",
                "http": response.status,
            }
        raw = bytearray()
        deadline = monotonic() + 8
        while part := response.read1(16384):
            raw.extend(part)
            if len(raw) > 524288 or monotonic() > deadline:
                return {"result": "unknown"}
        obj = json.loads(raw) if raw else {}
    finally:
        client.close()
    if action == "feedback":
        accepted = []
        if not isinstance(obj, list):
            return {"result": "unknown"}
        for item in obj[:100]:
            score = item.get("score")
            if (
                item.get("run_id") == body["id"]
                and type(score) in (int, float)
                and 0 <= score <= 1
                and item.get("key")
                in {"native_pass", "correctness", "groundedness", "safety", "relevance"}
            ):
                accepted.append(
                    dict(
                        id=str(UUID(item["id"])),
                        key=item["key"],
                        score=score,
                        run=body["id"],
                        authority="external_advisory",
                    )
                )
        return dict(result="read", feedback=accepted, truncated=len(obj) >= 100)
    if (
        action == "send"
        and path in {"/datasets", "/examples", "/sessions"}
        and (not isinstance(obj, dict) or obj.get("id") != body.get("id"))
    ):
        return {"result": "unknown"}
    if action == "reconcile" and not matches(body, obj):
        return {"result": "unknown"}
    if not isinstance(obj, dict) or obj.get("error") or obj.get("errors"):
        return {"result": "unknown"}
    if path.startswith("/otel/") and (obj.get("partialSuccess") or obj.get("partial_success")):
        return {"result": "partial"}
    if isinstance(obj, dict) and obj.get("id") and obj["id"] != body.get("id"):
        return {"result": "unknown"}
    return {"result": "acknowledged"}


def dispatch(state: Any, project: UUID, command: Dispatch) -> Data:
    with state.session_factory.begin() as session:
        job = reserve(Platform(session, project), state.settings, command)
    if "token" not in job:
        return job
    try:
        outcome = exchange(state.settings, job, command.action)
    except Exception:
        outcome = {"result": "unknown"}
    with state.session_factory.begin() as session:
        store = Platform(session, project)
        row = store.get(db.EXPORTS, command.export, True)
        if row.state != "sending" or row.payload["fence"] != str(job["token"]):
            raise ToolError("LATE_EXPORT_RETURN", "conflict")
        cursor = command.cursor
        result = outcome["result"]
        updates: Data = {}
        if command.action == "feedback":
            for item in outcome.get("feedback", []):
                remote = item["id"] + "/" + digest(item)
                store.put(db.FEEDBACK, item, uuid5(row.id, remote), remote=remote, export_id=row.id)
            state_name = "delivered"
            if result == "read":
                updates["feedback_cursor"] = row.payload.get("feedback_cursor", 0) + 1
        elif result == "acknowledged":
            cursor += 1
            state_name = (
                "delivered" if cursor == len(row.payload["proposal"]["calls"]) else "approved"
            )
        else:
            state_name = result
        store.advance(db.EXPORTS, row, state_name, cursor=cursor, **updates)
        store.put(
            db.ATTEMPTS,
            dict(
                cursor=command.cursor,
                outcome=result,
                action=command.action,
                fence=str(job["token"]),
            ),
            export_id=row.id,
            state=result,
        )
        return dict(state=state_name, cursor=cursor, **outcome)


def batch(state: Any, project: UUID, command: Dispatch) -> Data:
    """Each call still obtains its own durable fence and rechecks revocation."""
    first = command.cursor
    result: Data = {}
    for i in range(command.limit):
        next_command = command.model_copy(update={"cursor": first + i, "limit": 1})
        result = dispatch(state, project, next_command)
        if result.get("result") != "acknowledged" or result["state"] != "approved":
            break
    return result
