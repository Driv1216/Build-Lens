import logging
import os
import re
from functools import lru_cache
from ipaddress import ip_address
from typing import Literal, Self

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, DotEnvSettingsSource, SettingsConfigDict

from buildlens.core.env_file import PREFIX, trusted_env_file, unknown_variables
from buildlens.domain.build_budget import STANDARD, BuildBudget
from buildlens.domain.telemetry import Tariff

log = logging.getLogger("buildlens.config")


def _loopback(host: str) -> bool:
    try:
        return host == "localhost" or ip_address(host).is_loopback
    except ValueError:
        return False


class Settings(BaseSettings):
    """Typed process configuration. Constructing it directly reads environment variables only.

    ``get_settings`` adds the trusted environment file. Validation errors never repeat the input,
    which contains credentials.
    """

    model_config = SettingsConfigDict(
        env_prefix=PREFIX,
        extra="ignore",
        allow_inf_nan=False,
        hide_input_in_errors=True,
    )

    database_url: str = Field(...)
    environment: str = "development"
    api_host: str = "127.0.0.1"
    api_port: int = Field(default=8000, ge=1, le=65_535)
    # The main connection pool. Threadpool requests use up to 40 connections at once; the timeouts
    # are ceilings against stuck work, and stores set shorter ones for bounded reads.
    database_pool_size: int = Field(default=10, ge=1, le=200)
    database_pool_overflow: int = Field(default=30, ge=0, le=200)
    database_pool_timeout_seconds: float = Field(default=10, gt=0, le=600)
    database_connect_timeout_seconds: int = Field(default=5, ge=1, le=120)
    database_lock_timeout_seconds: float = Field(default=60, gt=0, le=3600)
    database_statement_timeout_seconds: float = Field(default=900, gt=0, le=86_400)
    database_idle_transaction_timeout_seconds: float = Field(default=900, gt=0, le=86_400)
    # Strict mode: demand the operator bearer or a paired session on every route except health,
    # pairing and the OAuth callback. Off by default; needs ``build_operator_token``.
    api_pairing_required: bool = False
    scan_max_entries: int = Field(default=100_000, ge=1, le=10_000_000)
    scan_max_depth: int = Field(default=64, ge=1, le=1024)
    scan_timeout_seconds: int = Field(default=60, ge=1, le=3600)
    scan_git_timeout_seconds: int = Field(default=10, ge=1, le=600)
    fingerprint_max_file_bytes: int = Field(default=64 * 1024 * 1024, ge=1, le=16 * 1024**3)
    fingerprint_max_total_bytes: int = Field(default=1024 * 1024 * 1024, ge=1, le=1024**4)
    fingerprint_file_timeout_seconds: float = Field(default=10, gt=0, le=3600)
    fingerprint_overall_timeout_seconds: float = Field(default=120, gt=0, le=3600)
    structure_max_source_bytes: int = Field(default=1_048_576, ge=1, le=64 * 1024**2)
    structure_max_total_bytes: int = Field(default=67_108_864, ge=1, le=16 * 1024**3)
    structure_max_artifacts: int = Field(default=5_000, ge=1, le=1_000_000)
    structure_artifact_timeout_seconds: float = Field(default=3, gt=0, le=3600)
    structure_overall_timeout_seconds: float = Field(default=60, gt=0, le=3600)
    processing_max_source_bytes: int = Field(default=1_048_576, ge=1, le=64 * 1024**2)
    processing_max_total_bytes: int = Field(default=67_108_864, ge=1, le=16 * 1024**3)
    processing_max_artifacts: int = Field(default=5_000, ge=1, le=1_000_000)
    processing_max_chunks_per_artifact: int = Field(default=1024, ge=1, le=1_000_000)
    processing_max_chunks: int = Field(default=20000, ge=1, le=10_000_000)
    processing_overall_timeout_seconds: float = Field(default=60, gt=0, le=3600)
    embeddings_model_revision: str = "1110a243fdf4706b3f48f1d95db1a4f5529b4d41"
    embeddings_cache_dir: str = "~/.cache/buildlens/embeddings"
    embeddings_max_chunks: int = Field(default=20_000, ge=1, le=10_000_000)
    embeddings_max_source_bytes: int = Field(default=64 * 1024 * 1024, ge=1, le=16 * 1024**3)
    embeddings_content_page_size: int = Field(default=128, ge=1, le=10_000)
    embeddings_window_batch_size: int = Field(default=16, ge=1, le=1024)
    embeddings_max_windows_per_chunk: int = Field(default=32, ge=1, le=10_000)
    embeddings_max_windows: int = Field(default=100_000, ge=1, le=100_000_000)
    embeddings_max_collection_bytes: int = Field(default=64 * 1024 * 1024, ge=1, le=16 * 1024**3)
    embeddings_worker_max_rss_bytes: int = Field(
        default=2 * 1024 * 1024 * 1024, ge=1, le=256 * 1024**3
    )
    embeddings_model_load_timeout_seconds: float = Field(default=60, gt=0, le=3600)
    embeddings_batch_timeout_seconds: float = Field(default=30, gt=0, le=3600)
    # Total time of one attempt. A stopped attempt keeps its finished vectors; the worker's batch
    # timeout is the progress limit.
    embeddings_preparation_timeout_seconds: float = Field(default=3600, gt=0, le=7 * 86_400)
    embeddings_search_timeout_seconds: float = Field(default=15, gt=0, le=3600)
    # The ranking used when a request names none. docs/EVALUATION.md records why this one.
    retrieval_policy: Literal["stage8.retrieval.v1", "stage8.retrieval.v2"] = "stage8.retrieval.v2"
    reranker_model_revision: str = "233902d25c440f23af6f7d6e94d2946bac0bee0a"
    reranker_cache_dir: str = "~/.cache/buildlens/reranking"
    reranker_batch_size: int = Field(default=8, ge=1, le=1024)
    reranker_worker_max_rss_bytes: int = Field(
        default=2 * 1024 * 1024 * 1024, ge=1, le=256 * 1024**3
    )
    reranker_model_load_timeout_seconds: float = Field(default=60, gt=0, le=3600)
    reranker_inference_timeout_seconds: float = Field(default=45, gt=0, le=3600)
    context_request_timeout_seconds: float = Field(default=120, gt=0, le=3600)
    context_max_source_bytes: int = Field(default=2 * 1024 * 1024, ge=1, le=256 * 1024**2)
    context_max_response_bytes: int = Field(default=4 * 1024 * 1024, ge=1, le=256 * 1024**2)
    context_max_bytes: int = Field(default=32_000, ge=1, le=16 * 1024**2)
    context_max_items: int = Field(default=16, ge=1, le=1000)
    ask_enabled: bool = False
    generation_provider: Literal["gemini", "openai"] = "gemini"
    gemini_api_key: SecretStr | None = None
    openai_api_key: SecretStr | None = None
    # Stage 13 controlled semantic generation: off by default, explicit plans only, no fallback.
    semantic_generation_enabled: bool = False
    semantic_provider: Literal["local", "gemini", "openai"] = "local"
    semantic_model: str | None = None
    semantic_base_url: str | None = None
    # The context window the loopback server really serves. When set, a request that may not fit
    # is refused and a truncated, wrong-model or schema-invalid reply is not accepted.
    semantic_context_tokens: int | None = Field(default=None, ge=512, le=10_000_000)
    # Stage 34 per-task model routing. Off means every call uses the settings above and below.
    model_routing_enabled: bool = False
    semantic_inline_schema: bool = True
    semantic_max_output_tokens: int = Field(default=2048, ge=1, le=1_000_000)
    semantic_request_byte_ceiling: int = Field(default=64_000, ge=1, le=64 * 1024**2)
    semantic_max_outbound_requests: int = Field(default=10, ge=1, le=10_000)
    semantic_max_attempts_per_entity: int = Field(default=2, ge=1, le=100)
    semantic_max_consecutive_provider_failures: int = Field(default=2, ge=1, le=1000)
    semantic_deadline_seconds: float = Field(default=300, gt=0, le=86_400)
    semantic_plan_ttl_seconds: float = Field(default=1800, gt=0, le=7 * 86_400)
    semantic_request_timeout_seconds: float = Field(default=60, gt=0, le=3600)
    semantic_retain_rejected_output: bool = False
    # Stages 17–18: native tools and controlled engineering planning.
    tool_max_concurrency: int = Field(default=4, ge=1, le=256)
    tool_max_result_bytes: int = Field(default=65_536, ge=1, le=16 * 1024**2)
    investigation_generation_enabled: bool = False
    plan_generation_enabled: bool = False
    knowledge_generation_enabled: bool = False
    observability_enabled: bool = False
    trace_max_records_per_project: int = Field(default=10000, ge=100, le=1000000)
    trace_tariffs: dict[str, Tariff] = Field(default_factory=dict)
    langsmith_metadata_projects: set[str] = Field(default_factory=set)
    langsmith_export_enabled: bool = False
    langsmith_api_key: SecretStr | None = None
    langsmith_region: Literal["us", "eu"] = "us"
    langsmith_workspace: str | None = None
    langsmith_project: str | None = None
    evaluation_archive_root: str | None = None
    knowledge_enabled: bool = False
    media_decoder_image: str | None = None
    media_encoder_path: str | None = None
    media_vision_model: str | None = None
    build_enabled: bool = False
    runtime_enabled: bool = False
    runtime_database_url: SecretStr | None = None
    runtime_installation_threads: int = Field(default=128, ge=1, le=1024)
    runtime_project_threads: int = Field(default=32, ge=1, le=128)
    runtime_installation_checkpoint_bytes: int = Field(
        default=4 * 1024**3, ge=32 * 1024**2, le=1024**4
    )
    runtime_project_checkpoint_bytes: int = Field(default=1024**3, ge=32 * 1024**2, le=1024**4)
    runtime_invocation_seconds: int = Field(default=150, ge=10, le=180)
    runtime_terminal_history_days: int = Field(default=7, ge=1, le=90)
    build_generation_enabled: bool = False
    build_max_output_tokens: int = Field(default=2048, ge=256, le=8192)
    build_decision_ttl_seconds: int = Field(default=600, ge=30, le=3600)
    build_context_source_bytes: int = Field(default=1024**2, ge=1024, le=16 * 1024**2)
    build_operation_timeout_seconds: float = Field(default=60, ge=5, le=600)
    build_model_timeout_seconds: float = Field(default=120, ge=5, le=1800)
    build_verification_timeout_seconds: float = Field(default=360, ge=5, le=7200)
    build_operator_token: SecretStr | None = None
    build_workspace_root: str | None = None
    build_runtime_root: str | None = None
    build_budget_ceiling: BuildBudget = STANDARD
    build_workspace_quota_bytes: int = Field(default=2 * 1024**3, ge=64 * 1024**2, le=64 * 1024**3)
    plan_max_invocations: int = Field(default=24, ge=1, le=10_000)
    plan_max_projected_bytes: int = Field(default=524_288, ge=1, le=256 * 1024**2)
    plan_max_source_bytes: int = Field(default=8_388_608, ge=1, le=1024**3)
    plan_max_evidence_bytes: int = Field(default=49_152, ge=1, le=64 * 1024**2)
    plan_max_revision_bytes: int = Field(default=262_144, ge=1, le=64 * 1024**2)
    plan_max_input_tokens: int = Field(default=12_000, ge=1, le=10_000_000)
    plan_max_request_bytes: int = Field(default=65_536, ge=1, le=64 * 1024**2)
    plan_max_output_tokens: int = Field(default=6_000, ge=1, le=1_000_000)
    plan_max_concurrency: int = Field(default=2, ge=1, le=256)
    plan_timeout_seconds: float = Field(default=120, gt=0, le=3600)
    plan_decision_ttl_seconds: float = Field(default=1800, gt=0, le=7 * 86_400)
    # Milestone G (Stages 35-37). Every control is independently disabled by default and none
    # of them enables Build, knowledge, observability or generation controls.
    external_connections_enabled: bool = False
    external_writes_enabled: bool = False
    external_ci_enabled: bool = False
    external_review_publication_enabled: bool = False
    skill_imports_enabled: bool = False
    # Stage 36: the skills workspace (discovery, built-in procedures and native skill runs).
    # Imports additionally require ``skill_imports_enabled``; neither needs external access.
    skills_enabled: bool = False
    skill_artifact_root: str = "~/.buildlens/skills/quarantine"
    # Stage 37: local semantic review and project policy enforcement. Local reviews need no
    # external access; GitHub pull request intake and publication additionally go through the
    # Stage 35 connection, write and review-publication controls.
    reviews_enabled: bool = False
    review_matcher_mode: Literal["exact", "calibrated"] = "exact"
    external_secret_store: Literal["macos_keychain", "test"] = "macos_keychain"
    external_terminal_confirmation_seconds: int = Field(default=600, ge=60, le=3600)
    external_oauth_callback_base: str = "http://127.0.0.1:8000"
    # Stage 39 background jobs. Submitting work also needs a running ``buildlens worker``.
    jobs_enabled: bool = False
    job_lease_seconds: float = Field(default=30, ge=5, le=600)
    job_heartbeat_seconds: float = Field(default=10, ge=0.5, le=200)
    job_poll_seconds: float = Field(default=1, ge=0.05, le=60)
    job_drain_seconds: float = Field(default=30, ge=0, le=600)
    job_structural_capacity: int = Field(default=2, ge=1, le=8)
    job_max_pending_per_project: int = Field(default=200, ge=1, le=10_000)
    # Stage 12 framework laboratory. Lab state defaults to <repo>/.buildlens-eval/lab.
    lab_root: str | None = None
    lab_database_url: SecretStr | None = None
    lab_generation_enabled: bool = False
    lab_allow_root_device_renumbering: bool = False
    lab_build_timeout_seconds: float = Field(default=900, gt=0, le=86_400)
    lab_query_timeout_seconds: float = Field(default=120, gt=0, le=3600)
    lab_worker_max_rss_bytes: int = Field(default=3 * 1024 * 1024 * 1024, ge=1, le=256 * 1024**3)
    lab_max_index_documents: int = Field(default=50_000, ge=1, le=10_000_000)
    lab_max_index_bytes: int = Field(default=256 * 1024 * 1024, ge=1, le=64 * 1024**3)

    @model_validator(mode="after")
    def valid_limits(self) -> Self:
        for name in type(self).model_fields:
            value = getattr(self, name)
            if ("max_" in name or "timeout_" in name) and value <= 0:
                raise ValueError(f"{name} must be positive")
        for prefix, file_field in (
            ("fingerprint", "max_file_bytes"),
            ("structure", "max_source_bytes"),
            ("processing", "max_source_bytes"),
        ):
            if getattr(self, f"{prefix}_{file_field}") > getattr(self, f"{prefix}_max_total_bytes"):
                raise ValueError(f"{prefix} file budget exceeds operation budget")
        if self.processing_max_chunks_per_artifact > self.processing_max_chunks:
            raise ValueError("Per-artifact chunk budget exceeds operation budget")
        if self.embeddings_max_windows_per_chunk > self.embeddings_max_windows:
            raise ValueError("Per-chunk embedding window budget exceeds operation budget")
        if self.embeddings_content_page_size <= 0 or self.embeddings_window_batch_size <= 0:
            raise ValueError("Embedding batch sizes must be positive")
        if len(self.embeddings_model_revision) != 40 or any(
            value not in "0123456789abcdef" for value in self.embeddings_model_revision
        ):
            raise ValueError("Embedding model revision must be a full lowercase commit SHA")
        if len(self.reranker_model_revision) != 40 or any(
            value not in "0123456789abcdef" for value in self.reranker_model_revision
        ):
            raise ValueError("Reranker revision must be a full lowercase commit SHA")
        if self.context_max_bytes > self.context_max_response_bytes:
            raise ValueError("Context payload budget exceeds response budget")
        if (
            self.external_writes_enabled
            or self.external_ci_enabled
            or self.external_review_publication_enabled
        ) and not self.external_connections_enabled:
            raise ValueError("External writes, CI and publication require enabled connections")
        if self.external_ci_enabled and not self.external_writes_enabled:
            raise ValueError("CI dispatch and rerun are external writes")
        if self.skill_imports_enabled and not self.skills_enabled:
            raise ValueError("Skill imports require the skills workspace")
        if self.external_secret_store == "test" and self.environment not in {"test", "testing"}:
            raise ValueError("The synthetic test secret store is only allowed in tests")
        if not _loopback(self.api_host):
            raise ValueError(
                "api_host must be a loopback address: the API is not a network service"
            )
        if not re.fullmatch(
            r"http://(127\.0\.0\.1|localhost):[0-9]{2,5}", self.external_oauth_callback_base
        ):
            raise ValueError("The OAuth callback base must be an explicit loopback origin")
        if self.api_pairing_required and (
            self.build_operator_token is None
            or len(self.build_operator_token.get_secret_value()) < 32
        ):
            raise ValueError("API pairing requires an operator token of at least 32 characters")
        if self.job_heartbeat_seconds * 2 > self.job_lease_seconds:
            raise ValueError("The job lease must cover at least two heartbeats")
        if not self.database_url.startswith("postgresql+psycopg://"):
            raise ValueError("A PostgreSQL psycopg database URL is required")
        if self.runtime_enabled:
            from sqlalchemy.engine import make_url

            if self.runtime_database_url is None:
                raise ValueError("Production runtime requires a dedicated saver role")
            saver = make_url(self.runtime_database_url.get_secret_value())
            native = make_url(self.database_url)
            if (
                not saver.drivername.startswith("postgresql")
                or (saver.host, saver.port, saver.database)
                != (native.host, native.port, native.database)
                or not saver.username
                or saver.username == native.username
            ):
                raise ValueError(
                    "Saver must use the local native database and a separate scoped role"
                )
        if self.lab_database_url is not None:
            from sqlalchemy.engine import make_url

            lab = make_url(self.lab_database_url.get_secret_value())
            production = make_url(self.database_url)
            if not lab.drivername.startswith("postgresql"):
                raise ValueError("The lab database URL must be PostgreSQL")
            same_server = (lab.host, lab.port) == (production.host, production.port)
            if same_server and (
                lab.database == production.database or lab.username == production.username
            ):
                raise ValueError(
                    "The lab database must be separate from production (database and role)"
                )
        return self


@lru_cache
def get_settings() -> Settings:
    """Settings from the process environment and the trusted environment file; the former wins."""
    path = trusted_env_file()
    names = set(os.environ)
    if path is not None:
        names |= {name.upper() for name in DotEnvSettingsSource(Settings, env_file=path).env_vars}
    for message in unknown_variables(names, Settings.model_fields):
        log.warning(message)
    return Settings(_env_file=path)
