"""Local-model workers fail closed on unmeasured memory and are always stopped."""

import multiprocessing
import signal
import time
from multiprocessing.connection import Connection
from pathlib import Path

import pytest

from buildlens.application.context import ContextUnavailableError
from buildlens.application.embeddings import EmbeddingUnavailableError
from buildlens.infrastructure import model_process
from buildlens.infrastructure.embeddings import supervisor as embeddings
from buildlens.infrastructure.embeddings.supervisor import SupervisedSentenceTransformer
from buildlens.infrastructure.reranking import supervisor as reranking
from buildlens.infrastructure.reranking.supervisor import SupervisedCrossEncoder


def _stubborn(ready: Connection) -> None:
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    ready.send(True)
    time.sleep(60)


def test_a_worker_that_ignores_termination_is_killed() -> None:
    context = multiprocessing.get_context("spawn")
    parent, child = context.Pipe()
    process = context.Process(target=_stubborn, args=(child,), daemon=True)
    process.start()
    assert parent.poll(20) and parent.recv()
    model_process.stop_process(process)
    assert not process.is_alive() and process.exitcode == -signal.SIGKILL
    model_process.stop_process(process)
    model_process.stop_process(None)


@pytest.mark.parametrize("kind", ["embeddings", "reranking"])
def test_unmeasurable_memory_stops_the_worker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    module = embeddings if kind == "embeddings" else reranking
    monkeypatch.setattr(module, "resident_bytes", lambda _: None)
    provider = (
        SupervisedSentenceTransformer(tmp_path)
        if kind == "embeddings"
        else SupervisedCrossEncoder(tmp_path)
    )
    context = multiprocessing.get_context("spawn")
    parent, child = context.Pipe()
    ready, signalled = context.Pipe()
    process = context.Process(target=_stubborn, args=(signalled,), daemon=True)
    process.start()
    assert ready.poll(20)
    provider._process, provider._connection = process, parent
    with pytest.raises((EmbeddingUnavailableError, ContextUnavailableError), match="measurement"):
        provider._receive(5)
    assert not process.is_alive() and provider._process is None
    child.close()


def test_embedding_status_requires_the_memory_meter(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        embeddings, "_version", lambda name: "not-installed" if name == "psutil" else "1"
    )
    status = SupervisedSentenceTransformer(tmp_path).status()
    assert status.reason == "EMBEDDING_DEPENDENCIES_MISSING"
