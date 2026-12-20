from hashlib import sha256
from hmac import compare_digest
from hmac import digest as mac
from io import BytesIO
from pathlib import Path
from time import monotonic
from uuid import uuid4

import pytest

from buildlens.application.tools import Work
from buildlens.domain.build_budget import SMALL, STANDARD, BudgetExtension, authorize_extension
from buildlens.domain.build_verification import (
    CheckSpec,
    EvidenceBasis,
    ExecutionReceipt,
    VerificationObligation,
    VerificationScope,
    assess,
    specification_digest,
)
from buildlens.domain.build_workspace import (
    Checkpoint,
    Create,
    EditBatch,
    EditRejected,
    EditScope,
    File,
    Rename,
    Replace,
    apply_batch,
)
from buildlens.infrastructure.build_artifacts import ArtifactCache, ArtifactError, LockedArtifact
from buildlens.infrastructure.build_channel import (
    Capture,
    ChannelError,
    ChildExited,
    Start,
    SupervisorChannel,
)
from buildlens.infrastructure.build_checkpoints import CheckpointStoreError, GitCheckpoints

FINGERPRINT = "a" * 64
ANOTHER = "b" * 64
KEY = b"fixture-key-for-unit-tests-only!"
EDITS = EditScope((), ("src",), frozenset({"create", "replace", "rename", "delete"}))


def test_workspace_batch_binds_checkpoint_and_rejects_aliases_atomically() -> None:
    old = File(b"def public():\n    return 1\n", executable=True)
    checkpoint = Checkpoint.from_files({"src/main.py": old})
    change = Replace(
        effect="replace",
        path="src/main.py",
        expected_blob=old.fingerprint,
        start=old.content.index(b"1"),
        old="1",
        text="2",
    )
    collision = Create(effect="create", path="SRC/other.py", text="x = 0\n")
    with pytest.raises(EditRejected, match="EDIT_PATH_ALIAS"):
        apply_batch(
            checkpoint,
            EditBatch(checkpoint=checkpoint.fingerprint, operations=(change, collision)),
            EditScope((), ("src", "SRC"), EDITS.effects),
        )
    assert checkpoint.files["src/main.py"] == old
    edited = apply_batch(
        checkpoint, EditBatch(checkpoint=checkpoint.fingerprint, operations=(change,)), EDITS
    )
    assert edited.files["src/main.py"] == File(b"def public():\n    return 2\n", executable=True)
    with pytest.raises(EditRejected, match="STALE_CHECKPOINT"):
        apply_batch(
            edited, EditBatch(checkpoint=checkpoint.fingerprint, operations=(change,)), EDITS
        )


def test_workspace_checks_symbol_and_both_rename_paths() -> None:
    old = File(b"value = 1\n")
    checkpoint = Checkpoint.from_files({"src/main.py": old})
    selected = Replace(
        effect="replace",
        path="src/main.py",
        expected_blob=old.fingerprint,
        start=0,
        old="value",
        text="count",
        symbol="value",
    )
    batch = EditBatch(checkpoint=checkpoint.fingerprint, operations=(selected,))
    with pytest.raises(EditRejected, match="SYMBOL_ANCHOR_UNAVAILABLE"):
        apply_batch(checkpoint, batch, EDITS)
    assert (
        apply_batch(checkpoint, batch, EDITS, lambda *_: (0, 5)).files["src/main.py"].content
        == b"count = 1\n"
    )

    rename = Rename(
        effect="rename",
        path="src/main.py",
        expected_blob=old.fingerprint,
        destination="src/Policy.py",
    )
    with pytest.raises(EditRejected, match="EDIT_SCOPE_DENIED"):
        apply_batch(
            checkpoint,
            EditBatch(checkpoint=checkpoint.fingerprint, operations=(rename,)),
            EditScope((), ("src",), EDITS.effects, protected=("src/policy.py",)),
        )
    assert Checkpoint.from_files({"src/a": old, "src/b": old}).fingerprint == (
        Checkpoint.from_files({"src/b": old, "src/a": old}).fingerprint
    )


def test_private_git_checkpoints_reopen_exact_bytes_and_preserve_history(tmp_path: Path) -> None:
    if not Path("/usr/bin/git").is_file():
        pytest.skip("Requires the system Git executable")
    storage = GitCheckpoints(tmp_path, uuid4())
    work = Work(monotonic() + 10)
    storage.initialize(work)
    old = Checkpoint.from_files(
        {
            "src/é/main.py": File(b"print('ok')\r\n", executable=True),
            "README.md": File(b"readme"),
            "assets/image.bin": File(b"\x89PNG\x00\xff\xfe\x01"),
        }
    )
    tree = storage.retain(old, work)
    assert storage.retain(old, work) == tree
    assert storage.open(old.fingerprint, work) == old
    detached = tmp_path / "detached"
    assert storage.materialize(old.fingerprint, detached, work) == old
    assert (detached / "src/é/main.py").read_bytes() == b"print('ok')\r\n"
    assert (detached / "src/é/main.py").stat().st_mode & 0o111
    assert (detached / ".git").is_file()
    assert (detached / "assets/image.bin").read_bytes() == b"\x89PNG\x00\xff\xfe\x01"

    changed = Checkpoint.from_files({"src/é/main.py": File(b"print('new')\n")})
    assert storage.retain(changed, work) != tree
    assert storage.open(changed.fingerprint, work) == changed
    assert storage.open(old.fingerprint, work) == old
    with pytest.raises(CheckpointStoreError, match="CHECKPOINT_ID_INVALID"):
        storage.open("../HEAD", work)


def test_artifact_cache_publishes_only_complete_matching_bytes(tmp_path: Path) -> None:
    content = b"a locked dependency"
    entry = LockedArtifact(
        algorithm="sha256", fingerprint=sha256(content).hexdigest(), size=len(content)
    )
    cache = ArtifactCache(tmp_path)
    with pytest.raises(ArtifactError, match="DIGEST_MISMATCH"):
        cache.ingest(entry, BytesIO(b"x" * len(content)))
    assert not list(tmp_path.iterdir())
    with pytest.raises(ArtifactError, match="SIZE_MISMATCH"):
        cache.ingest(entry, BytesIO(content + b"x"))
    assert not list(tmp_path.iterdir())
    cache.ingest(entry, BytesIO(content))
    cache.ingest(entry, BytesIO(content))
    with cache.open(entry) as dependency:
        assert dependency.read() == content
    assert len(list(tmp_path.iterdir())) == 1


def test_retention_keeps_pinned_history_and_refuses_live_worktrees_or_over_quota(
    tmp_path: Path,
) -> None:
    work = Work(monotonic() + 15)
    run = uuid4()
    storage = GitCheckpoints(tmp_path, run)
    storage.initialize(work)
    baseline = Checkpoint.from_files({"main.py": File(b"x = 1\n")})
    published = Checkpoint.from_files({"main.py": File(b"x = 2\n")})
    abandoned = Checkpoint.from_files({"main.py": File(b"x = 3\n")})
    for tree in (baseline, published, abandoned):
        storage.retain(tree, work)
    with pytest.raises(CheckpointStoreError, match="STORAGE_QUOTA_EXHAUSTED"):
        GitCheckpoints(tmp_path, run, max_storage_bytes=1).retain(
            Checkpoint.from_files({"different.py": File(b"distinct\n")}),
            work,
        )
    pins = frozenset({baseline.fingerprint, published.fingerprint})
    result = storage.collect(pins, work)
    assert result["removed_unpublished_checkpoints"] == 1
    assert storage.open(baseline.fingerprint, work) == baseline
    assert storage.open(published.fingerprint, work) == published
    with pytest.raises(CheckpointStoreError, match="GIT_UNAVAILABLE"):
        storage.open(abandoned.fingerprint, work)
    assert storage.collect(pins, work)["removed_unpublished_checkpoints"] == 0
    storage.materialize(published.fingerprint, tmp_path / "active", work)
    with pytest.raises(CheckpointStoreError, match="WORKTREE_CLEANUP_REQUIRED"):
        storage.collect(pins, work)


def test_supervisor_channel_authenticates_direction_scope_and_sequence() -> None:
    key, nonce, job = sha256(KEY).digest(), uuid4(), uuid4()
    host = SupervisorChannel(key, nonce, job, FINGERPRINT, "host")
    guest = SupervisorChannel(key, nonce, job, FINGERPRINT, "supervisor")
    start = Start(input_manifest=FINGERPRINT, environment=ANOTHER, recipe=ANOTHER)
    packet = host.encode(start)
    assert guest.receive(BytesIO(packet)).payload == start
    with pytest.raises(ChannelError, match="INVALID_FRAME_DIRECTION"):
        host.encode(ChildExited(child=123, outcome="exit", code=0))
    observation = guest.encode(
        Capture(stream="stdout", captured_bytes=10, content=ANOTHER, truncated=False)
    )
    assert host.receive(BytesIO(observation)).sequence == 0
    with pytest.raises(ChannelError, match="FRAME_SEQUENCE_MISMATCH"):
        guest.receive(BytesIO(packet))
    with pytest.raises(ChannelError, match="CHANNEL_QUARANTINED"):
        guest.receive(BytesIO(host.encode(start)))

    other_job = SupervisorChannel(key, nonce, uuid4(), FINGERPRINT, "supervisor")
    with pytest.raises(ChannelError, match="FRAME_SCOPE_MISMATCH"):
        other_job.receive(BytesIO(packet))
    fresh_guest = SupervisorChannel(key, nonce, job, FINGERPRINT, "supervisor")
    tampered = packet[:-1] + bytes([packet[-1] ^ 1])
    with pytest.raises(ChannelError, match="FRAME_AUTHENTICATION_FAILED"):
        fresh_guest.receive(BytesIO(tampered))


def _receipt(scope: VerificationScope, check: CheckSpec) -> ExecutionReceipt:
    receipt = ExecutionReceipt(
        id=uuid4(),
        scope=scope,
        check=check.fingerprint,
        evidence_kind=check.evidence_kind,
        outcome="satisfied",
        termination="completed",
        observations=FINGERPRINT,
        basis=EvidenceBasis(
            observation_source="host",
            assertion_source="host_oracle",
            oracle=check.oracle,
            candidate_controls_oracle=False,
            boundary="persistence_restart",
        ),
        key_id="test-host",
        signature="unsigned",
    )
    signed: ExecutionReceipt = receipt.model_copy(
        update={"signature": mac(KEY, receipt.signing_payload(), "sha256").hex()}
    )
    return signed


def _authenticate(receipt: ExecutionReceipt) -> bool:
    return compare_digest(receipt.signature, mac(KEY, receipt.signing_payload(), "sha256").hex())


def test_verification_requires_every_required_check_at_the_right_tier() -> None:
    obligation = VerificationObligation(
        id="persistence",
        origin="plan",
        property_class="persistence",
        property="The new state survives a restart",
        critical=True,
    )
    controlled = CheckSpec(
        id="unit",
        obligation=obligation,
        recipe=FINGERPRINT,
        oracle=FINGERPRINT,
        selectors=FINGERPRINT,
        assertion="candidate observed new state",
        evidence_kind="controlled_check",
        required=False,
    )
    probes = [
        CheckSpec(
            id=probe,
            obligation=obligation,
            recipe=FINGERPRINT,
            oracle=ANOTHER,
            selectors=FINGERPRINT,
            assertion=probe,
            evidence_kind="independent_probe",
        )
        for probe in ("stored state", "state after restart")
    ]
    checks = (controlled, *probes)
    scope = VerificationScope(
        project=uuid4(),
        run=uuid4(),
        checkpoint=FINGERPRINT,
        input_manifest=FINGERPRINT,
        environment=ANOTHER,
        material_impact_resolved=True,
        specification=specification_digest((obligation,), checks),
    )
    admissible = [_receipt(scope, check) for check in checks]
    assert assess(scope, [obligation], checks, admissible[:2], _authenticate).status == "unverified"
    assert assess(scope, [obligation], checks, admissible, _authenticate).status == "verified"
    altered = admissible[-1].model_copy(update={"observations": ANOTHER})
    assert (
        assess(scope, [obligation], checks, [*admissible[:2], altered], _authenticate).status
        == "unverified"
    )
    with pytest.raises(ValueError, match="specification digest mismatch"):
        assess(scope, [obligation], checks[:-1], admissible, _authenticate)


def test_budget_extension_requires_exact_authority_and_policy_ceiling() -> None:
    run = uuid4()
    proposal = BudgetExtension(
        run=run,
        previous_grant=FINGERPRINT,
        generation=3,
        requested=STANDARD,
        reason="The affected packages need more diagnostic jobs.",
    )
    assert (
        authorize_extension(
            proposal,
            run=run,
            current_grant=FINGERPRINT,
            generation=3,
            current_budget=SMALL,
            policy_ceiling=STANDARD,
            approved_digest=proposal.fingerprint,
        )
        == STANDARD
    )
    with pytest.raises(ValueError, match="AUTHORITY_CHANGED"):
        authorize_extension(
            proposal,
            run=run,
            current_grant=FINGERPRINT,
            generation=4,
            current_budget=SMALL,
            policy_ceiling=STANDARD,
            approved_digest=proposal.fingerprint,
        )
    with pytest.raises(ValueError, match="EXCEEDS_POLICY"):
        authorize_extension(
            proposal,
            run=run,
            current_grant=FINGERPRINT,
            generation=3,
            current_budget=SMALL,
            policy_ceiling=SMALL,
            approved_digest=proposal.fingerprint,
        )
