"""API contract detectors: names that no longer bind and calls that no longer fit.

Both start from the *consumer*. Every import, name read and call of the analysed candidate files is
bound in the candidate, whether or not its file was edited, and compared with what the same name
meant in the baseline. That one test covers a removal, a rename, a move without a re-export and a
changed constructor, and it stays silent when a shim, an alias or a new definition keeps the name
working.

A finding is demonstrated only when nothing had to be assumed: the module's names are fully known,
the import root is certain, no handler catches the failure, and (for calls) the language rejects
the arguments. Everything else is a supported risk that names what is uncertain.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field

from buildlens.application.reviews_binding import RECEIVERS, Binding
from buildlens.application.reviews_facts import (
    EXACT_PAIRS,
    HEURISTIC_PAIRS,
    STABLE,
    DetectorReport,
    ReviewFacts,
    anchor,
    baseline_premise,
    confidence,
    introduced,
    link,
    logical,
)
from buildlens.application.reviews_impact import Reference, is_test
from buildlens.domain.reviews import (
    Anchor,
    CallSite,
    Declaration,
    FindingDraft,
    ImportFact,
    Parameter,
    Premise,
    Severity,
)

_REMOVED = "api.removed_declaration"
_SIGNATURE = "api.signature_compatibility"
# These decorators keep the signature that callers see.
_TRANSPARENT = frozenset(
    "abstractmethod asynccontextmanager cache classmethod contextmanager final lru_cache override "
    "staticmethod".split()
)


def bind_arguments(site: CallSite, parameters: Sequence[Parameter] | None) -> str | None:
    """Python call binding. ``None`` when the call fits (or cannot be judged), otherwise a
    normalized reason."""
    if parameters is None or site.star:
        return None
    positional = [item for item in parameters if item.kind in {"positional", "positional_only"}]
    keyword_only = [item for item in parameters if item.kind == "keyword_only"]
    kinds = {item.kind for item in parameters}
    filled = {item.name for item in positional[: site.positional]}
    if site.positional > len(positional) and "var_positional" not in kinds:
        return "too many positional arguments"
    named = {item.name for item in (*positional, *keyword_only) if item.kind != "positional_only"}
    for keyword in site.keywords:
        if keyword in named and keyword in filled:
            return "argument given twice"
        if keyword not in named and "var_keyword" not in kinds:
            return "unknown keyword argument"
    supplied = filled | (named & set(site.keywords))
    if any(item.required and item.name not in supplied for item in positional):
        return "missing required argument"
    if any(item.required and item.name not in supplied for item in keyword_only):
        return "missing required keyword argument"
    return None


# ------------------------------------------------------------------ names


@dataclass
class _Broken:
    before: Binding
    name: str
    references: list[tuple[Reference, bool]] = field(default_factory=list)
    """Each stale use, and whether nothing about it is assumed."""


def _before(facts: ReviewFacts, reference: Reference) -> Binding | None:
    """What the same name meant in the baseline, or ``None`` when that cannot be asked."""
    binder = facts.base_graph.binder
    path = facts.base_path(reference.path)
    if reference.kind == "import":
        fact = reference.fact
        if fact is None:
            return None
        if path in binder.files:
            return binder.imported(path, fact, _imported_name(fact, reference.name), [])
        return binder.imported_from(
            path, facts.head[reference.path].language, fact, _imported_name(fact, reference.name)
        )
    if path not in binder.files:
        return None
    return binder.resolve(path, reference.name, reference.within)


def _imported_name(fact: ImportFact, name: str) -> str | None:
    return next((item.name for item in fact.bindings() if (item.name or fact.module) == name), None)


def _provided_below(facts: ReviewFacts, reference: Reference) -> bool:
    """A subclass or a class that mixes the owner in still provides the member."""
    member = reference.name.split(".")[-1]
    owner = (reference.within or "").rsplit(".", 1)[0].rsplit(".", 1)[-1]
    binder = facts.head_graph.binder
    providers = {
        item.parent.rsplit(".", 1)[-1]
        for item in facts.head_decls.values()
        if item.name == member and item.parent
    }
    for item in facts.head_decls.values():
        bases = (
            {base.rsplit(".", 1)[-1] for base in item.type_facts.bases} if item.type_facts else ()
        )
        if owner in bases and (item.name in providers or binder.member(item, member).bound):
            return True
    return False


def _proven(facts: ReviewFacts, reference: Reference, before: Binding) -> bool:
    language = facts.head[reference.path].language
    return (
        reference.binding.exact
        and before.exact
        and not reference.guarded
        and not reference.binding.member
        and (language == "python" or reference.kind == "import")
    )


def _broken_names(facts: ReviewFacts) -> list[_Broken]:
    found: dict[str, _Broken] = {}
    for reference in facts.head_graph.references:
        if reference.binding.status != "missing":
            continue
        before = _before(facts, reference)
        if before is None or before.status in {"missing", "unknown", "local"}:
            continue
        receiver = reference.name.split(".")[0] in RECEIVERS
        if receiver and _provided_below(facts, reference):
            continue
        if before.declaration is not None:
            key = before.declaration.key
        elif before.locator is not None:
            key = f"{before.locator}:{before.name or ''}"
        else:
            key = f"{reference.path}:{reference.name.split('.')[0]}"
        entry = found.setdefault(key, _Broken(before, reference.name))
        entry.references.append((reference, _proven(facts, reference, before)))
    return [found[key] for key in sorted(found)]


def _successor(facts: ReviewFacts, item: Declaration | None) -> str:
    """Where the declaration went, for the reader. It never changes the outcome."""
    after = facts.counterpart(item.key) if item is not None else None
    if item is None or after is None:
        return "is absent from the candidate"
    if after.path == item.path:
        return f"was renamed to {after.qualified_name}"
    return f"moved to {after.path} as {after.qualified_name}"


def _removed_draft(facts: ReviewFacts, broken: _Broken) -> FindingDraft:
    item = broken.before.declaration
    path = broken.before.locator or broken.references[0][0].path
    if item is not None:
        label, language, root = item.qualified_name, item.language, f"declaration:{item.key}"
        where = logical(item)
        before = anchor(item, facts.comparison.base.identifier)
    else:
        first = broken.references[0][0]
        label = broken.before.name or broken.name.split(".")[0]
        language = facts.head[first.path].language
        where = f"{language}:{path}:{label}"[:600]
        root = f"binding:{path}:{label}"[:600]
        before = Anchor(revision=facts.comparison.base.identifier, path=path)
    proven = [entry for entry, sure in broken.references if sure]
    shown = proven or [entry for entry, _ in broken.references]
    shown.sort(key=lambda entry: (entry.path, entry.line, entry.name))
    tests_only = all(is_test(entry.path) for entry in shown)
    severity: Severity = "high"
    uncertainty = ["DYNAMIC_DISPATCH_UNASSESSED"]
    if tests_only:
        severity = "medium"
    if not proven:
        if all(entry.guarded for entry in shown):
            severity = "medium"
            uncertainty.append("FAILURE_IS_HANDLED_OR_TYPE_ONLY")
        if any(entry.binding.member for entry in shown):
            uncertainty.append("SUBCLASS_MAY_PROVIDE_MEMBER")
        if any(not entry.binding.exact for entry in shown):
            uncertainty.append("IMPORT_ROOT_ASSUMED")
    places = ", ".join(f"{entry.path}:{entry.line}" for entry in shown[:3])
    owners = list(dict.fromkeys(entry.owner for entry in shown))
    return FindingDraft(
        rule=_REMOVED,
        family="api",
        logical_anchor=where,
        affected_contract=f"declaration:{label}"[:300],
        failure_condition="removed declaration still referenced",
        root_anchor=root,
        before=before,
        affected=tuple(
            Anchor(
                revision=facts.comparison.head.identifier,
                path=entry.path,
                line=entry.line or None,
                declaration=entry.owner if not entry.owner.startswith("file:") else None,
            )
            for entry in shown[:32]
        ),
        triggering=f"{label} {_successor(facts, item)}"[:400],
        expected="Every name read in the candidate is bound",
        observed=f"{len(shown)} reference(s) no longer bind: {places}"[:400],
        introduced=introduced(facts),
        severity=severity,
        proposed_class="demonstrated" if proven else "supported_risk",
        match_confidence="none",
        basis="binding",
        premises=(
            baseline_premise(facts),
            Premise(
                name="static_binding",
                status="satisfied" if proven else "unresolved",
                reason=None if proven else uncertainty[-1],
            ),
        ),
        evidence=(
            *(
                link(
                    "native_witness",
                    f"head:{entry.path}:{entry.line}:{entry.name}",
                    facts.project,
                    facts.head[entry.path].fingerprint,
                    proof=bool(proven),
                    detail={
                        "name": entry.name,
                        "line": entry.line,
                        "reason": entry.binding.reason,
                        "searched": entry.binding.locator,
                    },
                )
                for entry in shown[:8]
            ),
            link("snapshot_fact", f"bound_before:{where}"[:300], root, proof=False),
        ),
        uncertainty=tuple(uncertainty),
        correction="Restore the name, re-export it, or update every listed reference",
        verification="Import each listed module of the candidate",
        witnesses=tuple(
            path
            for path in (facts.base_traversal.witnesses.get(item.key, []) if item else [])
            if path.nodes[0] in owners or len(path.nodes) == 2
        )[:8],
    )


def _still_bound(facts: ReviewFacts, item: Declaration) -> bool | None:
    """Whether the baseline name still works in the candidate; ``None`` when that is unknown."""
    binder = facts.head_graph.binder
    renamed = {base: head for head, base in facts.renames.items()}
    path = item.path
    stem, _, suffix = path.rpartition(".")
    options = [path]
    if stem.endswith(("/__init__", "/index")):
        options.append(f"{stem.rsplit('/', 1)[0]}.{suffix}")
    else:
        options += [f"{stem}/{name}.{suffix}" for name in ("__init__", "index")]
    location = next((option for option in options if option in binder.files), None)
    if location is None:
        return False if path in renamed or binder.complete else None
    root, *rest = item.qualified_name.split(".")
    module = facts.base[path].module_facts if path in facts.base else None
    # A default export is reached as ``default``, whatever the declaration itself is called.
    names = [
        entry.name
        for entry in (module.exports if module else ())
        if entry.source is None and entry.local == root
    ]
    found = binder.exported(location, names[0] if names else root, rest)
    return (
        True
        if found.bound or found.status == "external"
        else (False if found.status == "missing" else None)
    )


def _public_removals(facts: ReviewFacts, reported: set[str]) -> Iterable[FindingDraft]:
    """Removed public declarations nobody in the analysed files uses: external consumers may."""
    for key, item in facts.base_decls.items():
        if (
            item.role == "value"
            or not item.exported
            or facts.kind(key) in STABLE
            or logical(item) in reported
            or is_test(item.path)
        ):
            continue
        parent = f"{item.language}:{item.path}:{item.parent}"
        if item.parent and parent in reported:
            reported.add(logical(item))
            continue
        if _still_bound(facts, item) is not False:
            continue
        reported.add(logical(item))
        searched = facts.callers_searched and not any(
            f":possible_caller:{item.name}:" in entry for entry in facts.head_traversal.frontier
        )
        yield FindingDraft(
            rule=_REMOVED,
            family="api",
            logical_anchor=logical(item),
            affected_contract=f"declaration:{item.qualified_name}"[:300],
            failure_condition="public declaration removed",
            root_anchor=f"declaration:{key}",
            before=anchor(item, facts.comparison.base.identifier),
            triggering=f"{item.qualified_name} {_successor(facts, item)}"[:400],
            expected="Consumers of a public declaration keep a valid binding",
            observed="No stale static use found in scope. External consumers are unassessed"
            if searched
            else "Not every file that may use it was analyzed",
            introduced=introduced(facts),
            severity="low" if searched else "medium",
            proposed_class="supported_risk",
            match_confidence="none",
            basis="binding",
            premises=(
                baseline_premise(facts),
                Premise(name="static_binding", status="unresolved", reason="CONSUMERS_UNASSESSED"),
            ),
            evidence=(link("snapshot_fact", f"removed:{key}", item.exact_digest, proof=False),),
            uncertainty=("EXTERNAL_CONSUMERS_UNASSESSED",),
            correction="Keep a re-export or announce the removal to external consumers",
            verification="Search dependent repositories for this name",
        )


# ------------------------------------------------------------------ calls


def _shape(site: CallSite) -> tuple[object, ...]:
    return site.positional, site.keywords, site.star


def signature(item: Declaration) -> list[tuple[object, ...]]:
    return [(value.name, value.kind, value.required) for value in item.parameters or ()]


def _previous(facts: ReviewFacts, item: Declaration) -> Declaration | None:
    found = facts.counterpart(item.key)
    if found is not None:
        return found
    path = facts.base_path(item.path)
    same = [
        other
        for other in (facts.base[path].declarations if path in facts.base else ())
        if other.qualified_name == item.qualified_name and other.role == item.role
    ]
    return same[0] if len(same) == 1 else None


def _failing_calls(
    facts: ReviewFacts, after: Declaration, before: Declaration | None
) -> list[tuple[str, CallSite, str]]:
    """Calls in the candidate that do not fit, except those that already failed before."""
    changed = before is not None and signature(before) != signature(after)
    found: list[tuple[str, CallSite, str]] = []
    for caller in sorted(facts.head_graph.callers.get(after.key, ())):
        if not changed and facts.head_unchanged(caller):
            continue
        for site in facts.head_graph.sites.get((after.key, caller), ()):
            condition = bind_arguments(site, after.parameters)
            if condition is None:
                continue
            if before is not None and bind_arguments(site, before.parameters) is not None:
                old_caller = (
                    "file:" + facts.base_path(caller[5:])
                    if caller.startswith("file:")
                    else facts.matches.base_for_head.get(caller, "")
                )
                old = facts.base_graph.sites.get((before.key, old_caller), ())
                if any(_shape(item) == _shape(site) for item in old):
                    continue
            found.append((caller, site, condition))
    return found


def _call_draft(
    facts: ReviewFacts,
    after: Declaration,
    before: Declaration | None,
    failing: list[tuple[str, CallSite, str]],
) -> FindingDraft:
    head = facts.head_graph
    uncertainty: list[str] = []
    if after.language != "python":
        uncertainty.append(
            "JAVASCRIPT_ACCEPTS_ANY_ARGUMENT_COUNT"
            if after.language == "javascript"
            else "TYPE_CHECKER_NOT_RUN"
        )
    if any(name.rsplit(".", 1)[-1] not in _TRANSPARENT for name in after.decorators):
        uncertainty.append("DECORATOR_MAY_CHANGE_SIGNATURE")
    if all((after.key, caller) in head.assumed for caller, _, _ in failing):
        uncertainty.append("CALL_TARGET_ASSUMED")
    proven = not uncertainty
    paths = [head.owner(caller) or "" for caller, _, _ in failing]
    severity: Severity = "high"
    if after.language == "javascript":
        severity = "low"
    elif uncertainty or all(is_test(path) for path in paths):
        severity = "medium"
    places = ", ".join(
        f"{path}:{site.line}" for path, (_, site, _) in list(zip(paths, failing, strict=True))[:3]
    )
    root = before or after
    return FindingDraft(
        rule=_SIGNATURE,
        family="api",
        logical_anchor=logical(after),
        affected_contract=f"signature:{after.qualified_name}"[:300],
        failure_condition=failing[0][2],
        root_anchor=f"declaration:{root.key}",
        before=anchor(before, facts.comparison.base.identifier),
        after=anchor(after, facts.comparison.head.identifier),
        affected=tuple(
            Anchor(
                revision=facts.comparison.head.identifier,
                path=path,
                line=site.line or None,
                declaration=caller if not caller.startswith("file:") else None,
            )
            for path, (caller, site, _) in list(zip(paths, failing, strict=True))[:32]
        ),
        triggering="The signature changed"
        if before is not None and signature(before) != signature(after)
        else "The call changed",
        expected="Every resolved call fits the signature it reaches",
        observed=f"{len(failing)} call(s) do not fit: {places}"[:400],
        introduced=introduced(facts),
        severity=severity,
        proposed_class="demonstrated" if proven else "supported_risk",
        match_confidence=confidence(facts.kind(after.key)),
        basis="binding",
        premises=(
            baseline_premise(facts),
            Premise(
                name="call_rejected",
                status="satisfied" if proven else "unresolved",
                reason=None if proven else uncertainty[0],
            ),
        ),
        evidence=(
            *(
                link(
                    "native_witness",
                    f"head:{caller}->{after.key}:{site.line}:{site.column}",
                    facts.project,
                    proof=proven,
                    detail={"condition": condition, "line": site.line},
                )
                for caller, site, condition in failing[:8]
            ),
            link("snapshot_fact", f"signature:{after.key}", after.exact_digest, proof=False),
        ),
        uncertainty=tuple(uncertainty),
        correction="Keep the previous parameters compatible or update the listed calls",
        verification="Call the candidate function with each listed argument list",
    )


def _narrowed(facts: ReviewFacts, after: Declaration, before: Declaration) -> str | None:
    """How a public signature lost callers it used to accept, or ``None``."""
    if not after.exported or is_test(after.path) or after.name.startswith("_"):
        return None
    old = {item.name for item in before.parameters or ()}
    needed = [item for item in after.parameters or () if item.required]
    if len(needed) > sum(1 for item in before.parameters or () if item.required) or any(
        item.kind == "keyword_only" and item.name not in old for item in needed
    ):
        return "required parameter added"
    names = {item.name for item in after.parameters or ()}
    accepts_any = any(item.kind == "var_keyword" for item in after.parameters or ())
    return "parameter removed or renamed" if old - names and not accepts_any else None


def _advisory(
    facts: ReviewFacts, after: Declaration, before: Declaration, condition: str, contract: str
) -> FindingDraft:
    heuristic = facts.kind(after.key) in HEURISTIC_PAIRS
    searched = facts.callers_searched and not any(
        f":possible_caller:{after.name}:" in entry for entry in facts.head_traversal.frontier
    )
    returns = contract == "returns"
    return FindingDraft(
        rule=_SIGNATURE,
        family="api",
        logical_anchor=logical(after),
        affected_contract=f"{contract}:{after.qualified_name}"[:300],
        failure_condition=condition,
        root_anchor=f"declaration:{before.key}",
        before=anchor(before, facts.comparison.base.identifier),
        after=anchor(after, facts.comparison.head.identifier),
        triggering=condition.capitalize(),
        expected="Consumers of a public declaration stay compatible",
        observed=f"{(before.returns or '')[:120]} -> {(after.returns or '')[:120]}"
        if returns
        else "No incompatible static call found in scope. External callers are unassessed"
        if searched
        else "Not every file that may call it was analyzed",
        introduced=introduced(facts),
        severity="low" if searched or returns else "medium",
        proposed_class="supported_risk",
        match_confidence=confidence(facts.kind(after.key)),
        premises=(baseline_premise(facts),),
        evidence=(
            link(
                "snapshot_fact",
                f"{contract}:{before.key}->{after.key}",
                before.exact_digest,
                after.exact_digest,
                proof=False,
            ),
        ),
        uncertainty=("EXTERNAL_CONSUMERS_UNASSESSED",)
        + (("EDITED_MOVE_HEURISTIC",) if heuristic else ()),
        correction="Keep the previous contract or announce the change to external consumers",
        verification="Type-check or test the consumers of this declaration",
    )


# ------------------------------------------------------------------ entry


def detect_api(facts: ReviewFacts, report: DetectorReport) -> None:
    broken = [_removed_draft(facts, item) for item in _broken_names(facts)]
    report.drafts.extend(broken)
    report.drafts.extend(_public_removals(facts, {item.logical_anchor for item in broken}))
    report.evaluated[_REMOVED] = "evaluated"

    called = {callee for callee, _ in facts.head_graph.sites}
    for key, after in facts.head_decls.items():
        if after.role != "callable" or after.parameters is None:
            continue
        before = _previous(facts, after)
        failing = _failing_calls(facts, after, before) if key in called else []
        if failing:
            report.drafts.append(_call_draft(facts, after, before, failing))
        if before is None or facts.kind(key) not in EXACT_PAIRS | HEURISTIC_PAIRS:
            continue
        condition = _narrowed(facts, after, before)
        if condition is not None and not failing:
            report.drafts.append(_advisory(facts, after, before, condition, "signature"))
        if (
            before.returns
            and after.returns
            and before.returns != after.returns
            and after.exported
            and not is_test(after.path)
        ):
            report.drafts.append(
                _advisory(facts, after, before, "return annotation changed", "returns")
            )
    report.evaluated[_SIGNATURE] = "evaluated"
