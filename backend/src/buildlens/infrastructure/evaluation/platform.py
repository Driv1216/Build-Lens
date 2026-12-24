"""Project-local experiment repository and resumable, single-slot executor."""

from collections import Counter
from datetime import UTC, datetime, timedelta
from pathlib import Path
from time import monotonic_ns
from typing import Any
from uuid import UUID, uuid4, uuid5

from sqlalchemy import exists, func, or_, select, text
from sqlalchemy.dialects.postgresql import insert

from buildlens.application.evaluation_metrics import score_result
from buildlens.application.experiments import (
    SCORER,
    calibration,
    evaluate,
    matrix,
    model_recorded,
    project_trace,
    report,
    resolution,
)
from buildlens.application.paired_inference import LEGACY_BOOTSTRAP
from buildlens.application.tools import ToolError, screen_output
from buildlens.application.tracing import Episode, span
from buildlens.domain.context import ContextResult
from buildlens.domain.experiments import G_FAMILIES, Assessment, Case, Register, Revision
from buildlens.domain.retrieval import RetrievalResult
from buildlens.domain.source import digest
from buildlens.infrastructure.evaluation import milestone_g
from buildlens.infrastructure.evaluation.report import _binding, load_run, metric_values
from buildlens.infrastructure.evaluation.retained import Bundle, rescore
from buildlens.infrastructure.persistence import observability_schema as db
from buildlens.infrastructure.persistence.models import ProjectVersionRecord
from buildlens.infrastructure.persistence.observatory import Data, Records
from buildlens.infrastructure.runtime import context_service, retrieval_service

MEMBER_KINDS = {"input": {}, "query": {"kind": "query"}, "cluster": {"kind": "cluster"}}


def case_identities(case: Case) -> dict[str, str]:
    """Digests that must not cross into or out of a calibration or holdout split.

    ``input`` identities name exact inputs. ``query`` ignores the snapshot, so asking the same
    question of a later snapshot is still the same question. ``cluster`` treats the operator's
    cluster label as project-wide: cases that share one are declared dependent."""
    query = " ".join((case.query or "").casefold().split())
    inputs = (
        {milestone_g.identity(case.binding)}
        if case.binding
        else {digest(["trace", str(k)]) for k in case.traces.values()}
        if case.traces
        else {digest(["query", str(case.snapshot), query])}
    )
    found = dict.fromkeys(inputs, "input")
    if query:
        found[digest(["query-text", query])] = "query"
    found[digest(["cluster", case.cluster])] = "cluster"
    return found


class Platform(Records):
    def _index(self, dataset: UUID, split: str, identities: dict[str, str]) -> None:
        self.s.execute(
            insert(db.MEMBERS)
            .values(
                [
                    dict(
                        project_id=self.project,
                        id=uuid5(dataset, identity),
                        dataset=dataset,
                        payload=MEMBER_KINDS[kind],
                        fingerprint=digest(MEMBER_KINDS[kind]),
                        identity_digest=identity,
                        split=split,
                    )
                    for identity, kind in sorted(identities.items())
                ]
            )
            .on_conflict_do_nothing()
        )

    def _index_earlier(self) -> None:
        """Add query and cluster identities for revisions frozen before they were indexed."""
        m, d = db.MEMBERS.c, db.DATASETS.c
        indexed = exists().where(
            m.project_id == d.project_id, m.dataset == d.id, m.payload["kind"].astext == "cluster"
        )
        for row in self.s.execute(self.query(db.DATASETS).where(~indexed)).all():
            if digest(row.payload) != row.fingerprint:
                raise ToolError("RECORD_INTEGRITY", "integrity_failed")
            earlier = Revision.model_validate(row.payload)
            self._index(
                row.id,
                earlier.split,
                {k: v for case in earlier.cases for k, v in case_identities(case).items()},
            )

    def _overlap(self, dataset: UUID) -> int:
        """Identities of this dataset that also occur in a dataset of another split."""
        own, other = db.MEMBERS.alias(), db.MEMBERS.alias()
        return (
            self.s.scalar(
                select(func.count(func.distinct(own.c.identity_digest))).where(
                    own.c.project_id == self.project,
                    own.c.dataset == dataset,
                    exists().where(
                        other.c.project_id == self.project,
                        other.c.identity_digest == own.c.identity_digest,
                        other.c.split != own.c.split,
                    ),
                )
            )
            or 0
        )

    def _prior_registrations(self, dataset: UUID, before: Any = None) -> int:
        """Experiments that used, or can still use, any holdout case or cluster of ``dataset``.
        A registration cancelled before its first trial never looked at the holdout."""
        own, other = db.MEMBERS.alias(), db.MEMBERS.alias()
        x = db.EXPERIMENTS.c
        shared = (
            select(other.c.dataset)
            .join(own, own.c.identity_digest == other.c.identity_digest)
            .where(
                own.c.project_id == self.project,
                own.c.dataset == dataset,
                other.c.project_id == self.project,
                other.c.split == "holdout",
            )
        )
        query = (
            select(func.count())
            .select_from(db.EXPERIMENTS)
            .where(
                x.project_id == self.project,
                or_(x.dataset == dataset, x.dataset.in_(shared)),
                or_(x.state != "cancelled", x.payload["cursor"].as_integer() > 0),
            )
        )
        if before is not None:
            query = query.where(x.created_at < before)
        return self.s.scalar(query) or 0

    def _serialize(self) -> None:
        self.s.execute(
            text("SELECT pg_advisory_xact_lock(:key)"),
            {"key": int.from_bytes(self.project.bytes[8:], "big", signed=True)},
        )

    def revision(self, revision: Revision, *, fixtures: str | None = None) -> UUID:
        data = revision.model_dump(mode="json")
        if revision.family in G_FAMILIES:
            # Every pinned fixture, producer, grant, rule and input digest must verify now.
            milestone_g.authority(revision, fixtures)
        key = uuid5(self.project, "dataset/" + digest(data))
        if revision.parent:
            previous = self.get(db.DATASETS, revision.parent)
            if previous.family != revision.family:
                raise ToolError("FAMILY_CHANGED", "invalid")
        screen_output(data)
        identities: dict[str, str] = {}
        clusters: dict[str, str] = {}
        for case in revision.cases:
            ids = case_identities(case)
            if revision.split == "holdout":
                if any(kind == "input" and k in identities for k, kind in ids.items()):
                    raise ToolError("DUPLICATE_HOLDOUT_INPUT", "invalid")
                if any(
                    clusters.setdefault(k, case.cluster) != case.cluster
                    for k, kind in ids.items()
                    if kind == "query"
                ):
                    raise ToolError("HOLDOUT_CLUSTER_SPLIT", "invalid")
            identities.update(ids)
        # Serialize concurrent registrations while testing isolation across dataset names.
        self._serialize()
        if self.s.scalar(select(db.DATASETS.c.id).filter_by(project_id=self.project, id=key)):
            self.get(db.DATASETS, key)
            return key
        self._index_earlier()
        from buildlens.infrastructure.evaluation.media import groups, persist

        media_ids = groups(self.s, self.project, revision)
        identities.update(dict.fromkeys(media_ids, "input"))
        existing_splits = set(
            self.s.scalars(
                select(db.MEMBERS.c.split).where(
                    db.MEMBERS.c.project_id == self.project,
                    db.MEMBERS.c.identity_digest.in_(identities),
                    db.MEMBERS.c.split != revision.split,
                )
            )
        )
        if existing_splits and (
            revision.split in {"calibration", "holdout"}
            or existing_splits & {"calibration", "holdout"}
        ):
            raise ToolError("EVALUATION_SPLIT_LEAKAGE", "conflict")
        snapshots = {case.snapshot for case in revision.cases if case.snapshot}
        if (
            snapshots
            and set(
                self.s.scalars(
                    select(ProjectVersionRecord.id).where(
                        ProjectVersionRecord.project_id == self.project,
                        ProjectVersionRecord.id.in_(snapshots),
                    )
                )
            )
            != snapshots
        ):
            raise ToolError("SNAPSHOT_NOT_FOUND")
        for case in revision.cases:
            for trace in case.traces.values():
                policy = self.get(db.TRACES, trace).payload.get("disclosure", {})
                if policy.get("classification") == "local_only" and not case.media:
                    raise ToolError("MEDIA_EVALUATION_LINEAGE_REQUIRED", "denied")
                self.pin(trace, "dataset/" + str(key))
                project_trace(self.get(db.TRACES, trace).payload, revision.family)
        self.put(db.DATASETS, data, key, family=revision.family)
        persist(self.s, self.project, key, revision.split, media_ids)
        self._index(key, revision.split, identities)
        return key

    def authority(self, revision: Revision, fixtures: str | None = None) -> Data:
        if revision.family in G_FAMILIES:
            return {"milestone_g": milestone_g.authority(revision, fixtures)}
        snapshots = {case.snapshot for case in revision.cases if case.snapshot}
        if not snapshots:
            return {}
        v = ProjectVersionRecord
        rows = self.s.execute(
            select(
                v.id,
                v.active_processing_run_id,
                v.active_embedding_run_id,
                v.active_analysis_id,
                v.policy_version,
            )
            .where(v.project_id == self.project, v.id.in_(snapshots))
            .order_by(v.id)
            .with_for_update(read=True)
        )
        authority: Data = {
            str(key): dict(
                processing=str(processing) if processing else None,
                embedding=str(embedding) if embedding else None,
                analysis=str(analysis) if analysis else None,
                policy=policy,
            )
            for key, processing, embedding, analysis, policy in rows
        }
        from buildlens.infrastructure.evaluation.media import projection

        for snapshot in snapshots:
            ids = {c.media.revision for c in revision.cases if c.media and c.snapshot == snapshot}
            if ids and str(snapshot) in authority:
                authority[str(snapshot)]["media"] = projection(self.s, self.project, ids)
        return authority

    def register(self, plan: Register, *, fixtures: str | None = None) -> UUID:
        row = self.get(db.DATASETS, plan.dataset)
        revision = Revision.model_validate(row.payload)
        if (
            revision.split == "regression"
            and revision.cases[0].traces
            and set(revision.cases[0].traces) == {"failure", "control"}
            and plan.cutoff != 50
        ):
            raise ToolError("REGRESSION_CUTOFF_CHANGED", "invalid")
        if plan.relevance_threshold is not None and (
            revision.family != "retrieval" or revision.cases[0].traces
        ):
            raise ToolError("INCOMPATIBLE_JUDGE", "invalid")
        if any(a.media_policy for a in plan.arms) and (
            not all(a.media_policy and a.mode == "lexical" for a in plan.arms)
            or revision.family != "retrieval"
            or plan.relevance_threshold is not None
            or not all(c.media and c.query and not c.traces for c in revision.cases)
        ):
            raise ToolError("INVALID_MEDIA_COMPARISON", "invalid")
        if any(c.media and not c.traces for c in revision.cases) and not all(
            a.media_policy for a in plan.arms
        ):
            raise ToolError("MEDIA_EVALUATION_POLICY_REQUIRED", "invalid")
        cells = matrix(revision, plan)
        if any(value is None for value in self._models(revision, plan).values()):
            raise ToolError("GENERATION_MODEL_UNRECORDED", "conflict")
        key = uuid5(self.project, "registration/" + str(plan.request))
        authority = self.authority(revision, fixtures)
        native = revision.family in G_FAMILIES
        if (
            not native
            and len(authority) != len({c.snapshot for c in revision.cases if c.snapshot})
            or any(
                not a["processing"]
                or (
                    not a["embedding"]
                    and any(arm.mode in {"hybrid", "semantic"} for arm in plan.arms)
                )
                for a in authority.values()
                if not native
            )
        ):
            raise ToolError("EVALUATION_PREREQUISITES_MISSING", "conflict")
        contract = dict(
            registration=plan.model_dump(mode="json"),
            dataset_digest=row.fingerprint,
            authority=authority,
            scorer=SCORER,
            matrix_digest=digest(cells),
            expected=len(cells),
        )
        self._serialize()
        existing = self.s.scalar(
            select(db.EXPERIMENTS.c.id).filter_by(project_id=self.project, id=key)
        )
        if existing:
            recorded = self.get(db.EXPERIMENTS, key).payload["contract"]
            if {k: v for k, v in recorded.items() if k not in {"estimator", "holdout"}} != contract:
                raise ToolError("REQUEST_REUSED", "conflict")
            return key
        contract["estimator"] = resolution(revision, plan)["estimator"]
        if revision.split == "holdout":
            self._index_earlier()
            contract["holdout"] = {"prior_registrations": self._prior_registrations(plan.dataset)}
        self.put(
            db.EXPERIMENTS,
            dict(contract=contract, state="ready", cursor=0),
            key,
            dataset=plan.dataset,
            state="ready",
        )
        self.s.execute(
            db.TRIALS.insert(),
            [
                dict(
                    id=uuid5(key, str(i)),
                    project_id=self.project,
                    payload=cell,
                    fingerprint=digest(cell),
                    state="pending",
                    experiment=key,
                    slot=str(i),
                )
                for i, cell in enumerate(cells)
            ],
        )
        return key

    def _models(self, revision: Revision, plan: Register) -> dict[str, bool | None]:
        return {
            arm.name: model_recorded(
                arm.generation_model,
                [self.get(db.TRACES, case.traces[arm.name]).payload for case in revision.cases],
            )
            for arm in plan.arms
            if arm.generation_model
        }

    def registration(self, key: UUID) -> Data:
        """What the operator should see on registering: the limits of this design."""
        run = self.get(db.EXPERIMENTS, key)
        revision, plan = self.design(run)
        return dict(
            id=str(key),
            resolution=resolution(revision, plan),
            holdout=self._holdout(run) if revision.split == "holdout" else None,
        )

    def _holdout(self, run: Any) -> Data:
        recorded = run.payload["contract"].get("holdout")
        prior = (
            recorded["prior_registrations"]
            if recorded
            else self._prior_registrations(run.dataset, run.created_at)
        )
        return dict(
            prior_registrations=prior,
            reused=prior > 0,
            basis="recorded" if recorded else "derived_from_retained_registrations",
            shared_with_other_splits=self._overlap(run.dataset),
        )

    def design(self, row: Any) -> tuple[Revision, Register]:
        c = row.payload["contract"]
        plan = Register.model_validate(c["registration"])
        dataset = self.get(db.DATASETS, plan.dataset)
        revision = Revision.model_validate(dataset.payload)
        if (
            dataset.fingerprint != c["dataset_digest"]
            or c["scorer"] != SCORER
            or digest(matrix(revision, plan)) != c["matrix_digest"]
        ):
            raise ToolError("EXPERIMENT_DRIFT", "conflict")
        return revision, plan

    def trials(self, key: UUID) -> list[Any]:
        rows = self.s.execute(self.query(db.TRIALS).filter_by(experiment=key).limit(513)).all()
        if any(digest(r.payload) != r.fingerprint or uuid5(key, r.slot) != r.id for r in rows):
            raise ToolError("TRIAL_INTEGRITY", "integrity_failed")
        return sorted(rows, key=lambda r: int(r.slot))

    def control(self, key: UUID, action: str, fingerprint: str) -> Data:
        run = self.get(db.EXPERIMENTS, key, True)
        if run.fingerprint != fingerprint or run.state in {"complete", "cancelled"}:
            raise ToolError("STALE_EXPERIMENT", "conflict")
        if run.state == "running":
            if action != "recover" or datetime.now(UTC) < datetime.fromisoformat(
                run.payload["until"]
            ):
                raise ToolError("TRIAL_IN_FLIGHT", "busy")
            trial = self.get(db.TRIALS, UUID(run.payload["trial"]), True)
            self.finish(run, trial, "interrupted", {})
        elif action == "pause" and run.state == "ready":
            self.advance(db.EXPERIMENTS, run, "paused")
        elif action == "resume" and run.state == "paused":
            self.advance(db.EXPERIMENTS, run, "ready")
        elif action == "cancel":
            self.advance(db.EXPERIMENTS, run, "cancelled")
        else:
            raise ToolError("INVALID_TRANSITION", "conflict")
        return {"id": str(key)}

    def claim(self, key: UUID, fingerprint: str, *, fixtures: str | None = None) -> Data:
        run = self.get(db.EXPERIMENTS, key, True)
        if run.fingerprint != fingerprint or run.state != "ready":
            raise ToolError("STALE_EXPERIMENT", "conflict")
        revision, plan = self.design(run)
        if self.authority(revision, fixtures) != run.payload["contract"]["authority"]:
            raise ToolError("EVALUATION_AUTHORITY_CHANGED", "conflict")
        i = run.payload["cursor"]
        trial = self.get(db.TRIALS, uuid5(key, str(i)), True)
        cell = matrix(revision, plan)[i]
        if trial.state != "pending" or trial.payload != cell:
            raise ToolError("TRIAL_CHANGED", "conflict")
        arm = next(a for a in plan.arms if a.name == cell["arm"])
        case = next(c for c in revision.cases if c.name == cell["case"])
        token = str(uuid4())
        until = (datetime.now(UTC) + timedelta(minutes=10)).isoformat()
        self.advance(db.TRIALS, trial, "running", token=token)
        self.advance(db.EXPERIMENTS, run, "running", trial=str(trial.id), token=token, until=until)
        retained = self.get(db.TRACES, case.traces[arm.name]).payload if case.traces else None
        job = dict(
            token=token,
            id=trial.id,
            snapshot=case.snapshot,
            query=case.query,
            arm=arm,
            environment=plan.environment,
            cutoff=plan.cutoff,
            media=case.media,
            retained=retained,
            family=revision.family,
        )
        if case.binding is not None:
            # The binding names pinned inputs only. The oracle stays with the scorer.
            job.update(binding=case.binding, case=case.name, fixtures=fixtures)
        return job

    def finish(self, run: Any, trial: Any, state: str, fields: Data) -> None:
        cursor = run.payload["cursor"] + 1
        self.advance(db.TRIALS, trial, state, recorded_at=datetime.now(UTC).isoformat(), **fields)
        self.advance(
            db.EXPERIMENTS,
            run,
            "complete" if cursor == run.payload["contract"]["expected"] else "ready",
            cursor=cursor,
            token=None,
            trial=None,
            until=None,
        )

    def publish(self, key: UUID, job: Data, observed: Data, trace: Data | None) -> Data:
        run = self.get(db.EXPERIMENTS, key, True)
        trial = self.get(db.TRIALS, job["id"], True)
        if (
            run.state != "running"
            or trial.state != "running"
            or run.payload["token"] != job["token"]
            or trial.payload["token"] != job["token"]
        ):
            raise ToolError("LATE_TRIAL_RETURN", "conflict")
        revision, plan = self.design(run)
        if job.get("media") and "error" not in observed:
            if self.authority(revision) != run.payload["contract"]["authority"]:
                observed["gaps"].append("authority_changed")
        if job.get("binding") is not None and "error" not in observed:
            # Settlement recheck without a trace: fixtures, producers and rules.
            try:
                current = self.authority(revision, job.get("fixtures"))
            except ToolError:
                current = None
            if current != run.payload["contract"]["authority"]:
                observed["gaps"].append("authority_changed")
        if trace and "error" not in observed:
            authority = run.payload["contract"]["authority"]
            frozen = authority[str(job["snapshot"])]
            if (
                self.authority(revision) != authority
                or frozen["processing"] != observed["processing"]
                or observed["embedding"]
                and observed["embedding"] != frozen["embedding"]
            ):
                observed["gaps"].append("authority_changed")
                trace["gaps"].append("authority_changed")
                trace.pop("intervention", None)
        if trace:
            self.pin(self.trace(trace), "trial/" + str(trial.id))
            observed["trace"] = trace["trace_id"]
        case = next(c for c in revision.cases if c.name == trial.payload["case"])
        fields = dict(observed=observed)
        state = "error" if "error" in observed else "scored"
        if state == "scored":
            fields["score"] = evaluate(case.oracle, observed, plan.cutoff, revision.family)
            if observed.get("source") == "media":
                fields["score"]["metrics"].update(
                    complete_evidence_set=int(
                        not fields["score"]["missing"] and not observed["missing"]
                    ),
                    missing_roles=len(observed["missing"]),
                    source_witness=int("implementation" in observed["roles"]),
                    counterevidence=int("counterevidence" in observed["roles"]),
                )
            if observed.get("source") == "milestone_g":
                score = fields["score"]
                score["metrics"].update(
                    {k: v for k, v in observed["g_metrics"].items() if isinstance(v, int | float)}
                )
                if observed.get("refusal"):
                    # A refusal is correct only where the case explicitly requires one.
                    expected = case.oracle.outcome == "refused"
                    score["refusal"] = "expected" if expected else "unexpected"
                    score["metrics"].update(
                        expected_refusal=int(expected), unexpected_refusal=int(not expected)
                    )
        self.finish(run, trial, state, fields)
        return dict(id=str(trial.id), state=state, **fields)

    def packet(self, key: UUID) -> Data:
        row = self.get(db.TRIALS, key)
        if row.state != "scored":
            raise ToolError("TRIAL_UNAVAILABLE", "conflict")
        revision, _ = self.design(self.get(db.EXPERIMENTS, row.experiment))
        observed = row.payload["observed"]
        view = dict(
            trial=str(key),
            rubric=revision.rubric,
            family=revision.family,
            evidence={k: observed.get(k) for k in ("items", "outcome", "gaps")},
        )
        return {**view, "packet": digest(view)}

    def assess(self, item: Assessment, *, local: Data | None = None) -> UUID:
        if item.reviewer.startswith("local-") and not local:
            raise ToolError("RESERVED_REVIEWER", "denied")
        screen_output(item.model_dump(mode="json"))
        self.get(db.TRIALS, item.trial, True)
        packet = self.packet(item.trial)
        anchors = set(packet["evidence"]["items"]) | {item.packet}
        if item.packet != packet["packet"] or not set(item.evidence) <= anchors:
            raise ToolError("REVIEW_BINDING_INVALID", "conflict")
        reviews = self.reviews(item.trial)
        previous = reviews.get(item.reviewer)
        if len(reviews) >= 64 or (previous and previous.payload["source"] != item.source):
            raise ToolError("REVIEW_LIMIT_OR_ROLE_CHANGE", "denied")
        if item.replaces != (previous.id if previous else None):
            raise ToolError("STALE_ASSESSMENT", "conflict")
        if item.source == "adjudication" and any(
            r.payload["source"] == "adjudication" and r.reviewer != item.reviewer
            for r in reviews.values()
        ):
            raise ToolError("EXISTING_ADJUDICATION", "conflict")
        if (
            item.source == "adjudication"
            and len(
                [
                    r
                    for r in reviews.values()
                    if r.payload["source"] == "human" and r.reviewer != item.reviewer
                ]
            )
            < 2
        ):
            raise ToolError("INDEPENDENT_REVIEWS_REQUIRED", "denied")
        version = item.model_dump(mode="json")
        if local:
            version["local"] = local
        if item.source == "adjudication":
            version["human_basis"] = sorted(
                str(r.id) for r in reviews.values() if r.payload["source"] == "human"
            )
        return self.put(db.REVIEWS, version, trial=item.trial, reviewer=item.reviewer)

    def reviews(self, key: UUID) -> dict[str, Any]:
        rows = self.s.execute(self.query(db.REVIEWS).filter_by(trial=key).limit(129)).all()
        if len(rows) > 128 or any(digest(r.payload) != r.fingerprint for r in rows):
            raise ToolError("REVIEW_INTEGRITY", "integrity_failed")
        replaced = {r.payload["replaces"] for r in rows}
        return {r.reviewer: r for r in rows if str(r.id) not in replaced}

    def analysis(self, key: UUID, judge: str | None) -> Data:
        run = self.get(db.EXPERIMENTS, key)
        revision, plan = self.design(run)
        trials = self.trials(key)
        if len(trials) != run.payload["contract"]["expected"]:
            raise ToolError("MATRIX_INCOMPLETE", "integrity_failed")
        rows, pairs = [], []
        for trial in trials:
            data = dict(trial.payload)
            if judge or data.get("score", {}).get("verdict") == "review":
                latest = self.reviews(trial.id)
                humans = sorted(
                    str(r.id) for r in latest.values() if r.payload["source"] == "human"
                )
                reviews = [
                    r.payload
                    for r in latest.values()
                    if r.payload.get("human_basis", humans) == humans
                ]
                adjudicated = [r["decision"] for r in reviews if r["source"] == "adjudication"]
                if len(adjudicated) == 1:
                    if data.get("score", {}).get("verdict") == "review":
                        data["score"] = {**data["score"], "verdict": adjudicated[0]}
                    selected = [r["decision"] for r in reviews if judge and r["judge"] == judge]
                    if len(selected) == 1:
                        pairs.append((adjudicated[0], selected[0]))
            rows.append(data)
        # A contract without an estimator was registered when only the bootstrap existed.
        result = report(
            revision, plan, rows, run.payload["contract"].get("estimator", LEGACY_BOOTSTRAP)
        )
        if result["decision"] == "mechanics_only":
            return result
        if models := self._models(revision, plan):
            result["generation_model_name_matches"] = models
        if revision.split == "holdout":
            holdout = result["holdout"] = self._holdout(run)
            result["decision_qualifiers"] = [
                label
                for label, applies in (
                    ("holdout_reused", holdout["reused"]),
                    ("holdout_overlaps_other_split", holdout["shared_with_other_splits"]),
                    ("legacy_estimator", result["estimator"] == LEGACY_BOOTSTRAP),
                )
                if applies
            ]
        if judge:
            result["calibration"] = calibration(pairs)
            if (
                revision.split != "calibration"
                or len(pairs) != len(rows)
                or len({c.cluster for c in revision.cases}) != len(rows)
            ):
                result["calibration"]["eligible_for_advisory_use"] = False
        return result

    def bundle(self, root: str | None, request: Bundle) -> UUID:
        record = rescore(self.project, root, request)
        screen_output(record)
        if len(str(record)) > 262144:
            raise ToolError("BUNDLE_RESULT_LIMIT", "invalid")
        return self.put(
            db.LEGACY, record, uuid5(self.project, digest(record)), family=request.family
        )

    def archive(self, root: str | None, name: str) -> UUID:
        if not root:
            raise ToolError("ARCHIVE_DISABLED", "denied")
        path = Path(root).resolve(strict=True) / ".buildlens-eval" / "runs" / name
        files = [path / item for item in ("dataset.json", "corpus.json", "manifest.json")]
        files.extend((path / "cases").glob("*.json"))
        if (
            len(files) > 4096
            or any(f.resolve(strict=True) != f or not f.is_file() for f in files)
            or sum(f.stat().st_size for f in files) > 128 * 1024**2
        ):
            raise ToolError("ARCHIVE_BOUNDARY", "denied")
        manifest, dataset, results = load_run(path)
        actual = {r["case_id"] + "." + r["variant"]: r["result_digest"] for r in results}
        if (
            manifest["project_id"] != str(self.project)
            or actual != manifest["result_digests"]
            or manifest["results_written"] != len(results)
            or not set(manifest["case_selection"]) <= {c.id for c in dataset.cases}
        ):
            raise ToolError("ARCHIVE_MEMBERSHIP", "integrity_failed")
        record = {
            k: manifest.get(k)
            for k in (
                "dataset_digest",
                "corpus_digest",
                "snapshot_id",
                "case_selection",
                "variants",
                "status",
                "comparison_valid",
                "review_status",
                "verification_states",
                "provisional",
                "answers",
                "rubric_version",
                "metric_version",
                "result_digests",
            )
        }
        cases = {c.id: c for c in dataset.cases}
        rescored = {}
        for row in results:
            case = cases[row["case_id"]]
            if row["binding"] and row["outcome"] == "success":
                scores = score_result(
                    case, _binding(row["binding"], case), row["observations"], row["outcome"]
                )
                rescored[case.id + "." + row["variant"]] = metric_values(scores)
        record["offline_scores"] = rescored
        screen_output(record)
        record.update(
            outcomes=dict(Counter(r["outcome"] for r in results)),
            expected=len(manifest["case_selection"]) * len(manifest["variants"]),
            qualification="Historical observations only. Embedded scores were excluded.",
        )
        return self.put(db.LEGACY, record, uuid5(self.project, digest(record)), family="rag")


def execute(state: Any, project: UUID, job: Data) -> Data:
    if job["retained"]:
        return project_trace(job["retained"], job["family"])
    if job.get("binding") is not None:
        return milestone_g.execute(job, job.get("fixtures"), project)
    arm = job["arm"]
    if job.get("media") and arm.media_policy:
        from buildlens.application.multimodal import Search
        from buildlens.infrastructure.persistence.media import Media

        media = job["media"]
        mode = {"lexical": "lexical", "minilm": "text"}.get(arm.media_policy, "visual")
        req = Search.model_validate(
            dict(
                query=job["query"],
                revisions=[media.revision],
                modality=mode,
                policy="weighted" if arm.media_policy == "weighted" else "rrf",
                limit=min(24, job["cutoff"]),
            )
        )
        packed, _, _ = Media(state.session_factory, project, state.settings).search(
            req, snapshot=job["snapshot"]
        )
        gaps = []
        if (
            packed.incomplete_context
            or mode == "visual"
            and not packed.encoder.startswith("qwen3-")
            or mode == "text"
            and not packed.encoder.startswith("minilm:")
        ):
            gaps.append("media_capability_unavailable")
        return dict(
            source="media",
            items=[item.identity for item in packed.items],
            roles=[item.role for item in packed.items],
            missing=packed.missing,
            encoder=packed.encoder,
            outcome="returned",
            gaps=gaps,
            classification="local_only",
            dependencies=[str(media.revision)],
        )
    gaps = []
    result: RetrievalResult | ContextResult
    if job["family"] == "retrieval":
        result = retrieval_service(state).search(
            project, job["snapshot"], arm.mode, job["query"], top_k=job["cutoff"]
        )
        ids = [str(hit.chunk.id) for hit in result.hits]
        if result.executed_mode != arm.mode:
            gaps.append("retrieval_fallback")
    else:
        context = context_service(state).build(
            project, job["snapshot"], job["query"], arm.mode, arm.ranking
        )
        ids = [str(item.chunk.id) for item in context.items]
        result = context
        if context.retrieval.executed_mode != arm.mode:
            gaps.append("retrieval_fallback")
        if job["family"] == "ranking":
            ranking = context.ranking_observation
            if not ranking:
                gaps.append("missing_ranking")
                ids = []
            else:
                rerank = arm.ranking == "local_cross_encoder"
                candidates = [
                    c for c in ranking.candidates if not rerank or c.rerank_rank is not None
                ]
                ids = [
                    str(c.chunk_id)
                    for c in sorted(
                        candidates,
                        key=lambda c: (c.rerank_rank or 0) if rerank else c.retrieval_rank,
                    )
                ]
                if rerank and not ids:
                    gaps.append("reranker_unavailable")
    return dict(
        source="local",
        items=ids,
        outcome="returned",
        gaps=gaps,
        processing=str(result.processing_run.id),
        snapshot=str(job["snapshot"]),
        embedding=str(result.embedding_run.id) if result.embedding_run else None,
    )


def run_one(state: Any, project: UUID, key: UUID, fingerprint: str) -> Data:
    root = getattr(state.settings, "evaluation_archive_root", None)
    with state.session_factory.begin() as session:
        job = Platform(session, project).claim(key, fingerprint, fixtures=root)
    episode = Episode(project, state.settings.trace_tariffs)
    start = monotonic_ns()
    try:
        with episode.activate(), span("evaluation.trial"):
            observed = execute(state, project, job)
    except Exception as error:
        # A harness failure, distinct from an expected safe refusal (scored observation).
        observed = dict(error=type(error).__name__[:80])
        if isinstance(error, ToolError) and job.get("binding") is not None:
            observed["code"] = error.code[:80]
    observed["elapsed_ns"] = monotonic_ns() - start
    native = job.get("binding") is not None
    trace = None if job["retained"] or job.get("media") or native else episode.finish()
    if trace and not observed.get("error") and not observed.get("gaps"):
        trace["intervention"] = dict(
            family=job["family"],
            snapshot=str(job["snapshot"]),
            query_digest=digest(job["query"]),
            mode=job["arm"].mode,
            ranking=job["arm"].ranking,
            processing=observed["processing"],
            embedding=observed["embedding"],
            cutoff=job["cutoff"],
            environment=job["environment"],
        )
    with state.session_factory.begin() as session:
        return Platform(session, project).publish(key, job, observed, trace)
