from uuid import uuid4

from buildlens.application.investigation_agenda import Agenda
from buildlens.domain.investigation import Checkpoint, Intent, profile


def state() -> Checkpoint:
    return Checkpoint(
        id=uuid4(),
        project=uuid4(),
        intent=Intent(question="Inspect the failing request", snapshot_id=uuid4()),
        effective_profile=profile("local"),
        input_digest="d",
        authorities={},
    )


def cards(source: str) -> Checkpoint:
    result = state()
    Agenda.source_rules(
        result,
        {"locator": "source.py", "text": source, "start_line": 1},
        ["ref"],
        {"source_window_complete": True},
    )
    return result


def test_sealed_rename_guard_and_missing_coverage_transformations() -> None:
    original = "def producer(value):\n    return value\ndef consumer():\n    return producer()\n"
    positive = cards(original)
    renamed = cards(
        "def unrelated():\n    return 1\n"
        "def request():\n    return supply()\n"
        "def supply(value):\n    return value\n"
    )
    assert (
        positive.hypotheses[0].mechanical[0].proposition.property
        == renamed.hypotheses[0].mechanical[0].proposition.property
    )
    changed = cards(
        original.replace(
            "    return producer()", "    if False:\n        return producer()\n    return None"
        )
    )
    assert changed.hypotheses[0].interpretation.status == "contradicted"
    assert changed.hypotheses[0].mechanical[-1].outcome == "refuted"
    assert changed.hypotheses[0].mechanical[-1].proposition.predicate == "guard_refutes_path"
    removed = cards("def consumer(registry):\n    return registry['producer']()\n")
    assert removed.hypotheses == []


def test_normalized_probe_deduplication_and_high_degree_question_yield() -> None:
    current = state()
    Agenda.add(
        current, "reachability", "trace_flow", {"keys": ["hub"]}, frontier="hub", discriminator=3
    )
    Agenda.add(
        current,
        "reachability",
        "trace_flow",
        {"keys": ["hub"], "view": "relationships", "depth": 1, "direction": "both", "limit": 25},
        frontier="hub",
        discriminator=3,
    )
    assert len(current.agenda) == 1
    Agenda.add(current, "change", "read_file", {"locator": "source.py"}, discriminator=3)
    current.last_frontier, current.frontier_pages = "hub", 2
    chosen = Agenda.next(current)
    assert chosen is not None and chosen.question == "change"


def test_equal_actions_are_explored_in_the_same_order_for_every_snapshot() -> None:
    def order() -> list[object]:
        current = state()  # a new random snapshot id each time
        for index in range(12):
            Agenda.graph(current, "trace_flow", f"symbol:{index}")
        chosen: list[object] = []
        while action := Agenda.next(current):
            chosen.append((action.arguments["keys"], action.arguments["direction"]))
        return chosen

    first = order()
    assert len(first) == 24
    assert all(order() == first for _ in range(3))


def test_provider_schema_has_closed_native_variants_and_no_unavailable_execution() -> None:
    from buildlens.application.investigations import proposal_schema

    schema = proposal_schema()
    variants = schema["$defs"]["ProbeProposal"]["anyOf"]
    assert len(variants) == 9
    assert "run_test" not in {item["properties"]["tool"]["enum"][0] for item in variants}
    for variant in variants:
        assert variant["additionalProperties"] is False
        arguments = variant["properties"]["arguments"]
        assert arguments["additionalProperties"] is False
        assert set(arguments["required"]) == set(arguments["properties"])
        if variant["properties"]["tool"]["enum"] == ["analyze_impact"]:
            assert "hypothesis" not in arguments["properties"]["mode"]["enum"]
