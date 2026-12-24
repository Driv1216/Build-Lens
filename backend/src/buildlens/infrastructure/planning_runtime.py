"""Shared composition for the independent tool surface and Plan Mode."""

from collections.abc import Callable
from functools import wraps
from threading import BoundedSemaphore, Event, Lock
from typing import Any, ParamSpec, TypeVar, cast
from uuid import UUID

from sqlalchemy.exc import SQLAlchemyError

from buildlens.application import (
    architecture,
    context,
    embeddings,
    flow,
    processing,
    semantic_catalog,
)
from buildlens.application.plan_acquisition import Acquisition
from buildlens.application.planning import PlanLimits, Planning
from buildlens.application.tool_intelligence import IntelligenceTools
from buildlens.application.tool_sources import SourceTools
from buildlens.application.tools import Dispatcher, Tool, ToolError
from buildlens.domain.tools import (
    ArchitectureArgs,
    CatalogResult,
    DiffArgs,
    EntityArgs,
    FileText,
    FlowArgs,
    GitArgs,
    GitResult,
    ImpactArgs,
    ImpactResult,
    InventoryArgs,
    InventoryPage,
    KnowledgePage,
    ReadArgs,
    Relationships,
    RetrieveArgs,
    SymbolArgs,
    SymbolPage,
    TestArgs,
    TestResult,
    TextArgs,
    TextPage,
)
from buildlens.infrastructure.discovery.tool_git import GitTools
from buildlens.infrastructure.persistence.planning import SqlAlchemyPlans
from buildlens.infrastructure.persistence.tool_inventory import ToolInventory
from buildlens.infrastructure.persistence.tool_relationships import IndexedRelationships
from buildlens.infrastructure.routing_runtime import routes
from buildlens.infrastructure.runtime import (
    architecture_rules_service,
    architecture_service,
    context_service,
    flow_service,
    flow_trace_service,
    impact_service,
    processing_service,
    retrieval_service,
    semantic_catalog_service,
    semantic_generator,
)
from buildlens.infrastructure.structural.supervisor import SupervisedSourceReader

P = ParamSpec("P")
T = TypeVar("T")


def _native_errors(call: Callable[P, T]) -> Callable[P, T]:
    @wraps(call)
    def translate(*args: P.args, **kwargs: P.kwargs) -> T:
        try:
            return call(*args, **kwargs)
        except (
            architecture.ArchitectureIntegrityError,
            architecture.ArchitectureEvidenceInvalidError,
            flow.FlowIntegrityError,
        ):
            raise ToolError("NATIVE_ANALYTICAL_INTEGRITY_FAILED", "integrity_failed") from None
        except (
            architecture.ArchitectureStaleError,
            flow.FlowStaleError,
            processing.ProcessingConflictError,
            context.ContextConflictError,
            embeddings.EmbeddingConflictError,
            semantic_catalog.SemanticCatalogStaleError,
        ):
            raise ToolError("NATIVE_AUTHORITY_STALE", "conflict") from None
        except (context.ContextBusyError, embeddings.EmbeddingBusyError):
            raise ToolError("NATIVE_SERVICE_BUSY", "busy") from None
        except (
            architecture.ArchitectureRequiredError,
            architecture.ArchitectureNotFoundError,
            flow.FlowRequiredError,
            flow.FlowNotFoundError,
            processing.CurrentContentUnavailableError,
            processing.ProcessingNotFoundError,
            context.ContextUnavailableError,
            embeddings.EmbeddingUnavailableError,
            embeddings.EmbeddingPreparationRequiredError,
            embeddings.EmbeddingNotFoundError,
            semantic_catalog.SemanticCatalogRequiredError,
            semantic_catalog.SemanticNotFoundError,
        ):
            raise ToolError("NATIVE_AUTHORITY_UNAVAILABLE") from None
        except SQLAlchemyError as error:
            code = getattr(getattr(error, "orig", None), "sqlstate", None)
            if code in {"57014", "55P03"}:
                raise ToolError("NATIVE_TIMEOUT", "timeout") from None
            raise ToolError("NATIVE_DATABASE_UNAVAILABLE") from None

    return translate


class PlanningRuntime:
    def __init__(self, state: Any) -> None:
        settings = state.settings
        from buildlens.infrastructure.persistence.work_meter import install

        install(state.engine)
        install(state.impact_engine)
        self.inventory = ToolInventory(state.session_factory)
        sources = SourceTools(
            self.inventory,
            lambda: SupervisedSourceReader(),
            min(settings.fingerprint_max_file_bytes, settings.structure_max_source_bytes),
        )
        git = GitTools(sources)
        self.intelligence = IntelligenceTools(
            IndexedRelationships(state.session_factory),
            retrieval_service(state),
            context_service(state),
            semantic_catalog_service(state),
            architecture_service(state),
            architecture_rules_service(state),
            flow_service(state),
            flow_trace_service(state),
            impact_service(state),
        )
        intel = self.intelligence
        tools: list[Tool[Any]] = [
            Tool(
                "list_files",
                "Page admitted snapshot inventory.",
                "snapshot_read",
                InventoryArgs,
                InventoryPage,
                _native_errors(sources.list_files),
            ),
            Tool(
                "read_file",
                "Read a verified source window.",
                "snapshot_read",
                ReadArgs,
                FileText,
                _native_errors(sources.read_file),
            ),
            Tool(
                "search_text",
                "Search admitted, fingerprint-verified source literally.",
                "snapshot_read",
                TextArgs,
                TextPage,
                _native_errors(sources.search_text),
            ),
            Tool(
                "search_symbols",
                "Resolve declarations by literal name.",
                "analysis",
                SymbolArgs,
                SymbolPage,
                _native_errors(intel.symbols),
            ),
            Tool(
                "git_status",
                "Observe current Git changes in the admitted scope.",
                "live_read",
                GitArgs,
                GitResult,
                _native_errors(git.status),
            ),
            Tool(
                "git_diff",
                "Inspect a bounded staged or unstaged Git difference.",
                "live_read",
                DiffArgs,
                GitResult,
                _native_errors(git.diff),
            ),
            Tool(
                "retrieve_knowledge",
                "Retrieve or rerank published source evidence.",
                "analysis",
                RetrieveArgs,
                KnowledgePage,
                _native_errors(intel.retrieve),
                timeout=18,
            ),
            Tool(
                "inspect_entity",
                "Open a semantic entity and verified facts.",
                "analysis",
                EntityArgs,
                CatalogResult,
                _native_errors(intel.entity),
            ),
            Tool(
                "query_architecture",
                "Read scoped architecture relationships or rules.",
                "analysis",
                ArchitectureArgs,
                Relationships,
                _native_errors(intel.query_architecture),
            ),
            Tool(
                "trace_flow",
                "Read scoped flow relationships or a bounded full trace.",
                "analysis",
                FlowArgs,
                Relationships,
                _native_errors(intel.trace_flow),
            ),
            Tool(
                "analyze_impact",
                "Read entity exposure or a retained confirmed impact report.",
                "analysis",
                ImpactArgs,
                ImpactResult,
                _native_errors(intel.analyze),
                timeout=15,
                variants={
                    "entity": "analysis",
                    "snapshots": "analysis",
                    "retained": "analysis",
                    "hypothesis": "buildlens_write",
                },
            ),
            Tool(
                "run_test",
                "Reserved target test execution capability.",
                "target_execution",
                TestArgs,
                TestResult,
                None,
                unavailable="ISOLATED_EXECUTION_UNAVAILABLE",
            ),
        ]
        self.dispatcher = Dispatcher(
            tools,
            _native_errors(self.inventory.authority),
            _native_errors(self.inventory.retain),
            BoundedSemaphore(settings.tool_max_concurrency),
            settings.tool_max_result_bytes,
            audit=self.inventory.audit,
            confirmed_impact=lambda scope, capability, work: intel.hypothesis(
                scope, capability.request, capability.prepare, work
            ),
        )
        self.store = SqlAlchemyPlans(state.session_factory)
        model_settings = settings.model_copy(
            update={
                "semantic_max_output_tokens": settings.plan_max_output_tokens,
                "semantic_inline_schema": False,
            }
        )
        active: dict[UUID, Event] = {}
        self.planning = Planning(
            self.store,
            self.inventory,
            _native_errors(self.inventory.authority),
            Acquisition(
                self.dispatcher,
                invocation_limit=settings.plan_max_invocations,
                projected_limit=settings.plan_max_projected_bytes,
                source_limit=settings.plan_max_source_bytes,
            ),
            intel,
            processing_service(state),
            sources,
            (lambda: semantic_generator(model_settings))
            if settings.plan_generation_enabled
            else None,
            PlanLimits(
                settings.plan_timeout_seconds,
                settings.plan_decision_ttl_seconds,
                settings.plan_max_input_tokens,
                settings.plan_max_output_tokens,
                settings.plan_max_evidence_bytes,
                settings.plan_max_revision_bytes,
                settings.plan_max_request_bytes,
            ),
            BoundedSemaphore(settings.plan_max_concurrency),
            active,
            Lock(),
            routes=routes(state),
        )

        from buildlens.application.investigations import Investigator
        from buildlens.infrastructure.persistence.investigations import Investigations

        self.investigator = Investigator(
            Investigations(state.session_factory),
            self.dispatcher,
            _native_errors(self.inventory.authority),
            (
                lambda: semantic_generator(
                    settings.model_copy(
                        update={
                            "semantic_max_output_tokens": 2000,
                            "semantic_inline_schema": False,
                        }
                    )
                )
            )
            if settings.investigation_generation_enabled
            else None,
            routes=routes(state),
        )

        self.investigator.receipt_read = self.inventory.receipt
        self.investigator.planning = self.planning
        if settings.knowledge_enabled or settings.build_enabled:
            from buildlens.infrastructure.persistence.project_memory import advisor

            self.investigator.advisory = self.planning.advisory = advisor(state.session_factory)


def planning_runtime(state: Any) -> PlanningRuntime:
    with state.planning_runtime_lock:
        if state.planning_runtime_instance is None:
            state.planning_runtime_instance = PlanningRuntime(state)
        return cast(PlanningRuntime, state.planning_runtime_instance)
