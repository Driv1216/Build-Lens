"""An explicitly requested, offline, top-result relevance opinion for calibration."""

from dataclasses import asdict
from math import isfinite
from typing import Any
from uuid import UUID

from buildlens.application.context import ContextService
from buildlens.application.tools import ToolError
from buildlens.domain.experiments import Assessment, Fingerprint
from buildlens.domain.source import digest
from buildlens.domain.tools import Contract
from buildlens.infrastructure.evaluation.platform import Platform
from buildlens.infrastructure.persistence import observability_schema as db
from buildlens.infrastructure.persistence.embeddings import SqlAlchemyEmbeddingStore
from buildlens.infrastructure.persistence.processing import SqlAlchemyProcessingStore
from buildlens.infrastructure.persistence.retrieval import SqlAlchemyContextEvidenceStore


class Judge(Contract):
    trial: UUID
    packet: Fingerprint


def judge_top(state: Any, project: UUID, request: Judge) -> dict[str, Any]:
    factory, runtime = state.session_factory, state.reranker_runtime
    with factory.begin() as session:
        store = Platform(session, project)
        trial = store.get(db.TRIALS, request.trial)
        packet = store.packet(trial.id)
        if packet["packet"] != request.packet:
            raise ToolError("REVIEW_BINDING_INVALID", "conflict")
        run = store.get(db.EXPERIMENTS, trial.experiment)
        revision, plan = store.design(run)
        case = next(c for c in revision.cases if c.name == trial.payload["case"])
        observed = trial.payload["observed"]
        if (
            revision.family != "retrieval"
            or plan.relevance_threshold is None
            or case.query is None
            or case.snapshot is None
            or observed["source"] != "local"
        ):
            raise ToolError("LOCAL_JUDGE_NOT_REGISTERED", "denied")
        if store.authority(revision) != run.payload["contract"]["authority"]:
            raise ToolError("EVALUATION_AUTHORITY_CHANGED", "conflict")
    specification = dict(
        version="local.top_result.v1",
        model=asdict(runtime.provider.contract),
        threshold=plan.relevance_threshold,
        rubric=revision.rubric,
    )
    identity = digest(specification)
    decision, raw = "abstain", None
    if observed["items"] and not observed["gaps"]:
        top = UUID(observed["items"][0])
        processing = SqlAlchemyProcessingStore(factory).active(project, case.snapshot)
        embedding = (
            SqlAlchemyEmbeddingStore(factory).active(project, case.snapshot)
            if observed.get("embedding")
            else None
        )
        if (
            processing is None
            or str(processing.id) != observed["processing"]
            or observed.get("embedding")
            and (not embedding or str(embedding.id) != observed["embedding"])
        ):
            raise ToolError("JUDGE_AUTHORITY_CHANGED", "conflict")
        with SqlAlchemyContextEvidenceStore(factory).session(
            project, case.snapshot, processing, embedding, 5000
        ) as evidence:
            chunk = evidence.hydrate([top]).get(top)
            if not chunk:
                raise ToolError("JUDGE_EVIDENCE_MISSING", "conflict")
            ContextService._validate_chunk(chunk)
        if not runtime.lock.acquire(False):
            raise ToolError("RERANKER_BUSY", "busy")
        try:
            scores = runtime.provider.score(
                case.query, [chunk], state.settings.reranker_inference_timeout_seconds
            )
        except Exception:
            raise ToolError("LOCAL_JUDGE_UNAVAILABLE") from None
        finally:
            runtime.lock.release()
        if len(scores) != 1 or scores[0].chunk_id != top:
            raise ToolError("LOCAL_JUDGE_MISMATCH", "integrity_failed")
        raw = scores[0].score
        if raw is not None and not scores[0].exclusion_reason:
            if type(raw) is not float or not isfinite(raw):
                raise ToolError("LOCAL_JUDGE_INVALID", "integrity_failed")
            decision = "pass" if raw >= plan.relevance_threshold else "fail"
    assessment = Assessment(
        trial=trial.id,
        packet=request.packet,
        reviewer="local-" + identity,
        source="model",
        decision=decision,
        judge=identity,
        evidence=[request.packet],
        rationale="Top-result relevance only. Advisory.",
    )
    with factory.begin() as session:
        store = Platform(session, project)
        if store.authority(revision) != run.payload["contract"]["authority"]:
            raise ToolError("EVALUATION_AUTHORITY_CHANGED", "conflict")
        key = store.assess(assessment, local=dict(specification=specification, score=raw))
        return dict(id=str(key), judge=identity, decision=decision, raw=raw, advisory=True)
