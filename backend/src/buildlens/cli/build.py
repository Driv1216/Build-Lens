"""Explicit operator controls for approved private candidate workflows."""

import json
from enum import StrEnum
from pathlib import Path
from typing import Annotated
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import ProxyHandler, Request, build_opener
from uuid import UUID, uuid4

import typer

from buildlens.cli.investigate import NoRedirect, output
from buildlens.core.config import get_settings
from buildlens.domain.source import digest as canonical_digest

app = typer.Typer(help="Manage approved private Build candidates through the local API.")


class VerificationAction(StrEnum):
    prepare = "prepare"
    get = "get"
    approve = "approve"
    advance = "advance"
    recover = "recover"


@app.command()
def verification(
    project: UUID,
    run: UUID,
    action: VerificationAction,
    session: UUID | None = None,
    payload: Path | None = None,
    policy: Annotated[
        Path | None, typer.Option(help="Repository policy JSON to pin when preparing.")
    ] = None,
    api: str = "http://127.0.0.1:8000/api/v1",
) -> None:
    """Review an exact specification and advance one native check at a time."""
    if action != VerificationAction.prepare and session is None:
        raise typer.BadParameter("Provide --session for this verification action.")
    path = (
        f"/{run}/verification/prepare"
        if action == VerificationAction.prepare
        else f"/{run}/verification/{session}"
    )
    if action not in {VerificationAction.prepare, VerificationAction.get}:
        path += "/" + action.value
    body = None if action == VerificationAction.get else read_request(payload) if payload else None
    if action != VerificationAction.get and body is None:
        raise typer.BadParameter("Provide --payload with the exact reviewed request JSON.")
    if policy is not None:
        if action != VerificationAction.prepare or not isinstance(body, dict):
            raise typer.BadParameter("Use --policy only with the prepare action.")
        body = {**body, "policy": read_request(policy)}
    # One check may boot several VMs, so the client waits as long as the server allows.
    seconds = (
        get_settings().build_verification_timeout_seconds + 30
        if action == VerificationAction.advance
        else 150
    )
    output(call(api, project, path, body, seconds))


@app.command("list")
def list_builds(
    project: UUID,
    cursor: str | None = None,
    limit: int = 20,
    api: str = "http://127.0.0.1:8000/api/v1",
) -> None:
    """List Builds of one project, newest first."""
    output(call(api, project, "?" + page(cursor, limit)))


@app.command()
def verifications(
    project: UUID,
    run: UUID,
    cursor: str | None = None,
    limit: int = 20,
    api: str = "http://127.0.0.1:8000/api/v1",
) -> None:
    """List verification sessions of one Build, including failed and abandoned ones."""
    output(call(api, project, f"/{run}/verifications?" + page(cursor, limit)))


def page(cursor: str | None, limit: int) -> str:
    return urlencode({"limit": limit, **({"cursor": cursor} if cursor else {})})


@app.command()
def next_actions(project: UUID, run: UUID, api: str = "http://127.0.0.1:8000/api/v1") -> None:
    """Show which steps can move this Build forward."""
    output(call(api, project, f"/{run}/next-actions"))


class ApplicationAction(StrEnum):
    preview = "preview"
    apply = "apply"
    get = "get"
    recover = "recover"
    recovery_preview = "recovery-preview"
    recovery = "recovery"


@app.command("application")
def application(
    project: UUID,
    run: UUID,
    action: ApplicationAction,
    verification_id: UUID | None = None,
    execution: UUID | None = None,
    payload: Path | None = None,
    api: str = "http://127.0.0.1:8000/api/v1",
) -> None:
    """Review changes, accept and apply them, or finish or undo a partial application.

    A preview accepts --payload with explanations for failing receipts and acceptance of
    partial evidence. recovery-preview and recovery take the action "complete" or "restore".
    """
    path = f"/{run}/application"
    if action == ApplicationAction.preview:
        if verification_id is None:
            raise typer.BadParameter("Provide --verification-id for completed evidence.")
        path += f"/preview/{verification_id}"
    elif action != ApplicationAction.apply:
        if execution is None:
            raise typer.BadParameter("Provide --execution for the application journal.")
        path += (
            f"/{execution}"
            + {
                ApplicationAction.get: "",
                ApplicationAction.recover: "/recover",
                ApplicationAction.recovery_preview: "/recovery/preview",
                ApplicationAction.recovery: "/recovery",
            }[action]
        )
    body = read_request(payload) if payload else None
    if action not in {ApplicationAction.preview, ApplicationAction.get} and body is None:
        raise typer.BadParameter("Provide --payload with exact acceptance or recovery JSON.")
    output(call(api, project, path, body))


@app.command()
def install_runtime(
    destination: Path,
    kernel: Path,
    initramfs: Path,
    modules: Path,
    supervisor: Path,
    helper: Path,
    release: str = "operator-local",
    vcpus: int = 2,
    memory_mib: int = 2048,
    writable_disk_mib: int = 8192,
) -> None:
    """Install an operator-trusted, measured ARM64 runtime outside repository directories."""
    from buildlens.domain.build_budget import VMBudget
    from buildlens.infrastructure.build_runtime import install_runtime as install

    fingerprint = install(
        destination,
        kernel,
        initramfs,
        modules,
        supervisor,
        helper,
        release,
        VMBudget(vcpus=vcpus, memory_mib=memory_mib, writable_disk_mib=writable_disk_mib),
    )
    output({"environment_image": fingerprint, "runtime_root": str(destination)})


@app.command()
def diagnose(
    project: UUID,
    run: UUID,
    generation: int,
    job: Path,
    api: str = "http://127.0.0.1:8000/api/v1",
    request_id: UUID | None = None,
) -> None:
    """Execute one registered diagnostic in the admitted VM."""
    output(
        call(
            api,
            project,
            f"/{run}/diagnostics",
            {
                "generation": generation,
                "request": str(request_id or uuid4()),
                "job": read_request(job),
            },
        )
    )


@app.command()
def diagnostic_output(
    project: UUID, run: UUID, execution: UUID, api: str = "http://127.0.0.1:8000/api/v1"
) -> None:
    output(call(api, project, f"/{run}/diagnostics/{execution}"))


@app.command()
def freeze_scenario(
    project: UUID, run: UUID, execution: UUID, api: str = "http://127.0.0.1:8000/api/v1"
) -> None:
    """Read frozen completed actions; approve an expected-value oracle separately in Verify."""
    output(call(api, project, f"/{run}/diagnostics/{execution}/scenario"))


@app.command()
def localize_runtime(
    project: UUID,
    run: UUID,
    execution: UUID,
    bindings: Path,
    api: str = "http://127.0.0.1:8000/api/v1",
) -> None:
    """Inspect independently bound runtime properties and compatible candidate regions."""
    output(
        call(api, project, f"/{run}/diagnostics/{execution}/localization", read_request(bindings))
    )


def read_request(path: Path) -> object:
    with path.open("rb") as source:
        raw = source.read(262145)
    if len(raw) > 262144:
        raise typer.BadParameter("Build request exceeds 256 KiB.")
    try:
        return json.loads(raw)
    except (ValueError, UnicodeError):
        raise typer.BadParameter("Build request must contain valid JSON.") from None


def call(
    api: str, project: UUID, path: str = "", body: object | None = None, seconds: float = 150
) -> object:
    return call_endpoint(api, f"/projects/{project}/builds" + path, body, seconds)


def call_endpoint(api: str, path: str, body: object | None = None, seconds: float = 150) -> object:
    parsed = urlsplit(api)
    if (
        parsed.scheme != "http"
        or parsed.hostname not in {"localhost", "127.0.0.1"}
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
    ):
        raise typer.BadParameter("Use an explicit loopback HTTP API URL.")
    credential = get_settings().build_operator_token
    if credential is None:
        raise typer.BadParameter("Configure BUILDLENS_BUILD_OPERATOR_TOKEN for this operator.")
    token = credential.get_secret_value()
    if len(token) < 32:
        raise typer.BadParameter(
            "The Build operator credential must contain at least 32 characters."
        )
    request = Request(
        api.rstrip("/") + path,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"Content-Type": "application/json", "Authorization": "Bearer " + token},
    )
    try:
        with build_opener(ProxyHandler({}), NoRedirect()).open(
            request, timeout=seconds
        ) as response:
            raw = response.read(8 * 1024 * 1024 + 1)
        if len(raw) > 8 * 1024 * 1024:
            raise ValueError("Build response exceeds the limit")
        return json.loads(raw)
    except (HTTPError, URLError, ValueError, OSError) as error:
        code = f"HTTP_{error.code}" if isinstance(error, HTTPError) else type(error).__name__
        typer.echo(json.dumps({"code": code, **refusal(error)}), err=True)
        raise typer.Exit(1) from None


def refusal(error: Exception) -> dict[str, object]:
    """The server's stable code and bounded detail, so an operator can see what to do next."""
    if not isinstance(error, HTTPError):
        return {}
    try:
        detail = json.loads(error.read(65536)).get("detail")
    except (ValueError, OSError, AttributeError):
        return {}
    if not isinstance(detail, dict):
        return {}
    return {
        name: detail[key]
        for key, name in (("code", "reason"), ("reason", "cause"), ("detail", "detail"))
        if key in detail
    }


@app.command()
def pair(project: UUID, api: str = "http://127.0.0.1:8000/api/v1") -> None:
    """Issue a single-use browser pairing code for this project."""
    output(call_endpoint(api, "/build-sessions/pair", {"project": str(project)}))


@app.command()
def digest(request: Path) -> None:
    """Print the canonical digest of a saved grant or state for exact confirmation."""
    typer.echo(canonical_digest(read_request(request)))


@app.command()
def preview(project: UUID, request: Path, api: str = "http://127.0.0.1:8000/api/v1") -> None:
    """Capture an approved Plan's admitted baseline and preview the exact execution grant."""
    output(call(api, project, "/preview", read_request(request)))


@app.command()
def prepare(project: UUID, grant: Path, api: str = "http://127.0.0.1:8000/api/v1") -> None:
    """Create the private candidate using a reviewed grant and matching source."""
    output(call(api, project, body=read_request(grant)))


@app.command()
def status(project: UUID, run: UUID, api: str = "http://127.0.0.1:8000/api/v1") -> None:
    output(call(api, project, f"/{run}"))


@app.command()
def approve(
    project: UUID,
    run: UUID,
    generation: int,
    digest: str,
    api: str = "http://127.0.0.1:8000/api/v1",
    request_id: UUID | None = None,
) -> None:
    output(
        call(
            api,
            project,
            f"/{run}/approve",
            {
                "generation": generation,
                "confirmation": digest,
                "request": str(request_id or uuid4()),
            },
        )
    )


@app.command()
def edit(
    project: UUID,
    run: UUID,
    generation: int,
    task: str,
    batch: Path,
    api: str = "http://127.0.0.1:8000/api/v1",
    request_id: UUID | None = None,
) -> None:
    output(
        call(
            api,
            project,
            f"/{run}/edit",
            {
                "generation": generation,
                "request": str(request_id or uuid4()),
                "task": task,
                "batch": read_request(batch),
            },
        )
    )


@app.command()
def complete_task(
    project: UUID,
    run: UUID,
    generation: int,
    task: str,
    no_change: Annotated[
        Path | None,
        typer.Option(help="JSON with rationale and evidence for a task that needs no edit."),
    ] = None,
    api: str = "http://127.0.0.1:8000/api/v1",
    request_id: UUID | None = None,
) -> None:
    output(
        call(
            api,
            project,
            f"/{run}/complete-task",
            {
                "generation": generation,
                "request": str(request_id or uuid4()),
                "task": task,
                **({"no_change": read_request(no_change)} if no_change else {}),
            },
        )
    )


@app.command()
def cancel(
    project: UUID,
    run: UUID,
    generation: int,
    api: str = "http://127.0.0.1:8000/api/v1",
    request_id: UUID | None = None,
) -> None:
    output(
        call(
            api,
            project,
            f"/{run}/cancel",
            {
                "generation": generation,
                "request": str(request_id or uuid4()),
            },
        )
    )


@app.command()
def rollback(
    project: UUID,
    run: UUID,
    generation: int,
    checkpoint: str,
    api: str = "http://127.0.0.1:8000/api/v1",
    request_id: UUID | None = None,
) -> None:
    output(
        call(
            api,
            project,
            f"/{run}/rollback",
            {
                "generation": generation,
                "request": str(request_id or uuid4()),
                "checkpoint": checkpoint,
            },
        )
    )


@app.command()
def obligations(
    project: UUID,
    run: UUID,
    api: str = "http://127.0.0.1:8000/api/v1",
) -> None:
    """Inspect native obligations and their minimum admissible evidence tiers."""
    output(call(api, project, f"/{run}/obligations"))


@app.command()
def search(
    project: UUID,
    run: UUID,
    checkpoint: str,
    query: str,
    after: str = "",
    api: str = "http://127.0.0.1:8000/api/v1",
) -> None:
    arguments = urlencode({"checkpoint": checkpoint, "q": query, "after": after})
    output(call(api, project, f"/{run}/search?{arguments}"))


@app.command()
def events(
    project: UUID,
    run: UUID,
    after: int = 0,
    api: str = "http://127.0.0.1:8000/api/v1",
) -> None:
    output(call(api, project, f"/{run}/events?{urlencode({'after': after})}"))


@app.command()
def extend_budget(
    project: UUID,
    run: UUID,
    generation: int,
    proposal: Path,
    digest: str,
    api: str = "http://127.0.0.1:8000/api/v1",
    request_id: UUID | None = None,
) -> None:
    output(
        call(
            api,
            project,
            f"/{run}/extend-budget",
            {
                "generation": generation,
                "request": str(request_id or uuid4()),
                "proposal": read_request(proposal),
                "confirmation": digest,
            },
        )
    )


@app.command()
def recover_edit(
    project: UUID,
    run: UUID,
    generation: int,
    state_digest: str,
    api: str = "http://127.0.0.1:8000/api/v1",
    request_id: UUID | None = None,
) -> None:
    output(
        call(
            api,
            project,
            f"/{run}/recover-edit",
            {
                "generation": generation,
                "request": str(request_id or uuid4()),
                "confirmation": state_digest,
            },
        )
    )


@app.command()
def analyze(
    project: UUID,
    run: UUID,
    checkpoint: str,
    paths: list[str],
    api: str = "http://127.0.0.1:8000/api/v1",
) -> None:
    """Refresh at most ten current candidate files without republishing project intelligence."""
    output(
        call(api, project, f"/{run}/candidate-analysis", {"checkpoint": checkpoint, "paths": paths})
    )


@app.command()
def invalidate(
    project: UUID,
    run: UUID,
    checkpoint: str,
    changed: list[str],
    after: str = "",
    api: str = "http://127.0.0.1:8000/api/v1",
) -> None:
    """Inspect one bounded page of observed candidate dependency invalidation."""
    output(
        call(
            api,
            project,
            f"/{run}/candidate-invalidation",
            {
                "checkpoint": checkpoint,
                "changed": changed,
                "after": after,
            },
        )
    )


@app.command()
def collect_workspace(
    project: UUID,
    run: UUID,
    generation: int,
    state_digest: str,
    api: str = "http://127.0.0.1:8000/api/v1",
    request_id: UUID | None = None,
) -> None:
    """Reclaim unpublished objects of a cancelled or applied run; keep all accepted history."""
    output(
        call(
            api,
            project,
            f"/{run}/collect-workspace",
            {
                "generation": generation,
                "request": str(request_id or uuid4()),
                "confirmation": state_digest,
            },
        )
    )


@app.command()
def agent_preview(
    project: UUID,
    run: UUID,
    generation: int,
    context: Path,
    api: str = "http://127.0.0.1:8000/api/v1",
    request_id: UUID | None = None,
) -> None:
    """Prepare the exact model request. Context JSON contains an optional paths list."""
    body = read_request(context)
    if not isinstance(body, dict) or set(body) - {"paths"}:
        raise typer.BadParameter("Context must contain only paths.")
    output(
        call(
            api,
            project,
            f"/{run}/agent/preview",
            {
                **body,
                "generation": generation,
                "request": str(request_id or uuid4()),
            },
        )
    )


@app.command()
def agent_generate(
    project: UUID,
    run: UUID,
    generation: int,
    outbound_digest: str,
    api: str = "http://127.0.0.1:8000/api/v1",
    request_id: UUID | None = None,
) -> None:
    """Approve one exact outbound request and retain one typed model decision."""
    output(
        call(
            api,
            project,
            f"/{run}/agent/generate",
            {
                "generation": generation,
                "request": str(request_id or uuid4()),
                "confirmation": outbound_digest,
            },
        )
    )


@app.command()
def agent_advance(
    project: UUID,
    run: UUID,
    generation: int,
    api: str = "http://127.0.0.1:8000/api/v1",
    request_id: UUID | None = None,
) -> None:
    """Execute one retained proposal through native authority checks."""
    output(
        call(
            api,
            project,
            f"/{run}/agent/advance",
            {
                "generation": generation,
                "request": str(request_id or uuid4()),
            },
        )
    )


@app.command()
def agent_recover(
    project: UUID,
    run: UUID,
    generation: int,
    state_digest: str,
    api: str = "http://127.0.0.1:8000/api/v1",
    request_id: UUID | None = None,
) -> None:
    """Fence an interrupted native coding round without restoring consumed authority."""
    output(
        call(
            api,
            project,
            f"/{run}/agent/recover",
            {
                "generation": generation,
                "request": str(request_id or uuid4()),
                "confirmation": state_digest,
            },
        )
    )


@app.command()
def agent_resume(
    project: UUID,
    run: UUID,
    generation: int,
    state_digest: str,
    api: str = "http://127.0.0.1:8000/api/v1",
    request_id: UUID | None = None,
) -> None:
    """Approve resumption while preserving charges and failure counts."""
    output(
        call(
            api,
            project,
            f"/{run}/agent/resume",
            {
                "generation": generation,
                "request": str(request_id or uuid4()),
                "confirmation": state_digest,
            },
        )
    )


@app.command()
def runtime_variants(
    project: UUID,
    run: UUID,
    execution: UUID,
    payload: Path,
    preview: bool = True,
    api: str = "http://127.0.0.1:8000/api/v1",
) -> None:
    """Preview or explicitly approve bounded fresh diagnostic variants."""
    suffix = "/preview" if preview else ""
    output(
        call(
            api, project, f"/{run}/diagnostics/{execution}/variants" + suffix, read_request(payload)
        )
    )
