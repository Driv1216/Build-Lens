"""``buildlens skills``: terminal controls for Stage 36 through the loopback API.

A local ZIP is streamed and bounded locally (regular file, no symlink, at most 8 MiB), then
posted as contiguous base64 chunks inside authenticated JSON to a private import session; the
server checks offsets, total length and digest before parsing. Trust approval and revocation
are sent with the local operator credential and require the exact closure digest of the
version being decided (and optionally the confirmation digest a paired browser displayed).
There is no blanket ``--yes``.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import stat
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlencode
from uuid import UUID, uuid4

import typer

from buildlens.api.skills_schemas import (
    Advance,
    Cancel,
    GithubImport,
    PlanRef,
    ProjectImport,
    Revoke,
    RunCreate,
    Trust,
)
from buildlens.cli.external_cli import _confirm, call
from buildlens.cli.investigate import output
from buildlens.domain.skills import DEFAULT_SKILL_DIRECTORY, SKILL_IMPORT_BUDGET, StepLink

app = typer.Typer(help="Discover, import, review and run reusable engineering skills.")
API = "http://127.0.0.1:8000/api/v1"


def _project(project: UUID, suffix: str, **query: object) -> str:
    params = {key: str(value) for key, value in query.items() if value is not None}
    return f"/projects/{project}{suffix}" + ("?" + urlencode(params) if params else "")


def _read_archive(path: Path) -> bytes:
    """Bounded local read: a regular file opened without following symlinks."""
    limit = SKILL_IMPORT_BUDGET.aggregate_bytes
    try:
        descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    except OSError:
        raise typer.BadParameter("The archive must be a readable regular file.") from None
    with os.fdopen(descriptor, "rb") as handle:
        info = os.fstat(handle.fileno())
        if not stat.S_ISREG(info.st_mode):
            raise typer.BadParameter("The archive must be a regular file.")
        if info.st_size > limit:
            raise typer.BadParameter("The archive exceeds 8 MiB.")
        data = handle.read(limit + 1)
    if len(data) > limit or not data:
        raise typer.BadParameter("The archive is empty or exceeds 8 MiB.")
    return data


@app.command("list")
def list_skills(
    project: UUID,
    inventory: bool = typer.Option(False, help="Show every version for operator review."),
    query: str | None = typer.Option(None, "--query", help="Match trusted descriptions."),
    cursor: str | None = None,
    api: str = API,
) -> None:
    """Discover trusted skills (default) or list every version for review."""
    output(
        call(
            api,
            _project(
                project,
                "/skills",
                view="inventory" if inventory else "discovery",
                q=query,
                cursor=cursor,
            ),
        )
    )


@app.command()
def inspect(
    project: UUID,
    version: UUID,
    file: str | None = typer.Option(None, help="Show one package file (scripts are inert)."),
    api: str = API,
) -> None:
    """Show a version: provenance, digests, files, scripts, operations, trust history."""
    output(call(api, _project(project, f"/skills/versions/{version}", file=file)))


@app.command()
def diff(project: UUID, version: UUID, against: UUID | None = None, api: str = API) -> None:
    """Show what changed since the prior (or a selected) version of the same package."""
    output(call(api, _project(project, f"/skills/versions/{version}/diff", against=against)))


@app.command("import-zip")
def import_zip(
    project: UUID,
    archive: Path,
    publisher: str | None = typer.Option(None, help="Publisher claim (recorded, unverified)."),
    api: str = API,
) -> None:
    """Stream a local ZIP into a private import session; the result stays quarantined."""
    data = _read_archive(archive)
    expected = hashlib.sha256(data).hexdigest()
    session = call(
        api,
        _project(project, "/skills/imports/sessions"),
        {
            "request_id": str(uuid4()),
            "expected_total_bytes": len(data),
            "expected_digest": expected,
            "publisher_claim": publisher,
        },
    )
    identifier = session["id"]
    revision = int(session["revision"])
    size = SKILL_IMPORT_BUDGET.chunk_bytes
    for offset in range(0, len(data), size):
        part = data[offset : offset + size]
        session = call(
            api,
            _project(project, f"/skills/imports/sessions/{identifier}/chunks"),
            {
                "request_id": str(uuid4()),
                "offset": offset,
                "data": base64.b64encode(part).decode("ascii"),
                "expected_revision": revision,
            },
        )
        revision = int(session["revision"])
    output(
        call(
            api,
            _project(project, f"/skills/imports/sessions/{identifier}/commit"),
            {
                "request_id": str(uuid4()),
                "expected_revision": revision,
            },
        )
    )


@app.command("import-github")
def import_github(
    project: UUID,
    root: str,
    attempts: list[UUID],
    publisher: str | None = typer.Option(None, help="Publisher claim (recorded, unverified)."),
    api: str = API,
) -> None:
    """Import a package from completed, approved Stage 35 reads at one exact commit."""
    body = GithubImport(request_id=uuid4(), root=root, attempts=attempts, publisher_claim=publisher)
    output(call(api, _project(project, "/skills/imports/github"), body.model_dump(mode="json")))


@app.command("import-project")
def import_project(
    project: UUID, snapshot: UUID, directory: str = DEFAULT_SKILL_DIRECTORY, api: str = API
) -> None:
    """Discover project-authored packages in an admitted snapshot (quarantined until trust)."""
    body = ProjectImport(request_id=uuid4(), snapshot=snapshot, directory=directory)
    output(call(api, _project(project, "/skills/imports/project"), body.model_dump(mode="json")))


def _decide(
    project: UUID,
    version: UUID,
    digest: str,
    revision: int,
    api: str,
    confirmation: str | None,
    body: Trust | Revoke,
    suffix: str,
) -> None:
    current = call(api, _project(project, f"/skills/versions/{version}"))
    if current.get("closure_digest") != digest or int(current.get("revision", 0)) != revision:
        raise typer.BadParameter("The version digest or revision differs from what you reviewed.")
    _confirm(body, confirmation)
    output(
        call(
            api,
            _project(project, f"/skills/versions/{version}/{suffix}"),
            body.model_dump(mode="json"),
        )
    )


@app.command()
def trust(
    project: UUID,
    version: UUID,
    digest: str = typer.Option(..., help="Exact closure digest you reviewed."),
    revision: int = typer.Option(..., help="Expected version revision."),
    decision: str = typer.Option(..., help="approved | guidance_only | rejected | rolled_back"),
    note: str | None = None,
    confirmation: str | None = typer.Option(
        None, help="Confirmation digest shown by the paired browser for this request."
    ),
    request: UUID | None = typer.Option(None, help="Request ID from the browser preview."),
    api: str = API,
) -> None:
    """Terminal-only trust decision for one exact version closure."""
    if decision not in {"approved", "guidance_only", "rejected", "rolled_back"}:
        raise typer.BadParameter("Unknown decision.")
    body = Trust.model_validate(
        {
            "request_id": str(request or uuid4()),
            "decision": decision,
            "closure_digest": digest,
            "expected_revision": revision,
            "note": note,
        }
    )
    _decide(project, version, digest, revision, api, confirmation, body, "trust")


@app.command()
def revoke(
    project: UUID,
    version: UUID,
    digest: str = typer.Option(..., help="Exact closure digest you reviewed."),
    revision: int = typer.Option(..., help="Expected version revision."),
    note: str | None = None,
    confirmation: str | None = typer.Option(None, help="Browser confirmation digest."),
    request: UUID | None = typer.Option(None, help="Request ID from the browser preview."),
    api: str = API,
) -> None:
    """Terminal-only revocation: fences the next step of every dependent run."""
    body = Revoke(
        request_id=request or uuid4(), closure_digest=digest, expected_revision=revision, note=note
    )
    _decide(project, version, digest, revision, api, confirmation, body, "revoke")


@app.command()
def run(
    project: UUID,
    version: UUID,
    digest: str = typer.Option(..., help="Exact closure digest of the selected version."),
    snapshot: UUID = typer.Option(..., help="Admitted snapshot that scopes the run."),
    compare: list[UUID] = typer.Option([], help="Additional admitted snapshots (at most 2)."),
    inputs: Path | None = typer.Option(None, help="JSON object of procedure inputs (≤64 KiB)."),
    plan: UUID | None = None,
    plan_revision: UUID | None = None,
    strategy: str | None = None,
    api: str = API,
) -> None:
    """Create a run: shows the expanded plan and unavailable operations before execution."""
    values: dict[str, Any] = {}
    if inputs is not None:
        with inputs.open("rb") as handle:
            raw = handle.read(65_537)
        if len(raw) > 65_536:
            raise typer.BadParameter("Inputs exceed 64 KiB.")
        loaded = json.loads(raw)
        if not isinstance(loaded, dict):
            raise typer.BadParameter("Inputs must be a JSON object.")
        values = loaded
    reference = None
    if plan is not None or plan_revision is not None or strategy is not None:
        if plan is None or plan_revision is None or strategy is None:
            raise typer.BadParameter("--plan, --plan-revision and --strategy go together.")
        reference = PlanRef(plan=plan, revision=plan_revision, strategy=strategy)
    body = RunCreate(
        request_id=uuid4(),
        version=version,
        closure_digest=digest,
        snapshot=snapshot,
        snapshots=compare,
        inputs=values,
        plan=reference,
    )
    output(call(api, _project(project, "/skill-runs"), body.model_dump(mode="json")))


@app.command()
def runs(project: UUID, cursor: str | None = None, api: str = API) -> None:
    """List skill runs."""
    output(call(api, _project(project, "/skill-runs", cursor=cursor)))


@app.command()
def show(project: UUID, run_id: UUID, api: str = API) -> None:
    """Show a run: steps, pending decisions, budgets, completion and verification."""
    output(call(api, _project(project, f"/skill-runs/{run_id}")))


@app.command()
def advance(
    project: UUID,
    run_id: UUID,
    revision: int = typer.Option(..., help="Expected run revision."),
    ordinal: int | None = typer.Option(None, help="Paused step to resume."),
    kind: str | None = typer.Option(
        None, help="plan | build | verification | investigation | external | disclosure"
    ),
    record: list[str] = typer.Option([], help="Linked record field as name=UUID."),
    disclosure_digest: str | None = typer.Option(None, help="Exact digest being confirmed."),
    api: str = API,
) -> None:
    """Advance one step, or resume one paused step with an authorized record."""
    link = None
    if ordinal is not None or kind is not None:
        fields: dict[str, str] = {}
        for item in record:
            name, _, value = item.partition("=")
            fields[name] = value
        link = StepLink.model_validate(
            {"ordinal": ordinal, "kind": kind, "record": fields, "digest": disclosure_digest}
        )
    body = Advance(request_id=uuid4(), expected_revision=revision, link=link)
    output(
        call(
            api,
            _project(project, f"/skill-runs/{quote(str(run_id))}/advance"),
            body.model_dump(mode="json"),
        )
    )


@app.command()
def cancel(
    project: UUID,
    run_id: UUID,
    revision: int = typer.Option(..., help="Expected revision."),
    api: str = API,
) -> None:
    """Stop further admissions; an in-flight step still settles and stays visible."""
    body = Cancel(request_id=uuid4(), expected_revision=revision)
    output(
        call(api, _project(project, f"/skill-runs/{run_id}/cancel"), body.model_dump(mode="json"))
    )


@app.command()
def handoffs(project: UUID, run_id: UUID, api: str = API) -> None:
    """Show conditional Investigator/Plan questions and reviewable memory suggestions."""
    output(call(api, _project(project, f"/skill-runs/{run_id}/handoffs")))
