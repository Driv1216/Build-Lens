from uuid import uuid4

import pytest
from pydantic import ValidationError

from buildlens.domain.knowledge import Assertion, Atom, Reference, Witness, assess
from buildlens.domain.walkthrough import walkthrough


def test_counterevidence_lineage_and_qualification() -> None:
    ref = Reference(kind="build", id=uuid4())
    a = Atom(subject="run", predicate="status", value="ready", scope="generation 7")
    b = Atom(subject="run", predicate="strategy", value="fast", scope="generation 7")
    claim = Assertion(text="ready AND fast", alternatives=[[a, b]])
    w = Witness(ref=ref, root="one", fingerprint="a", facts=[a])
    other = w.model_copy(
        update=dict(root="two", facts=[a.model_copy(update=dict(value="cancelled"))])
    )
    assert assess(claim, [w, w])["root_count"] == 1
    assert assess(claim, [w])["status"] == "partially_supported"
    assert assess(claim, [w, other])["status"] == "conflicted"
    assert assess(claim, [other])["status"] == "contradicted"
    assert (
        assess(claim.model_copy(update=dict(alternatives=[[a], [b]])), [w])["status"]
        == "established"
    )
    for changes in [dict(scope="generation 9"), dict(quantifier="all"), dict(conditions=("CI",))]:
        altered = a.model_copy(update=changes)
        assert (
            assess(Assertion(text="other", alternatives=[[altered]]), [w])["status"]
            == "unsupported"
        )
    assert (
        assess(claim, [w.model_copy(update=dict(basis="interpretation"))])["status"]
        == "unsupported"
    )
    with pytest.raises(ValidationError):
        Reference(kind="build", id=uuid4(), snapshot=uuid4())


def test_educational_prompts_do_not_infer_execution() -> None:
    before = "def f(data):\n    return data"
    after = "def f(data):\n    for item in data:\n        yield item"
    result = walkthrough(before, after)
    assert result[0]["after"] == [2, 3]
    assert any("iteration" in q for q in result[0]["questions"])
    assert walkthrough(after, after) == []
