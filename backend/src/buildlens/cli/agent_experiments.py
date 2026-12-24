"""Stage 38 operator commands over the existing observability API."""

from pathlib import Path
from uuid import UUID, uuid5

import typer
from pydantic import ValidationError

from buildlens.application.experiments import dataset_resolution
from buildlens.application.tools import ToolError
from buildlens.cli.build import call_endpoint, output, read_request
from buildlens.cli.observability import API
from buildlens.domain.agent_experiments import NOTICE, AgentTaskBinding
from buildlens.domain.experiments import Arm, Register, Revision
from buildlens.infrastructure.evaluation.milestone_g import authority

app = typer.Typer(help=NOTICE)


def revision(path: Path) -> Revision:
    try:
        data: Revision = Revision.model_validate(read_request(path))
    except ValidationError:
        raise typer.BadParameter("Invalid experiment revision.") from None
    if data.family != "agent_orchestration":
        raise typer.BadParameter("Expected an agent_orchestration dataset.")
    return data


@app.command()
def validate(dataset: Path, root: Path) -> None:
    """Check the revision and fixture digests in the local archive."""
    data = revision(dataset)
    try:
        pins = authority(data, str(root))
    except ToolError as exc:
        raise typer.BadParameter(exc.code) from None
    output(dict(qualification=NOTICE, authority=pins, resolution=dataset_resolution(data)))


@app.command()
def register(
    project: UUID,
    dataset: Path,
    request: UUID,
    environment: str,
    seed: int = typer.Option(29, min=0, max=2**31 - 1),
    api: str = API,
) -> None:
    """Freeze the dataset and register both controls with one seed and environment."""
    data = revision(dataset)
    binding = data.cases[0].binding
    assert isinstance(binding, AgentTaskBinding)
    if binding.model_source == "live":
        raise typer.BadParameter("LIVE_EXPERIMENT_DISABLED")
    if len(environment) != 64 or any(c not in "0123456789abcdef" for c in environment):
        raise typer.BadParameter("Expected an environment SHA-256 digest.")
    root = f"/projects/{project}/observability"
    saved = call_endpoint(api, root + "/datasets", data.model_dump(mode="json"))
    if not isinstance(saved, dict) or "id" not in saved:
        raise typer.BadParameter("Dataset registration unavailable.")
    runs = {}
    for arm in (
        Arm(name="single", strategy="agent.single.v1"),
        Arm(name="selfcheck", strategy="agent.single_selfcheck.v1"),
    ):
        plan = Register(
            dataset=UUID(saved["id"]),
            request=uuid5(request, arm.name),
            seed=seed,
            environment=environment,
            model_source=binding.model_source,
            arms=[arm, Arm(name="roles", strategy="agent.roles.v1")],
        )
        runs[arm.name] = call_endpoint(api, root + "/register", plan.model_dump(mode="json"))
    output(dict(qualification=NOTICE, comparisons=runs))


@app.command()
def run(
    project: UUID, experiment: UUID, slots: int = typer.Option(1, min=1, max=256), api: str = API
) -> None:
    """Advance bounded slots of one registered comparison."""
    root = f"/projects/{project}/observability"
    cursor = None
    for _ in range(slots):
        row = call_endpoint(api, root + f"/records/experiments/{experiment}")
        if not isinstance(row, dict) or row["payload"]["contract"]["registration"].get(
            "model_source"
        ) not in {"scripted", "replay"}:
            raise typer.BadParameter("Expected an offline agent comparison.")
        current = row["payload"]["cursor"]
        if row["state"] != "ready" or (cursor is not None and current != cursor):
            output(dict(qualification=NOTICE, state=row["state"], cursor=current))
            return
        trial = call_endpoint(
            api,
            root + "/control",
            dict(experiment=str(experiment), fingerprint=row["fingerprint"], action="advance"),
        )
        if not isinstance(trial, dict):
            raise typer.BadParameter("Trial unavailable.")
        obs = trial.get("observed", {})
        cursor = current + 1
        output(
            dict(
                qualification=NOTICE,
                state=trial["state"],
                cursor=cursor,
                code=obs.get("code"),
                gaps=obs.get("gaps", []),
            )
        )
        if trial["state"] != "scored" or obs.get("gaps"):
            return


@app.command()
def report(project: UUID, experiment: UUID, api: str = API) -> None:
    """Show mechanics only."""
    result = call_endpoint(api, f"/projects/{project}/observability/reports/{experiment}")
    if not isinstance(result, dict) or result.get("decision") != "mechanics_only":
        raise typer.BadParameter("Expected an offline agent comparison.")
    output(result)
