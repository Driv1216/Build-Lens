"""``buildlens integrations``: terminal controls for Stage 35 through the loopback API.

Terminal-only decisions (connection grants, catalog trust, CI profile approval) are sent with
the local operator credential. Approval of an external action needs the exact preview ID and its
digest; there is no blanket ``--yes``. Secrets are entered with a hidden prompt and written to the
OS secret store locally; they are never sent to the API, printed or logged.
"""

from __future__ import annotations

import getpass
import json
from pathlib import Path
from typing import Any, TypeVar, cast
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlsplit
from urllib.request import ProxyHandler, Request, build_opener
from uuid import UUID, uuid4

import typer
from pydantic import BaseModel, SecretStr, ValidationError

from buildlens.api.external_auth import confirmation_digest
from buildlens.api.external_schemas import (
    Authorize,
    CatalogReview,
    CIApprove,
    CIProfileCreate,
    ConnectionCreate,
)
from buildlens.cli.investigate import NoRedirect, output
from buildlens.core.config import get_settings
from buildlens.domain.external import CredentialRef, PreviewRequest

app = typer.Typer(help="Govern external connections and approved actions (Milestone G).")
API = "http://127.0.0.1:8000/api/v1"
M = TypeVar("M", bound=BaseModel)
_LIMIT = 8 * 1024 * 1024
_ERROR_FIELDS = ("code", "kind", "attempt", "confirmation_digest")


def _payload(path: Path, schema: type[M]) -> M:
    with path.open("rb") as source:
        raw = source.read(262_145)
    if len(raw) > 262_144:
        raise typer.BadParameter("Request exceeds 256 KiB.")
    try:
        return cast(M, schema.model_validate_json(raw))
    except ValidationError:
        raise typer.BadParameter("Request does not match the expected contract.") from None


def _confirm(body: BaseModel, expected: str | None) -> None:
    """A browser preview shows this digest; the terminal confirms the identical request."""
    actual = confirmation_digest(body.model_dump(mode="json"))
    if expected is not None and expected != actual:
        raise typer.BadParameter("The request differs from the previewed confirmation digest.")


def call(api: str, path: str, body: object | None = None) -> Any:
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
    if credential is None or len(credential.get_secret_value()) < 32:
        raise typer.BadParameter("Configure BUILDLENS_BUILD_OPERATOR_TOKEN (32+ characters).")
    request = Request(
        api.rstrip("/") + path,
        data=json.dumps(body).encode() if body is not None else None,
        headers={
            "Content-Type": "application/json",
            "Authorization": "Bearer " + credential.get_secret_value(),
        },
        method="POST" if body is not None else "GET",
    )
    try:
        with build_opener(ProxyHandler({}), NoRedirect()).open(request, timeout=60) as response:
            raw = response.read(_LIMIT + 1)
        if len(raw) > _LIMIT:
            raise ValueError("Response exceeds the limit")
        return json.loads(raw)
    except HTTPError as error:
        detail: dict[str, object] = {"status": error.code}
        try:
            data = json.loads(error.read(65_536)).get("detail")
            if isinstance(data, dict):
                detail |= {key: data[key] for key in _ERROR_FIELDS if key in data}
        except (ValueError, AttributeError, OSError):
            pass
        typer.echo(json.dumps(detail, sort_keys=True), err=True)
        raise typer.Exit(1) from None
    except (URLError, ValueError, OSError) as error:
        typer.echo(json.dumps({"code": type(error).__name__}), err=True)
        raise typer.Exit(1) from None


def _project(project: UUID, suffix: str) -> str:
    return f"/projects/{project}{suffix}"


@app.command()
def status(project: UUID, api: str = API) -> None:
    """Show which Milestone G controls are enabled and the secret store availability."""
    output(call(api, _project(project, "/integrations/status")))


@app.command()
def profiles(project: UUID, api: str = API) -> None:
    """List the six reviewed provider profiles and their curated operations."""
    output(call(api, _project(project, "/integrations/profiles")))


@app.command("store-secret")
def store_secret(service: str, account: str) -> None:
    """Provision a credential into the macOS Keychain with a hidden prompt (never the API)."""
    from buildlens.domain.external import ExternalError
    from buildlens.infrastructure.external_secrets import KeychainSecretStore

    try:
        ref = CredentialRef(store="macos_keychain", service=service, account=account)
    except ValidationError:
        raise typer.BadParameter("Use a buildlens.* service and a simple account name.") from None
    value = getpass.getpass("Secret (input hidden): ")
    if not value:
        raise typer.BadParameter("An empty secret was not stored.")
    try:
        KeychainSecretStore().write(ref, SecretStr(value))
    except ExternalError as error:
        typer.echo(json.dumps({"code": error.code}), err=True)
        raise typer.Exit(1) from None
    output({"credential_ref": ref.model_dump(mode="json")})


@app.command()
def digest(
    payload: Path,
    kind: str = typer.Option(..., help="connect | review-catalog | ci-approve | authorize"),
) -> None:
    """Print the terminal confirmation digest a paired browser shows for the same request."""
    schema: type[BaseModel] = {
        "connect": ConnectionCreate,
        "review-catalog": CatalogReview,
        "ci-approve": CIApprove,
        "authorize": Authorize,
    }.get(kind, ConnectionCreate)
    typer.echo(confirmation_digest(_payload(payload, schema).model_dump(mode="json")))


@app.command()
def connect(
    project: UUID, payload: Path, confirm_digest: str | None = None, api: str = API
) -> None:
    """Terminal-only: create a scoped connection grant from a reviewed request."""
    body = _payload(payload, ConnectionCreate)
    _confirm(body, confirm_digest)
    output(call(api, _project(project, "/connections"), body.model_dump(mode="json")))


@app.command()
def connections(project: UUID, cursor: str | None = None, api: str = API) -> None:
    suffix = "/connections" + (f"?cursor={quote(cursor, safe='')}" if cursor else "")
    output(call(api, _project(project, suffix)))


@app.command()
def connection(project: UUID, connection_id: UUID, api: str = API) -> None:
    output(call(api, _project(project, f"/connections/{connection_id}")))


@app.command()
def authorize(project: UUID, connection_id: UUID, expected_revision: int, api: str = API) -> None:
    """Terminal-only: start OAuth (PKCE S256); open the printed URL in your own browser."""
    output(
        call(
            api,
            _project(project, f"/connections/{connection_id}/authorize"),
            {"expected_revision": expected_revision},
        )
    )


@app.command()
def discover(
    project: UUID,
    connection_id: UUID,
    expected_revision: int,
    request_id: UUID | None = None,
    api: str = API,
) -> None:
    """Verify subjects and screen the remote catalog (new entries are quarantined)."""
    output(
        call(
            api,
            _project(project, f"/connections/{connection_id}/discover"),
            {"request_id": str(request_id or uuid4()), "expected_revision": expected_revision},
        )
    )


@app.command()
def catalog(project: UUID, connection_id: UUID, api: str = API) -> None:
    output(call(api, _project(project, f"/connections/{connection_id}/catalog")))


@app.command("review-catalog")
def review_catalog(
    project: UUID,
    connection_id: UUID,
    payload: Path,
    confirm_digest: str | None = None,
    api: str = API,
) -> None:
    """Terminal-only: approve or reject exact catalog entry digests."""
    body = _payload(payload, CatalogReview)
    _confirm(body, confirm_digest)
    output(
        call(
            api,
            _project(project, f"/connections/{connection_id}/catalog/review"),
            body.model_dump(mode="json"),
        )
    )


@app.command()
def revoke(
    project: UUID,
    connection_id: UUID,
    expected_revision: int,
    request_id: UUID | None = None,
    api: str = API,
) -> None:
    """Fence calls, invalidate the catalog, disable refresh and delete local credentials."""
    output(
        call(
            api,
            _project(project, f"/connections/{connection_id}/revoke"),
            {"request_id": str(request_id or uuid4()), "expected_revision": expected_revision},
        )
    )


@app.command("ci-propose")
def ci_propose(project: UUID, payload: Path, api: str = API) -> None:
    body = _payload(payload, CIProfileCreate)
    output(call(api, _project(project, "/ci-profiles"), body.model_dump(mode="json")))


@app.command("ci-profiles")
def ci_profiles(project: UUID, api: str = API) -> None:
    output(call(api, _project(project, "/ci-profiles")))


@app.command("ci-approve")
def ci_approve(
    project: UUID,
    profile: UUID,
    profile_digest: str,
    expected_revision: int,
    request_id: UUID | None = None,
    api: str = API,
) -> None:
    """Terminal-only: approve the exact CI execution profile digest."""
    body = CIApprove(
        request_id=request_id or uuid4(),
        profile_digest=profile_digest,
        expected_revision=expected_revision,
    )
    output(
        call(
            api, _project(project, f"/ci-profiles/{profile}/approve"), body.model_dump(mode="json")
        )
    )


@app.command()
def preview(project: UUID, payload: Path, api: str = API) -> None:
    """Prepare an exact preview (destination, payload, effects and data leaving the project)."""
    body = _payload(payload, PreviewRequest)
    output(call(api, _project(project, "/external/previews"), body.model_dump(mode="json")))


@app.command()
def approve(
    project: UUID,
    preview_id: UUID,
    preview_digest: str = typer.Option(..., "--digest", help="Exact digest shown in preview."),
    request_id: UUID | None = None,
    api: str = API,
) -> None:
    """Approve one exact preview. The digest must match the current preview; no blanket yes."""
    current = call(api, _project(project, f"/external/previews/{preview_id}"))
    if not isinstance(current, dict) or current.get("digest") != preview_digest:
        raise typer.BadParameter("The preview digest does not match the current preview.")
    output(
        call(
            api,
            _project(project, f"/external/previews/{preview_id}/approve"),
            {"request_id": str(request_id or uuid4()), "preview_digest": preview_digest},
        )
    )


@app.command()
def reconcile(
    project: UUID,
    attempt: UUID,
    expected_revision: int,
    request_id: UUID | None = None,
    api: str = API,
) -> None:
    """Reconcile an attempt whose delivery is unknown through a separately governed read."""
    output(
        call(
            api,
            _project(project, f"/external/attempts/{attempt}/reconcile"),
            {"request_id": str(request_id or uuid4()), "expected_revision": expected_revision},
        )
    )


@app.command("attempt")
def attempt_status(project: UUID, attempt: UUID, api: str = API) -> None:
    output(call(api, _project(project, f"/external/attempts/{attempt}")))


@app.command()
def attempts(project: UUID, cursor: str | None = None, api: str = API) -> None:
    suffix = "/external/attempts" + (f"?cursor={quote(cursor, safe='')}" if cursor else "")
    output(call(api, _project(project, suffix)))


@app.command()
def audit(project: UUID, cursor: str | None = None, api: str = API) -> None:
    suffix = "/external/audit" + (f"?cursor={quote(cursor, safe='')}" if cursor else "")
    output(call(api, _project(project, suffix)))
