"""Review-local declaration facts for Stage 37. Parsing never executes source.

* ``reviews_python`` uses the standard ``ast`` parser in process (bounded input; no import, no
  evaluation).
* ``reviews_script`` reuses the pinned Tree-sitter grammars of the Stage 13 producers. The
  grammars must reproduce the recorded canary; otherwise the file is reported ``unsupported`` with
  an explicit gap.

Facts belong to one review. They never rewrite the historical symbol catalog. Normalized
syntax keeps identifiers and literals separately so that normalization can never erase a
meaningful constant change. Results are cached by (producer contract, path, exact fingerprint,
mode, side); any producer change invalidates every cached entry.
"""

from __future__ import annotations

import sys
from collections import OrderedDict
from importlib.metadata import PackageNotFoundError, version
from pathlib import PurePosixPath
from threading import Lock
from typing import Literal

from buildlens.domain.reviews import PARSER_VERSION, FileFacts, review_digest
from buildlens.domain.source import ContentRejectedError, decode_source, screen_content
from buildlens.infrastructure.reviews_python import PythonFile
from buildlens.infrastructure.reviews_script import ScriptFile
from buildlens.infrastructure.reviews_syntax import Side, sha

PARSER_CONTRACT = PARSER_VERSION
_LANGUAGES = {
    ".py": "python",
    ".pyi": "python",
    ".ts": "typescript",
    ".tsx": "typescript",
    ".mts": "typescript",
    ".cts": "typescript",
    ".js": "javascript",
    ".jsx": "javascript",
    ".mjs": "javascript",
    ".cjs": "javascript",
}
_MAX_BYTES = 1024 * 1024
_CACHE = 1024


def _version(name: str) -> str:
    try:
        return version(name)
    except PackageNotFoundError:
        return "unavailable"


class ReviewSourceParser:
    """Implements :class:`~buildlens.application.reviews_ports.SourceParser`."""

    def __init__(self) -> None:
        self._lock = Lock()
        self._cache: OrderedDict[tuple[str, ...], FileFacts] = OrderedDict()
        self._grammar: str | None | bool = False
        self._producer = review_digest(
            {
                "contract": PARSER_CONTRACT,
                "python": list(sys.version_info[:2]),
                "grammars": [
                    _version(name)
                    for name in ("tree-sitter", "tree-sitter-typescript", "tree-sitter-javascript")
                ],
            },
            domain="review-producer.v1",
        )

    @property
    def producer(self) -> str:
        return f"{PARSER_CONTRACT}:{self._producer[:24]}"

    def language(self, path: str) -> str | None:
        return _LANGUAGES.get(PurePosixPath(path).suffix.lower())

    def _grammar_gap(self) -> str | None:
        if self._grammar is False:
            try:
                from buildlens.infrastructure.structural import typescript

                self._grammar = typescript.verify_canary()
            except Exception:
                self._grammar = "LANGUAGE_UNAVAILABLE"
        return self._grammar if isinstance(self._grammar, str) else None

    def _failed(
        self,
        side: Side,
        path: str,
        fingerprint: str,
        mode: str | None,
        language: str,
        status: Literal["failed", "unsupported"],
        gap: str,
    ) -> FileFacts:
        lang: Literal["python", "typescript", "javascript"] = (
            "python"
            if language == "python"
            else "typescript"
            if language == "typescript"
            else "javascript"
        )
        return FileFacts(
            side=side,
            path=path,
            fingerprint=fingerprint,
            mode=mode,
            language=lang,
            status=status,
            producer=self.producer,
            gaps=(gap,),
        )

    def parse(self, side: Side, path: str, data: bytes, mode: str | None) -> FileFacts:
        fingerprint = sha(data)
        key = (self.producer, side, path, fingerprint, mode or "")
        with self._lock:
            cached = self._cache.get(key)
            if cached is not None:
                self._cache.move_to_end(key)
                return cached
        facts = self._parse(side, path, data, mode, fingerprint)
        with self._lock:
            self._cache[key] = facts
            while len(self._cache) > _CACHE:
                self._cache.popitem(last=False)
        return facts

    def _parse(
        self, side: Side, path: str, data: bytes, mode: str | None, fingerprint: str
    ) -> FileFacts:
        language = self.language(path)
        if language is None:
            return self._failed(
                side,
                path,
                fingerprint,
                mode,
                "javascript",
                "unsupported",
                "REVIEW_LANGUAGE_UNSUPPORTED",
            )
        if len(data) > _MAX_BYTES:
            return self._failed(
                side, path, fingerprint, mode, language, "unsupported", "REVIEW_SOURCE_TOO_LARGE"
            )
        try:
            text, _ = decode_source(data, python=language == "python")
            screen_content(text)
        except ContentRejectedError as error:
            return self._failed(
                side,
                path,
                fingerprint,
                mode,
                language,
                "failed",
                "REVIEW_SOURCE_" + error.code[:60],
            )
        except (UnicodeError, SyntaxError, LookupError):
            return self._failed(
                side, path, fingerprint, mode, language, "failed", "REVIEW_SOURCE_ENCODING"
            )
        if language == "python":
            try:
                return PythonFile(path, side, data, fingerprint).facts(mode, self.producer)
            except (SyntaxError, ValueError, RecursionError, UnicodeError, MemoryError):
                return self._failed(
                    side, path, fingerprint, mode, language, "failed", "REVIEW_PARSE_FAILED"
                )
        gap = self._grammar_gap()
        if gap is not None:
            return self._failed(
                side, path, fingerprint, mode, language, "unsupported", "REVIEW_GRAMMAR_" + gap[:60]
            )
        try:
            import tree_sitter

            from buildlens.infrastructure.structural import typescript

            grammar, _ = typescript.grammar_for(path)
            tree = tree_sitter.Parser(typescript._language(grammar)).parse(data)
            script = ScriptFile(
                path,
                side,
                data,
                fingerprint,
                "typescript" if language == "typescript" else "javascript",
                tree,
            )
            return script.facts(mode, self.producer)
        except Exception:
            return self._failed(
                side, path, fingerprint, mode, language, "failed", "REVIEW_PARSE_FAILED"
            )
