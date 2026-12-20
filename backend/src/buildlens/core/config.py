import re
from functools import lru_cache
from typing import Literal, Self

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from buildlens.domain.build_budget import STANDARD, BuildBudget
from buildlens.domain.telemetry import Tariff


class Settings(BaseSettings):
    """Typed process configuration loaded from environment variables and `.env`."""

    model_config = SettingsConfigDict(
        env_file=(".env", "../.env"),
        env_prefix="BUILDLENS_",
        extra="ignore",
    )

    database_url: str = Field(...)
    environment: str = "development"
    api_host: str = "127.0.0.1"
    api_port: int = 8000
    scan_max_entries: int = 100_000
    scan_max_depth: int = 64
    scan_timeout_seconds: int = 60
    scan_git_timeout_seconds: int = 10
    fingerprint_max_file_bytes: int = 64 * 1024 * 1024
    fingerprint_max_total_bytes: int = 1024 * 1024 * 1024
    fingerprint_file_timeout_seconds: float = 10
    fingerprint_overall_timeout_seconds: float = 120
    structure_max_source_bytes: int = 1_048_576
    structure_max_total_bytes: int = 67_108_864
    structure_max_artifacts: int = 5_000
    structure_artifact_timeout_seconds: float = 3
    structure_overall_timeout_seconds: float = 60
    processing_max_source_bytes: int = 1_048_576
    processing_max_total_bytes: int = 67_108_864
    processing_max_artifacts: int = 5_000
    processing_max_chunks_per_artifact: int = 1024
    processing_max_chunks: int = 20000
    processing_overall_timeout_seconds: float = 60
    embeddings_model_revision: str = "1110a243fdf4706b3f48f1d95db1a4f5529b4d41"
    embeddings_cache_dir: str = "~/.cache/buildlens/embeddings"
    embeddings_max_chunks: int = 20_000
    embeddings_max_source_bytes: int = 64 * 1024 * 1024
    embeddings_content_page_size: int = 128
    embeddings_window_batch_size: int = 16
    embeddings_max_windows_per_chunk: int = 32
    embeddings_max_windows: int = 100_000
    embeddings_max_collection_bytes: int = 64 * 1024 * 1024
    embeddings_worker_max_rss_bytes: int = 2 * 1024 * 1024 * 1024
    embeddings_model_load_timeout_seconds: float = 60
    embeddings_batch_timeout_seconds: float = 30
    embeddings_preparation_timeout_seconds: float = 300
    embeddings_search_timeout_seconds: float = 15
    reranker_model_revision: str = "233902d25c440f23af6f7d6e94d2946bac0bee0a"
    reranker_cache_dir: str = "~/.cache/buildlens/reranking"
    reranker_batch_size: int = 8
    reranker_worker_max_rss_bytes: int = 2 * 1024 * 1024 * 1024
    reranker_model_load_timeout_seconds: float = 60
    reranker_inference_timeout_seconds: float = 45
    context_request_timeout_seconds: float = 120
    context_max_source_bytes: int = 2 * 1024 * 1024
    context_max_response_bytes: int = 4 * 1024 * 1024
    context_max_bytes: int = 32_000
    context_max_items: int = 16
    ask_enabled: bool = False
    generation_provider: Literal["gemini", "openai"] = "gemini"
    gemini_api_key: SecretStr | None = None
    openai_api_key: SecretStr | None = None
    # Stage 13 controlled semantic generation: off by default, explicit plans only, no fallback.
    semantic_generation_enabled: bool = False
    semantic_provider: Literal["local", "gemini", "openai"] = "local"
    semantic_model: str | None = None
    semantic_base_url: str | None = None
    semantic_inline_schema: bool = True
    semantic_max_output_tokens: int = 2048
    semantic_request_byte_ceiling: int = 64_000
    semantic_max_outbound_requests: int = 10
    semantic_max_attempts_per_entity: int = 2
    semantic_max_consecutive_provider_failures: int = 2
    semantic_deadline_seconds: float = 300
    semantic_plan_ttl_seconds: float = 1800
    semantic_request_timeout_seconds: float = 60
    semantic_retain_rejected_output: bool = False
    # Stages 17–18: native tools and controlled engineering planning.
    tool_max_concurrency: int = 4
    tool_max_result_bytes: int = 65_536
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
    runtime_installation_checkpoint_bytes: int = Field(default=4 * 1024**3, ge=32 * 1024**2)
    runtime_project_checkpoint_bytes: int = Field(default=1024**3, ge=32 * 1024**2)
    runtime_invocation_seconds: int = Field(default=150, ge=10, le=180)
    runtime_terminal_history_days: int = Field(default=7, ge=1, le=90)
    build_generation_enabled: bool = False
    build_max_output_tokens: int = Field(default=2048, ge=256, le=8192)
    build_decision_ttl_seconds: int = Field(default=600, ge=30, le=3600)
    build_context_source_bytes: int = Field(default=1024**2, ge=1024, le=16 * 1024**2)
    build_operation_timeout_seconds: float = Field(default=60, ge=5, le=600)
    build_model_timeout_seconds: float = Field(default=120, ge=5, le=1800)
    build_operator_token: SecretStr | None = None
    build_workspace_root: str | None = None
    build_runtime_root: str | None = None
    build_budget_ceiling: BuildBudget = STANDARD
    build_workspace_quota_bytes: int = Field(default=2 * 1024**3, ge=64 * 1024**2, le=64 * 1024**3)
    plan_max_invocations: int = 24
    plan_max_projected_bytes: int = 524_288
    plan_max_source_bytes: int = 8_388_608
    plan_max_evidence_bytes: int = 49_152
    plan_max_revision_bytes: int = 262_144
    plan_max_input_tokens: int = 12_000
    plan_max_request_bytes: int = 65_536
    plan_max_output_tokens: int = 6_000
    plan_max_concurrency: int = 2
    plan_timeout_seconds: float = 120
    plan_decision_ttl_seconds: float = Field(default=1800, gt=0)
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
    review_matcher_mode: Literal["exact", "calibrated"] = "calibrated"
    external_secret_store: Literal["macos_keychain", "test"] = "macos_keychain"
    external_terminal_confirmation_seconds: int = Field(default=600, ge=60, le=3600)
    external_oauth_callback_base: str = "http://127.0.0.1:8000"
    # Stage 12 framework laboratory. Lab state defaults to <repo>/.buildlens-eval/lab.
    lab_root: str | None = None
    lab_database_url: SecretStr | None = None
    lab_generation_enabled: bool = False
    lab_allow_root_device_renumbering: bool = False
    lab_build_timeout_seconds: float = 900
    lab_query_timeout_seconds: float = 120
    lab_worker_max_rss_bytes: int = 3 * 1024 * 1024 * 1024
    lab_max_index_documents: int = 50_000
    lab_max_index_bytes: int = 256 * 1024 * 1024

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
        if not re.fullmatch(
            r"http://(127\.0\.0\.1|localhost):[0-9]{2,5}", self.external_oauth_callback_base
        ):
            raise ValueError("The OAuth callback base must be an explicit loopback origin")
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
    return Settings()
