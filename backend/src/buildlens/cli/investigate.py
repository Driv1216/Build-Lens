"""Investigator CLI mutations use the loopback API and its shared physical worker pool."""

import json
from email.message import Message
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener
from uuid import UUID, uuid4

import typer

app = typer.Typer(help="Run read-only investigations through the local BuildLens API.")


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(
        self, req: Request, fp: object, code: int, msg: str, headers: object, newurl: str
    ) -> None:
        raise HTTPError(
            req.full_url, code, "Loopback API redirects are not admitted", Message(), None
        )


def call(base: str, path: str, body: object | None = None) -> dict[str, object]:
    parsed = urlsplit(base)
    if (
        parsed.scheme != "http"
        or parsed.hostname not in {"127.0.0.1", "localhost"}
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
    ):
        raise typer.BadParameter("Use the explicit HTTP loopback API URL.")
    data = json.dumps(body).encode() if body is not None else None
    request = Request(
        base.rstrip("/") + path, data=data, headers={"Content-Type": "application/json"}
    )
    try:
        with build_opener(ProxyHandler({}), NoRedirect()).open(request, timeout=25) as response:
            raw = response.read(1024 * 1024 + 1)
        if len(raw) > 1024 * 1024:
            raise ValueError("Response limit")
        value = json.loads(raw)
        if not isinstance(value, dict):
            raise ValueError("Unexpected API response")
        return value
    except (HTTPError, URLError, ValueError, OSError) as error:
        code = f"HTTP_{error.code}" if isinstance(error, HTTPError) else type(error).__name__
        typer.echo(json.dumps({"code": code}), err=True)
        raise typer.Exit(1) from None


def output(value: object) -> None:
    typer.echo(json.dumps(value, ensure_ascii=True, sort_keys=True, indent=2))


@app.command()
def start(
    project: UUID,
    request: Path,
    api: str = "http://127.0.0.1:8000/api/v1",
    request_id: UUID | None = None,
    advance: bool = True,
) -> None:
    with request.open("rb") as stream:
        raw = stream.read(16385)
    if len(raw) > 16384:
        raise typer.BadParameter("Intent exceeds 16 KiB.")
    state = call(
        api,
        f"/projects/{project}/investigations",
        {"intent": json.loads(raw), "request_id": str(request_id or uuid4())},
    )
    if advance:
        state = drive(api, project, UUID(str(state["id"])), state)
    output(state)


def drive(
    api: str, project: UUID, run: UUID, state: dict[str, object], manual: bool = False
) -> dict[str, object]:
    while state.get("status") == "running":
        state = call(
            api,
            f"/projects/{project}/investigations/{run}/slice",
            {
                "expected_checkpoint": state["checkpoint"],
                "request_id": str(uuid4()),
                "manual": manual,
            },
        )
        if manual:
            break
    return state


@app.command()
def run(
    project: UUID,
    investigation: UUID,
    api: str = "http://127.0.0.1:8000/api/v1",
    manual: bool = False,
) -> None:
    state = call(api, f"/projects/{project}/investigations/{investigation}")
    output(drive(api, project, investigation, state, manual))


@app.command()
def show(
    project: UUID,
    investigation: UUID,
    api: str = "http://127.0.0.1:8000/api/v1",
    report: bool = False,
) -> None:
    output(
        call(
            api,
            f"/projects/{project}/investigations/{investigation}" + ("/report" if report else ""),
        )
    )


@app.command()
def preview(project: UUID, investigation: UUID, api: str = "http://127.0.0.1:8000/api/v1") -> None:
    output(call(api, f"/projects/{project}/investigations/{investigation}/preview"))


@app.command()
def approve(
    project: UUID,
    investigation: UUID,
    checkpoint: int,
    digest: str,
    api: str = "http://127.0.0.1:8000/api/v1",
    request_id: UUID | None = None,
) -> None:
    state = call(
        api,
        f"/projects/{project}/investigations/{investigation}/approve",
        {
            "expected_checkpoint": checkpoint,
            "digest": digest,
            "request_id": str(request_id or uuid4()),
        },
    )
    output(drive(api, project, investigation, state))


@app.command()
def control(
    project: UUID,
    investigation: UUID,
    checkpoint: int,
    action: str,
    api: str = "http://127.0.0.1:8000/api/v1",
    request_id: UUID | None = None,
) -> None:
    if action not in {"cancel", "pause", "resume", "skip"}:
        raise typer.BadParameter("Choose cancel, pause, resume, or skip.")
    state = call(
        api,
        f"/projects/{project}/investigations/{investigation}/{action}",
        {
            "expected_checkpoint": checkpoint,
            "request_id": str(request_id or uuid4()),
        },
    )
    output(drive(api, project, investigation, state))


@app.command()
def evidence(
    project: UUID, investigation: UUID, reference: str, api: str = "http://127.0.0.1:8000/api/v1"
) -> None:
    from urllib.parse import quote

    output(
        call(
            api,
            (
                f"/projects/{project}/investigations/{investigation}/evidence/"
                f"{quote(reference, safe='')}"
            ),
        )
    )


@app.command()
def handoff(
    project: UUID,
    investigation: UUID,
    checkpoint: int,
    finding: list[str] = typer.Option([], "--finding"),
    api: str = "http://127.0.0.1:8000/api/v1",
    request_id: UUID | None = None,
) -> None:
    output(
        call(
            api,
            f"/projects/{project}/investigations/{investigation}/handoff",
            {
                "expected_checkpoint": checkpoint,
                "request_id": str(request_id or uuid4()),
                "selected_findings": finding,
            },
        )
    )
