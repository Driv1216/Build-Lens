"""Stage 8 lexical, exact, semantic, and hybrid retrieval contracts."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal, TypeAlias
from uuid import UUID

from buildlens.domain.embeddings import ChunkEmbedding, EmbeddingRun
from buildlens.domain.processing import Chunk, ProcessingRun

RetrievalMode: TypeAlias = Literal["exact", "lexical", "semantic", "hybrid"]
ScoreKind: TypeAlias = Literal["exact", "lexical", "cosine", "rrf"]
ComponentState: TypeAlias = Literal["not_requested", "completed"]
ExactField: TypeAlias = Literal["symbol_name", "symbol_qualified_name", "locator"]
# v1 reports content, symbol, path and metadata; v2 reports header and content.
LexicalField: TypeAlias = Literal["content", "symbol", "path", "metadata", "header"]
RetrievalPolicy: TypeAlias = Literal["stage8.retrieval.v1", "stage8.retrieval.v2"]

RETRIEVAL_V1: RetrievalPolicy = "stage8.retrieval.v1"
RETRIEVAL_V2: RetrievalPolicy = "stage8.retrieval.v2"
RETRIEVAL_POLICIES = (RETRIEVAL_V1, RETRIEVAL_V2)
CANDIDATE_DEPTH = 100
RRF_CONSTANT = 60


@dataclass(frozen=True, slots=True)
class LexicalParameters:
    """BM25F constants, frozen before evaluation. A change needs a new retrieval policy."""

    document_contract: str
    k1: float
    b: float
    header_weight: float


LEXICAL_V2 = LexicalParameters("lexical-document.v2", 0.9, 0.4, 3.0)


def policy_record(policy: RetrievalPolicy) -> dict[str, object]:
    """What a run manifest needs to name the ranking exactly."""
    record: dict[str, object] = {
        "version": policy,
        "rrf_constant": RRF_CONSTANT,
        "candidate_depth": CANDIDATE_DEPTH,
    }
    if policy == RETRIEVAL_V2:
        record["lexical"] = {
            "documents": LEXICAL_V2.document_contract,
            "k1": LEXICAL_V2.k1,
            "b": LEXICAL_V2.b,
            "header_weight": LEXICAL_V2.header_weight,
        }
    return record


@dataclass(frozen=True, slots=True)
class RetrievalFilters:
    locator_prefix: str | None = None
    language: str | None = None
    kind: str | None = None


@dataclass(frozen=True, slots=True)
class ExactMatch:
    field: ExactField
    value: str


@dataclass(frozen=True, slots=True)
class ExactCandidate:
    chunk_id: UUID
    stable_key: str
    matches: tuple[ExactMatch, ...]


@dataclass(frozen=True, slots=True)
class LexicalCandidate:
    chunk_id: UUID
    stable_key: str
    score: float
    field_scores: dict[LexicalField, float]
    exact_matches: tuple[ExactMatch, ...]


@dataclass(frozen=True, slots=True)
class SemanticCandidate:
    chunk_id: UUID
    stable_key: str
    score: float
    embedding: ChunkEmbedding


@dataclass(frozen=True, slots=True)
class CandidatePage:
    items: tuple[ExactCandidate | LexicalCandidate | SemanticCandidate, ...]
    truncated: bool

    @property
    def count(self) -> int:
        return len(self.items)


@dataclass(frozen=True, slots=True)
class ComponentStatus:
    state: ComponentState
    candidate_count: int = 0
    truncated: bool = False


@dataclass(frozen=True, slots=True)
class RankedComponent:
    rank: int
    score: float | None
    field_scores: dict[LexicalField, float] = field(default_factory=dict)
    embedding: ChunkEmbedding | None = None


@dataclass(frozen=True, slots=True)
class RetrievalHit:
    rank: int
    score_kind: ScoreKind
    score: float | None
    chunk: Chunk
    exact_matches: tuple[ExactMatch, ...] = ()
    exact_rank: int | None = None
    lexical: RankedComponent | None = None
    semantic: RankedComponent | None = None
    lexical_rrf_contribution: float = 0.0
    semantic_rrf_contribution: float = 0.0


@dataclass(frozen=True, slots=True)
class RetrievalResult:
    requested_mode: RetrievalMode
    executed_mode: RetrievalMode
    project_id: UUID
    snapshot_id: UUID
    processing_run: ProcessingRun
    embedding_run: EmbeddingRun | None
    exact: ComponentStatus
    lexical: ComponentStatus
    semantic: ComponentStatus
    returned_count: int
    hits: tuple[RetrievalHit, ...]
    final_candidate_cap_truncated: bool = False
    policy: RetrievalPolicy = RETRIEVAL_V1
