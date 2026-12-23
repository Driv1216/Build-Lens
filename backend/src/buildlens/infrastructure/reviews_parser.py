"""Review-local declaration facts for Stage 37. Parsing never executes source.

* Python uses the standard ``ast`` parser in process (bounded input; no import, no
  evaluation). Byte spans follow ``ast`` UTF-8 column offsets.
* TypeScript and JavaScript reuse the pinned Tree-sitter grammars of the Stage 13 producers
  (``infrastructure/structural/typescript.py``). The grammars must reproduce the recorded
  canary; otherwise the file is reported ``unsupported`` with an explicit gap.

Facts belong to one review. They never rewrite the historical symbol catalog. Normalized
syntax keeps identifiers and literals separately so that normalization can never erase a
meaningful constant change. Results are cached by (producer contract, path, exact fingerprint,
mode, side); any producer change invalidates every cached entry.
"""

from __future__ import annotations

import ast
import hashlib
import re
import sys
from collections import OrderedDict
from collections.abc import Iterator
from importlib.metadata import PackageNotFoundError, version
from pathlib import PurePosixPath
from threading import Lock
from typing import Any, Literal

from buildlens.domain.reviews import (
    CallSite,
    Declaration,
    FileFacts,
    ImportFact,
    Parameter,
    review_digest,
)
from buildlens.domain.source import ContentRejectedError, decode_source, screen_content

PARSER_CONTRACT = "review-parser.v1"
_LANGUAGES = {
    ".py": "python",
    ".pyi": "python",
    ".ts": "typescript",
    ".tsx": "typescript",
    ".js": "javascript",
    ".jsx": "javascript",
}
_MAX_BYTES = 1024 * 1024
_MAX_DECLARATIONS = 512
_SHINGLE = 4
_SHINGLES = 128
_TEXT = 100
_CACHE = 512
_DROP_OPERATIONS = ("drop_table", "drop_column", "drop_constraint", "drop_index", "rename_table")
_DROP_SQL = re.compile(r"\b(DROP\s+(TABLE|COLUMN|INDEX|CONSTRAINT)|TRUNCATE)\b", re.IGNORECASE)
Side = Literal["base", "head"]


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _token(value: str) -> int:
    return int.from_bytes(hashlib.blake2b(value.encode(), digest_size=6).digest(), "big")


def shingles(types: list[str]) -> tuple[int, ...]:
    """Bottom-k sketch of node-type k-grams: identifier-free structural similarity."""
    if len(types) < _SHINGLE:
        grams = {"/".join(types)} if types else set()
    else:
        grams = {"/".join(types[i : i + _SHINGLE]) for i in range(len(types) - _SHINGLE + 1)}
    return tuple(sorted({_token(item) for item in grams})[:_SHINGLES])


def _bounded(values: list[str], limit: int = 256) -> tuple[str, ...]:
    return tuple(item[:_TEXT] for item in values[:limit])


def _version(name: str) -> str:
    try:
        return version(name)
    except PackageNotFoundError:
        return "unavailable"


# ------------------------------------------------------------------ Python


class _PythonFile:
    def __init__(self, path: str, side: Side, data: bytes, fingerprint: str) -> None:
        self.path = path
        self.side = side
        self.data = data
        self.fingerprint = fingerprint
        text = data.decode("utf-8-sig")
        self.bom = 3 if data.startswith(b"\xef\xbb\xbf") else 0
        encoded = text.encode("utf-8")
        self.offsets = [self.bom]
        for line in encoded.splitlines(keepends=True):
            self.offsets.append(self.offsets[-1] + len(line))
        self.tree = ast.parse(text, filename=path)
        self.exports = self._all()
        self.declarations: list[Declaration] = []
        self.gaps: list[str] = []

    def _all(self) -> set[str] | None:
        for node in self.tree.body:
            if (
                isinstance(node, ast.Assign)
                and any(
                    isinstance(target, ast.Name) and target.id == "__all__"
                    for target in node.targets
                )
                and isinstance(node.value, ast.List | ast.Tuple)
            ):
                return {
                    item.value
                    for item in node.value.elts
                    if isinstance(item, ast.Constant) and isinstance(item.value, str)
                }
        return None

    def _span(self, node: ast.AST) -> tuple[int, int, int, int]:
        first = getattr(node, "lineno", 1)
        decorators = getattr(node, "decorator_list", None) or []
        if decorators:
            first = min(first, min(item.lineno for item in decorators))
            start = self.offsets[first - 1] + (
                min(item.col_offset for item in decorators if item.lineno == first) - 1
                if any(item.lineno == first for item in decorators)
                else 0
            )
            start = max(self.offsets[first - 1], start)
        else:
            start = self.offsets[first - 1] + getattr(node, "col_offset", 0)
        last = getattr(node, "end_lineno", None) or first
        end = self.offsets[last - 1] + (getattr(node, "end_col_offset", None) or 0)
        end = min(max(end, start + 1), len(self.data))
        return start, end, first, last

    def _exported(self, name: str, parent: str | None, parent_exported: bool) -> bool:
        if parent is not None:
            return parent_exported and not name.startswith("_")
        if self.exports is not None:
            return name in self.exports
        return not name.startswith("_")

    @staticmethod
    def _parameters(
        node: ast.FunctionDef | ast.AsyncFunctionDef, method: bool
    ) -> tuple[Parameter, ...]:
        args = node.args
        positional = [*args.posonlyargs, *args.args]
        first_default = len(positional) - len(args.defaults)
        required = [index < first_default for index in range(len(positional))]
        static = any(
            isinstance(item, ast.Name) and item.id == "staticmethod" for item in node.decorator_list
        )
        if method and not static and positional and positional[0].arg in {"self", "cls"}:
            positional, required = positional[1:], required[1:]
        result = [
            Parameter(name=item.arg[:200], kind="positional", required=flag)
            for item, flag in zip(positional, required, strict=True)
        ]
        if args.vararg is not None:
            result.append(
                Parameter(name=args.vararg.arg[:200], kind="var_positional", required=False)
            )
        for item, default in zip(args.kwonlyargs, args.kw_defaults, strict=False):
            result.append(
                Parameter(name=item.arg[:200], kind="keyword_only", required=default is None)
            )
        if args.kwarg is not None:
            result.append(Parameter(name=args.kwarg.arg[:200], kind="var_keyword", required=False))
        return tuple(result)

    @staticmethod
    def _walk(node: ast.AST) -> Iterator[ast.AST]:
        yield node
        for child in ast.iter_child_nodes(node):
            yield from _PythonFile._walk(child)

    @staticmethod
    def _name(node: ast.AST) -> str | None:
        if isinstance(node, ast.Name):
            return node.id
        if isinstance(node, ast.Attribute):
            inner = _PythonFile._name(node.value)
            return f"{inner}.{node.attr}" if inner else node.attr
        if isinstance(node, ast.Call):
            return _PythonFile._name(node.func)
        return None

    def features(self, node: ast.AST, body: list[ast.AST]) -> dict[str, Any]:
        types: list[str] = []
        identifiers: list[str] = []
        literals: list[str] = []
        calls: list[CallSite] = []
        raises: list[str] = []
        guards: list[str] = []
        docstring: ast.AST | None = None
        if (
            body
            and isinstance(body[0], ast.Expr)
            and isinstance(body[0].value, ast.Constant)
            and (isinstance(body[0].value.value, str))
        ):
            docstring = body[0].value
        for item in self._walk(node):
            types.append(type(item).__name__)
            if isinstance(item, ast.Name):
                identifiers.append(item.id)
            elif isinstance(item, ast.Attribute):
                identifiers.append(item.attr)
            elif isinstance(item, ast.arg):
                identifiers.append(item.arg)
            elif isinstance(item, ast.Constant) and item is not docstring:
                literals.append(repr(item.value))
            elif isinstance(item, ast.Call):
                name = self._name(item.func)
                if name and len(calls) < 256:
                    calls.append(
                        CallSite(
                            name=name[:200],
                            positional=sum(
                                1 for arg in item.args if not isinstance(arg, ast.Starred)
                            ),
                            keywords=tuple(sorted(k.arg for k in item.keywords if k.arg))[:32],
                            star=any(isinstance(arg, ast.Starred) for arg in item.args)
                            or any(k.arg is None for k in item.keywords),
                            line=getattr(item, "lineno", 0),
                        )
                    )
            elif isinstance(item, ast.Raise) and item.exc is not None:
                raises.append((self._name(item.exc) or "expression")[:200])
            elif isinstance(item, ast.Assert):
                guards.append(review_digest(ast.dump(item.test), domain="review-guard.v1"))
            elif isinstance(item, ast.If) and any(
                isinstance(stmt, ast.Raise | ast.Return) for stmt in item.body
            ):
                guards.append(review_digest(ast.dump(item.test), domain="review-guard.v1"))
        return {
            "types": types,
            "identifiers": sorted(set(identifiers)),
            "literals": literals,
            "calls": calls,
            "raises": sorted(set(raises)),
            "guards": sorted(set(guards)),
        }

    def _declare(
        self,
        node: ast.AST,
        name: str,
        kind: str,
        role: Literal["callable", "type", "value"],
        parent: str | None,
        parent_exported: bool,
        parameters: tuple[Parameter, ...] | None,
        returns: str | None,
        syntax: str,
        value: str | None = None,
    ) -> Declaration | None:
        if len(self.declarations) >= _MAX_DECLARATIONS:
            if "REVIEW_DECLARATION_LIMIT" not in self.gaps:
                self.gaps.append("REVIEW_DECLARATION_LIMIT")
            return None
        start, end, first, last = self._span(node)
        body = list(getattr(node, "body", []) or [])
        features = self.features(node, body)
        qualified = f"{parent}.{name}" if parent else name
        decorators = tuple(
            (self._name(item) or "expression")[:200]
            for item in getattr(node, "decorator_list", []) or []
        )
        declaration = Declaration(
            key=review_digest(
                [self.side, self.path, qualified, kind, start], domain="review-declaration.v1"
            ),
            side=self.side,
            path=self.path,
            file_fingerprint=self.fingerprint,
            language="python",
            name=name[:300],
            qualified_name=qualified[:600],
            kind=kind,
            role=role,
            parent=parent,
            exported=self._exported(name, parent, parent_exported),
            start=start,
            end=end,
            line=first,
            end_line=max(first, last),
            parameters=parameters,
            returns=returns[:400] if returns else None,
            exact_digest=_sha(self.data[start:end]),
            syntax_digest=review_digest(syntax, domain="review-syntax.v1"),
            shingles=shingles(features["types"]),
            identifiers=_bounded(features["identifiers"]),
            literals=_bounded(features["literals"]),
            calls=tuple(features["calls"]),
            raises=_bounded(features["raises"], 64),
            guards=tuple(features["guards"][:64]),
            decorators=decorators[:32],
            value=value[:400] if value else None,
        )
        self.declarations.append(declaration)
        return declaration

    def _function(
        self,
        node: ast.FunctionDef | ast.AsyncFunctionDef,
        parent: str | None,
        parent_exported: bool,
    ) -> None:
        method = parent is not None
        syntax = "|".join(
            [
                "async" if isinstance(node, ast.AsyncFunctionDef) else "def",
                ast.dump(node.args),
                *(ast.dump(item) for item in node.decorator_list),
                ast.dump(node.returns) if node.returns else "",
                *(ast.dump(item) for item in node.body),
            ]
        )
        returns = ast.unparse(node.returns) if node.returns is not None else None
        self._declare(
            node,
            node.name,
            ("async_" if isinstance(node, ast.AsyncFunctionDef) else "")
            + ("method" if method else "function"),
            "callable",
            parent,
            parent_exported,
            self._parameters(node, method),
            returns,
            syntax,
        )

    def _field(
        self, node: ast.AnnAssign | ast.Assign, parent: str | None, parent_exported: bool
    ) -> None:
        targets = [node.target] if isinstance(node, ast.AnnAssign) else node.targets
        if len(targets) != 1 or not isinstance(targets[0], ast.Name):
            return
        name = targets[0].id
        if parent is None and not name.isupper():
            return
        value = ast.unparse(node.value) if node.value is not None else None
        self._declare(
            node,
            name,
            "field" if parent else "constant",
            "value",
            parent,
            parent_exported,
            None,
            ast.unparse(node.annotation) if isinstance(node, ast.AnnAssign) else None,
            ast.dump(node),
            value,
        )

    def _class(self, node: ast.ClassDef, parent: str | None, parent_exported: bool) -> None:
        syntax = "|".join(
            [
                "class",
                *(ast.dump(item) for item in node.bases),
                *(ast.dump(item) for item in node.keywords),
                *(ast.dump(item) for item in node.decorator_list),
                *(ast.dump(item) for item in node.body),
            ]
        )
        declaration = self._declare(
            node,
            node.name,
            "class",
            "type",
            parent,
            parent_exported,
            None,
            None,
            syntax,
        )
        qualified = f"{parent}.{node.name}" if parent else node.name
        exported = declaration.exported if declaration else False
        for item in node.body:
            if isinstance(item, ast.FunctionDef | ast.AsyncFunctionDef):
                self._function(item, qualified, exported)
            elif isinstance(item, ast.ClassDef):
                self._class(item, qualified, exported)
            elif isinstance(item, ast.AnnAssign | ast.Assign):
                self._field(item, qualified, exported)

    def facts(self, mode: str | None, producer: str) -> FileFacts:
        imports: list[ImportFact] = []
        module_calls: list[CallSite] = []
        operations: set[str] = set()
        for node in self.tree.body:
            if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
                self._function(node, None, True)
            elif isinstance(node, ast.ClassDef):
                self._class(node, None, True)
            elif isinstance(node, ast.AnnAssign | ast.Assign):
                self._field(node, None, True)
        for item in self._walk(self.tree):
            if isinstance(item, ast.Import):
                for alias in item.names[:128]:
                    imports.append(ImportFact(module=alias.name[:1024], names=(), line=item.lineno))
            elif isinstance(item, ast.ImportFrom):
                imports.append(
                    ImportFact(
                        module=(item.module or "")[:1024],
                        names=tuple(alias.name[:200] for alias in item.names[:128]),
                        level=min(item.level, 64),
                        line=item.lineno,
                    )
                )
            elif isinstance(item, ast.Call):
                name = self._name(item.func) or ""
                tail = name.rsplit(".", 1)[-1]
                if tail in _DROP_OPERATIONS:
                    operations.add(tail)
                if tail == "execute":
                    for arg in item.args:
                        if (
                            isinstance(arg, ast.Constant)
                            and isinstance(arg.value, str)
                            and (_DROP_SQL.search(arg.value))
                        ):
                            operations.add("execute_drop_sql")
        for node in self.tree.body:
            if isinstance(node, ast.Expr | ast.Assign) and isinstance(
                getattr(node, "value", None), ast.Call
            ):
                call = node.value
                assert isinstance(call, ast.Call)
                callee = self._name(call.func)
                if callee and len(module_calls) < 512:
                    module_calls.append(
                        CallSite(
                            name=callee[:200],
                            positional=len(call.args),
                            keywords=tuple(sorted(k.arg for k in call.keywords if k.arg))[:32],
                            line=node.lineno,
                        )
                    )
        return FileFacts(
            side=self.side,
            path=self.path,
            fingerprint=self.fingerprint,
            mode=mode,
            language="python",
            status="partial" if self.gaps else "parsed",
            producer=producer,
            declarations=tuple(self.declarations),
            imports=tuple(imports[:512]),
            module_calls=tuple(module_calls),
            operations=tuple(sorted(operations))[:64],
            gaps=tuple(self.gaps),
        )


# ------------------------------------------------------------------ TypeScript / JavaScript

_TS_CALLABLE = {
    "function_declaration": "function",
    "generator_function_declaration": "function",
    "method_definition": "method",
}
_TS_TYPES = {
    "class_declaration": "class",
    "abstract_class_declaration": "class",
    "interface_declaration": "interface",
    "type_alias_declaration": "type_alias",
    "enum_declaration": "enum",
}
_TS_IDENTIFIERS = {
    "identifier",
    "property_identifier",
    "type_identifier",
    "shorthand_property_identifier",
}
_TS_LITERALS = {"string", "number", "template_string", "true", "false", "null", "regex"}
_TS_FUNCTION_VALUES = {"arrow_function", "function_expression", "function", "generator_function"}


class _ScriptFile:
    def __init__(
        self,
        path: str,
        side: Side,
        data: bytes,
        fingerprint: str,
        language: Literal["typescript", "javascript"],
        tree: Any,
    ) -> None:
        self.path = path
        self.side = side
        self.data = data
        self.fingerprint = fingerprint
        self.language: Literal["typescript", "javascript"] = language
        self.tree = tree
        self.declarations: list[Declaration] = []
        self.gaps: list[str] = []

    @staticmethod
    def _text(node: Any) -> str:
        raw = node.text if node is not None else b""
        return raw.decode("utf-8", errors="replace") if isinstance(raw, bytes) else ""

    def _walk(self, node: Any) -> Iterator[Any]:
        stack = [node]
        while stack:
            current = stack.pop()
            yield current
            stack.extend(reversed(current.children))

    def _callee(self, node: Any) -> str | None:
        if node is None:
            return None
        if node.type in _TS_IDENTIFIERS:
            return self._text(node)
        if node.type == "member_expression":
            inner = self._callee(node.child_by_field_name("object"))
            prop = self._text(node.child_by_field_name("property"))
            return f"{inner}.{prop}" if inner else prop
        return None

    def features(self, node: Any, name_node: Any) -> dict[str, Any]:
        types: list[str] = []
        syntax: list[str] = []
        identifiers: list[str] = []
        literals: list[str] = []
        calls: list[CallSite] = []
        raises: list[str] = []
        guards: list[str] = []
        for item in self._walk(node):
            kind = item.type
            types.append(kind)
            if name_node is not None and item.id == name_node.id:
                syntax.append(kind + ":_")
                continue
            leaf = item.child_count == 0
            syntax.append(kind + (":" + self._text(item) if leaf else ""))
            if kind in _TS_IDENTIFIERS:
                identifiers.append(self._text(item))
            elif kind in _TS_LITERALS:
                literals.append(self._text(item)[:_TEXT])
            elif kind == "call_expression":
                name = self._callee(item.child_by_field_name("function"))
                arguments = item.child_by_field_name("arguments")
                named = list(arguments.named_children) if arguments is not None else []
                if name and len(calls) < 256:
                    calls.append(
                        CallSite(
                            name=name[:200],
                            positional=sum(1 for arg in named if arg.type != "spread_element"),
                            star=any(arg.type == "spread_element" for arg in named),
                            line=item.start_point[0] + 1,
                        )
                    )
            elif kind == "throw_statement":
                target = next((child for child in item.named_children), None)
                if target is not None and target.type == "new_expression":
                    raises.append(
                        self._callee(target.child_by_field_name("constructor")) or "expression"
                    )
                else:
                    raises.append("expression")
            elif kind == "if_statement":
                consequence = item.child_by_field_name("consequence")
                if consequence is not None and any(
                    child.type in {"throw_statement", "return_statement"}
                    for child in self._walk(consequence)
                ):
                    condition = re.sub(
                        r"\s+", " ", self._text(item.child_by_field_name("condition"))
                    )
                    guards.append(review_digest(condition, domain="review-guard.v1"))
        return {
            "types": types,
            "syntax": syntax,
            "identifiers": sorted(set(identifiers)),
            "literals": literals,
            "calls": calls,
            "raises": sorted(set(raises)),
            "guards": sorted(set(guards)),
        }

    def _parameters(self, node: Any) -> tuple[Parameter, ...] | None:
        params = node.child_by_field_name("parameters")
        if params is None:
            value = node.child_by_field_name("parameter")
            if value is not None:
                return (Parameter(name=self._text(value)[:200], kind="positional", required=True),)
            return None
        result: list[Parameter] = []
        for item in params.named_children:
            kind = item.type
            text = self._text(item.child_by_field_name("pattern") or item)[:200]
            if kind in {"rest_pattern"} or text.startswith("..."):
                result.append(
                    Parameter(
                        name=text.lstrip(".")[:200] or "rest", kind="var_positional", required=False
                    )
                )
            elif kind in {"optional_parameter", "assignment_pattern"} or (
                item.child_by_field_name("value") is not None
            ):
                result.append(
                    Parameter(
                        name=text.split("=")[0].strip()[:200] or "param",
                        kind="positional",
                        required=False,
                    )
                )
            elif kind in {"required_parameter", "identifier", "object_pattern", "array_pattern"}:
                result.append(
                    Parameter(name=text[:200] or "param", kind="positional", required=True)
                )
        return tuple(result)

    def _declare(
        self,
        node: Any,
        name_node: Any,
        kind: str,
        role: Literal["callable", "type", "value"],
        parent: str | None,
        exported: bool,
        function: Any = None,
    ) -> Declaration | None:
        if len(self.declarations) >= _MAX_DECLARATIONS:
            if "REVIEW_DECLARATION_LIMIT" not in self.gaps:
                self.gaps.append("REVIEW_DECLARATION_LIMIT")
            return None
        name = self._text(name_node) if name_node is not None else "default"
        qualified = f"{parent}.{name}" if parent else name
        features = self.features(node, name_node)
        target = function if function is not None else node
        returns_node = target.child_by_field_name("return_type")
        value = None
        if role == "value":
            value_node = node.child_by_field_name("value")
            value = self._text(value_node)[:400] if value_node is not None else None
        declaration = Declaration(
            key=review_digest(
                [self.side, self.path, qualified, kind, node.start_byte],
                domain="review-declaration.v1",
            ),
            side=self.side,
            path=self.path,
            file_fingerprint=self.fingerprint,
            language=self.language,
            name=name[:300],
            qualified_name=qualified[:600],
            kind=kind,
            role=role,
            parent=parent,
            exported=exported,
            start=node.start_byte,
            end=max(node.end_byte, node.start_byte + 1),
            line=node.start_point[0] + 1,
            end_line=node.end_point[0] + 1,
            parameters=self._parameters(target) if role == "callable" else None,
            returns=self._text(returns_node).lstrip(":").strip()[:400] if returns_node else None,
            exact_digest=_sha(self.data[node.start_byte : node.end_byte]),
            syntax_digest=review_digest(features["syntax"], domain="review-syntax.v1"),
            shingles=shingles(features["types"]),
            identifiers=_bounded(features["identifiers"]),
            literals=_bounded(features["literals"]),
            calls=tuple(features["calls"]),
            raises=_bounded(features["raises"], 64),
            guards=tuple(features["guards"][:64]),
            decorators=(),
            value=value,
        )
        self.declarations.append(declaration)
        return declaration

    def _class_body(self, node: Any, parent: str, exported: bool) -> None:
        body = node.child_by_field_name("body")
        if body is None:
            return
        for item in body.named_children:
            if item.type == "method_definition":
                self._declare(
                    item, item.child_by_field_name("name"), "method", "callable", parent, exported
                )
            elif item.type in {"public_field_definition", "field_definition"}:
                value = item.child_by_field_name("value")
                function = (
                    value if value is not None and value.type in _TS_FUNCTION_VALUES else None
                )
                self._declare(
                    item,
                    item.child_by_field_name("name") or item.child_by_field_name("property"),
                    "method" if function is not None else "field",
                    "callable" if function is not None else "value",
                    parent,
                    exported,
                    function,
                )

    def _statement(self, node: Any, exported: bool) -> None:
        kind = node.type
        if kind == "export_statement":
            inner = node.child_by_field_name("declaration")
            if inner is not None:
                self._statement(inner, True)
            return
        if kind in _TS_CALLABLE:
            self._declare(
                node,
                node.child_by_field_name("name"),
                _TS_CALLABLE[kind],
                "callable",
                None,
                exported,
            )
        elif kind in _TS_TYPES:
            declaration = self._declare(
                node, node.child_by_field_name("name"), _TS_TYPES[kind], "type", None, exported
            )
            if kind in {"class_declaration", "abstract_class_declaration"} and declaration:
                self._class_body(node, declaration.qualified_name, exported)
        elif kind in {"lexical_declaration", "variable_declaration"}:
            for item in node.named_children:
                if item.type != "variable_declarator":
                    continue
                value = item.child_by_field_name("value")
                name = item.child_by_field_name("name")
                if name is None or name.type != "identifier":
                    continue
                if value is not None and value.type in _TS_FUNCTION_VALUES:
                    self._declare(item, name, "function", "callable", None, exported, value)
                elif self._text(name).isupper():
                    self._declare(item, name, "constant", "value", None, exported)

    def facts(self, mode: str | None, producer: str) -> FileFacts:
        root = self.tree.root_node
        imports: list[ImportFact] = []
        operations: set[str] = set()
        for node in root.named_children:
            if node.type == "import_statement":
                source = node.child_by_field_name("source")
                module = self._text(source).strip("'\"`")[:1024] if source else ""
                names = [self._text(item) for item in self._walk(node) if item.type == "identifier"]
                imports.append(
                    ImportFact(
                        module=module, names=_bounded(names, 128), line=node.start_point[0] + 1
                    )
                )
            else:
                self._statement(node, False)
        if root.has_error:
            self.gaps.append("REVIEW_SYNTAX_RECOVERED")
        for item in self._walk(root):
            if item.type in {"string", "template_string"} and _DROP_SQL.search(self._text(item)):
                operations.add("execute_drop_sql")
        return FileFacts(
            side=self.side,
            path=self.path,
            fingerprint=self.fingerprint,
            mode=mode,
            language=self.language,
            status="partial" if self.gaps else "parsed",
            producer=producer,
            declarations=tuple(self.declarations),
            imports=tuple(imports[:512]),
            operations=tuple(sorted(operations)),
            gaps=tuple(self.gaps),
        )


# ------------------------------------------------------------------ parser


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
        fingerprint = _sha(data)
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
                return _PythonFile(path, side, data, fingerprint).facts(mode, self.producer)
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
            script = _ScriptFile(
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
