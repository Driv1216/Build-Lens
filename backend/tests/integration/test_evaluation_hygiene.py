"""Holdout isolation and reuse disclosure on disposable PostgreSQL."""

from datetime import UTC, datetime
from uuid import UUID, uuid4

import pytest
from sqlalchemy import Engine, delete
from sqlalchemy.orm import Session, sessionmaker

from buildlens.application.paired_inference import LEGACY_BOOTSTRAP, PAIRED_SCORE
from buildlens.application.routing_replay import evidence_of
from buildlens.application.tools import ToolError
from buildlens.application.tracing import Episode, span
from buildlens.domain.experiments import Arm, Case, Oracle, Register, Revision
from buildlens.domain.source import digest
from buildlens.infrastructure.evaluation.platform import Platform, case_identities
from buildlens.infrastructure.persistence import observability_schema as db
from buildlens.infrastructure.persistence.models import ProjectRecord

pytestmark = pytest.mark.integration


@pytest.fixture
def sessions(pg_engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(pg_engine)


def project(sessions: sessionmaker[Session]) -> UUID:
    key = uuid4()
    with sessions.begin() as session:
        session.add(
            ProjectRecord(
                id=key, name="Hygiene", root_path=f"/hygiene-{key}", updated_at=datetime.now(UTC)
            )
        )
    return key


def trace(store: Platform) -> UUID:
    episode = Episode(store.project)
    with episode.activate(), span("investigations.settle_runtime"):
        episode.record(episode.spans[0]["id"], "result", {"outcome": "reserved", "signals": []})
    return store.trace(episode.finish())


def dataset(store: Platform, name: str, split: str, cluster: str) -> Revision:
    return Revision(
        name=name,
        family="investigation",
        split=split,
        rubric="a" * 64,
        cases=[
            Case(
                name="case",
                cluster=cluster,
                stratum="s",
                traces={"control": trace(store), "candidate": trace(store)},
                oracle=Oracle(outcome="reserved"),
                provenance="c" * 64,
            )
        ],
    )


def plan(key: UUID, margin: float = 0.02) -> Register:
    return Register(
        dataset=key,
        arms=[Arm(name="control"), Arm(name="candidate")],
        margin=margin,
        environment="e" * 64,
    )


def test_query_identity_ignores_the_snapshot() -> None:
    def case(text: str, cluster: str) -> Case:
        return Case(
            name="c",
            cluster=cluster,
            stratum="s",
            snapshot=uuid4(),
            query=text,
            oracle=Oracle(required=["x"]),
            provenance="c" * 64,
        )

    first = case_identities(case("Where is  Billing?", "one"))
    later = case_identities(case("where is billing?", "two"))
    assert [first[key] for key in first.keys() & later.keys()] == ["query"]


def test_a_cluster_cannot_cross_into_a_holdout(sessions: sessionmaker[Session]) -> None:
    owner = project(sessions)
    with sessions.begin() as session:
        store = Platform(session, owner)
        store.revision(dataset(store, "dev", "development", "billing"))
        store.revision(dataset(store, "more", "regression", "billing"))
        with pytest.raises(ToolError, match="EVALUATION_SPLIT_LEAKAGE"):
            store.revision(dataset(store, "held", "holdout", "billing"))
        store.revision(dataset(store, "held", "holdout", "payments"))
        with pytest.raises(ToolError, match="EVALUATION_SPLIT_LEAKAGE"):
            store.revision(dataset(store, "later", "development", "payments"))


def test_revisions_frozen_before_the_index_are_protected_too(
    sessions: sessionmaker[Session],
) -> None:
    owner = project(sessions)
    with sessions.begin() as session:
        store = Platform(session, owner)
        old = store.revision(dataset(store, "old", "development", "billing"))
        before = store.get(db.DATASETS, old).fingerprint
        session.execute(delete(db.MEMBERS).where(db.MEMBERS.c.payload["kind"].astext == "cluster"))
        with pytest.raises(ToolError, match="EVALUATION_SPLIT_LEAKAGE"):
            store.revision(dataset(store, "held", "holdout", "billing"))
        assert store.get(db.DATASETS, old).fingerprint == before


def test_one_question_in_two_holdout_clusters_is_refused(sessions: sessionmaker[Session]) -> None:
    owner = project(sessions)
    cases = [
        Case(
            name=name,
            cluster=name,
            stratum="s",
            snapshot=uuid4(),
            query="where is billing?",
            oracle=Oracle(required=["x"]),
            provenance="c" * 64,
        )
        for name in ("one", "two")
    ]
    revision = Revision(
        name="held", family="retrieval", split="holdout", rubric="a" * 64, cases=cases
    )
    with sessions.begin() as session, pytest.raises(ToolError, match="HOLDOUT_CLUSTER_SPLIT"):
        Platform(session, owner).revision(revision)


def test_holdout_reuse_is_counted_across_renamed_datasets(sessions: sessionmaker[Session]) -> None:
    owner = project(sessions)
    with sessions.begin() as session:
        store = Platform(session, owner)
        held = dataset(store, "held", "holdout", "billing")
        key = store.revision(held)
        request = plan(key)
        first = store.register(request)
    with sessions.begin() as session:
        store = Platform(session, owner)
        shown = store.registration(first)
        assert shown["resolution"]["resolvable"] is False
        assert shown["holdout"]["prior_registrations"] == 0
        # A registration abandoned before any trial has not looked at the holdout.
        renamed = store.revision(held.model_copy(update={"name": "renamed"}))
        abandoned = store.register(plan(renamed))
        store.control(abandoned, "cancel", store.get(db.EXPERIMENTS, abandoned).fingerprint)
        again = store.register(plan(renamed))
        assert store.registration(again)["holdout"]["prior_registrations"] == 1
        # Repeating a request returns the first record although the count has moved on.
        assert store.register(request) == first
        assert store.registration(first)["holdout"]["prior_registrations"] == 0
        report = store.analysis(again, None)
        assert report["decision_qualifiers"] == ["holdout_reused"]
        assert store.analysis(first, None)["decision_qualifiers"] == []


def test_an_older_contract_is_reported_under_its_own_estimator(
    sessions: sessionmaker[Session],
) -> None:
    owner = project(sessions)
    with sessions.begin() as session:
        store = Platform(session, owner)
        request = plan(store.revision(dataset(store, "held", "holdout", "billing")))
        key = store.register(request)
        row = store.get(db.EXPERIMENTS, key)
        contract = {
            k: v for k, v in row.payload["contract"].items() if k not in {"estimator", "holdout"}
        }
        payload = {**row.payload, "contract": contract}
        session.execute(
            db.EXPERIMENTS.update()
            .where(db.EXPERIMENTS.c.id == key)
            .values(payload=payload, fingerprint=digest(payload))
        )
        assert store.register(request) == key
        report = store.analysis(key, None)
        assert report["estimator"] == LEGACY_BOOTSTRAP
        assert report["decision_qualifiers"] == ["legacy_estimator"]
        assert report["holdout"]["basis"] == "derived_from_retained_registrations"
        assert store.get(db.EXPERIMENTS, key).payload == payload


def test_a_retained_model_comparison_reaches_routing_but_never_qualifies(
    sessions: sessionmaker[Session],
) -> None:
    """Scripted usage records only. No model ran, and a replay stays descriptive."""

    def generation(store: Platform, name: str) -> UUID:
        episode = Episode(store.project)
        with episode.activate(), span("planning.generate"):
            owner = episode.spans[0]["id"]
            usage = dict(provider="openai", model_digest=digest(name))
            episode.record(owner, "usage", usage)
            episode.record(owner, "result", {"outcome": "ready", "signals": []})
        return store.trace(episode.finish())

    owner = project(sessions)
    arms = [
        Arm.model_validate(
            dict(
                name=name,
                generation_model=dict(
                    model_key="openai/" + name,
                    config_profile_digest=mark * 64,
                    task="planning",
                    contract_digest="c" * 64,
                ),
            )
        )
        for name, mark in (("small", "1"), ("large", "2"))
    ]
    with sessions.begin() as session:
        store = Platform(session, owner)

        def held(name: str) -> UUID:
            case = Case(
                name="case",
                cluster="billing",
                stratum="s",
                traces={"small": generation(store, "small"), "large": generation(store, "large")},
                oracle=Oracle(outcome="ready"),
                provenance="c" * 64,
            )
            return store.revision(
                Revision(
                    name=name, family="planning", split="holdout", rubric="a" * 64, cases=[case]
                )
            )

        key = held("held")
        experiment = store.register(Register(dataset=key, arms=arms, environment="e" * 64))
        row = store.get(db.EXPERIMENTS, experiment)
        report = store.analysis(experiment, None)
        assert report["generation_model_name_matches"] == {"small": True, "large": True}
        registration = row.payload["contract"]["registration"]
        with pytest.raises(ToolError, match="EVIDENCE_INCOMPLETE"):
            evidence_of(experiment, registration, "holdout", report, datetime.now(UTC))
        finished = report | {"unresolved": 0}
        evidence = evidence_of(experiment, registration, "holdout", finished, datetime.now(UTC))
        assert evidence.model_key == "openai/large" and evidence.estimator == PAIRED_SCORE
        assert evidence.decision == "descriptive" and not evidence.passes

        def plain() -> UUID:
            episode = Episode(owner)
            with episode.activate(), span("planning.generate"):
                pass
            return store.trace(episode.finish())

        bare = Case(
            name="bare",
            cluster="other",
            stratum="s",
            traces={"small": plain(), "large": plain()},
            oracle=Oracle(outcome="ready"),
            provenance="c" * 64,
        )
        silent = store.revision(
            Revision(name="bare", family="planning", split="holdout", rubric="a" * 64, cases=[bare])
        )
        with pytest.raises(ToolError, match="GENERATION_MODEL_UNRECORDED"):
            store.register(Register(dataset=silent, arms=arms, environment="e" * 64))
