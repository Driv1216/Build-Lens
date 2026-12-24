"""Compare ``stage8.retrieval.v1`` and ``stage8.retrieval.v2`` on the retained R1 corpus, offline.

The retained lab index holds the text, metadata and stored MiniLM vectors of the 2,099 chunks that
the approved R1 judgments refer to. This program loads them into a disposable PostgreSQL database,
runs the production ``RetrievalService`` and its SQL under both policies, and scores the rankings
against the approved judgments. It first has to reproduce the published v1 numbers exactly; a
mismatch stops the program before v2 is scored.

    cd backend
    uv run --no-sync python -m scripts.retrieval_ablation --query-vectors /tmp/r1-queries.json

The PostgreSQL server comes from ``--admin-url`` or ``BUILDLENS_TEST_ADMIN_URL`` (pgvector 0.8.6).
Query vectors are read from ``--query-vectors``; when that file does not exist the pinned local
embedding model writes it, which needs the ``embeddings`` extra and the verified model cache.

Only the authority checks are replaced, because frozen rows have no live processing authority.
Symbol names are derived again from the frozen Python text with ``ast``.
"""

from __future__ import annotations

import argparse
import ast
import hashlib
import json
import os
import random
import statistics
import sys
import time
from collections import defaultdict
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

from alembic.config import Config
from sqlalchemy import Engine, create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from alembic import command
from buildlens.application.embeddings import EmbeddingRuntime
from buildlens.application.retrieval import RetrievalService
from buildlens.domain.embeddings import EmbeddingRun, EmbeddingVector, embedding_key
from buildlens.domain.processing import ProcessingRun
from buildlens.domain.retrieval import RETRIEVAL_V1, RETRIEVAL_V2, RetrievalMode, RetrievalPolicy
from buildlens.domain.source import digest
from buildlens.infrastructure.embeddings.supervisor import (
    SupervisedSentenceTransformer,
    local_contract,
)
from buildlens.infrastructure.persistence.bulk import bulk_insert
from buildlens.infrastructure.persistence.database import create_session_factory_from_engine
from buildlens.infrastructure.persistence.lexical import write_documents
from buildlens.infrastructure.persistence.models import (
    ArtifactProcessingRecord,
    ArtifactRecord,
    ChunkEmbeddingRecord,
    ChunkRecord,
    SymbolRecord,
)
from buildlens.infrastructure.persistence.retrieval import (
    SqlAlchemyRetrievalStore,
    _SqlAlchemyRetrievalSession,
)

ROOT = Path(__file__).resolve().parents[2]
INDEX = (
    ROOT / ".buildlens-eval/lab/indexes"
    "/16fe3d229dcbc8baee1a875600a010858c4653b7fa76be2870db5a6c3a259cab"
    "/langchain_vectorstore.json"
)
DATASET = ROOT / ".buildlens-eval/datasets/buildlens-v4.r1-reviewed.json"
CUTOFFS = (1, 5, 10, 32)
# docs/EVALUATION.md, "Actual real-corpus measurements, 2026-10-02", in percent.
PUBLISHED = {
    "R@1": 11.04,
    "R@5": 20.64,
    "R@10": 39.71,
    "R@32": 64.34,
    "MRR": 45.60,
    "Cov@5": 16.67,
    "Cov@10": 31.25,
    "Cov@32": 44.44,
}
RESAMPLES = 10_000
SEED = 20261224
LATENCY_CHUNKS = 20_000
LATENCY_LIMIT_MS = 500.0


@dataclass(frozen=True, slots=True)
class FrozenChunk:
    key: tuple[str, str]
    text: str
    vector: tuple[float, ...]
    metadata: Mapping[str, Any]
    symbol: str | None

    @property
    def locator(self) -> str:
        return self.key[1]

    @property
    def span(self) -> tuple[int, int]:
        return self.metadata["start_offset"], self.metadata["end_offset"]


@dataclass(frozen=True, slots=True)
class Case:
    id: str
    category: str
    question: str
    relevant: frozenset[tuple[str, str]]
    judged: frozenset[tuple[str, str]]
    targets: Mapping[str, Mapping[str, Any]]
    requirements: tuple[tuple[tuple[str, ...], ...], ...]


@dataclass(slots=True)
class Corpus:
    project: UUID
    snapshot: UUID
    authority: ProcessingRun
    embeddings: EmbeddingRun
    keys: dict[UUID, tuple[str, str]] = field(default_factory=dict)


def load_chunks(path: Path) -> list[FrozenChunk]:
    rows = sorted(
        json.loads(path.read_text()).values(),
        key=lambda row: (row["metadata"]["stable_key"], row["metadata"]["locator"]),
    )
    files: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        files[row["metadata"]["locator"]].append(row)
    declared = {
        locator: _declarations(_source(members))
        for locator, members in files.items()
        if locator.endswith(".py")
    }
    return [
        FrozenChunk(
            (row["metadata"]["stable_key"], row["metadata"]["locator"]),
            row["text"],
            tuple(row["vector"]),
            row["metadata"],
            _innermost(declared.get(row["metadata"]["locator"], ()), row),
        )
        for row in rows
    ]


def _sha256(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def _source(members: Sequence[dict[str, Any]]) -> str:
    """Rebuild one file. Chunks leave out only blank lines, so gaps are filled with newlines."""
    parts: list[str] = []
    position = 0
    for row in sorted(members, key=lambda item: item["metadata"]["start_offset"]):
        parts += ["\n" * (row["metadata"]["start_offset"] - position), row["text"]]
        position = row["metadata"]["end_offset"]
    return "".join(parts)


def _declarations(source: str) -> list[tuple[int, int, str]]:
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return []
    starts = [0]
    for line in source.splitlines(keepends=True):
        starts.append(starts[-1] + len(line))
    found: list[tuple[int, int, str]] = []

    def walk(node: ast.AST, owner: tuple[str, ...]) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
                name = (*owner, child.name)
                first = min([child.lineno, *(item.lineno for item in child.decorator_list)])
                found.append((starts[first - 1], starts[child.end_lineno or first], ".".join(name)))
                walk(child, name)
            else:
                walk(child, owner)

    walk(tree, ())
    return found


def _innermost(declared: Sequence[tuple[int, int, str]], row: dict[str, Any]) -> str | None:
    content = row["text"]
    first = row["metadata"]["start_offset"] + len(content) - len(content.lstrip())
    owners = [item for item in declared if item[0] <= first < item[1]]
    return min(owners, key=lambda item: item[1] - item[0])[2] if owners else None


def load_cases(path: Path) -> list[Case]:
    def selected(judgments: Sequence[dict[str, Any]], relevant: bool) -> frozenset[tuple[str, str]]:
        return frozenset(
            (item["selector"]["stable_key"], item["selector"]["locator"])
            for item in judgments
            if item["relevant"] or not relevant
        )

    return [
        Case(
            value["id"],
            value["category"],
            value["question"],
            selected(value["judgments"], True),
            selected(value["judgments"], False),
            {target["id"]: target for target in value["targets"]},
            tuple(
                tuple(tuple(option) for option in requirement["alternatives"])
                for requirement in value["requirements"]
            ),
        )
        for value in json.loads(path.read_text())["cases"]
        if value["answerable"]
    ]


def coverage(
    case: Case, ranking: Sequence[tuple[str, str]], spans: Mapping[tuple[str, str], tuple[int, int]]
) -> float:
    """Share of requirements with one alternative whose source spans the ranking fully contains."""
    covered: set[str] = set()
    for name, target in case.targets.items():
        position = target["start_offset"]
        for start, end in sorted(spans[key] for key in ranking if key[1] == target["locator"]):
            if start > position:
                break
            position = max(position, end)
        if position >= target["end_offset"]:
            covered.add(name)
    return sum(
        any(set(option) <= covered for option in requirement) for requirement in case.requirements
    ) / len(case.requirements)


def score(
    case: Case, ranking: Sequence[tuple[str, str]], spans: Mapping[tuple[str, str], tuple[int, int]]
) -> dict[str, float]:
    values = {
        f"R@{cutoff}": len(case.relevant & set(ranking[:cutoff])) / len(case.relevant)
        for cutoff in CUTOFFS
    }
    values["MRR"] = next(
        (1 / rank for rank, key in enumerate(ranking[:32], 1) if key in case.relevant), 0.0
    )
    values |= {f"Cov@{cutoff}": coverage(case, ranking[:cutoff], spans) for cutoff in CUTOFFS[1:]}
    values["Unjudged@10"] = sum(key not in case.judged for key in ranking[:10]) / 10
    return values


def means(scores: Sequence[Mapping[str, float]]) -> dict[str, float]:
    return {name: 100 * statistics.fmean(item[name] for item in scores) for name in scores[0]}


def paired_interval(differences: Sequence[float]) -> dict[str, float]:
    """Mean paired difference and its percentile bootstrap 95% interval, in points."""
    generator = random.Random(SEED)
    resampled = sorted(
        statistics.fmean(generator.choices(differences, k=len(differences)))
        for _ in range(RESAMPLES)
    )
    return {
        "mean": 100 * statistics.fmean(differences),
        "low": 100 * resampled[int(0.025 * RESAMPLES)],
        "high": 100 * resampled[int(0.975 * RESAMPLES) - 1],
        "better": sum(value > 1e-9 for value in differences),
        "worse": sum(value < -1e-9 for value in differences),
    }


@contextmanager
def disposable_database(admin_url: str) -> Iterator[Engine]:
    name = "buildlens_ablation_" + uuid4().hex
    admin = create_engine(admin_url, isolation_level="AUTOCOMMIT")
    url = make_url(admin_url).set(database=name)
    with admin.connect() as connection:
        connection.execute(text(f'CREATE DATABASE "{name}" TEMPLATE template0'))
    engine = create_engine(url)
    try:
        from buildlens.core.config import get_settings

        os.environ["BUILDLENS_DATABASE_URL"] = url.render_as_string(hide_password=False)
        get_settings.cache_clear()
        config = Config(str(ROOT / "backend/alembic.ini"))
        config.set_main_option("script_location", str(ROOT / "backend/alembic"))
        command.upgrade(config, "head")
        yield engine
    finally:
        engine.dispose()
        with admin.connect() as connection:
            connection.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
        admin.dispose()


def load_corpus(session: Session, chunks: Sequence[FrozenChunk], copies: int = 1) -> Corpus:
    """Insert the rows that search reads. ``copies`` repeats the corpus under new paths."""
    # Only the searched tables are filled, so owner rows that no search reads are left out.
    session.execute(text("SET LOCAL session_replication_role = replica"))
    now = datetime.now(UTC)
    contract = local_contract()
    project, snapshot = uuid4(), uuid4()
    corpus = Corpus(
        project,
        snapshot,
        ProcessingRun(
            uuid4(),
            snapshot,
            now,
            now,
            "complete",
            None,
            {"processor": "frozen"},
            {"max_chunks": len(chunks) * copies},
            {"chunks": len(chunks) * copies},
            revision=1,
        ),
        cast(EmbeddingRun, None),
    )
    corpus.embeddings = EmbeddingRun(
        uuid4(),
        corpus.project,
        corpus.snapshot,
        corpus.authority.id,
        1,
        corpus.authority.processing_contract,
        contract,
        1,
        now,
        now,
        "complete",
        False,
        False,
        None,
        0,
        digest([]),
        {},
        {},
        (),
        len(chunks) * copies,
    )
    artifacts: dict[str, dict[str, Any]] = {}
    owners: dict[str, dict[str, Any]] = {}
    symbols: dict[tuple[str, str], dict[str, Any]] = {}
    rows: list[dict[str, Any]] = []
    vectors: list[dict[str, Any]] = []
    analysis = uuid4()
    for copy in range(copies):
        for chunk in chunks:
            locator = chunk.locator if copy == 0 else f"copy{copy}/{chunk.locator}"

            def identity(kind: str, name: str = "", path: str = locator) -> UUID:
                return uuid5(NAMESPACE_URL, f"{corpus.snapshot}:{kind}:{path}:{name}")

            artifact, owner, parsed = (
                identity("artifact"),
                identity("processing"),
                identity("analysis"),
            )
            artifacts.setdefault(
                locator,
                {
                    "id": artifact,
                    "project_id": corpus.project,
                    "project_version_id": corpus.snapshot,
                    "kind": "file",
                    "locator": locator,
                    "language": chunk.metadata["language"],
                },
            )
            owners.setdefault(
                locator,
                {
                    "id": owner,
                    "processing_run_id": corpus.authority.id,
                    "project_version_id": corpus.snapshot,
                    "artifact_id": artifact,
                    "locator": locator,
                    "outcome": "processed",
                    "diagnostics": [],
                },
            )
            if chunk.symbol is not None:
                symbols.setdefault(
                    (locator, chunk.symbol),
                    {
                        "id": identity("symbol", chunk.symbol),
                        "stable_identity_id": identity("symbol identity", chunk.symbol),
                        "artifact_identity_id": identity("artifact identity"),
                        "artifact_analysis_id": parsed,
                        "structural_analysis_id": analysis,
                        "ordinal": len(symbols),
                        "kind": "function",
                        "name": chunk.symbol.rsplit(".", 1)[-1],
                        "qualified_name": chunk.symbol,
                        "is_async": False,
                        "start_line": 1,
                        "end_line": 1,
                        "decorators": [],
                        "type_parameters": [],
                    },
                )
            stable_key, content_hash = chunk.key[0], _sha256(chunk.text)
            identifier = identity("chunk", stable_key)
            corpus.keys[identifier] = (stable_key, locator)
            rows.append(
                {
                    "structural_artifact_analysis_id": parsed if chunk.symbol else None,
                    "id": identifier,
                    "artifact_processing_id": owner,
                    "stable_key": stable_key,
                    "ordinal": chunk.metadata["ordinal"],
                    "unit_anchor": chunk.metadata["unit_anchor"],
                    "part_index": chunk.metadata["part_index"],
                    "kind": chunk.metadata["kind"],
                    "content": chunk.text,
                    "content_hash": content_hash,
                    "start_offset": chunk.span[0],
                    "end_offset": chunk.span[1],
                    "start_line": 1,
                    "end_line": 1,
                    "start_column": 0,
                    "end_column": 0,
                    "symbol_id": identity("symbol", chunk.symbol) if chunk.symbol else None,
                    "symbol_identity_id": (
                        identity("symbol identity", chunk.symbol) if chunk.symbol else None
                    ),
                    "heading_path": list(chunk.metadata["heading_path"]) or None,
                    "json_path": chunk.metadata["json_path"],
                }
            )
            vectors.append(
                {
                    "id": identity("vector", stable_key),
                    "embedding_run_id": corpus.embeddings.id,
                    "project_id": corpus.project,
                    "project_version_id": corpus.snapshot,
                    "processing_run_id": corpus.authority.id,
                    "artifact_processing_id": owner,
                    "chunk_id": identifier,
                    "stable_chunk_key": stable_key,
                    "input_hash": content_hash,
                    "logical_embedding_key": embedding_key(
                        contract.digest, stable_key, content_hash
                    ),
                    "contract_digest": contract.digest,
                    "dimensions": contract.dimensions,
                    "embedding": list(chunk.vector),
                    "window_count": 1,
                    "execution_mode": "generated",
                }
            )
    bulk_insert(session, ArtifactRecord, artifacts.values())
    bulk_insert(session, ArtifactProcessingRecord, owners.values())
    bulk_insert(session, SymbolRecord, symbols.values())
    bulk_insert(session, ChunkRecord, rows)
    bulk_insert(session, ChunkEmbeddingRecord, vectors)
    write_documents(session, corpus.authority.id, None)
    return corpus


class _FrozenStore(SqlAlchemyRetrievalStore):
    """The production search SQL without the live-authority checks."""

    @contextmanager
    def session(
        self,
        project_id: UUID,
        snapshot_id: UUID,
        authority: ProcessingRun,
        embedding_run: EmbeddingRun | None,
        timeout_ms: int,
    ) -> Iterator[_SqlAlchemyRetrievalSession]:
        with self._session_factory.begin() as session:
            yield _SqlAlchemyRetrievalSession(
                session, project_id, snapshot_id, authority, embedding_run
            )


class _FrozenAuthority:
    """Stands in for the processing service and the embedding store."""

    def __init__(self, corpus: Corpus) -> None:
        self._corpus = corpus

    def current_authority(self, project_id: UUID, snapshot_id: UUID) -> ProcessingRun:
        return self._corpus.authority

    def active(self, project_id: UUID, snapshot_id: UUID) -> EmbeddingRun:
        return self._corpus.embeddings


class _Queries:
    contract = local_contract()

    def __init__(self, vectors: Mapping[str, Sequence[float]]) -> None:
        self._vectors = vectors

    def embed_query(self, value: str) -> EmbeddingVector:
        return EmbeddingVector(tuple(self._vectors[value]), 1)


def query_vectors(path: Path, questions: Sequence[str]) -> dict[str, list[float]]:
    if not path.exists():
        from buildlens.core.config import get_settings

        settings = get_settings()
        provider = SupervisedSentenceTransformer(
            Path(settings.embeddings_cache_dir).expanduser(),
            revision=settings.embeddings_model_revision,
        )
        try:
            values = {value: list(provider.embed_query(value).values) for value in questions}
        finally:
            provider.close()
        path.write_text(json.dumps(values))
    return cast(dict[str, list[float]], json.loads(path.read_text()))


def rankings(
    service: RetrievalService,
    corpus: Corpus,
    cases: Sequence[Case],
    mode: RetrievalMode,
    policy: RetrievalPolicy,
) -> list[list[tuple[str, str]]]:
    return [
        [
            corpus.keys[hit.chunk.id]
            for hit in service.search(
                corpus.project, corpus.snapshot, mode, case.question, 50, policy=policy
            ).hits
        ]
        for case in cases
    ]


def identifier_regressions(
    service: RetrievalService, corpus: Corpus, chunks: Sequence[FrozenChunk], limit: int = 60
) -> tuple[int, list[str]]:
    """Queries that are exactly a symbol name, qualified name or path, evenly sampled."""
    names = sorted(
        {chunk.symbol for chunk in chunks if chunk.symbol}
        | {chunk.symbol.rsplit(".", 1)[-1] for chunk in chunks if chunk.symbol}
        | {chunk.locator for chunk in chunks}
    )
    sample = names[:: max(1, len(names) // limit)]
    worse = []
    for name in sample:
        counts = [
            sum(
                bool(hit.exact_matches)
                for hit in service.search(
                    corpus.project, corpus.snapshot, "lexical", name, 10, policy=policy
                ).hits
            )
            for policy in (RETRIEVAL_V1, RETRIEVAL_V2)
        ]
        if counts[1] < counts[0]:
            worse.append(name)
    return len(sample), worse


def latency(
    service: RetrievalService, corpus: Corpus, cases: Sequence[Case], mode: RetrievalMode
) -> dict[str, float]:
    """One timed pass of the evaluation questions after one untimed pass."""
    timings = []
    for timed in (False, True):
        for case in cases:
            started = time.perf_counter()
            service.search(
                corpus.project, corpus.snapshot, mode, case.question, 50, policy=RETRIEVAL_V2
            )
            if timed:
                timings.append(1000 * (time.perf_counter() - started))
    cuts = statistics.quantiles(timings, n=20, method="inclusive")
    return {"p50_ms": statistics.median(timings), "p95_ms": cuts[18], "max_ms": max(timings)}


def service_for(
    engine: Engine, corpus: Corpus, vectors: Mapping[str, Sequence[float]]
) -> RetrievalService:
    frozen = cast(Any, _FrozenAuthority(corpus))
    return RetrievalService(
        frozen,
        EmbeddingRuntime(cast(Any, _Queries(vectors))),
        frozen,
        _FrozenStore(create_session_factory_from_engine(engine)),
        search_timeout_seconds=60,
    )


def evaluate(
    engine: Engine,
    chunks: Sequence[FrozenChunk],
    cases: Sequence[Case],
    vectors: Mapping[str, Sequence[float]],
    published: Mapping[str, float] | None = PUBLISHED,
    latency_chunks: int = LATENCY_CHUNKS,
) -> dict[str, Any]:
    with Session(engine) as session, session.begin():
        corpus = load_corpus(session, chunks)
    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
        connection.execute(text("ANALYZE"))
    service = service_for(engine, corpus, vectors)
    spans = {chunk.key: chunk.span for chunk in chunks}
    arms: dict[str, list[dict[str, float]]] = {}

    def run(name: str, mode: RetrievalMode, policy: RetrievalPolicy) -> None:
        arms[name] = [
            score(case, ranking, spans)
            for case, ranking in zip(
                cases, rankings(service, corpus, cases, mode, policy), strict=True
            )
        ]

    run("semantic", "semantic", RETRIEVAL_V1)
    run("v1 hybrid", "hybrid", RETRIEVAL_V1)
    if published is not None:
        for arm in ("semantic", "v1 hybrid"):
            observed = means(arms[arm])
            wrong = {
                name: (round(observed[name], 2), value)
                for name, value in published.items()
                if abs(observed[name] - value) > 0.0051
            }
            if wrong:
                raise SystemExit(f"{arm} does not reproduce the published baseline: {wrong}")
    run("v2 lexical", "lexical", RETRIEVAL_V2)
    run("v2 hybrid", "hybrid", RETRIEVAL_V2)

    paired = {
        name: paired_interval(
            [
                new[name] - old[name]
                for new, old in zip(arms["v2 hybrid"], arms["v1 hybrid"], strict=True)
            ]
        )
        for name in ("R@5", "R@10", "R@32", "MRR", "Cov@5", "Cov@32")
    }
    regressed = [
        case.id
        for case, new, old in zip(cases, arms["v2 hybrid"], arms["v1 hybrid"], strict=True)
        if case.category == "identifier"
        and any(new[name] < old[name] - 1e-9 for name in ("R@5", "Cov@32"))
    ]
    queried, lost = identifier_regressions(service, corpus, chunks)

    copies = -(-latency_chunks // len(chunks))
    with Session(engine) as session, session.begin():
        large = load_corpus(session, chunks, copies)
    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
        connection.execute(text("ANALYZE"))
    large_service = service_for(engine, large, vectors)
    speed: dict[str, Any] = {
        "chunks": len(large.keys),
        **latency(large_service, large, cases, "lexical"),
        "hybrid": latency(large_service, large, cases, "hybrid"),
    }
    rule = {
        "R@5 interval excludes zero": paired["R@5"]["low"] > 0,
        "Cov@32 interval excludes zero": paired["Cov@32"]["low"] > 0,
        "no exact-identifier case regresses": not regressed and not lost,
        "lexical p95 under 500 ms at 20k chunks": len(large.keys) >= LATENCY_CHUNKS
        and speed["p95_ms"] < LATENCY_LIMIT_MS,
    }
    return {
        "chunks": len(chunks),
        "cases": len(cases),
        "means_percent": {name: means(values) for name, values in arms.items()},
        "paired_v2_hybrid_minus_v1_hybrid_points": paired,
        "bootstrap": {"resamples": RESAMPLES, "seed": SEED},
        "identifier_cases_regressed": regressed,
        "exact_name_queries": {"queried": queried, "regressed": lost},
        "latency_v2_lexical": speed,
        "adoption_rule": rule,
        "adopt_v2": all(rule.values()),
        "cases_detail": {
            case.id: {name: values[index] for name, values in arms.items()}
            for index, case in enumerate(cases)
        },
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--index", type=Path, default=INDEX)
    parser.add_argument("--dataset", type=Path, default=DATASET)
    parser.add_argument("--query-vectors", type=Path, required=True)
    parser.add_argument("--admin-url", default=os.getenv("BUILDLENS_TEST_ADMIN_URL"))
    parser.add_argument("--output", type=Path, help="also write the full result as JSON")
    arguments = parser.parse_args()
    if not arguments.admin_url:
        parser.error("--admin-url or BUILDLENS_TEST_ADMIN_URL is required")
    chunks, cases = load_chunks(arguments.index), load_cases(arguments.dataset)
    vectors = query_vectors(arguments.query_vectors, [case.question for case in cases])
    with disposable_database(arguments.admin_url) as engine:
        result = evaluate(engine, chunks, cases, vectors)
    if arguments.output:
        arguments.output.write_text(json.dumps(result, indent=1, sort_keys=True))
    detail = result.pop("cases_detail")
    json.dump(result, sys.stdout, indent=1)
    print(f"\n{len(detail)} cases scored; adopt v2 as default: {result['adopt_v2']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
