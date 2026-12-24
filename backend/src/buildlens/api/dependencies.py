from collections.abc import Generator
from typing import cast

from fastapi import Depends, Request
from sqlalchemy.orm import Session, sessionmaker

from buildlens.application.architecture import ArchitectureService
from buildlens.application.architecture_queries import ArchitectureQueries
from buildlens.application.architecture_rules import ArchitectureRulesService
from buildlens.application.ask import AskService
from buildlens.application.context import ContextService
from buildlens.application.embeddings import EmbeddingService
from buildlens.application.flow import FlowService
from buildlens.application.flow_evidence import FlowEvidenceService
from buildlens.application.flow_explanation import FlowExplanationService
from buildlens.application.flow_references import FlowReferenceService
from buildlens.application.flow_trace_service import FlowTraceService
from buildlens.application.jobs import JobService
from buildlens.application.pipeline import PipelineService
from buildlens.application.processing import ProcessingService
from buildlens.application.projects import ProjectService
from buildlens.application.retrieval import RetrievalService
from buildlens.application.semantic_catalog import SemanticCatalogService
from buildlens.application.semantic_generation import SemanticGenerationService
from buildlens.application.snapshots import SnapshotService
from buildlens.application.structural import StructuralAnalysisService
from buildlens.infrastructure.persistence.database import get_session
from buildlens.infrastructure.persistence.repositories import SqlAlchemyProjectRepository
from buildlens.infrastructure.runtime import (
    architecture_rules_service,
    architecture_service,
    ask_service,
    context_service,
    embedding_service,
    flow_evidence_service,
    flow_explanation_service,
    flow_reference_service,
    flow_service,
    flow_trace_service,
    job_service,
    pipeline_service,
    processing_service,
    retrieval_service,
    semantic_catalog_service,
    semantic_generation_service,
    snapshot_service,
    structural_service,
)


def get_session_factory(request: Request) -> sessionmaker[Session]:
    return cast(sessionmaker[Session], request.app.state.session_factory)


def get_database_session(
    session_factory: sessionmaker[Session] = Depends(get_session_factory),
) -> Generator[Session, None, None]:
    yield from get_session(session_factory)


def get_project_service(session: Session = Depends(get_database_session)) -> ProjectService:
    return ProjectService(SqlAlchemyProjectRepository(session))


def get_snapshot_service(request: Request) -> SnapshotService:
    return snapshot_service(request.app.state)


def get_structural_analysis_service(request: Request) -> StructuralAnalysisService:
    return structural_service(request.app.state)


def get_pipeline_service(request: Request) -> PipelineService:
    return pipeline_service(request.app.state)


def get_job_service(request: Request) -> JobService:
    return job_service(request.app.state)


def get_processing_service(request: Request) -> ProcessingService:
    return processing_service(request.app.state)


def get_flow_evidence_service(request: Request) -> FlowEvidenceService:
    return flow_evidence_service(request.app.state)


def get_flow_service(request: Request) -> FlowService:
    return flow_service(request.app.state)


def get_flow_reference_service(request: Request) -> FlowReferenceService:
    return flow_reference_service(request.app.state)


def get_flow_trace_service(request: Request) -> FlowTraceService:
    return flow_trace_service(request.app.state)


def get_flow_explanation_service(request: Request) -> FlowExplanationService:
    return flow_explanation_service(request.app.state)


def get_architecture_service(request: Request) -> ArchitectureService:
    return architecture_service(request.app.state)


def get_architecture_queries(request: Request) -> ArchitectureQueries:
    return ArchitectureQueries(architecture_service(request.app.state))


def get_architecture_rules(request: Request) -> ArchitectureRulesService:
    return architecture_rules_service(request.app.state)


def get_semantic_catalog_service(request: Request) -> SemanticCatalogService:
    return semantic_catalog_service(request.app.state)


def get_semantic_generation_service(request: Request) -> SemanticGenerationService:
    return semantic_generation_service(request.app.state)


def get_embedding_service(request: Request) -> EmbeddingService:
    return embedding_service(request.app.state)


def get_retrieval_service(request: Request) -> RetrievalService:
    return retrieval_service(request.app.state)


def get_context_service(request: Request) -> ContextService:
    return context_service(request.app.state)


def get_ask_service(request: Request) -> AskService:
    return ask_service(request.app.state)
