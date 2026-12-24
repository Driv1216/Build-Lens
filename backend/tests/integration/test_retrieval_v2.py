"""Lexical v2, bounded search verification and resumable embeddings over PostgreSQL."""

from __future__ import annotations

import re
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from time import monotonic
from typing import Any
from uuid import UUID

import pytest
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import Engine, event, text
from sqlalchemy.exc import DBAPIError

from alembic import command
from buildlens.api.main import create_app
from buildlens.application.embeddings import (
    EmbeddingConflictError,
    EmbeddingRuntime,
    EmbeddingService,
    ModelCacheStatus,
)
from buildlens.application.investigations import Investigator
from buildlens.application.processing import ProcessingService
from buildlens.application.retrieval import RetrievalService
from buildlens.application.tools import Work, active_work
from buildlens.application.work_ledger import Ledger
from buildlens.core.config import Settings
from buildlens.domain.embeddings import EmbeddingContract, EmbeddingVector
from buildlens.domain.investigation import profile
from buildlens.domain.retrieval import RETRIEVAL_V1, RETRIEVAL_V2, RetrievalFilters
from buildlens.infrastructure.persistence import processing as processing_store
from buildlens.infrastructure.persistence.database import create_session_factory_from_engine
from buildlens.infrastructure.persistence.embeddings import SqlAlchemyEmbeddingStore
from buildlens.infrastructure.persistence.processing import SqlAlchemyProcessingStore
from buildlens.infrastructure.persistence.retrieval import SqlAlchemyRetrievalStore
from buildlens.infrastructure.persistence.work_meter import install
from buildlens.infrastructure.structural.supervisor import SupervisedSourceReader

pytestmark = pytest.mark.integration

ROOT = Path(__file__).parents[2]
STALE_CONTRACT = """jsonb_set(CAST(processing_contract AS jsonb), '{processor}', '"older"')"""


class Provider:
    contract = EmbeddingContract(
        "test.provider",
        "1",
        "test/model",
        "a" * 40,
        2,
        "test",
        "cpu",
        "float32",
        "empty",
        "empty",
        "chunk-content.v1",
        "query-text.v1",
        256,
        "windows.v1",
        "weighted.v1",
        "l2.v1",
        "5",
        "4",
        "2",
    )

    def __init__(self) -> None:
        self.embedded: list[str] = []

    def status(self) -> ModelCacheStatus:
        return ModelCacheStatus(True, "/test")

    def embed_documents(self, texts: list[str]) -> list[EmbeddingVector]:
        self.embedded.extend(texts)
        return [EmbeddingVector((0.6, 0.8), 1) for _ in texts]

    def embed_query(self, text: str) -> EmbeddingVector:
        return EmbeddingVector((1.0, 0.0), 1)

    def embed_query_with_timeout(self, text: str, timeout: float) -> EmbeddingVector:
        return self.embed_query(text)

    def close(self) -> None:
        pass


class Repository:
    """One indexed project with the services under test bound to the disposable database."""

    def __init__(self, engine: Engine, root: Path) -> None:
        app = create_app(Settings(database_url=engine.url.render_as_string(hide_password=False)))
        with TestClient(app) as client:
            project = client.post(
                "/api/v1/projects", json={"name": "Retrieval", "root_path": str(root)}
            ).json()["id"]
            snapshot = client.post(f"/api/v1/projects/{project}/snapshots", json={}).json()["id"]
            scope = f"/api/v1/projects/{project}/snapshots/{snapshot}"
            assert client.post(scope + "/structure", json={}).status_code == 200
            assert client.post(scope + "/processing", json={}).status_code == 200
        self.ids = UUID(project), UUID(snapshot)
        self.engine = engine
        factory = create_session_factory_from_engine(engine)
        self.provider = Provider()
        self.processing = ProcessingService(
            SqlAlchemyProcessingStore(factory), reader=SupervisedSourceReader()
        )
        runtime = EmbeddingRuntime(self.provider)
        vectors = SqlAlchemyEmbeddingStore(factory)
        self.embeddings = EmbeddingService(self.processing, runtime, vectors)
        self.retrieval = RetrievalService(
            self.processing, runtime, vectors, SqlAlchemyRetrievalStore(factory)
        )

    def ranking(
        self, query: str, policy: Any = RETRIEVAL_V2, mode: Any = "lexical", **filters: Any
    ) -> list[tuple[str | None, str]]:
        result = self.retrieval.search(
            *self.ids, mode, query, 50, RetrievalFilters(**filters), policy=policy
        )
        assert result.policy == policy
        return [(hit.chunk.locator, hit.chunk.stable_key) for hit in result.hits]

    def scalar(self, statement: str) -> Any:
        with self.engine.connect() as connection:
            return connection.scalar(text(statement), {"snapshot": self.ids[1]})

    def execute(self, statement: str) -> None:
        with self.engine.begin() as connection:
            connection.execute(text(statement), {"snapshot": self.ids[1]})


@pytest.fixture
def repository(pg_engine: Engine, tmp_path: Path) -> Repository:
    (tmp_path / "customers.py").write_text(
        "class CustomerStore:\n"
        "    def getUser(self, key):\n"
        "        return self.records[key]\n\n"
        "    def removeUser(self, key):\n"
        "        del self.records[key]\n"
    )
    (tmp_path / "billing.py").write_text(
        "def charge(invoice):\n    # getUser is called before an invoice is charged\n"
        "    return invoice.total\n"
    )
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "guide.md").write_text(
        "# Lookups\n\nA customer record is found by its key.\n\n# Payments\n\nCharging invoices.\n"
    )
    return Repository(pg_engine, tmp_path)


def test_v2_answers_a_question_that_v1_cannot(repository: Repository) -> None:
    question = "How are the customer records looked up by key?"
    assert repository.ranking(question, RETRIEVAL_V1) == []
    found = repository.ranking(question)
    assert {locator for locator, _ in found} >= {"customers.py", "docs/guide.md"}
    assert repository.ranking(question) == found


def test_v2_matches_every_spelling_of_an_identifier(repository: Repository) -> None:
    spellings = [repository.ranking(value) for value in ("get_user", "get user", "GetUser")]
    assert spellings[0] and spellings[0] == spellings[1] == spellings[2]
    assert {locator for locator, _ in spellings[0]} >= {"customers.py", "billing.py"}


def test_v2_ranks_exact_symbols_and_paths_before_scored_text(repository: Repository) -> None:
    result = repository.retrieval.search(*repository.ids, "lexical", "getUser", policy=RETRIEVAL_V2)
    exact = [bool(hit.exact_matches) for hit in result.hits]
    assert exact[0] and False in exact
    assert exact == sorted(exact, reverse=True)
    lexical = result.hits[0].lexical
    assert lexical is not None and set(lexical.field_scores) == {"header", "content"}
    assert lexical.score == pytest.approx(sum(lexical.field_scores.values()))
    by_path = repository.ranking("docs/guide.md")
    assert by_path[0][0] == "docs/guide.md"


def test_v2_handles_filters_and_queries_without_words(repository: Repository) -> None:
    assert repository.ranking("___") == []
    assert repository.ranking("what is the") == []
    assert {item[0] for item in repository.ranking("customer key", locator_prefix="docs/")} == {
        "docs/guide.md"
    }
    assert {item[0] for item in repository.ranking("customer key", language="Python")} <= {
        "customers.py",
        "billing.py",
    }


def test_documents_follow_the_active_run_and_absent_documents_are_reported(
    repository: Repository,
) -> None:
    unindexed = """SELECT count(*) FROM chunks c
        JOIN artifact_processings a ON a.id = c.artifact_processing_id
        JOIN project_versions v ON v.active_processing_run_id = a.processing_run_id
        LEFT JOIN chunk_lexical_documents d ON d.chunk_id = c.id
        WHERE v.id = :snapshot AND d.chunk_id IS NULL"""
    runs = "SELECT count(DISTINCT processing_run_id) FROM chunk_lexical_documents"
    before = repository.ranking("customer key")
    repository.execute(f"UPDATE processing_runs SET processing_contract = {STALE_CONTRACT}")
    repository.processing.process(*repository.ids)
    assert repository.scalar("SELECT count(*) FROM processing_runs") == 2
    assert repository.scalar(unindexed) == 0
    assert repository.scalar(runs) == 1
    assert repository.ranking("customer key") == before

    repository.execute("DELETE FROM chunk_lexical_documents")
    with pytest.raises(EmbeddingConflictError, match="process the snapshot again"):
        repository.ranking("customer key")
    assert repository.ranking("customer key", RETRIEVAL_V1)


def test_processing_routes_every_language_and_names_what_it_skips(
    pg_engine: Engine, tmp_path: Path
) -> None:
    files = {
        "main.go": "package main\n\nfunc Serve() int {\n\treturn 1\n}\n",
        "stubs.pyi": "def typed(value: int) -> str: ...\n",
        "client.mjs": "export function fetchItems() {\n  return 1;\n}\n",
        "notes.rst": "Plain notes.\n",
        "package-lock.json": '{"lockfileVersion": 3}\n',
    }
    for name, content in files.items():
        (tmp_path / name).write_text(content)
    repository = Repository(pg_engine, tmp_path)
    assert repository.ranking("Serve", mode="exact")[0][0] == "main.go"
    assert repository.ranking("typed", mode="exact")[0][0] == "stubs.pyi"
    assert repository.ranking("fetchItems", mode="exact")[0][0] == "client.mjs"
    assert repository.ranking("plain notes")[0][0] == "notes.rst"
    skipped = """SELECT diagnostics -> 0 ->> 'code' FROM artifact_processings
        WHERE locator = 'package-lock.json'"""
    assert repository.scalar(skipped) == "LOCKFILE"


def test_vectors_survive_a_processing_contract_change(repository: Repository) -> None:
    first = repository.embeddings.prepare(*repository.ids)
    assert len(repository.provider.embedded) == first.coverage["generated_chunks"]
    repository.provider.embedded.clear()
    for table in ("processing_runs", "embedding_runs"):
        repository.execute(f"UPDATE {table} SET processing_contract = {STALE_CONTRACT}")
    repository.processing.process(*repository.ids)
    second = repository.embeddings.prepare(*repository.ids)
    assert repository.provider.embedded == []
    assert second.id != first.id
    assert second.coverage["cached_chunks"] == second.chunk_count == first.chunk_count
    assert repository.ranking("customer", mode="hybrid")

    # Rows labelled ``cached`` have no meaning under the earlier schema, so it refuses them.
    config = _config()
    with pytest.raises(DBAPIError, match="Refusing to discard retained evidence"):
        command.downgrade(config, "0048_lexical_documents")


def test_migrations_rebuild_documents_and_vectors_of_active_runs(repository: Repository) -> None:
    repository.embeddings.prepare(*repository.ids)
    documents = """SELECT string_agg(concat(chunk_id, contract, document_length, document), '|'
        ORDER BY chunk_id) FROM chunk_lexical_documents"""
    vectors = """SELECT string_agg(concat(input_hash, contract_digest, window_count, embedding), '|'
        ORDER BY input_hash) FROM embedding_vector_cache"""
    before = repository.scalar(documents), repository.scalar(vectors)
    assert all(before)
    config = _config()
    command.downgrade(config, "0047_model_routing")
    assert repository.scalar("SELECT to_regclass('chunk_lexical_documents')") is None
    command.upgrade(config, "head")
    assert (repository.scalar(documents), repository.scalar(vectors)) == before


def _config() -> Config:
    config = Config(str(ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(ROOT / "alembic"))
    return config


@contextmanager
def _investigation_slice() -> Iterator[Ledger]:
    root = Ledger(profile("local").work_limits())
    expires = monotonic() + 60
    ledger = root.child(Investigator.allowances(root, expires))
    token = active_work.set(Work(expires, ledger=ledger))
    try:
        yield ledger
    finally:
        active_work.reset(token)


def test_search_over_thousands_of_symbols_fits_one_investigation_slice(
    pg_engine: Engine, tmp_path: Path
) -> None:
    for module in range(20):
        (tmp_path / f"module_{module}.py").write_text(
            "\n\n".join(
                f"def handler_{module}_{index}(value):\n    return value + {index}"
                for index in range(150)
            )
        )
    changes: list[str] = []

    @event.listens_for(pg_engine, "before_cursor_execute")
    def record(*arguments: Any) -> None:
        changes.append(arguments[2])

    repository = Repository(pg_engine, tmp_path)
    repository.execute(f"UPDATE processing_runs SET processing_contract = {STALE_CONTRACT}")
    repository.processing.process(*repository.ids)
    repository.embeddings.prepare(*repository.ids)
    assert repository.scalar("SELECT count(*) FROM symbols") >= 3000

    install(pg_engine)
    query = "handler_7_42"
    # The first search of a process has to compare every symbol once; that must not fail either.
    processing_store._memos.clear()
    for mode, bound in (("exact", 100), ("lexical", 400), ("semantic", 400), ("hybrid", 600)):
        for policy in (RETRIEVAL_V1, RETRIEVAL_V2):
            with _investigation_slice() as ledger:
                hits = repository.ranking(query, policy, mode)
            assert hits, (mode, policy)
            assert ledger.snapshot()["rows"] < bound, (mode, policy)

    # The memo is only sound while evidence rows are written once. Nothing in a scan, analysis,
    # processing, preparation or search may change or delete them.
    evidence = "symbols|artifact_analyses|artifact_extractions|artifact_processings|chunks"
    rewritten = re.compile(rf"\s*(UPDATE|DELETE\s+FROM)\s+({evidence})\b", re.IGNORECASE)
    assert [value for value in changes if rewritten.match(value)] == []

    _assert_live_state_is_checked(repository, query)


def _assert_live_state_is_checked(repository: Repository, query: str) -> None:
    """Every call re-reads flags and pointers; the memo covers only immutable evidence."""
    active = "(SELECT active_processing_run_id FROM project_versions WHERE id = :snapshot)"
    assert repository.ranking(query, mode="exact")
    repository.execute(f"UPDATE processing_runs SET quarantined = true WHERE id = {active}")
    with pytest.raises(EmbeddingConflictError):
        repository.ranking(query, mode="exact")
    repository.execute(f"UPDATE processing_runs SET quarantined = false WHERE id = {active}")
    assert repository.ranking(query, mode="exact")
    repository.execute("UPDATE project_versions SET active_analysis_id = NULL WHERE id = :snapshot")
    with pytest.raises(EmbeddingConflictError):
        repository.ranking(query, mode="exact")
