"""Hand-derived Stage 37 cases. Only the source and persistence ports are simulated."""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime
from typing import Any
from unittest.mock import Mock
from uuid import UUID, uuid4

import pytest

from buildlens.application.external_actions import Actor
from buildlens.application.reviews_engine import EngineResult, Verdict, settle
from buildlens.application.reviews_intake import freeze
from buildlens.application.reviews_policy import DEFAULT_POLICY, parse_policy, preview
from buildlens.application.reviews_ports import SideTree, SourceBytes, TreeEntry
from buildlens.application.reviews_service import ReviewService, ReviewSettings
from buildlens.core.config import Settings
from buildlens.domain.architecture_rules import Rule, RuleSet
from buildlens.domain.external import ExternalError
from buildlens.domain.reviews import (
    CAUSE_VERSION,
    DEFAULT_LIMITS,
    DETECTORS_VERSION,
    IMPACT_VERSION,
    MATCHER_VERSION,
    PARSER_VERSION,
    POLICY_EVALUATION_VERSION,
    MatcherMode,
    PullRequestBinding,
    ReviewLimits,
    ReviewPolicyBody,
    ReviewRun,
    SideRef,
    SnapshotPairOrigin,
)
from buildlens.infrastructure.reviews_parser import PARSER_CONTRACT, ReviewSourceParser
from buildlens.infrastructure.reviews_runtime import review_settings

PROJECT = uuid4()
ORIGIN = SnapshotPairOrigin(base=uuid4(), head=uuid4())
NOW = datetime.now(UTC)
PARSER = ReviewSourceParser()
REMOVED = "api.removed_declaration"
SIGNATURE = "api.signature_compatibility"
FN = "def foo(x):\n    return x + 1\n"
CALL = "from app.a import foo\nfoo(1)\n"
REQUIRED = FN.replace("foo(x)", "foo(x, y)")
Files = dict[str, str]


class Trees:
    def __init__(self, base: Files, head: Files):
        self.files = {ORIGIN.base: base, ORIGIN.head: head}

    def tree(self, project: UUID, snapshot: UUID, limit: int) -> SideTree:
        entries = {}
        for path, source in self.files[snapshot].items():
            data = source.encode()
            entries[path] = TreeEntry(
                path, hashlib.sha256(data).hexdigest(), size=len(data), content="text"
            )
        return SideTree("snapshot", str(snapshot), entries, True)

    def read(self, project: UUID, snapshot: UUID, path: str, limit: int) -> SourceBytes:
        data = self.files[snapshot][path].encode()
        return SourceBytes(data, hashlib.sha256(data).hexdigest())


def service(
    base: Files, head: Files, store: Any = None, rules: RuleSet | None = None
) -> ReviewService:
    owner = Mock()
    owner.current.return_value = rules
    return ReviewService(store, Trees(base, head), PARSER, owner, ReviewSettings(enabled=True))


def analyze_files(
    base: Files,
    head: Files,
    *,
    mode: MatcherMode = "exact",
    limits: ReviewLimits = DEFAULT_LIMITS,
    rules: RuleSet | None = None,
) -> EngineResult:
    result = (
        service(base, head, rules=rules)._analyze(PROJECT, ORIGIN, None, mode, limits, None).engine
    )
    assert result is not None
    return result


def verdict(result: EngineResult) -> Verdict:
    return settle(result, PROJECT, uuid4(), NOW, enforcement="advisory")


@pytest.mark.parametrize(
    ("old", "new", "caller", "rule"),
    [
        (FN, {"app/a.py": FN.replace("foo", "bar")}, CALL, REMOVED),
        (FN, {"app/b.py": FN}, CALL, REMOVED),
        (FN, {"app/a.py": "", "app/b.py": FN + "# moved"}, CALL, REMOVED),
        (FN, {"app/a.py": ""}, "from app.a import foo as renamed\nHANDLER=renamed", REMOVED),
        (FN, {"app/a.py": REQUIRED}, CALL, SIGNATURE),
        (FN + "foo(1)", {"app/a.py": REQUIRED + "foo(1)"}, "", SIGNATURE),
        (
            "class K:\n def __init__(self, x): pass",
            {"app/a.py": "class K:\n def __init__(self, x, y): pass"},
            "from app.a import K\nK(1)",
            SIGNATURE,
        ),
        (
            "def f(a,c=0): pass",
            {"app/a.py": "def f(a,b,c=0): pass"},
            "from app.a import f\nf(1,c=2)",
            SIGNATURE,
        ),
        (
            "def f(a): pass",
            {"app/a.py": "def f(a,/): pass"},
            "from app.a import f\nf(a=1)",
            SIGNATURE,
        ),
    ],
)
@pytest.mark.parametrize("edit", ["", "\n# unrelated caller edit"])
def test_stale_site_is_advisory_and_withholds(
    old: str, new: Files, caller: str, rule: str, edit: str
) -> None:
    result = verdict(
        analyze_files({"app/a.py": old, "use.py": caller}, {**new, "use.py": caller + edit})
    )
    proven = [item for item in result.findings if item.evidence_class == "demonstrated"]
    assert [item.rule for item in proven] == [rule]
    rec = result.recommendation
    assert rec.enforcement == "advisory" and rec.would_block == (proven[0].id,)
    assert rec.clearance == "withheld" and rec.outcome == "comment"
    assert "PRECISION_NOT_MEASURED" in rec.limits
    assert all(entry.disposition != "blocking" for entry in rec.decisions)


@pytest.mark.parametrize("mode", ["exact", "calibrated"])
@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("def is_admin(user): return True", "def has_beta(user): return True"),
        (
            "def get_user(db, key):\n row=db.get(User,key)\n"
            " if row is None: raise Missing(key)\n return row",
            "def get_invoice(db, key):\n row=db.get(Invoice,key)\n"
            " if row is None: raise Missing(key)\n return row",
        ),
    ],
)
def test_unrelated_bodies_are_not_moves(old: str, new: str, mode: MatcherMode) -> None:
    result = analyze_files({"a.py": old}, {"b.py": new}, mode=mode)
    assert not result.matches.head_for_base
    assert REMOVED in {item.rule for item in verdict(result).findings}


@pytest.mark.parametrize(
    ("base", "head"),
    [
        (
            {"app/a.py": FN, "use.py": CALL},
            {"app/a.py": "from app.b import foo", "app/b.py": FN, "use.py": CALL},
        ),
        (
            {"app/a.py": FN, "use.py": CALL},
            {"app/a.py": FN.replace("foo", "bar") + "foo=bar", "use.py": CALL},
        ),
        (
            {"app/a.py": FN, "use.py": CALL},
            {"app/a.py": FN.replace("x)", "x,y=0)"), "use.py": CALL},
        ),
        (
            {},
            {
                "alembic/versions/add.py": "from alembic import op\ndef upgrade(): pass\n"
                "def downgrade(): op.drop_table('t')"
            },
        ),
        (
            {"a.py": "def get(req):\n if not req.user: raise PermissionError\n return req.data"},
            {
                "a.py": "def get(req):\n if not req.user or req.banned: "
                "raise PermissionError\n return req.data"
            },
        ),
        (
            {"a.py": "def f(x):\n if x>0: return True\n return False"},
            {"a.py": "def f(x): return x>0"},
        ),
        (
            {"a.py": "import json\n" + FN + "json.dumps(1)"},
            {"a.py": "# comment\nimport json\n" + FN + "json.dumps(1)"},
        ),
        (
            {"a.tsx": "export default function App() { return <div/> }"},
            {"a.tsx": "export default function App() { return <span/> }"},
        ),
    ],
)
def test_safe_refactors_are_silent(base: Files, head: Files) -> None:
    result = verdict(analyze_files(base, head))
    assert not result.findings
    assert result.recommendation.clearance == "cleared"


def test_qualified_receiver_and_stdlib_have_no_spurious_edge() -> None:
    use = {
        "tests/test_use.py": "import logging\nfrom app import store\n"
        "class S:\n def use(self): self.store.save(1); logging.setup(); self.go()\n"
        "class Other:\n def go(self): pass"
    }
    base = {**use, "app/store.py": "def save(x): pass", "app/logging.py": "def setup(): pass"}
    result = analyze_files(
        base,
        {**base, "app/store.py": "def save(x,y): pass", "app/logging.py": "def setup(x): pass"},
    )
    graph = result.facts.head_graph
    assert not graph.sites
    assert "app/logging.py" not in graph.imports["tests/test_use.py"]
    assert not verdict(result).recommendation.would_block


def test_alias_reexport_reaches_test_ahead_of_siblings() -> None:
    base = {
        **{f"app/b{i}.py": "pass" for i in range(100)},
        "app/a.py": FN,
        "app/__init__.py": "from app.a import foo",
        "tests/test_a.py": "from app import foo as renamed\nrenamed(1)",
    }
    result = analyze_files(
        base, {**base, "app/a.py": REQUIRED}, limits=ReviewLimits(context_files=2)
    )
    assert result.impact.affected_tests[0]["path"] == "tests/test_a.py"
    assert any(
        f.rule == SIGNATURE and f.evidence_class == "demonstrated" for f in verdict(result).findings
    )


def test_js_argument_count_is_not_proof() -> None:
    base = {"a.js": "export function f(a) { return a }", "use.js": "import {f} from './a.js'; f(1)"}
    result = verdict(
        analyze_files(
            base, {**base, "a.js": "export function f(a,b) {return b === undefined ? a : b}"}
        )
    )
    assert [(item.rule, item.evidence_class, item.severity) for item in result.findings] == [
        (SIGNATURE, "supported_risk", "low")
    ]


@pytest.mark.parametrize(
    ("path", "text", "limits"),
    [
        ("use.py", CALL + "def incomplete(", DEFAULT_LIMITS),
        ("use.py", CALL, ReviewLimits(context_files=0)),
        ("use.py", CALL, ReviewLimits(scan_files=0)),
        ("use.py", "handler = 'app.a.foo'", DEFAULT_LIMITS),
        ("entry.toml", 'handler = "app.a.foo"', DEFAULT_LIMITS),
        ("other.rs", "// app.a.foo", DEFAULT_LIMITS),
        ("use.py", "from app.a import foo\nfoo(*args)", DEFAULT_LIMITS),
    ],
)
def test_missing_relevant_evidence_never_clears(path: str, text: str, limits: ReviewLimits) -> None:
    base = {"app/a.py": FN, path: text}
    result = verdict(analyze_files(base, {**base, "app/a.py": REQUIRED}, limits=limits))
    assert result.coverage.impact == "partial"
    assert result.recommendation.clearance == "withheld"


def test_unparsed_change_and_architecture_gap() -> None:
    rules = RuleSet(
        uuid4(),
        PROJECT,
        1,
        (Rule("boundary", "forbid", ("unconditional",), ("**",), ("db/**",)),),
        "a" * 64,
        NOW,
    )
    result = verdict(analyze_files({}, {"src/a.rs": "fn main(){}"}, rules=rules))
    assert result.coverage.unassessed_paths == 1
    assert any("FILE_UNSUPPORTED_LANGUAGE" in reason for reason in result.recommendation.withheld)
    assert result.recommendation.clearance == "withheld"


@pytest.mark.parametrize(
    ("ancestor", "expected"), [(None, False), ("b" * 40, False), ("a" * 40, True)]
)
def test_pr_introduction_requires_observed_ancestor(ancestor: str | None, expected: bool) -> None:
    pr = PullRequestBinding(
        connection=uuid4(),
        repository="a/b",
        pull_number=1,
        base_tip="a" * 40,
        merge_base=ancestor,
        head_commit="c" * 40,
        state="open",
        listed=0,
        pages=1,
        truncated=False,
        manifest_digest="d" * 64,
        attempts=(),
        producer="test",
    )
    comp = freeze(
        "github_pr",
        {},
        SideRef(authority="snapshot", commit=pr.base_tip),
        SideRef(authority="snapshot", commit=pr.head_commit),
        manifest="complete",
        pull_request=pr,
        producers={},
        gaps=(),
    )
    assert comp.introduction_claims is expected
    assert comp.producers["policy_eval"] == POLICY_EVALUATION_VERSION
    assert PARSER_CONTRACT == PARSER_VERSION
    assert (
        PARSER_VERSION,
        POLICY_EVALUATION_VERSION,
        MATCHER_VERSION,
        IMPACT_VERSION,
        DETECTORS_VERSION,
        CAUSE_VERSION,
    ) == (
        "review-parser.v2",
        "review-policy-eval.v2",
        "review-matcher.v2",
        "review-impact.v2",
        "review-detectors.v2",
        "review-cause.v2",
    )


def test_series_keeps_unassessed_break_after_base_advances() -> None:
    store = Mock()
    store.active_policy.return_value = None
    store.latest_in_series.return_value = None
    saved: dict[UUID, Any] = {}

    def save(run: ReviewRun, *args: Any) -> ReviewRun:
        saved[run.id] = args
        store.latest_in_series.return_value = run
        return run

    store.insert_review.side_effect = save
    store.history.side_effect = lambda project, review: saved[review][4]
    store.findings.side_effect = lambda project, review: saved[review][3]

    def run(base: Files, head: Files) -> ReviewRun:
        svc = service(base, head, store)
        analysis = svc._analyze(PROJECT, ORIGIN, None, "exact", DEFAULT_LIMITS, None)
        return svc._settle_review(
            PROJECT,
            Actor("terminal", "a" * 64),
            uuid4(),
            ORIGIN,
            "series",
            "exact",
            DEFAULT_LIMITS,
            analysis,
            analysis.report.drafts,
            "off",
        )

    base = {"app/a.py": FN, "use.py": CALL}
    head = {**base, "app/a.py": REQUIRED}
    first = run(base, head)
    store.finding.return_value = saved[first.id][3][0]
    assert first.recommendation.enforcement == "advisory"
    second = run(head, {**head, "other.py": "pass"})
    assert saved[second.id][4][0].state == "unassessed"
    assert second.recommendation.clearance == "withheld"
    assert (
        preview(DEFAULT_POLICY, [(second, [])], None, (), NOW, "advisory")[0]["proposed_clearance"]
        == "withheld"
    )
    third = run(base, head)
    assert saved[third.id][4][0].state == "recurring"
    assert saved[third.id][4][0].previous_finding == store.finding.return_value.id


def test_distinct_causes_and_retained_policy() -> None:
    result = verdict(analyze_files({"a.py": FN, "b.py": FN}, {"a.py": "", "b.py": ""}))
    assert len({item.cause_fingerprint for item in result.findings}) == 2
    old = DEFAULT_POLICY.model_dump(mode="json") | {"mandatory_rules": {REMOVED: 1}}
    assert ReviewPolicyBody.model_validate(old).mandatory_rules == {REMOVED: 1}
    with pytest.raises(ExternalError, match="REVIEW_POLICY_RULE_VERSION_MISMATCH"):
        parse_policy(old)
    settings = review_settings(Settings(environment="test", reviews_enabled=True))
    assert settings.matcher_mode == "exact" and settings.enforcement == "advisory"


def test_alias_reexport_with_different_public_name_keeps_the_caller() -> None:
    files = {
        "app/a.py": FN,
        "app/__init__.py": "from app.a import foo as renamed",
        "use.py": "from app import renamed\nrenamed(1)",
    }
    result = verdict(analyze_files(files, {**files, "app/a.py": REQUIRED}))
    assert result.recommendation.would_block


def test_keyword_rename_is_an_api_risk_without_a_lost_guard() -> None:
    fn = "def get(req):\n if not req.user: raise PermissionError\n return req.data"
    result = verdict(analyze_files({"a.py": fn}, {"a.py": fn.replace("req", "request")}))
    assert [(item.rule, item.evidence_class) for item in result.findings] == [
        (SIGNATURE, "supported_risk")
    ]


def test_synthetic_calibration_scores_known_pairs_and_false_matches() -> None:
    from scripts.review_calibration import generate, score_cases

    inputs = [
        "def first(x):\n a=x+1\n b=x+2\n return a+b",
        "def second(x):\n a=x+1\n b=x+3\n return a*b",
    ]
    cases = generate(inputs)
    assert {case.kind for case in cases} >= {
        "rename",
        "reorder",
        "extract",
        "trivial",
        "siblings",
        "duplicates",
        "neighbour",
    }
    report = score_cases(cases, "exact")
    assert report["source"] == "synthetic" and report["decision"] == "rejected"
    assert report["true_positive"] > 0 and report["false_negative"] > 0
    assert report["precision"] == 1 and 0 < report["recall"] < 1
