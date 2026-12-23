"""Shared local RAG construction and ownership, independent of FastAPI."""

from __future__ import annotations

import asyncio
from contextlib import AsyncExitStack
from pathlib import Path
from threading import Lock
from typing import Any

from sqlalchemy import create_engine

from buildlens.application.architecture import ArchitectureGraphCache, ArchitectureService
from buildlens.application.architecture_evaluation import ArchitectureEvaluationService
from buildlens.application.architecture_queries import ArchitectureQueries
from buildlens.application.architecture_rules import ArchitectureRulesService
from buildlens.application.ask import AskService
from buildlens.application.build_sessions import BuildSessions
from buildlens.application.context import ContextService, RerankerRuntime
from buildlens.application.embeddings import EmbeddingRuntime
from buildlens.application.flow import FlowService
from buildlens.application.flow_evidence import FlowEvidenceService
from buildlens.application.flow_explanation import FlowExplanationService
from buildlens.application.flow_trace_service import FlowTraceService, TraceGraphCache
from buildlens.application.impact import ImpactService
from buildlens.application.outbound_gate import StructuredGenerator
from buildlens.application.processing import ProcessingService
from buildlens.application.retrieval import RetrievalService
from buildlens.application.semantic_catalog import SemanticCatalogService
from buildlens.application.semantic_generation import (
    GenerationSettings,
    SemanticGenerationService,
)
from buildlens.core.config import Settings
from buildlens.domain.ask import GenerationPolicy
from buildlens.infrastructure.embeddings.supervisor import SupervisedSentenceTransformer
from buildlens.infrastructure.generation.gemini import GeminiProvider
from buildlens.infrastructure.generation.openai import OpenAIProvider
from buildlens.infrastructure.persistence.architecture import SqlAlchemyArchitectureStore
from buildlens.infrastructure.persistence.architecture_rules import SqlAlchemyArchitectureRuleStore
from buildlens.infrastructure.persistence.database import (
    create_database_engine,
    create_session_factory_from_engine,
)
from buildlens.infrastructure.persistence.embeddings import SqlAlchemyEmbeddingStore
from buildlens.infrastructure.persistence.flow import SqlAlchemyFlowStore
from buildlens.infrastructure.persistence.flow_evidence import SqlAlchemyFlowEvidenceStore
from buildlens.infrastructure.persistence.flow_explanation import SqlAlchemyFlowExplanationStore
from buildlens.infrastructure.persistence.impact import SqlAlchemyImpactStore
from buildlens.infrastructure.persistence.processing import SqlAlchemyProcessingStore
from buildlens.infrastructure.persistence.retrieval import (
    SqlAlchemyContextEvidenceStore,
    SqlAlchemyRetrievalStore,
)
from buildlens.infrastructure.persistence.semantic import SqlAlchemySemanticCatalogStore
from buildlens.infrastructure.persistence.semantic_generation import SqlAlchemyGenerationStore
from buildlens.infrastructure.persistence.structural import SqlAlchemyStructuralAnalysisStore
from buildlens.infrastructure.reranking.supervisor import SupervisedCrossEncoder
from buildlens.infrastructure.structural.impact import syntax_contract
from buildlens.infrastructure.structural.supervisor import SupervisedSourceReader
from buildlens.infrastructure.structural.worker import DEFAULT_MAX_RSS_BYTES
from buildlens.infrastructure.trace_writer import TraceWriter


def processing_service(state: Any) -> ProcessingService:
    s = state.settings
    return ProcessingService(
        SqlAlchemyProcessingStore(state.session_factory),
        state.processing_lock,
        reader=SupervisedSourceReader(),
        max_source_bytes=s.processing_max_source_bytes,
        max_total_bytes=s.processing_max_total_bytes,
        max_artifacts=s.processing_max_artifacts,
        max_chunks_per_artifact=s.processing_max_chunks_per_artifact,
        max_chunks=s.processing_max_chunks,
        overall_timeout_seconds=s.processing_overall_timeout_seconds,
    )


def semantic_catalog_service(state: Any) -> SemanticCatalogService:
    """DB-only catalog construction: processing is used for authority only (zero source reads)."""
    return SemanticCatalogService(
        SqlAlchemySemanticCatalogStore(state.session_factory),
        SqlAlchemyStructuralAnalysisStore(state.session_factory),
        processing_service(state),
        state.semantic_lock,
    )


def architecture_service(state: Any) -> ArchitectureService:
    """DB-only architecture model over the active semantic catalog (zero source reads)."""
    return ArchitectureService(
        SqlAlchemyArchitectureStore(state.session_factory),
        semantic_catalog_service(state),
        state.architecture_lock,
        state.architecture_cache,
    )


def flow_evidence_service(state: Any) -> FlowEvidenceService:
    """Stage 15: the only Stage 15 operation that reads source (supervised, fingerprint-checked)."""
    s = state.settings

    def reader() -> SupervisedSourceReader:
        return SupervisedSourceReader(s.structure_artifact_timeout_seconds, DEFAULT_MAX_RSS_BYTES)

    return FlowEvidenceService(
        SqlAlchemyFlowEvidenceStore(state.session_factory),
        reader,
        state.flow_evidence_lock,
        max_source_bytes=s.structure_max_source_bytes,
        artifact_timeout_seconds=s.structure_artifact_timeout_seconds,
    )


def flow_trace_service(state: Any) -> FlowTraceService:
    """Stage 15 traces over the verified flow model (per-run graph cache, DB only)."""
    return FlowTraceService(
        flow_service(state),
        SqlAlchemyFlowStore(state.session_factory),
        retrieval_service(state),
        state.flow_trace_cache,
    )


def flow_explanation_service(state: Any) -> FlowExplanationService:
    """Stage 15 explanations: plan-gated, through the Stage 13 gate and configured provider."""
    settings = state.settings
    return FlowExplanationService(
        flow_trace_service(state),
        semantic_catalog_service(state),
        SqlAlchemyFlowExplanationStore(state.session_factory),
        lambda: semantic_generator(settings),
        generation_settings(settings),
    )


def flow_service(state: Any) -> FlowService:
    """Stage 15 flow model: a DB-only projection (zero source reads)."""
    return FlowService(
        SqlAlchemyFlowStore(state.session_factory),
        flow_evidence_service(state),
        semantic_catalog_service(state),
        architecture_service(state),
        state.flow_lock,
    )


def architecture_evaluation_service(state: Any) -> ArchitectureEvaluationService:
    """Read-only exports of a verified run for the pre-registered evaluation (Milestone D)."""
    return ArchitectureEvaluationService(
        architecture_service(state), SqlAlchemyArchitectureStore(state.session_factory)
    )


def architecture_rules_service(state: Any) -> ArchitectureRulesService:
    """Owner-declared rule sets (append-only) evaluated over verified architecture runs."""
    return ArchitectureRulesService(
        SqlAlchemyArchitectureRuleStore(state.session_factory),
        ArchitectureQueries(architecture_service(state)),
    )


def semantic_generator(settings: Settings) -> StructuredGenerator:
    """Construct (never contact) the configured semantic provider. There is no fallback."""
    tokens = settings.semantic_max_output_tokens
    if settings.semantic_provider == "gemini":
        from buildlens.infrastructure.generation.semantic_gemini import (
            DEFAULT_MODEL as GEMINI_MODEL,
        )
        from buildlens.infrastructure.generation.semantic_gemini import GeminiSemanticGenerator

        key = settings.gemini_api_key.get_secret_value() if settings.gemini_api_key else None
        return GeminiSemanticGenerator(
            key,
            settings.semantic_model or GEMINI_MODEL,
            tokens,
            inline_schema=settings.semantic_inline_schema,
        )
    if settings.semantic_provider == "openai":
        from buildlens.infrastructure.generation.semantic_openai import (
            DEFAULT_MODEL as OPENAI_MODEL,
        )
        from buildlens.infrastructure.generation.semantic_openai import OpenAISemanticGenerator

        key = settings.openai_api_key.get_secret_value() if settings.openai_api_key else None
        return OpenAISemanticGenerator(key, settings.semantic_model or OPENAI_MODEL, tokens)
    from buildlens.infrastructure.generation.semantic_local import LoopbackGenerator

    return LoopbackGenerator(settings.semantic_base_url, settings.semantic_model or "local", tokens)


def generation_settings(settings: Settings) -> GenerationSettings:
    return GenerationSettings(
        enabled=settings.semantic_generation_enabled,
        max_output_tokens=settings.semantic_max_output_tokens,
        request_byte_ceiling=settings.semantic_request_byte_ceiling,
        max_outbound_requests=settings.semantic_max_outbound_requests,
        max_attempts_per_entity=settings.semantic_max_attempts_per_entity,
        max_consecutive_provider_failures=settings.semantic_max_consecutive_provider_failures,
        deadline_seconds=settings.semantic_deadline_seconds,
        plan_ttl_seconds=settings.semantic_plan_ttl_seconds,
        request_timeout_seconds=settings.semantic_request_timeout_seconds,
        retain_rejected_output=settings.semantic_retain_rejected_output,
    )


def semantic_generation_service(state: Any) -> SemanticGenerationService:
    settings = state.settings
    return SemanticGenerationService(
        semantic_catalog_service(state),
        SqlAlchemySemanticCatalogStore(state.session_factory),
        SqlAlchemyGenerationStore(state.session_factory),
        lambda: semantic_generator(settings),
        generation_settings(settings),
    )


def retrieval_service(state: Any) -> RetrievalService:
    return RetrievalService(
        processing_service(state),
        state.embedding_runtime,
        SqlAlchemyEmbeddingStore(state.session_factory),
        SqlAlchemyRetrievalStore(state.session_factory),
        search_timeout_seconds=state.settings.embeddings_search_timeout_seconds,
    )


def context_service(state: Any) -> ContextService:
    s = state.settings
    return ContextService(
        retrieval_service(state),
        state.reranker_runtime,
        SqlAlchemyContextEvidenceStore(state.session_factory),
        request_timeout_seconds=s.context_request_timeout_seconds,
        rerank_timeout_seconds=s.reranker_inference_timeout_seconds,
        byte_limit=s.context_max_bytes,
        item_limit=s.context_max_items,
        source_byte_limit=s.context_max_source_bytes,
        response_byte_limit=s.context_max_response_bytes,
    )


def ask_service(state: Any) -> AskService:
    return AskService(
        context_service(state),
        state.generation_provider,
        enabled=state.settings.ask_enabled,
        policy=GenerationPolicy.for_provider(state.settings.generation_provider),
    )


def impact_service(state: Any) -> ImpactService:
    return ImpactService(
        SqlAlchemyImpactStore(state.impact_engine),
        lambda: SupervisedSourceReader(
            state.settings.structure_artifact_timeout_seconds, DEFAULT_MAX_RSS_BYTES
        ),
        syntax_contract(),
        max_source=state.settings.structure_max_source_bytes,
    )


class LocalRuntime:
    """One worker/lock set per CLI invocation or HTTP lifespan; no eager model loading."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.workflow_jobs: set[asyncio.Task[Any]] = set()
        self.workflow_slots = asyncio.Semaphore(2)
        self.build_sessions = BuildSessions()
        self.engine = create_database_engine(settings)
        self.impact_engine = create_engine(
            settings.database_url,
            pool_pre_ping=True,
            hide_parameters=True,
            pool_size=2,
            max_overflow=0,
            pool_timeout=0.3,
            connect_args={"connect_timeout": 2},
        )
        self.session_factory = create_session_factory_from_engine(self.engine)
        self.scan_lock = Lock()
        self.analysis_lock = Lock()
        self.planning_runtime_lock = Lock()
        self.planning_runtime_instance: Any = None
        self.processing_lock = Lock()
        self.semantic_lock = Lock()
        self.architecture_lock = Lock()
        self.architecture_cache = ArchitectureGraphCache()
        self.flow_evidence_lock = Lock()
        self.flow_lock = Lock()
        self.flow_trace_cache = TraceGraphCache()
        self.embedding_runtime = EmbeddingRuntime(
            SupervisedSentenceTransformer(
                Path(settings.embeddings_cache_dir).expanduser(),
                revision=settings.embeddings_model_revision,
                model_load_timeout_seconds=settings.embeddings_model_load_timeout_seconds,
                batch_timeout_seconds=settings.embeddings_batch_timeout_seconds,
                window_batch_size=settings.embeddings_window_batch_size,
                max_rss_bytes=settings.embeddings_worker_max_rss_bytes,
            )
        )
        self.reranker_runtime = RerankerRuntime(
            SupervisedCrossEncoder(
                Path(settings.reranker_cache_dir).expanduser(),
                revision=settings.reranker_model_revision,
                model_load_timeout_seconds=settings.reranker_model_load_timeout_seconds,
                batch_timeout_seconds=settings.reranker_inference_timeout_seconds,
                batch_size=settings.reranker_batch_size,
                max_rss_bytes=settings.reranker_worker_max_rss_bytes,
            )
        )
        # Milestone G Stage 35: guarded integrations are composed lazily on first use.
        # A shared box (not a rebound attribute) so shutdown sees what app.state created.
        self.external_lock = Lock()
        self.external_runtime_box: list[Any] = []
        # Milestone G Stage 36: the native skill service is composed lazily on first use.
        self.skills_lock = Lock()
        self.skills_runtime_box: list[Any] = []
        # Milestone G Stage 37: the semantic review service is composed lazily on first use.
        self.reviews_lock = Lock()
        self.reviews_runtime_box: list[Any] = []
        # Stage 12: the lab store and framework workers are created lazily on first lab use.
        self.lab_workers: Any = None
        self.lab_service_instance: Any = None
        self.generation_provider = (
            GeminiProvider(
                settings.gemini_api_key.get_secret_value() if settings.gemini_api_key else None
            )
            if settings.generation_provider == "gemini"
            else OpenAIProvider(
                settings.openai_api_key.get_secret_value() if settings.openai_api_key else None
            )
        )

        self.trace_writer = (
            TraceWriter(settings.database_url, settings.trace_max_records_per_project)
            if settings.observability_enabled
            else None
        )

    async def close(self) -> None:
        try:
            if self.workflow_jobs:
                await asyncio.gather(*self.workflow_jobs, return_exceptions=True)
        finally:
            # Register in reverse shutdown order after jobs finish creating lazy owners.
            async with AsyncExitStack() as cleanup:
                cleanup.callback(self.engine.dispose)
                cleanup.callback(self.impact_engine.dispose)
                cleanup.push_async_callback(self.generation_provider.close)
                cleanup.callback(self.reranker_runtime.close)
                cleanup.callback(self.embedding_runtime.close)
                if self.lab_workers is not None:
                    cleanup.callback(self.lab_workers.close)
                for external in getattr(self, "external_runtime_box", ()):
                    cleanup.push_async_callback(external.close)
                for reviews in getattr(self, "reviews_runtime_box", ()):
                    cleanup.push_async_callback(reviews.close)
                if self.trace_writer is not None:
                    cleanup.push_async_callback(asyncio.to_thread, self.trace_writer.close)
