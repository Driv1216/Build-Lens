"""Opt-in offline Qwen3-VL embedding export, with no model repository code or downloads."""

from functools import lru_cache
from pathlib import Path
from typing import Any

from buildlens.domain.source import digest


@lru_cache(maxsize=1)
def _model(path: str, identity: str) -> Any:
    from sentence_transformers import SentenceTransformer

    return SentenceTransformer(path, local_files_only=True, trust_remote_code=False, device="cpu")


class Encoder:
    def __init__(self, path: str | None):
        self.path = path
        self.name = "lexical.v1"
        if path and Path(path).is_absolute() and Path(path).is_dir():
            self.name = "qwen3-vl-embedding-2b:" + digest(
                [
                    (p.name, p.stat().st_size, p.stat().st_mtime_ns)
                    for p in sorted(Path(path).iterdir())
                    if p.is_file()
                ]
            )

    def encode(self, value: str | bytes, box: tuple[int, ...] | None = None) -> list[float] | None:
        if not self.path or self.name == "lexical.v1":
            return None
        import math

        try:
            obj: Any = value
            if isinstance(value, bytes):
                from importlib import import_module

                from buildlens.infrastructure.runtime_artifacts import rgb

                width, height, pixels = rgb(value)
                obj = import_module("PIL.Image").frombytes("RGB", (width, height), pixels)
                if box:
                    obj = obj.crop(box)
            vector = [
                float(x)
                for x in _model(self.path, self.name).encode(obj, normalize_embeddings=True)
            ]
            if len(vector) == 2048 and all(map(math.isfinite, vector)):
                return vector
        except (ImportError, OSError, RuntimeError, TypeError, ValueError, AttributeError):
            return None
        return None


class MiniLM:
    """Reuse the existing supervised, pinned offline text baseline for media text."""

    def __init__(self, settings: Any):
        from buildlens.infrastructure.embeddings.supervisor import SupervisedSentenceTransformer

        self.worker = SupervisedSentenceTransformer(
            Path(settings.embeddings_cache_dir).expanduser(),
            revision=settings.embeddings_model_revision,
        )
        self.name = "minilm:" + self.worker.contract.digest

    def encode(self, value: str | bytes, box: tuple[int, ...] | None = None) -> list[float] | None:
        from buildlens.application.embeddings import EmbeddingUnavailableError

        if not isinstance(value, str) or not value.strip():
            return None
        try:
            vector = (
                self.worker.embed_documents([value])[0]
                if box
                else self.worker.embed_query_with_timeout(value, 15)
            )
            return list(vector.values)
        except (EmbeddingUnavailableError, ValueError, OSError):
            return None
