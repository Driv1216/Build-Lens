from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from time import monotonic
from unittest.mock import Mock
from uuid import uuid4

import pytest

from buildlens.application.source_ports import SourceRead
from buildlens.application.tool_sources import Inventory
from buildlens.application.tools import Scope, ToolError, Work
from buildlens.domain.entities import Artifact, ProjectVersion
from buildlens.domain.fingerprints import ContentFingerprint
from buildlens.infrastructure.build_capture import capture_snapshot
from buildlens.infrastructure.structural.reader import PosixSecureSourceReader


class Reader:
    def __init__(self) -> None:
        self.closed = False

    def read_with_timeout(
        self,
        root: str,
        locator: str,
        max_bytes: int,
        expected_root_identity: tuple[int, int],
        timeout: float,
    ) -> SourceRead:
        return PosixSecureSourceReader().read(root, locator, max_bytes, expected_root_identity)

    def close(self) -> None:
        self.closed = True


def test_capture_checks_snapshot_bytes_and_keeps_executable_mode(tmp_path: Path) -> None:
    source = tmp_path / "main.py"
    content = b"#!/usr/bin/python3\nprint('example')\n"
    source.write_bytes(content)
    source.chmod(0o755)
    project, snapshot = uuid4(), uuid4()
    root = tmp_path.stat()
    inventory = Mock(spec=Inventory)
    inventory.snapshot.return_value = ProjectVersion(
        id=snapshot,
        project_id=project,
        label=None,
        created_at=datetime.now(UTC),
        canonical_root=str(tmp_path),
        scan_status="complete",
        root_observation={"device": root.st_dev, "inode": root.st_ino},
    )
    artifact = Artifact(
        id=uuid4(),
        project_version_id=snapshot,
        kind="file",
        locator="main.py",
        created_at=datetime.now(UTC),
        fingerprint_status="fingerprinted",
        content_fingerprint=ContentFingerprint(
            "sha256", "artifact-bytes.v1", sha256(content).hexdigest()
        ),
    )
    inventory.files.side_effect = lambda scope, prefix, after, limit: [] if after else [artifact]
    reader = Reader()
    checkpoint = capture_snapshot(
        inventory, reader, Scope(project, snapshot, "api"), Work(monotonic() + 10)
    )
    assert reader.closed
    assert checkpoint.files["main.py"].content == content
    assert checkpoint.files["main.py"].executable
    source.write_bytes(b"print('changed')\n")
    reader = Reader()
    with pytest.raises(ToolError, match="BUILD_SOURCE_CHANGED"):
        capture_snapshot(inventory, reader, Scope(project, snapshot, "api"), Work(monotonic() + 10))
    assert reader.closed
