"""Closed proposition algebra. Only native adapters construct witnesses."""

from __future__ import annotations

from typing import Any, Literal
from uuid import UUID

from pydantic import Field, model_validator

from buildlens.domain.source import digest
from buildlens.domain.tools import Contract


class Reference(Contract):
    kind: Literal[
        "artifact",
        "symbol",
        "chunk",
        "fact",
        "receipt",
        "plan",
        "investigation",
        "build",
        "verification",
        "workflow",
        "media",
    ]
    id: UUID
    snapshot: UUID | None = None
    parent: UUID | None = None
    step: int | None = Field(default=None, ge=0)

    @model_validator(mode="after")
    def scope(self) -> Reference:
        if self.kind in ("plan", "verification") and self.parent is None:
            raise ValueError("Missing native owner")
        if (
            self.kind in ("artifact", "symbol", "chunk", "fact", "receipt", "media")
            and self.snapshot is None
        ):
            raise ValueError("Missing snapshot")
        if self.snapshot and self.kind not in (
            "artifact",
            "symbol",
            "chunk",
            "fact",
            "receipt",
            "media",
        ):
            raise ValueError("Native history supplies its own scope")
        if self.parent and self.kind not in ("plan", "verification"):
            raise ValueError("Unexpected parent")
        if self.kind != "build" and self.step is not None:
            raise ValueError("Only Build has published generations")
        return self


class Atom(Contract):
    subject: str = Field(min_length=1, max_length=512)
    predicate: Literal[
        "present",
        "declares",
        "contains",
        "fact",
        "recorded",
        "outcome",
        "status",
        "strategy",
        "implemented",
        "interpretation",
    ]
    value: str = Field(min_length=1, max_length=2048)
    scope: str = Field(min_length=1, max_length=512)
    negative: bool = False
    conditions: tuple[str, ...] = Field(default=(), max_length=8)
    quantifier: Literal["one", "all"] = "one"

    def describe(self) -> str:
        sign = "does not" if self.negative else ""
        return " ".join(filter(None, [self.subject, sign, self.predicate, self.value]))

    def key(self) -> tuple[object, ...]:
        return self.subject, self.predicate, self.scope, self.conditions


class Assertion(Contract):
    text: str = Field(min_length=1, max_length=4096)
    # Disjunction of jointly required sets. Keep the original text independent.
    alternatives: list[list[Atom]] = Field(min_length=1, max_length=8)

    @model_validator(mode="after")
    def bounded(self) -> Assertion:
        if not all(self.alternatives) or sum(map(len, self.alternatives)) > 32:
            raise ValueError("Empty or oversized proof")
        return self


class Witness(Contract):
    ref: Reference
    root: str
    fingerprint: str
    facts: list[Atom]
    coverage: Literal["selected", "complete"] = "selected"
    basis: Literal["native", "verification", "intent", "interpretation", "capture"] = "native"
    limits: list[str] = Field(default_factory=list)
    excerpt: str = ""
    visibility: Literal["project", "private"] = "private"
    authority: dict[str, Any] = Field(default_factory=dict)


def evaluate(atom: Atom, pool: list[Witness]) -> dict[str, Any]:
    support: set[str] = set()
    refute: set[str] = set()
    verified = False
    for w in pool:
        if w.basis not in ("native", "verification"):
            continue
        for fact in w.facts:
            if fact.key() != atom.key():
                continue
            equal = fact.value == atom.value
            if not equal and atom.predicate not in {"outcome", "status", "strategy"}:
                continue
            if not equal and fact.negative:
                continue
            agrees = equal == (atom.negative == fact.negative)
            # A single counterexample can disprove an 'all' assertion.
            if agrees and atom.quantifier == "all" and w.coverage != "complete":
                continue
            (support if agrees else refute).add(w.root)
            verified |= (
                agrees
                and w.basis == "verification"
                and atom.predicate == "outcome"
                and atom.value == "satisfied"
                and not atom.negative
            )
    status = (
        "conflicted"
        if support and refute
        else "contradicted"
        if refute
        else "verified"
        if verified
        else "established"
        if support
        else "unsupported"
        if pool and atom.predicate != "interpretation"
        else "unknown"
    )
    return dict(
        atom=atom.model_dump(mode="json"),
        status=status,
        support=sorted(support),
        refute=sorted(refute),
        missing=[] if support else [atom.predicate],
    )


def assess(statement: Assertion, pool: list[Witness]) -> dict[str, Any]:
    groups = [[evaluate(a, pool) for a in group] for group in statement.alternatives]
    verdicts = []
    for group in groups:
        states = {r["status"] for r in group}
        verdicts.append(
            "contradicted"
            if "contradicted" in states
            else "conflicted"
            if "conflicted" in states
            else "verified"
            if states == {"verified"}
            else "established"
            if states <= {"verified", "established"}
            else "partially_supported"
            if states & {"verified", "established"}
            else "unknown"
            if "unknown" in states
            else "unsupported"
        )
    status = next(
        x
        for x in [
            "verified",
            "established",
            "conflicted",
            "partially_supported",
            "unknown",
            "unsupported",
            "contradicted",
        ]
        if x in verdicts
    )
    return {
        "contract": "claims.v1",
        "status": status,
        "sets": groups,
        "root_count": len(
            {
                root
                for group in groups
                for verdict in group
                for role in ("support", "refute")
                for root in verdict[role]
            }
        ),
        "independence": "shared lineage collapsed, independence unproven",
        "coverage": "structured_proposition_only",
        "text_assessment": "unassessed",
        "limits": sorted({limit for w in pool for limit in w.limits}),
        "basis": digest([statement.model_dump(mode="json"), [w.fingerprint for w in pool]]),
    }


def qualify_text(text: str, excerpts: list[str]) -> str:
    """Quotation is a source observation, never an entailment judgment."""
    if text.strip() and any(text in piece for piece in excerpts):
        return "quoted"
    return "inferred" if excerpts else "unknown"


class Inquiry(Contract):
    evidence: list[Reference] = Field(min_length=1, max_length=16)
    statement: Assertion | None = None
    question: str = Field(default="", max_length=2048)


class MemoryInput(Contract):
    claim: UUID
    category: Literal[
        "lesson", "decision", "convention", "failed_attempt", "recurrence", "completed_work"
    ]
    text: str = Field(min_length=5, max_length=1200)
    anchor: str = Field(min_length=2, max_length=240, pattern=r"^[\w./ -]+$")
    snapshot: UUID
    share: bool = False


class Review(Contract):
    head: UUID
    action: Literal["accept", "reject", "retire", "supersede", "conflict"]
    reason: str = Field(min_length=1, max_length=500)
    target: UUID | None = None


class Teach(Contract):
    path: str | None = Field(default=None, max_length=1024)
    manifest: UUID | None = None
    claim: UUID | None = None
    snapshot: UUID | None = None
    question: str = Field(min_length=2, max_length=1500)
    depth: Literal["overview", "engineering", "algorithm"] = "engineering"
    focus: int | None = Field(default=None, ge=0)
    attempt: UUID | None = None
    confirmation: str | None = None

    @model_validator(mode="after")
    def target(self) -> Teach:
        if (self.path or self.focus is not None) and not self.manifest:
            raise ValueError("A trace is required")
        if sum(x is not None for x in (self.manifest, self.claim, self.snapshot)) != 1 or bool(
            self.attempt
        ) != bool(self.confirmation):
            raise ValueError("Select one source and confirm exactly one attempt")
        return self
