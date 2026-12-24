"""Stage 15 Milestone B: Python call resolution, construction and framework semantics.

Rules (versioned in ``domain.flow.RULES``) apply in order and the first match wins:
local reaching definitions → enclosing scopes → module bindings → imports (Stage 13
``import-resolution.v2``) → builtins; attribute chains through modules, classes (C3 MRO over
resolved bases), local constructors, annotations and return types. **No name is ever matched
across files by text**: a cross-file edge always goes through an import binding or a Stage 14
element.

A receiver keeps the class it was found through (``Target.receiver``) and whether that class is
exact, so dispatch candidates are the overrides that receiver can actually reach. What cannot be
resolved becomes an ``unresolved`` edge with a code; it is never dropped.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field, replace
from typing import Any
from uuid import UUID

from buildlens.application.flow_inputs import (
    Emitter,
    FlowInput,
    ScopeView,
    anonymous_values,
    call_key,
    scope_key,
)
from buildlens.domain.flow import FANOUT, RULES, UNRESOLVED_NAMES
from buildlens.domain.flow_evidence import FlowCallsite

_BUILTINS = {
    "print",
    "len",
    "isinstance",
    "issubclass",
    "str",
    "int",
    "float",
    "bool",
    "list",
    "dict",
    "set",
    "tuple",
    "frozenset",
    "range",
    "enumerate",
    "zip",
    "map",
    "filter",
    "sorted",
    "reversed",
    "min",
    "max",
    "sum",
    "any",
    "all",
    "abs",
    "round",
    "repr",
    "hash",
    "id",
    "type",
    "getattr",
    "setattr",
    "hasattr",
    "delattr",
    "iter",
    "next",
    "open",
    "vars",
    "dir",
    "super",
    "object",
    "Exception",
    "ValueError",
    "TypeError",
    "KeyError",
    "RuntimeError",
    "LookupError",
    "NotImplementedError",
    "AssertionError",
    "StopIteration",
    "OSError",
    "AttributeError",
    "IndexError",
    "PermissionError",
    "FileNotFoundError",
    "UnicodeDecodeError",
    "BaseException",
    "callable",
    "format",
    "divmod",
    "pow",
    "bytes",
    "bytearray",
    "memoryview",
    "chr",
    "ord",
    "staticmethod",
    "classmethod",
    "property",
    "exec",
    "eval",
    "compile",
    "globals",
    "locals",
    "__import__",
    "input",
    "breakpoint",
    "slice",
    "complex",
    "ascii",
    "bin",
    "hex",
    "oct",
}
_SESSION_OPS = {
    "add": "stage",
    "add_all": "stage",
    "delete": "stage",
    "merge": "stage",
    "get": "query",
    "query": "query",
    "scalars": "query",
    "scalar": "query",
    "execute": "query",
    "flush": "flush",
    "commit": "commit",
    "rollback": "rollback",
    "close": "close",
    "begin": "transaction_scope",
    "begin_nested": "transaction_scope",
}
_STATEMENTS = {
    "select": "query",
    "insert": "dml_executed",
    "update": "dml_executed",
    "delete": "dml_executed",
}
_RESPONSE_DEFAULTS = {"RedirectResponse": 307}
_ROUTE_VERBS = {"get", "post", "put", "patch", "delete", "head", "options", "api_route", "route"}
_STATUS = re.compile(r"HTTP_(\d{3})_")


# Decorators that leave the decorated function's body as the callee (py-call-resolution.v1).
_TRANSPARENT_DECORATORS = {
    "staticmethod",
    "classmethod",
    "property",
    "abc.abstractmethod",
    "dataclasses.dataclass",
    "typing.overload",
    "typing.final",
    "typing.override",
    "typing_extensions.override",
    "functools.wraps",
}
# Registration decorators of supported frameworks: they return the function unchanged.
_REGISTRATION_PREFIXES = ("fastapi.", "starlette.", "flask.", "typer.", "click.", "pytest.")
_REGISTRATION_TAILS = {
    "get",
    "post",
    "put",
    "patch",
    "delete",
    "head",
    "options",
    "route",
    "api_route",
    "websocket",
    "middleware",
    "exception_handler",
    "on_event",
    "command",
    "callback",
    "group",
    "fixture",
    "parametrize",
}
_CLI_TAILS = {"command", "callback", "group"}
_CONTEXT_MANAGERS = {"contextlib.contextmanager", "contextlib.asynccontextmanager"}
# Bases that add no methods a repository call could reach.
_INERT_BASES = {
    "abc.ABC",
    "typing.Generic",
    "typing.Protocol",
    "typing_extensions.Protocol",
    "typing_extensions.Generic",
}
_SELF_TYPES = {"typing.Self", "typing_extensions.Self"}
_ITERABLES = {
    "list", "set", "frozenset", "tuple", "deque", "List", "Set", "FrozenSet", "Tuple", "Deque",
    "Sequence", "MutableSequence", "Iterable", "Iterator", "Collection", "AbstractSet",
    "AsyncIterable", "AsyncIterator", "Generator", "AsyncGenerator",
}  # fmt: skip
_YIELDING = {
    "Iterator",
    "Iterable",
    "Generator",
    "AsyncIterator",
    "AsyncIterable",
    "AsyncGenerator",
}
# External calls that run a coroutine object given as their first argument later, as a task.
_TASK_STARTERS = {
    "asyncio.create_task",
    "asyncio.ensure_future",
    "asyncio.run_coroutine_threadsafe",
}
# External calls that run a callable in another thread: the position of that callable.
_THREAD_RUNNERS = {
    "asyncio.to_thread": 0,
    "anyio.to_thread.run_sync": 0,
    "starlette.concurrency.run_in_threadpool": 0,
    "fastapi.concurrency.run_in_threadpool": 0,
}
_EXECUTORS = ("concurrent.futures.ThreadPoolExecutor", "concurrent.futures.ProcessPoolExecutor")
_VALUES = {"instance", "ext_instance", "class", "scope", "module", "coroutine", "generator"}
_NORETURN = {
    "typing.NoReturn",
    "typing.Never",
    "typing_extensions.NoReturn",
    "typing_extensions.Never",
}
_GENERATOR_METHODS = {
    "send": ("resumes", None),
    "__next__": ("resumes", None),
    "asend": ("resumes", None),
    "__anext__": ("resumes", None),
    "throw": ("throws_into", None),
    "athrow": ("throws_into", None),
    "close": ("throws_into", "GeneratorExit"),
    "aclose": ("throws_into", "GeneratorExit"),
}


@dataclass(frozen=True, slots=True)
class Target:
    """What a name, attribute or call denotes. ``tier``/``conditions`` record how it was found."""

    # scope | class | module | external | builtin | instance | ext_instance | param | unknown |
    # generator (an un-run generator iterator) | coroutine (an un-awaited call) |
    # context_manager | generator_method | super
    kind: str
    locator: str | None = None
    scope: str | None = None
    name: str | None = None
    tier: str = "derived"
    conditions: tuple[str, ...] = ()
    # The class a member was looked up on, and whether the object is exactly that class (it was
    # constructed here) rather than possibly a subclass. ``after`` marks a ``super()`` lookup.
    receiver: tuple[str, str] | None = None
    exact: bool = False
    after: bool = False

    def weaker(self, tier: str, *conditions: str) -> Target:
        order = ("observed", "derived", "inferred", "unknown")
        new = tier if order.index(tier) > order.index(self.tier) else self.tier
        return replace(
            self, tier=new, conditions=tuple(sorted(set(self.conditions) | set(conditions)))
        )


def _unknown(code: str) -> Target:
    return Target("unknown", name=code, tier="unknown", conditions=(code,))


@dataclass(frozen=True, slots=True)
class _Dependency:
    """One ``Depends(...)``: where it is written, its call, and its provider (``None`` for
    ``Depends()``, whose provider is the annotated class)."""

    view: ScopeView
    call: dict[str, Any]
    provider: dict[str, Any] | None
    name: str | None = None
    annotation: dict[str, Any] | None = None
    via: str = "parameter"


@dataclass(slots=True)
class _ClassInfo:
    locator: str
    key: str
    name: str
    methods: dict[str, str] = field(default_factory=dict)
    bases: list[dict[str, Any]] = field(default_factory=list)
    keywords: list[dict[str, Any]] = field(default_factory=list)
    decorators: list[dict[str, Any]] = field(default_factory=list)


class PythonFlow:
    def __init__(self, inp: FlowInput, em: Emitter, facts: Any) -> None:
        self.inp, self.em, self.facts = inp, em, facts
        self.views: dict[tuple[str, str], ScopeView] = {}
        self.children: dict[tuple[str, str], list[str]] = {}
        for sc in inp.scopes:
            if sc.language != "Python":
                continue
            self.views[(sc.locator, sc.scope.key)] = ScopeView.of(sc)
            if sc.scope.parent_key is not None:
                self.children.setdefault((sc.locator, sc.scope.parent_key), []).append(sc.scope.key)
        self.classes: dict[tuple[str, str], _ClassInfo] = {}
        for (locator, key), view in self.views.items():
            scope = view.input.scope
            if scope.kind != "class_body":
                continue
            info = _ClassInfo(
                locator,
                key,
                scope.name or "",
                bases=list(scope.summary.get("bases") or []),
                keywords=list(scope.summary.get("keywords") or []),
                decorators=list(scope.summary.get("decorators") or []),
            )
            for child in self.children.get((locator, key), []):
                child_view = self.views.get((locator, child))
                if (
                    child_view
                    and child_view.input.scope.kind == "method"
                    and child_view.input.scope.name
                ):
                    info.methods[child_view.input.scope.name] = child
            self.classes[(locator, key)] = info
        self.modules, self.exports = facts.modules, facts.exports
        self._subclasses: dict[tuple[str, str], list[tuple[str, str]]] | None = None
        self._fields: dict[tuple[tuple[str, str], str], list[Target]] = {}
        self._returned: dict[tuple[str, str], list[Target]] = {}
        self._active: set[tuple[Any, ...]] = set()
        self._cut = 0
        self._called: dict[tuple[str, str, int], list[Target]] = {}
        self._routers: _Routers | None = None
        self.known = {
            v.input.scope.name
            for v in self.views.values()
            if v.input.scope.name and v.input.scope.kind in {"function", "method", "class_body"}
        }
        self._mro: dict[tuple[str, str], tuple[list[tuple[str, str]], bool]] = {}
        self._decorators: dict[tuple[str, str], list[str]] = {}
        # FastAPI bookkeeping for the response boundary: injected dependencies per dependant,
        # background registrations per scope, invocation targets per callsite (built lazily).
        self.injected: dict[str, list[tuple[str, dict[str, Any]]]] = {}
        self.background: dict[str, list[tuple[str, str, tuple[str, ...]]]] = {}
        self._invoked: dict[str, list[str]] | None = None
        self._handlers: list[tuple[str, str, str]] | None = None
        self._unlinked_handlers = False
        self._protocols: dict[tuple[str, str], bool] = {}
        self.by_identity: dict[UUID, ScopeView] = {}
        self.identity_of: dict[tuple[str, str], str] = {}
        owners = {s.id: s for s in inp.symbols}
        for view in self.views.values():
            owner = view.input.scope.owner_symbol_id
            if owner is not None and owner in owners and owners[owner].stable_identity_id:
                self.by_identity[owners[owner].stable_identity_id] = view  # type: ignore[index]
                self.identity_of[(view.input.locator, view.input.scope.key)] = str(
                    owners[owner].stable_identity_id
                )

    # ----------------------------------------------------------------- lookup

    def parent_view(self, view: ScopeView) -> ScopeView | None:
        parent = view.input.scope.parent_key
        return self.views.get((view.input.locator, parent)) if parent else None

    def lookup(self, view: ScopeView, name: str, node: int | None, depth: int = 0) -> list[Target]:
        if depth > 6:
            return [_unknown("RESOLUTION_DEPTH")]
        scope = view.input.scope
        if name in (scope.summary.get("global") or []):
            module = self.views.get((view.input.locator, "m"))
            return (
                self._bound(module, name, None, depth) if module else [_unknown("NAME_UNRESOLVED")]
            )
        if name in view.by_name:
            bindings = view.reaching_at(name, node) if node is not None else view.by_name[name]
            if not bindings:
                return [_unknown("UNBOUND_LOCAL")]
            return _conditional_import(
                bindings,
                self._merge(
                    [t for b in bindings for t in self.interpret(view, b, depth + 1)],
                    len(bindings),
                ),
            )
        cursor = self.parent_view(view)
        while cursor is not None:
            # Class bodies are not visible from nested functions (Python scoping).
            if cursor.input.scope.kind != "class_body":
                if name in cursor.by_name:
                    found = self._bound(cursor, name, None, depth)
                    if len(cursor.by_name[name]) > 1 and cursor.input.scope.kind != "module":
                        return [t.weaker("unknown", "CLOSURE_REBINDING") for t in found]
                    return found
            cursor = self.parent_view(cursor)
        if name in _BUILTINS:
            return [Target("builtin", name=name, tier="observed")]
        module = self.views.get((view.input.locator, "m"))
        if module is not None and module.input.scope.summary.get("star_imports"):
            return self._exported(view.input.locator, name, depth) or [_unknown("STAR_IMPORT")]
        return [_unknown("NAME_UNRESOLVED")]

    def _exported(self, locator: str, name: str, depth: int) -> list[Target]:
        """A name that reaches a module through ``import *`` or a package's submodules."""
        found = self.exports.symbol(locator, name)
        if found.status != "resolved" or not found.locator or depth > 6:
            return []
        if found.name is None:
            targets = [Target("module", found.locator)]
        elif found.locator == locator:
            return []
        else:
            targets = self.module_member(found.locator, found.name, depth + 1)
        return [t.weaker(found.tier, *found.conditions) for t in targets]

    def _bound(
        self, view: ScopeView | None, name: str, node: int | None, depth: int
    ) -> list[Target]:
        if view is None or name not in view.by_name:
            return [_unknown("NAME_UNRESOLVED")]
        bindings = view.by_name[name] if node is None else view.reaching_at(name, node)
        return _conditional_import(
            bindings,
            self._merge(
                [t for b in bindings for t in self.interpret(view, b, depth + 1)], len(bindings)
            ),
        )

    @staticmethod
    def _merge(targets: list[Target], definitions: int) -> list[Target]:
        unique: dict[tuple[Any, ...], Target] = {}
        for t in targets:
            key = (t.kind, t.locator, t.scope, t.name)
            seen = unique.setdefault(key, t)
            if seen.exact and not t.exact:
                unique[key] = replace(seen, exact=False)
        values = list(unique.values())
        if len(values) > 1 or definitions > 1 and any(t.kind == "unknown" for t in values):
            values = [t.weaker("inferred", "MULTIPLE_REACHING_DEFINITIONS") for t in values]
        return values[: FANOUT + 1]

    def interpret(self, view: ScopeView, binding: dict[str, Any], depth: int) -> list[Target]:
        kind, value = binding["kind"], binding.get("value") or {}
        locator = view.input.locator
        if kind in {"def", "class"}:
            key = value.get("key")
            if key is None:
                return [_unknown("SCOPE_NOT_PLANNED")]
            if (locator, key) in self.classes:
                return [Target("class", locator, key, exact=True)]
            return [Target("scope", locator, key)]
        if kind == "import":
            return self.import_target(locator, value, depth, binding["name"])
        if kind == "param":
            return self.param_targets(view, int(value.get("index", 0)), depth)
        if kind == "with_as":
            return [
                entered
                for t in self.value_targets(view, value.get("from") or {}, binding["node"], depth)
                for entered in self._entered(t, depth)
            ] or [_unknown("CONTEXT_VALUE_UNKNOWN")]
        if kind == "for_target" and value.get("k") == "iter_item":
            return self.elements(view, value.get("from") or {}, binding["node"], depth) or [
                _unknown("VALUE_KIND_FOR_TARGET")
            ]
        if kind == "annotation":
            typed = self.type_of(view, (value.get("shape") or {}), depth)
            return (
                [t.weaker("inferred", "ANNOTATION_TRUSTED") for t in typed]
                if typed
                else [_unknown("ANNOTATION_UNRESOLVED")]
            )
        if kind in {"assign", "annassign", "walrus"}:
            return self.value_targets(view, value, binding["node"], depth)
        return [_unknown("VALUE_KIND_" + kind.upper())]

    def value_targets(
        self, view: ScopeView, value: dict[str, Any], node: int | None, depth: int
    ) -> list[Target]:
        k = value.get("k")
        if k == "name":
            return self.lookup(view, value["id"], node, depth + 1)
        if k == "attr":
            return self.attribute(view, value, node, depth + 1, final=False)
        if k == "scope":
            key = value.get("key")
            return (
                [Target("scope", view.input.locator, key)]
                if key
                else [_unknown("SCOPE_NOT_PLANNED")]
            )
        if k == "call":
            return self.call_result(view, value, node, depth)
        if k == "await":
            values: list[Target] = []
            for t in self.value_targets(view, value.get("value") or {}, node, depth + 1):
                values += (
                    self.returned(t, depth)
                    if t.kind == "coroutine"
                    else [_unknown("AWAITED_VALUE")]
                )
            return values or [_unknown("AWAITED_VALUE")]
        return [_unknown("VALUE_" + str(k).upper())]

    def _entered(self, manager: Target, depth: int) -> list[Target]:
        """What ``with manager as x`` binds."""
        if manager.kind == "context_manager":
            made = self.views.get((manager.locator or "", manager.scope or ""))
            return (self._yielded(made, depth) if made else []) or [_unknown("YIELDED_VALUE")]
        if manager.kind in {"instance", "coroutine"} and manager.locator and manager.scope:
            for name in ("__enter__", "__aenter__") if manager.kind == "instance" else ():
                enter, _ = self.method((manager.locator, manager.scope), name)
                if enter is not None:
                    found = self.returned(replace(enter, receiver=manager.receiver), depth)
                    typed = [t for t in found if t.kind != "unknown"]
                    if typed:
                        return [t.weaker(manager.tier, *manager.conditions) for t in typed]
        return [manager.weaker("inferred", "CONTEXT_ENTER_RETURNS_INSTANCE")]

    def _yielded(self, made: ScopeView, depth: int) -> list[Target]:
        annotation = made.input.scope.summary.get("return_annotation") or {}
        if annotation.get("k") != "subscript" or _tail(annotation.get("value") or {}) not in (
            _YIELDING
        ):
            return []
        items = annotation.get("index") or [{}]
        typed = self.type_of(self.parent_view(made) or made, items[0], depth + 1)
        return [t.weaker("inferred", "RETURN_ANNOTATION_TRUSTED") for t in typed]

    def elements(
        self, view: ScopeView, shape: dict[str, Any], node: int | None, depth: int
    ) -> list[Target]:
        """The items of an iterated value: a literal collection's members, or the element type
        its annotation declares."""
        if depth > 6:
            return []
        if shape.get("k") == "collection" and shape.get("t") != "dict":
            items = [
                t.weaker("inferred", "ITERATED_COLLECTION_ITEM")
                for item in shape.get("items") or []
                for t in self.value_targets(view, item, node, depth + 1)
            ]
            if int(shape.get("size") or 0) > len(shape.get("items") or []):
                items.append(_unknown("COLLECTION_TRUNCATED"))
            return self._merge(items, 1) if any(t.kind in _VALUES for t in items) else []
        declared = self.declared(view, shape, node, depth + 1)
        if declared is None:
            defined = self.definition(view, shape, depth + 1)
            if defined is not None and defined[1]["kind"] in {"assign", "annassign"}:
                value = defined[1].get("value") or {}
                if value.get("k") == "collection":
                    return self.elements(defined[0], value, defined[1]["node"], depth + 1)
            return []
        owner, annotation = declared
        if annotation.get("k") != "subscript" or _tail(annotation.get("value") or {}) not in (
            _ITERABLES
        ):
            return []
        items_ = annotation.get("index") or [{}]
        return [
            t.weaker("inferred", "ELEMENT_TYPE_FROM_ANNOTATION")
            for t in self.type_of(owner, items_[0], depth + 1)
        ]

    def declared(
        self, view: ScopeView, shape: dict[str, Any], node: int | None, depth: int
    ) -> tuple[ScopeView, dict[str, Any]] | None:
        """The annotation of a parameter, variable, attribute or called function, with the scope
        that evaluates it. Not inferred: ``None`` when nothing is written."""
        if shape.get("k") == "call":
            for t in self.callee_targets(view, shape.get("callee") or {}, node, depth + 1):
                made = (
                    self.views.get((t.locator or "", t.scope or "")) if t.kind == "scope" else None
                )
                annotation = made.input.scope.summary.get("return_annotation") if made else None
                if made is not None and annotation:
                    return self.parent_view(made) or made, annotation
            return None
        if shape.get("k") == "attr" and len(shape.get("path") or []) == 1:
            for t in self.callee_targets(view, shape.get("root") or {}, node, depth + 1):
                if t.kind == "instance" and t.locator and t.scope:
                    found = self._field_annotation((t.locator, t.scope), shape["path"][0])
                    if found is not None:
                        return found
            return None
        if shape.get("k") != "name":
            return None
        cursor: ScopeView | None = view
        while cursor is not None and shape["id"] not in cursor.by_name:
            cursor = self.parent_view(cursor)
        for binding in cursor.by_name[shape["id"]] if cursor is not None else ():
            assert cursor is not None
            if binding["kind"] == "annotation":
                return cursor, (binding.get("value") or {}).get("shape") or {}
            if binding["kind"] == "param":
                index = int((binding.get("value") or {}).get("index", 0))
                annotation = (
                    cursor.parameters[index].get("annotation")
                    if index < len(cursor.parameters)
                    else None
                )
                if annotation:
                    return self.parent_view(cursor) or cursor, annotation
        return None

    def definition(
        self, view: ScopeView, shape: dict[str, Any], depth: int = 0
    ) -> tuple[ScopeView, dict[str, Any]] | None:
        """The one module, class or local binding a name stands for, through imports; ``None``
        when there are several or it cannot be found."""
        if depth > 8:
            return None
        if shape.get("k") == "attr" and len(shape.get("path") or []) == 1:
            modules = [
                t
                for t in self.callee_targets(view, shape.get("root") or {}, None, 1)
                if t.kind == "module"
            ]
            module = self.views.get((modules[0].locator or "", "m")) if len(modules) == 1 else None
            return (
                self.definition(module, {"k": "name", "id": shape["path"][0]}, depth + 1)
                if module
                else None
            )
        if shape.get("k") != "name":
            return None
        cursor: ScopeView | None = view
        while cursor is not None and (
            shape["id"] not in cursor.by_name
            or cursor is not view
            and cursor.input.scope.kind == "class_body"
        ):
            cursor = self.parent_view(cursor)
        if cursor is None:
            return None
        bindings = [b for b in cursor.by_name[shape["id"]] if b["kind"] != "annotation"]
        if len(bindings) != 1:
            return None
        binding = bindings[0]
        if binding["kind"] != "import":
            return cursor, binding
        value = binding.get("value") or {}
        if value.get("name") is None:
            return None
        resolved = self.modules.python(
            cursor.input.locator,
            module=value.get("module"),
            name=value["name"],
            level=int(value.get("level") or 0),
        )
        if resolved.status != "resolved" or resolved.submodule or not resolved.locator:
            return None
        found = self.exports.symbol(resolved.locator, str(value["name"]))
        locator, name = (
            (found.locator, found.name)
            if found.status == "resolved" and found.locator and found.name
            else (resolved.locator, value["name"])
        )
        module = self.views.get((locator, "m"))
        return (
            self.definition(module, {"k": "name", "id": name}, depth + 1)
            if module is not None and name in module.by_name
            else None
        )

    def returned(self, function: Target, depth: int) -> list[Target]:
        """What a repository function returns: its annotation, else what its ``return``
        statements resolve to. Coroutines give the awaited value."""
        view = self.views.get((function.locator or "", function.scope or ""))
        if view is None or depth > 6:
            return [_unknown("CALL_RESULT_UNKNOWN")]
        key = (view.input.locator, view.input.scope.key)
        values = self._returned.get(key)
        if values is None:
            if ("returned", key) in self._active:
                self._cut += 1
                return [_unknown("CALL_RESULT_RECURSION")]
            cut = self._cut
            self._active.add(("returned", key))
            try:
                values = self._return_types(view)
            finally:
                self._active.discard(("returned", key))
            if self._cut == cut:
                self._returned[key] = values
        if not self._transparent(view):
            values = [t.weaker("inferred", "DECORATOR_MAY_WRAP") for t in values]
        if function.receiver is not None:
            own = {view.input.scope.parent_key or ""}
            values = [
                replace(t, locator=function.receiver[0], scope=function.receiver[1])
                if t.name == "Self" and t.scope in own
                else t
                for t in values
            ]
        return [t.weaker(function.tier, *function.conditions) for t in values]

    def _return_types(self, view: ScopeView) -> list[Target]:
        summary, outer = view.input.scope.summary, self.parent_view(view) or view
        annotation = summary.get("return_annotation")
        if annotation:
            named = self.callee_targets(outer, annotation, None, 1)
            parent = view.input.scope.parent_key
            if (
                parent
                and view.input.scope.kind == "method"
                and any(t.kind == "external" and t.name in _SELF_TYPES for t in named)
            ):
                return [
                    Target(
                        "instance",
                        view.input.locator,
                        parent,
                        name="Self",
                        tier="inferred",
                        conditions=("RETURN_ANNOTATION_TRUSTED",),
                    )
                ]
            typed = self.type_of(outer, annotation, 1)
            if typed:
                return [t.weaker("inferred", "RETURN_ANNOTATION_TRUSTED") for t in typed]
        found: list[Target] = []
        for shape in summary.get("returns") or []:
            if shape.get("k") != "lit":
                found += self.value_targets(view, shape, None, 1)
        typed = [t for t in found if t.kind in _VALUES]
        if not typed:
            return [_unknown("CALL_RESULT_UNKNOWN")]
        partial = ("RETURN_PARTIALLY_RESOLVED",) if len(typed) < len(found) else ()
        return self._merge(
            [t.weaker("inferred", "RETURN_VALUE_INFERRED", *partial) for t in typed], 1
        )

    def call_result(
        self, view: ScopeView, shape: dict[str, Any], node: int | None, depth: int
    ) -> list[Target]:
        """The value of ``callee(...)``: an instance when the callee is a class."""
        results: list[Target] = []
        for t in self.callee_targets(view, shape.get("callee") or {}, node, depth + 1):
            if t.kind == "class":
                results.append(
                    Target(
                        "instance",
                        t.locator,
                        t.scope,
                        tier=t.tier,
                        conditions=t.conditions,
                        exact=t.exact,
                    )
                )
            elif t.kind == "external" and t.name == "functools.partial":
                first = (shape.get("args") or [{}])[0]
                results += [
                    v.weaker("inferred", "PARTIAL_APPLICATION")
                    for v in self.value_targets(view, first, node, depth + 1)
                ]
            elif t.kind == "external":
                results.append(
                    Target(
                        "ext_instance",
                        name=_external_result(t.name or ""),
                        tier="inferred",
                        conditions=t.conditions + ("EXTERNAL_CALL_RESULT",),
                    )
                )
            elif t.kind == "scope" and t.locator and t.scope:
                made = self.views.get((t.locator, t.scope))
                kind = made.input.scope.callable_kind if made else None
                if made is not None and set(self.decorator_names(made)) & _CONTEXT_MANAGERS:
                    results.append(
                        Target(
                            "context_manager",
                            t.locator,
                            t.scope,
                            tier=t.tier,
                            conditions=t.conditions,
                        )
                    )
                elif kind in {"generator_function", "async_generator_function"}:
                    results.append(
                        Target(
                            "generator",
                            t.locator,
                            t.scope,
                            name=kind,
                            tier=t.tier,
                            conditions=t.conditions,
                        )
                    )
                elif kind == "coroutine_function":
                    results.append(replace(t, kind="coroutine"))
                else:
                    results += self.returned(t, depth + 1)
            elif t.kind == "instance" and t.locator and t.scope:
                call, _ = self.method((t.locator, t.scope), "__call__")
                results += (
                    self.returned(call.weaker(t.tier, *t.conditions), depth + 1)
                    if call is not None
                    else [_unknown("CALL_RESULT_UNKNOWN")]
                )
            elif t.kind == "ext_instance" and (t.name or "").endswith("sessionmaker"):
                results.append(
                    Target(
                        "ext_instance",
                        name="sqlalchemy.orm.Session",
                        tier="inferred",
                        conditions=t.conditions + ("SESSIONMAKER_CALL_RETURNS_SESSION",),
                    )
                )
            elif t.kind == "method_of_ext" and t.name and t.name.endswith("sessionmaker.begin"):
                results.append(
                    Target(
                        "ext_instance",
                        name="sqlalchemy.orm.Session",
                        tier="inferred",
                        conditions=t.conditions + ("SESSION_BEGIN_CONTEXT",),
                    )
                )
            else:
                results.append(_unknown("CALL_RESULT_UNKNOWN"))
        return results or [_unknown("CALL_RESULT_UNKNOWN")]

    # ----------------------------------------------------------------- imports and modules

    def import_target(
        self, locator: str, value: dict[str, Any], depth: int, bound: str | None = None
    ) -> list[Target]:
        module, name, level = (
            value.get("module") or "",
            value.get("name"),
            int(value.get("level") or 0),
        )
        resolved = self.modules.python(locator, module=module, name=name, level=level)
        undeclared = resolved.reason == "PACKAGE_NOT_DECLARED"
        if resolved.status == "external" or undeclared:
            # A package no manifest declares is still outside the repository when no repository
            # file could be meant; the missing declaration is stated.
            qual = f"{module}.{name}" if name else module
            if name is None and "." in module and bound == module.split(".")[0]:
                qual = bound  # ``import a.b`` binds ``a``
            return [
                Target(
                    "external",
                    name=qual,
                    tier="inferred" if undeclared else "derived",
                    conditions=(
                        f"EXTERNAL_PACKAGE:{module.split('.')[0]}",
                        *((resolved.reason,) if undeclared else resolved.conditions),
                    ),
                )
            ]
        if resolved.status != "resolved" or resolved.locator is None:
            code = "AMBIGUOUS" if resolved.status == "ambiguous" else "NOT_FOUND"
            return [
                Target(
                    "unknown",
                    name=f"IMPORT_{code}",
                    tier="unknown",
                    conditions=(f"IMPORT_{code}", resolved.reason),
                )
            ]
        if name is None or resolved.submodule:
            if name is None and "." in module and bound == module.split(".")[0]:
                # ``import a.b`` binds ``a``; attribute access walks submodules.
                head = self.modules.python(locator, module=module.split(".")[0])
                if head.status == "resolved" and head.locator:
                    return [Target("module", head.locator).weaker(head.tier, *head.conditions)]
            return [Target("module", resolved.locator).weaker(resolved.tier, *resolved.conditions)]
        return [
            t.weaker(resolved.tier, *resolved.conditions)
            for t in self.module_member(resolved.locator, name, depth + 1)
        ]

    def module_member(self, locator: str, name: str, depth: int) -> list[Target]:
        if depth > 6:
            return [_unknown("RESOLUTION_DEPTH")]
        module = self.views.get((locator, "m"))
        if module is not None and name in module.by_name:
            return self._bound(module, name, None, depth)
        found = self._exported(locator, name, depth)
        if found:
            return found
        if module is None:
            return [_unknown("MODULE_NOT_EXTRACTED")]
        if module.input.scope.summary.get("star_imports"):
            return [_unknown("STAR_IMPORT")]
        return [_unknown("NAME_NOT_FOUND_IN_MODULE")]

    # ----------------------------------------------------------------- types and classes

    def type_of(self, view: ScopeView, shape: dict[str, Any], depth: int) -> list[Target]:
        """Instance targets for an annotation: ``X``, ``m.X``, ``Annotated[X, …]``, unions and
        ``Optional``, ``type[X]`` and aliases of any of these."""
        k = shape.get("k")
        if depth > 8:
            return []
        if k == "union":
            items = [i for i in shape.get("items") or [] if i.get("t") != "none"]
            return self._alternatives(view, items, depth)
        if k == "subscript":
            head = shape.get("value") or {}
            head_name = _tail(head)
            index = shape.get("index") or []
            if head_name in {"Annotated", "Final", "ClassVar"} and index:
                return self.type_of(view, index[0], depth + 1)
            if head_name in {"Optional", "Union"} and index:
                items = [i for i in index if i.get("t") != "none"]
                return self._alternatives(view, items, depth)
            if head_name in {"type", "Type"} and index:
                return [
                    replace(t, kind="class", exact=False)
                    for t in self.type_of(view, index[0], depth + 1)
                    if t.kind == "instance"
                ]
            # Generic external types keep their head (``sessionmaker[Session]``).
            return self.type_of(view, head, depth + 1)
        if k in {"name", "attr"}:
            values: list[Target] = []
            for t in self.callee_targets(view, shape, None, min(depth + 1, 5)):
                if t.kind == "class":
                    values.append(
                        Target("instance", t.locator, t.scope, tier=t.tier, conditions=t.conditions)
                    )
                elif t.kind == "external":
                    values.append(
                        Target("ext_instance", name=t.name, tier=t.tier, conditions=t.conditions)
                    )
            if values:
                return values
            aliased = self.alias(view, shape, depth)
            if aliased is not None:
                return self.type_of(aliased[0], aliased[1], depth + 1)
        return []

    def _alternatives(
        self, view: ScopeView, items: list[dict[str, Any]], depth: int
    ) -> list[Target]:
        found = [t for item in items for t in self.type_of(view, item, depth + 1)]
        if len(items) < 2:
            return found
        return [t.weaker("inferred", "UNION_ALTERNATIVES") for t in found]

    def alias(
        self, view: ScopeView, shape: dict[str, Any], depth: int = 0
    ) -> tuple[ScopeView, dict[str, Any]] | None:
        """The aliased annotation behind ``Name = Annotated[…]`` or ``type Name = …``, possibly
        imported, with the scope that evaluates it."""
        found = self.definition(view, shape, depth)
        if found is None or found[1]["kind"] not in {"assign", "annassign", "type_alias"}:
            return None
        value = found[1].get("value") or {}
        return (
            (found[0], value) if value.get("k") in {"subscript", "union", "name", "attr"} else None
        )

    def param_targets(self, view: ScopeView, index: int, depth: int) -> list[Target]:
        scope = view.input.scope
        params = view.parameters
        if index >= len(params):
            return [_unknown("PARAMETER_UNKNOWN")]
        param = params[index]
        if index == 0 and scope.kind == "method":
            parent = scope.parent_key
            if parent and (view.input.locator, parent) in self.classes:
                decorators = {_tail(d) for d in scope.summary.get("decorators") or []}
                if "staticmethod" in decorators:
                    pass
                elif "classmethod" in decorators or scope.name in {
                    "__new__",
                    "__init_subclass__",
                    "__class_getitem__",
                }:
                    return [Target("class", view.input.locator, parent)]
                else:
                    return [Target("instance", view.input.locator, parent)]
        outer = self.parent_view(view) or view
        dependency = self.dependency(view, param)
        annotation = param.get("annotation")
        if annotation and str(param.get("kind")).startswith("variadic"):
            annotation = None
        if annotation:
            typed = self.type_of(outer, annotation, depth)
            if typed:
                return [t.weaker("inferred", "ANNOTATION_TRUSTED") for t in typed]
        if dependency is not None and dependency.provider is not None:
            for t in self.callee_targets(dependency.view, dependency.provider, None, depth + 1):
                provided = self.provider_type(t, depth)
                if provided is not None:
                    return [provided.weaker("inferred", "DEPENDS_PROVIDER_RETURN_TYPE")]
        return [
            Target(
                "param",
                view.input.locator,
                scope.key,
                name=param.get("name"),
                tier="unknown",
                conditions=("CALLABLE_PARAMETER",),
            )
        ]

    def provider_type(self, provider: Target, depth: int) -> Target | None:
        if provider.kind == "class" and provider.locator and provider.scope:
            return replace(provider, kind="instance")
        if provider.kind != "scope":
            return None
        view = self.views.get((provider.locator or "", provider.scope or ""))
        if view is None:
            return None
        found = self._yielded(view, depth) or self.returned(provider, depth + 1)
        return next((t for t in found if t.kind in {"instance", "ext_instance"}), None)

    # ----------------------------------------------------------------- FastAPI dependencies

    def dependency(self, view: ScopeView, param: dict[str, Any]) -> _Dependency | None:
        """The ``Depends``/``Security`` declaration of a parameter: its default, or the metadata
        of its ``Annotated`` annotation, written in place or through an alias."""
        outer = self.parent_view(view) or view
        found = self.depends(outer, param.get("default") or {})
        if found is not None:
            return replace(found, name=param.get("name"), annotation=param.get("annotation"))
        where, shape = outer, param.get("annotation") or {}
        for _ in range(6):
            if shape.get("k") == "subscript" and _tail(shape.get("value") or {}) == "Annotated":
                items = shape.get("index") or [{}]
                for extra in reversed(items[1:]):
                    found = self.depends(where, extra)
                    if found is not None:
                        return replace(found, name=param.get("name"), annotation=items[0])
                shape = items[0]
                continue
            if shape.get("k") not in {"name", "attr"}:
                return None
            aliased = self.alias(where, shape)
            if aliased is None:
                return None
            where, shape = aliased
        return None

    def depends(self, view: ScopeView, shape: dict[str, Any]) -> _Dependency | None:
        """``Depends(p)``/``Security(p)`` when the callee is bound to FastAPI's, under any name."""
        if shape.get("k") == "name":
            defined = self.definition(view, shape)
            value = (defined[1].get("value") or {}) if defined else {}
            return self.depends(defined[0], value) if defined and value.get("k") == "call" else None
        if shape.get("k") != "call":
            return None
        bound = self.callee_targets(view, shape.get("callee") or {}, None, 0)
        if not any(
            t.kind == "external"
            and (t.name or "").startswith("fastapi")
            and (t.name or "").rsplit(".", 1)[-1] in {"Depends", "Security"}
            for t in bound
        ):
            return None
        args = shape.get("args") or []
        provider = dict(args[0]) if args else None
        for kw in shape.get("kwargs") or []:
            if kw.get("kw") == "dependency":
                provider = dict(kw.get("shape") or {})
        return _Dependency(view, shape, provider)

    def mro(self, cls: tuple[str, str]) -> tuple[list[tuple[str, str]], bool]:
        """C3 linearisation over resolved repository bases; ``complete`` is False when a base is
        external (other than ``object``, ``ABC``, ``Generic`` and ``Protocol``) or unresolved:
        a method may then come from a base that is not visible (``MRO_INCOMPLETE``)."""
        if cls in self._mro:
            return self._mro[cls]
        self._mro[cls] = ([cls], False)  # cycle guard
        info = self.classes.get(cls)
        if info is None:
            return [cls], False
        defining = self.views.get(
            (info.locator, self.views[(info.locator, info.key)].input.scope.parent_key or "m")
        )
        complete = True
        base_mros: list[list[tuple[str, str]]] = []
        for base in info.bases:
            targets = self.base_targets(defining, base) if defining else []
            classes = [t for t in targets if t.kind == "class" and t.locator and t.scope]
            if len(classes) == 1 == len(targets):
                sub, ok = self.mro((classes[0].locator, classes[0].scope))  # type: ignore[arg-type]
                base_mros.append(list(sub))
                complete = complete and ok
            elif not (
                len(targets) == 1
                and (
                    targets[0].kind == "builtin"
                    and targets[0].name == "object"
                    or targets[0].kind == "external"
                    and targets[0].name in _INERT_BASES
                )
            ):
                complete = False
        merged = _c3([cls], base_mros + [[m[0] for m in base_mros]] if base_mros else [])
        result = (merged if merged is not None else [cls], complete and merged is not None)
        self._mro[cls] = result
        return result

    def base_targets(self, defining: ScopeView, base: dict[str, Any]) -> list[Target]:
        """A base class, without its type arguments (``Repo[Item]``)."""
        shape = base.get("value") or {} if base.get("k") == "subscript" else base
        return self.callee_targets(defining, shape, None, 1)

    def method(self, cls: tuple[str, str], name: str) -> tuple[Target | None, bool]:
        order, complete = self.mro(cls)
        found = self._method_in(order, name)
        if found is None:
            return None, complete
        sure = found.receiver == cls or complete
        return replace(
            found.weaker("derived" if sure else "inferred", *(() if sure else ("MRO_INCOMPLETE",))),
            receiver=cls,
        ), complete

    def _method_in(self, order: list[tuple[str, str]], name: str) -> Target | None:
        """The first definition of ``name`` in an MRO; ``receiver`` is the defining class."""
        for item in order:
            info = self.classes.get(item)
            if info and name in info.methods:
                return Target("scope", item[0], info.methods[name], receiver=item)
        return None

    def subclasses(self, cls: tuple[str, str]) -> list[tuple[str, str]]:
        if self._subclasses is None:
            found: dict[tuple[str, str], list[tuple[str, str]]] = {}
            for other in self.classes:
                for base in self.mro(other)[0]:
                    if base != other:
                        found.setdefault(base, []).append(other)
            self._subclasses = found
        return self._subclasses.get(cls, [])

    def _field_annotation(
        self, cls: tuple[str, str], attribute: str
    ) -> tuple[ScopeView, dict[str, Any]] | None:
        """The declared type of an attribute: ``x: T`` in a class body or ``self.x: T``."""
        for item in self.mro(cls)[0]:
            body = self.views.get(item)
            for binding in body.by_name.get(attribute, []) if body else []:
                if binding["kind"] == "annotation" and body is not None:
                    return body, (binding.get("value") or {}).get("shape") or {}
            for view, name in self._method_views(item):
                for binding in view.by_name.get(f"{name}.{attribute}", []):
                    if binding["kind"] == "attribute_annotation":
                        return view, (binding.get("value") or {}).get("shape") or {}
        return None

    def _method_views(self, cls: tuple[str, str]) -> list[tuple[ScopeView, str]]:
        """A class's methods with the name of their first parameter, ``__init__`` first."""
        info = self.classes.get(cls)
        found: list[tuple[ScopeView, str]] = []
        for method in sorted(info.methods, key=lambda n: (n != "__init__", n)) if info else ():
            assert info is not None
            view = self.views.get((cls[0], info.methods[method]))
            if view is not None and view.parameters:
                found.append((view, str(view.parameters[0].get("name"))))
        return found

    def field_type(self, cls: tuple[str, str], attribute: str) -> list[Target]:
        """``self.attr``: its declared type, else every value the class and its bases store in
        it. Different stored types are alternatives; a store that does not resolve is stated."""
        key = (cls, attribute)
        if key in self._fields:
            return self._fields[key]
        if ("field", *key) in self._active:
            self._cut += 1
            return [_unknown("FIELD_TYPE_RECURSION")]
        cut = self._cut
        self._active.add(("field", *key))
        try:
            values = self._field_types(cls, attribute)
        finally:
            self._active.discard(("field", *key))
        if self._cut == cut:
            self._fields[key] = values
        return values

    def _field_types(self, cls: tuple[str, str], attribute: str) -> list[Target]:
        declared = self._field_annotation(cls, attribute)
        if declared is not None:
            typed = self.type_of(declared[0], declared[1], 1)
            if typed:
                return [t.weaker("inferred", "FIELD_ANNOTATION_TRUSTED") for t in typed]
        found: list[Target] = []
        unresolved = False
        for item in self.mro(cls)[0]:
            body = self.views.get(item)
            stores = [
                (body, binding)
                for binding in (body.by_name.get(attribute, []) if body else [])
                if binding["kind"] in {"assign", "annassign"}
            ]
            for view, name in self._method_views(item):
                stores += [
                    (view, binding)
                    for binding in view.by_name.get(f"{name}.{attribute}", [])
                    if binding["kind"] == "attribute_store"
                ]
            for owner, store in stores:
                value = store.get("value") or {}
                if owner is None or value.get("t") == "none":
                    continue
                made = self.value_targets(owner, value, store["node"], 1)
                found += [t for t in made if t.kind in _VALUES]
                unresolved = unresolved or any(t.kind not in _VALUES for t in made)
        if not found:
            return [_unknown("RECEIVER_TYPE_UNKNOWN")]
        values = self._merge(found, 1)
        conditions = (
            "FIELD_TYPE_FROM_ASSIGNMENT",
            *(("FIELD_ASSIGNED_SEVERAL_TYPES",) if len(values) > 1 else ()),
            *(("FIELD_STORE_UNRESOLVED",) if unresolved else ()),
        )
        return [t.weaker("inferred", *conditions) for t in values]

    # ----------------------------------------------------------------- callees

    def callee_targets(
        self, view: ScopeView, shape: dict[str, Any], node: int | None, depth: int = 0
    ) -> list[Target]:
        k = shape.get("k")
        if k == "name":
            return self.lookup(view, shape["id"], node, depth)
        if k == "attr":
            return self.attribute(view, shape, node, depth, final=True)
        if k == "call":
            return [_unknown("CALL_RESULT_RECEIVER")]
        if k == "subscript":
            return [_unknown("SUBSCRIPT_CALLEE")]
        return [_unknown("DYNAMIC_CALLEE")]

    def attribute(
        self,
        view: ScopeView,
        shape: dict[str, Any],
        node: int | None,
        depth: int,
        *,
        final: bool,
        read: list[Target] | None = None,
    ) -> list[Target]:
        """Follow an attribute chain. ``read`` collects the property getters it runs."""
        root = shape.get("root") or {}
        path = list(shape.get("path") or [])
        if root.get("k") == "call" and _tail(root.get("callee") or {}) == "super":
            current = self._super(view)
        elif root.get("k") == "name":
            current = self.lookup(view, root["id"], node, depth)
        elif root.get("k") == "call":
            current = self.call_result(view, root, node, depth)
        else:
            return [
                _unknown("SUBSCRIPT_CALLEE" if root.get("k") == "subscript" else "DYNAMIC_RECEIVER")
            ]
        for index, attribute in enumerate(path):
            last = index == len(path) - 1
            nxt: list[Target] = []
            for t in current:
                for found in self._member(t, attribute, last and final, depth):
                    getter = self._getter(found)
                    if getter is None:
                        nxt.append(found)
                        continue
                    if read is not None:
                        read.append(found)
                    nxt += [
                        _unknown("PROPERTY_VALUE_UNKNOWN") if v.kind == "unknown" else v
                        for v in self.returned(found, depth + 1)
                    ]
            current = self._merge(nxt, 1)
        return current

    def _getter(self, t: Target) -> ScopeView | None:
        """The method behind a property found through an instance."""
        if t.kind != "scope" or t.receiver is None:
            return None
        view = self.views.get((t.locator or "", t.scope or ""))
        if view is None or view.input.scope.kind != "method":
            return None
        names = set(self.decorator_names(view))
        return view if names & {"property", "functools.cached_property"} else None

    def _super(self, view: ScopeView) -> list[Target]:
        cursor: ScopeView | None = view
        while cursor is not None and cursor.input.scope.kind != "method":
            cursor = self.parent_view(cursor)
        if cursor is None or not cursor.input.scope.parent_key:
            return [_unknown("SUPER_OUTSIDE_METHOD")]
        cls = (cursor.input.locator, cursor.input.scope.parent_key)
        order, _ = self.mro(cls)
        if len(order) < 2:
            return [_unknown("MRO_INCOMPLETE")]
        return [Target("super", *cls)]

    def _member(self, t: Target, attribute: str, final: bool, depth: int) -> list[Target]:
        if t.kind == "module" and t.locator:
            return [
                x.weaker(t.tier, *t.conditions)
                for x in self.module_member(t.locator, attribute, depth + 1)
            ]
        if t.kind == "super" and t.locator and t.scope:
            cls = (t.locator, t.scope)
            order, complete = self.mro(cls)
            found = self._method_in(order[1:], attribute)
            if found is None:
                return [_unknown("ATTRIBUTE_NOT_FOUND" if complete else "MRO_INCOMPLETE")]
            weak = () if complete else ("MRO_INCOMPLETE",)
            return [
                replace(
                    found.weaker("derived" if complete else "inferred", *weak),
                    receiver=cls,
                    after=True,
                )
            ]
        if t.kind in {"class", "instance"} and t.locator and t.scope:
            cls = (t.locator, t.scope)
            found, complete = self.method(cls, attribute)
            if found is not None:
                return [replace(found.weaker(t.tier, *t.conditions), exact=t.exact)]
            if t.kind == "instance":
                typed = self.field_type(cls, attribute)
                if any(x.kind != "unknown" for x in typed):
                    return [x.weaker(t.tier, *t.conditions) for x in typed]
            below = not t.exact and any(
                self._method_in(self.mro(sub)[0], attribute) for sub in self.subclasses(cls)
            )
            return [
                Target(
                    "unknown",
                    name="ATTRIBUTE_ONLY_IN_SUBCLASSES"
                    if below
                    else "ATTRIBUTE_NOT_FOUND"
                    if complete
                    else "MRO_INCOMPLETE",
                    scope=attribute if below else None,
                    tier="unknown",
                    receiver=cls if below else None,
                )
            ]
        if t.kind == "external":
            return [
                Target(
                    "external", name=f"{t.name}.{attribute}", tier=t.tier, conditions=t.conditions
                )
            ]
        if t.kind == "ext_instance":
            return [
                Target(
                    "method_of_ext",
                    name=f"{t.name}.{attribute}",
                    tier=t.tier,
                    conditions=t.conditions,
                )
            ]
        if t.kind == "generator" and attribute in _GENERATOR_METHODS:
            return [replace(t, kind="generator_method", name=attribute)]
        if t.kind == "param":
            return [_unknown("RECEIVER_TYPE_UNKNOWN")]
        if t.kind == "unknown":
            return [t]
        return [_unknown("RECEIVER_TYPE_UNKNOWN")]

    # ----------------------------------------------------------------- emission

    def run(self) -> None:
        for (locator, key), view in sorted(self.views.items()):
            sc = view.input
            decorators = self.decorator_names(view)
            cls = (locator, key if sc.scope.kind == "class_body" else sc.scope.parent_key or "")
            node = self.em.node(
                scope_key(locator, key),
                "function" if sc.scope.kind in {"function", "method"} else "scope",
                sc.scope.name or sc.scope.kind,
                locator,
                {
                    "kind": sc.scope.kind,
                    "callable_kind": sc.scope.callable_kind,
                    "scope": key,
                    "truncated": sc.scope.truncated,
                    "identity": self.identity_of.get((locator, key)),
                    "language": "Python",
                    **({"decorators": decorators} if decorators else {}),
                    # A base that is not visible may call or override members of the class.
                    **(
                        {"bases_incomplete": True}
                        if sc.scope.kind in {"method", "class_body"}
                        and cls in self.classes
                        and not self.mro(cls)[1]
                        else {}
                    ),
                    **self._unresolved_references(view),
                },
                [self.em.scope_ev(sc)],
            )
            if sc.scope.truncated:
                self.em.diagnose("FLOW_SCOPE_TRUNCATED", node, limit=sc.scope.truncated)
            if sc.scope.kind == "module":
                self.em.entry("module", locator, locator, node, locator, [self.em.scope_ev(sc)])
            elif sc.scope.kind in {"function", "method"} and any(
                name.startswith(("typer.", "click.")) and name.rsplit(".", 1)[-1] in _CLI_TAILS
                for name in self.decorator_names(view)
            ):
                self.em.entry(
                    "cli_command",
                    f"{locator}#{key}",
                    sc.scope.name or key,
                    node,
                    locator,
                    [self.em.scope_ev(sc)],
                )
            for callsite in sc.scope.callsites:
                self.callsite(view, callsite)
            self.declarations(view)
            self.references(view)
            self.iteration(view)
            self.managers(view)
            self.transactions(view)
            for cfg_node, executed in sc.scope.summary.get("executes") or []:
                if executed:
                    self.em.edge(
                        "invokes",
                        node,
                        scope_key(locator, executed),
                        "observed",
                        RULES["py_async"],
                        (),
                        {"phase": "definition", "cfg_node": cfg_node},
                        [self.em.scope_ev(sc)],
                    )
        for locator, key in anonymous_values(self.views):
            view = self.views[(locator, key)]
            self.em.uses(
                "references_value",
                scope_key(locator, view.input.scope.parent_key or "m"),
                [
                    (
                        scope_key(locator, key),
                        "observed",
                        ("FUNCTION_VALUE_CREATED_HERE",),
                        view.input.scope.span.start_line,
                    )
                ],
                RULES["references"],
                [self.em.scope_ev(view.input)],
            )

    def callsite(self, view: ScopeView, callsite: FlowCallsite) -> None:
        sc, em = view.input, self.em
        key = call_key(sc.locator, sc.scope.key, callsite.ordinal)
        ev = em.callsite_ev(sc, callsite)
        em.node(
            key,
            "callsite",
            _label(callsite.callee),
            sc.locator,
            {
                "ordinal": callsite.ordinal,
                "cfg_node": callsite.cfg_node,
                "copies": list(callsite.copies),
                "awaited": callsite.awaited,
                "line": callsite.span.start_line,
                "language": "Python",
            },
            [ev],
        )
        em.edge(
            "contains_callsite",
            scope_key(sc.locator, sc.scope.key),
            key,
            "observed",
            RULES["py_resolution"],
            (),
            {"ordinal": callsite.ordinal},
            [ev],
        )
        targets = [called for t in self.targets(view, callsite) for called in self.called(t)]
        if len(targets) > FANOUT:
            em.edge(
                "unresolved",
                key,
                None,
                "unknown",
                RULES["py_resolution"],
                ("DISPATCH_FANOUT",),
                {},
                [ev],
            )
            return
        for t in targets:
            self.emit_target(view, callsite, key, ev, t)
        self.frameworks(view, callsite, key, ev, targets)

    def targets(self, view: ScopeView, callsite: FlowCallsite) -> list[Target]:
        """Resolved callees of a callsite, computed once."""
        key = (view.input.locator, view.input.scope.key, callsite.ordinal)
        if key not in self._called:
            self._called[key] = self.callee_targets(view, callsite.callee, callsite.cfg_node)
        return self._called[key]

    def called(self, t: Target) -> list[Target]:
        """What runs when ``t`` is called: an instance runs its class's ``__call__``."""
        if t.kind != "instance":
            return [t]
        return [
            x if x.kind != "unknown" else _unknown("INSTANCE_NOT_CALLABLE")
            for x in self._member(t, "__call__", True, 1)
        ]

    def emit_target(
        self, view: ScopeView, callsite: FlowCallsite, key: str, ev: str, t: Target
    ) -> None:
        em = self.em
        rule = RULES["py_resolution"]
        if t.kind == "scope" and t.locator and t.scope:
            target = scope_key(t.locator, t.scope)
            callee = self.views.get((t.locator, t.scope))
            if callee is not None and not self._transparent(callee):
                t = t.weaker("inferred", "DECORATOR_MAY_WRAP")
            em.edge("resolves_to", key, target, t.tier, rule, t.conditions, {}, [ev])
            relation = _invocation(
                callee.input.scope.callable_kind if callee else "sync_function", callsite.awaited
            )
            attributes: dict[str, Any] = {"awaited": callsite.awaited}
            conditions = t.conditions
            if callee is not None and relation in {"invokes", "awaits"}:
                returns = self._never_returns(callee)
                if returns is not None:
                    attributes["normal_continuation"] = False
                    conditions = tuple(sorted({*conditions, returns}))
                if self._protocol_method(callee):
                    conditions = tuple(sorted({*conditions, "PROTOCOL_METHOD_STUB"}))
            em.edge(
                relation,
                key,
                target,
                t.tier,
                RULES["py_async"],
                conditions,
                attributes,
                [ev],
            )
            self.callbacks(view, callsite, key, ev, callee)
            if t.tier != "unknown" and callee and callee.input.scope.kind == "method":
                self.dispatch(key, ev, t)
                if not t.after:
                    self.protocol_candidates(key, ev, callee)
        elif t.kind == "generator_method" and t.locator and t.scope:
            relation, thrown = _GENERATOR_METHODS[t.name or ""]
            em.edge(
                relation,
                key,
                scope_key(t.locator, t.scope),
                t.tier,
                RULES["py_async"],
                tuple(sorted({*t.conditions, "GENERATOR_STATE_NOT_TRACKED"})),
                {"method": t.name, **({"exception": thrown} if thrown else {})},
                [ev],
            )
        elif t.kind == "class" and t.locator and t.scope:
            self.construct(callsite, key, ev, t)
        elif t.kind in {"external", "method_of_ext", "ext_instance"}:
            package = (t.name or "?").split(".")[0]
            boundary = em.node(
                f"external:{package}", "integration_boundary", package, None, {"package": package}
            )
            em.edge(
                "unresolved",
                key,
                None,
                "unknown",
                rule,
                (f"EXTERNAL_PACKAGE:{package}",),
                {"qualified": t.name},
                [ev],
            )
            process_exit = t.kind == "external" and t.name in {"sys.exit", "os._exit"}
            em.edge(
                "crosses_boundary",
                key,
                boundary,
                "derived" if t.kind == "external" else "inferred",
                rule,
                (*t.conditions, *(("PROCESS_EXIT",) if process_exit else ())),
                {"qualified": t.name, **({"normal_continuation": False} if process_exit else {})},
                [ev],
            )
        elif t.kind == "builtin":
            em.edge(
                "unresolved", key, None, "unknown", rule, ("BUILTIN",), {"builtin": t.name}, [ev]
            )
            if t.name in {"next", "anext"}:
                first = next((a for a in callsite.arguments if a.get("pos") == 0), None)
                for g in self.value_targets(
                    view, (first or {}).get("shape") or {}, callsite.cfg_node, 0
                ):
                    if g.kind == "generator" and g.locator and g.scope:
                        em.edge(
                            "resumes",
                            key,
                            scope_key(g.locator, g.scope),
                            g.tier,
                            RULES["py_async"],
                            tuple(sorted({*g.conditions, "GENERATOR_STATE_NOT_TRACKED"})),
                            {"method": t.name},
                            [ev],
                        )
        else:
            code = t.name if t.kind == "unknown" and t.name else "CALLABLE_" + t.kind.upper()
            em.edge(
                "unresolved",
                key,
                None,
                "unknown",
                rule,
                tuple(sorted({code, *t.conditions})),
                {},
                [ev],
            )
            if code == "ATTRIBUTE_ONLY_IN_SUBCLASSES" and t.receiver is not None:
                self._candidates(key, ev, t.receiver, str(t.scope), None, False)

    def dispatch(self, key: str, ev: str, t: Target) -> None:
        """Overrides the receiver may select at run time. None when its class is exact."""
        callee = self.views.get((t.locator or "", t.scope or ""))
        if t.exact or t.receiver is None or callee is None or not callee.input.scope.name:
            return
        self._candidates(
            key, ev, t.receiver, callee.input.scope.name, (t.locator or "", t.scope or ""), t.after
        )

    def _candidates(
        self,
        key: str,
        ev: str,
        receiver: tuple[str, str],
        name: str,
        found: tuple[str, str] | None,
        after: bool,
    ) -> None:
        """``dispatch_candidate`` edges for subclasses of ``receiver``. ``after`` looks the name
        up behind ``receiver`` in each subclass's MRO, as a cooperative ``super()`` call does."""
        candidates: dict[tuple[str, str], None] = {}
        for sub in self.subclasses(receiver):
            order = self.mro(sub)[0]
            chosen = self._method_in(order[order.index(receiver) + 1 :] if after else order, name)
            if chosen is not None and (chosen.locator or "", chosen.scope or "") != found:
                candidates[(chosen.locator or "", chosen.scope or "")] = None
        if len(candidates) > FANOUT:
            self.em.edge(
                "unresolved",
                key,
                None,
                "unknown",
                RULES["py_resolution"],
                ("DISPATCH_FANOUT",),
                {"candidates": len(candidates)},
                [ev],
            )
            return
        for locator, scope in sorted(candidates):
            self.em.edge(
                "dispatch_candidate",
                key,
                scope_key(locator, scope),
                "inferred",
                RULES["py_resolution"],
                ("COOPERATIVE_SUPER_CANDIDATES" if after else "VIRTUAL_DISPATCH_CANDIDATES",),
                {},
                [ev],
            )

    # ----------------------------------------------------------------- declarations and values

    def _use(self, relation: str, view: ScopeView, uses: list[tuple[Target, int | None]]) -> None:
        self.em.uses(
            relation,
            scope_key(view.input.locator, view.input.scope.key),
            [
                (scope_key(t.locator, t.scope), t.tier, t.conditions, line)
                for t, line in uses
                if t.kind in {"scope", "class"} and t.locator and t.scope
            ],
            RULES["references"],
            [self.em.scope_ev(view.input)],
        )

    def declarations(self, view: ScopeView) -> None:
        """``decorated_by``, ``inherits`` and ``references_type`` of one declaration."""
        scope, outer = view.input.scope, self.parent_view(view) or view
        line = scope.span.start_line
        self._use(
            "decorated_by",
            view,
            [
                (t, line)
                for d in scope.summary.get("decorators") or []
                for t in self.callee_targets(
                    outer, (d.get("callee") if d.get("k") == "call" else d) or {}, None
                )
            ],
        )
        if scope.kind == "class_body":
            self._use(
                "inherits",
                view,
                [
                    (t, line)
                    for base in scope.summary.get("bases") or []
                    for t in self.base_targets(outer, base)
                ],
            )
        annotations = [
            (outer, shape)
            for shape in (
                *(p.get("annotation") for p in view.parameters),
                scope.summary.get("return_annotation"),
            )
            if shape
        ] + [
            (view, (b.get("value") or {}).get("shape") or {})
            for b in view.bindings
            if b["kind"] in {"annotation", "attribute_annotation"}
        ]
        self._use(
            "references_type",
            view,
            [
                (t, line)
                for owner, shape in annotations
                for name in _names(shape)
                for t in self.callee_targets(owner, name, None)
                if t.kind == "class"
            ],
        )

    def references(self, view: ScopeView) -> None:
        """Functions and classes read as values (``references_value``) and property getters an
        attribute read runs (``reads_property``). A callee is a callsite, not a reference."""
        values: list[tuple[Target, int | None]] = []
        getters: list[tuple[Target, int | None]] = []
        for ref in view.input.scope.summary.get("value_refs") or []:
            shape, line = ref["shape"], ref.get("line")
            read: list[Target] = []
            if shape.get("k") == "attr":
                found = self.attribute(view, shape, ref["node"], 0, final=False, read=read)
            else:
                found = self.lookup(view, shape["id"], ref["node"])
            getters += [(t, line) for t in read]
            if not ref.get("receiver") and not read:
                values += [(t, line) for t in found]
        self._use("references_value", view, values)
        self._use("reads_property", view, getters)

    def _unresolved_references(self, view: ScopeView) -> dict[str, Any]:
        """Names of repository declarations a scope reads without the read being resolved. They
        are possible uses, so "nothing uses it" cannot be claimed for those names."""
        names: set[str] = set()
        for ref in view.input.scope.summary.get("value_refs") or []:
            shape = ref["shape"]
            tail = _tail(shape)
            if ref.get("receiver") or tail not in self.known:
                continue
            found = (
                self.attribute(view, shape, ref["node"], 0, final=False)
                if shape.get("k") == "attr"
                else self.lookup(view, shape["id"], ref["node"])
            )
            if not found or any(t.kind in {"unknown", "param"} for t in found):
                names.add(tail)
        values: dict[str, Any] = {}
        if names:
            values["unresolved_references"] = sorted(names)[:UNRESOLVED_NAMES]
        if len(names) > UNRESOLVED_NAMES or view.input.scope.summary.get("value_refs_dropped"):
            values["unresolved_references_truncated"] = True
        return values

    def callbacks(
        self, view: ScopeView, callsite: FlowCallsite, key: str, ev: str, callee: ScopeView | None
    ) -> None:
        if callee is None:
            return
        indexes = set(callee.input.scope.summary.get("invokes_parameter") or [])
        if not indexes:
            return
        names = {p["index"]: p["name"] for p in callee.parameters}
        offset = (
            1 if callee.input.scope.kind == "method" and callsite.callee.get("k") == "attr" else 0
        )
        for argument in callsite.arguments:
            index = argument.get("pos")
            matched = (index is not None and index + offset in indexes) or (
                argument.get("kw") and any(names.get(i) == argument.get("kw") for i in indexes)
            )
            if not matched:
                continue
            for t in self.value_targets(view, argument.get("shape") or {}, callsite.cfg_node, 0):
                if t.kind == "scope" and t.locator and t.scope:
                    self.em.edge(
                        "invokes_callback",
                        key,
                        scope_key(t.locator, t.scope),
                        "inferred",
                        RULES["py_resolution"],
                        ("CALLBACK_INVOKED_BY_CALLEE", *t.conditions),
                        {},
                        [ev],
                    )

    def construct(self, callsite: FlowCallsite, key: str, ev: str, cls_t: Target) -> None:
        em, rule = self.em, RULES["py_construction"]
        cls = (cls_t.locator or "", cls_t.scope or "")
        info = self.classes[cls]
        target = scope_key(*cls)
        em.edge(
            "resolves_to",
            key,
            target,
            cls_t.tier,
            RULES["py_resolution"],
            cls_t.conditions,
            {},
            [ev],
        )
        defining = self.views.get((info.locator, self.views[cls].input.scope.parent_key or "m"))
        if not self._transparent(self.views[cls]):
            em.edge("constructs", key, target, "inferred", rule, ("DECORATOR_MAY_WRAP",), {}, [ev])
        for kw in info.keywords:
            if kw.get("kw") == "metaclass":
                meta = (
                    self.callee_targets(defining, kw.get("shape") or {}, None) if defining else []
                )
                calls = [
                    self.method((m.locator or "", m.scope or ""), "__call__")[0]
                    for m in meta
                    if m.kind == "class"
                ]
                if any(c is not None for c in calls):
                    em.edge(
                        "constructs",
                        key,
                        target,
                        "unknown",
                        rule,
                        ("METACLASS_CALL_OVERRIDE",),
                        {},
                        [ev],
                    )
                    for c in calls:
                        if c is not None:
                            em.edge(
                                "dispatch_candidate",
                                key,
                                scope_key(c.locator or "", c.scope or ""),
                                "inferred",
                                rule,
                                ("METACLASS_CALL_OVERRIDE",),
                                {},
                                [ev],
                            )
                    return
                if not (len(meta) == 1 and meta[0].kind == "builtin"):
                    em.edge(
                        "constructs",
                        key,
                        target,
                        "inferred",
                        rule,
                        ("METACLASS_NOT_RESOLVED",),
                        {},
                        [ev],
                    )
        order, complete = self.mro(cls)
        base_names = {_tail(b) for b in info.bases}
        if base_names & {"Enum", "IntEnum", "StrEnum", "Flag", "IntFlag"}:
            em.edge("constructs", key, target, "derived", rule, ("ENUM_CALL_IS_LOOKUP",), {}, [ev])
            return
        if (
            base_names & {"BaseModel", "BaseSettings", "SQLModel"}
            or not complete
            and _framework_base(info)
        ):
            em.edge(
                "constructs",
                key,
                target,
                "inferred",
                rule,
                ("CONSTRUCTION_FRAMEWORK_NOT_MODELLED",),
                {},
                [ev],
            )
        new, _ = self.method(cls, "__new__")
        init, _ = self.method(cls, "__init__")
        other = new is not None and self._new_returns_other(new, cls)
        em.edge(
            "constructs",
            key,
            target,
            cls_t.tier if complete and not other else "inferred",
            rule,
            (
                *(() if complete else ("MRO_INCOMPLETE",)),
                *(("NEW_RETURNS_OTHER_TYPE",) if other else ()),
            ),
            {"init_skipped": True} if other else {},
            [ev],
        )
        if new is not None:
            em.edge(
                "invokes",
                key,
                scope_key(new.locator or "", new.scope or ""),
                new.tier,
                rule,
                new.conditions,
                {"phase": "__new__"},
                [ev],
            )
        if other:
            return
        if init is not None:
            conditions = list(init.conditions)
            tier = init.tier
            if new is not None and not self._new_returns_super(new):
                conditions.append("INIT_CONDITIONAL_ON_NEW_RESULT")
                tier = "inferred"
            em.edge(
                "invokes",
                key,
                scope_key(init.locator or "", init.scope or ""),
                tier,
                rule,
                tuple(conditions),
                {"phase": "__init__"},
                [ev],
            )
            return
        generated = self._dataclass_init(info, defining)
        if generated:
            post, _ = self.method(cls, "__post_init__")
            if post is not None:
                em.edge(
                    "invokes",
                    key,
                    scope_key(post.locator or "", post.scope or ""),
                    "inferred",
                    rule,
                    ("DATACLASS_GENERATED_INIT",),
                    {"phase": "__post_init__"},
                    [ev],
                )

    # ----------------------------------------------------------------- decorators and protocols

    def decorator_names(self, view: ScopeView) -> list[str]:
        """Qualified names of a scope's decorators (``?`` when a decorator does not resolve)."""
        cached = self._decorators.get((view.input.locator, view.input.scope.key))
        if cached is not None:
            return cached
        names: list[str] = []
        defining = self.parent_view(view)
        for decorator in view.input.scope.summary.get("decorators") or []:
            shape = decorator.get("callee") if decorator.get("k") == "call" else decorator
            shape = shape or {}
            if shape.get("k") == "attr" and (shape.get("path") or [None])[-1] in {
                "setter",
                "getter",
                "deleter",
            }:
                names.append("property")
                continue
            targets = self.callee_targets(defining, shape, None) if defining else []
            resolved = [
                t.name or ""
                for t in targets
                if t.kind in {"external", "method_of_ext", "builtin"} and t.name
            ]
            names.append(resolved[0] if len(resolved) == 1 == len(targets) else "?")
        self._decorators[(view.input.locator, view.input.scope.key)] = names
        return names

    def _transparent(self, view: ScopeView) -> bool:
        for name in self.decorator_names(view):
            if name in _TRANSPARENT_DECORATORS or name in _CONTEXT_MANAGERS:
                continue
            if name.startswith(_REGISTRATION_PREFIXES) and (
                name.rsplit(".", 1)[-1] in _REGISTRATION_TAILS or name.startswith("pytest.mark")
            ):
                continue
            return False
        return True

    def _never_returns(self, callee: ScopeView) -> str | None:
        summary = callee.input.scope.summary
        annotation = summary.get("return_annotation")
        defining = self.parent_view(callee)
        if annotation and defining is not None:
            for t in self.callee_targets(defining, annotation, None):
                if t.kind == "external" and t.name in _NORETURN:
                    return "NORETURN_ANNOTATION_TRUSTED"
        if summary.get("normal_exit_reachable") is False and not summary.get("truncated"):
            return "CALLEE_NEVER_RETURNS"
        return None

    def _is_protocol(self, cls: tuple[str, str]) -> bool:
        if cls not in self._protocols:
            info = self.classes.get(cls)
            defining = (
                self.views.get((info.locator, self.views[cls].input.scope.parent_key or "m"))
                if info
                else None
            )
            self._protocols[cls] = bool(
                info
                and defining
                and any(
                    t.kind == "external"
                    and t.name in {"typing.Protocol", "typing_extensions.Protocol"}
                    for base in info.bases
                    for t in self.callee_targets(defining, base, None)
                )
            )
        return self._protocols[cls]

    def _protocol_method(self, callee: ScopeView) -> bool:
        parent = callee.input.scope.parent_key
        return (
            callee.input.scope.kind == "method"
            and parent is not None
            and self._is_protocol((callee.input.locator, parent))
        )

    def protocol_candidates(self, key: str, ev: str, callee: ScopeView | None) -> None:
        """Structural implementations of a ``Protocol`` method: repository classes defining every
        public method of the protocol (``PROTOCOL_IMPLEMENTATION_CANDIDATES``, capped)."""
        if callee is None or not self._protocol_method(callee):
            return
        protocol = (callee.input.locator, callee.input.scope.parent_key or "")
        required = {m for m in self.classes[protocol].methods if not m.startswith("_")}
        name = callee.input.scope.name or ""
        candidates = [
            (cls, info.methods[name])
            for cls, info in sorted(self.classes.items())
            if cls != protocol
            and not self._is_protocol(cls)
            and name in info.methods
            and required <= set(info.methods)
        ]
        if len(candidates) > FANOUT:
            self.em.edge(
                "unresolved",
                key,
                None,
                "unknown",
                RULES["py_resolution"],
                ("DISPATCH_FANOUT", "PROTOCOL_IMPLEMENTATION_CANDIDATES"),
                {},
                [ev],
            )
            return
        for cls, method in candidates:
            self.em.edge(
                "dispatch_candidate",
                key,
                scope_key(cls[0], method),
                "inferred",
                RULES["py_resolution"],
                ("PROTOCOL_IMPLEMENTATION_CANDIDATES",),
                {},
                [ev],
            )

    # ----------------------------------------------------------------- generators and managers

    def iteration(self, view: ScopeView) -> None:
        """``for x in g`` over a generator iterator: ``iterates`` (resumptions until exhaustion
        or ``break``; generator finalisation is not modelled)."""
        sc = view.input
        for binding in view.bindings:
            value = binding.get("value") or {}
            if binding["kind"] != "for_target" or value.get("k") != "iter_item":
                continue
            source = value.get("from") or {}
            for g in self.value_targets(view, source, binding["node"], 0):
                if g.kind != "generator" or not g.locator or not g.scope:
                    continue
                ordinal = source.get("callsite") if source.get("k") == "call" else None
                origin = (
                    call_key(sc.locator, sc.scope.key, int(ordinal))
                    if ordinal is not None
                    else scope_key(sc.locator, sc.scope.key)
                )
                callsite = next((c for c in sc.scope.callsites if c.ordinal == ordinal), None)
                self.em.edge(
                    "iterates",
                    origin,
                    scope_key(g.locator, g.scope),
                    g.tier,
                    RULES["py_async"],
                    tuple(sorted({*g.conditions, "GENERATOR_FINALIZATION_NOT_MODELLED"})),
                    {"async": bool(value.get("async")), "cfg_node": binding["node"]},
                    [self.em.callsite_ev(sc, callsite) if callsite else self.em.scope_ev(sc)],
                    "" if ordinal is not None else f"node:{binding['node']}",
                )

    def managers(self, view: ScopeView) -> None:
        """``with m(...)`` where ``m`` is a ``@contextmanager`` generator: entering resumes the
        body to its ``yield``; leaving resumes it normally or throws into it, so the generator's
        own ``except``/``finally`` decide suppression (``SUPPRESSION_DECIDED_BY_GENERATOR``)."""
        sc = view.input
        for callsite, _ in self.with_items(view):
            key = call_key(sc.locator, sc.scope.key, callsite.ordinal)
            for t in self.callee_targets(view, callsite.callee, callsite.cfg_node):
                made = (
                    self.views.get((t.locator or "", t.scope or "")) if t.kind == "scope" else None
                )
                if made is None or not set(self.decorator_names(made)) & _CONTEXT_MANAGERS:
                    continue
                target = scope_key(made.input.locator, made.input.scope.key)
                ev = self.em.callsite_ev(sc, callsite)
                for phase, attributes in (
                    ("enter", {"phase": "enter", "until": "first_yield"}),
                    (
                        "exit",
                        {
                            "phase": "exit",
                            "normal": "resume_normal",
                            "exceptional": "resume_throw",
                        },
                    ),
                ):
                    self.em.edge(
                        "resumes",
                        key,
                        target,
                        t.tier,
                        RULES["py_async"],
                        tuple(
                            sorted(
                                {
                                    *t.conditions,
                                    "CONTEXTMANAGER_GENERATOR",
                                    *(
                                        ("SUPPRESSION_DECIDED_BY_GENERATOR",)
                                        if phase == "exit"
                                        else ()
                                    ),
                                }
                            )
                        ),
                        attributes,
                        [ev],
                        phase,
                    )

    def transactions(self, view: ScopeView) -> None:
        """``with session.begin()`` / ``begin_nested()`` / ``sessionmaker.begin()``: a
        ``transaction_boundary`` that commits on normal and rolls back on exceptional completion
        of the body (CFG completion kinds). Body operations on the **same session identity**
        (the same reaching definitions of the receiver, or the ``as`` value of this item) get
        ``in_transaction``; others get no claim."""
        sc, em, rule = view.input, self.em, RULES["sqlalchemy"]
        for callsite, statement in self.with_items(view):
            targets = self.callee_targets(view, callsite.callee, callsite.cfg_node)
            begins = [
                t
                for t in targets
                if t.kind == "method_of_ext"
                and (t.name or "").startswith("sqlalchemy")
                and (t.name or "").rsplit(".", 1)[-1] in {"begin", "begin_nested"}
            ]
            if not begins:
                continue
            key = call_key(sc.locator, sc.scope.key, callsite.ordinal)
            ev = em.callsite_ev(sc, callsite)
            nested = (begins[0].name or "").endswith("begin_nested")
            boundary = em.node(
                f"txn:{key}",
                "transaction_boundary",
                "begin_nested()" if nested else "begin()",
                sc.locator,
                {
                    "nested": nested,
                    "commit_on": "normal_completion",
                    "rollback_on": "exceptional_completion",
                },
                [ev],
            )
            em.edge(
                "performs",
                key,
                boundary,
                "inferred",
                rule,
                tuple(sorted({*begins[0].conditions, "TRANSACTION_SCOPE"})),
                {"class": "transaction_scope"},
                [ev],
            )
            root = callsite.callee.get("root") or {}
            receiver = root.get("id") if root.get("k") == "name" else None
            before = (
                frozenset(b["ordinal"] for b in view.reaching_at(receiver, callsite.cfg_node))
                if receiver
                else frozenset()
            )
            end = (callsite.span.end_line or 0, callsite.span.end_column or 0)
            for other in sc.scope.callsites:
                position = (other.span.start_line or 0, other.span.start_column or 0)
                if (
                    other is callsite
                    or position < end
                    or not _within(
                        [
                            other.span.start_line or 0,
                            other.span.start_column or 0,
                            other.span.end_line or 0,
                            other.span.end_column or 0,
                        ],
                        statement,
                    )
                ):
                    continue
                operation = f"dbop:{call_key(sc.locator, sc.scope.key, other.ordinal)}"
                own = other.callee.get("root") or {}
                name = own.get("id") if own.get("k") == "name" else None
                if operation not in em.nodes or name is None:
                    continue
                reaching = view.reaching_at(name, other.cfg_node)
                same = (
                    name == receiver and before and {b["ordinal"] for b in reaching} == before
                ) or (
                    bool(reaching)
                    and all(
                        b["kind"] == "with_as"
                        and ((b.get("value") or {}).get("from") or {}).get("callsite")
                        == callsite.ordinal
                        for b in reaching
                    )
                )
                if not same:
                    continue
                em.edge(
                    "in_transaction",
                    operation,
                    boundary,
                    "inferred",
                    rule,
                    ("SESSION_IDENTITY_BY_REACHING_DEFINITION",),
                    {},
                    [em.callsite_ev(sc, other)],
                )

    def with_items(self, view: ScopeView) -> list[tuple[FlowCallsite, list[int]]]:
        """(callsite of a ``with`` item, the with-statement span) for each ``with`` item that is
        a call. The span locates the statement body (callsites after the item, inside it)."""
        nodes = (view.input.scope.cfg or {}).get("nodes") or []
        withs = [n["span"] for n in nodes if n.get("kind") == "with" and n.get("span")]
        found: list[tuple[FlowCallsite, list[int]]] = []
        for node in nodes:
            if node.get("kind") != "with_enter" or not node.get("span"):
                continue
            span = node["span"]
            for callsite in view.input.scope.callsites:
                c = callsite.span
                if [c.start_line, c.start_column, c.end_line, c.end_column] == span:
                    owner = [w for w in withs if _within(span, w)]
                    if owner:
                        found.append((callsite, min(owner, key=_extent)))
        return found

    def _new_returns_super(self, new: Target) -> bool:
        view = self.views.get((new.locator or "", new.scope or ""))
        returns = view.input.scope.summary.get("returns") if view else None
        if not returns:
            return False
        for shape in returns:
            callee = shape.get("callee") or {} if shape.get("k") == "call" else {}
            root = callee.get("root") or {}
            ok = (
                callee.get("k") == "attr"
                and callee.get("path") == ["__new__"]
                and (_tail(root.get("callee") or {}) == "super" or root.get("id") == "object")
            )
            if not ok:
                return False
        return True

    def _new_returns_other(self, new: Target, cls: tuple[str, str]) -> bool:
        """Every ``return`` of ``__new__`` constructs a resolved class outside ``cls``'s tree."""
        view = self.views.get((new.locator or "", new.scope or ""))
        returns = view.input.scope.summary.get("returns") if view else None
        if not view or not returns:
            return False
        family = {cls, *self.subclasses(cls)}
        for shape in returns:
            if shape.get("k") != "call":
                return False
            targets = self.callee_targets(view, shape.get("callee") or {}, None)
            if not targets or any(
                t.kind != "class" or (t.locator or "", t.scope or "") in family for t in targets
            ):
                return False
        return True

    def _dataclass_init(self, info: _ClassInfo, defining: ScopeView | None) -> bool:
        for decorator in info.decorators:
            base = decorator.get("callee") if decorator.get("k") == "call" else decorator
            targets = self.callee_targets(defining, base or {}, None) if defining else []
            if not any(t.kind == "external" and t.name == "dataclasses.dataclass" for t in targets):
                continue
            if decorator.get("k") == "call":
                for kw in decorator.get("kwargs") or []:
                    if kw.get("kw") == "init":
                        shape = kw.get("shape") or {}
                        if shape.get("t") != "bool":
                            return False  # non-literal: unknown, no link
                        return bool(shape.get("v"))
            return True
        return False

    # ----------------------------------------------------------------- frameworks

    def frameworks(
        self, view: ScopeView, callsite: FlowCallsite, key: str, ev: str, targets: list[Target]
    ) -> None:
        em = self.em
        names = {t.name for t in targets if t.kind in {"external", "method_of_ext"}}
        # asyncio scheduling (py-async-semantics.v2)
        if names & _TASK_STARTERS or any(
            (n or "").startswith("asyncio.") and (n or "").endswith(".create_task") for n in names
        ):
            self._scheduled(view, callsite, key, ev, "asyncio_task")
        for name, position in self._thread_runs(targets):
            self._threaded(view, callsite, key, ev, name, position)
        if "asyncio.run" in names or any((n or "").endswith(".run_until_complete") for n in names):
            for argument in callsite.arguments[:1]:
                made, opaque = self._coroutines(
                    view, argument.get("shape") or {}, callsite.cfg_node
                )
                if opaque:
                    self._gap(key, ev, "py_async", "SCHEDULED_TARGET_UNRESOLVED")
                for t in made:
                    target = scope_key(t.locator or "", t.scope or "")
                    em.edge(
                        "awaits",
                        key,
                        target,
                        t.weaker("derived").tier,
                        RULES["py_async"],
                        ("RUNS_EVENT_LOOP", *t.conditions),
                        {"awaited": False},
                        [ev],
                    )
                    em.entry(
                        "asyncio_run",
                        key,
                        "asyncio.run()",
                        target,
                        view.input.locator,
                        [ev],
                    )
        if "asyncio.gather" in names:
            for argument in callsite.arguments:
                if argument.get("kw") == "return_exceptions":
                    continue
                made, opaque = self._coroutines(
                    view, argument.get("shape") or {}, callsite.cfg_node
                )
                if opaque:
                    self._gap(key, ev, "py_async", "SCHEDULED_TARGET_UNRESOLVED")
                for t in made:
                    em.edge(
                        "awaits",
                        key,
                        scope_key(t.locator or "", t.scope or ""),
                        "inferred",
                        RULES["py_async"],
                        ("ORDER_NOT_DETERMINED", *t.conditions),
                        {"all": True},
                        [ev],
                    )
        # FastAPI background tasks
        if callsite.callee.get("k") == "attr" and (callsite.callee.get("path") or [])[-1:] == [
            "add_task"
        ]:
            root = (
                self.callee_targets(
                    view,
                    {**callsite.callee, "path": callsite.callee["path"][:-1]},
                    callsite.cfg_node,
                )
                if len(callsite.callee["path"]) > 1
                else self.callee_targets(view, callsite.callee.get("root") or {}, callsite.cfg_node)
            )
            if any(
                t.kind == "ext_instance" and (t.name or "").endswith("BackgroundTasks")
                for t in root
            ):
                scheduler = em.node(
                    "scheduler:fastapi_background",
                    "scheduler",
                    "FastAPI background tasks",
                    None,
                    {"order": "after_response_send"},
                )
                self._background(view, callsite, key, ev, scheduler, 0)
        if any(
            n in {"starlette.background.BackgroundTask", "fastapi.background.BackgroundTask"}
            for n in names
        ):
            scheduler = em.node(
                "scheduler:fastapi_background",
                "scheduler",
                "FastAPI background tasks",
                None,
                {"order": "after_response_send"},
            )
            self._background(view, callsite, key, ev, scheduler, 0)
        self.sqlalchemy(view, callsite, key, ev, targets)

    def _gap(self, key: str, ev: str, rule: str, *codes: str) -> None:
        self.em.edge(
            "unresolved", key, None, "unknown", RULES[rule], tuple(sorted(set(codes))), {}, [ev]
        )

    def _callables(self, view: ScopeView, shape: dict[str, Any], node: int) -> list[Target]:
        """What a callable given as an argument runs, one entry per target or unknown."""
        return [
            called for t in self.value_targets(view, shape, node, 0) for called in self.called(t)
        ]

    def _background(
        self, view: ScopeView, callsite: FlowCallsite, key: str, ev: str, scheduler: str, pos: int
    ) -> None:
        """A task that runs after the response: ``registers`` it, or states that the task given
        here is not known."""
        em = self.em
        shape = next(
            (
                a.get("shape") or {}
                for a in callsite.arguments
                if a.get("pos") == pos or a.get("kw") == "func"
            ),
            None,
        )
        tasks = self._callables(view, shape, callsite.cfg_node) if shape else []
        resource = any(
            self._yield_backed(view, (a.get("shape") or {}).get("id"), 0)
            for a in callsite.arguments
            if a.get("pos") != pos and (a.get("shape") or {}).get("k") == "name"
        )
        if not tasks or any(t.kind != "scope" for t in tasks):
            codes = {t.name or t.kind.upper() for t in tasks if t.kind == "unknown"}
            self._gap(key, ev, "fastapi", "BACKGROUND_TASK_UNRESOLVED", *codes)
        for task in tasks:
            if task.kind != "scope" or not task.locator or not task.scope:
                continue
            conditions = (
                "ANNOTATION_TRUSTED",
                *task.conditions,
                *(("BACKGROUND_TASK_USES_DEPENDENCY_RESOURCE",) if resource else ()),
            )
            target = scope_key(task.locator, task.scope)
            self.background.setdefault(
                scope_key(view.input.locator, view.input.scope.key), []
            ).append((key, target, conditions))
            em.edge(
                "registers",
                key,
                target,
                "inferred",
                RULES["fastapi"],
                conditions,
                {"scheduler": "fastapi_background"},
                [ev],
            )
            em.edge(
                "scheduled_by",
                scheduler,
                target,
                "inferred",
                RULES["fastapi"],
                (),
                {"after": "response_send"},
                [ev],
            )
            self.dispatch(key, ev, task)

    def _coroutines(
        self, view: ScopeView, shape: dict[str, Any], node: int
    ) -> tuple[list[Target], bool]:
        """(coroutine functions an awaitable argument runs, whether some part is unknown). The
        argument is a call, a variable holding one, or a (starred) collection or comprehension
        of calls. An external awaitable is not a repository coroutine and leaves no gap."""
        if shape.get("k") == "starred":
            shape = shape.get("value") or {}
        if shape.get("k") == "scope":
            inner = self.views.get((view.input.locator, str(shape.get("key"))))
            if inner is None or inner.input.scope.kind not in {
                "comprehension",
                "generator_expression",
            }:
                return [], True
            made = [
                t.weaker("inferred", "CREATED_IN_COMPREHENSION")
                for c in inner.input.scope.callsites
                if not c.awaited
                for t in self.targets(inner, c)
                if t.kind == "scope" and self._is_coroutine(t)
            ]
            return made, not made
        if shape.get("k") == "collection":
            parts = [self._coroutines(view, item, node) for item in shape.get("items") or []]
            whole = int(shape.get("size") or 0) <= len(parts)
            return [t for found, _ in parts for t in found], not whole or any(o for _, o in parts)
        found = self.value_targets(view, shape, node, 0)
        made = [replace(t, kind="scope") for t in found if t.kind == "coroutine"]
        if not made and shape.get("k") == "name":
            defined = self.definition(view, shape)
            value = (defined[1].get("value") or {}) if defined else {}
            if defined and value.get("k") in {"scope", "collection"}:
                return self._coroutines(defined[0], value, defined[1]["node"])
        known = {"coroutine", "ext_instance", "external", "instance"}
        return made, not found or any(t.kind not in known for t in found)

    def _is_coroutine(self, t: Target) -> bool:
        view = self.views.get((t.locator or "", t.scope or ""))
        return view is not None and view.input.scope.callable_kind == "coroutine_function"

    def _thread_runs(self, targets: list[Target]) -> list[tuple[str, int]]:
        found: list[tuple[str, int]] = []
        for t in targets:
            name = t.name or ""
            if t.kind == "external" and name in _THREAD_RUNNERS:
                found.append((name, _THREAD_RUNNERS[name]))
            elif t.kind == "method_of_ext" and (
                name.startswith(_EXECUTORS) and name.rsplit(".", 1)[-1] in {"submit", "map"}
            ):
                found.append((name, 0))
            elif name.startswith("asyncio.") and name.endswith(".run_in_executor"):
                found.append((name, 1))
            elif t.kind == "external" and name in {"threading.Thread", "threading.Timer"}:
                found.append((name, 1))
        return found

    def _threaded(
        self, view: ScopeView, callsite: FlowCallsite, key: str, ev: str, name: str, position: int
    ) -> None:
        """A callable handed to another thread runs, with no order relative to this scope."""
        for argument in callsite.arguments:
            if argument.get("pos") != position and argument.get("kw") not in {"target", "function"}:
                continue
            for t in self._callables(view, argument.get("shape") or {}, callsite.cfg_node):
                if t.kind == "scope" and t.locator and t.scope:
                    self.em.edge(
                        "registers",
                        key,
                        scope_key(t.locator, t.scope),
                        "inferred",
                        RULES["py_async"],
                        ("RUNS_IN_ANOTHER_THREAD", "ORDER_NOT_DETERMINED", *t.conditions),
                        {"scheduler": "thread", "api": name},
                        [ev],
                    )
                    self.dispatch(key, ev, t)
                elif t.kind in {"unknown", "param"}:
                    self._gap(key, ev, "py_async", "SCHEDULED_TARGET_UNRESOLVED")

    def _scheduled(
        self, view: ScopeView, callsite: FlowCallsite, key: str, ev: str, scheduler_kind: str
    ) -> None:
        scheduler = self.em.node(
            f"scheduler:{scheduler_kind}", "scheduler", scheduler_kind, None, {}
        )
        given = next(
            (
                a.get("shape") or {}
                for a in callsite.arguments
                if a.get("pos") == 0 or a.get("kw") in {"coro", "coro_or_future"}
            ),
            None,
        )
        made, opaque = (
            self._coroutines(view, given, callsite.cfg_node) if given is not None else ([], True)
        )
        if opaque:
            self._gap(key, ev, "py_async", "SCHEDULED_TARGET_UNRESOLVED")
        for t in made:
            target = scope_key(t.locator or "", t.scope or "")
            tier = t.weaker("derived").tier
            for relation, source, attributes in (
                ("registers", key, {"scheduler": scheduler_kind}),
                ("scheduled_by", scheduler, {}),
            ):
                self.em.edge(
                    relation,
                    source,
                    target,
                    tier,
                    RULES["py_async"],
                    ("ORDER_NOT_DETERMINED", *t.conditions),
                    attributes,
                    [ev],
                )
            self.dispatch(key, ev, t)

    def sqlalchemy(
        self, view: ScopeView, callsite: FlowCallsite, key: str, ev: str, targets: list[Target]
    ) -> None:
        methods = [
            t
            for t in targets
            if t.kind == "method_of_ext" and (t.name or "").startswith("sqlalchemy")
        ]
        if not methods:
            return
        method = (methods[0].name or "").rsplit(".", 1)[-1]
        op = _SESSION_OPS.get(method)
        if op is None or not any(
            ".Session" in (t.name or "") or "AsyncSession" in (t.name or "") for t in methods
        ):
            return
        conditions = set(methods[0].conditions)
        node_key = self.em.node(
            f"dbop:{key}",
            "db_operation",
            f"{method}()",
            view.input.locator,
            {"operation": method, "class": op},
        )
        tables: list[tuple[str, str]] = []
        first = next((a.get("shape") for a in callsite.arguments if a.get("pos") == 0), None) or {}
        if method in {"execute", "scalars", "scalar"} and first.get("k") == "call":
            statement = _tail(first.get("callee") or {})
            if statement == "text":
                conditions.add("RAW_SQL_NOT_PARSED")
            elif statement in _STATEMENTS:
                op = _STATEMENTS[statement] if method == "execute" else "query"
                tables = self._tables(view, (first.get("args") or [{}])[0], callsite.cfg_node)
        elif method in {"get", "query"} and first:
            tables = self._tables(view, first, callsite.cfg_node)
        elif op == "stage":
            if first.get("k") == "call":  # session.add(M(...))
                tables = self._tables(view, first.get("callee") or {}, callsite.cfg_node)
            elif first.get("k") == "name":
                for binding in view.reaching_at(first["id"], callsite.cfg_node):
                    value = binding.get("value") or {}
                    if value.get("k") == "call":
                        tables += self._tables(view, value.get("callee") or {}, binding["node"])
            if not tables:
                conditions.add("TABLE_UNKNOWN_FOR_INSTANCE")
        self.em.nodes[node_key] = replace(
            self.em.nodes[node_key], attributes={"operation": method, "class": op}
        )
        self.em.edge(
            "performs",
            key,
            node_key,
            "inferred",
            RULES["sqlalchemy"],
            tuple(sorted(conditions)),
            {"class": op},
            [ev],
        )
        for table, table_ev in tables:
            element = self.facts.stage14_node(table)
            if element is not None:
                self.em.node(
                    table,
                    "db_table",
                    str(element.attributes.get("table") or table.removeprefix("db_table:")),
                    element.locator,
                    {},
                    [self.em.stage14_ev(element)],
                )
            self.em.edge(
                "on_table",
                node_key,
                table,
                "inferred",
                RULES["sqlalchemy"],
                tuple(sorted(conditions)),
                {"class": op},
                [ev, table_ev],
            )

    def _tables(
        self, view: ScopeView, shape: dict[str, Any], node: int | None
    ) -> list[tuple[str, str]]:
        found: list[tuple[str, str]] = []
        for t in self.callee_targets(view, shape, node):
            if t.kind != "class" or not t.locator or not t.scope:
                continue
            name = self.classes[(t.locator, t.scope)].name
            for element in self.facts.maps_table.get((t.locator, name), []):
                if element.target_key:
                    found.append((element.target_key, self.em.stage14_ev(element)))
        return found

    # ----------------------------------------------------------------- FastAPI handlers

    def handlers(self, endpoints: list[Any]) -> None:
        for element in endpoints:
            identity = _identity(element.catalog_entity_key)
            view = self.by_identity.get(identity) if identity else None
            if view is None:
                self.em.diagnose("ENDPOINT_HANDLER_NOT_FOUND", element.key)
                continue
            handler = scope_key(view.input.locator, view.input.scope.key)
            self.em.node(
                element.key,
                "api_endpoint",
                element.attributes.get("function") or element.key,
                element.locator,
                {
                    "paths": element.attributes.get("paths"),
                    "methods": element.attributes.get("methods"),
                },
                [self.em.stage14_ev(element)],
            )
            self.em.edge(
                "handled_by",
                element.key,
                handler,
                "derived",
                RULES["stage14_stitching"],
                (),
                {},
                [self.em.stage14_ev(element), self.em.scope_ev(view.input)],
            )
            paths = [
                item.get("path")
                for item in element.attributes.get("paths") or []
                if isinstance(item, dict) and item.get("path")
            ]
            methods = element.attributes.get("methods") or []
            # The route's own path is known even when where it is mounted is not.
            own = element.attributes.get("route_path")
            shown = paths[0] if paths else "?" if own is None else f"…{own}"
            self.em.entry(
                "http_endpoint",
                element.key,
                f"{'/'.join(methods) or '?'} {shown}",
                handler,
                view.input.locator,
                [self.em.stage14_ev(element)],
                {"methods": methods, "paths": paths},
            )
            self.injects(view, handler, set(), 0)
            self.route_dependencies(view, handler)
            outcomes = self.responses(view, handler)
            self.boundary(view, handler, outcomes)

    def injects(self, view: ScopeView, source: str, seen: set[str], depth: int) -> None:
        if depth > 6 or source in seen:
            return
        seen.add(source)
        for param in view.parameters:
            dependency = self.dependency(view, param)
            if dependency is not None:
                self._inject(view, source, dependency, seen, depth)

    def route_dependencies(self, view: ScopeView, handler: str) -> None:
        """Dependencies a handler gets without a parameter: ``dependencies=[…]`` on its route
        decorator, its router or application, and every linked ``include_router`` above it."""
        outer = self.parent_view(view) or view
        for decorator in view.input.scope.summary.get("decorators") or []:
            callee = decorator.get("callee") or {} if decorator.get("k") == "call" else {}
            if _tail(callee) not in _ROUTE_VERBS or callee.get("k") != "attr":
                continue
            found, opaque = self._listed(outer, decorator, "decorator")
            routers = self.routers()
            above, unknown = routers.above(
                routers.identities(outer, callee.get("root") or {}, None)
            )
            for dependency in (*found, *above):
                self._inject(view, handler, dependency, {handler}, 0)
            for code in sorted({*opaque, *unknown}):
                self._dependency_gap(view, handler, code, "route")

    def _listed(
        self, view: ScopeView, call: dict[str, Any], via: str
    ) -> tuple[list[_Dependency], set[str]]:
        """The ``dependencies=[…]`` of a call, and codes for what is not a literal list."""
        found: list[_Dependency] = []
        codes: set[str] = set()
        for kw in call.get("kwargs") or []:
            if kw.get("kw") is None:
                codes.add("DEPENDENCIES_NOT_LITERAL")  # ``**options`` may carry dependencies
            if kw.get("kw") != "dependencies":
                continue
            where, shape = view, kw.get("shape") or {}
            if shape.get("k") in {"name", "attr"}:
                defined = self.definition(view, shape)
                where, shape = (
                    (defined[0], defined[1].get("value") or {}) if defined else (view, {})
                )
            if shape.get("k") != "collection":
                if shape.get("t") != "none":
                    codes.add("DEPENDENCIES_NOT_LITERAL")
                continue
            items = shape.get("items") or []
            if int(shape.get("size") or 0) > len(items):
                codes.add("DEPENDENCIES_NOT_LITERAL")
            for item in items:
                dependency = self.depends(where, item)
                if dependency is None:
                    codes.add("DEPENDENCIES_NOT_LITERAL")
                else:
                    found.append(replace(dependency, via=via))
        return found, codes

    def routers(self) -> _Routers:
        if self._routers is None:
            self._routers = _Routers(self)
        return self._routers

    def _dependency_gap(self, view: ScopeView, source: str, code: str, name: str | None) -> None:
        self.em.edge(
            "unresolved",
            source,
            None,
            "unknown",
            RULES["fastapi"],
            tuple(sorted({"DEPENDENCY_UNRESOLVED", code})),
            {"param": name},
            [self.em.scope_ev(view.input)],
            f"dependency:{name}:{code}",
        )

    def _provider(self, dependency: _Dependency) -> list[Target]:
        """What FastAPI calls for a dependency: a function, a class's constructor, or an
        instance's ``__call__``."""
        shape = dependency.provider
        if shape is None:  # ``Depends()``: the annotated class
            typed = self.type_of(dependency.view, dependency.annotation or {}, 1)
            return [
                replace(t, kind="class", exact=True) for t in typed if t.kind == "instance"
            ] or [
                t if t.kind == "ext_instance" else _unknown("DEPENDENCY_TYPE_UNKNOWN")
                for t in typed
            ]
        return [
            called
            for t in self.value_targets(dependency.view, shape, None, 0)
            for called in self.called(t)
        ]

    def _inject(
        self,
        view: ScopeView,
        source: str,
        dependency: _Dependency,
        seen: set[str],
        depth: int,
    ) -> None:
        call, ev = dependency.call, [self.em.scope_ev(view.input)]
        written = {
            "param": dependency.name,
            **({"via": dependency.via} if dependency.via != "parameter" else {}),
        }
        providers = self._provider(dependency)
        if not providers:
            self._dependency_gap(view, source, "DEPENDENCY_TYPE_UNKNOWN", dependency.name)
        for t in providers:
            if t.kind in {"external", "ext_instance", "method_of_ext"}:
                package = (t.name or "?").split(".")[0]
                boundary = self.em.node(
                    f"external:{package}",
                    "integration_boundary",
                    package,
                    None,
                    {"package": package},
                )
                self.em.edge(
                    "crosses_boundary",
                    source,
                    boundary,
                    "derived" if t.kind == "external" else "inferred",
                    RULES["fastapi"],
                    (*t.conditions, "DEPENDENCY_IS_EXTERNAL"),
                    {"qualified": t.name, **written},
                    ev,
                    f"dependency:{t.name}",
                )
                continue
            conditions = list(t.conditions)
            provided: ScopeView | None = None
            if t.kind == "scope" and t.locator and t.scope:
                provided = self.views.get((t.locator, t.scope))
            elif t.kind == "class" and t.locator and t.scope:
                init, complete = self.method((t.locator, t.scope), "__init__")
                conditions.append("DEPENDENCY_CONSTRUCTS_CLASS")
                if init is not None:
                    provided = self.views.get((init.locator or "", init.scope or ""))
                else:
                    provided = self.views.get((t.locator, t.scope))
                    if not complete:
                        conditions.append("MRO_INCOMPLETE")
            if provided is None:
                self._dependency_gap(view, source, t.name or t.kind.upper(), dependency.name)
                continue
            self._injected(view, source, provided, t, tuple(conditions), written, call, ev)
            self.injects(
                provided,
                scope_key(provided.input.locator, provided.input.scope.key),
                seen,
                depth + 1,
            )

    def _injected(
        self,
        view: ScopeView,
        source: str,
        provided: ScopeView,
        t: Target,
        conditions: tuple[str, ...],
        written: dict[str, Any],
        call: dict[str, Any],
        ev: list[str],
    ) -> None:
        """The setup edge of one provider and, for a ``yield`` provider, its teardown."""
        version = self.facts.fastapi_alternatives(view.input.locator)
        target = scope_key(provided.input.locator, provided.input.scope.key)
        options = {kw.get("kw"): kw.get("shape") or {} for kw in call.get("kwargs") or []}
        kind = provided.input.scope.callable_kind
        generator = kind in {"generator_function", "async_generator_function"}
        computed = _literal_text(options.get("scope")) or ("request" if generator else None)
        cache = options.get("use_cache", {"k": "lit", "t": "bool", "v": True})
        use_cache = cache.get("v") if cache.get("t") == "bool" else None
        entry: tuple[str, dict[str, Any]] = (target, {"phase": "setup", "scope": computed})
        if entry not in self.injected.setdefault(source, []):
            self.injected[source].append(entry)
        self.em.edge(
            "injects",
            source,
            target,
            t.tier,
            RULES["fastapi"],
            (*conditions, *(() if use_cache is not None else ("USE_CACHE_UNKNOWN",))),
            {"phase": "setup", **written, "scope": computed, "use_cache": use_cache},
            ev,
            "setup",
        )
        if not generator:
            return
        alternatives = [a for a in version["alternatives"] if a["scope"] in {computed, "any"}] or (
            version["alternatives"]
        )
        several = len(alternatives) > 1
        teardown: tuple[str, dict[str, Any]] = (
            target,
            {"phase": "teardown", "alternatives": alternatives},
        )
        if teardown not in self.injected[source]:
            self.injected[source].append(teardown)
        self.em.edge(
            "injects",
            source,
            target,
            "inferred" if several else t.tier,
            RULES["fastapi"],
            tuple(
                sorted(
                    {
                        *conditions,
                        *version["conditions"],
                        *(("SEMANTICS_ALTERNATIVE",) if several else ()),
                    }
                )
            ),
            {
                "phase": "teardown",
                **written,
                "scope": computed,
                "alternatives": alternatives,
                "fastapi": version["version"],
            },
            ev,
            "teardown",
        )

    def responses(self, view: ScopeView, handler: str) -> list[tuple[str, str, dict[str, Any]]]:
        """Exit-specific ``response_outcome``s; returns (outcome key, tier, attributes)."""
        em, rule = self.em, RULES["fastapi_responses"]
        scope = view.input.scope
        ev = [em.scope_ev(view.input)]
        status: int | None = None
        status_known = True
        for decorator in scope.summary.get("decorators") or []:
            if (
                decorator.get("k") == "call"
                and _tail(decorator.get("callee") or {}) in _ROUTE_VERBS
            ):
                for kw in decorator.get("kwargs") or []:
                    if kw.get("kw") == "status_code":
                        status = _status(kw.get("shape") or {})
                        status_known = status is not None
        app = self.facts.app_conditions
        outcomes: list[tuple[str, dict[str, Any], tuple[str, ...]]] = []
        dynamic = [
            b
            for b in view.bindings
            if b["kind"] == "attribute_store" and b["name"].endswith(".status_code")
        ]
        for index, shape in enumerate(scope.summary.get("returns") or []):
            callee = _tail(shape.get("callee") or {}) if shape.get("k") == "call" else ""
            if callee.endswith("Response"):
                if any(kw.get("kw") == "background" for kw in shape.get("kwargs") or []):
                    self._drop_background(view, handler)
                code = next(
                    (
                        _status(kw.get("shape") or {})
                        for kw in shape.get("kwargs") or []
                        if kw.get("kw") == "status_code"
                    ),
                    None,
                )
                code = code if code is not None else _RESPONSE_DEFAULTS.get(callee, 200)
                outcomes.append(
                    (
                        f"return:{index}",
                        {
                            "exit": "return",
                            "status": code,
                            "response_class": callee,
                            "returned_instance": True,
                        },
                        ("RESPONSE_INSTANCE_USED_AS_IS",),
                    )
                )
            else:
                base = status if status is not None else (200 if status_known else None)
                outcomes.append(
                    (
                        f"return:{index}",
                        {"exit": "return", "status": base},
                        () if base is not None else ("STATUS_UNKNOWN",),
                    )
                )
        for binding in dynamic:
            code = _status(binding.get("value") or {})
            outcomes.append(
                (
                    f"status:{binding['ordinal']}",
                    {"exit": "return", "status": code},
                    ("DYNAMIC_STATUS_ASSIGNMENT", "STATUS_DEPENDS_ON_PATH")
                    if code
                    else ("STATUS_UNKNOWN",),
                )
            )
        for callsite in scope.callsites:
            targets = self.targets(view, callsite)
            if any(
                t.kind == "external" and (t.name or "").endswith("HTTPException") for t in targets
            ):
                code = next(
                    (
                        _status(a.get("shape") or {})
                        for a in callsite.arguments
                        if a.get("kw") == "status_code" or a.get("pos") == 0
                    ),
                    None,
                )
                outcomes.append(
                    (
                        f"raise:{callsite.ordinal}",
                        {"exit": "raise", "status": code, "callsite": callsite.ordinal},
                        (*(() if code else ("STATUS_UNKNOWN",)), *app.get("raise", ())),
                    )
                )
        if any(self.dependency(view, p) is None for p in view.parameters):
            outcomes.append(
                (
                    "validation",
                    {"exit": "validation", "status": 422},
                    (
                        "FRAMEWORK_VALIDATION_422",
                        *app.get("validation", ()),
                        *(
                            ("DEPENDENCY_SIDE_EFFECTS_ON_422_POSSIBLE",)
                            if self.injected.get(handler)
                            else ()
                        ),
                    ),
                )
            )
        # HTTPException raised below the handler: in a callee it reaches through resolved
        # invocations, or in an injected dependency. Propagation through intermediate callers'
        # ``except`` clauses is not verified (stated on the edge).
        own = {f"call:{view.input.locator}#{scope.key}:"}
        for raised, code, origin in self._nested_http_raises(handler):
            if any(raised.startswith(prefix) for prefix in own):
                continue
            outcomes.append(
                (
                    f"raise:{raised}",
                    {"exit": "raise", "status": code, "raised_at": raised},
                    (
                        origin,
                        "PROPAGATION_THROUGH_CALLERS_NOT_VERIFIED",
                        *(() if code else ("STATUS_UNKNOWN",)),
                        *app.get("raise", ()),
                    ),
                )
            )
        unhandled = (
            "DEFAULT_SERVER_ERROR_HANDLING_ASSUMED",
            "RESPONSE_MAY_HAVE_STARTED",
            *app.get("raise", ()),
            *(("EXCEPTION_HANDLER_REGISTERED_NOT_LINKED",) if self._unlinked() else ()),
        )
        outcomes.append(
            ("unhandled", {"exit": "unhandled", "status": None, "alternatives": [500]}, unhandled)
        )
        emitted: list[tuple[str, str, dict[str, Any]]] = []
        for name, attributes, mine in outcomes:
            conditions = tuple(sorted({*mine, *app.get("all", ())}))
            node = em.node(
                f"response:{handler}:{name}",
                "response_outcome",
                f"{attributes.get('status') or '?'} ({attributes['exit']})",
                view.input.locator,
                attributes,
            )
            tier = "inferred" if conditions else "derived"
            em.edge(
                "exits_with",
                handler,
                node,
                tier,
                rule,
                conditions,
                {"exit": attributes["exit"]},
                ev,
            )
            emitted.append((node, tier, attributes))
            raised_key: str | None = (
                attributes.get("raised_at")
                if "raised_at" in attributes
                else call_key(view.input.locator, scope.key, attributes["callsite"])
                if "callsite" in attributes
                else None
            )
            if raised_key is not None:
                em.edge(
                    "raises_to",
                    raised_key,
                    node,
                    tier,
                    rule,
                    conditions,
                    {"exception": "HTTPException"},
                    ev,
                )
            self._link_exception_handlers(node, attributes, ev)
        return emitted

    # ----------------------------------------------------------------- FastAPI helpers

    def _http_raises(self, view: ScopeView) -> list[tuple[FlowCallsite, int | None]]:
        found: list[tuple[FlowCallsite, int | None]] = []
        for callsite in view.input.scope.callsites:
            targets = self.targets(view, callsite)
            if any(
                t.kind == "external" and (t.name or "").endswith("HTTPException") for t in targets
            ):
                found.append(
                    (
                        callsite,
                        next(
                            (
                                _status(a.get("shape") or {})
                                for a in callsite.arguments
                                if a.get("kw") == "status_code" or a.get("pos") == 0
                            ),
                            None,
                        ),
                    )
                )
        return found

    def _invocations(self) -> dict[str, list[str]]:
        """Scope → scopes it invokes or awaits (resolved, any tier), from the emitted edges."""
        if self._invoked is None:
            calls: dict[str, list[str]] = {}
            owner: dict[str, str] = {}
            for e in self.em.edges.values():
                if e.relation == "contains_callsite" and e.target_key:
                    owner[e.target_key] = e.source_key
            for e in self.em.edges.values():
                if e.relation in {"invokes", "awaits"} and e.target_key in self.em.nodes:
                    source = owner.get(e.source_key)
                    if source and e.attributes.get("phase") != "definition":
                        calls.setdefault(source, []).append(e.target_key or "")
            self._invoked = calls
        return self._invoked

    def _nested_http_raises(self, handler: str) -> list[tuple[str, int | None, str]]:
        """(raising callsite key, status, RAISED_IN_CALLEE | RAISED_IN_DEPENDENCY) below a
        handler, within three invocation hops and the dependency tree."""
        found: list[tuple[str, int | None, str]] = []
        seen: set[str] = set()
        frontier = [(handler, 0, "RAISED_IN_CALLEE")]
        frontier += [
            (target, 1, "RAISED_IN_DEPENDENCY")
            for target, data in self._dependency_tree(handler)
            if data["phase"] == "setup"
        ]
        while frontier:
            current, depth, origin = frontier.pop(0)
            if current in seen or depth > 3:
                continue
            seen.add(current)
            view = self.views.get(_split_scope(current))
            if view is None:
                continue
            if current != handler:
                for callsite, code in self._http_raises(view):
                    found.append(
                        (
                            call_key(view.input.locator, view.input.scope.key, callsite.ordinal),
                            code,
                            origin,
                        )
                    )
            for callee in self._invocations().get(current, []):
                frontier.append((callee, depth + 1, origin))
        return sorted(set(found), key=lambda item: item[0])

    def _dependency_tree(self, source: str) -> list[tuple[str, dict[str, Any]]]:
        values: list[tuple[str, dict[str, Any]]] = []
        stack, seen = [source], {source}
        while stack:
            current = stack.pop()
            for target, data in self.injected.get(current, []):
                values.append((target, data))
                if target not in seen:
                    seen.add(target)
                    stack.append(target)
        return values

    def _yield_backed(self, view: ScopeView, name: str | None, depth: int) -> bool:
        """Is parameter ``name`` provided (transitively) by a yield dependency?"""
        if name is None or depth > 4:
            return False
        for param in view.parameters:
            if param.get("name") != name:
                continue
            dependency = self.dependency(view, param)
            if dependency is None:
                return False
            for t in self._provider(dependency):
                provided = self.views.get((t.locator or "", t.scope or ""))
                if provided is None:
                    continue
                if provided.input.scope.callable_kind in {
                    "generator_function",
                    "async_generator_function",
                }:
                    return True
                if any(
                    self._yield_backed(provided, p.get("name"), depth + 1)
                    for p in provided.parameters
                ):
                    return True
        return False

    def _drop_background(self, view: ScopeView, handler: str) -> None:
        """A returned ``Response`` with its own ``background`` replaces the injected tasks."""
        for callsite_key, task, conditions in self.background.get(handler, []):
            self.em.edge(
                "registers",
                callsite_key,
                task,
                "inferred",
                RULES["fastapi"],
                (*conditions, "BACKGROUND_TASKS_DROPPED_BY_RESPONSE"),
                {"scheduler": "fastapi_background"},
                [],
            )

    def exception_handlers(self) -> list[tuple[str, str, str]]:
        """Statically registered handlers: (exception identity, handler scope, evidence)."""
        if self._handlers is not None:
            return self._handlers
        found: list[tuple[str, str, str]] = []
        for view in self.views.values():
            sc = view.input
            for decorator in sc.scope.summary.get("decorators") or []:
                if decorator.get("k") == "call" and _tail(decorator.get("callee") or {}) == (
                    "exception_handler"
                ):
                    args = decorator.get("args") or []
                    parent = self.parent_view(view) or view
                    identity = self._exception_identity(parent, args[0] if args else {})
                    if identity:
                        found.append(
                            (identity, scope_key(sc.locator, sc.scope.key), self.em.scope_ev(sc))
                        )
                    else:
                        self._unlinked_handlers = True
            for callsite in sc.scope.callsites:
                if _tail(callsite.callee) != "add_exception_handler":
                    continue
                args = {a.get("pos"): a.get("shape") or {} for a in callsite.arguments}
                first = args.get(0) or {}
                if first.get("k") == "name" and any(
                    b["kind"] == "for_target" for b in view.by_name.get(first["id"], [])
                ):
                    continue  # table-driven registration: EXCEPTION_HANDLER_TABLE_NOT_STATIC
                identity = self._exception_identity(view, first)
                handlers = [
                    t
                    for t in self.callee_targets(view, args.get(1) or {}, callsite.cfg_node)
                    if t.kind == "scope" and t.locator and t.scope
                ]
                if identity and len(handlers) == 1:
                    found.append(
                        (
                            identity,
                            scope_key(handlers[0].locator or "", handlers[0].scope or ""),
                            self.em.callsite_ev(sc, callsite),
                        )
                    )
                else:
                    self._unlinked_handlers = True
        self._handlers = sorted(found)
        return self._handlers

    def _unlinked(self) -> bool:
        self.exception_handlers()
        return self._unlinked_handlers

    def _exception_identity(self, view: ScopeView, shape: dict[str, Any]) -> str | None:
        targets = self.callee_targets(view, shape, None) if shape else []
        if len(targets) != 1:
            return None
        t = targets[0]
        if t.kind == "external" and t.name:
            return t.name.rsplit(".", 1)[-1]
        if t.kind == "builtin" and t.name:
            return t.name
        if t.kind == "class" and t.locator and t.scope:
            return f"class:{t.locator}#{t.scope}"
        return None

    def _link_exception_handlers(
        self, outcome: str, attributes: dict[str, Any], ev: list[str]
    ) -> None:
        """``raises_to`` from an outcome to the static handlers that may produce the response
        instead: ``HTTPException`` and ``RequestValidationError`` by identity; an unhandled
        exception to every other registered handler (type match not determined)."""
        exit_kind = attributes["exit"]
        for identity, handler, evidence in self.exception_handlers():
            if exit_kind == "raise" and identity.endswith("HTTPException"):
                conditions: tuple[str, ...] = ("EXCEPTION_HANDLER_BY_TYPE",)
            elif exit_kind == "validation" and identity == "RequestValidationError":
                conditions = ("EXCEPTION_HANDLER_BY_TYPE",)
            elif exit_kind == "unhandled" and identity not in {
                "HTTPException",
                "RequestValidationError",
            }:
                conditions = ("EXCEPTION_TYPE_MATCH_NOT_DETERMINED",)
            else:
                continue
            self.em.edge(
                "raises_to",
                outcome,
                handler,
                "inferred",
                RULES["fastapi_responses"],
                conditions,
                {"exception": identity, "via": "exception_handler"},
                [*ev, evidence],
            )

    def boundary(
        self, view: ScopeView, handler: str, outcomes: list[tuple[str, str, dict[str, Any]]]
    ) -> None:
        """The ``framework_response_send`` boundary: every outcome is sent through it; yield-
        dependency teardowns run on the side the version table determines; background tasks
        run after the send (``fastapi-semantics.v1``)."""
        em, rule = self.em, RULES["fastapi"]
        scheduler = em.node(
            "scheduler:framework_response_send",
            "scheduler",
            "Framework response send",
            None,
            {"order": "outcome, then teardown or send per the version table"},
        )
        ev = [em.scope_ev(view.input)]
        for outcome, tier, _ in outcomes:
            em.edge(
                "response_boundary",
                outcome,
                scheduler,
                tier,
                rule,
                (),
                {"handler": handler, "step": "send"},
                ev,
            )
        sides: set[str] = set()
        backgrounds: set[str] = set()
        for target, data in self._dependency_tree(handler):
            if data["phase"] != "teardown":
                continue
            alternatives = data["alternatives"]
            sides |= {a["teardown"] for a in alternatives}
            backgrounds |= {a["background"] for a in alternatives}
            several = len({a["teardown"] for a in alternatives}) > 1
            em.edge(
                "response_boundary",
                scheduler,
                target,
                "inferred" if several else "derived",
                rule,
                ("SEMANTICS_ALTERNATIVE",) if several else (),
                {
                    "handler": handler,
                    "step": "teardown",
                    "sides": sorted({a["teardown"] for a in alternatives}),
                },
                ev,
                f"teardown:{handler}",
            )
        for callsite_key, task, conditions in self.background.get(handler, []):
            current = em.edges.get(f"registers|{callsite_key}|{task}")
            dropped = current is not None and "BACKGROUND_TASKS_DROPPED_BY_RESPONSE" in (
                current.conditions
            )
            em.edge(
                "response_boundary",
                scheduler,
                task,
                "inferred",
                rule,
                tuple(
                    sorted(
                        {
                            *conditions,
                            "RESPONSE_MAY_HAVE_STARTED",
                            *(("BACKGROUND_TASKS_DROPPED_BY_RESPONSE",) if dropped else ()),
                        }
                    )
                ),
                {
                    "handler": handler,
                    "step": "background",
                    "after": "response_send",
                    "relative_to_teardown": sorted(backgrounds) or None,
                    "callsite": callsite_key,
                },
                ev,
                f"background:{handler}",
            )


Router = tuple[str, str, int]  # (locator, scope key, binding ordinal) of an APIRouter or app


class _Routers:
    """Which routers include which, by the binding each name stands for (never by its text)."""

    def __init__(self, flow: PythonFlow) -> None:
        self.flow = flow
        self.built: dict[Router, tuple[ScopeView, dict[str, Any]]] = {}
        # Included router -> (routers it is included into, the scope and shape of the include).
        self.includes: dict[Router, list[tuple[list[Router], list[_Dependency], set[str]]]] = {}
        # An include whose router is unknown matters only when it could add dependencies.
        self.unlinked = False
        for view in flow.views.values():
            for callsite in view.input.scope.callsites:
                if _tail(callsite.callee) == "include_router" and callsite.callee["k"] == "attr":
                    self._include(view, callsite)

    def _include(self, view: ScopeView, callsite: FlowCallsite) -> None:
        shape = {
            "kwargs": [a for a in callsite.arguments if "kw" in a],
        }
        found, codes = self.flow._listed(view, shape, "include_router")
        path = list(callsite.callee.get("path") or [])[:-1]
        holder = callsite.callee.get("root") or {}
        into = self.identities(
            view,
            {"k": "attr", "root": holder, "path": path} if path else holder,
            callsite.cfg_node,
        )
        given = next(
            (
                a.get("shape") or {}
                for a in callsite.arguments
                if a.get("pos") == 0 or a.get("kw") == "router"
            ),
            {},
        )
        routers = self.identities(view, given, callsite.cfg_node)
        for router in routers:
            self.includes.setdefault(router, []).append((into, found, codes))
        if not routers and (found or codes or not into or any(self._own(r)[0] for r in into)):
            self.unlinked = True

    def identities(self, view: ScopeView, shape: dict[str, Any], node: int | None) -> list[Router]:
        """The routers a name can stand for: one binding, or each item of a looped literal."""
        cursor: ScopeView | None = view
        if shape.get("k") == "name":
            while cursor is not None and shape["id"] not in cursor.by_name:
                cursor = self.flow.parent_view(cursor)
            looped = [
                (b.get("value") or {}).get("from") or {}
                for b in (cursor.by_name[shape["id"]] if cursor else [])
                if b["kind"] == "for_target" and (b.get("value") or {}).get("k") == "iter_item"
            ]
            if cursor is not None and looped:
                source, where = looped[0], cursor
                if source.get("k") == "name":
                    defined = self.flow.definition(cursor, source)
                    if defined is not None:
                        where, source = defined[0], defined[1].get("value") or {}
                complete = source.get("k") == "collection" and int(source.get("size") or 0) <= len(
                    source.get("items") or []
                )
                found = [self.identities(where, item, None) for item in source.get("items") or []]
                return [r for rs in found for r in rs] if complete and all(found) else []
        defined = self.flow.definition(view, shape)
        if defined is None:
            return []
        owner, binding = defined
        value = binding.get("value") or {}
        if value.get("k") in {"name", "attr"}:
            return self.identities(owner, value, None)
        made = (
            self.flow.callee_targets(owner, value.get("callee") or {}, binding["node"])
            if value.get("k") == "call"
            else []
        )
        if not any(
            t.kind == "external" and (t.name or "").rsplit(".", 1)[-1] in {"APIRouter", "FastAPI"}
            for t in made
        ):
            return []
        router = (owner.input.locator, owner.input.scope.key, int(binding["ordinal"]))
        self.built[router] = (owner, value)
        return [router]

    def _own(self, router: Router) -> tuple[list[_Dependency], set[str]]:
        owner, value = self.built[router]
        application = _tail(value.get("callee") or {}) == "FastAPI"
        return self.flow._listed(owner, value, "application" if application else "router")

    def above(self, routers: list[Router]) -> tuple[list[_Dependency], set[str]]:
        """Dependencies a route on these routers inherits, and codes for unknown parts."""
        if not routers:
            return [], {"ROUTER_NOT_RESOLVED"}
        found: list[_Dependency] = []
        codes: set[str] = {"ROUTER_INCLUDE_NOT_LINKED"} if self.unlinked else set()
        queue, seen = list(routers), set(routers)
        while queue:
            router = queue.pop(0)
            own, unknown = self._own(router)
            found += own
            codes |= unknown
            for into, listed, extra in self.includes.get(router, []):
                found += listed
                codes |= extra
                if not into:
                    codes.add("ROUTER_INCLUDE_NOT_LINKED")
                for parent in into:
                    if parent not in seen:
                        seen.add(parent)
                        queue.append(parent)
        return found, codes


# ----------------------------------------------------------------------------- helpers


def _tail(shape: dict[str, Any]) -> str:
    if shape.get("k") == "name":
        return str(shape.get("id") or "")
    if shape.get("k") == "attr":
        return str((shape.get("path") or [""])[-1])
    return ""


def _names(shape: dict[str, Any] | None) -> list[dict[str, Any]]:
    """Every name or dotted name written in an annotation. ``Annotated`` metadata is a value."""
    shape = shape or {}
    k = shape.get("k")
    if k in {"name", "attr"}:
        return [shape]
    if k == "subscript":
        head = shape.get("value") or {}
        index = shape.get("index") or []
        inner = index[:1] if _tail(head) == "Annotated" else index
        return [*_names(head), *(n for item in inner for n in _names(item))]
    if k in {"union", "collection"}:
        return [n for item in shape.get("items") or [] for n in _names(item)]
    return []


def _label(shape: dict[str, Any]) -> str:
    if shape.get("k") == "name":
        return f"{shape.get('id')}()"
    if shape.get("k") == "attr":
        root = shape.get("root") or {}
        head = (
            root.get("id")
            if root.get("k") == "name"
            else ("this" if root.get("k") == "this" else "…")
        )
        return f"{head}.{'.'.join(shape.get('path') or [])}()"
    return "…()"


def _invocation(kind: str, awaited: bool) -> str:
    if kind == "coroutine_function":
        return "awaits" if awaited else "creates_coroutine"
    if kind == "generator_function":
        return "creates_generator"
    if kind == "async_generator_function":
        return "creates_async_generator"
    if kind == "js_async_function":
        return "awaits" if awaited else "invokes_until_first_await"
    if kind in {"js_generator_function"}:
        return "creates_generator"
    if kind in {"js_async_generator_function"}:
        return "creates_async_generator"
    return "invokes"


def _external_result(qualified: str) -> str:
    return qualified


def _framework_base(info: _ClassInfo) -> bool:
    return any(_tail(b) in {"BaseModel", "BaseSettings"} for b in info.bases)


def _status(shape: dict[str, Any]) -> int | None:
    if shape.get("k") == "lit" and shape.get("t") == "int":
        value = int(shape["v"])
        return value if 100 <= value <= 599 else None
    name = _tail(shape)
    match = _STATUS.match(name) if name else None
    return int(match.group(1)) if match else None


def _literal_text(shape: dict[str, Any] | None) -> str | None:
    """Literal string values are hashed; recognise the two FastAPI scope literals by hash."""
    if not shape or shape.get("t") != "str":
        return None
    import hashlib

    for value in ("function", "request"):
        if shape.get("sha256") == hashlib.sha256(value.encode()).hexdigest():
            return value
    return None


def _identity(entity_key: str | None) -> UUID | None:
    if not entity_key or not entity_key.startswith("api_endpoint:"):
        return None
    try:
        return UUID(entity_key.split(":")[1])
    except (ValueError, IndexError):
        return None


def _c3(
    head: list[tuple[str, str]], sequences: list[list[tuple[str, str]]]
) -> list[tuple[str, str]] | None:
    result = list(head)
    seqs = [list(s) for s in sequences if s]
    while seqs:
        for seq in seqs:
            candidate = seq[0]
            if not any(candidate in other[1:] for other in seqs):
                break
        else:
            return None
        result.append(candidate)
        seqs = [[x for x in s if x != candidate] for s in seqs]
        seqs = [s for s in seqs if s]
    return result


def _conditional_import(bindings: list[dict[str, Any]], targets: list[Target]) -> list[Target]:
    """More than one reaching definition including an import (``try: import a`` / ``except``,
    or ``if``-guarded imports): ``CONDITIONAL_IMPORT``."""
    if len(bindings) > 1 and any(b["kind"] == "import" for b in bindings):
        return [t.weaker("inferred", "CONDITIONAL_IMPORT") for t in targets]
    return targets


def _within(inner: list[int], outer: list[int]) -> bool:
    return (outer[0], outer[1]) <= (inner[0], inner[1]) and (inner[2], inner[3]) <= (
        outer[2],
        outer[3],
    )


def _extent(span: list[int]) -> tuple[int, int]:
    return (span[2] - span[0], span[3] - span[1])


def _split_scope(key: str) -> tuple[str, str]:
    """``scope:{locator}#{key}`` → (locator, key)."""
    body = key.removeprefix("scope:")
    locator, _, scope = body.rpartition("#")
    return locator, scope
