"""Syntax-only languages: names, nesting and spans from a grammar, and nothing beyond them."""

from __future__ import annotations

from uuid import uuid4

import pytest

from buildlens.application.processors import (
    PROCESSORS,
    declaration_chunks,
    process_source,
    processor_route,
)
from buildlens.domain import extractors
from buildlens.domain.eligibility import generated_reason
from buildlens.infrastructure.discovery.classification import classify
from buildlens.infrastructure.structural import syntax_canary, syntax_only

Row = tuple[str, str, str, int, int, str | None]

EXPECTED: dict[str, tuple[str, str, list[Row]]] = {
    "Go": (
        "a.go",
        "package main\n\n"
        "type Store struct {\n\tn int\n}\n\n"
        "type Reader interface {\n\tRead() int\n}\n\n"
        "func (s *Store) Read() int {\n\treturn s.n\n}\n\n"
        "func (c Cache[T]) Read() int { return 0 }\n\n"
        "func main() { f := func() {}; f() }\n",
        [
            ("class", "struct", "Store", 3, 5, None),
            ("interface", "interface", "Reader", 7, 9, None),
            ("method", "method_spec", "Reader.Read", 8, 8, "Reader"),
            ("method", "method", "Store.Read", 11, 13, None),
            ("method", "method", "Cache.Read", 15, 15, None),
            ("function", "function", "main", 17, 17, None),
        ],
    ),
    "Rust": (
        "lib.rs",
        "pub struct A;\n"
        "impl A {\n    pub async fn go(&self) {}\n}\n"
        "trait T { fn need(&self); }\n"
        "mod m {\n    fn outer() {\n        fn inner() {}\n    }\n}\n"
        "mod elsewhere;\n",
        [
            ("class", "struct", "A", 1, 1, None),
            ("method", "fn", "A.go", 3, 3, None),
            ("interface", "trait", "T", 5, 5, None),
            ("method", "fn_signature", "T.need", 5, 5, "T"),
            ("namespace", "module", "m", 6, 10, None),
            ("function", "fn", "m.outer", 7, 9, "m"),
            ("function", "fn", "m.outer.inner", 8, 8, "m.outer"),
        ],
    ),
    "Java": (
        "A.java",
        "package p;\n"
        "class A {\n"
        "  A() {}\n"
        "  Runnable r = new Runnable() { public void run() {} };\n"
        "  int f() { return 1; }\n"
        "  enum E { X }\n"
        "}\n"
        "record P(int x) {}\n",
        [
            ("class", "class", "A", 2, 7, None),
            ("method", "constructor", "A.A", 3, 3, "A"),
            ("method", "method", "A.f", 5, 5, "A"),
            ("enum", "enum", "A.E", 6, 6, "A"),
            ("class", "record", "P", 8, 8, None),
        ],
    ),
    "C": (
        "a.h",
        "struct fwd;\n"
        "typedef struct { int x; } point;\n"
        "typedef int (*callback)(int);\n"
        "int add(int a, int b);\n"
        "int (*variable)(void);\n"
        "static int *get(void) {\n  return 0;\n}\n"
        "#define MAX(a, b) ((a) > (b) ? (a) : (b))\n",
        [
            ("class", "struct", "point", 2, 2, None),
            ("type_alias", "typedef", "callback", 3, 3, None),
            ("function", "prototype", "add", 4, 4, None),
            ("function", "definition", "get", 6, 8, None),
            ("function", "macro", "MAX", 9, 9, None),
        ],
    ),
    "C++": (
        "a.cpp",
        "namespace a::b {\n"
        "class H {\n public:\n  int m() const;\n};\n"
        "}\n"
        "int a::b::H::m() const { return 1; }\n"
        "template <typename T>\nT id(T x) { return x; }\n",
        [
            ("namespace", "namespace", "a.b", 1, 6, None),
            ("class", "class", "a.b.H", 2, 5, "a.b"),
            ("method", "prototype", "a.b.H.m", 4, 4, "a.b.H"),
            ("function", "definition", "a.b.H.m", 7, 7, None),
            ("function", "definition", "id", 8, 9, None),
        ],
    ),
    "C#": (
        "A.cs",
        "namespace N;\n"
        "class A {\n"
        "  int P { get; set; }\n"
        "  void M() { int L() => 1; }\n"
        "}\n"
        "interface I { void Z(); }\n",
        [
            ("namespace", "file_scoped_namespace", "N", 1, 6, None),
            ("class", "class", "N.A", 2, 5, "N"),
            ("method", "method", "N.A.M", 4, 4, "N.A"),
            ("function", "local_function", "N.A.M.L", 4, 4, "N.A.M"),
            ("interface", "interface", "N.I", 6, 6, "N"),
            ("method", "method", "N.I.Z", 6, 6, "N.I"),
        ],
    ),
    "Ruby": (
        "a.rb",
        "module M\n"
        "  class A\n"
        "    private def x\n    end\n"
        "    def self.y; end\n"
        "  end\n"
        "end\n"
        "def z; end\n",
        [
            ("namespace", "module", "M", 1, 7, None),
            ("class", "class", "M.A", 2, 6, "M"),
            ("method", "def", "M.A.x", 3, 4, "M.A"),
            ("method", "singleton_def", "M.A.y", 5, 5, "M.A"),
            ("function", "def", "z", 8, 8, None),
        ],
    ),
    "PHP": (
        "a.php",
        "<?php\n"
        "namespace App\\X;\n"
        "trait T { function t() {} }\n"
        "function f() { return function () {}; }\n",
        [
            ("namespace", "namespace", "App.X", 2, 2, None),
            ("interface", "trait", "App.X.T", 3, 3, None),
            ("method", "method", "App.X.T.t", 3, 3, "App.X.T"),
            ("function", "function", "App.X.f", 4, 4, None),
        ],
    ),
    "SQL": (
        "a.sql",
        "CREATE TABLE public.users (\n  id int\n);\n"
        'CREATE VIEW "v" AS SELECT 1;\n'
        "SELECT * FROM users;\n",
        [
            ("class", "table", "public.users", 1, 3, None),
            ("class", "view", "v", 4, 4, None),
        ],
    ),
    "Shell": (
        "a.sh",
        "#!/bin/sh\nrun() {\n  helper() { :; }\n}\nrun\n",
        [
            ("function", "function", "run", 2, 4, None),
            ("function", "function", "run.helper", 3, 3, "run"),
        ],
    ),
}


def _facts(result: syntax_only.SyntaxExtraction) -> dict[str, object]:
    assert result.extraction.artifact_facts is not None
    return result.extraction.artifact_facts


def _rows(result: syntax_only.SyntaxExtraction) -> list[Row]:
    names = {item.id: item.qualified_name for item in result.symbols}
    return [
        (
            item.kind,
            str(item.declaration_form),
            item.qualified_name,
            item.declaration_span.start_line or 0,
            item.declaration_span.end_line or 0,
            names[item.parent_id] if item.parent_id else None,
        )
        for item in result.symbols
    ]


@pytest.mark.parametrize("language", sorted(EXPECTED))
def test_declarations_have_exact_names_nesting_and_lines(language: str) -> None:
    locator, source, expected = EXPECTED[language]
    assert classify(locator)[0] == language
    result = syntax_only.extract(language, locator, source.encode())
    assert _rows(result) == expected
    assert result.extraction.outcome == "extracted"
    facts = _facts(result)
    assert facts["tier"] == "syntax_only"
    assert facts["claims"] == ["declaration_names", "containment", "spans"]
    assert not (result.extraction.references or result.extraction.exports)
    assert all(item.exported is None and item.signature is None for item in result.symbols)


def test_only_a_written_async_marker_is_reported() -> None:
    _, source, _ = EXPECTED["Rust"]
    result = syntax_only.extract("Rust", "lib.rs", source.encode())
    assert [item.name for item in result.symbols if item.is_async] == ["go"]


@pytest.mark.parametrize("language", sorted(syntax_canary.CANARY))
def test_installed_grammar_reproduces_the_recorded_canary(language: str) -> None:
    assert syntax_canary.verify_canary(language) is None


def test_every_syntax_language_has_a_canary_and_a_recorded_digest() -> None:
    assert set(syntax_canary.CANARY) == set(extractors.SYNTAX_ONLY_LANGUAGES) == set(EXPECTED)
    for item in extractors.SYNTAX_LANGUAGES.values():
        contract = extractors.extractor_contract(item.extractor)
        assert contract is not None and contract["tier"] == "syntax_only"
        assert contract["canary"] == item.canary and len(item.canary) == 64


def test_a_changed_grammar_fails_its_language_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(syntax_canary, "canary_digest", lambda _: "0" * 64)
    assert syntax_canary.verify_canary("Go") == "GRAMMAR_CANARY_MISMATCH"


def test_errors_drop_only_the_declarations_that_contain_them() -> None:
    source = (
        "class A {\n"
        "  int ok() { return 1; }\n"
        "  int bad() { return (; }\n"
        "  int fine() { return 2; }\n"
        "}\n"
    )
    result = syntax_only.extract("Java", "A.java", source.encode())
    assert [item.qualified_name for item in result.symbols] == ["A", "A.ok", "A.fine"]
    assert result.outcome == "parsed" and result.extraction.outcome == "partial"
    assert _facts(result)["dropped_line_ranges"] == [[3, 3]]
    assert {item.code for item in result.diagnostics} == {"SYNTAX_RECOVERED"}


@pytest.mark.parametrize("language", sorted(EXPECTED))
def test_truncated_source_never_crashes_and_keeps_regions_nested(language: str) -> None:
    locator, source, _ = EXPECTED[language]
    for end in range(1, len(source)):
        prefix = source[:end] + "é"
        result = syntax_only.extract(language, locator, prefix.encode())
        chunks = declaration_chunks(prefix, uuid4(), "a", result.symbols, "syntax_only")
        joined = "".join(item.content for item in chunks)
        assert "".join(joined.split()) == "".join(prefix.split())


def test_offsets_are_decoded_characters() -> None:
    source = "// é\nfunc f() {}\n"
    (symbol,) = syntax_only.extract("Go", "a.go", source.encode()).symbols
    assert source[symbol.start_offset : symbol.end_offset] == "func f() {}"


def test_header_is_read_as_cpp_only_when_c_cannot_read_it() -> None:
    plain = syntax_only.extract("C", "a.h", b"int f(void);\n")
    other = syntax_only.extract("C", "b.h", b"namespace n { class C { public: int m(); }; }\n")
    assert _facts(plain)["grammar"] == "c"
    assert _facts(other)["grammar"] == "cpp"
    assert [item.qualified_name for item in other.symbols] == ["n", "n.C", "n.C.m"]


def test_c_linkage_guard_does_not_make_a_header_partial() -> None:
    source = (
        b'#ifdef __cplusplus\nextern "C" {\n#endif\nint f(void);\n#ifdef __cplusplus\n}\n#endif\n'
    )
    result = syntax_only.extract("C", "a.h", source)
    assert [item.name for item in result.symbols] == ["f"]
    assert result.extraction.outcome == "extracted"


@pytest.mark.parametrize(
    ("locator", "language"),
    [
        ("a.mjs", "JavaScript"),
        ("a.cjs", "JavaScript"),
        ("a.mts", "TypeScript"),
        ("a.d.cts", "TypeScript"),
        ("a.pyi", "Python"),
        ("a.h", "C"),
        ("a.hpp", "C++"),
        ("App.vue", "Vue"),
        ("build.gradle.kts", "Kotlin"),
        ("Dockerfile.dev", "Dockerfile"),
        ("schema.graphql", "GraphQL"),
    ],
)
def test_classification_of_added_formats(locator: str, language: str) -> None:
    found, tags, _ = classify(locator)
    assert found == language and "source" in tags


@pytest.mark.parametrize(
    ("locator", "reason"),
    [
        ("package-lock.json", "LOCKFILE"),
        ("web/yarn.lock", "LOCKFILE"),
        ("uv.lock", "LOCKFILE"),
        ("go.sum", "LOCKFILE"),
        ("web/app.min.mjs", "GENERATED_ARTIFACT"),
        ("api/user_pb2.py", "GENERATED_ARTIFACT"),
        ("web/app.js.map", "GENERATED_ARTIFACT"),
        ("web/client.generated.ts", "GENERATED_ARTIFACT"),
        ("package.json", None),
        ("src/block.py", None),
    ],
)
def test_generated_files_are_recognised_by_name(locator: str, reason: str | None) -> None:
    language, tags, _ = classify(locator)
    assert generated_reason(locator) == reason
    assert ("generated" in tags) == (reason is not None)
    if reason:
        assert processor_route(locator, language) is None


@pytest.mark.parametrize(
    ("locator", "processor", "needs_structure"),
    [
        ("a.py", "python", True),
        ("a.pyi", "python", True),
        ("a.mts", "typescript", True),
        ("a.cjs", "javascript", True),
        ("a.go", "syntax_only", True),
        ("a.h", "syntax_only", True),
        ("a.kt", "text_only", False),
        ("a.html", "text_only", False),
        ("Dockerfile", "text_only", False),
        ("a.yml", "yaml", False),
        ("a.json", "json", False),
        ("web/tsconfig.app.json", "generic", False),
        ("jsconfig.json", "generic", False),
        ("notes.txt", "generic", False),
        ("LICENSE", "generic", False),
    ],
)
def test_routes_name_the_processor(locator: str, processor: str, needs_structure: bool) -> None:
    route = processor_route(locator, classify(locator)[0])
    assert route is not None and route.processor in PROCESSORS
    assert (route.processor, route.needs_structure) == (processor, needs_structure)


@pytest.mark.parametrize("locator", ["a.bin", "logo.png", "data"])
def test_unknown_formats_have_no_route(locator: str) -> None:
    assert processor_route(locator, classify(locator)[0]) is None


def test_syntax_only_and_text_only_chunks_are_labelled() -> None:
    _, source, _ = EXPECTED["Go"]
    symbols = syntax_only.extract("Go", "a.go", source.encode()).symbols
    chunks, _, contract = process_source(source, "syntax_only", uuid4(), "a", symbols, 100, 5)
    assert contract.processor == "syntax_only"
    assert {item.symbol_id for item in chunks if item.symbol_id} == {item.id for item in symbols}
    chunks, _, contract = process_source("<p>hi</p>\n", "text_only", uuid4(), "a", (), 100, 5)
    assert contract.processor == "text_only" and [item.symbol_id for item in chunks] == [None]
