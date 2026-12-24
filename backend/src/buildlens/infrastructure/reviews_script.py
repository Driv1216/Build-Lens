"""TypeScript and JavaScript facts for one review, from the pinned Tree-sitter grammars.

Scopes are approximated in the safe direction: any name a function binds anywhere, as a parameter,
variable, class or caught error, hides the module-level name in the whole function. A hidden name is
reported as unknown, never as a use of the module's own name.

CommonJS exports are assigned at run time, so a module that uses them never proves that a name is
absent.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from typing import Any, Literal

from buildlens.domain.reviews import (
    BoundName,
    CallSite,
    Declaration,
    ExportFact,
    FileFacts,
    GuardFact,
    ImportFact,
    ModuleFacts,
    NameUse,
    Parameter,
    TypeFacts,
    review_digest,
)
from buildlens.infrastructure.reviews_syntax import (
    DOTTED,
    DROP_SQL,
    MAX_BOUND,
    MAX_CALLS,
    MAX_DECLARATIONS,
    MAX_MODULE_CALLS,
    MAX_STRINGS,
    MAX_USES,
    Atom,
    Side,
    all_of,
    any_of,
    atom,
    bounded,
    recorded,
    sha,
    shingles,
    topic_of,
)

_CALLABLE = {
    "function_declaration": "function",
    "generator_function_declaration": "function",
    "method_definition": "method",
}
_TYPES = {
    "class_declaration": "class",
    "abstract_class_declaration": "class",
    "interface_declaration": "interface",
    "type_alias_declaration": "type_alias",
    "enum_declaration": "enum",
}
_IDENTIFIERS = {
    "identifier",
    "property_identifier",
    "type_identifier",
    "shorthand_property_identifier",
}
_BINDERS = {"identifier", "shorthand_property_identifier_pattern", "type_identifier"}
_LITERALS = {"string", "number", "template_string", "true", "false", "null", "regex"}
_FUNCTION_VALUES = {"arrow_function", "function_expression", "function", "generator_function"}
_FUNCTIONS = {*_CALLABLE, *_FUNCTION_VALUES}


class ScriptFile:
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
        self.imports: list[ImportFact] = []
        self.exports: list[ExportFact] = []
        self.opaque: set[str] = set()
        self.uses: dict[tuple[str, str | None, bool], NameUse] = {}
        self.calls: dict[int, list[CallSite]] = {}
        self.strings: set[str] = set()
        self.owners: dict[int, str] = {}
        """Syntax node that starts a declaration -> its qualified name."""

    # -------------------------------------------------------------- tree helpers

    @staticmethod
    def text(node: Any) -> str:
        raw = node.text if node is not None else b""
        return raw.decode("utf-8", errors="replace") if isinstance(raw, bytes) else ""

    @staticmethod
    def walk(node: Any, stop: frozenset[str] | set[str] = frozenset()) -> Iterator[Any]:
        """Preorder. Nodes of a type in ``stop`` are yielded but not entered."""
        stack = [node]
        while stack:
            current = stack.pop()
            yield current
            if current.type not in stop or current is node:
                stack.extend(reversed(current.children))

    def _callee(self, node: Any) -> str | None:
        if node is None:
            return None
        if node.type in _IDENTIFIERS or node.type in {"this", "super"}:
            return self.text(node)
        if node.type in {"parenthesized_expression", "non_null_expression"}:
            return self._callee(next(iter(node.named_children), None))
        if node.type == "member_expression":
            inner = self._callee(node.child_by_field_name("object"))
            prop = self.text(node.child_by_field_name("property"))
            return f"{inner}.{prop}" if inner else prop
        return None

    def _chain(self, node: Any) -> str | None:
        """``a.b.c`` rooted at an identifier or ``this``; ``None`` when any part is computed."""
        parts: list[str] = []
        while node is not None and node.type == "member_expression":
            parts.append(self.text(node.child_by_field_name("property")))
            node = node.child_by_field_name("object")
        if node is None or node.type not in {"identifier", "this"}:
            return None
        return ".".join([self.text(node), *reversed(parts)])

    @staticmethod
    def _string(node: Any) -> str:
        return ScriptFile.text(node).strip("'\"`")[:1024] if node is not None else ""

    def gap(self, code: str) -> None:
        if code not in self.gaps:
            self.gaps.append(code)

    # -------------------------------------------------------------- scopes and uses

    def _binders(self, pattern: Any) -> set[str]:
        """Names a parameter list or destructuring pattern binds (default values included, which
        can only hide more)."""
        return {self.text(item) for item in self.walk(pattern) if item.type in _BINDERS}

    def _bound(self, node: Any, body: Any) -> set[str]:
        names: set[str] = set()
        for field in ("parameters", "parameter"):
            item = node.child_by_field_name(field)
            if item is not None:
                names |= self._binders(item)
        if body is not None:
            names |= self._bound_in(body)
        return names

    def _bound_in(self, body: Any) -> set[str]:
        names: set[str] = set()
        for item in self.walk(body, _FUNCTIONS | {"class_body"}):
            if item.type == "variable_declarator":
                names |= self._binders(item.child_by_field_name("name"))
            elif item.type in {"for_in_statement", "catch_clause"}:
                for field in ("left", "parameter"):
                    value = item.child_by_field_name(field)
                    if value is not None:
                        names |= self._binders(value)
            elif item is not body and (item.type in _CALLABLE or item.type in _TYPES):
                name = item.child_by_field_name("name")
                if name is not None and item.type != "method_definition":
                    names.add(self.text(name))
        return names

    def _use(self, name: str, line: int, within: str | None, guarded: bool) -> None:
        key = (name[:400], within, guarded)
        if key in self.uses:
            return
        if len(self.uses) >= MAX_USES:
            self.gap("REVIEW_NAME_USE_LIMIT")
            return
        self.uses[key] = NameUse(name=key[0], line=line, within=within, guarded=guarded)

    def _visit(
        self, root: Any, scopes: list[set[str]], within: str | None, holder: int, guarded: bool
    ) -> None:
        stack: list[tuple[Any, list[set[str]], str | None, int, bool]] = [
            (root, scopes, within, holder, guarded)
        ]
        while stack:
            node, scopes, within, holder, guarded = stack.pop()
            kind = node.type
            if node.id in self.owners:
                within, holder = self.owners[node.id], node.id
            if kind == "import_statement" or (
                kind == "export_statement" and node.child_by_field_name("source") is not None
            ):
                continue
            if kind == "export_specifier":
                name_node = node.child_by_field_name("name")
                if name_node is not None:
                    stack.append((name_node, scopes, within, holder, guarded))
                continue
            if kind in _FUNCTIONS:
                body = node.child_by_field_name("body")
                scopes = [*scopes, self._bound(node, body)]
            elif kind == "try_statement" and node.child_by_field_name("handler") is not None:
                guarded = True
            elif kind in {"type_annotation", "type_arguments", "type_parameters"}:
                guarded = True
            if kind in {"call_expression", "new_expression"}:
                self._call(node, scopes, holder)
            if kind == "member_expression":
                chain = self._chain(node)
                if chain is not None:
                    root_name = chain.split(".")[0]
                    if root_name != "this" and not any(root_name in names for names in scopes):
                        self._use(chain, node.start_point[0] + 1, within, guarded)
                    continue
            elif kind in {"identifier", "type_identifier", "shorthand_property_identifier"}:
                name = self.text(node)
                if not any(name in names for names in scopes):
                    self._use(
                        name,
                        node.start_point[0] + 1,
                        within,
                        guarded or kind == "type_identifier",
                    )
            elif kind == "string" and len(self.strings) < MAX_STRINGS:
                value = self._string(node)
                if len(value) <= 200 and DOTTED.match(value):
                    self.strings.add(value)
            stack.extend(
                (child, scopes, within, holder, guarded) for child in reversed(node.children)
            )

    def _call(self, node: Any, scopes: list[set[str]], holder: int) -> None:
        target = node.child_by_field_name(
            "function" if node.type == "call_expression" else "constructor"
        )
        name = self._callee(target)
        if not name:
            if target is not None and target.type == "import":
                self._dynamic_import(node)
            return
        arguments = node.child_by_field_name("arguments")
        named = (
            [item for item in arguments.named_children if item.type != "comment"]
            if arguments is not None and arguments.type == "arguments"
            else []
        )
        chain = self._chain(target)
        root = chain.split(".")[0] if chain else ""
        sites = self.calls.setdefault(holder, [])
        if len(sites) >= (MAX_CALLS if holder else MAX_MODULE_CALLS):
            self.gap("REVIEW_CALL_LIMIT")
            return
        sites.append(
            CallSite(
                name=name[:200],
                positional=sum(1 for arg in named if arg.type != "spread_element"),
                star=any(arg.type == "spread_element" for arg in named)
                or (arguments is not None and arguments.type != "arguments"),
                line=node.start_point[0] + 1,
                column=node.start_point[1],
                shadowed=chain is None
                or (root != "this" and any(root in names for names in scopes)),
            )
        )
        if name == "require" and named and named[0].type == "string":
            self._require(node, self._string(named[0]))

    def _dynamic_import(self, node: Any) -> None:
        arguments = node.child_by_field_name("arguments")
        first = next(iter(arguments.named_children), None) if arguments is not None else None
        if first is not None and first.type == "string":
            self.imports.append(
                ImportFact(
                    module=self._string(first),
                    line=node.start_point[0] + 1,
                    condition="guarded",
                )
            )

    def _require(self, node: Any, module: str) -> None:
        parent = node.parent
        bound: tuple[BoundName, ...] = ()
        if parent is not None and parent.type == "variable_declarator":
            target = parent.child_by_field_name("name")
            if target is not None and target.type == "identifier":
                bound = (BoundName(local=self.text(target)[:200]),)
            elif target is not None:
                bound = tuple(
                    BoundName(local=name[:200], name=name[:200])
                    for name in sorted(self._binders(target))
                )[:128]
        self.imports.append(
            ImportFact(
                module=module,
                line=node.start_point[0] + 1,
                bound=bound,
                condition="guarded",
            )
        )

    # -------------------------------------------------------------- checks

    def _rejections(self, node: Any, holds: bool) -> list[Atom]:
        if node.type == "parenthesized_expression":
            inner = next(iter(node.named_children), None)
            return self._rejections(inner, holds) if inner is not None else []
        if node.type == "unary_expression" and self.text(node.children[0]) == "!":
            return self._rejections(node.child_by_field_name("argument"), not holds)
        if node.type == "binary_expression":
            operator = self.text(node.child_by_field_name("operator"))
            if operator in {"||", "&&"}:
                groups = [
                    self._rejections(node.child_by_field_name(side), holds)
                    for side in ("left", "right")
                ]
                return any_of(groups) if (operator == "||") is holds else all_of(groups)
        return [frozenset({atom(re.sub(r"\s+", " ", self.text(node)), holds)})]

    def _checks(self, node: Any) -> list[GuardFact]:
        found: list[GuardFact] = []
        for item in self.walk(node):
            if item.type != "if_statement":
                continue
            condition = item.child_by_field_name("condition")
            consequence = item.child_by_field_name("consequence")
            if condition is None or consequence is None:
                continue
            stops = [
                child
                for child in self.walk(consequence, _FUNCTIONS)
                if child.type in {"throw_statement", "return_statement"}
            ]
            if not stops:
                continue
            topic = topic_of([self.text(condition), *(self.text(stop)[:200] for stop in stops)])
            if topic and (topic == "authorization" or stops[0].type == "throw_statement"):
                atoms = recorded(self._rejections(condition, True))
                found.append(GuardFact(topic=topic, atoms=atoms, line=item.start_point[0] + 1))
        return found[:64]

    # -------------------------------------------------------------- declarations

    def _features(self, node: Any, name_node: Any) -> dict[str, Any]:
        types: list[str] = []
        syntax: list[str] = []
        identifiers: set[str] = set()
        literals: list[str] = []
        raises: set[str] = set()
        size = 0
        for item in self.walk(node):
            kind = item.type
            if kind == "comment":
                continue
            types.append(kind)
            size += item.is_named
            if name_node is not None and item.id == name_node.id:
                syntax.append(kind + ":_")
                continue
            syntax.append(kind + (":" + self.text(item) if item.child_count == 0 else ""))
            if kind in _IDENTIFIERS:
                identifiers.add(self.text(item))
            elif kind in _LITERALS:
                literals.append(self.text(item)[:100])
            elif kind == "throw_statement":
                target = next((child for child in item.named_children), None)
                if target is not None and target.type == "new_expression":
                    target = target.child_by_field_name("constructor")
                    raises.add(self._callee(target) or "expression")
                else:
                    raises.add("expression")
        return {
            "types": types,
            "syntax": syntax,
            "identifiers": sorted(identifiers),
            "literals": literals,
            "raises": sorted(raises),
            "size": size,
        }

    def _parameters(self, node: Any) -> tuple[Parameter, ...] | None:
        params = node.child_by_field_name("parameters")
        if params is None:
            value = node.child_by_field_name("parameter")
            if value is not None:
                return (Parameter(name=self.text(value)[:200], kind="positional", required=True),)
            return None
        result: list[Parameter] = []
        for item in params.named_children:
            kind = item.type
            text = self.text(item.child_by_field_name("pattern") or item)[:200]
            if kind == "rest_pattern" or text.startswith("..."):
                name = text.lstrip(".")[:200] or "rest"
                result.append(Parameter(name=name, kind="var_positional", required=False))
            elif kind in {"optional_parameter", "assignment_pattern"} or (
                item.child_by_field_name("value") is not None
            ):
                name = text.split("=")[0].strip()[:200] or "param"
                result.append(Parameter(name=name, kind="positional", required=False))
            elif kind in {"required_parameter", "identifier", "object_pattern", "array_pattern"}:
                if text != "this":
                    result.append(Parameter(name=text or "param", kind="positional", required=True))
        return tuple(result)

    def _bases(self, node: Any) -> tuple[str, ...]:
        found: list[str] = []
        for item in node.children:
            if item.type == "class_heritage":
                text = re.sub(r"<[^<>]*>", "", self.text(item))
                match = re.match(r"extends\s+([\w$.]+)", text)
                found.append(match.group(1)[:200] if match else "expression")
        return tuple(found[:32])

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
        if len(self.declarations) >= MAX_DECLARATIONS:
            self.gap("REVIEW_DECLARATION_LIMIT")
            return None
        name = self.text(name_node) if name_node is not None else "default"
        qualified = f"{parent}.{name}" if parent else name
        features = self._features(node, name_node)
        target = function if function is not None else node
        returns = target.child_by_field_name("return_type")
        value = node.child_by_field_name("value") if role == "value" else None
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
            returns=self.text(returns).lstrip(":").strip()[:400] if returns else None,
            exact_digest=sha(self.data[node.start_byte : node.end_byte]),
            syntax_digest=review_digest(features["syntax"], domain="review-syntax.v1"),
            shingles=shingles(features["types"]),
            identifiers=bounded(features["identifiers"]),
            literals=bounded(features["literals"]),
            calls=tuple(self.calls.get(node.id, ())) if role != "value" else (),
            raises=bounded(features["raises"], 64),
            value=self.text(value)[:400] if value is not None else None,
            size=max(1, features["size"]),
            checks=tuple(self._checks(node)) if role == "callable" else (),
            type_facts=TypeFacts(bases=self._bases(node), opaque=True) if kind == "class" else None,
        )
        self.declarations.append(declaration)
        return declaration

    def _plan(self, node: Any, exported: bool) -> list[tuple[Any, ...]]:
        """Arguments of ``_declare`` for one top-level statement, in source order."""
        kind = node.type
        if kind == "export_statement":
            inner = node.child_by_field_name("declaration") or node.child_by_field_name("value")
            return self._plan(inner, True) if inner is not None else []
        name = node.child_by_field_name("name")
        if kind in {"ambient_declaration"}:
            return [item for child in node.named_children for item in self._plan(child, exported)]
        if kind in _CALLABLE:
            return [(node, name, _CALLABLE[kind], "callable", None, exported, None)]
        if kind in _TYPES:
            plan = [(node, name, _TYPES[kind], "type", None, exported, None)]
            if _TYPES[kind] == "class":
                plan += self._members(node, self.text(name) if name else "default", exported)
            return plan
        if kind in {"lexical_declaration", "variable_declaration"}:
            result: list[tuple[Any, ...]] = []
            for item in node.named_children:
                target = item.child_by_field_name("name")
                if item.type != "variable_declarator" or target is None:
                    continue
                value = item.child_by_field_name("value")
                if target.type != "identifier":
                    continue
                if value is not None and value.type in _FUNCTION_VALUES:
                    result.append((item, target, "function", "callable", None, exported, value))
                elif self.text(target).isupper():
                    result.append((item, target, "constant", "value", None, exported, None))
            return result
        return []

    def _members(self, node: Any, parent: str, exported: bool) -> list[tuple[Any, ...]]:
        body = node.child_by_field_name("body")
        result: list[tuple[Any, ...]] = []
        for item in body.named_children if body is not None else ():
            if item.type == "method_definition":
                name = item.child_by_field_name("name")
                result.append((item, name, "method", "callable", parent, exported, None))
            elif item.type in {"public_field_definition", "field_definition"}:
                value = item.child_by_field_name("value")
                function = value if value is not None and value.type in _FUNCTION_VALUES else None
                name = item.child_by_field_name("name") or item.child_by_field_name("property")
                kind = "method" if function is not None else "field"
                role = "callable" if function is not None else "value"
                result.append((item, name, kind, role, parent, exported, function))
        return result

    # -------------------------------------------------------------- modules

    def _import(self, node: Any) -> None:
        source = node.child_by_field_name("source")
        whole = any(child.type == "type" for child in node.children)
        bound: list[BoundName] = []
        typed: list[BoundName] = []
        clause = next((item for item in node.named_children if item.type == "import_clause"), None)
        for item in clause.named_children if clause is not None else ():
            if item.type == "identifier":
                bound.append(BoundName(local=self.text(item)[:200], name="default"))
            elif item.type == "namespace_import":
                local = next(iter(item.named_children), None)
                bound.append(BoundName(local=self.text(local)[:200]))
            elif item.type == "named_imports":
                for spec in item.named_children:
                    if spec.type != "import_specifier":
                        continue
                    name = self._string(spec.child_by_field_name("name"))[:200]
                    alias = spec.child_by_field_name("alias")
                    entry = BoundName(local=self.text(alias)[:200] if alias else name, name=name)
                    only = any(child.type == "type" for child in spec.children)
                    (typed if only else bound).append(entry)
        module = self._string(source)
        line = node.start_point[0] + 1
        for names, type_only in ((bound, whole), (typed, True)):
            if names or names is bound:
                self.imports.append(
                    ImportFact(
                        module=module,
                        names=tuple(item.name for item in names if item.name)[:128],
                        line=line,
                        bound=tuple(names[:128]),
                        condition="type_only" if type_only else None,
                    )
                )

    def _export(self, node: Any) -> None:
        source = node.child_by_field_name("source")
        module = self._string(source) if source is not None else None
        tokens = {child.type for child in node.children}
        inner = node.child_by_field_name("declaration")
        value = node.child_by_field_name("value")
        if "default" in tokens:
            target = inner or value
            name = target.child_by_field_name("name") if target is not None else None
            local = self.text(
                target if target is not None and target.type == "identifier" else name
            )
            self._exported("default", "default", local or None)
            return
        if "=" in tokens:
            self._exported("commonjs", "export=", None)
            return
        for item in node.named_children:
            if item.type == "namespace_export":
                name = self._string(next(iter(item.named_children), None))
                self._exported("reexport_all", name, None, module)
                return
            if item.type == "export_clause":
                for spec in item.named_children:
                    if spec.type != "export_specifier":
                        continue
                    name = self._string(spec.child_by_field_name("name"))
                    alias = spec.child_by_field_name("alias")
                    public = self._string(alias) if alias else name
                    if module:
                        self._exported("reexport", public, name, module)
                    else:
                        self._exported("named", public, name)
                return
        if "*" in tokens:
            self._exported("reexport_all", "*", None, module)
            return
        if inner is None:
            return
        name = inner.child_by_field_name("name")
        if name is not None:
            self._exported("named", self.text(name), self.text(name))
        for item in inner.named_children:
            if item.type == "variable_declarator":
                for local in sorted(self._binders(item.child_by_field_name("name"))):
                    self._exported("named", local, local)

    def _exported(
        self,
        kind: Literal["named", "default", "reexport", "reexport_all", "commonjs"],
        name: str,
        local: str | None,
        source: str | None = None,
    ) -> None:
        if len(self.exports) >= 1024:
            self.opaque.add("EXPORT_LIMIT")
            return
        self.exports.append(
            ExportFact(
                kind=kind, name=name[:200], local=local[:200] if local else None, source=source
            )
        )

    def _commonjs(self, root: Any) -> None:
        for item in self.walk(root):
            if item.type != "assignment_expression":
                continue
            left = self._chain(item.child_by_field_name("left")) or ""
            right = item.child_by_field_name("right")
            local = self.text(right) if right is not None and right.type == "identifier" else None
            if left == "module.exports":
                self._exported("commonjs", "module.exports", local)
                if right is not None and right.type == "object":
                    for entry in right.named_children:
                        if entry.type == "shorthand_property_identifier":
                            self._exported("commonjs", self.text(entry), self.text(entry))
                self.opaque.add("COMMONJS")
            elif left.startswith(("exports.", "module.exports.")):
                self._exported("commonjs", left.rsplit(".", 1)[-1], local)
                self.opaque.add("COMMONJS")

    def facts(self, mode: str | None, producer: str) -> FileFacts:
        root = self.tree.root_node
        plan: list[tuple[Any, ...]] = []
        for node in root.named_children:
            if node.type == "import_statement":
                self._import(node)
                continue
            if node.type == "export_statement":
                self._export(node)
            plan += self._plan(node, False)
        for node, name, _, role, parent, *_ in plan:
            if role != "value":
                label = self.text(name) if name is not None else "default"
                self.owners[node.id] = (f"{parent}.{label}" if parent else label)[:600]
        self._visit(root, [], None, 0, False)
        self._commonjs(root)
        for arguments in plan:
            self._declare(*arguments)
        public = {item.local for item in self.exports if item.local and not item.source}
        if public:
            self.declarations = [
                item.model_copy(update={"exported": True})
                if item.qualified_name.split(".")[0] in public
                else item
                for item in self.declarations
            ]
        if root.has_error:
            self.gap("REVIEW_SYNTAX_RECOVERED")
        if len(self.imports) > 512:
            self.gap("REVIEW_IMPORT_LIMIT")
        bound = sorted(self._bound_in(root))
        if len(bound) > MAX_BOUND:
            self.opaque.add("BOUND_NAME_LIMIT")
        sql = any(
            item.type in {"string", "template_string"} and DROP_SQL.search(self.text(item))
            for item in self.walk(root)
        )
        return FileFacts(
            side=self.side,
            path=self.path,
            fingerprint=self.fingerprint,
            mode=mode,
            language=self.language,
            status="partial" if self.gaps else "parsed",
            producer=producer,
            declarations=tuple(self.declarations),
            imports=tuple(self.imports[:512]),
            module_calls=tuple(self.calls.get(0, ())),
            operations=("execute_drop_sql",) if sql else (),
            gaps=tuple(self.gaps),
            module_facts=ModuleFacts(
                bound=tuple(name[:200] for name in bound[:MAX_BOUND]),
                exports=tuple(self.exports),
                uses=tuple(self.uses.values()),
                strings=tuple(sorted(self.strings)),
                opaque=tuple(sorted(self.opaque))[:8],
            ),
        )
