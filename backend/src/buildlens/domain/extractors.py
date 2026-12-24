"""Stage 13 additive extractor contracts and per-language producer authority.

The frozen Python declaration producer keeps its run-level ``structural_contract()``.
Every additive pass (Python facts, TS/JS declarations) carries its own contract per artifact,
so a change to one never alters the currency of another (invariants M3/M4).
"""

from __future__ import annotations

import sys
from dataclasses import dataclass
from importlib.metadata import PackageNotFoundError, version
from typing import Literal

from buildlens.domain.source import READER_VERSION, SCREENING_VERSION, digest

PYTHON_FACTS = "python-facts.v1"
TYPESCRIPT_DECLARATIONS = "typescript-declarations.v1"
JAVASCRIPT_DECLARATIONS = "javascript-declarations.v1"
TS_IDENTITY_SCHEME = "ts-declaration-slot.v1"
SYNTAX_IDENTITY_SCHEME = "syntax-declaration-slot.v1"
SYNTAX_DECLARATION_RULES = "syntax-declarations.v1"
PYTHON_IDENTITY_SCHEME = "python-declaration-slot.v1"
# Stage 14 additive literal passes: sanitised syntactic evidence for architecture views only.
# They are never part of the catalog contract or of processing dependency fingerprints.
PYTHON_LITERALS = "python-architecture-literals.v1"
TS_LITERALS = "ts-architecture-literals.v1"
LITERAL_EXTRACTORS = frozenset({PYTHON_LITERALS, TS_LITERALS})

LITERAL_ROWS_CONTRACT = "architecture-literal-rows.v2"
LITERAL_SANITISATION_CONTRACT = "url-origin-path-only.v1"
# Syntactic binding scope of TS/JS callee roots; part of the TS pass contract, so rows made
# before it existed are no longer current and a run that used them becomes stale.
TS_CALLEE_SCOPE_CONTRACT = "ts-callee-scope.v1"

# Digest of the declarations extracted from the built-in canary fixture by the pinned
# grammars. The worker handshake recomputes it; any difference fails the language closed.
TREE_SITTER_CANARY_DIGEST = "c822abe7341dbd7d2d87aac52f0450bde5758e45ef323b585cf5d2d3df397111"


@dataclass(frozen=True, slots=True)
class LanguageSupport:
    """Which passes produce a language's evidence. ``None`` declarations = frozen Python.

    ``tier`` bounds what may be claimed. A ``syntax_only`` language has declaration names, nesting
    and spans read from its grammar, and nothing else: no imports, references or resolution.
    """

    language: str
    declaration_extractor: str | None
    additional_extractors: tuple[str, ...]
    tier: Literal["resolved", "syntax_only"] = "resolved"


@dataclass(frozen=True, slots=True)
class SyntaxLanguage:
    """A syntax-only language: its pass, its grammar packages and its recorded canary digest."""

    slug: str
    packages: tuple[str, ...]
    canary: str

    @property
    def extractor(self) -> str:
        return f"syntax-{self.slug}.v1"


SYNTAX_LANGUAGES: dict[str, SyntaxLanguage] = {
    "Go": SyntaxLanguage(
        "go",
        ("tree-sitter-go",),
        "7595f0b35f2b168773b2f9760b1d410e94c6597bff96a80e2f86024c7d3390f7",
    ),
    "Rust": SyntaxLanguage(
        "rust",
        ("tree-sitter-rust",),
        "6072c7a447a2f6f5b1d356a603d7359f066f36c547ffb0e88d1e3e1cd3c38ad0",
    ),
    "Java": SyntaxLanguage(
        "java",
        ("tree-sitter-java",),
        "3364f6f83d3606b6a822c79a24a34bf74fe62d34f69e9498890be680e5354bed",
    ),
    # A ``.h`` file may hold either language, so the C pass depends on both grammars.
    "C": SyntaxLanguage(
        "c",
        ("tree-sitter-c", "tree-sitter-cpp"),
        "46defc21d70509073551ee39ec5689deec139d7a72f95356821e2d4edab68813",
    ),
    "C++": SyntaxLanguage(
        "cpp",
        ("tree-sitter-cpp",),
        "ac4b08fa4c7eae78f9505c46948599ba7689c7e0baf6018fe2952c8e2e90c954",
    ),
    "C#": SyntaxLanguage(
        "csharp",
        ("tree-sitter-c-sharp",),
        "7bd0fa9c5a6016a2128184931585750b2257a467a597d33aeff96d95fbdd43d2",
    ),
    "Ruby": SyntaxLanguage(
        "ruby",
        ("tree-sitter-ruby",),
        "e4e24fdadab3ad6491ee90658478692d439d477b7679efd4e0670bc16d0e4672",
    ),
    "PHP": SyntaxLanguage(
        "php",
        ("tree-sitter-php",),
        "7bab03471ad49365cb3271e6994bcf66753998f9d9a64b392e59c225c8bc07de",
    ),
    "SQL": SyntaxLanguage(
        "sql",
        ("tree-sitter-sql",),
        "8ca0e8b94e692e73b5be3b6e2b2c8d93348494193f442481ecce7ab662ca991c",
    ),
    "Shell": SyntaxLanguage(
        "shell",
        ("tree-sitter-bash",),
        "fcf3c0558114af0133130273b6d9740a72cf32a0df619f8653b3e9193aa10f73",
    ),
}
_SYNTAX_BY_EXTRACTOR = {item.extractor: item for item in SYNTAX_LANGUAGES.values()}


LANGUAGES: dict[str, LanguageSupport] = {
    "Python": LanguageSupport("Python", None, (PYTHON_FACTS, PYTHON_LITERALS)),
    "TypeScript": LanguageSupport("TypeScript", TYPESCRIPT_DECLARATIONS, (TS_LITERALS,)),
    "JavaScript": LanguageSupport("JavaScript", JAVASCRIPT_DECLARATIONS, (TS_LITERALS,)),
    **{
        name: LanguageSupport(name, item.extractor, (), "syntax_only")
        for name, item in SYNTAX_LANGUAGES.items()
    },
}

# Languages read by a grammar alone: names, nesting and spans, with nothing resolved.
SYNTAX_ONLY_LANGUAGES = frozenset(SYNTAX_LANGUAGES)
# Programming languages the inventory recognises but no extractor can read. Their files are counted
# in structural coverage (``unsupported_by_language``) and searchable as plain text only.
UNSUPPORTED_SOURCE_LANGUAGES = frozenset(
    {
        "Clojure",
        "Dart",
        "Elixir",
        "Erlang",
        "Groovy",
        "Haskell",
        "Julia",
        "Kotlin",
        "Lua",
        "Perl",
        "PowerShell",
        "R",
        "Scala",
        "Svelte",
        "Swift",
        "Vue",
    }
)


def _package(name: str) -> str | None:
    try:
        return version(name)
    except PackageNotFoundError:
        return None


def extractor_contract(extractor: str) -> dict[str, str] | None:
    """The current contract for an extractor, or ``None`` when its runtime is not installed."""
    shared = {
        "extractor": extractor,
        "reader": READER_VERSION,
        "screening": SCREENING_VERSION,
        "fingerprint": "sha256:artifact-bytes.v1",
    }
    if extractor == PYTHON_FACTS:
        return {
            **shared,
            "runtime_version": sys.version.split()[0],
            "decoding": "python-tokenize.v2",
            "parser": "python-ast+tokenize",
            "limits": "references-256-per-symbol-4096-per-artifact.v1",
            "references": "all-declaration-expressions.v2",
        }
    if extractor == PYTHON_LITERALS:
        return {
            **shared,
            "runtime_version": sys.version.split()[0],
            "decoding": "python-tokenize.v2",
            "parser": "python-ast",
            "rows": LITERAL_ROWS_CONTRACT,
            "sanitisation": LITERAL_SANITISATION_CONTRACT,
        }
    if extractor == TS_LITERALS:
        binding = _package("tree-sitter")
        typescript = _package("tree-sitter-typescript")
        javascript = _package("tree-sitter-javascript")
        if binding is None or typescript is None or javascript is None:
            return None
        return {
            **shared,
            "binding": f"tree-sitter=={binding}",
            "grammar": f"tree-sitter-typescript=={typescript};tree-sitter-javascript=={javascript}",
            "decoding": "utf-8-sig.v1",
            "partial_parse": "skip-erroneous-top-level-statements.v1",
            "callee_scope": TS_CALLEE_SCOPE_CONTRACT,
            "rows": LITERAL_ROWS_CONTRACT,
            "sanitisation": LITERAL_SANITISATION_CONTRACT,
            "canary": TREE_SITTER_CANARY_DIGEST,
        }
    if extractor in {TYPESCRIPT_DECLARATIONS, JAVASCRIPT_DECLARATIONS}:
        binding = _package("tree-sitter")
        grammar_package = (
            "tree-sitter-typescript"
            if extractor == TYPESCRIPT_DECLARATIONS
            else "tree-sitter-javascript"
        )
        grammar = _package(grammar_package)
        if binding is None or grammar is None:
            return None
        return {
            **shared,
            "binding": f"tree-sitter=={binding}",
            "grammar": f"{grammar_package}=={grammar}",
            "decoding": "utf-8-sig.v1",
            "coordinates": "utf8-bomless-bytes-to-decoded-offsets.v1",
            "identity": TS_IDENTITY_SCHEME,
            "partial_parse": "drop-erroneous-top-level-statements.v1",
            "limits": "references-256-per-symbol-4096-per-artifact.v1",
            "references": "calls-and-construction.v2",
            "canary": TREE_SITTER_CANARY_DIGEST,
        }
    syntax = _SYNTAX_BY_EXTRACTOR.get(extractor)
    if syntax is not None:
        binding = _package("tree-sitter")
        grammars = [(name, _package(name)) for name in syntax.packages]
        if binding is None or any(value is None for _, value in grammars):
            return None
        return {
            **shared,
            "binding": f"tree-sitter=={binding}",
            "grammar": ";".join(f"{name}=={value}" for name, value in grammars),
            "decoding": "utf-8-sig.v1",
            "coordinates": "utf8-bomless-bytes-to-decoded-offsets.v1",
            "identity": SYNTAX_IDENTITY_SCHEME,
            "rules": SYNTAX_DECLARATION_RULES,
            "tier": "syntax_only",
            "partial_parse": "drop-erroneous-declarations.v1",
            "canary": syntax.canary,
        }
    raise ValueError(f"Unknown extractor {extractor!r}")


def extractor_contract_digest(extractor: str) -> str | None:
    contract = extractor_contract(extractor)
    return digest(contract) if contract is not None else None


def current_declaration_digests() -> dict[str, str]:
    """Current digests of every available non-Python declaration extractor."""
    values: dict[str, str] = {}
    for support in LANGUAGES.values():
        if support.declaration_extractor:
            value = extractor_contract_digest(support.declaration_extractor)
            if value is not None:
                values[support.declaration_extractor] = value
    return values


def identity_scheme(language: str | None) -> str:
    """The slot scheme that names a language's declarations.

    Identity continuity depends on this scheme only, not on the reader, screening or interpreter
    versions that decide whether parsed rows can be reused.
    """
    if language in SYNTAX_ONLY_LANGUAGES:
        return SYNTAX_IDENTITY_SCHEME
    return PYTHON_IDENTITY_SCHEME if language in {None, "Python"} else TS_IDENTITY_SCHEME


def language_for(language: str | None, locator: str) -> LanguageSupport | None:
    if language not in LANGUAGES:
        return None
    if language == "JavaScript" and locator.lower().endswith((".min.js", ".min.mjs", ".min.cjs")):
        return None
    return LANGUAGES[language]
