"""Deterministic seed and follow-up acquisition with one shared run budget."""

from pathlib import PurePosixPath
from re import finditer
from typing import cast

from buildlens.application.plan_state import PlanState
from buildlens.application.tools import ConfirmedImpact, Dispatcher, Scope, ToolError, Work
from buildlens.domain.planning import Intent
from buildlens.domain.source import digest
from buildlens.domain.tools import Json, Result

_QUESTION_WORDS = frozenset(
    {
        "a",
        "an",
        "and",
        "are",
        "as",
        "at",
        "be",
        "by",
        "can",
        "change",
        "during",
        "existing",
        "for",
        "from",
        "how",
        "implement",
        "improve",
        "in",
        "into",
        "is",
        "it",
        "maintain",
        "make",
        "of",
        "on",
        "or",
        "our",
        "preserve",
        "should",
        "so",
        "that",
        "the",
        "this",
        "to",
        "update",
        "use",
        "we",
        "with",
        "without",
    }
)


def _query_terms(intent: Intent) -> list[str]:
    """Probe anchors separately because lexical queries require all terms within a field."""
    candidates = [*intent.symbols]
    for text in [
        *(item.text for item in [*intent.constraints, *intent.requirements] if item.hard),
        intent.objective,
    ]:
        for match in finditer(r"[A-Za-z_][A-Za-z0-9_]{2,63}", text):
            token = match[0]
            if token.lower() not in _QUESTION_WORDS:
                candidates.append(token)
    return list(dict.fromkeys(candidates))[:5]


class Acquisition:
    def __init__(
        self,
        dispatcher: Dispatcher,
        *,
        invocation_limit: int,
        projected_limit: int,
        source_limit: int,
    ) -> None:
        self.dispatcher = dispatcher
        self.invocation_limit = invocation_limit
        self.projected_limit = projected_limit
        self.source_limit = source_limit

    def invoke(
        self,
        state: PlanState,
        name: str,
        args: Json,
        work: Work,
        *,
        confirmed: ConfirmedImpact | None = None,
        candidate: Json | None = None,
    ) -> Result | None:
        if (
            state.invocations >= self.invocation_limit
            or state.projected_bytes >= self.projected_limit
            or state.source_bytes >= self.source_limit
        ):
            state.gaps.append("PLAN_ACQUISITION_BUDGET")
            return None
        if work.remaining() < 0.2:
            state.gaps.append("PLAN_ACQUISITION_DEADLINE")
            return None
        key = digest([name, args])
        if any(recipe["key"] == key for recipe in state.recipes):
            return None
        scope = Scope(state.project, state.intent.snapshot_id, "plan", purpose="engineering_plan")
        work = Work(
            work.expires, work.cancelled, self.source_limit - state.source_bytes, work.ledger
        )
        result = self.dispatcher.invoke(scope, name, args, work, confirmed=confirmed)
        receipt = result.receipt
        if result.disclosure is not None:
            state.disclosures[str(receipt.invocation_id)] = result.disclosure
        state.invocations += 1
        state.receipts.append(receipt.invocation_id)
        if receipt.integrity_digest:
            state.receipt_digests[receipt.invocation_id] = receipt.integrity_digest
        state.projected_bytes += receipt.result_bytes
        state.source_bytes += receipt.source_bytes
        state.gaps.extend(receipt.gaps)
        if receipt.code:
            state.gaps.append(f"{name.upper()}:{receipt.code}")
        if result.data is None:
            return result
        if state.projected_bytes > self.projected_limit:
            state.gaps.append("PLAN_PROJECTED_EVIDENCE_LIMIT")
            return None
        dependencies = receipt.authority.get("dependencies")
        if isinstance(dependencies, dict):
            for dependency, value in dependencies.items():
                if dependency in state.authority and state.authority[dependency] != value:
                    raise ToolError("PLAN_AUTHORITY_CHANGED", "conflict")
                state.authority[dependency] = value
        ids = []
        for evidence in receipt.evidence:
            identifier = (
                "e-"
                + digest(
                    [
                        evidence.kind,
                        evidence.key,
                        evidence.digest,
                        evidence.authority,
                        str(scope.snapshot),
                    ]
                )[:20]
            )
            ids.append(identifier)
            if any(item["id"] == identifier for item in state.evidence):
                continue
            state.evidence.append(
                {
                    **evidence.model_dump(mode="json"),
                    "id": identifier,
                    "tool": name,
                    "receipt": str(receipt.invocation_id),
                }
            )
        data = result.data
        projection: Json = {
            "tool": name,
            "evidence_ids": ids,
            "gaps": receipt.gaps,
            "receipt": str(receipt.invocation_id),
        }
        if name in {"query_architecture", "trace_flow"}:
            projection.update(
                {key: data[key] for key in ("nodes", "relationships", "rules", "frontier")}
            )
        elif name == "analyze_impact":
            projection.update(data)
            projection.update(candidate or {})
        elif name == "inspect_entity":
            projection["entity"] = data["entity"]
            projection["relationships"] = data["relationships"]
            projection["facts"] = data["facts"]
            projection["cursors"] = data["cursors"]
        elif name == "retrieve_knowledge":
            projection["matches"] = [
                {key: value for key, value in row.items() if key != "text"}
                for row in cast(list[Json], data["items"])
            ]
        if len(projection) > 4:
            projection["authority"] = receipt.authority
            if name in {"query_architecture", "trace_flow", "inspect_entity"}:
                projection["query"] = args
            state.analysis.append(projection)
        state.recipes.append(
            {
                "key": key,
                "name": name,
                "args": args,
                "digest": receipt.result_digest,
                "receipt": str(receipt.invocation_id),
            }
        )
        return result

    def prepare(self, state: PlanState, work: Work) -> None:
        intent = state.intent
        locators = list(dict.fromkeys(intent.locators))
        inventory: list[Json] = []
        probes = _query_terms(intent)
        if not locators:
            found = self.invoke(state, "list_files", {"limit": 60}, work)
            if found is None or found.data is None:
                state.gaps.append("SNAPSHOT_INVENTORY_UNAVAILABLE")
            else:
                inventory = cast(list[Json], found.data["items"])
        for locator in locators[:3]:
            self.invoke(state, "read_file", {"locator": locator, "lines": 48}, work)
        for symbol in intent.symbols[:4]:
            found = self.invoke(state, "search_symbols", {"name": symbol, "limit": 8}, work)
            if found and found.data:
                rows = cast(list[Json], found.data["items"])
                if len(rows) == 1 and rows[0].get("locator"):
                    locators.append(str(rows[0]["locator"]))
                elif len(rows) > 1:
                    state.gaps.append("AMBIGUOUS_SYMBOL")
        scoped_questions = [
            item.text[:256] for item in [*intent.constraints, *intent.requirements] if item.hard
        ]
        queries = [intent.objective[:512], *scoped_questions[:3], *probes[:3]]
        if len(scoped_questions) > 3:
            state.gaps.append("HARD_REQUIREMENT_QUERY_LIMIT")
        matched: dict[str, int] = {}
        for query in dict.fromkeys(queries):
            found = self.invoke(
                state,
                "retrieve_knowledge",
                {
                    "query": query,
                    "limit": 6,
                    "mode": intent.retrieval_mode,
                    "ranking": intent.ranking,
                },
                work,
            )
            if (
                found
                and found.data is None
                and (intent.retrieval_mode != "lexical" or intent.ranking != "retrieval_order")
            ):
                state.gaps.append("RETRIEVAL_LEXICAL_FALLBACK")
                found = self.invoke(state, "retrieve_knowledge", {"query": query, "limit": 6}, work)
            if found and found.data:
                hit_locators = list(
                    dict.fromkeys(
                        str(item["locator"])
                        for item in cast(list[Json], found.data["items"])
                        if item.get("locator")
                    )
                )
                for rank, locator in enumerate(hit_locators[:4]):
                    matched[locator] = matched.get(locator, 0) + 4 - rank
        locators.extend(sorted(matched, key=lambda item: (-matched[item], item))[:5])
        if not locators:
            words = {term.casefold() for term in probes}
            for item in inventory:
                locator = str(item["locator"])
                parts = PurePosixPath(locator)
                path_tokens = {token.casefold() for token in [*parts.parts[:-1], parts.stem]}
                if words & path_tokens:
                    locators.append(locator)
            if locators:
                state.gaps.append("ANALYTICAL_SEEDS_FROM_FILENAME_MATCHES")
        anchors = ["locator:" + value for value in list(dict.fromkeys(locators))[:6]]
        if anchors:
            self.invoke(
                state,
                "query_architecture",
                {"keys": anchors, "view": "dependencies", "limit": 8},
                work,
            )
            self.invoke(
                state,
                "query_architecture",
                {"keys": anchors, "view": "rules", "limit": 8},
                work,
            )
            self.invoke(
                state,
                "query_architecture",
                {"keys": anchors, "view": "api", "limit": 8},
                work,
            )
            self.invoke(
                state,
                "trace_flow",
                {"keys": anchors, "view": "relationships", "limit": 8},
                work,
            )
        else:
            state.gaps.append("NO_RESOLVED_ANALYTICAL_ANCHORS")
        catalog_entities = list(
            dict.fromkeys(
                str(node["entity"])
                for observation in state.analysis
                if observation["tool"] == "query_architecture"
                for node in cast(list[Json], observation.get("nodes", []))
                if node.get("entity") and node.get("locator") in locators[:6]
            )
        )
        for entity in catalog_entities[:2]:
            self.invoke(state, "inspect_entity", {"key": entity, "limit": 8}, work)
        for report in intent.retained_impact_reports:
            self.invoke(state, "analyze_impact", {"mode": "retained", "report": report}, work)
        # An indexed entity analysis supplies baseline exposure, independent of hypotheses.
        for item in state.analysis:
            if item["tool"] != "trace_flow":
                continue
            seeds = [
                node
                for node in cast(list[Json], item.get("nodes", []))
                if node.get("kind") in {"scope", "api_endpoint"}
            ]
            for node in seeds[:2]:
                self.invoke(
                    state,
                    "analyze_impact",
                    {"mode": "entity", "entity": node["key"]},
                    work,
                )
            break

    def supplement(self, state: PlanState, work: Work) -> None:
        if state.supplemental_done:
            return
        state.supplemental_done = True
        reasons = {"constraint": 0, "irreversible_decision": 1, "verification": 2}
        requested = sorted(
            state.draft.followups,
            key=lambda item: (
                reasons[item.reason],
                item.requirement or "",
                item.target,
            ),
        )
        requirements = {item.id for item in [*state.intent.requirements, *state.intent.constraints]}
        for followup in requested[:3]:
            if followup.requirement and followup.requirement not in requirements:
                state.gaps.append("FOLLOWUP_REQUIREMENT_UNRESOLVED")
                continue
            if followup.kind == "retrieval":
                self.invoke(
                    state, "retrieve_knowledge", {"query": followup.target, "limit": 5}, work
                )
            else:
                self.invoke(
                    state,
                    "query_architecture" if followup.kind == "architecture" else "trace_flow",
                    {"keys": [followup.target], "limit": 8},
                    work,
                )
