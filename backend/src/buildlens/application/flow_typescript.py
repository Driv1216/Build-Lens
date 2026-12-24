"""Stage 15 Milestone B: TS/TSX/JS call resolution, module resolution and framework semantics.

Imports, re-exports and barrels resolve through the shared ``import-resolution.v2`` resolver.
Receivers are typed by construction, declared field and parameter types, and return types;
interfaces have no body here, so a call through one stays a stated gap. React, TanStack Query,
react-hook-form and request-descriptor semantics follow the source-verified contracts recorded
for Milestone B.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field, replace
from typing import Any
from uuid import UUID

from buildlens.application.flow_inputs import (
    Emitter,
    FlowInput,
    ImportInput,
    ScopeView,
    anonymous_values,
    call_key,
    jsx_key,
    scope_key,
)
from buildlens.domain.flow import FANOUT, HTTP_CAVEAT, RULES, UNRESOLVED_NAMES
from buildlens.domain.flow_evidence import FlowCallsite

_DEPTH = 24  # links followed from one use: names, imports, re-exports, calls and fields
_WRAPPERS = {"memo", "forwardRef"}
_PLAIN = {"lit", "none", "name", "scope"}
_VALUES = {"instance", "class", "scope", "special", "object", "module"}
_GLOBALS = {
    "console",
    "window",
    "document",
    "fetch",
    "setTimeout",
    "setInterval",
    "clearTimeout",
    "clearInterval",
    "Promise",
    "JSON",
    "Object",
    "Array",
    "Math",
    "Date",
    "Number",
    "String",
    "Boolean",
    "Error",
    "Map",
    "Set",
    "URL",
    "URLSearchParams",
    "encodeURIComponent",
    "decodeURIComponent",
    "parseInt",
    "parseFloat",
    "isNaN",
    "structuredClone",
    "queueMicrotask",
    "requestAnimationFrame",
    "AbortController",
    "localStorage",
    "sessionStorage",
    "globalThis",
    "navigator",
    "location",
    "history",
    "alert",
    "confirm",
    "Symbol",
    "Reflect",
    "RegExp",
    "TextEncoder",
    "TextDecoder",
    "Intl",
    "BigInt",
    "crypto",
    "performance",
    "require",
}
_CLIENT_PACKAGES = {"openapi-fetch", "@hey-api/client-axios", "@hey-api/client-fetch"}
_VERBS_UPPER = {"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"}
_VERBS_LOWER = {v.lower() for v in _VERBS_UPPER}


@dataclass(frozen=True, slots=True)
class TsTarget:
    kind: str  # scope | class | instance | module | external | global | special | prop | param | unknown  # noqa: E501
    locator: str | None = None
    scope: str | None = None
    name: str | None = None
    tier: str = "derived"
    conditions: tuple[str, ...] = ()
    data: tuple[tuple[str, Any], ...] = ()
    # The class a member was looked up on, and whether the object is exactly that class (it was
    # constructed here) rather than possibly a subclass. ``after`` marks a ``super.m()`` lookup.
    receiver: str | None = None
    exact: bool = False
    after: bool = False

    def get(self, key: str) -> Any:
        return dict(self.data).get(key)

    def weaker(self, tier: str, *conditions: str) -> TsTarget:
        order = ("observed", "derived", "inferred", "unknown")
        new = tier if order.index(tier) > order.index(self.tier) else self.tier
        return replace(
            self, tier=new, conditions=tuple(sorted(set(self.conditions) | set(conditions)))
        )


def _unknown(code: str) -> TsTarget:
    return TsTarget("unknown", name=code, tier="unknown", conditions=(code,))


def _special(name: str, tier: str = "derived", *conditions: str, **data: Any) -> TsTarget:
    return TsTarget(
        "special",
        name=name,
        tier=tier,
        conditions=tuple(conditions),
        data=tuple(sorted(data.items())),
    )


@dataclass(slots=True)
class _Class:
    """A class declaration: its members by name and the scope that declares it."""

    key: str  # node key, ``tsclass:{locator}#{name}``
    locator: str
    name: str
    defining: str
    symbol: Any
    extends: dict[str, Any] | None
    line: int | None
    fields: dict[str, dict[str, Any]] = field(default_factory=dict)
    methods: dict[str, tuple[str, frozenset[str]]] = field(default_factory=dict)
    parameters: dict[str, dict[str, Any]] = field(default_factory=dict)
    initialisers: int = 0


class TypeScriptFlow:
    def __init__(self, inp: FlowInput, em: Emitter, facts: Any) -> None:
        self.inp, self.em, self.facts = inp, em, facts
        self.views: dict[tuple[str, str], ScopeView] = {}
        for sc in inp.scopes:
            if sc.language in {"TypeScript", "JavaScript"}:
                self.views[(sc.locator, sc.scope.key)] = ScopeView.of(sc)
        self.imports: dict[str, dict[str, ImportInput]] = {}
        for row in inp.imports:
            if row.form in {"es_import", "es_import_type", "require"}:
                self.imports.setdefault(row.locator, {})[row.local_name] = row
        # CommonJS: ``require`` calls by the digest their specifier literal carries.
        self.requires: dict[tuple[str, str], ImportInput] = {
            (row.locator, hashlib.sha256(str(row.from_module).encode()).hexdigest()): row
            for row in inp.imports
            if row.form == "require" and row.from_module
        }
        self.exports: dict[str, list[Any]] = {}
        for export in inp.exports:
            self.exports.setdefault(export.locator, []).append(export)
        self.symbols = {s.id: s for s in inp.symbols}
        self.by_owner: dict[UUID, ScopeView] = {
            v.input.scope.owner_symbol_id: v
            for v in self.views.values()
            if v.input.scope.owner_symbol_id is not None
        }
        self.modules, self.resolved_exports = facts.modules, facts.exports
        self.prop_bindings: dict[tuple[str, str, str], list[tuple[str, str]]] = {}
        # Effects per component (effect scope, deps or None, evidence) and state-setter calls
        # (callsite, component, state name, evidence), joined after all callsites.
        self.effects: dict[str, list[tuple[str, list[str] | None, str]]] = {}
        self.setters: list[tuple[str, str, str, str]] = []
        self.top: dict[tuple[str, str], list[Any]] = {}
        self.defaults: dict[str, list[Any]] = {}
        class_symbols: dict[tuple[str, str], list[Any]] = {}
        members: dict[UUID, list[Any]] = {}
        for symbol in inp.symbols:
            if symbol.kind == "class":
                class_symbols.setdefault((symbol.locator, symbol.name), []).append(symbol)
            if symbol.parent_id is None:
                self.top.setdefault((symbol.locator, symbol.name), []).append(symbol)
                if symbol.exported == "default":
                    self.defaults.setdefault(symbol.locator, []).append(symbol)
            elif symbol.kind == "method":
                members.setdefault(symbol.parent_id, []).append(symbol)
        self.classes: dict[str, _Class] = {}
        self.class_of: dict[UUID, str] = {}  # class symbol -> class key
        self.field_owner: dict[tuple[str, str], str] = {}  # scope of an arrow field -> class key
        for (locator, scope), view in sorted(self.views.items()):
            for binding in view.bindings:
                if binding["kind"] == "class":
                    symbols = class_symbols.get((locator, binding["name"]), [])
                    self._class(
                        locator, scope, binding, symbols[0] if len(symbols) == 1 else None, members
                    )
        self._chains: dict[str, tuple[list[str], bool]] = {}
        self._subclasses: dict[str, list[str]] | None = None
        self._active: set[tuple[Any, ...]] = set()
        self._found: dict[tuple[Any, ...], list[TsTarget]] = {}
        self._cuts = 0
        self.known = {
            s.name
            for s in inp.symbols
            if s.locator in self.imports or s.locator in {loc for loc, _ in self.views}
        }

    def _class(
        self,
        locator: str,
        scope: str,
        binding: dict[str, Any],
        symbol: Any,
        members: dict[UUID, list[Any]],
    ) -> None:
        value = binding.get("value") or {}
        key = f"tsclass:{locator}#{binding['name']}"
        if key in self.classes:  # the same name declared again in another scope
            key = f"{key}@{scope}"
        found = _Class(
            key,
            locator,
            binding["name"],
            scope,
            symbol,
            value.get("extends"),
            (value.get("span") or [None])[0],
            {str(f["name"]): f for f in value.get("fields") or []},
            initialisers=int(value.get("instance_fields") or 0),
        )
        for member in members.get(symbol.id, []) if symbol is not None else []:
            view = self.by_owner.get(member.id)
            if view is None:
                continue
            modifiers = frozenset(view.input.scope.summary.get("modifiers") or [])
            if "set" not in modifiers:
                found.methods[member.name] = (view.input.scope.key, modifiers)
            if member.name == "constructor":
                found.parameters = {str(p["name"]): p for p in view.parameters if p.get("property")}
        for name, declared in found.fields.items():
            made = declared.get("value") or {}
            if made.get("k") == "scope" and made.get("key"):
                self.field_owner[(locator, made["key"])] = key
                found.methods.setdefault(name, (made["key"], frozenset()))
        self.classes[key] = found
        if symbol is not None:
            self.class_of[symbol.id] = key

    # ----------------------------------------------------------------- lookup

    def parent(self, view: ScopeView) -> ScopeView | None:
        key = view.input.scope.parent_key
        return self.views.get((view.input.locator, key)) if key else None

    def _cut(self, code: str) -> list[TsTarget]:
        """A search given up by a limit or a cycle: the answer depends on where it started, so
        no enclosing lookup may be remembered."""
        self._cuts += 1
        return [_unknown(code)]

    def lookup(
        self, view: ScopeView, name: str, node: int | None, depth: int = 0
    ) -> list[TsTarget]:
        """What a name may be at a point of its scope. Whole answers are remembered."""
        key = ("lookup", view.input.locator, view.input.scope.key, name, node)
        if key in self._found:
            return self._found[key]
        if key in self._active:
            return self._cut("RESOLUTION_CYCLE")
        if depth > _DEPTH:
            return self._cut("RESOLUTION_DEPTH")
        before = self._cuts
        self._active.add(key)
        try:
            found = self._lookup(view, name, node, depth)
        finally:
            self._active.discard(key)
        if self._cuts == before:
            self._found[key] = found
        return found

    def _lookup(self, view: ScopeView, name: str, node: int | None, depth: int) -> list[TsTarget]:
        if name in view.by_name:
            bindings = view.reaching_at(name, node) if node is not None else view.by_name[name]
            if not bindings:
                bindings = view.by_name[name]  # hoisted function declarations and closures
            return self._merge(
                [t for b in bindings for t in self.interpret(view, b, depth + 1)], len(bindings)
            )
        cursor = self.parent(view)
        while cursor is not None:
            if name in cursor.by_name:
                found = [
                    t for b in cursor.by_name[name] for t in self.interpret(cursor, b, depth + 1)
                ]
                merged = self._merge(found, len(cursor.by_name[name]))
                if (
                    len(cursor.by_name[name]) > 1
                    and cursor.input.scope.kind != "module"
                    and len(merged) > 1
                ):
                    return [t.weaker("unknown", "CLOSURE_REBINDING") for t in merged]
                return merged
            cursor = self.parent(cursor)
        row = self.imports.get(view.input.locator, {}).get(name)
        if row is not None:
            return [t for t in self.import_target(row, depth + 1)]
        if name in _GLOBALS:
            return [TsTarget("global", name=name, tier="observed")]
        return [_unknown("NAME_UNRESOLVED")]

    @staticmethod
    def _merge(targets: list[TsTarget], definitions: int) -> list[TsTarget]:
        unique: dict[tuple[Any, ...], TsTarget] = {}
        for t in targets:
            unique.setdefault((t.kind, t.locator, t.scope, t.name, t.data), t)
        values = list(unique.values())
        if len(values) > 1:
            values = [t.weaker("inferred", "MULTIPLE_REACHING_DEFINITIONS") for t in values]
        return values[: FANOUT + 1]

    def import_target(self, row: ImportInput, depth: int) -> list[TsTarget]:
        specifier = str(row.from_module or "")
        resolved = self.modules.typescript(row.locator, row.from_module)
        evidence = (("import", row.row_digest),)
        undeclared = resolved.reason == "PACKAGE_NOT_DECLARED"
        if resolved.status == "external" or undeclared:
            # A package no manifest declares is outside the repository all the same; the missing
            # declaration is stated.
            qual = f"{specifier}.{row.name}" if row.name not in {"*", ""} else specifier
            return [
                TsTarget(
                    "external",
                    name=qual,
                    tier="inferred" if undeclared else "derived",
                    conditions=(
                        f"EXTERNAL_PACKAGE:{_package(specifier)}",
                        *((resolved.reason,) if undeclared else resolved.conditions),
                    ),
                    data=evidence,
                )
            ]
        if resolved.status != "resolved" or resolved.locator is None:
            code = "AMBIGUOUS" if resolved.status == "ambiguous" else "NOT_FOUND"
            return [
                TsTarget(
                    "unknown",
                    name=f"IMPORT_{code}",
                    tier="unknown",
                    conditions=(f"IMPORT_{code}", resolved.reason),
                )
            ]
        if row.name == "*":
            found = [TsTarget("module", resolved.locator, data=evidence)]
        else:
            found = self.exported(resolved.locator, row.name, depth + 1)
        return [t.weaker(resolved.tier, *resolved.conditions) for t in found]

    def exported(self, locator: str, name: str, depth: int) -> list[TsTarget]:
        """What a module exports under ``name``, followed to the module that defines it."""
        if depth > _DEPTH:
            return self._cut("RESOLUTION_DEPTH")
        found = self.resolved_exports.symbol(locator, name)
        if found.status == "resolved" and found.locator:
            targets = (
                [TsTarget("module", found.locator)]
                if found.name is None
                else self._defined(found.locator, found.name, depth + 1)
            )
            return [t.weaker(found.tier, *found.conditions) for t in targets]
        if found.status == "external":
            for row in self.exports.get(found.hops[-1] if found.hops else locator, []):
                if row.kind == "reexport" and row.name == name and row.source_module:
                    package = _package(row.source_module)
                    return [
                        TsTarget(
                            "external",
                            name=f"{row.source_module}.{row.local_name or name}",
                            conditions=(f"EXTERNAL_PACKAGE:{package}",),
                        )
                    ]
        # A name the export rows do not explain may still be a module-level binding.
        module = self.views.get((locator, "m"))
        if module is not None and name in module.by_name:
            return self.lookup(module, name, None, depth + 1)
        if stored := self._commonjs(module, name, depth):
            return stored
        code = "NAME_NOT_EXPORTED" if found.reason == "NAME_NOT_FOUND" else found.reason
        return [_unknown(code)]

    def _commonjs(self, module: ScopeView | None, name: str, depth: int) -> list[TsTarget]:
        """A name stored on ``exports`` or in the object assigned to ``module.exports``."""
        if module is None:
            return []
        for binding in (f"exports.{name}", f"module.exports.{name}"):
            if binding in module.by_name:
                return self.lookup(module, binding, None, depth + 1)
        if "module.exports" not in module.by_name:
            return []
        return [
            found
            for t in self.lookup(module, "module.exports", None, depth + 1)
            for found in self._member(t, name, depth + 1)
        ]

    def _defined(self, locator: str, name: str, depth: int) -> list[TsTarget]:
        module = self.views.get((locator, "m"))
        if module is not None and name in module.by_name:
            return self.lookup(module, name, None, depth + 1)
        symbols = self.defaults.get(locator, []) if name == "default" else []
        for symbol in symbols or self.top.get((locator, name), []):
            view = self.by_owner.get(symbol.id)
            if view is not None:
                return [TsTarget("scope", locator, view.input.scope.key)]
            if symbol.id in self.class_of:
                return [self._class_target(self.class_of[symbol.id])]
        return self._commonjs(module, name, depth) or [_unknown("EXPORT_VALUE_UNKNOWN")]

    def _class_target(self, key: str) -> TsTarget:
        cls = self.classes[key]
        return TsTarget("class", cls.locator, name=cls.name, data=(("class", key),), exact=True)

    def interpret(self, view: ScopeView, binding: dict[str, Any], depth: int) -> list[TsTarget]:
        kind, value = binding["kind"], binding.get("value") or {}
        locator = view.input.locator
        if kind == "def":
            key = value.get("key")
            return [TsTarget("scope", locator, key)] if key else [_unknown("SCOPE_NOT_PLANNED")]
        if kind == "class":
            for key in (
                f"tsclass:{locator}#{binding['name']}@{view.input.scope.key}",
                f"tsclass:{locator}#{binding['name']}",
            ):
                if key in self.classes:
                    return [self._class_target(key)]
            return [_unknown("CLASS_NOT_PLANNED")]
        if kind == "param":
            typed = self._parameter_type(view, value, depth)
            if typed:
                return typed
            if value.get("k") == "property" and (value.get("from") or {}).get("k") == "param":
                return [
                    TsTarget(
                        "prop",
                        locator,
                        view.input.scope.key,
                        name=value.get("key"),
                        tier="inferred",
                    )
                ]
            if value.get("k") == "param" and value.get("index") == 0:
                return [TsTarget("prop", locator, view.input.scope.key, name=None, tier="inferred")]
            return [
                TsTarget(
                    "param",
                    locator,
                    view.input.scope.key,
                    name=binding["name"],
                    tier="unknown",
                    conditions=("CALLABLE_PARAMETER",),
                )
            ]
        if kind in {"declare", "assign", "attribute_store"}:
            found = self.value(view, value, binding["node"], depth)
            if binding.get("type") and not any(t.kind in _VALUES for t in found):
                typed = self.type_of(view, binding["type"], depth)
                return [t.weaker("inferred", "ANNOTATION_TRUSTED") for t in typed] or found
            return found
        return [_unknown("VALUE_KIND_" + kind.upper())]

    def _parameter_type(self, view: ScopeView, value: dict[str, Any], depth: int) -> list[TsTarget]:
        if value.get("k") != "param":
            return []
        index = int(value.get("index") or 0)
        declared = view.parameters[index].get("type") if index < len(view.parameters) else None
        return [
            t.weaker("inferred", "ANNOTATION_TRUSTED")
            for t in (self.type_of(view, declared, depth) if declared else [])
        ]

    def type_of(
        self, view: ScopeView, shape: dict[str, Any] | None, depth: int, *, awaited: bool = False
    ) -> list[TsTarget]:
        """Instances of the repository classes a type names. ``Promise<T>`` counts only for an
        awaited value. Interfaces, type aliases and primitives give nothing."""
        shape = shape or {}
        k = shape.get("k")
        if depth > _DEPTH:
            self._cuts += 1
            return []
        if k == "union":
            items = [i for i in shape.get("items") or [] if i.get("k") != "lit"]
            found = [t for i in items for t in self.type_of(view, i, depth + 1, awaited=awaited)]
            several = len(items) > 1
            return [t.weaker("inferred", "UNION_ALTERNATIVES") for t in found] if several else found
        if k == "subscript":
            head, index = shape.get("value") or {}, shape.get("index") or []
            if head.get("id") == "Promise":
                return self.type_of(view, index[0], depth + 1) if awaited and index else []
            return self.type_of(view, head, depth + 1)
        if k not in {"name", "attr"}:
            return []
        return [
            replace(t, kind="instance", exact=False)
            for t in self.callee(view, shape, None, depth + 1)
            if t.kind == "class"
        ]

    def value(
        self, view: ScopeView, value: dict[str, Any], node: int | None, depth: int
    ) -> list[TsTarget]:
        k = value.get("k")
        if depth > _DEPTH:
            return self._cut("RESOLUTION_DEPTH")
        if k == "scope":
            key = value.get("key")
            return (
                [TsTarget("scope", view.input.locator, key)]
                if key
                else [_unknown("SCOPE_NOT_PLANNED")]
            )
        if k == "name":
            return self.lookup(view, value["id"], node, depth + 1)
        if k == "attr":
            return self.attribute(view, value, node, depth + 1)
        if k == "fallback":
            options = [
                t for o in value.get("options") or [] for t in self.value(view, o, node, depth + 1)
            ]
            return [
                t.weaker("inferred", "FALLBACK_ALTERNATIVES")
                for t in options
                if t.kind != "unknown"
            ] or [_unknown("FALLBACK_UNKNOWN")]
        if k in {"call", "new"}:
            return self.call_value(view, value, node, depth)
        if k == "await":
            inner = value.get("value") or {}
            if inner.get("k") == "call":
                return self.call_value(view, inner, node, depth, awaited=True)
            return self.value(view, inner, node, depth + 1)
        if k == "object":
            return [
                TsTarget(
                    "object",
                    view.input.locator,
                    view.input.scope.key,
                    data=(("shape", _freeze(value)),),
                )
            ]
        if k in {"property", "unpack"}:
            source = value.get("from") or {}
            if source.get("k") in {"call", "await", "name"}:
                made = self.value(view, source, node, depth + 1)
                if k == "property":
                    return [t for m in made for t in self._property(m, value.get("key"))]
                return [t for m in made for t in self._unpacked(m, int(value.get("index", 0)))]
        return [_unknown("VALUE_" + str(k).upper())]

    def call_value(
        self,
        view: ScopeView,
        shape: dict[str, Any],
        node: int | None,
        depth: int,
        *,
        awaited: bool = False,
    ) -> list[TsTarget]:
        callee = shape.get("callee") or {}
        if callee.get("k") == "name" and callee.get("id") == "require":
            literal = (shape.get("args") or [{}])[0].get("sha256")
            row = self.requires.get((view.input.locator, str(literal)))
            if row is not None:
                return self.import_target(replace(row, name="*"), depth + 1)
        callees = self.callee(view, callee, node, depth + 1)
        results: list[TsTarget] = []
        for t in callees:
            qual = t.name or ""
            if shape.get("k") == "new" and t.kind == "class":
                results.append(
                    TsTarget(
                        "instance",
                        t.locator,
                        name=t.name,
                        tier=t.tier,
                        conditions=t.conditions,
                        data=t.data,
                        exact=t.exact,
                    )
                )
            elif (
                t.kind == "external"
                and _package(qual) == "react"
                and qual.rsplit(".", 1)[-1] in _WRAPPERS
            ):
                args = shape.get("args") or []
                results += [
                    v.weaker("derived", "COMPONENT_WRAPPER")
                    for v in (self.value(view, args[0], node, depth + 1) if args else [])
                ]
            elif t.kind == "external" and _package(qual) == "react" and qual.endswith(".lazy"):
                results.append(_unknown("LAZY_COMPONENT"))
            elif (
                t.kind == "external" and _package(qual) == "react" and qual.endswith(".useCallback")
            ):
                args = shape.get("args") or []
                results += self.value(view, args[0], node, depth + 1) if args else []
            elif t.kind == "external" and _package(qual) == "react" and qual.endswith(".useState"):
                results.append(_special("use_state", t.tier))
            elif (
                t.kind == "external"
                and qual.endswith(".useNavigate")
                and _package(qual) in {"react-router", "react-router-dom", "@tanstack/react-router"}
            ):
                results.append(_special("navigate", t.tier))
            elif (
                t.kind == "external"
                and _package(qual) == "@tanstack/react-query"
                and qual.endswith(".useMutation")
            ):
                options = (shape.get("args") or [{}])[0]
                results.append(
                    _special(
                        "mutation",
                        "inferred",
                        options=_freeze(options),
                        scope=view.input.scope.key,
                        locator=view.input.locator,
                    )
                )
            elif (
                t.kind == "external"
                and _package(qual) == "@tanstack/react-query"
                and qual.endswith(".useQueryClient")
            ):
                results.append(_special("query_client", "inferred"))
            elif (
                t.kind == "external"
                and _package(qual) == "react-hook-form"
                and qual.endswith(".useForm")
            ):
                results.append(_special("use_form", t.tier))
            elif (
                t.kind == "external"
                and _package(qual) in _CLIENT_PACKAGES
                and qual.rsplit(".", 1)[-1] in {"createClient", "default", "createConfig"}
            ):
                options = (shape.get("args") or [{}])[0]
                base = (
                    _object(options).get("baseUrl", {}).get("path")
                    if options.get("k") == "object"
                    else None
                )
                results.append(
                    _special(
                        "api_client",
                        "inferred",
                        "DESCRIPTOR_CLIENT_PACKAGE",
                        package=_package(qual),
                        base=base,
                    )
                )
            elif t.kind == "scope":
                results += self._returned(t, depth + 1, awaited)
            else:
                results.append(_unknown("CALL_RESULT_UNKNOWN"))
        return results or [_unknown("CALL_RESULT_UNKNOWN")]

    def _returned(self, function: TsTarget, depth: int, awaited: bool = False) -> list[TsTarget]:
        """What a repository function returns: a recognised factory, its declared class, or what
        its ``return`` statements resolve to. An un-awaited async call returns a promise."""
        view = self.views.get((function.locator or "", function.scope or ""))
        if view is None:
            return [_unknown("CALL_RESULT_UNKNOWN")]
        if depth > _DEPTH:
            return self._cut("RESOLUTION_DEPTH")
        scope = view.input.scope
        if scope.callable_kind == "js_async_function" and not awaited:
            return [_unknown("PROMISE_VALUE")]
        guard = ("returned", view.input.locator, scope.key)
        if guard in self._active:
            return self._cut("CALL_RESULT_RECURSION")
        self._active.add(guard)
        try:
            values: list[TsTarget] = []
            opaque = False
            for shape in scope.summary.get("returns") or []:
                if shape.get("k") == "object" and self._client_object(view, shape):
                    values.append(
                        _special(
                            "api_client",
                            "inferred",
                            "DESCRIPTOR_CLIENT_FACTORY_SHAPE",
                            package="repository",
                        )
                    )
                elif shape.get("k") not in {"lit", "none", "jsx"}:
                    found = self.value(view, shape, None, depth + 1)
                    values += [t for t in found if t.kind in _VALUES]
                    opaque = opaque or any(t.kind not in _VALUES for t in found)
            if not values:
                values = [
                    t.weaker("inferred", "RETURN_ANNOTATION_TRUSTED")
                    for t in self.type_of(
                        view, scope.summary.get("return_annotation"), depth, awaited=awaited
                    )
                ]
        finally:
            self._active.discard(guard)
        partial = ("RETURN_PARTIALLY_RESOLVED",) if opaque else ()
        return [
            t if t.kind == "special" else t.weaker("inferred", "RETURN_VALUE_INFERRED", *partial)
            for t in values
        ] or [_unknown("CALL_RESULT_UNKNOWN")]

    def _client_object(self, view: ScopeView, shape: dict[str, Any]) -> bool:
        """A vendored request client: an object with ≥3 HTTP-verb keys and ``request``, built in a
        module that imports ``axios`` or calls ``fetch`` (``DESCRIPTOR_CLIENT_FACTORY_SHAPE``)."""
        keys = {str(k.get("key")) for k in shape.get("keys") or []}
        if len(keys & _VERBS_LOWER) < 3 or "request" not in keys:
            return False
        imports = self.imports.get(view.input.locator, {})
        return any(row.from_module == "axios" for row in imports.values()) or any(
            c.callee.get("k") == "name" and c.callee.get("id") == "fetch"
            for (loc, _), v in self.views.items()
            if loc == view.input.locator
            for c in v.input.scope.callsites
        )

    def _property(self, target: TsTarget, key: Any) -> list[TsTarget]:
        if target.kind == "special" and target.name == "use_form" and key == "handleSubmit":
            return [_special("handle_submit", target.tier)]
        if (
            target.kind == "special"
            and target.name == "mutation"
            and key in {"mutate", "mutateAsync"}
        ):
            return [
                _special(
                    "mutation_call",
                    target.tier,
                    *target.conditions,
                    method=key,
                    **dict(target.data),
                )
            ]
        if target.kind in {"object", "instance", "module"}:
            return self._member(target, str(key), 2)
        return [_unknown("PROPERTY_UNKNOWN")]

    def _unpacked(self, target: TsTarget, index: int) -> list[TsTarget]:
        if target.kind == "special" and target.name == "use_state" and index == 1:
            return [_special("state_setter", target.tier)]
        return [_unknown("UNPACKED_VALUE")]

    # ----------------------------------------------------------------- callees

    def callee(
        self, view: ScopeView, shape: dict[str, Any], node: int | None, depth: int = 0
    ) -> list[TsTarget]:
        k = shape.get("k")
        if k == "name":
            return self.lookup(view, shape["id"], node, depth)
        if k == "attr":
            return self.attribute(view, shape, node, depth)
        if k == "fallback":
            return self.value(view, shape, node, depth)
        if k in {"call", "new"}:
            return [_unknown("CALL_RESULT_RECEIVER")]
        if k == "super":
            own = next((str(t.get("class")) for t in self._this(view) if t.get("class")), None)
            if own is None:
                return [_unknown("SUPER_CLASS_UNKNOWN")]
            order, complete = self.chain(own)
            constructor = self._method_in(order[1:], "constructor")
            if constructor is None:
                return [
                    _unknown("SUPER_CONSTRUCTOR_IMPLICIT" if complete else "SUPER_CLASS_UNKNOWN")
                ]
            return [constructor.weaker("derived", "SUPER_CONSTRUCTOR")]
        return [_unknown("DYNAMIC_CALLEE")]

    def attribute(
        self,
        view: ScopeView,
        shape: dict[str, Any],
        node: int | None,
        depth: int,
        read: list[TsTarget] | None = None,
    ) -> list[TsTarget]:
        """Follow a member chain. ``read`` collects the accessors it runs."""
        root = shape.get("root") or {}
        path = list(shape.get("path") or [])
        if root.get("k") == "this":
            current = self._this(view)
        elif root.get("k") == "super":
            current = [replace(t, after=True) for t in self._this(view)]
        elif root.get("k") in {"name", "fallback"}:
            current = self.callee(view, root, node, depth + 1)
        elif root.get("k") in {"call", "new"}:
            current = self.call_value(view, root, node, depth + 1)
        else:
            return [_unknown("DYNAMIC_RECEIVER")]
        for attribute in path:
            nxt: list[TsTarget] = []
            for t in current:
                for found in self._member(t, attribute, depth):
                    if not found.get("accessor"):
                        nxt.append(found)
                        continue
                    if read is not None:
                        read.append(found)
                    nxt += self._returned(found, depth + 1)
            current = self._merge(nxt, 1)
        return current

    def _this(self, view: ScopeView) -> list[TsTarget]:
        """``this`` in a method, an arrow field, or an arrow inside either. A ``function`` has its
        own ``this``, which is not known."""
        cursor: ScopeView | None = view
        while cursor is not None:
            scope = cursor.input.scope
            key = self.field_owner.get((cursor.input.locator, scope.key))
            if scope.kind == "method" and scope.owner_symbol_id is not None:
                owner = self.symbols.get(scope.owner_symbol_id)
                key = self.class_of.get(owner.parent_id) if owner and owner.parent_id else None
            if key is not None:
                return [replace(self._class_target(key), kind="instance", exact=False)]
            if scope.kind in {"function", "function_expression", "method", "module"}:
                break
            cursor = self.parent(cursor)
        return [_unknown("THIS_UNKNOWN")]

    def chain(self, key: str) -> tuple[list[str], bool]:
        """A class and its resolved bases, nearest first; the flag is False when a base is
        external or unresolved, so a member may come from a class that is not visible."""
        if key not in self._chains:
            order, complete, current = [key], True, self.classes[key]
            while current.extends:
                defining = self.views.get((current.locator, current.defining))
                bases = [
                    t.get("class")
                    for t in (self.value(defining, current.extends, None, 1) if defining else [])
                    if t.kind == "class"
                ]
                if len(bases) != 1 or bases[0] in order:
                    complete = False
                    break
                order.append(bases[0])
                current = self.classes[bases[0]]
            self._chains[key] = (order, complete)
        return self._chains[key]

    def subclasses(self, key: str) -> list[str]:
        if self._subclasses is None:
            found: dict[str, list[str]] = {}
            for other in self.classes:
                for base in self.chain(other)[0][1:]:
                    found.setdefault(base, []).append(other)
            self._subclasses = found
        return self._subclasses.get(key, [])

    def _method_in(self, order: list[str], name: str) -> TsTarget | None:
        for key in order:
            found = self.classes[key].methods.get(name)
            if found is not None:
                data = (("accessor", True),) if "get" in found[1] else ()
                return TsTarget("scope", self.classes[key].locator, found[0], data=data)
        return None

    def _instance_member(self, t: TsTarget, attribute: str, depth: int) -> list[TsTarget]:
        key = str(t.get("class"))
        order, complete = self.chain(key)
        weak = () if complete else ("BASE_CLASS_UNRESOLVED",)
        found = self._method_in(order[1:] if t.after else order, attribute)
        if found is not None:
            own = attribute in self.classes[key].methods and not t.after
            sure = own or complete
            found = found.weaker("derived" if sure else "inferred", *(() if sure else weak))
            return [
                replace(
                    found.weaker(t.tier, *t.conditions), receiver=key, exact=t.exact, after=t.after
                )
            ]
        guard = ("member", key, attribute)
        if t.kind == "instance" and guard in self._active:
            self._cuts += 1
        elif t.kind == "instance":
            self._active.add(guard)
            try:
                typed = self._field(order, attribute, depth)
            finally:
                self._active.discard(guard)
            if typed:
                return [x.weaker(t.tier, *t.conditions) for x in typed]
        if not t.exact and any(
            self._method_in(self.chain(sub)[0], attribute) for sub in self.subclasses(key)
        ):
            return [
                TsTarget(
                    "unknown",
                    scope=attribute,
                    name="ATTRIBUTE_ONLY_IN_SUBCLASSES",
                    tier="unknown",
                    receiver=key,
                )
            ]
        return [_unknown("ATTRIBUTE_NOT_FOUND" if complete else "BASE_CLASS_UNRESOLVED")]

    def _field(self, order: list[str], attribute: str, depth: int) -> list[TsTarget]:
        """The type of a field: its declaration, a promoted constructor parameter, its
        initialiser, else every value the constructor stores in it."""
        for key in order:
            cls = self.classes[key]
            view = self.views.get((cls.locator, cls.defining))
            if view is None:
                continue
            for declared in (cls.fields.get(attribute), cls.parameters.get(attribute)):
                if declared is None:
                    continue
                typed = self.type_of(view, declared.get("type"), depth + 1)
                if typed:
                    return [t.weaker("inferred", "FIELD_ANNOTATION_TRUSTED") for t in typed]
                made = self.value(view, declared.get("value") or {}, None, depth + 1)
                known = [t for t in made if t.kind in _VALUES]
                if known:
                    return [t.weaker("inferred", "FIELD_TYPE_FROM_ASSIGNMENT") for t in known]
            constructor = cls.methods.get("constructor")
            body = self.views.get((cls.locator, constructor[0])) if constructor else None
            stores = body.by_name.get(f"this.{attribute}", []) if body else []
            found = [
                t
                for b in stores
                for t in (
                    self.value(body, b.get("value") or {}, b["node"], depth + 1) if body else []
                )
                if t.kind in _VALUES
            ]
            if found:
                several = ("FIELD_ASSIGNED_SEVERAL_TYPES",) if len(stores) > 1 else ()
                return [
                    t.weaker("inferred", "FIELD_TYPE_FROM_ASSIGNMENT", *several)
                    for t in self._merge(found, len(stores))
                ]
        return []

    def _member(self, t: TsTarget, attribute: str, depth: int) -> list[TsTarget]:
        if t.kind == "module" and t.locator:
            return [
                x.weaker(t.tier, *t.conditions)
                for x in self.exported(t.locator, attribute, depth + 1)
            ]
        if t.kind in {"class", "instance"} and t.get("class"):
            return self._instance_member(t, attribute, depth)
        if t.kind == "object":
            shape = _thaw(t.get("shape"))
            view = self.views.get((t.locator or "", t.scope or ""))
            found = _object(shape).get(attribute)
            if found is not None and view is not None:
                return [
                    x.weaker(t.tier, *t.conditions)
                    for x in self.value(view, found, None, depth + 1)
                ]
            whole = int(shape.get("size") or 0) == len(shape.get("keys") or []) and not any(
                k.get("spread") for k in shape.get("keys") or []
            )
            return [_unknown("ATTRIBUTE_NOT_FOUND" if whole else "OBJECT_NOT_LITERAL")]
        if t.kind == "external":
            return [
                TsTarget(
                    "external", name=f"{t.name}.{attribute}", tier=t.tier, conditions=t.conditions
                )
            ]
        if t.kind == "global":
            return [TsTarget("global", name=f"{t.name}.{attribute}", tier=t.tier)]
        if t.kind == "special":
            if t.name == "api_client":
                return [
                    _special("descriptor", t.tier, *t.conditions, verb=attribute, **dict(t.data))
                ]
            if t.name == "query_client" and attribute in {
                "invalidateQueries",
                "refetchQueries",
                "resetQueries",
            }:
                return [_special("invalidate", t.tier, *t.conditions, method=attribute)]
            if t.name == "mutation" and attribute in {"mutate", "mutateAsync"}:
                return [
                    _special(
                        "mutation_call", t.tier, *t.conditions, method=attribute, **dict(t.data)
                    )
                ]
        if t.kind == "prop":
            return (
                [TsTarget("prop", t.locator, t.scope, name=attribute, tier="inferred")]
                if t.name is None
                else [_unknown("PROP_MEMBER")]
            )
        if t.kind == "unknown":
            return [t]
        return [_unknown("RECEIVER_TYPE_UNKNOWN")]

    # ----------------------------------------------------------------- emission

    def run(self, endpoints: list[Any]) -> None:
        for (locator, key), view in sorted(self.views.items()):
            sc = view.input
            self.em.node(
                scope_key(locator, key),
                "function"
                if sc.scope.kind in {"function", "method"}
                or (sc.scope.name and sc.scope.kind != "module")
                else "scope",
                sc.scope.name or sc.scope.kind,
                locator,
                {
                    "kind": sc.scope.kind,
                    "callable_kind": sc.scope.callable_kind,
                    "scope": key,
                    "truncated": sc.scope.truncated,
                    "identity": self._identity(sc.scope.owner_symbol_id),
                    "language": sc.language,
                    **self._membership(view),
                    **self._unresolved_references(view),
                },
                [self.em.scope_ev(sc)],
            )
            if sc.scope.truncated:
                self.em.diagnose(
                    "FLOW_SCOPE_TRUNCATED", scope_key(locator, key), limit=sc.scope.truncated
                )
            if sc.scope.kind == "module":
                self.em.entry(
                    "module",
                    locator,
                    locator,
                    scope_key(locator, key),
                    locator,
                    [self.em.scope_ev(sc)],
                )
        for cls in self.classes.values():
            self.declare(cls)
        for view in self.views.values():
            self.jsx(view)
        for _, view in sorted(self.views.items()):
            self.references(view)
        for locator, key in anonymous_values(self.views):
            sc = self.views[(locator, key)].input
            self.em.edge(
                "references_value",
                scope_key(locator, str(sc.scope.parent_key)),
                scope_key(locator, key),
                "observed",
                RULES["references"],
                ("FUNCTION_VALUE_CREATED_HERE",),
                {"sites": 1, "lines": [sc.scope.span.start_line]},
                [self.em.scope_ev(sc)],
            )
        for (_, _), view in sorted(self.views.items()):
            for callsite in view.input.scope.callsites:
                self.callsite(view, callsite, endpoints)
        self.reruns()

    # ----------------------------------------------------------------- declarations and values

    def _node(self, t: TsTarget) -> str | None:
        """The flow node of a declaration, or None for anything that is not one."""
        if t.kind == "scope" and t.locator and t.scope:
            return scope_key(t.locator, t.scope)
        return str(t.get("class")) if t.kind == "class" else None

    def _use(
        self,
        relation: str,
        source: str,
        view: ScopeView,
        uses: list[tuple[TsTarget, int | None]],
        **attributes: Any,
    ) -> None:
        self.em.uses(
            relation,
            source,
            [
                (node, t.tier, t.conditions, line)
                for t, line in uses
                if (node := self._node(t)) is not None
            ],
            RULES["references"],
            [self.em.scope_ev(view.input)],
            **attributes,
        )

    def _types(
        self, view: ScopeView, shapes: list[dict[str, Any] | None], line: int | None
    ) -> list[tuple[TsTarget, int | None]]:
        return [
            (t, line)
            for shape in shapes
            for name in _type_names(shape or {})
            for t in self.callee(view, name, None, 1)
            if t.kind == "class"
        ]

    def declare(self, cls: _Class) -> None:
        """The class node, what it extends, the types its fields name and what its field
        initialisers construct or call. Initialisers run once per ``new``."""
        view = self.views[(cls.locator, cls.defining)]
        em, evidence = self.em, [self.em.scope_ev(view.input)]
        complete = self.chain(cls.key)[1]
        em.node(
            cls.key,
            "scope",
            cls.name,
            cls.locator,
            {
                "kind": "class",
                "identity": self._identity(cls.symbol.id if cls.symbol is not None else None),
                "language": view.input.language,
                **({} if complete else {"bases_incomplete": True}),
            },
            evidence,
        )
        if cls.extends:
            bases = self.value(view, cls.extends, None, 1)
            self._use("inherits", cls.key, view, [(t, cls.line) for t in bases])
        declared = [*cls.fields.values(), *cls.parameters.values()]
        self._use(
            "references_type",
            cls.key,
            view,
            self._types(view, [d.get("type") for d in declared], cls.line),
        )
        for name, declared_field in sorted(cls.fields.items()):
            value = declared_field.get("value") or {}
            if value.get("k") not in {"new", "call"} or declared_field.get("static"):
                continue  # a static initialiser runs once, where the class is defined
            for t in self.callee(view, value.get("callee") or {}, None, 1):
                node = self._node(t)
                if node is None:
                    continue
                em.edge(
                    "constructs" if t.kind == "class" else "invokes",
                    cls.key,
                    node,
                    t.tier,
                    RULES["ts_construction"],
                    (*t.conditions, "RUNS_AT_CONSTRUCTION"),
                    {"field": name},
                    evidence,
                )

    def references(self, view: ScopeView) -> None:
        """Functions and classes read as values, accessors a member read runs, and classes a
        declaration names as types. A callee is a callsite, not a reference."""
        values: list[tuple[TsTarget, int | None]] = []
        getters: list[tuple[TsTarget, int | None]] = []
        for ref in view.input.scope.summary.get("value_refs") or []:
            shape, line = ref["shape"], ref.get("line")
            read: list[TsTarget] = []
            if shape.get("k") == "attr":
                found = self.attribute(view, shape, ref["node"], 0, read=read)
            else:
                found = self.lookup(view, shape["id"], ref["node"])
            getters += [(t, line) for t in read]
            if not ref.get("receiver") and not read:
                values += [(t, line) for t in found]
        source = scope_key(view.input.locator, view.input.scope.key)
        self._use("references_value", source, view, values)
        self._use("reads_property", source, view, getters)
        summary = view.input.scope.summary
        shapes = [
            *(p.get("type") for p in view.parameters),
            summary.get("return_annotation"),
            *(b.get("type") for b in view.bindings),
        ]
        self._use(
            "references_type",
            source,
            view,
            self._types(view, shapes, view.input.scope.span.start_line),
        )

    def _membership(self, view: ScopeView) -> dict[str, Any]:
        """The class a method belongs to; a base that is not visible may call or override it."""
        owner = self.symbols.get(view.input.scope.owner_symbol_id or UUID(int=0))
        key = self.class_of.get(owner.parent_id) if owner and owner.parent_id else None
        if key is None:
            return {}
        return {"class": key, **({} if self.chain(key)[1] else {"bases_incomplete": True})}

    def _unresolved_references(self, view: ScopeView) -> dict[str, Any]:
        """Names of repository declarations a scope reads without the read being resolved."""
        names: set[str] = set()
        for ref in view.input.scope.summary.get("value_refs") or []:
            shape = ref["shape"]
            path = shape.get("path") or [shape.get("id")]
            if ref.get("receiver") or path[-1] not in self.known:
                continue
            found = self.callee(view, shape, ref["node"])
            if not found or any(t.kind in {"unknown", "prop"} for t in found):
                names.add(str(path[-1]))
        values: dict[str, Any] = {}
        if names:
            values["unresolved_references"] = sorted(names)[:UNRESOLVED_NAMES]
        if len(names) > UNRESOLVED_NAMES or view.input.scope.summary.get("value_refs_dropped"):
            values["unresolved_references_truncated"] = True
        return values

    def render(
        self,
        source: str,
        element: str,
        found: list[TsTarget],
        evidence: str,
        discriminator: str,
        **attributes: Any,
    ) -> None:
        """``renders`` from the scope that creates an element to its component. React calls the
        component later, if the element is mounted; a class component runs its ``render``."""
        for t in found[:FANOUT]:
            targets: list[str] = []
            if t.kind == "scope" and t.locator and t.scope:
                targets = [scope_key(t.locator, t.scope)]
            elif t.kind == "class":
                order = self.chain(str(t.get("class")))[0]
                method = self._method_in(order, "render")
                targets = [str(t.get("class"))]
                if method is not None:
                    targets.append(scope_key(method.locator or "", method.scope or ""))
            elif t.kind in {"external", "global"}:
                continue
            for target in targets:
                self.em.edge(
                    "renders",
                    source,
                    target,
                    t.tier if t.tier != "observed" else "derived",
                    RULES["react"],
                    (*t.conditions, "ELEMENT_MUST_BE_MOUNTED"),
                    {"element": element, **attributes},
                    [evidence],
                    discriminator,
                )
            if not targets:
                code = t.name if t.kind == "unknown" and t.name else f"COMPONENT_{t.kind.upper()}"
                self.em.edge(
                    "unresolved",
                    source,
                    None,
                    "unknown",
                    RULES["react"],
                    ("COMPONENT_UNRESOLVED", code, *t.conditions),
                    {"element": element, **attributes},
                    [evidence],
                    discriminator,
                )

    def reruns(self) -> None:
        """``setS(v)`` → ``may_rerun_effect`` for effects of the same component whose deps list
        ``s`` (or that have no deps array). Never "runs": the update may bail out or batch."""
        for key, component, state, ev in self.setters:
            for effect, deps, effect_ev in self.effects.get(component, []):
                if deps is not None and state not in deps and "?" not in deps:
                    continue
                self.em.edge(
                    "may_rerun_effect",
                    key,
                    effect,
                    "inferred",
                    RULES["react"],
                    (
                        "DEPENDENCY_CHANGE_NOT_DETERMINED",
                        "RENDER_MAY_BAIL_OUT",
                        *(("EFFECT_HAS_NO_DEPENDENCY_ARRAY",) if deps is None else ()),
                        *(("DEPENDENCIES_NOT_LITERAL",) if deps and "?" in deps else ()),
                    ),
                    {"state": state, "deps": deps},
                    [ev, effect_ev],
                )

    def jsx(self, view: ScopeView) -> None:
        sc, em = view.input, self.em
        owner = scope_key(sc.locator, sc.scope.key)
        for binding in sc.scope.jsx:
            ev = em.jsx_ev(sc, binding)
            key = jsx_key(sc.locator, sc.scope.key, binding.ordinal)
            value = binding.value
            if value.get("k") == "element":
                found = self.callee(view, _element(binding.element), binding.cfg_node)
                self.render(
                    owner, binding.element, found, ev, key, jsx=key, cfg_node=binding.cfg_node
                )
                continue
            if (
                binding.intrinsic
                and binding.attribute.startswith("on")
                and binding.attribute[2:3].isupper()
            ):
                scheduler = em.node(
                    f"scheduler:dom_event:{binding.attribute}",
                    "scheduler",
                    f"DOM {binding.attribute}",
                    None,
                    {"event": binding.attribute},
                )
                handlers: list[tuple[TsTarget, tuple[str, ...]]] = []
                if value.get("k") == "call":
                    for t in self.callee(view, value.get("callee") or {}, binding.cfg_node):
                        if t.kind == "special" and t.name == "handle_submit":
                            args = value.get("args") or []
                            for index, arg in enumerate(args[:2]):
                                for h in self.value(view, arg, binding.cfg_node, 1):
                                    handlers.append(
                                        (
                                            h,
                                            (
                                                "HANDLER_IS_CALL_RESULT",
                                                "VALIDATION_MAY_BLOCK",
                                                "ON_VALID" if index == 0 else "ON_INVALID",
                                            ),
                                        )
                                    )
                        else:
                            em.edge(
                                "unresolved",
                                owner,
                                None,
                                "unknown",
                                RULES["react"],
                                ("HANDLER_IS_CALL_RESULT",),
                                {"jsx": key},
                                [ev],
                                key,
                            )
                else:
                    handlers = [(h, ()) for h in self.value(view, value, binding.cfg_node, 1)]
                for h, conditions in handlers:
                    if h.kind == "scope" and h.locator and h.scope:
                        target = scope_key(h.locator, h.scope)
                        rule = RULES["callbacks"] if conditions else RULES["react"]
                        em.edge(
                            "registers",
                            owner,
                            target,
                            "inferred" if conditions else h.tier,
                            rule,
                            (*h.conditions, *conditions),
                            {
                                "scheduler": f"dom_event:{binding.attribute}",
                                "element": binding.element,
                                "jsx": key,
                                "cfg_node": binding.cfg_node,
                            },
                            [ev],
                            key,
                        )
                        em.edge(
                            "scheduled_by",
                            scheduler,
                            target,
                            "derived",
                            RULES["react"],
                            ("ELEMENT_MUST_BE_MOUNTED",),
                            {"jsx": key},
                            [ev],
                            key,
                        )
                        em.entry(
                            "dom_event",
                            key,
                            f"<{binding.element} {binding.attribute}>",
                            target,
                            sc.locator,
                            [ev],
                            {"event": binding.attribute, "element": binding.element},
                            "inferred" if conditions else h.tier,
                            ("ELEMENT_MUST_BE_MOUNTED", *conditions),
                        )
                    elif h.kind == "prop":
                        em.edge(
                            "unresolved",
                            owner,
                            None,
                            "unknown",
                            RULES["react"],
                            ("HANDLER_FROM_PROPS",),
                            {"jsx": key, "prop": h.name},
                            [ev],
                            key,
                        )
                    elif h.kind == "unknown":
                        em.edge(
                            "unresolved",
                            owner,
                            None,
                            "unknown",
                            RULES["react"],
                            (h.name or "DYNAMIC_HANDLER",),
                            {"jsx": key},
                            [ev],
                            key,
                        )
            elif not binding.intrinsic and binding.attribute != "...":
                components = [
                    c
                    for c in self.callee(view, _element(binding.element), binding.cfg_node)
                    if c.kind == "scope"
                ]
                for c in components:
                    for h in self.value(view, value, binding.cfg_node, 1):
                        if h.kind == "scope" and h.locator and h.scope:
                            child = scope_key(c.locator or "", c.scope or "")
                            self.prop_bindings.setdefault(
                                (c.locator or "", c.scope or "", binding.attribute), []
                            ).append((scope_key(h.locator, h.scope), ev))
                            em.edge(
                                "binds_prop_callback",
                                child,
                                scope_key(h.locator, h.scope),
                                "inferred",
                                RULES["react"],
                                ("PROP_CALLBACK_BINDING", *h.conditions),
                                {"prop": binding.attribute, "jsx": key},
                                [ev],
                                key,
                            )

    def callsite(self, view: ScopeView, callsite: FlowCallsite, endpoints: list[Any]) -> None:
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
                "language": sc.language,
            },
            [ev],
        )
        em.edge(
            "contains_callsite",
            scope_key(sc.locator, sc.scope.key),
            key,
            "observed",
            RULES["ts_resolution"],
            (),
            {"ordinal": callsite.ordinal},
            [ev],
        )
        targets = self.callee(view, callsite.callee, callsite.cfg_node)
        rule = RULES["ts_resolution"]
        tail = (
            (callsite.callee.get("path") or [None])[-1]
            if callsite.callee.get("k") == "attr"
            else None
        )
        if tail in {"then", "catch", "finally"}:
            # Promise reactions run as microtasks after settlement; the receiver's promise type
            # is not verified (``THENABLE_ASSUMED``).
            positions = (0, 1) if tail == "then" else (0,)
            self.schedule(view, callsite, key, ev, "microtask", positions, ("THENABLE_ASSUMED",))
        for t in targets[: FANOUT + 1]:
            if t.kind == "scope" and t.locator and t.scope:
                target = scope_key(t.locator, t.scope)
                callee = self.views.get((t.locator, t.scope))
                em.edge("resolves_to", key, target, t.tier, rule, t.conditions, {}, [ev])
                em.edge(
                    _invocation(
                        callee.input.scope.callable_kind if callee else "sync_function",
                        callsite.awaited,
                    ),
                    key,
                    target,
                    t.tier,
                    RULES["js_async"],
                    t.conditions,
                    {"awaited": callsite.awaited},
                    [ev],
                )
                if t.receiver is not None and not t.exact and not t.after and callee is not None:
                    self.dispatch(key, ev, t.receiver, str(tail), (t.locator, t.scope))
            elif t.kind == "class":
                self.construct(callsite, key, ev, t)
            elif t.kind == "instance" and callsite.callee.get("new"):
                em.edge(
                    "constructs",
                    key,
                    None,
                    "unknown",
                    RULES["ts_construction"],
                    ("CONSTRUCTOR_NOT_MODELLED",),
                    {"class": t.name},
                    [ev],
                )
            elif t.kind == "external":
                self.external(view, callsite, key, ev, t)
            elif t.kind == "special":
                self.special(view, callsite, key, ev, t, endpoints)
            elif t.kind == "prop":
                found = self.prop_bindings.get((t.locator or "", t.scope or "", t.name or ""), [])
                if not found:
                    em.edge(
                        "unresolved",
                        key,
                        None,
                        "unknown",
                        rule,
                        ("PROP_CALLBACK_UNBOUND",),
                        {"prop": t.name},
                        [ev],
                    )
                for handler, handler_ev in found[:FANOUT]:
                    em.edge(
                        "invokes_callback",
                        key,
                        handler,
                        "inferred",
                        RULES["react"],
                        ("PROP_CALLBACK_BINDING",),
                        {"prop": t.name},
                        [ev, handler_ev],
                    )
            elif t.kind == "global":
                em.edge(
                    "unresolved", key, None, "unknown", rule, ("GLOBAL",), {"global": t.name}, [ev]
                )
                scheduler = _SCHEDULING_GLOBALS.get(t.name or "")
                if scheduler is not None:
                    self.schedule(view, callsite, key, ev, scheduler, (0,), ())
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
                if t.name == "ATTRIBUTE_ONLY_IN_SUBCLASSES" and t.receiver is not None:
                    self.dispatch(key, ev, t.receiver, t.scope or "", None)

    def dispatch(
        self, key: str, ev: str, receiver: str, name: str, found: tuple[str, str] | None
    ) -> None:
        """``dispatch_candidate`` edges for the overrides a subclass instance would select."""
        candidates: set[tuple[str, str]] = set()
        for sub in self.subclasses(receiver):
            chosen = self._method_in(self.chain(sub)[0], name)
            if chosen is not None and (chosen.locator or "", chosen.scope or "") != found:
                candidates.add((chosen.locator or "", chosen.scope or ""))
        if len(candidates) > FANOUT:
            self.em.edge(
                "unresolved",
                key,
                None,
                "unknown",
                RULES["ts_resolution"],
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
                RULES["ts_resolution"],
                ("VIRTUAL_DISPATCH_CANDIDATES",),
                {},
                [ev],
            )

    def external(
        self, view: ScopeView, callsite: FlowCallsite, key: str, ev: str, t: TsTarget
    ) -> None:
        em, qual = self.em, t.name or ""
        package = _package(qual)
        hook = qual.rsplit(".", 1)[-1]
        args = [a for a in callsite.arguments if a.get("pos") is not None]
        component = scope_key(view.input.locator, view.input.scope.key)
        if package == "react" and hook in {"useEffect", "useLayoutEffect"} and args:
            scheduler = "react_commit:layout" if hook == "useLayoutEffect" else "react_commit"
            node = em.node(f"scheduler:{scheduler}", "scheduler", scheduler, None, {})
            deps = args[1]["shape"] if len(args) > 1 else None
            for h in self.value(view, args[0]["shape"], callsite.cfg_node, 1):
                if h.kind == "scope" and h.locator and h.scope:
                    target = scope_key(h.locator, h.scope)
                    em.edge(
                        "registers",
                        key,
                        target,
                        h.tier,
                        RULES["react"],
                        (
                            "EFFECT_TIMING_RELATIVE_TO_PAINT_NOT_DETERMINED",
                            "STRICT_MODE_DEV_DOUBLE_INVOKE_POSSIBLE",
                        ),
                        {"scheduler": scheduler, "deps": _deps(deps)},
                        [ev],
                    )
                    em.edge(
                        "scheduled_by",
                        node,
                        target,
                        "derived",
                        RULES["react"],
                        ("RUNS_AFTER_COMMIT_WHEN_DEPS_CHANGE",),
                        {"component": component},
                        [ev],
                    )
                    self.effects.setdefault(component, []).append((target, _deps(deps), ev))
                    em.entry(
                        "effect",
                        key,
                        hook,
                        target,
                        view.input.locator,
                        [ev],
                        {"scheduler": scheduler, "deps": _deps(deps)},
                        "inferred",
                        ("EFFECT_TIMING_RELATIVE_TO_PAINT_NOT_DETERMINED",),
                    )
                    self.cleanup(h, target, scheduler, ev)
            return
        if package == "react" and hook in {"createElement", "cloneElement"} and args:
            shape = args[0]["shape"]
            if hook == "createElement" and shape.get("k") != "lit":
                found = self.callee(view, shape, callsite.cfg_node)
                name = ".".join(shape.get("path") or [str(shape.get("id") or "…")])
                self.render(
                    component, name, found, ev, key, callsite=key, cfg_node=callsite.cfg_node
                )
        if package == "react" and hook == "useMemo" and args:
            for h in self.value(view, args[0]["shape"], callsite.cfg_node, 1):
                if h.kind == "scope" and h.locator and h.scope:
                    em.edge(
                        "invokes",
                        key,
                        scope_key(h.locator, h.scope),
                        "inferred",
                        RULES["react"],
                        ("RECOMPUTE_WHEN_DEPS_CHANGE_OR_CACHE_DISCARDED",),
                        {"phase": "render"},
                        [ev],
                    )
            return
        if package == "@tanstack/react-query" and hook in {"useQuery", "useSuspenseQuery"} and args:
            options = args[0]["shape"]
            values = _object(options)
            enabled = values.get("enabled")
            if enabled and enabled.get("t") == "bool" and enabled.get("v") is False:
                em.edge(
                    "unresolved",
                    key,
                    None,
                    "unknown",
                    RULES["tanstack"],
                    ("ENABLED_FALSE",),
                    {},
                    [ev],
                )
                return
            node = em.node("scheduler:tanstack_query", "scheduler", "TanStack query", None, {})
            for h in self.value(view, values.get("queryFn") or {}, callsite.cfg_node, 1):
                if h.kind == "scope" and h.locator and h.scope:
                    target = scope_key(h.locator, h.scope)
                    conditions = ("QUERY_MAY_BE_CACHED", "ORDER_NOT_DETERMINED") + (
                        ("ENABLED_CONDITION",) if enabled else ()
                    )
                    em.edge(
                        "registers",
                        key,
                        target,
                        "inferred",
                        RULES["tanstack"],
                        conditions,
                        {"scheduler": "tanstack_query"},
                        [ev],
                    )
                    em.edge(
                        "scheduled_by",
                        node,
                        target,
                        "inferred",
                        RULES["tanstack"],
                        conditions,
                        {},
                        [ev],
                    )
            return
        if qual.split(".")[0] in {"localStorage", "sessionStorage"}:
            node = em.node(
                f"effect:{key}", "storage_effect", hook, view.input.locator, {"api": qual}
            )
            em.edge("crosses_boundary", key, node, "observed", RULES["react"], (), {}, [ev])
            return
        boundary = em.node(
            f"external:{package}", "integration_boundary", package, None, {"package": package}
        )
        em.edge(
            "unresolved",
            key,
            None,
            "unknown",
            RULES["ts_resolution"],
            (f"EXTERNAL_PACKAGE:{package}",),
            {"qualified": qual},
            [ev],
        )
        em.edge(
            "crosses_boundary",
            key,
            boundary,
            "derived",
            RULES["ts_resolution"],
            t.conditions,
            {"qualified": qual},
            [ev],
        )

    def special(
        self,
        view: ScopeView,
        callsite: FlowCallsite,
        key: str,
        ev: str,
        t: TsTarget,
        endpoints: list[Any],
    ) -> None:
        em = self.em
        component = scope_key(view.input.locator, view.input.scope.key)
        if t.name == "state_setter":
            found = self._state_name(view, callsite.callee, callsite.cfg_node)
            if found is not None:
                self.setters.append((key, found[0], found[1], ev))
            node = em.node(f"effect:{key}", "state_update", "setState", view.input.locator, {})
            em.edge(
                "schedules_render",
                key,
                node,
                "inferred",
                RULES["react"],
                ("RENDER_MAY_BAIL_OUT", "UPDATES_MAY_BE_BATCHED", "COMPONENT_MAY_BE_UNMOUNTED"),
                {
                    "component": found[0] if found else component,
                    "state": found[1] if found else None,
                },
                [ev],
            )
        elif t.name == "navigate":
            target = (
                next((a.get("shape") for a in callsite.arguments if a.get("pos") == 0), None) or {}
            )
            path = target.get("path") if target.get("k") == "lit" else _template_path(target)
            node = em.node(
                f"effect:{key}",
                "navigation",
                path or "navigate()",
                view.input.locator,
                {"path": path},
            )
            em.edge(
                "navigates",
                key,
                node,
                "inferred" if path is None else "derived",
                RULES["react"],
                () if path else ("NAVIGATION_TARGET_UNKNOWN",),
                {},
                [ev],
            )
        elif t.name == "mutation_call":
            self.mutation(view, callsite, key, ev, t)
        elif t.name == "invalidate":
            node = em.node("scheduler:tanstack_query", "scheduler", "TanStack query", None, {})
            em.edge(
                "may_refetch",
                key,
                node,
                "inferred",
                RULES["tanstack"],
                ("QUERY_KEY_MATCH_NOT_DETERMINED", "QUERY_MAY_BE_CACHED"),
                {"method": t.get("method")},
                [ev],
            )
        elif t.name == "descriptor":
            self.descriptor(view, callsite, key, ev, t, endpoints)
        elif t.name == "handle_submit":
            args = [a for a in callsite.arguments if a.get("pos") is not None]
            for index, arg in enumerate(args[:2]):
                for h in self.value(view, arg["shape"], callsite.cfg_node, 1):
                    if h.kind == "scope" and h.locator and h.scope:
                        em.edge(
                            "registers",
                            key,
                            scope_key(h.locator, h.scope),
                            "inferred",
                            RULES["callbacks"],
                            ("VALIDATION_MAY_BLOCK", "ON_VALID" if index == 0 else "ON_INVALID"),
                            {
                                "scheduler": "library_callback",
                                "contract": "react-hook-form.handleSubmit",
                            },
                            [ev],
                        )
        else:
            em.edge(
                "unresolved",
                key,
                None,
                "unknown",
                RULES["ts_resolution"],
                ("SPECIAL_VALUE_" + str(t.name).upper(),),
                {},
                [ev],
            )

    def schedule(
        self,
        view: ScopeView,
        callsite: FlowCallsite,
        key: str,
        ev: str,
        scheduler: str,
        positions: tuple[int, ...],
        conditions: tuple[str, ...],
    ) -> None:
        """A callback handed to a scheduler: ``registers`` (nothing runs now) and
        ``scheduled_by`` (it runs later, in no order relative to other lanes)."""
        node = self.em.node(f"scheduler:{scheduler}", "scheduler", scheduler, None, {})
        for argument in callsite.arguments:
            if argument.get("pos") not in positions:
                continue
            for h in self.value(view, argument.get("shape") or {}, callsite.cfg_node, 1):
                if h.kind == "unknown" or h.kind == "prop":
                    self.em.edge(
                        "unresolved",
                        key,
                        None,
                        "unknown",
                        RULES["js_async"],
                        ("SCHEDULED_TARGET_UNRESOLVED", h.name or "PROP", *h.conditions),
                        {"scheduler": scheduler, "argument": argument.get("pos")},
                        [ev],
                    )
                if h.kind != "scope" or not h.locator or not h.scope:
                    continue
                target = scope_key(h.locator, h.scope)
                self.em.edge(
                    "registers",
                    key,
                    target,
                    h.tier if not conditions else "inferred",
                    RULES["js_async"],
                    (*h.conditions, *conditions, "ORDER_NOT_DETERMINED"),
                    {"scheduler": scheduler, "argument": argument.get("pos")},
                    [ev],
                )
                self.em.edge(
                    "scheduled_by",
                    node,
                    target,
                    "inferred",
                    RULES["js_async"],
                    ("ORDER_NOT_DETERMINED",),
                    {},
                    [ev],
                )

    def _identity(self, owner: Any) -> str | None:
        symbol = self.symbols.get(owner) if owner is not None else None
        return str(symbol.stable_identity_id) if symbol and symbol.stable_identity_id else None

    # ----------------------------------------------------------------- React state and effects

    def cleanup(self, effect: TsTarget, target: str, scheduler: str, ev: str) -> None:
        """A function returned by an effect is its cleanup: before a re-run and on unmount."""
        view = self.views.get((effect.locator or "", effect.scope or ""))
        if view is None:
            return
        for shape in view.input.scope.summary.get("returns") or []:
            for h in self.value(view, shape, None, 1):
                if h.kind == "scope" and h.locator and h.scope:
                    self.em.edge(
                        "registers",
                        target,
                        scope_key(h.locator, h.scope),
                        h.tier,
                        RULES["react"],
                        ("CLEANUP_BEFORE_RERUN_OR_UNMOUNT",),
                        {"scheduler": f"{scheduler}:cleanup"},
                        [ev],
                    )

    def _state_name(
        self, view: ScopeView, callee: dict[str, Any], node: int | None
    ) -> tuple[str, str] | None:
        """(component scope key, state name) for a ``useState`` setter called as ``callee``."""
        if callee.get("k") != "name":
            return None
        name = callee["id"]
        cursor: ScopeView | None = view
        while cursor is not None and name not in cursor.by_name:
            cursor = self.parent(cursor)
        if cursor is None:
            return None
        for binding in cursor.by_name[name]:
            value = binding.get("value") or {}
            if value.get("k") != "unpack" or value.get("index") != 1:
                continue
            for sibling in cursor.bindings:
                other = sibling.get("value") or {}
                if (
                    other.get("k") == "unpack"
                    and other.get("index") == 0
                    and other.get("from") == value.get("from")
                    and sibling["node"] == binding["node"]
                ):
                    return (
                        scope_key(cursor.input.locator, cursor.input.scope.key),
                        sibling["name"],
                    )
        return None

    # ----------------------------------------------------------------- construction

    def construct(self, callsite: FlowCallsite, key: str, ev: str, cls: TsTarget) -> None:
        """``new C(...)`` (``ts-construction.v2``): field initialisers, then the constructor; a
        class without one runs its base's (implicit ``super(...args)``). A constructor that
        returns a value may replace the instance (``CONSTRUCTOR_RETURN_OVERRIDE``)."""
        em, rule = self.em, RULES["ts_construction"]
        own = str(cls.get("class"))
        info = self.classes[own]
        conditions = list(cls.conditions)
        instance = [
            f["value"] for f in info.fields.values() if f.get("value") and not f.get("static")
        ]
        if info.initialisers > len(instance) or not all(map(_lowered, instance)):
            conditions.append("FIELD_INITIALISERS_NOT_LOWERED")
        order, complete = self.chain(own)
        constructor = self._method_in(order, "constructor")
        if constructor is not None:
            view = self.views.get((constructor.locator or "", constructor.scope or ""))
            if view is not None and view.input.scope.summary.get("returns"):
                conditions.append("CONSTRUCTOR_RETURN_OVERRIDE")
        elif not complete:
            conditions.append("BASE_CLASS_UNRESOLVED")
        em.edge(
            "constructs",
            key,
            own,
            "unknown" if "CONSTRUCTOR_RETURN_OVERRIDE" in conditions else cls.tier,
            rule,
            tuple(sorted(set(conditions))),
            {"class": cls.name},
            [ev],
        )
        if constructor is None:
            return
        inherited = "constructor" not in info.methods
        em.edge(
            "invokes",
            key,
            scope_key(constructor.locator or "", constructor.scope or ""),
            cls.tier,
            rule,
            (*cls.conditions, *(("IMPLICIT_SUPER_CONSTRUCTOR",) if inherited else ())),
            {"phase": "inherited_constructor" if inherited else "constructor"},
            [ev],
        )

    def mutation(
        self, view: ScopeView, callsite: FlowCallsite, key: str, ev: str, t: TsTarget
    ) -> None:
        em, rule = self.em, RULES["tanstack"]
        data = dict(t.data)
        owner = self.views.get((data.get("locator") or "", data.get("scope") or ""))
        options = _object(_thaw(data.get("options")))
        method = data.get("method")
        if owner is None:
            em.edge("unresolved", key, None, "unknown", rule, ("MUTATION_OWNER_UNKNOWN",), {}, [ev])
            return
        node = em.node("scheduler:tanstack_mutation", "scheduler", "TanStack mutation", None, {})
        functions = self.value(owner, options.get("mutationFn") or {}, None, 1)
        for fn in functions:
            if fn.kind != "scope" or not fn.locator or not fn.scope:
                continue
            target = scope_key(fn.locator, fn.scope)
            em.edge(
                "invokes_callback",
                key,
                target,
                "inferred",
                rule,
                (),
                {
                    "scheduler": "tanstack_mutation",
                    "method": method,
                    "rejection_propagates": method == "mutateAsync",
                },
                [ev],
            )
            em.edge("scheduled_by", node, target, "inferred", rule, (), {}, [ev])
            for name, outcome in (
                ("onMutate", "before"),
                ("onSuccess", "fulfilled"),
                ("onError", "rejected"),
                ("onSettled", "settled"),
            ):
                for cb in self.value(owner, options.get(name) or {}, None, 1):
                    if cb.kind == "scope" and cb.locator and cb.scope:
                        em.edge(
                            "continues_with",
                            target,
                            scope_key(cb.locator, cb.scope),
                            "inferred",
                            rule,
                            (),
                            {"outcome": outcome, "level": "hook"},
                            [ev],
                            name,
                        )
            per_call = next((a.get("shape") for a in callsite.arguments if a.get("pos") == 1), None)
            for name, outcome in (
                ("onSuccess", "fulfilled"),
                ("onError", "rejected"),
                ("onSettled", "settled"),
            ):
                for cb in self.value(
                    view, _object(per_call or {}).get(name) or {}, callsite.cfg_node, 1
                ):
                    if cb.kind == "scope" and cb.locator and cb.scope:
                        em.edge(
                            "continues_with",
                            target,
                            scope_key(cb.locator, cb.scope),
                            "inferred",
                            rule,
                            ("MAY_NOT_RUN_IF_UNMOUNTED",),
                            {"outcome": outcome, "level": "call", "callsite": key},
                            [ev],
                            f"{key}:{name}",
                        )

    def descriptor(
        self,
        view: ScopeView,
        callsite: FlowCallsite,
        key: str,
        ev: str,
        t: TsTarget,
        endpoints: list[Any],
    ) -> None:
        em, rule = self.em, RULES["descriptors"]
        verb = str(t.get("verb") or "")
        first = next((a.get("shape") for a in callsite.arguments if a.get("pos") == 0), None) or {}
        path: str | None = None
        if verb in _VERBS_UPPER:
            path = first.get("path") if first.get("k") == "lit" else _template_path(first)
        elif verb in _VERBS_LOWER:
            path = _object(first).get("url", {}).get("path") if first.get("k") == "object" else None
            verb = verb.upper()
        else:
            return
        node = em.node(
            f"descriptor:{key}",
            "http_request",
            f"{verb} {path or '?'}",
            view.input.locator,
            {"method": verb, "path": path, "client": t.get("package"), "source": "descriptor"},
        )
        conditions = ("DESCRIPTOR_REQUEST_SITE", HTTP_CAVEAT, *t.conditions)
        em.edge("issues_request", key, node, "inferred", rule, conditions, {}, [ev])
        if path is None:
            em.edge("unresolved", node, None, "unknown", rule, ("OPAQUE_PATH",), {}, [ev])
            return
        base = t.get("base")
        if isinstance(base, str):  # a root-relative literal ``baseUrl`` prefixes the path
            path = base.rstrip("/") + "/" + path.lstrip("/")
        origin = "BASE_FROM_FACTORY_LITERAL" if isinstance(base, str) else "BASE_UNKNOWN"
        matches = [e for e in endpoints if _endpoint_matches(e, verb, path)]
        if not matches:
            em.edge(
                "unresolved", node, None, "unknown", rule, ("NO_CANDIDATE",), {"path": path}, [ev]
            )
        for e in matches[:FANOUT]:
            em.node(
                e.key,
                "api_endpoint",
                e.attributes.get("function") or e.key,
                e.locator,
                {"paths": e.attributes.get("paths"), "methods": e.attributes.get("methods")},
                [em.stage14_ev(e)],
            )
            extra = ("AMBIGUOUS_CANDIDATE",) if len(matches) > 1 else ()
            em.edge(
                "calls_endpoint",
                node,
                e.key,
                "inferred",
                rule,
                (*conditions, origin, *extra, *_method_conditions(e)),
                {"method": verb, "path": path},
                [ev, em.stage14_ev(e)],
            )


# ----------------------------------------------------------------------------- helpers


def _package(qualified: str) -> str:
    if qualified.startswith("@"):
        return "/".join(qualified.split("/")[:2]).split(".")[0] if "/" in qualified else qualified
    return qualified.split(".")[0].split("/")[0]


def _label(shape: dict[str, Any]) -> str:
    if shape.get("k") == "name":
        return f"{shape.get('id')}()"
    if shape.get("k") == "super":
        return "super()"
    if shape.get("k") == "attr":
        root = shape.get("root") or {}
        head = (
            root.get("id")
            if root.get("k") == "name"
            else ("this" if root.get("k") == "this" else "…")
        )
        return f"{head}.{'.'.join(shape.get('path') or [])}()"
    return "…()"


def _lowered(value: dict[str, Any]) -> bool:
    """A field initialiser whose whole effect is in the model: it reads values, creates a
    function, or makes one construction or call with such arguments."""
    if value.get("k") in {"new", "call"}:
        return all(_PLAIN >= {a.get("k")} for a in value.get("args") or [])
    return value.get("k") in _PLAIN


def _element(name: str) -> dict[str, Any]:
    """The shape of a JSX element name: ``Card`` or ``Menu.Item``."""
    root, *path = name.split(".")
    base = {"k": "this"} if root == "this" else {"k": "name", "id": root}
    return {"k": "attr", "root": base, "path": path} if path else base


def _type_names(shape: dict[str, Any]) -> list[dict[str, Any]]:
    """The names inside a type: ``Promise<Item | null>`` names ``Promise`` and ``Item``."""
    k = shape.get("k")
    if k in {"name", "attr"}:
        return [shape]
    parts: list[dict[str, Any]] = []
    if k == "union":
        parts = shape.get("items") or []
    elif k == "subscript":
        parts = [shape.get("value") or {}, *(shape.get("index") or [])]
    return [name for part in parts for name in _type_names(part)]


def _invocation(kind: str, awaited: bool) -> str:
    if kind == "js_async_function":
        return "awaits" if awaited else "invokes_until_first_await"
    if kind == "js_generator_function":
        return "creates_generator"
    if kind == "js_async_generator_function":
        return "creates_async_generator"
    return "invokes"


def _object(shape: dict[str, Any]) -> dict[str, dict[str, Any]]:
    if shape.get("k") != "object":
        return {}
    return {
        str(item.get("key")): item.get("shape") or {}
        for item in shape.get("keys") or []
        if not item.get("spread")
    }


_SCHEDULING_GLOBALS = {
    "setTimeout": "timer",
    "setInterval": "timer",
    "requestAnimationFrame": "animation_frame",
    "queueMicrotask": "microtask",
}


def _deps(shape: dict[str, Any] | None) -> list[str] | None:
    if shape is None:
        return None
    if shape.get("k") == "collection":
        return [i.get("id") for i in shape.get("items") or [] if i.get("k") == "name"]
    return ["?"]


def _template_path(shape: dict[str, Any]) -> str | None:
    if shape.get("k") != "template":
        return None
    text = ""
    for part in shape.get("parts") or []:
        if "s" in part:
            static = part["s"].get("path")
            if static is None and not text:
                return None
            text += static if static is not None else "{?}"
        else:
            text += "{param}"
    return text or None


def _segments(path: str) -> list[str]:
    return [s for s in path.split("?", 1)[0].strip("/").split("/") if s]


def _endpoint_matches(endpoint: Any, method: str, path: str) -> bool:
    """Segment-aligned match of a descriptor path against an endpoint's full paths. A
    placeholder matches exactly one segment; typed converters accept only their characters."""
    methods = {str(m).upper() for m in endpoint.attributes.get("methods") or []}
    if methods and method not in methods:
        return False
    wanted = _segments(path)
    for item in endpoint.attributes.get("paths") or []:
        full = item.get("path") if isinstance(item, dict) else None
        if not full:
            continue
        pattern = _segments(full)
        if len(pattern) != len(wanted) and not (
            pattern and pattern[-1].startswith("{") and ":path}" in pattern[-1]
        ):
            continue
        if all(_segment(p, w) for p, w in zip(pattern, wanted, strict=False)):
            return True
    return False


def _method_conditions(endpoint: Any) -> tuple[str, ...]:
    return () if endpoint.attributes.get("methods") else ("ENDPOINT_METHOD_UNKNOWN",)


def _segment(pattern: str, value: str) -> bool:
    if value == "{param}" or value == "{?}":
        return pattern.startswith("{")
    if pattern.startswith("{") and pattern.endswith("}"):
        converter = pattern[1:-1].split(":", 1)[1] if ":" in pattern else "str"
        if converter == "int":
            return value.isdigit()
        return True
    return pattern == value


def _freeze(value: Any) -> Any:

    return json.dumps(value, sort_keys=True)


def _thaw(value: Any) -> dict[str, Any]:

    return json.loads(value) if isinstance(value, str) else {}
