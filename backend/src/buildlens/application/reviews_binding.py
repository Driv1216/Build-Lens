"""What a name means on one side of a review (``review-impact.v2``).

Imports go through the shared resolver (``application/module_resolution.py``); this module adds the
names inside the files the review has read. Each answer is one of:

``declared``  one declaration the review has read (``declaration``)
``value``     bound in the repository to something that is not a declaration
``module``    a repository module
``external``  positive evidence that it lives outside the repository
``builtin``   a language built-in
``local``     a parameter or local variable: its value is not known statically
``missing``   nothing binds it. Only reported when every place that could is fully known
``unknown``   anything else, with a ``reason``

``missing`` is the only answer that can support a demonstrated finding, so everything uncertain
(files that were not read, ``import *`` from an unknown module, a module ``__getattr__``, CommonJS,
an unresolved base class) gives ``unknown`` instead.
"""

from __future__ import annotations

import builtins
from collections import defaultdict
from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import Literal

from buildlens.application.module_resolution import (
    ExportEntry,
    ExportResolver,
    ImportBinding,
    ImportResolution,
    ModuleResolver,
    ModuleSurface,
)
from buildlens.domain.reviews import Declaration, FileFacts, ImportFact

BindingStatus = Literal[
    "declared", "value", "module", "external", "builtin", "local", "missing", "unknown"
]
RECEIVERS = frozenset({"self", "cls", "this"})
_BUILTINS = frozenset(dir(builtins))
_PLAIN_BASES = frozenset({"object", "ABC", "Generic", "Protocol"})
_MAX_BASES = 16
_READ = frozenset({"parsed", "partial"})


@dataclass(frozen=True, slots=True)
class Binding:
    status: BindingStatus
    reason: str = ""
    declaration: Declaration | None = None
    locator: str | None = None
    """File that defines (or should define) the name."""
    name: str | None = None
    exact: bool = True
    """False when the answer rests on an assumption, such as which directory is an import root."""
    member: bool = False
    """Reached through a class or ``self``: a subclass or instance may provide something else."""

    @property
    def bound(self) -> bool:
        return self.status in {"declared", "value", "module"}


def _unknown(reason: str, locator: str | None = None, name: str | None = None) -> Binding:
    return Binding("unknown", reason, locator=locator, name=name, exact=False)


def _surface(facts: FileFacts) -> ModuleSurface:
    module = facts.module_facts
    declared = {item.name for item in facts.declarations if item.parent is None}
    if module is not None:
        declared |= set(module.bound)
    bindings: dict[str, list[ImportBinding]] = defaultdict(list)
    stars: list[tuple[str | None, int]] = []
    for item in facts.imports:
        if item.within is not None:
            continue
        if item.star:
            stars.append((item.module or None, item.level))
        for bound in item.bindings():
            local = bound.local
            if bound.name is None and facts.language == "python" and "." in local:
                # ``import a.b`` binds ``a``; ``a.b`` is reached through it.
                local = local.split(".")[0]
                bindings[local].append(ImportBinding(local, None))
                continue
            bindings[local].append(ImportBinding(item.module or None, bound.name, item.level))
    if module is not None:
        exports = [
            ExportEntry(item.kind, item.name, item.local, item.source) for item in module.exports
        ]
    else:
        exports = [
            ExportEntry("named", item.name, item.name)
            for item in facts.declarations
            if item.parent is None and item.exported
        ]
    return ModuleSurface(
        python=facts.language == "python",
        declarations=frozenset(declared),
        bindings={name: tuple(dict.fromkeys(items)) for name, items in bindings.items()},
        exports=tuple(exports),
        stars=tuple(stars),
    )


class Binder:
    """Binds names for one side. ``resolver`` should know the side's whole tree; with only the
    analysed files, a module that was not read looks unresolved, never missing."""

    def __init__(
        self,
        files: Mapping[str, FileFacts],
        resolver: ModuleResolver | None = None,
        *,
        complete: bool = False,
    ) -> None:
        self.files = files
        self.resolver = resolver or ModuleResolver(files)
        self.complete = complete
        """The resolver was given every file of the side, so a file it lacks does not exist."""
        self.wanted: dict[str, set[str]] = defaultdict(set)
        """Files that were not read -> names that were asked of them."""
        surfaces = {path: _surface(facts) for path, facts in files.items() if facts.status in _READ}
        self._closed = {
            path
            for path, facts in files.items()
            if facts.status == "parsed"
            and facts.module_facts is not None
            and not facts.module_facts.opaque
        }
        self._surfaces = surfaces
        self._exports = ExportResolver(self.resolver, surfaces)
        self._proven = ExportResolver(
            self.resolver, {path: item for path, item in surfaces.items() if path in self._closed}
        )
        self._top: dict[tuple[str, str], list[Declaration]] = defaultdict(list)
        self._members: dict[tuple[str, str], list[Declaration]] = defaultdict(list)
        for path, facts in files.items():
            for item in facts.declarations:
                if item.parent is None:
                    self._top[(path, item.name)].append(item)
                else:
                    self._members[(path, item.qualified_name)].append(item)

    # -------------------------------------------------------------- declarations

    def top(self, path: str, name: str) -> Declaration | None:
        found = self._top.get((path, name), [])
        return found[0] if len(found) == 1 else None

    def _here(self, path: str, name: str) -> Binding:
        found = self._top.get((path, name), [])
        if len(found) > 1:
            return _unknown("SEVERAL_DEFINITIONS", path, name)
        if found:
            return Binding("declared", declaration=found[0], locator=path, name=name)
        return Binding("value", locator=path, name=name)

    # -------------------------------------------------------------- modules

    def target(self, path: str, fact: ImportFact, name: str | None) -> ImportResolution:
        if self.files[path].language == "python":
            return self.resolver.python(
                path, module=fact.module or None, name=name, level=fact.level
            )
        return self.resolver.typescript(path, fact.module)

    def _symbol(self, locator: str, name: str) -> Binding:
        found = self._exports.symbol(locator, name)
        if found.status == "resolved" and found.locator is not None:
            if found.name is None:
                return Binding("module", locator=found.locator, exact=found.tier == "derived")
            return replace(self._here(found.locator, found.name), exact=found.tier == "derived")
        if found.status == "external":
            return Binding("external", found.reason)
        if found.reason == "MODULE_NOT_ANALYSED" and found.hops:
            self.wanted[found.hops[-1]].add(name)
        if (
            found.reason == "NAME_NOT_FOUND"
            and self._proven.symbol(locator, name).reason == "NAME_NOT_FOUND"
        ):
            return Binding("missing", "NAME_NOT_FOUND", locator=locator, name=name)
        return _unknown(found.reason, locator, name)

    def _reach(self, locator: str, parts: list[str]) -> Binding:
        """Follow ``parts`` from a module through submodules and names to a class member."""
        current = Binding("module", locator=locator)
        exact = True
        for index, part in enumerate(parts):
            if current.status == "module" and current.locator is not None:
                current = self._symbol(current.locator, part)
            elif current.declaration is not None and current.declaration.kind == "class":
                if index + 1 < len(parts):
                    return _unknown("ATTRIBUTE_OF_VALUE")
                current = self.member(current.declaration, part)
            else:
                return current if not current.bound else _unknown("ATTRIBUTE_OF_VALUE")
            exact = exact and current.exact
        return replace(current, exact=exact) if current.exact != exact else current

    def exported(self, locator: str, name: str, rest: list[str]) -> Binding:
        """What an importer of ``name`` from this module gets."""
        return self._reach(locator, [name, *rest])

    def imported_from(
        self, path: str, language: str, fact: ImportFact, name: str | None
    ) -> Binding:
        """``imported`` for an importer that this side does not have."""
        if language == "python":
            target = self.resolver.python(
                path, module=fact.module or None, name=name, level=fact.level
            )
        else:
            target = self.resolver.typescript(path, fact.module)
        return self._value(target, fact, name, [])

    def imported(self, path: str, fact: ImportFact, name: str | None, rest: list[str]) -> Binding:
        """The value of an imported name, or of an attribute reached from it."""
        return self._value(self.target(path, fact, name), fact, name, rest)

    def _value(
        self, target: ImportResolution, fact: ImportFact, name: str | None, rest: list[str]
    ) -> Binding:
        if target.status == "external":
            return Binding("external", target.reason)
        if target.status != "resolved" or target.locator is None:
            if target.status == "unresolved" and not target.candidates and self.complete:
                return Binding("missing", "MODULE_ABSENT", name=name or fact.module)
            return _unknown(target.reason, name=name)
        parts = rest if name is None or target.submodule else [name, *rest]
        found = self._reach(target.locator, parts)
        return replace(found, exact=False) if target.tier != "derived" else found

    # -------------------------------------------------------------- classes

    def member(self, owner: Declaration, name: str, depth: int = 0) -> Binding:
        found = self._members.get((owner.path, f"{owner.qualified_name}.{name}"), [])
        if len(found) == 1:
            return Binding(
                "declared", declaration=found[0], locator=owner.path, name=name, member=True
            )
        facts = owner.type_facts
        if found or (facts is not None and name in facts.assigned):
            return Binding("value", locator=owner.path, name=name, member=True)
        if facts is None or facts.opaque or depth >= _MAX_BASES or name.startswith("__"):
            return _unknown("CLASS_NOT_CLOSED", owner.path, name)
        for base in facts.bases:
            if base.rsplit(".", 1)[-1] in _PLAIN_BASES:
                continue
            parent = self.resolve(owner.path, base, None)
            if parent.declaration is None or parent.declaration.kind != "class":
                return _unknown("BASE_CLASS_UNKNOWN", owner.path, name)
            inherited = self.member(parent.declaration, name, depth + 1)
            if inherited.status != "missing":
                return inherited
        return Binding("missing", "MEMBER_NOT_FOUND", locator=owner.path, name=name, member=True)

    def inherited(self, path: str, within: str | None, name: str) -> Binding:
        """``super().name`` for a class with one base."""
        owner = self._owner(path, within)
        facts = owner.type_facts if owner is not None else None
        if facts is None or len(facts.bases) != 1:
            return Binding("local", "RECEIVER_TYPE_UNKNOWN", exact=False)
        parent = self.resolve(path, facts.bases[0], None).declaration
        if parent is None or parent.kind != "class":
            return Binding("local", "RECEIVER_TYPE_UNKNOWN", exact=False)
        return self.member(parent, name)

    def _owner(self, path: str, within: str | None) -> Declaration | None:
        """The class whose method encloses this place."""
        if not within or "." not in within:
            return None
        qualified = within.rsplit(".", 1)[0]
        table = self._members if "." in qualified else self._top
        found = table.get((path, qualified), [])
        return found[0] if len(found) == 1 and found[0].kind == "class" else None

    def constructor(self, owner: Declaration) -> Declaration | Literal["empty"] | None:
        """The function that receives a class's call arguments. ``empty`` is the inherited one that
        accepts none; ``None`` means it cannot be told."""
        if owner.kind != "class" or owner.decorators:
            return None
        if owner.language != "python":
            found = self.member(owner, "constructor").declaration
            return found if found is not None and found.role == "callable" else None
        for name in ("__new__", "__init__"):
            own = self._members.get((owner.path, f"{owner.qualified_name}.{name}"), [])
            if own:
                return own[0] if len(own) == 1 and name == "__init__" else None
        facts = owner.type_facts
        if facts is None or facts.opaque or facts.bases:
            return self._inherited_constructor(owner)
        return "empty"

    def _inherited_constructor(self, owner: Declaration, depth: int = 0) -> Declaration | None:
        facts = owner.type_facts
        if facts is None or facts.opaque or len(facts.bases) != 1 or depth >= _MAX_BASES:
            return None
        parent = self.resolve(owner.path, facts.bases[0], None).declaration
        if parent is None or parent.kind != "class" or parent.decorators:
            return None
        found = self._members.get((parent.path, f"{parent.qualified_name}.__init__"), [])
        return found[0] if len(found) == 1 else self._inherited_constructor(parent, depth + 1)

    # -------------------------------------------------------------- names

    def _imports_of(
        self, facts: FileFacts, chain: str, within: str | None
    ) -> list[tuple[ImportFact, str | None, list[str]]]:
        """Imports that bind the start of ``chain``, innermost scope first."""
        parts = chain.split(".")
        scopes: dict[bool, list[tuple[int, ImportFact, str | None, list[str]]]] = {
            True: [],
            False: [],
        }
        for item in facts.imports:
            nested = item.within is not None
            if nested and not f"{within}.".startswith(f"{item.within}."):
                continue
            for bound in item.bindings():
                local = bound.local.split(".")
                if parts[: len(local)] == local:
                    rest = parts[len(local) :]
                    scopes[nested].append((len(local), item, bound.name, rest))
                elif bound.name is None and len(local) > 1 and local[0] == parts[0]:
                    package = item.model_copy(update={"module": local[0]})
                    scopes[nested].append((1, package, None, parts[1:]))
        found = scopes[True] or scopes[False]
        longest = max((size for size, *_ in found), default=0)
        return [(item, name, rest) for size, item, name, rest in found if size == longest]

    def resolve(self, path: str, chain: str, within: str | None) -> Binding:
        """What ``chain`` (``name`` or ``name.attribute``) means where it is written."""
        facts = self.files.get(path)
        if facts is None or facts.status not in _READ:
            return _unknown("FILE_NOT_READ")
        root, *rest = chain.split(".")
        if root in RECEIVERS:
            return self._receiver(path, rest, within)
        imports = self._imports_of(facts, chain, within)
        here = root in self._surfaces[path].declarations
        if imports:
            if here:
                return _unknown("SEVERAL_DEFINITIONS")
            found = {self.imported(path, *item) for item in imports}
            if len(found) == 1:
                return next(iter(found))
            return _unknown("SEVERAL_IMPORTS")
        if here:
            return self._from(self._here(path, root), rest)
        if facts.language == "python":
            if self._surfaces[path].stars:
                star = self._symbol(path, root)
                if star.status != "missing":
                    return self._from(star, rest)
            if root in _BUILTINS or (root.startswith("__") and root.endswith("__")):
                return Binding("builtin")
        if path not in self._closed:
            return _unknown("MODULE_NOT_CLOSED", path, root)
        return Binding("missing", "NAME_NOT_FOUND", locator=path, name=root)

    def _from(self, start: Binding, rest: list[str]) -> Binding:
        if not rest or not start.bound:
            return start
        if start.status == "module" and start.locator is not None:
            return self._reach(start.locator, rest)
        if start.declaration is not None and start.declaration.kind == "class" and len(rest) == 1:
            return self.member(start.declaration, rest[0])
        return _unknown("ATTRIBUTE_OF_VALUE")

    def _receiver(self, path: str, rest: list[str], within: str | None) -> Binding:
        owner = self._owner(path, within) if len(rest) == 1 else None
        if owner is None:
            return Binding("local", "RECEIVER_TYPE_UNKNOWN", exact=False)
        return self.member(owner, rest[0])
