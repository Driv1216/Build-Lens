from pathlib import Path
from uuid import uuid4

import pytest

from buildlens.domain.build_verification import (
    CheckSpec,
    EvidenceBasis,
    VerificationObligation,
    VerificationScope,
    assess,
    specification_digest,
)
from buildlens.infrastructure.build_receipts import HostReceiptKey, ReceiptKeyError, ReceiptVerifier


def test_host_receipts_verify_with_pinned_public_root_and_reject_tampering(tmp_path: Path) -> None:
    tmp_path.chmod(0o700)
    signing = HostReceiptKey(tmp_path)
    assert HostReceiptKey(tmp_path).public_key == signing.public_key
    obligation = VerificationObligation(
        id="api",
        origin="owner_requirement",
        property_class="contract",
        property="The endpoint returns the transformed value for the admitted request.",
        critical=True,
    )
    check = CheckSpec(
        id="endpoint",
        obligation=obligation,
        recipe="a" * 64,
        oracle="b" * 64,
        selectors="c" * 64,
        assertion="The independently observed response value is twice the input",
        evidence_kind="independent_probe",
    )
    scope = VerificationScope(
        project=uuid4(),
        run=uuid4(),
        checkpoint="a" * 64,
        input_manifest="b" * 64,
        environment="c" * 64,
        specification=specification_digest([obligation], [check]),
        material_impact_resolved=True,
    )
    basis = EvidenceBasis(
        observation_source="host",
        assertion_source="host_oracle",
        oracle=check.oracle,
        candidate_controls_oracle=False,
        boundary="protocol",
    )
    receipt = signing.issue(scope, check, "satisfied", "completed", "d" * 64, basis)
    verifier = ReceiptVerifier({signing.key_id: signing.public_key})
    assert verifier.authenticate(receipt)
    assert (
        assess(scope, [obligation], [check], [receipt], verifier.authenticate).status == "verified"
    )
    assert not ReceiptVerifier({}).authenticate(receipt)
    assert not verifier.authenticate(receipt.model_copy(update={"outcome": "violated"}))
    assert not verifier.authenticate(receipt.model_copy(update={"observations": "e" * 64}))
    wrong_scope = receipt.scope.model_copy(update={"checkpoint": "f" * 64})
    assert not verifier.authenticate(receipt.model_copy(update={"scope": wrong_scope}))
    # A valid host signature on a captured candidate claim cannot promote its
    # evidence tier, even when the approved check asks for independence.
    claim = signing.issue(scope, check, "satisfied", "completed", "d" * 64, EvidenceBasis())
    assert verifier.authenticate(claim)
    assert (
        assess(scope, [obligation], [check], [claim], verifier.authenticate).status == "unverified"
    )
    protected = basis.model_copy(update={"assertion_source": "protected_guest_oracle"})
    guest = signing.issue(scope, check, "satisfied", "completed", "d" * 64, protected)
    assert (
        assess(scope, [obligation], [check], [guest], verifier.authenticate).status == "unverified"
    )


def test_receipt_key_rejects_permissive_or_replaced_material(tmp_path: Path) -> None:
    tmp_path.chmod(0o755)
    with pytest.raises(ReceiptKeyError, match="DIRECTORY_UNSAFE"):
        HostReceiptKey(tmp_path)
    tmp_path.chmod(0o700)
    seed = tmp_path / "receipt-ed25519"
    seed.write_bytes(b"broken")
    seed.chmod(0o600)
    with pytest.raises(ReceiptKeyError, match="KEY_UNSAFE"):
        HostReceiptKey(tmp_path)
    assert seed.read_bytes() == b"broken"
