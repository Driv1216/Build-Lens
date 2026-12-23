"""Operator client. Every mutation is one explicit, bounded request."""

from enum import StrEnum
from pathlib import Path
from uuid import UUID

import typer

from buildlens.cli.build import call_endpoint, output, read_request

app = typer.Typer(help="Inspect native traces, evaluations, failure cases and disclosure requests.")
API = "http://127.0.0.1:8000/api/v1"


class Collection(StrEnum):
    traces = "traces"
    anchors = "anchors"
    datasets = "datasets"
    experiments = "experiments"
    trials = "trials"
    reviews = "reviews"
    archives = "archives"
    failures = "failures"
    findings = "findings"
    regressions = "regressions"
    exports = "exports"
    attempts = "attempts"
    feedback = "feedback"


class Action(StrEnum):
    judge = "judge"
    bundles = "bundles"
    history = "history"
    retention = "retention"
    datasets = "datasets"
    register = "register"
    control = "control"
    reviews = "reviews"
    archives = "archives"
    failures = "failures"
    findings = "findings"
    promote = "promote"
    preview = "preview"
    dispatch = "dispatch"


@app.command()
def records(
    project: UUID,
    kind: Collection,
    key: UUID | None = None,
    owner: UUID | None = None,
    offset: int = 0,
    api: str = API,
) -> None:
    path = f"/projects/{project}/observability/records/{kind.value}"
    query = f"?offset={offset}" + (f"&owner={owner}" if owner else "")
    output(call_endpoint(api, path + (f"/{key}" if key else query)))


@app.command()
def submit(project: UUID, action: Action, payload: Path, api: str = API) -> None:
    """Send the reviewed JSON for one operation. Preview, approval and delivery are separate."""
    output(
        call_endpoint(
            api, f"/projects/{project}/observability/{action.value}", read_request(payload)
        )
    )


@app.command()
def report(project: UUID, experiment: UUID, judge: str | None = None, api: str = API) -> None:
    if judge and (len(judge) != 64 or any(c not in "0123456789abcdef" for c in judge)):
        raise typer.BadParameter("Provide a SHA-256 judge configuration digest.")
    path = f"/projects/{project}/observability/reports/{experiment}"
    output(call_endpoint(api, path + ("?judge=" + judge if judge else "")))


@app.command()
def packet(project: UUID, trial: UUID, api: str = API) -> None:
    output(call_endpoint(api, f"/projects/{project}/observability/packets/{trial}"))


@app.command()
def health(project: UUID, api: str = API) -> None:
    output(call_endpoint(api, f"/projects/{project}/observability/health"))


@app.command()
def analytics(project: UUID, limit: int = 25, api: str = API) -> None:
    output(call_endpoint(api, f"/projects/{project}/observability/analytics?limit={limit}"))


@app.command("advance")
def advance_trials(
    project: UUID, experiment: UUID, slots: int = typer.Option(1, min=1, max=512), api: str = API
) -> None:
    """Advance at most the requested number of local or retained trials, stopping on any gap."""
    root = f"/projects/{project}/observability"
    expected_cursor: int | None = None
    for _ in range(slots):
        row = call_endpoint(api, root + f"/records/experiments/{experiment}")
        if not isinstance(row, dict) or not isinstance(row.get("payload"), dict):
            raise typer.BadParameter("Experiment details unavailable.")
        cursor = row["payload"]["cursor"]
        if row["state"] != "ready" or (expected_cursor is not None and expected_cursor != cursor):
            output({"state": row["state"], "cursor": cursor})
            return
        trial = call_endpoint(
            api,
            root + "/control",
            {
                "experiment": str(experiment),
                "fingerprint": row["fingerprint"],
                "action": "advance",
            },
        )
        output(trial)
        if (
            not isinstance(trial, dict)
            or trial.get("state") != "scored"
            or trial.get("observed", {}).get("gaps")
        ):
            return
        expected_cursor = cursor + 1
