"""Which unchanged files a review has to read (part of ``review-impact.v2``).

A review reads a bounded number of files, so it must choose the ones that can show a break. The
choice is made from the change itself: every source file of the candidate is searched once for the
names whose contract changed, and the files that mention one become context. Nothing is parsed or
stored during the search.

A mention of a module-level name counts only when the file also mentions the module that defines
it, or one that re-exports it. A mention of a method counts when it is written as an attribute.
Files the review cannot parse (configuration, scripts, templates, other languages) are searched as
well; a mention there stays an open question that keeps impact coverage partial.
"""

from __future__ import annotations

import re
from collections import OrderedDict
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from threading import Lock

from buildlens.application.reviews_contracts import signature
from buildlens.application.reviews_impact import is_test
from buildlens.application.reviews_matcher import MatchResult
from buildlens.application.reviews_ports import SideTree
from buildlens.domain.external import ExternalError
from buildlens.domain.reviews import Declaration, FileFacts, ReviewLimits

_WORD = re.compile(r"\.?[A-Za-z_$][\w$]*")
_ALIAS = re.compile(r"\b([A-Za-z_$][\w$]*)\s+as\s+([A-Za-z_$][\w$]*)")
_STAR = re.compile(r"\b(?:import|export)\s*\*")
_INDEX = frozenset({"__init__", "index"})
_CACHE = 8192
_ROUNDS = 6
# Text files that can name a declaration although no review parser reads them.
_OPAQUE_SUFFIXES = (
    ".c .cc .clj .cpp .cs .dart .erl .ex .exs .groovy .h .hpp .hs .jl .kts .lua .pl .ps1 .r "
    ".cfg .conf .css .go .graphql .html .ini .ipynb .java .jinja .jinja2 .json .kt .php "
    ".proto .rb .rs .scala .sh .sql .svelte .swift .toml .vue .yaml .yml"
).split()


@dataclass(frozen=True, slots=True)
class Mention:
    """``name`` and ``module`` must both occur. ``None`` means the other one is enough."""

    name: str | None
    module: str | None


@dataclass
class Changes:
    contracts: set[str] = field(default_factory=set)
    """Declaration keys (both sides) that were removed, moved, renamed or got a new signature."""
    seeds: set[str] = field(default_factory=set)
    """Declaration keys (both sides) whose syntax changed at all."""
    broken: set[Mention] = field(default_factory=set)
    touched: set[Mention] = field(default_factory=set)
    names: set[str] = field(default_factory=set)
    """Bare names behind ``broken``."""


@dataclass
class Search:
    """Files to read, best first, and what the search could not settle."""

    callers: list[str] = field(default_factory=list)
    related: list[str] = field(default_factory=list)
    opaque: list[str] = field(default_factory=list)
    complete: bool = True
    files: int = 0
    bytes: int = 0


class MentionIndex:
    """Words of each file by fingerprint, so that a later review does not read it again."""

    def __init__(self) -> None:
        self._lock = Lock()
        self._words: OrderedDict[str, frozenset[str]] = OrderedDict()

    def get(self, fingerprint: str) -> frozenset[str] | None:
        with self._lock:
            found = self._words.get(fingerprint)
            if found is not None:
                self._words.move_to_end(fingerprint)
            return found

    def add(self, fingerprint: str, data: bytes) -> frozenset[str]:
        text = data.decode("utf-8", errors="replace")
        written = set(_WORD.findall(text))
        words = frozenset(written | {item[1:] for item in written if item[0] == "."})
        words |= {f"alias:{original}:{alias}" for original, alias in _ALIAS.findall(text)}
        if _STAR.search(text):
            words |= {"*"}
        with self._lock:
            self._words[fingerprint] = words
            while len(self._words) > _CACHE:
                self._words.popitem(last=False)
        return words


def _module(path: str) -> str | None:
    """The word an importer has to write for this file; ``None`` when it can be left out."""
    stem = PurePosixPath(path).name.split(".")[0]
    return None if stem in _INDEX else stem


def _names(facts: FileFacts) -> set[str]:
    found = {item.name for item in facts.declarations if item.parent is None}
    if facts.module_facts is not None:
        found |= set(facts.module_facts.bound)
        found |= {item.name for item in facts.module_facts.exports if item.name != "*"}
    for item in facts.imports:
        if item.within is None:
            found |= {bound.local for bound in item.bindings() if "." not in bound.local}
    return found


def _mentions(item: Declaration, default: set[str]) -> set[Mention]:
    module = _module(item.path)
    if item.parent is not None:
        if item.name in {"__init__", "__new__", "constructor"}:
            return {Mention(item.parent.rsplit(".", 1)[-1], module)}
        return set() if item.name.startswith("__") else {Mention("." + item.name, None)}
    found = {Mention(item.name, module)}
    if item.name in default:
        found.add(Mention(None, module))
    return found


def _defaults(facts: FileFacts | None) -> set[str]:
    """Names exported as ``default``: an importer may call them anything."""
    if facts is None or facts.module_facts is None:
        return set()
    return {
        item.local or "default" for item in facts.module_facts.exports if item.kind == "default"
    }


def changes(
    base: Mapping[str, FileFacts],
    head: Mapping[str, FileFacts],
    matches: MatchResult,
    renames: Mapping[str, str],
) -> Changes:
    """What the changed files do to names other files may use."""
    result = Changes()
    moved = {old: new for new, old in renames.items()}
    new = {item.key: item for facts in head.values() for item in facts.declarations}
    old = {item.key: item for facts in base.values() for item in facts.declarations}
    for path, facts in base.items():
        after = head.get(moved.get(path, path))
        if after is None or path in moved:
            module = _module(path) or PurePosixPath(path).parent.name
            result.broken.add(Mention(None, module))
            result.names |= {module, *_names(facts)}
        else:
            for name in _names(facts) - _names(after):
                result.broken.add(Mention(name, _module(path)))
                result.names.add(name)
    for key, item in old.items():
        partner = new.get(matches.head_for_base.get(key, ""))
        same_place = partner is not None and (
            partner.qualified_name == item.qualified_name
            and partner.path == moved.get(item.path, item.path)
        )
        if partner is not None and same_place and item.syntax_digest == partner.syntax_digest:
            continue
        keys = {key} | ({partner.key} if partner is not None else set())
        result.seeds |= keys
        mentions = _mentions(item, _defaults(base[item.path]))
        if (
            partner is None
            or not same_place
            or (item.role == "callable" and signature(item) != signature(partner))
        ):
            result.contracts |= keys
            result.broken |= mentions
            result.names.add(item.name)
            if item.parent is not None:
                result.names.add(item.parent.rsplit(".", 1)[-1])
        else:
            result.touched |= mentions
    # The caller scan skips edited files, so include their re-exports here.
    for path, file in head.items():
        for imported in file.imports:
            for binding in imported.bindings():
                if binding.name in result.names and imported.within is None:
                    result.broken.add(Mention(binding.local, _module(path)))
        for export in file.module_facts.exports if file.module_facts else ():
            if export.local in result.names:
                result.broken.add(Mention(export.name, _module(path)))
    result.seeds |= {key for key in new if key not in matches.base_for_head}
    return result


def _hits(
    words: frozenset[str], wanted: Iterable[Mention], modules: set[str], any_name: bool
) -> bool:
    for item in wanted:
        named = item.name is None or item.name in words
        if not named:
            continue
        if item.module is None or item.module in words:
            return True
        if item.name is not None and (any_name or modules & words):
            return True
    return False


def search(
    head: SideTree,
    read: Callable[[str], bytes],
    change: Changes,
    skip: set[str],
    language: Callable[[str], str | None],
    index: MentionIndex,
    limits: ReviewLimits,
) -> Search:
    """Find the unchanged files that mention what changed. Unreadable files and exhausted limits
    make the search incomplete; they are never taken as having no mention."""
    result = Search()
    if not change.broken and not change.touched:
        return result
    words: dict[str, frozenset[str]] = {}
    for path in sorted(head.entries):
        entry = head.entries[path]
        parsed = language(path) is not None
        if path in skip:
            continue
        if not parsed and not path.lower().endswith(tuple(_OPAQUE_SUFFIXES)):
            continue
        if (
            entry.excluded
            or entry.content == "binary"
            or entry.fingerprint is None
            or (entry.size or 0) > limits.file_bytes
        ):
            result.complete = False
            continue
        known = index.get(entry.fingerprint)
        if known is None:
            if (
                result.files >= limits.scan_files
                or result.bytes + (entry.size or 0) > limits.scan_bytes
                or result.bytes >= limits.scan_bytes
            ):
                result.complete = False
                break
            try:
                data = read(path)
            except ExternalError:
                result.complete = False
                continue
            result.files += 1
            result.bytes += len(data)
            if result.bytes > limits.scan_bytes:
                result.complete = False
                break
            known = index.add(entry.fingerprint, data)
        words[path] = known
    source = {path: found for path, found in words.items() if language(path) is not None}

    def reach(wanted: set[Mention]) -> set[str]:
        """Mentioning files, following modules that may re-export the name."""
        wanted = set(wanted)
        modules: set[str] = set()
        any_name = False
        found: set[str] = set()
        roots = {item.module for item in wanted if item.module}
        for _ in range(_ROUNDS):
            fresh = {
                path
                for path, item in source.items()
                if path not in found
                and (
                    _hits(item, wanted, modules, any_name)
                    or ("*" in item and (roots | modules) & item)
                )
            }
            if not fresh:
                break
            found |= fresh
            names = {mention.name for mention in wanted}
            for path in fresh:
                module = _module(path)
                for token in source[path]:
                    if token.startswith("alias:"):
                        _, original, alias = token.split(":")
                        if original in names:
                            wanted.add(Mention(alias, module))
                if module is not None:
                    modules.add(module)
                elif not any_name and not is_test(path):
                    any_name = True
                    modules.add(PurePosixPath(path).parent.name)
        else:
            result.complete = False
        return found

    def order(path: str) -> tuple[object, ...]:
        direct = _hits(words[path], change.broken or change.touched, set(), False)
        return not direct, is_test(path), path

    callers = reach(change.broken)
    result.callers = sorted(callers, key=order)
    result.related = sorted(reach(change.touched) - callers, key=order)
    named = {item for item in change.broken if item.name and item.module}
    gone = {item for item in change.broken if item.name is None and item.module}
    result.opaque = sorted(
        path
        for path, item in words.items()
        if path not in source
        and (_hits(item, named, set(), False) or _hits(item, gone, set(), False))
    )
    return result
