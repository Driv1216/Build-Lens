"""Composition for Stage 36 reusable engineering skills (constructed lazily on first use).

* :class:`FileQuarantine` keeps screened package bytes in a private, content-addressed store
  outside every checkout (directories ``0700``, files ``0600``, hashed file names so package
  paths never become filesystem paths).
* :class:`DispatcherOperations` reaches native analysis only through the existing allowlisted
  dispatcher (``application/tools.py``) with a ``skill_run`` purpose; receipts and audit
  decisions are retained by the existing inventory. Reserved ``run_test`` and live reads are
  refused before the dispatcher.
* :class:`SkillLinks` inspects already authorized Plan, Build, verification, Investigator and
  external records read-only. It never starts, approves or re-runs them.
* :class:`ExternalAttemptReads` reuses the Wave 1 ``ExternalService`` to read completed
  ``github.file_contents`` attempts for pinned-commit imports.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from time import monotonic
from typing import Any, Literal, cast
from uuid import UUID

from buildlens.application.build_obligations import compile_obligations
from buildlens.application.skills_ports import GithubObservation, LinkInspection
from buildlens.application.skills_service import SkillService, SkillSettings, SkillTrace
from buildlens.application.tools import Scope, ToolError, Work
from buildlens.core.config import Settings
from buildlens.domain.build_verification import VerificationObligation
from buildlens.domain.external import Json, bytes_digest
from buildlens.domain.skills import RESERVED_TOOLS, PlanBinding, skill_digest, skill_error
from buildlens.domain.source import digest as source_digest
from buildlens.domain.tools import Result
from buildlens.infrastructure.persistence.skills import SqlAlchemySkillStore
from buildlens.infrastructure.skills_builtins import builtin_packages
from buildlens.infrastructure.skills_import import SkillPackageInspector

_INDEX = "index.json"
_READ_WINDOW = 400


# ------------------------------------------------------------------ private quarantine


class FileQuarantine:
    def __init__(self, root: str) -> None:
        self._root = Path(root).expanduser()

    def _project_root(self, project: UUID) -> Path:
        configured = self._root
        if not configured.is_absolute():
            raise skill_error("unavailable", "SKILL_QUARANTINE_ROOT_INVALID")
        configured.mkdir(mode=0o700, parents=True, exist_ok=True)
        if configured.is_symlink():
            raise skill_error("unavailable", "SKILL_QUARANTINE_ROOT_PERMISSIONS")
        root = configured.resolve()
        info = root.stat()
        if info.st_mode & 0o077 or info.st_uid != os.getuid():
            raise skill_error("unavailable", "SKILL_QUARANTINE_ROOT_PERMISSIONS")
        directory = root / str(project)
        directory.mkdir(mode=0o700, exist_ok=True)
        if directory.is_symlink():
            raise skill_error("unavailable", "SKILL_QUARANTINE_ROOT_PERMISSIONS")
        return directory

    def put(self, project: UUID, contents: Mapping[str, bytes]) -> tuple[str, int]:
        key = skill_digest(
            sorted([path, bytes_digest(data)] for path, data in contents.items()),
            domain="skill-artifact.v1",
        )
        directory = self._project_root(project)
        target = directory / key
        if target.exists():
            return key, sum(len(data) for data in contents.values())
        staging = Path(tempfile.mkdtemp(prefix=".staging-", dir=directory))
        try:
            os.chmod(staging, 0o700)
            index: dict[str, dict[str, Any]] = {}
            for path, data in contents.items():
                name = bytes_digest(path.encode("utf-8"))
                descriptor = os.open(staging / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                with os.fdopen(descriptor, "wb") as handle:
                    handle.write(data)
                index[path] = {"file": name, "digest": bytes_digest(data), "bytes": len(data)}
            descriptor = os.open(staging / _INDEX, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                json.dump(index, handle, sort_keys=True)
            try:
                os.rename(staging, target)
            except OSError:
                if not target.exists():
                    raise
                shutil.rmtree(staging, ignore_errors=True)
        except BaseException:
            shutil.rmtree(staging, ignore_errors=True)
            raise
        return key, sum(len(data) for data in contents.values())

    def read(self, project: UUID, key: str, path: str, limit: int) -> bytes:
        if len(key) != 64 or any(char not in "0123456789abcdef" for char in key):
            raise skill_error("invalid", "SKILL_ARTIFACT_KEY_INVALID")
        directory = self._project_root(project) / key
        try:
            with (directory / _INDEX).open("r", encoding="utf-8") as handle:
                index = json.load(handle)
        except (OSError, ValueError):
            raise skill_error("unavailable", "SKILL_ARTIFACT_UNAVAILABLE") from None
        entry = index.get(path) if isinstance(index, dict) else None
        if not isinstance(entry, dict) or not isinstance(entry.get("file"), str):
            raise skill_error("not_found", "SKILL_FILE_NOT_FOUND")
        name = entry["file"]
        if len(name) != 64 or any(char not in "0123456789abcdef" for char in name):
            raise skill_error("stale_authority", "SKILL_ARTIFACT_INTEGRITY_FAILED")
        try:
            with (directory / name).open("rb") as handle:
                data: bytes = handle.read(limit + 1)
        except OSError:
            raise skill_error("unavailable", "SKILL_ARTIFACT_UNAVAILABLE") from None
        if len(data) > limit:
            raise skill_error("exhausted_budget", "SKILL_LOADED_TEXT_EXCEEDED")
        if bytes_digest(data) != entry.get("digest"):
            raise skill_error("stale_authority", "SKILL_ARTIFACT_INTEGRITY_FAILED")
        return data

    def discard(self, project: UUID, key: str) -> None:
        if len(key) == 64 and all(char in "0123456789abcdef" for char in key):
            shutil.rmtree(self._project_root(project) / key, ignore_errors=True)


# ------------------------------------------------------------------ native operations


class DispatcherOperations:
    """Native analysis for skill steps through the allowlisted dispatcher only."""

    def __init__(self, state: Any) -> None:
        self._state = state

    def _runtime(self) -> Any:
        from buildlens.infrastructure.planning_runtime import planning_runtime

        return planning_runtime(self._state)

    def available(self, tool: str) -> tuple[bool, str | None]:
        if tool in RESERVED_TOOLS:
            return False, "SKILL_TOOL_RESERVED"
        return True, None

    def authority(self, project: UUID, snapshot: UUID) -> Json:
        scope = Scope(project, snapshot, "api", purpose="skill_run")
        try:
            return cast(Json, self._runtime().inventory.authority(scope))
        except ToolError as error:
            raise skill_error("unavailable", "SKILL_AUTHORITY_" + error.code) from None

    def invoke(
        self,
        project: UUID,
        snapshot: UUID,
        snapshots: tuple[UUID, ...],
        tool: str,
        arguments: Json,
        *,
        run: UUID,
        fence: int,
        checkpoint: int,
        seconds: float,
    ) -> Result:
        if tool in RESERVED_TOOLS:
            raise skill_error("denial", "SKILL_TOOL_RESERVED")
        scope = Scope(
            project,
            snapshot,
            "api",
            snapshots,
            "skill_run",
            run_id=run,
            fence=fence,
            checkpoint=checkpoint,
        )
        return cast(
            Result,
            self._runtime().dispatcher.invoke(scope, tool, arguments, Work(monotonic() + seconds)),
        )

    def list_files(
        self, project: UUID, snapshot: UUID, prefix: str, after: str, limit: int
    ) -> tuple[list[Json], str | None]:
        scope = Scope(project, snapshot, "api", purpose="skill_discovery")
        result = cast(
            Result,
            self._runtime().dispatcher.invoke(
                scope,
                "list_files",
                {"prefix": prefix, "after": after, "limit": limit},
                Work(monotonic() + 8),
            ),
        )
        if result.receipt.outcome != "completed" or result.data is None:
            raise skill_error(
                "unavailable", "SKILL_PROJECT_LISTING_" + (result.receipt.code or "UNAVAILABLE")
            )
        items = result.data.get("items")
        rows = [item for item in items if isinstance(item, dict)] if isinstance(items, list) else []
        following = result.data.get("next")
        return rows, following if isinstance(following, str) and following else None

    def read_text(self, project: UUID, snapshot: UUID, locator: str, limit: int) -> bytes:
        """Reassemble one admitted file from verified windows (bounded by ``limit``)."""
        scope = Scope(project, snapshot, "api", purpose="skill_discovery")
        data = bytearray()
        start = 1
        fingerprint: str | None = None
        while True:
            result = cast(
                Result,
                self._runtime().dispatcher.invoke(
                    scope,
                    "read_file",
                    {"locator": locator, "start_line": start, "lines": _READ_WINDOW},
                    Work(monotonic() + 8),
                ),
            )
            if result.receipt.outcome != "completed" or result.data is None:
                code = result.receipt.code or "UNAVAILABLE"
                if code == "LINE_OUT_OF_RANGE" and start > 1:
                    break
                if code == "SENSITIVE_CONTENT":
                    raise skill_error("denial", "SKILL_SENSITIVE_CONTENT")
                raise skill_error("unavailable", "SKILL_PROJECT_READ_" + code)
            text = result.data.get("text")
            end = result.data.get("end_line")
            window = result.data.get("digest")
            if not isinstance(text, str) or not isinstance(end, int):
                raise skill_error("unavailable", "SKILL_PROJECT_READ_MALFORMED")
            if fingerprint is not None and window != fingerprint:
                raise skill_error("stale_authority", "SKILL_PROJECT_FILE_CHANGED")
            fingerprint = window if isinstance(window, str) else None
            data.extend(text.encode("utf-8"))
            if len(data) > limit:
                raise skill_error("exhausted_budget", "SKILL_PACKAGE_TOO_LARGE")
            if end < start + _READ_WINDOW - 1:
                break
            start = end + 1
        return bytes(data)


# ------------------------------------------------------------------ linked records


class SkillLinks:
    def __init__(self, state: Any) -> None:
        self._state = state

    @property
    def _settings(self) -> Settings:
        return cast(Settings, self._state.settings)

    def available(self, kind: str) -> tuple[bool, str | None]:
        settings = self._settings
        if kind in {"build", "verification"} and not settings.build_enabled:
            return False, "BUILD_DISABLED"
        if kind == "external" and not settings.external_connections_enabled:
            return False, "EXTERNAL_DISABLED"
        if kind not in {"plan", "build", "verification", "investigation", "external"}:
            return False, "SKILL_LINK_KIND_UNKNOWN"
        return True, None

    def plan_obligations(
        self, project: UUID, plan: UUID, revision: UUID, strategy: str
    ) -> tuple[PlanBinding, tuple[VerificationObligation, ...]]:
        from buildlens.infrastructure.persistence.planning import SqlAlchemyPlans

        try:
            record, revision_digest, approved = SqlAlchemyPlans(
                self._state.session_factory
            ).revision(project, plan, revision)
        except ToolError as error:
            raise skill_error("not_found", "SKILL_PLAN_" + error.code) from None
        if not approved:
            raise skill_error("denial", "SKILL_PLAN_NOT_APPROVED")
        try:
            obligations = compile_obligations(record, strategy)
        except ToolError as error:
            raise skill_error("invalid", "SKILL_PLAN_" + error.code) from None
        binding = PlanBinding(
            plan=plan, revision=revision, strategy=strategy, revision_digest=revision_digest
        )
        return binding, obligations

    async def inspect(self, project: UUID, kind: str, record: Mapping[str, UUID]) -> LinkInspection:
        if kind == "external":
            return await self._external(project, record["attempt"])
        try:
            return await asyncio.to_thread(self._inspect, project, kind, record)
        except ToolError as error:
            raise skill_error("not_found", "SKILL_LINK_" + error.code) from None

    def _inspect(self, project: UUID, kind: str, record: Mapping[str, UUID]) -> LinkInspection:
        factory = self._state.session_factory
        if kind == "plan":
            from buildlens.infrastructure.persistence.planning import SqlAlchemyPlans

            _revision, revision_digest, approved = SqlAlchemyPlans(factory).revision(
                project, record["plan"], record["revision"]
            )
            return LinkInspection(
                outcome="satisfied" if approved else "unavailable",
                code="PLAN_REVISION_APPROVED" if approved else "PLAN_REVISION_NOT_APPROVED",
                reference=f"plan:{record['plan']}:{record['revision']}",
                observed={"approved": approved, "revision_digest": revision_digest},
            )
        if kind == "build":
            from buildlens.infrastructure.persistence.builds import SqlAlchemyBuilds

            build = SqlAlchemyBuilds(factory).get(project, record["run"])
            # An applied Build finished its tasks and then reached the checkout.
            ready = build.status in {"ready_for_verification", "applied"}
            return LinkInspection(
                outcome="satisfied" if ready else "unavailable",
                code="BUILD_" + build.status.upper(),
                reference=f"build:{record['run']}",
                observed={
                    "status": build.status,
                    "checkpoint": build.checkpoint,
                    "generation": build.generation,
                },
            )
        if kind == "verification":
            from buildlens.infrastructure.persistence.build_verification import (
                SqlAlchemyVerifications,
            )

            session = SqlAlchemyVerifications(factory).get(
                project, record["run"], record["session"]
            )
            report = session.report
            if session.status != "complete" or report is None:
                return LinkInspection(
                    outcome="unavailable",
                    code="VERIFICATION_NOT_COMPLETE",
                    reference=f"verification:{record['run']}:{record['session']}",
                    observed={"status": session.status},
                )
            outcome: Literal["satisfied", "failed", "unavailable"] = (
                "satisfied"
                if report.status == "verified"
                else "failed"
                if report.status == "failed"
                else "unavailable"
            )
            return LinkInspection(
                outcome=outcome,
                code="VERIFICATION_" + report.status.upper(),
                reference=f"verification:{record['run']}:{record['session']}",
                observed={
                    "status": report.status,
                    "specification": report.scope.specification,
                    "verdicts": {item.obligation: item.outcome for item in report.obligations},
                    "receipts": sum(len(item.receipts) for item in report.obligations),
                },
            )
        if kind == "investigation":
            from buildlens.infrastructure.persistence.investigations import Investigations

            state = Investigations(factory).get(project, record["run"])
            report = state.report
            if report is None:
                return LinkInspection(
                    outcome="unavailable",
                    code="INVESTIGATION_REPORT_NOT_READY",
                    reference=f"investigation:{record['run']}",
                    observed={"status": state.status},
                )
            intact = (
                source_digest(report.model_dump(mode="json", exclude={"integrity_digest"}))
                == report.integrity_digest
            )
            return LinkInspection(
                outcome="satisfied" if intact and state.status == "completed" else "unavailable",
                code="INVESTIGATION_" + ("INTACT" if intact else "INTEGRITY_FAILED"),
                reference=f"investigation:{record['run']}",
                observed={
                    "status": state.status,
                    "integrity": "intact" if intact else "failed",
                    "report_status": report.status,
                    "contract": "investigation.v1",
                },
            )
        raise skill_error("unsupported_contract", "SKILL_LINK_KIND_UNKNOWN")

    async def _external(self, project: UUID, attempt: UUID) -> LinkInspection:
        if not self._settings.external_connections_enabled:
            raise skill_error("disabled", "EXTERNAL_DISABLED")
        from buildlens.infrastructure.external_runtime import external_runtime

        view = await external_runtime(self._state).service.attempt(project, attempt)
        state = view.get("state")
        observation = view.get("observation")
        data = observation.get("data") if isinstance(observation, dict) else None
        outcome = data.get("outcome") if isinstance(data, dict) else None
        complete = state == "succeeded" and outcome == "complete"
        return LinkInspection(
            outcome="satisfied" if complete else "unavailable",
            code="EXTERNAL_"
            + str(state or "unknown").upper()
            + ("" if complete else "_" + str(outcome or "unobserved").upper()),
            reference=f"external:{attempt}",
            observed={
                "state": state,
                "outcome": outcome,
                "operation": view.get("operation"),
                "result_digest": view.get("result_digest"),
                "remote_ids": view.get("remote_ids", {}),
            },
            remote_observation=True,
        )


# ------------------------------------------------------------------ external reads


class ExternalAttemptReads:
    def __init__(self, state: Any) -> None:
        self._state = state

    async def github_observation(self, project: UUID, attempt: UUID) -> GithubObservation:
        from buildlens.infrastructure.external_runtime import external_runtime

        service = external_runtime(self._state).service
        try:
            view = await service.attempt(project, attempt)
            preview = await service.get_preview(project, UUID(str(view["preview"])))
        except (KeyError, ValueError):
            raise skill_error("invalid", "SKILL_GITHUB_ATTEMPT_INVALID") from None
        if view.get("operation") != "github.file_contents" or view.get("state") != "succeeded":
            raise skill_error("invalid", "SKILL_GITHUB_ATTEMPT_NOT_A_COMPLETED_READ")
        payload = preview.get("payload")
        arguments = payload.get("arguments") if isinstance(payload, dict) else None
        observation = view.get("observation")
        data = observation.get("data") if isinstance(observation, dict) else None
        if not isinstance(arguments, dict) or not isinstance(data, dict):
            raise skill_error("invalid", "SKILL_GITHUB_ATTEMPT_INVALID")
        path, ref = arguments.get("path"), arguments.get("ref")
        items = data.get("items")
        gaps = data.get("gaps")
        if not isinstance(path, str) or not isinstance(ref, str) or not isinstance(items, list):
            raise skill_error("invalid", "SKILL_GITHUB_ATTEMPT_INVALID")
        continuation = data.get("continuation")
        return GithubObservation(
            attempt=attempt,
            connection=UUID(str(view["connection"])),
            resource=str(preview.get("resource", "")),
            path=path,
            ref=ref,
            outcome=str(data.get("outcome", "")),
            items=tuple(item for item in items if isinstance(item, dict)),
            gaps=tuple(str(item) for item in gaps) if isinstance(gaps, list) else (),
            continuation=continuation if isinstance(continuation, str) else None,
        )


# ------------------------------------------------------------------ composition


@dataclass
class SkillsRuntime:
    service: SkillService
    quarantine: FileQuarantine


def skill_settings(settings: Settings) -> SkillSettings:
    return SkillSettings(
        enabled=settings.skills_enabled,
        imports_enabled=settings.skill_imports_enabled,
        external_enabled=settings.external_connections_enabled,
    )


def build_skills_runtime(state: Any) -> SkillsRuntime:
    settings: Settings = state.settings
    quarantine = FileQuarantine(settings.skill_artifact_root)
    service = SkillService(
        SqlAlchemySkillStore(state.session_factory),
        quarantine,
        SkillPackageInspector(),
        DispatcherOperations(state),
        SkillLinks(state),
        skill_settings(settings),
        external=ExternalAttemptReads(state),
        builtins=builtin_packages(),
        trace=SkillTrace(getattr(state, "trace_writer", None)),
    )
    return SkillsRuntime(service, quarantine)


def skills_runtime(state: Any) -> SkillsRuntime:
    with state.skills_lock:
        box: list[Any] = state.skills_runtime_box
        if not box:
            box.append(build_skills_runtime(state))
        runtime: SkillsRuntime = box[0]
        return runtime
