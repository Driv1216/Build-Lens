"""Syntax-only declarations for languages without a resolver (``syntax-<language>.v1``).

A tree-sitter grammar gives declaration names, nesting and spans. Nothing more is claimed: no
imports, exports, references, calls, types or resolution, no macro expansion or preprocessing, and
no choice between conditional branches (both arms of an ``#if`` are reported). Named declarations
only: properties, fields, constants, operators without a name node and anonymous functions are not
symbols. Generated and dynamic declarations are invisible.

Kinds reuse the existing seven. ``declaration_form`` keeps the language's own word, for example
``struct`` for kind ``class`` or ``trait`` for ``interface``. Qualified names join every scope with
``.`` whatever the language writes. A Go receiver, a Rust ``impl`` target and an out-of-line C++
scope prefix the qualified name but are never linked to a parent symbol, because that would be
resolution.

Errors are local: a declaration that contains an ERROR or MISSING node is dropped with everything in
it, unless it is a container whose own header is intact, in which case only its erroneous members
are. The extraction is then ``partial`` and lists the affected lines.
"""

from __future__ import annotations

import hashlib
import importlib
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from typing import Literal
from uuid import UUID, uuid4

import tree_sitter

from buildlens.domain.extractors import SYNTAX_LANGUAGES, extractor_contract
from buildlens.domain.source import ContentRejectedError, decode_source, digest, screen_content
from buildlens.domain.structural import (
    ArtifactExtraction,
    ParseDiagnostic,
    SourceSpan,
    Symbol,
    SymbolKind,
)
from buildlens.infrastructure.structural.typescript import _Lines, _Offsets, _text

Node = tree_sitter.Node
STATE_SCHEME = b"syntax-declaration-bytes.v1\0"
RANGE_LIMIT = 10_000
DIAGNOSTIC_LIMIT = 100
_COMMENTS = {"comment", "line_comment", "block_comment", "marginalia"}


class GrammarUnavailableError(Exception):
    pass


@dataclass(frozen=True, slots=True)
class _Found:
    """One declaration: ``scope`` prefixes its name, ``body`` holds members to visit."""

    kind: SymbolKind
    form: str
    name: str
    scope: tuple[str, ...] = ()
    body: Node | None = None
    callable: bool = False


_Reader = Callable[[Node], Iterable[_Found]]


@dataclass(frozen=True, slots=True)
class _Grammar:
    module: str
    function: str
    readers: dict[str, _Reader]
    # Nodes that only group declarations; every other undeclared node is left alone.
    transparent: frozenset[str]
    # Languages whose callables can declare named callables or types inside their bodies.
    nested: bool = False
    # A declaration's text starts at this enclosing node when it holds nothing else.
    regions: frozenset[str] = frozenset()
    namespace_is_type: bool = False


@dataclass(slots=True)
class _Declared:
    found: _Found
    region: Node
    parent: _Declared | None
    prefix: tuple[str, ...]
    is_async: bool = False
    symbol_id: UUID = field(default_factory=uuid4)

    @property
    def scope(self) -> tuple[str, ...]:
        return (*self.prefix, *self.found.scope, self.found.name)


def _plain(kind: SymbolKind, form: str, *, callable_: bool = False, body: str = "body") -> _Reader:
    def read(node: Node) -> Iterator[_Found]:
        scope, name = _scoped(node.child_by_field_name("name"))
        if name:
            yield _Found(
                kind, form, name, scope, node.child_by_field_name(body), callable=callable_
            )

    return read


def _callable(form: str) -> _Reader:
    return _plain("function", form, callable_=True)


def _scoped(node: Node | None) -> tuple[tuple[str, ...], str]:
    """Split a written name such as ``a::b``, ``A.B`` or ``App\\X`` into scope and last segment."""
    if node is None:
        return (), ""
    text = "".join(_text(node).split())
    parts = [part for part in text.replace("::", ".").replace("\\", ".").split(".") if part]
    return tuple(parts[:-1]), parts[-1] if parts else ""


# -- Go ------------------------------------------------------------------------------------
def _go_type(node: Node) -> Iterator[_Found]:
    name = _text(node.child_by_field_name("name"))
    value = node.child_by_field_name("type")
    shape = value.type if value is not None and node.type == "type_spec" else ""
    if not name:
        return
    if shape == "struct_type":
        yield _Found("class", "struct", name)
    elif shape == "interface_type":
        yield _Found("interface", "interface", name, body=value)
    else:
        yield _Found("type_alias", "type" if node.type == "type_spec" else "alias", name)


def _go_method(node: Node) -> Iterator[_Found]:
    receiver = node.child_by_field_name("receiver")
    holder = next(
        (
            item
            for item in (receiver.named_children if receiver else [])
            if item.type not in _COMMENTS
        ),
        None,
    )
    owner = _type_name(holder.child_by_field_name("type") if holder else None)
    name = _text(node.child_by_field_name("name"))
    if name:
        scope = (owner,) if owner else ()
        yield _Found("method", "method", name, scope, callable=True)


def _type_name(node: Node | None) -> str:
    """The named type behind pointers, references and generic arguments, or ``""``."""
    while node is not None:
        if node.type == "type_identifier" or node.type == "primitive_type":
            return _text(node)
        if node.type == "scoped_type_identifier":
            node = node.child_by_field_name("name")
            continue
        inner = node.child_by_field_name("type")
        if inner is None and node.type == "pointer_type" and node.named_children:
            inner = node.named_children[-1]
        node = inner
    return ""


# -- C and C++ -----------------------------------------------------------------------------
def _c_callable(declarator: Node | None) -> tuple[tuple[str, ...], str] | None:
    """The function a declarator names; ``None`` for variables and function pointers."""
    node, function = declarator, False
    while node is not None:
        kind = node.type
        if kind == "function_declarator":
            function = True
        elif kind == "parenthesized_declarator":
            inner = next((item for item in node.named_children if item.type not in _COMMENTS), None)
            if inner is None or inner.type != "identifier":
                return None
            node = inner
            continue
        elif kind == "reference_declarator":
            node = next((item for item in node.named_children if item.type not in _COMMENTS), None)
            continue
        elif (
            kind in {"operator_cast", "qualified_identifier"}
            or function
            and kind
            in {
                "identifier",
                "field_identifier",
                "destructor_name",
                "operator_name",
                "template_function",
                "template_method",
            }
        ):
            scope, name, cast = _c_name(node)
            return (scope, name) if name and (function or cast) else None
        node = node.child_by_field_name("declarator")
    return None


def _c_name(node: Node) -> tuple[tuple[str, ...], str, bool]:
    scope: list[str] = []
    while node.type == "qualified_identifier":
        outer = node.child_by_field_name("scope")
        if outer is not None:
            template = outer.child_by_field_name("name") if outer.type == "template_type" else None
            scope.append(_text(template or outer))
        inner = node.child_by_field_name("name")
        if inner is None:
            return tuple(scope), "", False
        node = inner
    if node.type == "operator_cast":
        return tuple(scope), f"operator {_text(node.child_by_field_name('type'))}", True
    if node.type in {"template_function", "template_method"}:
        return tuple(scope), _text(node.child_by_field_name("name")), False
    return tuple(scope), " ".join(_text(node).split()), False


def _c_function(node: Node) -> Iterator[_Found]:
    named = _c_callable(node.child_by_field_name("declarator"))
    if named:
        yield _Found("function", "definition", named[1], named[0], callable=True)


def _c_prototype(node: Node) -> Iterator[_Found]:
    """Prototypes, plus any type defined in the same declaration (``struct s {...} value;``)."""
    for declarator in node.children_by_field_name("declarator"):
        named = _c_callable(declarator)
        if named:
            yield _Found("function", "prototype", named[1], named[0], callable=True)
    yield from _c_inline_type(node)


def _c_inline_type(node: Node) -> Iterator[_Found]:
    value = node.child_by_field_name("type")
    if value is not None and value.type in _C_TYPES:
        yield from _c_type(value)


def _c_type(node: Node) -> Iterator[_Found]:
    """A struct, union, class or enum with a body; forward declarations are not definitions."""
    body = node.child_by_field_name("body")
    name_node = node.child_by_field_name("name")
    if body is None or name_node is None:
        return
    if name_node.type == "template_type":
        name_node = name_node.child_by_field_name("name") or name_node
    scope, name = _scoped(name_node)
    kind, form = _C_TYPES[node.type]
    if name:
        yield _Found(kind, form, name, scope, None if kind == "enum" else body)


_C_TYPES: dict[str, tuple[SymbolKind, str]] = {
    "struct_specifier": ("class", "struct"),
    "union_specifier": ("class", "union"),
    "class_specifier": ("class", "class"),
    "enum_specifier": ("enum", "enum"),
}


def _c_typedef(node: Node) -> Iterator[_Found]:
    value = node.child_by_field_name("type")
    names = [
        _text(item)
        for item in node.children_by_field_name("declarator")
        if item.type == "type_identifier"
    ]
    aliases = [
        name for item in node.children_by_field_name("declarator") if (name := _typedef_name(item))
    ]
    if value is not None and value.type in _C_TYPES and value.child_by_field_name("body"):
        kind, form = _C_TYPES[value.type]
        body = None if kind == "enum" else value.child_by_field_name("body")
        tag = _text(value.child_by_field_name("name"))
        primary = tag or (names[0] if names else "")
        if primary:
            yield _Found(kind, form, primary, body=body)
            aliases = [name for name in aliases if name != primary]
    for name in aliases:
        yield _Found("type_alias", "typedef", name)


def _typedef_name(node: Node | None) -> str:
    while node is not None and node.type != "type_identifier":
        inner = node.child_by_field_name("declarator")
        if inner is None:
            inner = next((item for item in node.named_children if item.type not in _COMMENTS), None)
        node = inner
    return _text(node)


def _cpp_namespace(node: Node) -> Iterator[_Found]:
    """An unnamed namespace groups declarations without naming a scope."""
    scope, name = _scoped(node.child_by_field_name("name"))
    if name:
        yield _Found("namespace", "namespace", name, scope, node.child_by_field_name("body"))


# -- Rust, PHP, SQL ------------------------------------------------------------------------
def _rust_module(node: Node) -> Iterator[_Found]:
    """``mod name;`` points at another file and declares nothing here."""
    body = node.child_by_field_name("body")
    if body is not None:
        yield _Found("namespace", "module", _text(node.child_by_field_name("name")), body=body)


def _sql(kind: SymbolKind, form: str) -> _Reader:
    def read(node: Node) -> Iterator[_Found]:
        reference = next(
            (
                item
                for item in node.named_children
                if item.type in {"object_reference", "identifier"}
            ),
            None,
        )
        if reference is None:
            return
        parts = (
            [reference]
            if reference.type == "identifier"
            else [
                item
                for item in (
                    reference.child_by_field_name("database"),
                    reference.child_by_field_name("schema"),
                    reference.child_by_field_name("name"),
                )
                if item is not None
            ]
        )
        names = [_text(item).strip("`\"'[]") for item in parts]
        if names and names[-1]:
            yield _Found(kind, form, names[-1], tuple(names[:-1]), callable=kind == "function")

    return read


_C_READERS: dict[str, _Reader] = {
    "function_definition": _c_function,
    "declaration": _c_prototype,
    "field_declaration": _c_prototype,
    "type_definition": _c_typedef,
    "struct_specifier": _c_type,
    "union_specifier": _c_type,
    "enum_specifier": _c_type,
    "preproc_function_def": _callable("macro"),
}
_C_GROUPS = frozenset(
    {
        "translation_unit",
        "preproc_ifdef",
        "preproc_if",
        "preproc_else",
        "preproc_elif",
        "preproc_elifdef",
        "linkage_specification",
        "declaration_list",
        "field_declaration_list",
    }
)
GRAMMARS: dict[str, _Grammar] = {
    "go": _Grammar(
        "tree_sitter_go",
        "language",
        {
            "type_spec": _go_type,
            "type_alias": _go_type,
            "function_declaration": _callable("function"),
            "method_declaration": _go_method,
            "method_elem": _callable("method_spec"),
        },
        frozenset({"source_file", "type_declaration", "interface_type"}),
        regions=frozenset({"type_declaration"}),
    ),
    "rust": _Grammar(
        "tree_sitter_rust",
        "language",
        {
            "struct_item": _plain("class", "struct", body=""),
            "union_item": _plain("class", "union", body=""),
            "enum_item": _plain("enum", "enum", body=""),
            "type_item": _plain("type_alias", "type"),
            "trait_item": _plain("interface", "trait"),
            "mod_item": _rust_module,
            "function_item": _callable("fn"),
            "function_signature_item": _callable("fn_signature"),
            "macro_definition": _callable("macro"),
        },
        frozenset({"source_file", "declaration_list", "foreign_mod_item"}),
        nested=True,
    ),
    "java": _Grammar(
        "tree_sitter_java",
        "language",
        {
            "class_declaration": _plain("class", "class"),
            "record_declaration": _plain("class", "record"),
            "interface_declaration": _plain("interface", "interface"),
            "annotation_type_declaration": _plain("interface", "annotation"),
            "enum_declaration": _plain("enum", "enum"),
            "method_declaration": _callable("method"),
            "constructor_declaration": _callable("constructor"),
            "compact_constructor_declaration": _callable("constructor"),
            "annotation_type_element_declaration": _callable("annotation_element"),
        },
        frozenset(
            {
                "program",
                "class_body",
                "interface_body",
                "enum_body",
                "enum_body_declarations",
                "annotation_type_body",
            }
        ),
    ),
    "c": _Grammar("tree_sitter_c", "language", _C_READERS, _C_GROUPS),
    "cpp": _Grammar(
        "tree_sitter_cpp",
        "language",
        {
            **_C_READERS,
            "class_specifier": _c_type,
            "namespace_definition": _cpp_namespace,
            "alias_declaration": _plain("type_alias", "using"),
            "concept_definition": _plain("type_alias", "concept"),
        },
        _C_GROUPS | {"template_declaration", "namespace_definition"},
    ),
    "csharp": _Grammar(
        "tree_sitter_c_sharp",
        "language",
        {
            "namespace_declaration": _plain("namespace", "namespace"),
            "class_declaration": _plain("class", "class"),
            "struct_declaration": _plain("class", "struct"),
            "record_declaration": _plain("class", "record"),
            "interface_declaration": _plain("interface", "interface"),
            "enum_declaration": _plain("enum", "enum", body=""),
            "delegate_declaration": _plain("type_alias", "delegate"),
            "method_declaration": _callable("method"),
            "constructor_declaration": _callable("constructor"),
            "destructor_declaration": _callable("destructor"),
            "local_function_statement": _callable("local_function"),
        },
        frozenset(
            {
                "compilation_unit",
                "declaration_list",
                "global_statement",
                "preproc_if",
                "preproc_else",
            }
        ),
        nested=True,
    ),
    "ruby": _Grammar(
        "tree_sitter_ruby",
        "language",
        {
            "module": _plain("namespace", "module"),
            "class": _plain("class", "class"),
            "method": _callable("def"),
            "singleton_method": _callable("singleton_def"),
        },
        # ``private def name`` is a call whose argument is the declaration.
        frozenset(
            {
                "program",
                "body_statement",
                "singleton_class",
                "call",
                "argument_list",
                "if",
                "unless",
                "then",
                "else",
            }
        ),
        nested=True,
        namespace_is_type=True,
    ),
    "php": _Grammar(
        "tree_sitter_php",
        "language_php",
        {
            "namespace_definition": _plain("namespace", "namespace"),
            "class_declaration": _plain("class", "class"),
            "interface_declaration": _plain("interface", "interface"),
            "trait_declaration": _plain("interface", "trait"),
            "enum_declaration": _plain("enum", "enum"),
            "function_definition": _callable("function"),
            "method_declaration": _callable("method"),
        },
        frozenset(
            {
                "program",
                "declaration_list",
                "enum_declaration_list",
                "compound_statement",
                "if_statement",
                "else_clause",
            }
        ),
    ),
    "sql": _Grammar(
        "tree_sitter_sql",
        "language",
        {
            "create_table": _sql("class", "table"),
            "create_view": _sql("class", "view"),
            "create_materialized_view": _sql("class", "materialized_view"),
            "create_function": _sql("function", "function"),
            "create_type": _sql("type_alias", "type"),
            "create_schema": _sql("namespace", "schema"),
        },
        frozenset({"program", "statement", "transaction", "block"}),
        regions=frozenset({"statement"}),
    ),
    "shell": _Grammar(
        "tree_sitter_bash",
        "language",
        {"function_definition": _callable("function")},
        frozenset(
            {"program", "if_statement", "else_clause", "elif_clause", "compound_statement", "list"}
        ),
        nested=True,
    ),
}
_TYPES = {"class", "interface", "enum"}


def load(slug: str) -> tree_sitter.Language:
    grammar = GRAMMARS[slug]
    try:
        capsule = getattr(importlib.import_module(grammar.module), grammar.function)()
    except (ImportError, AttributeError) as error:
        raise GrammarUnavailableError("LANGUAGE_UNAVAILABLE") from error
    language = tree_sitter.Language(capsule)
    abi = language.abi_version
    if not tree_sitter.MIN_COMPATIBLE_LANGUAGE_VERSION <= abi <= tree_sitter.LANGUAGE_VERSION:
        raise GrammarUnavailableError("GRAMMAR_ABI_INCOMPATIBLE")
    return language


@dataclass(frozen=True, slots=True)
class _Visit:
    node: Node
    region: Node
    parent: _Declared | None
    prefix: tuple[str, ...]
    in_type: bool
    in_callable: bool = False


class _Walk:
    """One pre-order pass over a parse tree with an explicit stack."""

    def __init__(self, grammar: _Grammar, root: Node) -> None:
        self.grammar = grammar
        self.declared: list[_Declared] = []
        self.dropped: list[Node] = []
        self._run(root)

    def _run(self, root: Node) -> None:
        stack = [_Visit(root, root, None, (), False)]
        while stack:
            visit = stack.pop()
            node = visit.node
            if node.is_error or node.is_missing:
                self.dropped.append(node)
                continue
            if node.type == "impl_item" and self.grammar.module == "tree_sitter_rust":
                stack.extend(reversed(self._implementation(visit)))
                continue
            if node.type == "file_scoped_namespace_declaration":
                stack.extend(reversed(self._file_namespace(visit)))
                continue
            reader = self.grammar.readers.get(node.type)
            found = tuple(reader(node)) if reader else ()
            if found:
                stack.extend(reversed(self._declare(visit, found)))
            elif node.type in self.grammar.transparent or visit.in_callable:
                stack.extend(reversed(self._children(node, visit)))
            elif node.has_error or node.type == "function_definition":
                # A definition that names no function is C++ (or a macro) misread as C.
                self.dropped.append(node)

    def _declare(self, visit: _Visit, found: tuple[_Found, ...]) -> list[_Visit]:
        """Record what one node declares and return the member visits of its bodies."""
        node, bodies = visit.node, [item.body for item in found if item.body is not None]
        broken = any(item.callable for item in found) or not self._header_intact(node, bodies)
        if node.has_error and broken:
            self.dropped.append(visit.region)
            return []
        is_async = any(
            child.type in {"modifier", "function_modifiers"} and "async" in _text(child).split()
            for child in node.children
        )
        members: list[_Visit] = []
        for item in found:
            if item.callable and visit.in_type:
                item = _Found("method", item.form, item.name, item.scope, item.body, True)
            entry = _Declared(item, visit.region, visit.parent, visit.prefix, is_async)
            self.declared.append(entry)
            if item.body is None or item.callable and not self.grammar.nested:
                continue
            members.append(
                _Visit(
                    item.body,
                    item.body,
                    entry,
                    entry.scope,
                    item.kind in _TYPES
                    or item.kind == "namespace"
                    and self.grammar.namespace_is_type,
                    item.callable,
                )
            )
        return [child for member in members for child in self._children(member.node, member)]

    @staticmethod
    def _header_intact(node: Node, bodies: list[Node]) -> bool:
        """Whether every error is inside a container's body, whose own delimiters are present."""
        holder: Node | None = node
        for body in bodies:
            while holder is not None and holder.id != body.id:
                following = None
                for child in holder.children:
                    if child.start_byte <= body.start_byte and body.end_byte <= child.end_byte:
                        following = following or child
                    elif child.has_error or child.is_missing:
                        return False
                holder = following
            if holder is None or any(child.is_missing for child in holder.children):
                return False
        return bool(bodies)

    def _children(self, node: Node, visit: _Visit) -> list[_Visit]:
        prefix = visit.prefix
        values: list[_Visit] = []
        children = node.children if node.has_error else node.named_children
        guard = node.type == "preproc_ifdef" and (
            _text(node.child_by_field_name("name")) == "__cplusplus"
        )
        for child in children:
            if guard and child.is_missing and child.type == "#endif":
                # ``extern "C" {`` closed inside its own guard: the grammar pairs the lines
                # differently, but every declaration between them was read.
                continue
            if child.type in _COMMENTS or not (
                child.is_named or child.is_error or child.is_missing
            ):
                continue
            region = child
            if node.type == "template_declaration" or (
                node.type in self.grammar.regions and node.named_child_count == 1
            ):
                region = visit.region
            values.append(
                _Visit(child, region, visit.parent, prefix, visit.in_type, visit.in_callable)
            )
            if child.type == "namespace_definition" and node.type == "program":
                # PHP ``namespace X;`` has no body and scopes the statements that follow it.
                if child.child_by_field_name("body") is None:
                    scope, name = _scoped(child.child_by_field_name("name"))
                    prefix = (*scope, name) if name else ()
        return values

    def _implementation(self, visit: _Visit) -> list[_Visit]:
        """A Rust ``impl`` is not a symbol; its functions are methods of the written type."""
        body = visit.node.child_by_field_name("body")
        owner = _type_name(visit.node.child_by_field_name("type"))
        if body is None or visit.node.has_error and not self._header_intact(visit.node, [body]):
            self.dropped.append(visit.node)
            return []
        prefix = (*visit.prefix, owner) if owner else visit.prefix
        return self._children(body, _Visit(body, body, visit.parent, prefix, True))

    def _file_namespace(self, visit: _Visit) -> list[_Visit]:
        """C# ``namespace X;`` holds the rest of the file, without a separate body node."""
        node = visit.node
        scope, name = _scoped(node.child_by_field_name("name"))
        entry = _Declared(
            _Found("namespace", "file_scoped_namespace", name, scope),
            visit.region,
            visit.parent,
            visit.prefix,
        )
        self.declared.append(entry)
        named = node.child_by_field_name("name")
        return [
            child
            for child in self._children(node, _Visit(node, node, entry, entry.scope, False))
            if named is None or child.node.id != named.id
        ]


@dataclass(frozen=True, slots=True)
class SyntaxExtraction:
    """The same shape the TS/JS pass returns, without imports."""

    outcome: Literal["parsed", "failed"]
    encoding: str | None
    line_count: int | None
    symbols: tuple[Symbol, ...]
    extraction: ArtifactExtraction
    diagnostics: tuple[ParseDiagnostic, ...] = ()


def failure(language: str, data: bytes, code: str) -> SyntaxExtraction:
    """A failed extraction; source text is never echoed into diagnostics."""
    extractor = SYNTAX_LANGUAGES[language].extractor
    contract = extractor_contract(extractor)
    diagnostic = ParseDiagnostic(code, "Source could not be extracted.", "error")
    return SyntaxExtraction(
        "failed",
        None,
        None,
        (),
        ArtifactExtraction(
            uuid4(),
            extractor,
            contract or {},
            digest(contract) if contract else "0" * 64,
            "failed",
            hashlib.sha256(data).hexdigest(),
            (diagnostic,),
        ),
        (diagnostic,),
    )


def extract(language: str, locator: str, data: bytes) -> SyntaxExtraction:
    support = SYNTAX_LANGUAGES[language]
    contract = extractor_contract(support.extractor)
    if contract is None:
        return failure(language, data, "LANGUAGE_UNAVAILABLE")
    try:
        source, encoding = decode_source(data)
        screen_content(source)
    except ContentRejectedError as error:
        return failure(language, data, error.code)
    except UnicodeDecodeError:
        return failure(language, data, "ENCODING_ERROR")
    encoded = source.encode("utf-8")
    try:
        grammar, tree, walk = _parse(support.slug, locator, encoded)
    except GrammarUnavailableError as error:
        return failure(language, data, str(error))
    lines, offsets = _Lines(encoded), _Offsets(source)
    dropped = _line_ranges(walk.dropped, lines)
    diagnostics = tuple(
        ParseDiagnostic(
            "SYNTAX_RECOVERED",
            "Source containing a syntax error was not extracted.",
            "warning",
            SourceSpan(start, end),
        )
        for start, end in dropped[:DIAGNOSTIC_LIMIT]
    )
    return SyntaxExtraction(
        "parsed",
        encoding,
        len(source.splitlines()),
        tuple(
            _symbol(ordinal, item, encoded, lines, offsets)
            for ordinal, item in enumerate(walk.declared)
        ),
        ArtifactExtraction(
            uuid4(),
            support.extractor,
            contract,
            digest(contract),
            "partial" if dropped else "extracted",
            hashlib.sha256(data).hexdigest(),
            diagnostics,
            artifact_facts={
                "grammar": grammar,
                "tier": "syntax_only",
                "claims": ["declaration_names", "containment", "spans"],
                "comment_ranges": _comment_ranges(tree, offsets),
                "dropped_line_ranges": [list(item) for item in dropped[:RANGE_LIMIT]],
            },
        ),
        diagnostics,
    )


def _parse(slug: str, locator: str, encoded: bytes) -> tuple[str, tree_sitter.Tree, _Walk]:
    """Parse with the language's grammar; ``.h`` uses C++ when that reads the header better."""
    tree = tree_sitter.Parser(load(slug)).parse(encoded)
    walk = _Walk(GRAMMARS[slug], tree.root_node)
    if slug != "c" or not walk.dropped or not locator.lower().endswith(".h"):
        return slug, tree, walk
    other_tree = tree_sitter.Parser(load("cpp")).parse(encoded)
    other = _Walk(GRAMMARS["cpp"], other_tree.root_node)
    if _size(other.dropped) < _size(walk.dropped):
        return "cpp", other_tree, other
    return slug, tree, walk


def _size(nodes: list[Node]) -> int:
    return sum(max(1, node.end_byte - node.start_byte) for node in nodes)


def _symbol(
    ordinal: int, item: _Declared, encoded: bytes, lines: _Lines, offsets: _Offsets
) -> Symbol:
    found, start, end = item.found, item.region.start_byte, item.region.end_byte
    # Preprocessor nodes end after their line break.
    end = start + len(encoded[start:end].rstrip(b"\r\n"))
    span = lines.span(start, end)
    return Symbol(
        item.symbol_id,
        UUID(int=0),
        item.parent.symbol_id if item.parent else None,
        ordinal,
        found.kind,
        found.name,
        ".".join(item.scope),
        item.is_async,
        span,
        span.start_line,
        None,
        state_fingerprint=hashlib.sha256(STATE_SCHEME + encoded[start:end]).hexdigest(),
        declaration_form=found.form,
        name_source="identifier",
        start_offset=offsets.char(start),
        end_offset=offsets.char(end),
    )


def _line_ranges(nodes: list[Node], lines: _Lines) -> list[tuple[int, int]]:
    """Affected line ranges in order, with overlapping and adjacent ranges joined."""
    values: list[tuple[int, int]] = []
    for start, end in sorted(
        (lines.point(node.start_byte)[0], lines.point(node.end_byte)[0]) for node in nodes
    ):
        if values and start <= values[-1][1] + 1:
            values[-1] = (values[-1][0], max(values[-1][1], end))
        else:
            values.append((start, end))
    return values


def _comment_ranges(tree: tree_sitter.Tree, offsets: _Offsets) -> list[list[int]]:
    ranges: list[list[int]] = []
    stack = [tree.root_node]
    while stack and len(ranges) < RANGE_LIMIT:
        node = stack.pop()
        if node.type in _COMMENTS:
            ranges.append([offsets.char(node.start_byte), offsets.char(node.end_byte)])
            continue
        stack.extend(reversed(node.named_children))
    return ranges
