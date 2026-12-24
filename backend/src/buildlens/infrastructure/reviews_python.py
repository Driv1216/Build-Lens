"""Python facts for one review: declarations, name scopes, checks and migration operations.

Uses the standard ``ast`` parser in process; nothing is imported or evaluated. Byte spans follow
``ast`` UTF-8 column offsets.

Name scopes follow the language: a name read inside a function belongs to the module only when no
enclosing function binds it. That is what lets a review say that a name no longer exists. Whatever
can add names at run time (a module ``__getattr__``, ``globals()``, ``exec``) is recorded as
opaque, and an opaque module never proves an absence.
"""

from __future__ import annotations

import ast
import builtins
from collections.abc import Iterable, Iterator
from typing import Any, Literal

from buildlens.domain.reviews import (
    BoundName,
    CallSite,
    Declaration,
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
    Topic,
    all_of,
    any_of,
    atom,
    bounded,
    recorded,
    sha,
    shingles,
    topic_of,
)

_BUILTINS = frozenset(dir(builtins)) | {
    "__file__",
    "__name__",
    "__doc__",
    "__package__",
    "__path__",
    "__spec__",
    "__loader__",
    "__builtins__",
    "__annotations__",
    "__class__",
    "__module__",
    "__qualname__",
}
_FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)
_SCOPES = (*_FUNCTIONS, ast.ClassDef, ast.Lambda)
_COMPREHENSIONS = (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)
_CONTAINERS = (ast.If, ast.Try, ast.TryStar, ast.With, ast.AsyncWith)
_HANDLED = {
    "AttributeError",
    "BaseException",
    "Exception",
    "ImportError",
    "ModuleNotFoundError",
    "NameError",
}
_PLAIN_CLASS_DECORATORS = {"dataclass", "final", "runtime_checkable", "total_ordering"}
_NAMESPACE_CALLS = {"globals", "exec", "vars"}
_DROPS = {"drop_table", "drop_column", "drop_constraint", "rename_table"}
_CHECK_VERBS = ("require", "check", "ensure", "validate", "verify", "assert_", "authorize", "deny")
_NEGATED: dict[type[ast.cmpop], type[ast.cmpop]] = {
    ast.IsNot: ast.Is,
    ast.NotEq: ast.Eq,
    ast.NotIn: ast.In,
    ast.GtE: ast.Lt,
    ast.LtE: ast.Gt,
}


def walk(node: ast.AST) -> Iterator[ast.AST]:
    yield node
    for child in ast.iter_child_nodes(node):
        yield from walk(child)


def dotted(node: ast.AST) -> str | None:
    """The written name of a call target or base; a call in the middle is dropped from it."""
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        inner = dotted(node.value)
        return f"{inner}.{node.attr}" if inner else node.attr
    if isinstance(node, ast.Call):
        return dotted(node.func)
    if isinstance(node, ast.Subscript):
        return dotted(node.value)
    return None


def _chain(node: ast.AST) -> tuple[str, ast.Name] | None:
    """``a.b.c`` rooted at a plain name, or ``None`` when any part is computed."""
    parts: list[str] = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if not isinstance(node, ast.Name):
        return None
    return ".".join([node.id, *reversed(parts)]), node


def _statements(body: Iterable[ast.stmt]) -> Iterator[ast.stmt]:
    """Statements that run in the same scope, looking inside ``if``, ``try`` and ``with``."""
    for node in body:
        yield node
        if isinstance(node, _CONTAINERS):
            yield from _statements(node.body)
            yield from _statements(getattr(node, "orelse", []))
            yield from _statements(getattr(node, "finalbody", []))
            for handler in getattr(node, "handlers", []):
                yield from _statements(handler.body)


class _Bound(ast.NodeVisitor):
    """Names bound in one scope, not in the scopes nested inside it."""

    def __init__(self) -> None:
        self.names: set[str] = set()
        self.imported: set[str] = set()
        self.outer: set[str] = set()

    def _inner(self, node: ast.AST) -> None:
        name = getattr(node, "name", None)
        if isinstance(name, str):
            self.names.add(name)
        for item in [
            *getattr(node, "decorator_list", []),
            *getattr(node, "bases", []),
            *[keyword.value for keyword in getattr(node, "keywords", [])],
        ]:
            self.visit(item)

    visit_FunctionDef = visit_AsyncFunctionDef = visit_ClassDef = visit_Lambda = _inner

    def _comprehension(self, node: ast.AST) -> None:
        for item in walk(node):
            if isinstance(item, ast.NamedExpr):
                self.names.add(item.target.id)

    visit_ListComp = visit_SetComp = visit_DictComp = visit_GeneratorExp = _comprehension

    def visit_Name(self, node: ast.Name) -> None:
        if isinstance(node.ctx, ast.Store | ast.Del):
            self.names.add(node.id)

    def visit_ExceptHandler(self, node: ast.ExceptHandler) -> None:
        if node.name:
            self.names.add(node.name)
        self.generic_visit(node)

    def visit_MatchAs(self, node: ast.MatchAs) -> None:
        if node.name:
            self.names.add(node.name)
        self.generic_visit(node)

    def visit_MatchStar(self, node: ast.MatchStar) -> None:
        if node.name:
            self.names.add(node.name)

    def visit_MatchMapping(self, node: ast.MatchMapping) -> None:
        if node.rest:
            self.names.add(node.rest)
        self.generic_visit(node)

    def visit_Global(self, node: ast.Global) -> None:
        self.outer.update(node.names)

    def visit_Nonlocal(self, node: ast.Nonlocal) -> None:
        self.outer.update(node.names)

    def _imports(self, node: ast.Import | ast.ImportFrom) -> None:
        for alias in node.names:
            self.imported.add(alias.asname or alias.name.split(".")[0])

    visit_Import = visit_ImportFrom = _imports


class _Scope:
    def __init__(self, kind: str, names: set[str], imported: set[str]) -> None:
        self.kind = kind
        self.names = names - imported
        self.imported = imported


class _Uses(ast.NodeVisitor):
    """One pass that resolves every name read to its scope and records calls and imports."""

    def __init__(self, file: PythonFile) -> None:
        self.file = file
        self.scopes: list[_Scope] = []
        self.owners: list[str] = []
        self.holders: list[ast.AST] = []
        self.guarded = 0
        self.typing_only = 0

    # -------------------------------------------------------------- scopes

    def _local(self, name: str) -> bool:
        for index, scope in enumerate(reversed(self.scopes)):
            if scope.kind == "module" or (scope.kind == "class" and index):
                continue
            if name in scope.imported:
                return False
            if name in scope.names:
                return True
        return False

    def _enter(self, kind: str, body: Iterable[ast.AST], extra: Iterable[str] = ()) -> None:
        found = _Bound()
        for item in body:
            found.visit(item)
        if kind != "module":
            self.file.assigned_globals |= found.outer & found.names
        self.scopes.append(
            _Scope(kind, (found.names | set(extra)) - found.outer, found.imported - found.outer)
        )

    def _all(self, nodes: Iterable[ast.AST | None]) -> None:
        for node in nodes:
            if node is not None:
                self.visit(node)

    def _annotation(self, nodes: Iterable[ast.AST | None]) -> None:
        self.typing_only += 1
        self._all(nodes)
        self.typing_only -= 1

    @property
    def _within(self) -> str | None:
        return self.owners[-1] if self.owners else None

    # -------------------------------------------------------------- definitions

    def _arguments(self, args: ast.arguments) -> list[str]:
        items = [*args.posonlyargs, *args.args, *args.kwonlyargs]
        items += [item for item in (args.vararg, args.kwarg) if item is not None]
        self._all([*args.defaults, *args.kw_defaults])
        self._annotation(item.annotation for item in items)
        return [item.arg for item in items]

    def _function(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        self._all(node.decorator_list)
        names = self._arguments(node.args)
        self._annotation([node.returns])
        declared = id(node) in self.file.qualified
        if declared:
            self.owners.append(self.file.qualified[id(node)])
            self.holders.append(node)
        self._enter("function", node.body, names)
        self._all(node.body)
        self.scopes.pop()
        if declared:
            self.owners.pop()
            self.holders.pop()

    visit_FunctionDef = visit_AsyncFunctionDef = _function

    def visit_Lambda(self, node: ast.Lambda) -> None:
        names = self._arguments(node.args)
        self._enter("function", [node.body], names)
        self.visit(node.body)
        self.scopes.pop()

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        self._all([*node.decorator_list, *node.bases, *[item.value for item in node.keywords]])
        declared = id(node) in self.file.qualified
        if declared:
            self.owners.append(self.file.qualified[id(node)])
            self.holders.append(node)
        self._enter("class", node.body)
        self._all(node.body)
        self.scopes.pop()
        if declared:
            self.owners.pop()
            self.holders.pop()

    def _comprehension(self, node: Any) -> None:
        self.visit(node.generators[0].iter)
        targets = _Bound()
        for item in node.generators:
            targets.visit(item.target)
        self.scopes.append(_Scope("function", targets.names, set()))
        for index, item in enumerate(node.generators):
            if index:
                self.visit(item.iter)
            self._all([item.target, *item.ifs])
        self._all([node.key, node.value] if isinstance(node, ast.DictComp) else [node.elt])
        self.scopes.pop()

    visit_ListComp = visit_SetComp = visit_DictComp = visit_GeneratorExp = _comprehension

    def visit_AnnAssign(self, node: ast.AnnAssign) -> None:
        self._all([node.target, node.value])
        self._annotation([node.annotation])

    # -------------------------------------------------------------- conditions

    def _try(self, node: ast.Try | ast.TryStar) -> None:
        caught: set[str] = set()
        for handler in node.handlers:
            kinds = handler.type.elts if isinstance(handler.type, ast.Tuple) else [handler.type]
            caught |= {
                (dotted(kind) or "").rsplit(".", 1)[-1] if kind is not None else "Exception"
                for kind in kinds
            }
        handled = bool(caught & _HANDLED)
        self.guarded += handled
        self._all(node.body)
        self.guarded -= handled
        self._all([*node.handlers, *node.orelse, *node.finalbody])

    visit_Try = visit_TryStar = _try

    def visit_If(self, node: ast.If) -> None:
        names = {dotted(item) or "" for item in walk(node.test) if isinstance(item, ast.expr)}
        typing_only = any(name.rsplit(".", 1)[-1] == "TYPE_CHECKING" for name in names)
        probing = bool(names & {"hasattr", "sys.version_info", "sys.platform", "os.name"})
        self.visit(node.test)
        self.typing_only += typing_only
        self.guarded += probing
        self._all(node.body)
        self.typing_only -= typing_only
        self._all(node.orelse)
        self.guarded -= probing

    # -------------------------------------------------------------- reads

    def _use(self, name: str, line: int) -> None:
        self.file.add_use(name, line, self._within, bool(self.guarded or self.typing_only))

    def visit_Name(self, node: ast.Name) -> None:
        if isinstance(node.ctx, ast.Load) and not self._local(node.id):
            self._use(node.id, node.lineno)

    def visit_Attribute(self, node: ast.Attribute) -> None:
        found = _chain(node)
        if found is None:
            self.generic_visit(node)
            return
        name, root = found
        if root.id in {"self", "cls"} and "." in name:
            if isinstance(node.ctx, ast.Load):
                self._use(name, node.lineno)
        elif not self._local(root.id):
            self._use(name, node.lineno)

    def visit_Call(self, node: ast.Call) -> None:
        name = dotted(node.func)
        found = _chain(node.func)
        if name:
            root = found[1].id if found else None
            shadowed = found is None or (root not in {"self", "cls"} and self._local(root or ""))
            self.file.add_call(
                self.holders[-1] if self.holders else None,
                CallSite(
                    name=name[:200],
                    positional=sum(1 for arg in node.args if not isinstance(arg, ast.Starred)),
                    keywords=tuple(sorted(k.arg for k in node.keywords if k.arg))[:32],
                    star=any(isinstance(arg, ast.Starred) for arg in node.args)
                    or any(k.arg is None for k in node.keywords)
                    or len(node.keywords) > 32,
                    line=node.lineno,
                    column=node.col_offset,
                    shadowed=shadowed,
                ),
            )
            tail = name.rsplit(".", 1)[-1]
            if name in _NAMESPACE_CALLS and not (name == "vars" and node.args):
                self.file.opaque.add("DYNAMIC_NAMESPACE")
            if (
                tail in {"getattr", "setattr", "delattr", "hasattr", "object"}
                and len(node.args) > 1
            ):
                value = node.args[1]
                if isinstance(value, ast.Constant) and isinstance(value.value, str):
                    self.file.add_string("*." + value.value)
        self.generic_visit(node)

    def visit_Constant(self, node: ast.Constant) -> None:
        if isinstance(node.value, str) and len(node.value) <= 200 and DOTTED.match(node.value):
            self.file.add_string(node.value)

    # -------------------------------------------------------------- imports

    def _condition(self) -> Literal["guarded", "type_only"] | None:
        return "type_only" if self.typing_only else "guarded" if self.guarded else None

    def visit_Import(self, node: ast.Import) -> None:
        for alias in node.names[:128]:
            self.file.imports.append(
                ImportFact(
                    module=alias.name[:1024],
                    line=node.lineno,
                    bound=(BoundName(local=(alias.asname or alias.name)[:200]),),
                    within=self._within,
                    condition=self._condition(),
                )
            )

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        named = [alias for alias in node.names if alias.name != "*"]
        for start in range(0, max(len(named), 1), 128):
            part = named[start : start + 128]
            self.file.imports.append(
                ImportFact(
                    module=(node.module or "")[:1024],
                    names=tuple(alias.name[:200] for alias in part),
                    level=min(node.level, 64),
                    line=node.lineno,
                    bound=tuple(
                        BoundName(local=(alias.asname or alias.name)[:200], name=alias.name[:200])
                        for alias in part
                    ),
                    star=len(named) < len(node.names),
                    within=self._within,
                    condition=self._condition(),
                )
            )


# ------------------------------------------------------------------ checks


class _Positions(ast.NodeTransformer):
    def __init__(self, names: dict[str, str]) -> None:
        self.names = names

    def visit_Name(self, node: ast.Name) -> ast.Name:
        return ast.Name(id=self.names.get(node.id, node.id), ctx=node.ctx)


def _rejections(node: ast.expr, holds: bool) -> list[Atom]:
    """Alternative reasons for ``node`` to be ``holds``. ``a or b`` gives two, ``a and b`` one."""
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
        return _rejections(node.operand, not holds)
    if isinstance(node, ast.BoolOp):
        groups = [_rejections(item, holds) for item in node.values]
        return any_of(groups) if isinstance(node.op, ast.Or) is holds else all_of(groups)
    if isinstance(node, ast.Compare) and len(node.ops) == 1:
        opposite = _NEGATED.get(type(node.ops[0]))
        if opposite is not None:
            node = ast.Compare(left=node.left, ops=[opposite()], comparators=node.comparators)
            holds = not holds
    return [frozenset({atom(ast.dump(node), holds)})]


def _named(node: ast.AST) -> list[str]:
    found: list[str] = []
    for item in walk(node):
        if isinstance(item, ast.Name):
            found.append(item.id)
        elif isinstance(item, ast.Attribute):
            found.append(item.attr)
        elif isinstance(item, ast.Constant) and item.value in {401, 403, ".."}:
            found.append(str(item.value))
    return found


def _checks(node: ast.AST, parameters: dict[str, str]) -> list[GuardFact]:
    """Conditions that stop the function because of authorization, validation or a path."""

    def fact(topic: Topic, test: ast.expr, holds: bool, line: int) -> GuardFact:
        renamed = _Positions(parameters).visit(ast.parse(ast.unparse(test), mode="eval").body)
        plain = ast.parse(ast.unparse(test), mode="eval").body
        return GuardFact(
            topic=topic,
            atoms=recorded(_rejections(plain, holds)),
            positional=recorded(_rejections(renamed, holds)),
            line=line,
        )

    found: list[GuardFact] = []
    for item in walk(node):
        if isinstance(item, ast.If):
            stops = [stmt for stmt in item.body if isinstance(stmt, ast.Raise | ast.Return)]
            if not stops:
                continue
            topic = topic_of(_named(item.test) + [name for stop in stops for name in _named(stop)])
            if topic and (topic == "authorization" or isinstance(stops[0], ast.Raise)):
                found.append(fact(topic, item.test, True, item.lineno))
        elif isinstance(item, ast.Assert):
            topic = topic_of(_named(item.test))
            if topic:
                found.append(fact(topic, item.test, False, item.lineno))
        elif isinstance(item, ast.Expr) and isinstance(item.value, ast.Call | ast.Await):
            call = item.value.value if isinstance(item.value, ast.Await) else item.value
            tail = (dotted(call) or "").rsplit(".", 1)[-1].lstrip("_")
            topic = topic_of([tail])
            if topic and tail.startswith(_CHECK_VERBS):
                single = ((atom("call:" + tail, True),),)
                found.append(
                    GuardFact(topic=topic, atoms=single, positional=single, line=item.lineno)
                )
    return found[:64]


# ------------------------------------------------------------------ migrations


def _operations(tree: ast.Module) -> set[str]:
    """Destructive operations. In a migration only what ``upgrade`` reaches counts: dropping in
    ``downgrade`` what ``upgrade`` created is ordinary."""
    functions = {item.name: item for item in tree.body if isinstance(item, _FUNCTIONS)}
    if "upgrade" not in functions:
        return {
            "execute_drop_sql"
            for item in walk(tree)
            if isinstance(item, ast.Call)
            and (dotted(item.func) or "").rsplit(".", 1)[-1] == "execute"
            and _drops_in_sql(item)
        }
    reached: list[ast.AST] = [functions["upgrade"]]
    names = {"upgrade"}
    calls: list[tuple[str, ast.Call]] = []
    for node in reached:
        for item in walk(node):
            if not isinstance(item, ast.Call):
                continue
            tail = (dotted(item.func) or "").rsplit(".", 1)[-1]
            calls.append((tail, item))
            if tail in functions and tail not in names:
                names.add(tail)
                reached.append(functions[tail])
    created = {
        (tail.removeprefix("create_"), _first_string(item)): item.lineno
        for tail, item in calls
        if tail.startswith("create_")
    }
    result: set[str] = set()
    for tail, item in calls:
        if tail == "execute" and _drops_in_sql(item):
            result.add("execute_drop_sql")
        if tail not in _DROPS:
            continue
        name = _first_string(item)
        if tail == "drop_table" and created.get(("table", name), item.lineno) < item.lineno:
            continue
        if tail == "drop_constraint" and any(
            key != "table" and other == name for key, other in created
        ):
            continue
        result.add(tail)
    return result


def _first_string(node: ast.Call) -> str | None:
    value: ast.AST | None = node.args[0] if node.args else None
    if isinstance(value, ast.Call) and value.args:
        value = value.args[0]
    return value.value if isinstance(value, ast.Constant) and isinstance(value.value, str) else None


def _drops_in_sql(node: ast.Call) -> bool:
    return any(
        isinstance(item, ast.Constant)
        and isinstance(item.value, str)
        and DROP_SQL.search(item.value)
        for arg in node.args
        for item in walk(arg)
    )


# ------------------------------------------------------------------ file


class PythonFile:
    def __init__(self, path: str, side: Side, data: bytes, fingerprint: str) -> None:
        self.path = path
        self.side = side
        self.data = data
        self.fingerprint = fingerprint
        text = data.decode("utf-8-sig")
        encoded = text.encode("utf-8")
        self.offsets = [3 if data.startswith(b"\xef\xbb\xbf") else 0]
        for line in encoded.splitlines(keepends=True):
            self.offsets.append(self.offsets[-1] + len(line))
        self.tree = ast.parse(text, filename=path)
        self.exports = self._all()
        self.declarations: list[Declaration] = []
        self.gaps: list[str] = []
        self.imports: list[ImportFact] = []
        self.qualified: dict[int, str] = {}
        """Declared function or class node -> its qualified name."""
        self.calls: dict[int, list[CallSite]] = {}
        self.uses: dict[tuple[str, str | None, bool], NameUse] = {}
        self.strings: set[str] = set()
        self.opaque: set[str] = set()
        self.assigned_globals: set[str] = set()

    # -------------------------------------------------------------- recorded by the scope pass

    def gap(self, code: str) -> None:
        if code not in self.gaps:
            self.gaps.append(code)

    def add_use(self, name: str, line: int, within: str | None, guarded: bool) -> None:
        key = (name[:400], within, guarded)
        if key not in self.uses:
            if len(self.uses) >= MAX_USES:
                self.gap("REVIEW_NAME_USE_LIMIT")
                return
            self.uses[key] = NameUse(name=key[0], line=line, within=within, guarded=guarded)

    def add_call(self, holder: ast.AST | None, site: CallSite) -> None:
        sites = self.calls.setdefault(id(holder) if holder is not None else 0, [])
        if len(sites) >= (MAX_CALLS if holder is not None else MAX_MODULE_CALLS):
            self.gap("REVIEW_CALL_LIMIT")
            return
        sites.append(site)

    def add_string(self, value: str) -> None:
        if len(self.strings) < MAX_STRINGS:
            self.strings.add(value[:200])
        elif value[:200] not in self.strings:
            self.opaque.add("STRING_LIMIT")

    # -------------------------------------------------------------- spans and exports

    def _all(self) -> set[str] | None:
        for node in self.tree.body:
            if (
                isinstance(node, ast.Assign)
                and any(
                    isinstance(item, ast.Name) and item.id == "__all__" for item in node.targets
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
            columns = [item.col_offset for item in decorators if item.lineno == first]
            start = self.offsets[first - 1] + (min(columns) - 1 if columns else 0)
            start = max(self.offsets[first - 1], start)
        else:
            start = self.offsets[first - 1] + getattr(node, "col_offset", 0)
        last = getattr(node, "end_lineno", None) or first
        end = self.offsets[last - 1] + (getattr(node, "end_col_offset", None) or 0)
        return start, min(max(end, start + 1), len(self.data)), first, last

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
        static = any(dotted(item) == "staticmethod" for item in node.decorator_list)
        if method and positional and not (static and node.name != "__new__"):
            positional, required = positional[1:], required[1:]
        result = [
            Parameter(
                name=item.arg[:200],
                kind="positional_only" if item in args.posonlyargs else "positional",
                required=flag,
            )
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

    # -------------------------------------------------------------- declarations

    def _features(self, node: ast.AST, body: list[ast.AST]) -> dict[str, Any]:
        types: list[str] = []
        identifiers: set[str] = set()
        literals: list[str] = []
        raises: set[str] = set()
        docstring: ast.AST | None = None
        if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant):
            docstring = body[0].value if isinstance(body[0].value.value, str) else None
        for item in walk(node):
            types.append(type(item).__name__)
            if isinstance(item, ast.Name):
                identifiers.add(item.id)
            elif isinstance(item, ast.Attribute):
                identifiers.add(item.attr)
            elif isinstance(item, ast.arg):
                identifiers.add(item.arg)
            elif isinstance(item, ast.Constant) and item is not docstring:
                literals.append(repr(item.value))
            elif isinstance(item, ast.Raise) and item.exc is not None:
                raises.add((dotted(item.exc) or "expression")[:200])
        structural = sum(1 for name in types if name not in {"Load", "Store", "Del"})
        return {
            "types": types,
            "identifiers": sorted(identifiers),
            "literals": literals,
            "raises": sorted(raises),
            "size": structural - (2 if docstring is not None else 0),
        }

    def _declare(
        self,
        node: ast.AST,
        name: str,
        kind: str,
        role: Literal["callable", "type", "value"],
        parent: str | None,
        parent_exported: bool,
        syntax: str,
        **extra: Any,
    ) -> Declaration | None:
        if len(self.declarations) >= MAX_DECLARATIONS:
            self.gap("REVIEW_DECLARATION_LIMIT")
            return None
        start, end, first, last = self._span(node)
        features = self._features(node, list(getattr(node, "body", []) or []))
        qualified = f"{parent}.{name}" if parent else name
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
            exact_digest=sha(self.data[start:end]),
            syntax_digest=review_digest(syntax, domain="review-syntax.v1"),
            shingles=shingles(features["types"]),
            identifiers=bounded(features["identifiers"]),
            literals=bounded(features["literals"]),
            calls=tuple(self.calls.get(id(node), ())) if role != "value" else (),
            raises=bounded(features["raises"], 64),
            decorators=tuple(
                (dotted(item) or "expression")[:200]
                for item in getattr(node, "decorator_list", []) or []
            )[:32],
            size=max(1, features["size"]),
            **extra,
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
        asynchronous = isinstance(node, ast.AsyncFunctionDef)
        syntax = "|".join(
            [
                "async" if asynchronous else "def",
                ast.dump(node.args),
                *(ast.dump(item) for item in node.decorator_list),
                ast.dump(node.returns) if node.returns else "",
                *(ast.dump(item) for item in node.body),
            ]
        )
        args = [*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs]
        returns = ast.unparse(node.returns) if node.returns is not None else None
        self._declare(
            node,
            node.name,
            ("async_" if asynchronous else "") + ("method" if method else "function"),
            "callable",
            parent,
            parent_exported,
            syntax,
            parameters=self._parameters(node, method),
            returns=returns[:400] if returns else None,
            checks=tuple(_checks(node, {arg.arg: f"p{i}" for i, arg in enumerate(args)})),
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
            ast.dump(node),
            returns=ast.unparse(node.annotation)[:400] if isinstance(node, ast.AnnAssign) else None,
            value=value[:400] if value else None,
        )

    def _type_facts(self, node: ast.ClassDef) -> TypeFacts:
        assigned: set[str] = set()
        body = _Bound()
        for statement in node.body:
            body.visit(statement)
        assigned |= body.names | body.imported
        opaque = any(
            (dotted(item) or "expression").rsplit(".", 1)[-1] not in _PLAIN_CLASS_DECORATORS
            for item in node.decorator_list
        )
        for keyword in node.keywords:
            value = (dotted(keyword.value) or "").rsplit(".", 1)[-1]
            opaque = opaque or keyword.arg != "metaclass" or value != "ABCMeta"
        for item in walk(node):
            if isinstance(item, ast.Attribute) and isinstance(item.ctx, ast.Store):
                if isinstance(item.value, ast.Name) and item.value.id in {"self", "cls"}:
                    assigned.add(item.attr)
            elif isinstance(item, ast.Call) and dotted(item.func) == "setattr":
                opaque = True
            elif isinstance(item, ast.Attribute) and item.attr == "__dict__":
                opaque = True
        opaque = opaque or bool(assigned & {"__getattr__", "__getattribute__", "__slots__"})
        bases = tuple((dotted(item) or "expression")[:200] for item in node.bases)
        return TypeFacts(
            bases=bases[:32],
            assigned=bounded(sorted(assigned)),
            opaque=opaque or len(bases) > 32 or len(assigned) > 256,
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
            syntax,
            type_facts=self._type_facts(node),
        )
        qualified = f"{parent}.{node.name}" if parent else node.name
        self._body(node.body, qualified, declaration.exported if declaration else False)

    def _body(self, body: list[ast.stmt], parent: str | None, exported: bool) -> None:
        for item in _statements(body):
            if isinstance(item, _FUNCTIONS):
                self._function(item, parent, exported)
            elif isinstance(item, ast.ClassDef):
                self._class(item, parent, exported)
            elif isinstance(item, ast.AnnAssign | ast.Assign):
                self._field(item, parent, exported)

    def _qualify(self, body: list[ast.stmt], parent: str | None) -> None:
        for item in _statements(body):
            if isinstance(item, (*_FUNCTIONS, ast.ClassDef)):
                name = f"{parent}.{item.name}" if parent else item.name
                self.qualified[id(item)] = name[:600]
                if isinstance(item, ast.ClassDef):
                    self._qualify(item.body, name)

    def facts(self, mode: str | None, producer: str) -> FileFacts:
        self._qualify(self.tree.body, None)
        scope = _Uses(self)
        scope._enter("module", self.tree.body)
        for node in self.tree.body:
            scope.visit(node)
        self._body(self.tree.body, None, True)
        module = scope.scopes[0]
        if "__getattr__" in module.names:
            self.opaque.add("MODULE_GETATTR")
        if any(use.name.startswith("sys.modules") for use in self.uses.values()):
            self.opaque.add("DYNAMIC_NAMESPACE")
        bound = sorted(module.names | self.assigned_globals)
        if len(bound) > MAX_BOUND:
            self.opaque.add("BOUND_NAME_LIMIT")
        known = module.names | module.imported | self.assigned_globals
        uses = [
            use
            for use in self.uses.values()
            if use.name.split(".")[0] in known or use.name.split(".")[0] not in _BUILTINS
        ]
        if len(self.imports) > 512:
            self.gap("REVIEW_IMPORT_LIMIT")
        return FileFacts(
            side=self.side,
            path=self.path,
            fingerprint=self.fingerprint,
            mode=mode,
            language="python",
            status="partial" if self.gaps else "parsed",
            producer=producer,
            declarations=tuple(self.declarations),
            imports=tuple(self.imports[:512]),
            module_calls=tuple(self.calls.get(0, ())),
            operations=tuple(sorted(_operations(self.tree))),
            gaps=tuple(self.gaps),
            module_facts=ModuleFacts(
                bound=tuple(name[:200] for name in bound[:MAX_BOUND]),
                uses=tuple(uses),
                strings=tuple(sorted(self.strings)),
                opaque=tuple(sorted(self.opaque))[:8],
            ),
        )
