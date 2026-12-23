"""``buildlens review``: terminal controls for Stage 37 through the loopback API.

Create and inspect semantic reviews, propose and dry-run ``review-policy.v1`` revisions, and
prepare publications. Policy activation and exception approval are terminal-only: each requires
the exact digest of the record being decided at its expected revision (and optionally the
confirmation digest a paired browser displayed for the identical request). There is no blanket
``--yes``. Publication approval also requires the exact previewed publication digest.
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlencode
from uuid import UUID, uuid4

import typer
from pydantic import BaseModel

from buildlens.api.reviews_schemas import (
    ExceptionActivate,
    ExceptionPropose,
    PolicyActivate,
    PolicyPropose,
    PublicationApprove,
    PublicationPreview,
    PublicationReconcile,
    ReviewCreate,
)
from buildlens.cli.external_cli import _confirm, call
from buildlens.cli.investigate import output
from buildlens.domain.impact_patch import MAX_PATCH_BYTES

app = typer.Typer(help="Semantic review of a frozen comparison and project policy enforcement.")
policy_app = typer.Typer(help="Propose, preview and (terminal-only) activate review policies.")
exception_app = typer.Typer(help="Propose and (terminal-only) approve scoped exceptions.")
publication_app = typer.Typer(help="Preview and approve commit-pinned GitHub publications.")
app.add_typer(policy_app, name="policy")
app.add_typer(exception_app, name="exception")
app.add_typer(publication_app, name="publication")
API = "http://127.0.0.1:8000/api/v1"
Mode = typer.Option(None, "--mode", help="exact | calibrated (defaults to the server setting).")
Series = typer.Option(None, help="Review series that carries finding history across runs.")
Cursor = typer.Option(None, help="Continuation cursor of the same frozen comparison.")


def _project(project: UUID, suffix: str, **query: object) -> str:
    params = {key: str(value) for key, value in query.items() if value is not None}
    return f"/projects/{project}{suffix}" + ("?" + urlencode(params) if params else "")


def _create(
    project: UUID,
    origin: dict[str, Any],
    series: str | None,
    mode: str | None,
    cursor: str | None,
    model_pass: bool,
    api: str,
) -> None:
    if mode is not None and mode not in {"exact", "calibrated"}:
        raise typer.BadParameter("--mode must be exact or calibrated.")
    body = ReviewCreate.model_validate(
        {
            "request_id": str(uuid4()),
            "origin": origin,
            "series": series,
            "matcher_mode": mode,
            "cursor": cursor,
            "model_pass": model_pass,
        }
    )
    output(call(api, _project(project, "/reviews"), body.model_dump(mode="json")))


# ------------------------------------------------------------------ create


@app.command()
def snapshots(
    project: UUID,
    base: UUID,
    head: UUID,
    series: str | None = Series,
    mode: str | None = Mode,
    cursor: str | None = Cursor,
    model_pass: bool = typer.Option(False, help="Request the separately approved model pass."),
    api: str = API,
) -> None:
    """Review a pair of admitted local snapshots."""
    _create(
        project,
        {"kind": "snapshots", "base": str(base), "head": str(head)},
        series,
        mode,
        cursor,
        model_pass,
        api,
    )


@app.command()
def build(
    project: UUID,
    run: UUID,
    checkpoint: str = typer.Option(..., help="Checkpoint retained by the same Build run."),
    series: str | None = Series,
    mode: str | None = Mode,
    cursor: str | None = Cursor,
    api: str = API,
) -> None:
    """Review a sealed Build baseline against one retained checkpoint."""
    _create(
        project,
        {"kind": "build", "run": str(run), "checkpoint": checkpoint},
        series,
        mode,
        cursor,
        False,
        api,
    )


@app.command()
def patch(
    project: UUID,
    base: UUID,
    diff: Path,
    series: str | None = Series,
    mode: str | None = Mode,
    api: str = API,
) -> None:
    """Review an exact Stage 16 patch (eight files, 256 KiB, same-path hunks) over a snapshot."""
    with diff.open("rb") as handle:
        raw = handle.read(MAX_PATCH_BYTES + 1)
    if len(raw) > MAX_PATCH_BYTES:
        raise typer.BadParameter("The patch exceeds 256 KiB; review a pair of inventories.")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise typer.BadParameter("The patch must be UTF-8.") from None
    _create(
        project, {"kind": "patch", "base": str(base), "patch": text}, series, mode, None, False, api
    )


@app.command("pull-request")
def pull_request(
    project: UUID,
    connection: UUID = typer.Option(..., help="Stage 35 GitHub connection."),
    number: int = typer.Option(..., "--number", help="Pull request number."),
    observation: UUID = typer.Option(..., help="Completed github.pull_request attempt."),
    files: list[UUID] = typer.Option(..., help="Completed github.pull_request_files attempts."),
    base_snapshot: UUID | None = typer.Option(None, help="Clean snapshot at the base commit."),
    head_snapshot: UUID | None = typer.Option(None, help="Clean snapshot at the head commit."),
    series: str | None = Series,
    mode: str | None = Mode,
    cursor: str | None = Cursor,
    api: str = API,
) -> None:
    """Review a pull request from completed Stage 35 reads. Without matching clean local
    snapshots the review is a remote observation only (metadata-only)."""
    _create(
        project,
        {
            "kind": "github_pr",
            "connection": str(connection),
            "pull_number": number,
            "pull_request": str(observation),
            "files": [str(item) for item in files],
            "base_snapshot": str(base_snapshot) if base_snapshot else None,
            "head_snapshot": str(head_snapshot) if head_snapshot else None,
        },
        series,
        mode,
        cursor,
        False,
        api,
    )


# ------------------------------------------------------------------ inspect


@app.command("list")
def list_reviews(project: UUID, cursor: str | None = None, api: str = API) -> None:
    """List review runs (newest first)."""
    output(call(api, _project(project, "/reviews", cursor=cursor)))


@app.command()
def show(project: UUID, review: UUID, api: str = API) -> None:
    """Show a run: comparison binding, coverage, impact, recommendation and history."""
    output(call(api, _project(project, f"/reviews/{review}")))


@app.command()
def paths(
    project: UUID,
    review: UUID,
    after: int = -1,
    status: str | None = typer.Option(None, help="Filter by path status."),
    api: str = API,
) -> None:
    """Show path rows with fingerprints, eligibility, parse status and gaps."""
    output(call(api, _project(project, f"/reviews/{review}/paths", after=after, status=status)))


@app.command()
def matches(
    project: UUID,
    review: UUID,
    after: int = -1,
    kind: str | None = typer.Option(None, help="Filter by match kind."),
    api: str = API,
) -> None:
    """Show declaration correspondences (scores are ranking heuristics, never proof)."""
    output(call(api, _project(project, f"/reviews/{review}/matches", after=after, kind=kind)))


@app.command()
def findings(
    project: UUID,
    review: UUID,
    include_unsupported: bool = typer.Option(False, help="Include omitted unsupported claims."),
    api: str = API,
) -> None:
    """Show findings with their policy decisions."""
    output(
        call(
            api,
            _project(
                project,
                f"/reviews/{review}/findings",
                include_unsupported=str(include_unsupported).lower(),
            ),
        )
    )


@app.command()
def finding(project: UUID, finding_id: UUID, api: str = API) -> None:
    """Show one finding with its evidence, counterevidence and occurrence history."""
    output(call(api, _project(project, f"/reviews/findings/{finding_id}")))


@app.command()
def audit(project: UUID, cursor: str | None = None, api: str = API) -> None:
    """Show the review audit (digests, counts and opaque IDs only)."""
    output(call(api, _project(project, "/reviews/audit", cursor=cursor)))


# ------------------------------------------------------------------ policies


def _terminal(
    project: UUID,
    current_path: str,
    digest: str,
    revision: int,
    revision_field: str,
    confirmation: str | None,
    body: BaseModel,
    suffix: str,
    api: str,
) -> None:
    current = call(api, _project(project, current_path))
    if current.get("digest") != digest or int(current.get(revision_field, 0)) != revision:
        raise typer.BadParameter("The digest or revision differs from what you reviewed.")
    _confirm(body, confirmation)
    output(call(api, _project(project, suffix), body.model_dump(mode="json")))


@policy_app.command("propose")
def propose_policy(
    project: UUID,
    body: Path,
    effective_at: datetime | None = typer.Option(None, help="Effective time (ISO 8601)."),
    api: str = API,
) -> None:
    """Propose an immutable review-policy.v1 revision from a JSON file (≤64 KiB)."""
    with body.open("rb") as handle:
        raw = handle.read(65_537)
    if len(raw) > 65_536:
        raise typer.BadParameter("The policy exceeds 64 KiB.")
    loaded = json.loads(raw)
    if not isinstance(loaded, dict):
        raise typer.BadParameter("The policy must be a JSON object.")
    request = PolicyPropose(request_id=uuid4(), body=loaded, effective_at=effective_at)
    output(call(api, _project(project, "/review-policies"), request.model_dump(mode="json")))


@policy_app.command("list")
def list_policies(project: UUID, cursor: str | None = None, api: str = API) -> None:
    """List policy revisions."""
    output(call(api, _project(project, "/review-policies", cursor=cursor)))


@policy_app.command("active")
def active(project: UUID, api: str = API) -> None:
    """Show the active policy revision, if any."""
    output(call(api, _project(project, "/review-policies/active")))


@policy_app.command("show")
def show_policy(project: UUID, policy: UUID, api: str = API) -> None:
    """Show one policy revision and its digest."""
    output(call(api, _project(project, f"/review-policies/{policy}")))


@policy_app.command("preview")
def preview_policy(project: UUID, policy: UUID, limit: int = 10, api: str = API) -> None:
    """Dry-run a revision on retained reviews (historical verdicts are not modified)."""
    output(call(api, _project(project, f"/review-policies/{policy}/preview", limit=limit)))


@policy_app.command("activate")
def activate_policy(
    project: UUID,
    policy: UUID,
    digest: str = typer.Option(..., help="Exact policy digest you reviewed."),
    revision: int = typer.Option(..., help="Expected record revision."),
    confirmation: str | None = typer.Option(
        None, help="Confirmation digest shown by the paired browser for this request."
    ),
    request: UUID | None = typer.Option(None, help="Request ID from the browser preview."),
    api: str = API,
) -> None:
    """Terminal-only activation of one exact policy revision."""
    body = PolicyActivate(request_id=request or uuid4(), digest=digest, expected_revision=revision)
    _terminal(
        project,
        f"/review-policies/{policy}",
        digest,
        revision,
        "record_revision",
        confirmation,
        body,
        f"/review-policies/{policy}/activate",
        api,
    )


# ------------------------------------------------------------------ exceptions


@exception_app.command("propose")
def propose_exception(
    project: UUID,
    finding_id: UUID,
    reason: str = typer.Option(..., help="Why the exception is acceptable."),
    expires_at: datetime = typer.Option(..., help="Expiry (ISO 8601, within the policy cap)."),
    api: str = API,
) -> None:
    """Propose a scoped exception for one cause under the active policy revision."""
    body = ExceptionPropose(
        request_id=uuid4(), finding=finding_id, reason=reason, expires_at=expires_at
    )
    output(
        call(api, _project(project, "/review-policies/exceptions"), body.model_dump(mode="json"))
    )


@exception_app.command("list")
def list_exceptions(project: UUID, policy: UUID | None = None, api: str = API) -> None:
    """List exceptions (optionally for one policy revision)."""
    output(call(api, _project(project, "/review-policies/exceptions", policy=policy)))


@exception_app.command("approve")
def approve_exception(
    project: UUID,
    exception: UUID,
    digest: str = typer.Option(..., help="Exact exception digest you reviewed."),
    revision: int = typer.Option(..., help="Expected record revision."),
    confirmation: str | None = typer.Option(None, help="Browser confirmation digest."),
    request: UUID | None = typer.Option(None, help="Request ID from the browser preview."),
    api: str = API,
) -> None:
    """Terminal-only approval of one exact exception."""
    listing = call(api, _project(project, "/review-policies/exceptions"))
    items = listing.get("items", []) if isinstance(listing, dict) else []
    current = next((item for item in items if item.get("id") == str(exception)), None)
    if current is None:
        raise typer.BadParameter("Exception not found.")
    if current.get("digest") != digest or int(current.get("record_revision", 0)) != revision:
        raise typer.BadParameter("The digest or revision differs from what you reviewed.")
    body = ExceptionActivate(
        request_id=request or uuid4(), digest=digest, expected_revision=revision
    )
    _confirm(body, confirmation)
    output(
        call(
            api,
            _project(project, f"/review-policies/exceptions/{exception}/activate"),
            body.model_dump(mode="json"),
        )
    )


# ------------------------------------------------------------------ publication


@publication_app.command("preview")
def preview_publication(
    project: UUID,
    review: UUID,
    event: str | None = typer.Option(None, help="COMMENT | REQUEST_CHANGES (default: policy)."),
    select: list[UUID] = typer.Option([], "--finding", help="Publish only these findings."),
    api: str = API,
) -> None:
    """Render a commit-pinned publication preview. Nothing is sent."""
    body = PublicationPreview.model_validate(
        {
            "request_id": str(uuid4()),
            "event": event,
            "findings": [str(item) for item in select] or None,
        }
    )
    output(
        call(
            api, _project(project, f"/reviews/{review}/publications"), body.model_dump(mode="json")
        )
    )


@publication_app.command("show")
def show_publication(project: UUID, publication: UUID, api: str = API) -> None:
    """Show a publication: binding, exact text, state and observed head."""
    output(call(api, _project(project, f"/reviews/publications/{publication}")))


@publication_app.command("approve")
def approve_publication(
    project: UUID,
    publication: UUID,
    digest: str = typer.Option(..., help="Exact publication digest you reviewed."),
    revision: int = typer.Option(..., help="Expected publication revision."),
    api: str = API,
) -> None:
    """Approve and send one exact previewed publication through Stage 35."""
    current = call(api, _project(project, f"/reviews/publications/{publication}"))
    if current.get("digest") != digest or int(current.get("revision", 0)) != revision:
        raise typer.BadParameter("The digest or revision differs from what you reviewed.")
    body = PublicationApprove(request_id=uuid4(), digest=digest, expected_revision=revision)
    output(
        call(
            api,
            _project(project, f"/reviews/publications/{publication}/approve"),
            body.model_dump(mode="json"),
        )
    )


@publication_app.command("reconcile")
def reconcile_publication(
    project: UUID,
    publication: UUID,
    revision: int = typer.Option(..., help="Expected publication revision."),
    api: str = API,
) -> None:
    """Re-read the Stage 35 attempt of an uncertain publication."""
    body = PublicationReconcile(request_id=uuid4(), expected_revision=revision)
    output(
        call(
            api,
            _project(project, f"/reviews/publications/{publication}/reconcile"),
            body.model_dump(mode="json"),
        )
    )
