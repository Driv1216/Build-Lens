"""Operator commands for the model catalog and per-project routing policy.

They use the database directly, so routing can be prepared while it is still disabled. Only
``models probe`` contacts anything, and only a registered loopback server.
"""

import asyncio
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any, Literal, cast
from uuid import UUID

import typer
from pydantic import ValidationError
from sqlalchemy.exc import SQLAlchemyError

from buildlens.application.tools import ToolError
from buildlens.core.config import get_settings
from buildlens.domain.routing import CatalogDraft, PolicyDraft, Server
from buildlens.infrastructure.routing_desk import Explain, RoutingDesk, from_settings, read_prices
from buildlens.infrastructure.runtime import LocalRuntime

models = typer.Typer(help="Manage the catalog of models BuildLens may use.")
route = typer.Typer(help="Choose models per task, and explain, replay or compare the choices.")
_AUTHOR = "cli"
_SERVERS = ("ollama", "lmstudio", "llama_cpp", "mlx", "other")


def _run(call: Callable[[RoutingDesk], Any]) -> None:
    runtime = LocalRuntime(get_settings())
    try:
        value = call(RoutingDesk(runtime))
        if hasattr(value, "__await__"):
            value = asyncio.run(value)
        typer.echo(json.dumps(value, ensure_ascii=True, sort_keys=True, indent=2))
    except ToolError as error:
        typer.echo(json.dumps({"code": error.code, "outcome": error.outcome}), err=True)
        raise typer.Exit(1) from None
    except SQLAlchemyError:
        typer.echo('{"code":"ROUTING_DATABASE_UNAVAILABLE"}', err=True)
        raise typer.Exit(1) from None
    except ValidationError as error:
        problems = [
            {"at": ".".join(map(str, item["loc"])), "problem": item["msg"]}
            for item in error.errors(include_input=False, include_url=False)[:8]
        ]
        typer.echo(json.dumps({"code": "INVALID_ROUTING_REQUEST", "problems": problems}), err=True)
        raise typer.Exit(2) from None
    except (ValueError, OSError) as error:
        detail = str(error) if type(error) is ValueError else type(error).__name__
        typer.echo(json.dumps({"code": "INVALID_ROUTING_REQUEST", "detail": detail}), err=True)
        raise typer.Exit(2) from None
    finally:
        asyncio.run(runtime.close())


def _read(path: Path) -> bytes:
    with path.open("rb") as stream:
        data = stream.read(262_145)
    if len(data) > 262_144:
        raise ValueError("The file is larger than 256 KiB")
    return data


# ------------------------------------------------------------------ models


@models.command("list")
def list_models() -> None:
    """Show the newest catalog revision, its prices and operator attestations."""
    _run(lambda desk: desk.models())


@models.command("import")
def import_models(
    file: Path | None = typer.Option(None, "--file", help="A complete catalog as JSON."),
    from_settings_: bool = typer.Option(
        False, "--from-settings", help="Catalogue the models configured today."
    ),
    context: list[str] = typer.Option([], "--context", help="KEY=TOKENS, once per model."),
    prices: Path | None = typer.Option(None, "--prices", help="Dated prices as JSON, by model."),
    server: str = typer.Option("other", "--server", help=" | ".join(_SERVERS)),
    project: UUID | None = typer.Option(
        None, "--project", help="Also pin the configured models for this project."
    ),
) -> None:
    """Append a catalog revision. Prices stay unknown unless you supply them."""
    if (file is None) == (not from_settings_):
        raise typer.BadParameter("Pass either --file or --from-settings.")
    if file is not None and (context or prices or project):
        raise typer.BadParameter("--context, --prices and --project need --from-settings.")
    if server not in _SERVERS:
        raise typer.BadParameter("Unknown --server.")

    def action(desk: RoutingDesk) -> Any:
        revision = desk.models()["revision"]
        if file is not None:
            return desk.import_catalog(
                CatalogDraft.model_validate_json(_read(file)), _AUTHOR, revision
            )
        windows = {}
        for item in context:
            key, separator, value = item.rpartition("=")
            if not separator or not value.isdigit():
                raise ValueError("--context needs KEY=TOKENS")
            windows[key] = int(value)
        catalog, policy = from_settings(
            desk.settings,
            windows,
            read_prices(_read(prices)) if prices else {},
            cast(Server, server),
        )
        expected = desk.store.policy_revision(project) if project else 0
        result = desk.import_catalog(catalog, _AUTHOR, revision)
        if project:
            result["policy"] = desk.set_policy(project, policy, "active", expected)
        return result

    _run(action)


@models.command()
def attest(
    key: str,
    weights_digest: str = typer.Option(..., "--weights-digest"),
    cloud_features_disabled: bool = typer.Option(False, "--cloud-features-disabled"),
) -> None:
    """State that this loopback server runs these weights on this machine only."""
    if not cloud_features_disabled:
        raise typer.BadParameter("Pass --cloud-features-disabled after checking the server.")
    _run(lambda desk: desk.store.attest(key, weights_digest, _AUTHOR).model_dump(mode="json"))


@models.command()
def revoke(attestation: UUID) -> None:
    """Withdraw an attestation. Routes that relied on it become stale."""

    def action(desk: RoutingDesk) -> Any:
        desk.store.revoke(attestation)
        return desk.models()

    _run(action)


@models.command()
def probe(key: str) -> None:
    """Ask a registered loopback server which model and context window it serves."""
    _run(lambda desk: desk.probe(key))


# ------------------------------------------------------------------ route


@route.command()
def policy(project: UUID) -> None:
    """Show the active and shadow policies."""
    _run(lambda desk: desk.policy(project))


@route.command("set")
def set_policy(project: UUID, file: Path, shadow: bool = typer.Option(False, "--shadow")) -> None:
    """Activate a policy, or evaluate it beside the active one with --shadow."""
    state: Literal["active", "shadow"] = "shadow" if shadow else "active"

    def action(desk: RoutingDesk) -> Any:
        draft = PolicyDraft.model_validate_json(_read(file))
        return desk.set_policy(project, draft, state, desk.store.policy_revision(project))

    _run(action)


@route.command()
def rebind(project: UUID) -> None:
    """Re-activate the same rules against the newest catalog revision."""

    def action(desk: RoutingDesk) -> Any:
        current = desk.store.policy(project)
        if current is None:
            raise ToolError("POLICY_MISSING")
        return desk.set_policy(
            project,
            PolicyDraft(rules=current.rules),
            "active",
            desk.store.policy_revision(project),
        )

    _run(action)


@route.command("stop-shadow")
def stop_shadow(project: UUID) -> None:
    """Stop evaluating the shadow policy. Its retained decisions stay."""
    _run(lambda desk: desk.stop_shadow(project))


@route.command("shadow")
def shadow_report(project: UUID) -> None:
    """Compare shadow decisions with the active ones: cost and eligibility, not quality."""
    _run(lambda desk: desk.shadow(project))


@route.command()
def explain(project: UUID, file: Path) -> None:
    """Show every candidate and rejection for a request description. Sends nothing."""
    _run(lambda desk: desk.explain(project, Explain.model_validate_json(_read(file))))


@route.command()
def decisions(
    project: UUID,
    decision: UUID | None = typer.Option(None, "--decision"),
    task: str | None = typer.Option(None, "--task"),
    limit: int = typer.Option(50, min=1, max=200),
    offset: int = typer.Option(0, min=0),
) -> None:
    """List retained decisions, or show one with its candidates and reported usage."""
    _run(
        lambda desk: (
            desk.decision(project, decision)
            if decision
            else desk.decisions(project, task, None, limit, offset)
        )
    )


@route.command()
def replay(project: UUID, file: Path | None = typer.Option(None, "--policy")) -> None:
    """Re-decide retained requests offline: cost and eligibility, not quality."""
    _run(
        lambda desk: desk.replay(
            project, PolicyDraft.model_validate_json(_read(file)) if file else None
        )
    )


@route.command()
def evidence(
    project: UUID, experiment: UUID | None = typer.Option(None, "--import-experiment")
) -> None:
    """List quality evidence, or import a finished model comparison experiment."""
    _run(
        lambda desk: (
            desk.import_evidence(project, experiment) if experiment else desk.evidence_view(project)
        )
    )
