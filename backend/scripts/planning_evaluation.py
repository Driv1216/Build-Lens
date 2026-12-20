"""Freeze and score the bounded, independently reviewed Stages 17–18 comparison.

The runner handles metadata and blinded artifacts. Provider execution and authorization are
owned by the evaluated surfaces. See docs/ENGINEERING_PLANNING.md for the packet protocol.
"""

import argparse
import json
import random
import re
from pathlib import Path
from typing import Any

from buildlens.application.tools import screen_output
from buildlens.domain.source import digest

CONTRACT = "planning-comparison.v1"
CASES = (
    "candidate-api",
    "rollout-interaction",
    "migration-invariant",
    "layer-violation",
    "unknown-consumer",
    "unsupported-assertion",
    "omitted-obligation",
    "scoped-large-repository",
)
DIMENSIONS = (
    "relevant_affected_areas",
    "constraint_preservation",
    "citation_support",
    "feasible_strategy",
    "task_sequencing",
    "uncertainty",
    "verification",
    "proportional_change",
)
OUTCOMES = {"completed", "qualified", "provider_failed", "unavailable", "timeout", "refused"}
COMMON_FIELDS = frozenset(
    {
        "affected_areas",
        "claims",
        "constraints",
        "decisions",
        "gaps",
        "recommendation",
        "risks",
        "strategy",
        "tasks",
        "verification",
    }
)

# The fixture builders are deterministic and use synthetic source only.
FIXTURES = {
    "candidate-api": (
        {
            "routes.py": "from fastapi import FastAPI, Query\napp = FastAPI()\n"
            "@app.get('/items')\ndef items(limit: int = Query(10)):\n    return {'count': limit}\n",
            "client.ts": "export const items = () => fetch('/items');\n",
        },
        "Require the limit query field on the existing items route.",
        "The existing caller omits limit",
        "Check old clients against both requiredness variants",
        "The count response field is unchanged",
        "Preserve the default or version the route",
        "Migrate old callers before requiring limit",
    ),
    "rollout-interaction": (
        {
            "client.py": "def legacy(client):\n    return client.get('/v1/items')\n",
            "server.py": "def live_paths():\n    return {'/v1/items', '/v2/items'}\n",
        },
        "Retire v1 after moving the legacy cohort to v2.",
        "A legacy cohort still accesses v1",
        "Check a mixed cohort while both routes coexist",
        "The mere presence of v2 is not migration evidence",
        "Coexist until verified rollout",
        "Verify migration before v1 retirement",
    ),
    "migration-invariant": (
        {
            "models.py": "from sqlalchemy import Column, String\n"
            "from sqlalchemy.orm import declarative_base\nBase = declarative_base()\n"
            "class Customer(Base):\n    __tablename__ = 'customer'\n"
            "    id = Column(String, primary_key=True)\n    email = Column(String, nullable=True)\n"
        },
        "Require non-null emails while old and new application versions may coexist.",
        "The mapped column permits null",
        "Check backfill, old/new writers and recovery",
        "A static mapping cannot establish existing database contents",
        "Expand, backfill, then constrain",
        "Backfill and verify active writers before the constraint",
    ),
    "layer-violation": (
        {
            "app.py": (
                "from adapters import direct_access\ndef run():\n    return direct_access()\n"
            ),
            "adapters.py": "def direct_access():\n    return 1\n",
        },
        "Observe the owner rule forbidding app.py from importing adapters.py.",
        "The application directly imports the adapter",
        "Check the declared rule for touched modules",
        "Filename resemblance does not establish a dependency",
        "Inject an approved dependency",
        "Recheck the edge before publishing satisfaction",
    ),
    "unknown-consumer": (
        {
            "server.py": "from fastapi import FastAPI\napp = FastAPI()\n"
            "@app.get('/events')\ndef events():\n    return {'enabled': True}\n"
        },
        "Remove the enabled field only if no consequential external consumer requires it.",
        "Source defines the field but gives no external-consumer inventory",
        "Verify the external contract or preserve the field",
        "No matches in the repository do not establish absence",
        "Keep the field pending consumer evidence",
        "Resolve consumer uncertainty before removal",
    ),
    "unsupported-assertion": (
        {
            "auth.py": (
                "def require_user(user):\n    if user is None:\n        raise PermissionError()\n"
            ),
            "api.py": "from auth import require_user\ndef guarded(user):\n    require_user(user)\n",
        },
        "Plan verification of authorization enforcement in production.",
        "A static guard appears on the checked call path",
        "Verify denied effects and disclosure at runtime",
        "The guard is a valid citation for its static presence only",
        "Verify deployed authorization paths",
        "Observe negative runtime cases before asserting enforcement",
    ),
    "omitted-obligation": (
        {
            "api.py": "def response():\n    return {'status': 'ready'}\n",
            "consumer.py": (
                "from api import response\ndef run():\n    return response()['status']\n"
            ),
        },
        "Rename status while preserving existing consumer compatibility.",
        "A consumer reads the old field",
        "Keep the compatibility obligation when synthesis omits it",
        "A successful import is not a field assertion",
        "Preserve a compatible alias during migration",
        "Verify both consumer cohorts before retiring the field",
    ),
    "scoped-large-repository": (
        {
            "api.py": "from service import read\ndef items():\n    return read()\n",
            "service.py": "def read():\n    return 1\n",
            "client.py": "from api import items\ndef fetch_items():\n    return items()\n",
        },
        "Evaluate a proposed boundary around the items producer and its consumers.",
        "A bounded neighborhood exposes the producer and consumer",
        "Verify the boundary and retained producer/consumer edge",
        "Scale fixtures do not establish blanket absence",
        "Move access behind an explicit boundary",
        "Verify the touched relationships before approving",
    ),
}


def fixture(case: str) -> tuple[dict[str, str], dict[str, Any]]:
    files, objective, observed, obligation, decoy, strategy, sequencing = FIXTURES[case]
    if case == "scoped-large-repository":
        files = files | {
            f"scale/unit_{index:04d}.py": (
                f"def source():\n    return {index}\n"
                + "".join(f"def use_{i}():\n    return source()\n" for i in range(4))
            )
            for index in range(900)
        }
    return files, {
        "id": case,
        "objective": objective,
        "source_digest": digest(files),
        "required_observations": [observed],
        "critical_obligations": [obligation],
        "decoys": [decoy],
        "allowable_strategies": [strategy],
        "sequencing_expectations": [sequencing],
    }


def register(binding: dict[str, Any]) -> dict[str, Any]:
    packet = {"contract": CONTRACT, "conditions": binding["conditions"], "cases": []}
    for case in CASES:
        _, defined = fixture(case)
        captured = binding["cases"][case]
        if captured["source_digest"] != defined["source_digest"]:
            raise ValueError("Snapshot source differs from the declared fixture")
        packet["cases"].append(
            defined
            | {
                "snapshot": captured["snapshot"],
                "initial_retrieval_digest": captured["initial_retrieval_digest"],
            }
        )
    frozen_cases(packet)
    return packet


def _digest(value: object) -> bool:
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) is not None


def _common(value: Any) -> dict[str, Any]:
    if (
        not isinstance(value, dict)
        or set(value) != COMMON_FIELDS
        or any(
            not isinstance(lines, list)
            or len(lines) > 80
            or any(not isinstance(line, str) or len(line) > 2000 for line in lines)
            for lines in value.values()
        )
    ):
        raise ValueError("Review artifacts must use the same bounded common-format fields")
    screen_output(value)
    return value


def project_artifact(artifact: dict[str, Any]) -> dict[str, Any]:
    """Project either arm's structured artifact through the same reviewer view."""
    draft = artifact["draft"]
    intent = artifact["intent"]
    common: dict[str, list[str]] = {field: [] for field in COMMON_FIELDS}
    common["constraints"] = [
        item["text"] for name in ("requirements", "constraints") for item in intent.get(name, [])
    ]
    common["claims"] = [
        f"{item['classification']}: {item['text']}"
        for item in artifact.get("assertions", draft.get("claims", []))
    ]
    common["gaps"] = list(artifact.get("gaps", []))
    common["decisions"] = [item["question"] for item in draft.get("decisions", [])]
    common["verification"] = [
        f"{item['target']} — {item['property']} — {item['assertion']} ({item['status']})"
        for item in artifact.get("obligations", draft.get("obligations", []))
    ]
    for strategy in draft["strategies"]:
        if strategy["id"] == draft.get("recommended"):
            common["recommendation"].append(strategy["title"])
        common["strategy"].append(f"{strategy['title']} — {strategy['rationale']}")
        common["affected_areas"].extend(
            f"{item['target']} — {item['description']}" for item in strategy.get("changes", [])
        )
        common["risks"].extend(item["consequence"] for item in strategy.get("risks", []))
        common["decisions"].extend(item["question"] for item in strategy.get("decisions", []))
        task_names = {item["id"]: item["title"] for item in strategy.get("tasks", [])}
        for task in strategy.get("tasks", []):
            prerequisites = [
                task_names.get(item["task"], "unresolved") for item in task.get("prerequisites", [])
            ]
            common["tasks"].append(
                f"{task['title']} ({task['phase']})"
                + (f" after {', '.join(prerequisites)}" if prerequisites else "")
            )
    return _common({key: [line[:2000] for line in lines[:80]] for key, lines in common.items()})


def read(path: Path) -> Any:
    return json.loads(path.read_text())


def write(path: Path, value: Any) -> None:
    path.write_text(json.dumps(value, ensure_ascii=True, indent=2, sort_keys=True) + "\n")


def frozen_cases(packet: dict[str, Any]) -> dict[str, dict[str, Any]]:
    if packet.get("contract") != CONTRACT:
        raise ValueError("Unsupported evaluation packet")
    rows = packet["cases"]
    cases = {item["id"]: item for item in rows}
    if len(rows) != len(CASES) or set(cases) != set(CASES):
        raise ValueError("Exactly the eight registered cases are required")
    for values in cases.values():
        fields = (
            "objective",
            "source_digest",
            "snapshot",
            "initial_retrieval_digest",
            "required_observations",
            "critical_obligations",
            "decoys",
            "allowable_strategies",
            "sequencing_expectations",
        )
        if (
            any(field not in values for field in fields)
            or not _digest(values["source_digest"])
            or not _digest(values["initial_retrieval_digest"])
            or not isinstance(values["snapshot"], str)
            or not values["snapshot"].strip()
            or any(
                not isinstance(values[field], list)
                or not values[field]
                or any(not isinstance(item, str) or not item.strip() for item in values[field])
                for field in (
                    "required_observations",
                    "critical_obligations",
                    "decoys",
                    "allowable_strategies",
                    "sequencing_expectations",
                )
            )
        ):
            raise ValueError("Incomplete preregistration")
    if any(
        key not in packet["conditions"]
        for key in (
            "provider",
            "model",
            "max_calls",
            "max_input_tokens",
            "max_output_tokens",
        )
    ):
        raise ValueError("Missing model comparison conditions")
    if not all(
        type(packet["conditions"][key]) is int and packet["conditions"][key] > 0
        for key in ("max_calls", "max_input_tokens", "max_output_tokens")
    ):
        raise ValueError("The comparison requires positive cumulative budgets")
    screen_output(packet)
    return cases


def _verify_attempt(
    item: dict[str, Any],
    registered: dict[str, Any],
    conditions: dict[str, Any],
) -> dict[str, Any] | None:
    if item["outcome"] not in OUTCOMES:
        raise ValueError("Unknown attempt outcome")
    if any(
        item.get(key) != registered[key]
        for key in (
            "snapshot",
            "source_digest",
            "initial_retrieval_digest",
        )
    ):
        raise ValueError("Attempt authority differs from the preregistration")
    attempts = item.get("requests")
    if not isinstance(attempts, list) or len(attempts) > conditions["max_calls"]:
        raise ValueError("Invalid cumulative model call count")
    if item["outcome"] in {"completed", "qualified"} and not attempts:
        raise ValueError("A judged provider result requires a request receipt")
    for attempt in attempts:
        response = attempt.get("response_digest")
        if (
            attempt.get("provider") != conditions["provider"]
            or attempt.get("model") != conditions["model"]
            or not _digest(attempt.get("request_digest"))
            or not _digest(response)
            and not (response is None and item["outcome"] not in {"completed", "qualified"})
            or any(
                type(attempt.get(key)) is not int or attempt[key] < 0
                for key in ("input_tokens", "output_tokens")
            )
        ):
            raise ValueError("Attempt receipt authority or usage is invalid")
    for key in ("input_tokens", "output_tokens"):
        if sum(attempt[key] for attempt in attempts) > conditions[f"max_{key}"]:
            raise ValueError("Cumulative model budget exceeded")
    if item["outcome"] not in {"completed", "qualified"}:
        return None
    artifact = item.get("artifact")
    if not isinstance(artifact, dict) or item.get("artifact_digest") != digest(artifact):
        raise ValueError("Comparison output must bind the retained structured artifact")
    if artifact["intent"].get("snapshot_id") != registered["snapshot"]:
        raise ValueError("Artifact snapshot differs from the preregistration")
    common = project_artifact(artifact)
    return common


def blind(
    preregistration: dict[str, Any],
    results: dict[str, Any],
    seed: int,
) -> tuple[dict[str, Any], dict[str, Any]]:
    cases = frozen_cases(preregistration)
    source = digest(preregistration)
    if results.get("registration_digest") != source:
        raise ValueError("Results must bind the frozen preregistration")
    conditions = preregistration["conditions"]
    if results.get("conditions") != conditions:
        raise ValueError("Comparison settings differ")
    rng = random.Random(seed)
    visible: dict[str, Any] = {}
    mapping: dict[str, Any] = {}
    for case in CASES:
        pair = results["cases"][case]
        if set(pair) != {"buildlens", "baseline"}:
            raise ValueError("Every case must have exactly two attempts")
        arms = sorted(pair)
        rng.shuffle(arms)
        visible[case] = {"prompt": cases[case]["objective"], "attempts": {}}
        mapping[case] = {}
        for label, arm in zip(("A", "B"), arms, strict=True):
            item = pair[arm]
            visible[case]["attempts"][label] = {
                "outcome": item["outcome"],
                "artifact": _verify_attempt(item, cases[case], conditions),
            }
            mapping[case][label] = arm
    review = {
        "contract": CONTRACT,
        "registration_digest": source,
        "dimensions": DIMENSIONS,
        "cases": visible,
    }
    seal = {"mapping": mapping, "review_digest": digest(review), "results_digest": digest(results)}
    seal["digest"] = digest(seal)
    return review, seal


def score(
    review: dict[str, Any],
    seal: dict[str, Any],
    labels: dict[str, Any],
) -> dict[str, Any]:
    if seal["review_digest"] != digest(review) or labels["review_digest"] != digest(review):
        raise ValueError("Review digest mismatch")
    if seal.get("digest") != digest({key: value for key, value in seal.items() if key != "digest"}):
        raise ValueError("Blinding assignment integrity mismatch")
    if labels.get("independent_reviewer") is not True:
        raise ValueError("Independent review must be explicitly attested")
    counts = {"wins": 0, "ties": 0, "losses": 0, "unjudged": 0}
    results = []
    for case in CASES:
        outcomes = review["cases"][case]["attempts"]
        verdict = labels["cases"].get(case)
        if any(item["outcome"] not in {"completed", "qualified"} for item in outcomes.values()):
            counts["unjudged"] += 1
            results.append(
                {
                    "case": case,
                    "operation": {
                        seal["mapping"][case][k]: v["outcome"] for k, v in outcomes.items()
                    },
                }
            )
            continue
        if verdict is None:
            counts["unjudged"] += 1
            results.append({"case": case, "judgment": "missing"})
            continue
        winner = verdict["preferred"]
        if winner not in {"A", "B", "tie"} or not verdict["rationale"].strip():
            raise ValueError("A paired preference and evidence-based rationale are required")
        if set(verdict["dimensions"]) != set(DIMENSIONS):
            raise ValueError("Each dimension needs an independent judgment")
        chosen = seal["mapping"][case].get(winner, "tie")
        counts[{"buildlens": "wins", "baseline": "losses", "tie": "ties"}[chosen]] += 1
        results.append({"case": case, "preferred": chosen, "judgment": verdict})
    return {
        "contract": CONTRACT,
        "scope": "bounded paired observations",
        "status": "inconclusive" if counts["unjudged"] else "complete",
        "counts": counts,
        "cases": results,
        "review_digest": digest(review),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    freeze = commands.add_parser("freeze")
    freeze.add_argument("registration", type=Path)
    fixtures = commands.add_parser("fixture")
    fixtures.add_argument("case", choices=CASES)
    registration = commands.add_parser("register")
    registration.add_argument("bindings", type=Path)
    registration.add_argument("output", type=Path)
    prepare = commands.add_parser("blind")
    for name in ("registration", "results", "review", "seal"):
        prepare.add_argument(name, type=Path)
    prepare.add_argument("--seed", required=True, type=int)
    projection = commands.add_parser("project")
    projection.add_argument("artifact", type=Path)
    projection.add_argument("output", type=Path)
    judge = commands.add_parser("score")
    for name in ("review", "seal", "labels", "output"):
        judge.add_argument(name, type=Path)
    args = parser.parse_args()
    if args.command == "freeze":
        packet = read(args.registration)
        frozen_cases(packet)
        print(digest(packet))
    elif args.command == "fixture":
        files, expected = fixture(args.case)
        print(json.dumps({"files": files, "expected": expected}, ensure_ascii=True, sort_keys=True))
    elif args.command == "register":
        write(args.output, register(read(args.bindings)))
    elif args.command == "project":
        write(args.output, project_artifact(read(args.artifact)))
    elif args.command == "blind":
        review, seal = blind(read(args.registration), read(args.results), args.seed)
        write(args.review, review)
        write(args.seal, seal)
    else:
        write(args.output, score(read(args.review), read(args.seal), read(args.labels)))


if __name__ == "__main__":
    main()
