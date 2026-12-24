"""The native verification engine for a worker process, from settings instead of a request.

The caller needs no operator token: every use starts from a batch the operator approved, and the
engine checks the approved scope, Build and checkpoint again before it starts anything.
"""

from __future__ import annotations

import os
from pathlib import Path
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from buildlens.application.build_verification import VerificationEngine
from buildlens.application.builds import BuildService
from buildlens.application.tools import ToolError
from buildlens.core.config import Settings
from buildlens.infrastructure.build_checkpoints import GitCheckpoints
from buildlens.infrastructure.build_native_verification import NativeVerification
from buildlens.infrastructure.build_receipts import HostReceiptKey, ReceiptVerifier
from buildlens.infrastructure.build_runtime import load_runtime
from buildlens.infrastructure.persistence.build_verification import SqlAlchemyVerifications
from buildlens.infrastructure.persistence.builds import SqlAlchemyBuilds
from buildlens.infrastructure.persistence.models import ProjectRecord


def _overlap(first: Path, second: Path) -> bool:
    return first.is_relative_to(second) or second.is_relative_to(first)


def verification_engine(
    settings: Settings, sessions: sessionmaker[Session], project: UUID
) -> VerificationEngine:
    """The same private-root and overlap rules as the Build routes."""
    if (
        not settings.build_enabled
        or not settings.build_workspace_root
        or not settings.build_runtime_root
    ):
        raise ToolError("BUILD_DISABLED", "denied")
    workspace, runtime = Path(settings.build_workspace_root), Path(settings.build_runtime_root)
    if not workspace.is_absolute() or workspace.is_symlink() or not workspace.is_dir():
        raise ToolError("BUILD_PRIVATE_ROOT_REQUIRED", "denied")
    info = workspace.stat()
    if info.st_mode & 0o077 or info.st_uid != os.getuid() or workspace.resolve() != workspace:
        raise ToolError("BUILD_PRIVATE_ROOT_PERMISSIONS", "denied")
    with sessions() as session:
        source = session.scalar(select(ProjectRecord.root_path).where(ProjectRecord.id == project))
    if source is None:
        raise ToolError("PROJECT_NOT_FOUND", "invalid")
    repository = Path(source).resolve()
    if (
        _overlap(workspace, repository)
        or _overlap(runtime, repository)
        or _overlap(runtime, workspace)
    ):
        raise ToolError("BUILD_PRIVATE_ROOT_OVERLAP", "denied")
    builds = BuildService(
        SqlAlchemyBuilds(sessions),
        lambda run: GitCheckpoints(workspace, run, settings.build_workspace_quota_bytes),
    )
    key = HostReceiptKey(runtime / "keys")
    return VerificationEngine(
        builds,
        SqlAlchemyVerifications(sessions),
        NativeVerification(builds, load_runtime(runtime), key),
        ReceiptVerifier({key.key_id: key.public_key}).authenticate,
        lambda _: False,
    )
