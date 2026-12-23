from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from pydantic import ValidationError

from buildlens.application.runtime_localization import Prediction, first_divergence, select_probe
from buildlens.domain.runtime_exploration import (
    ExplorationGrant,
    Probe,
    RuntimeObservation,
    ServiceProfile,
    ServiceRecipe,
    TrafficRule,
)


def test_grant_checks_exact_operation_scope_expiry_and_limits() -> None:
    project = uuid4()
    service = ServiceRecipe(
        id="api",
        runtime="python_fastapi",
        recipe="a" * 64,
        alias="api",
        fixture="b" * 64,
        environment="c" * 64,
        readiness="d" * 64,
    )
    profile = ServiceProfile(image="e" * 64, offline_closure="f" * 64, services=(service,))
    probe = Probe(id="read", kind="http", service="api", action="a" * 64, selectors="b" * 64)
    grant = ExplorationGrant(
        id=uuid4(),
        project=project,
        revision="c" * 64,
        profile=profile.fingerprint,
        fixture="b" * 64,
        allowed_probes=("http",),
        actions=("a" * 64,),
        exposed_state="d" * 64,
        effects="e" * 64,
        expires_at=datetime.now(UTC) + timedelta(minutes=1),
    )
    grant.admit(project, "c" * 64, profile, "b" * 64, probe, 0, 0)
    for args in [
        (uuid4(), "c" * 64, profile, "b" * 64, probe, 0, 0),
        (project, "c" * 64, profile, "b" * 64, probe, 6, 0),
        (project, "c" * 64, profile, "b" * 64, probe, 0, 120),
    ]:
        with pytest.raises(ValueError):
            grant.admit(*args)
    with pytest.raises(ValidationError):
        grant.model_copy(update={"repeatable_prefix": ("a" * 64,)}).__class__.model_validate(
            {**grant.model_dump(), "repeatable_prefix": ("a" * 64,)}
        )
    with pytest.raises(ValidationError):
        TrafficRule(origin="http://127.0.0.1:9999", method="GET", path="/", request_body="a" * 64)


def test_selector_tests_competing_predictions_then_strength_cost_and_stable_id() -> None:
    def probe(id: str, cost: int = 1) -> Probe:
        return Probe(
            id=id, kind="http", service="api", action="a" * 64, selectors="b" * 64, cost=cost
        )

    probes = (probe("cheap"), probe("discriminating", 3))
    predictions = (
        Prediction("one", "cheap", "same", 3),
        Prediction("two", "cheap", "same", 3),
        Prediction("one", "discriminating", "yes", 2),
        Prediction("two", "discriminating", "no", 2),
    )
    first = select_probe(probes, predictions, frozenset({"one", "two"}), frozenset())
    assert first is not None and first.id == "discriminating"
    second = select_probe(
        probes, predictions, frozenset({"one", "two"}), frozenset({"discriminating"})
    )
    assert second is not None and second.id == "cheap"


def test_first_divergence_requires_independent_pairing_and_preserves_gaps() -> None:
    attempt, relation, generation = uuid4(), uuid4(), uuid4()

    def observation(
        property: str,
        value: str,
        sequence: int,
        observer: str = "host",
        relationship: object = relation,
    ) -> RuntimeObservation:
        return RuntimeObservation(
            id=uuid4(),
            attempt=attempt,
            revision="a" * 64,
            environment="b" * 64,
            step="save",
            sequence=sequence,
            service="api",
            service_generation=generation,
            observer=observer,
            digest="c" * 64,
            property=property,
            value_digest=value * 64,
            relationship=relationship,
            authenticated=True,
        )

    observations = (
        observation("submitted", "a", 1),
        observation("request", "a", 2),
        observation("response", "b", 3),
    )
    result = first_divergence(observations, ("submitted", "request", "response"))
    assert result["status"] == "observed_divergence" and result["first_supported"]
    assert result["attribution"] == "unresolved"
    assert (
        first_divergence(
            (observations[0], observation("response", "b", 3, "workload")),
            ("submitted", "response"),
        )["status"]
        == "unresolved"
    )
    assert (
        first_divergence(
            (observations[0], observation("response", "b", 3, relationship=None)),
            ("submitted", "response"),
        )["status"]
        == "unresolved"
    )
