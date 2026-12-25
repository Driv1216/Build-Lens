"""Deterministic evidence agenda and a reducer that accepts only native rule results."""

import ast
import re
from typing import Literal, cast

from pydantic import ValidationError

from buildlens.application.outbound_gate import canonical_json
from buildlens.application.tool_policy import Disclosure, combine
from buildlens.application.tools import ToolError, Work, screen_output
from buildlens.domain.investigation import (
    Action,
    Assessment,
    Checkpoint,
    EvidenceReference,
    Hypothesis,
    Interpretation,
    Proposal,
    Proposition,
    Question,
    Report,
    ToolName,
)
from buildlens.domain.source import digest
from buildlens.domain.tools import (
    ArchitectureArgs,
    EntityArgs,
    Evidence,
    FlowArgs,
    ImpactArgs,
    InventoryArgs,
    Json,
    ReadArgs,
    Result,
    RetrieveArgs,
    SymbolArgs,
    TextArgs,
)

ARGUMENTS = {
    "list_files": InventoryArgs,
    "read_file": ReadArgs,
    "search_text": TextArgs,
    "search_symbols": SymbolArgs,
    "retrieve_knowledge": RetrieveArgs,
    "inspect_entity": EntityArgs,
    "query_architecture": ArchitectureArgs,
    "trace_flow": FlowArgs,
    "analyze_impact": ImpactArgs,
}


class Agenda:
    @staticmethod
    def add(
        state: Checkpoint,
        question: str,
        tool: ToolName,
        args: Json,
        *,
        strength: int = 2,
        discriminator: int = 2,
        frontier: str | None = None,
        origin: Literal["agenda", "model"] = "agenda",
    ) -> None:
        try:
            args = ARGUMENTS[tool].model_validate(args).model_dump(mode="json")
            screen_output(args)
        except (ValidationError, ToolError):
            state.limits.append("PROPOSED_PROBE_ARGUMENTS_NOT_ADMITTED")
            return
        scope = str(state.intent.snapshot_id)
        key = digest([tool, args, scope, state.authorities])
        if key in state.attempted or any(item.id == key for item in state.agenda):
            return
        if len(state.agenda) >= 128:
            state.limits.append("AGENDA_FRONTIER_LIMIT")
            return
        state.agenda.append(
            Action(
                id=key,
                question=question,
                tool=tool,
                arguments=args,
                snapshot=state.intent.snapshot_id,
                strength=strength,
                discriminator=discriminator,
                frontier=frontier,
                origin=origin,
            )
        )

    @classmethod
    def seed(cls, state: Checkpoint) -> None:
        intent = state.intent
        state.questions = [
            Question(
                id="location",
                kind="location",
                text="Which admitted declarations and source windows match the objective?",
            ),
            Question(
                id="reachability",
                kind="reachability",
                text="Which modeled producers, consumers and effects bear on the symptom?",
            ),
            Question(
                id="observation",
                kind="missing_observation",
                text="Which runtime observation could distinguish the surviving explanations?",
                limits=["NO_EXECUTION_CAPABILITY"],
            ),
        ]
        if intent.baseline_id:
            state.questions.append(
                Question(
                    id="change",
                    kind="change",
                    text="Which scoped properties changed across the selected snapshots?",
                )
            )
        if re.search(
            r"\b(invariant|ownership|owner|lifetime|cleanup|close|release)\b", intent.question, re.I
        ):
            state.questions.append(
                Question(
                    id="invariant",
                    kind="invariant",
                    text=(
                        "Which modeled ownership conditions have a witness or unresolved coverage?"
                    ),
                )
            )
        for locator in intent.locators:
            cls.discovered(state, locator)
        for key in intent.flow_keys:
            cls.graph(state, "trace_flow", key, anchored=True)
        for key in intent.architecture_keys:
            cls.graph(state, "query_architecture", key, anchored=True)
        terms = list(intent.identifiers)
        named = [
            a or b
            for a, b in re.findall(
                r"`([\w.]+)`|\b([A-Za-z_]\w*_[\w_]+|[A-Z][a-z]+[A-Z]\w*)\b", intent.question
            )
        ]
        for term in dict.fromkeys([*terms, *named]):
            cls.add(
                state,
                "location",
                "search_symbols",
                {"name": term[:128], "limit": 8, "exact": True},
                discriminator=3,
            )
        cls.add(
            state,
            "location",
            "retrieve_knowledge",
            {"query": intent.question[:512], "mode": "lexical", "limit": 6},
            discriminator=1,
        )
        if (
            not intent.locators
            and not intent.identifiers
            and not named
            and not intent.flow_keys
            and not intent.architecture_keys
        ):
            words = re.findall(r"\b[A-Za-z_]\w{3,}\b", intent.question)
            stop = {
                "what",
                "where",
                "which",
                "does",
                "this",
                "that",
                "with",
                "from",
                "when",
                "after",
                "before",
                "why",
                "there",
                "have",
                "should",
            }
            for term in [item for item in words if item.lower() not in stop][:2]:
                cls.add(state, "location", "search_symbols", {"name": term[:128], "limit": 6})
                cls.add(
                    state,
                    "location",
                    "search_text",
                    {"query": term[:128], "limit": 6, "max_files": 8},
                    discriminator=1,
                )
        cls.add(state, "location", "list_files", {"limit": 12}, discriminator=0, strength=1)

    @classmethod
    def discovered(cls, state: Checkpoint, locator: str) -> None:
        cls.add(state, "location", "read_file", {"locator": locator, "lines": 100}, discriminator=3)
        cls.graph(state, "trace_flow", "locator:" + locator)
        cls.graph(state, "query_architecture", "locator:" + locator)
        if state.intent.baseline_id:
            cls.add(
                state,
                "change",
                "analyze_impact",
                {
                    "mode": "snapshots",
                    "baseline": str(state.intent.baseline_id),
                    "locators": [locator],
                },
                discriminator=3,
                strength=3,
            )

    @classmethod
    def graph(cls, state: Checkpoint, tool: ToolName, key: str, *, anchored: bool = False) -> None:
        for direction in ("in", "out"):
            args: Json = {"keys": [key], "direction": direction, "depth": 1, "limit": 8}
            if tool == "trace_flow":
                args["view"] = "relationships"
            cls.add(state, "reachability", tool, args, frontier=tool + ":" + key + ":" + direction)

    @staticmethod
    def _spread(action: Action) -> str:
        """Order equally ranked actions by what they ask, not by generated ids.

        An action's id contains the snapshot id. Breaking ties with it explored identical code
        differently after every snapshot, and a bounded run then reached different evidence.
        """
        generated = {"baseline", "cursor"}
        asked = {key: value for key, value in action.arguments.items() if key not in generated}
        return digest([action.tool, asked])

    @classmethod
    def next(cls, state: Checkpoint) -> Action | None:
        if not state.agenda:
            return None
        ranked = sorted(
            state.agenda,
            key=lambda item: (
                -item.discriminator,
                -item.strength,
                -item.relevance,
                item.cost,
                cls._spread(item),
            ),
        )
        selected = ranked[0]
        if state.frontier_pages >= 2 and selected.frontier == state.last_frontier:
            selected = next(
                (
                    item
                    for item in ranked
                    if item.question != selected.question
                    and item.discriminator >= selected.discriminator
                ),
                selected,
            )
        state.agenda.remove(selected)
        return selected

    @classmethod
    def accept(cls, state: Checkpoint, action: Action, result: Result, work: Work) -> None:
        receipt = result.receipt
        if action.frontier == state.last_frontier:
            state.frontier_pages += 1
        else:
            state.last_frontier, state.frontier_pages = action.frontier, 1
        state.attempted.append(action.id)
        if result.data is None:
            state.limits.append(receipt.code or "NATIVE_ACTION_UNAVAILABLE")
            if (
                receipt.code in {"TOOLS_BUSY", "NATIVE_SERVICE_BUSY", "NATIVE_DATABASE_UNAVAILABLE"}
                and action.retry == 0
            ):
                state.agenda.append(action.model_copy(update={"retry": 1}))
                state.attempted.remove(action.id)
            return
        if result.disclosure is None or receipt.integrity_digest is None:
            raise ToolError("INVESTIGATION_EVIDENCE_PROVENANCE_REQUIRED", "denied")
        data = result.data
        references: list[str] = []
        for handle in receipt.evidence:
            key = digest([handle.model_dump(mode="json"), str(action.snapshot)])[:24]
            references.append(key)
            if any(item.id == key for item in state.evidence):
                continue
            captured = cls._capture(handle, data, action.tool)
            if captured is not None:
                work.charge(retained_extract_bytes=len(canonical_json(captured)))
            reference = EvidenceReference(
                id=key,
                receipt=receipt.invocation_id,
                receipt_digest=receipt.integrity_digest,
                snapshot=action.snapshot,
                handle=handle,
                arguments=action.arguments,
                tool=action.tool,
                disclosure=result.disclosure,
                captured=captured,
                captured_digest=digest(captured) if captured else None,
                limits=[
                    *receipt.gaps,
                    *(
                        []
                        if captured is not None
                        else ["DECISIVE_CAPTURE_UNAVAILABLE_REPLAY_REQUIRED"]
                    ),
                ],
            )
            work.charge(projection_bytes=len(reference.model_dump_json().encode()))
            if handle.kind in {"flow_edge", "architecture_edge"}:
                work.charge(retained_edges=1)
            state.evidence.append(reference)
        state.limits.extend(receipt.gaps)
        question = next((item for item in state.questions if item.id == action.question), None)
        if question:
            question.evidence = list(dict.fromkeys([*question.evidence, *references]))
            if references:
                question.disposition = "bounded" if receipt.gaps else "resolved"
            elif question.disposition == "open" and receipt.gaps:
                question.disposition = "bounded"
            question.limits = sorted(set([*question.limits, *receipt.gaps]))
        if action.tool in {"search_symbols", "retrieve_knowledge", "search_text"}:
            for row in cast(list[Json], data.get("items", [])):
                if row.get("locator"):
                    cls.discovered(state, str(row["locator"]))
        if (
            action.tool == "retrieve_knowledge"
            and action.arguments.get("ranking") != "local_cross_encoder"
        ):
            matches = cast(list[Json], data.get("items", []))
            if not matches and action.arguments.get("mode") == "lexical":
                cls.add(
                    state,
                    action.question,
                    "retrieve_knowledge",
                    {**action.arguments, "mode": "semantic"},
                    discriminator=1,
                )
            elif len(matches) > 1 and action.question not in state.reranked_questions:
                state.reranked_questions.append(action.question)
                cls.add(
                    state,
                    action.question,
                    "retrieve_knowledge",
                    {**action.arguments, "ranking": "local_cross_encoder"},
                    discriminator=1,
                )
        if action.tool == "read_file":
            cls.source_rules(state, data, references, receipt.authority, work)
        if action.tool in {"trace_flow", "query_architecture"}:
            for continuation in cast(list[Json], data.get("continuations", [])):
                args = {
                    **action.arguments,
                    "keys": [continuation["node"]],
                    "direction": continuation["direction"],
                    "cursor": continuation,
                }
                cls.add(
                    state,
                    action.question,
                    action.tool,
                    args,
                    strength=action.strength,
                    discriminator=action.discriminator,
                    frontier=action.frontier,
                )
            for node in cast(list[Json], data.get("nodes", [])):
                if node.get("kind") not in {
                    "container",
                    "workspace",
                    "module",
                    "file",
                } and node.get("key") not in action.arguments.get("keys", []):
                    cls.graph(state, action.tool, str(node["key"]))
            for edge in cast(list[Json], data.get("relationships", [])):
                matching = [item for item in state.evidence if item.handle.key == edge.get("key")]
                if not matching:
                    continue
                ref = matching[0]
                assessment = Assessment(
                    rule="modeled-relation.v1",
                    proposition=Proposition(
                        predicate="native_witness",
                        subject=str(edge["source"]),
                        property=str(edge["kind"]),
                        scope={
                            "snapshot": str(action.snapshot),
                            "target": edge.get("target"),
                            "producer": receipt.authority.get("dependencies"),
                        },
                        condition=cast(list[str], edge.get("conditions", [])),
                    ),
                    outcome="established",
                    producer=str(receipt.authority.get("producer", "indexed-native")),
                    witnesses=[ref.id],
                    limits=[*receipt.gaps, "MODELED_RELATION_ONLY_NO_EXECUTION_VERDICT"],
                )
                cls.hypothesis(
                    state,
                    assessment,
                    (
                        f"The modeled {edge['kind']} relation is relevant "
                        "if its recorded conditions hold."
                    ),
                    "Confirm the runtime binding and conditions on the reported failing request.",
                )
        if action.tool == "analyze_impact":
            for finding in cast(list[Json], data.get("findings", [])):
                if not finding.get("witnesses") or not references:
                    continue
                consequence = str(finding.get("consequence", "modeled_consequence"))
                assessment = Assessment(
                    rule="stage16-finding.v1",
                    proposition=Proposition(
                        predicate="caller_omission"
                        if consequence == "missing_required_argument"
                        else "native_witness",
                        subject=str(finding.get("entity", "unknown")),
                        property=consequence,
                        scope={
                            "snapshots": list(state.authorities),
                            "locator": finding.get("locator"),
                            "report": data["report_digest"],
                        },
                        condition=sorted(
                            {
                                str(condition)
                                for witness in cast(list[Json], finding.get("witnesses", []))
                                for condition in cast(list[str], witness.get("conditions", []))
                            }
                        ),
                    ),
                    outcome="established",
                    producer=str(receipt.authority.get("impact_contract")),
                    witnesses=references,
                    limits=[
                        *receipt.gaps,
                        "CONDITIONAL_STATIC_MECHANISM_RUNTIME_CAUSALITY_UNRESOLVED",
                    ],
                )
                cls.hypothesis(
                    state,
                    assessment,
                    f"The native comparison identifies {consequence} for {finding.get('entity')}.",
                    (
                        "Check deployment timing, runtime values and alternate dispatch before "
                        "attributing the observed symptom."
                    ),
                )
        state.model_due = bool(state.intent.model_opt_in and state.evidence)

    @staticmethod
    def _capture(handle: Evidence, data: Json, tool: str) -> Json | None:
        candidate: Json | None = None
        if tool == "read_file":
            candidate = {
                key: data[key] for key in ("locator", "start_line", "end_line", "text", "digest")
            }
            if len(canonical_json(candidate)) > 4096:
                candidate["text"] = str(candidate["text"]).encode()[:2800].decode(errors="ignore")
                candidate["end_line"] = (
                    int(cast(int, candidate["start_line"]))
                    + len(str(candidate["text"]).splitlines())
                    - 1
                )
                candidate["capture_limit"] = "PARTIAL_SCREENED_SOURCE_WINDOW"
        elif tool == "analyze_impact":
            candidate = {
                "report_digest": data["report_digest"],
                "findings": cast(list[Json], data.get("findings", []))[:1],
                "changes": cast(list[Json], data.get("changes", []))[:1],
                "limit": "SELECTIVE_CAPTURE_RECOMPUTE_FOR_REVALIDATION",
            }
        elif handle.kind in {"flow_edge", "architecture_edge"}:
            candidate = next(
                (
                    item
                    for item in cast(list[Json], data.get("relationships", []))
                    if item.get("key") == handle.key
                ),
                None,
            )
        elif handle.observation:
            candidate = {"observation": handle.observation, "authority": handle.authority}
        if candidate is not None and len(canonical_json(candidate)) <= 4096:
            screen_output(candidate)
            return candidate
        return None

    @staticmethod
    def hypothesis(
        state: Checkpoint, assessment: Assessment, interpretation: str, gap: str
    ) -> None:
        key = digest(assessment.proposition.model_dump(mode="json"))[:24]
        if any(item.id == key for item in state.hypotheses) or len(state.hypotheses) >= 32:
            return
        state.hypotheses.append(
            Hypothesis(
                id=key,
                prediction=interpretation[:2000],
                refuter_or_gap=gap,
                mechanical=[assessment],
                interpretation=Interpretation(
                    attributed_to="native_agenda",
                    text=interpretation[:2000],
                    premises=assessment.witnesses,
                    alternatives=[gap],
                    status="supported_conditional",
                ),
            )
        )

    @staticmethod
    def source_reference(
        state: Checkpoint, refs: list[str], witness: Json, work: Work | None
    ) -> list[str]:
        base = next((item for item in state.evidence if item.id in refs), None)
        if base is None or len(canonical_json(witness)) > 4096:
            return refs
        identifier = digest([base.id, witness])[:24]
        if any(item.id == identifier for item in state.evidence):
            return [identifier]
        screen_output(witness)
        reference = base.model_copy(deep=True)
        reference.id = identifier
        reference.captured = witness
        reference.captured_digest = digest(witness)
        reference.disclosure = combine(
            [Disclosure.model_validate(base.disclosure)], witness
        ).model_dump(mode="json")
        reference.handle.line = int(str(witness.get("line", base.handle.line or 1)))
        reference.handle.observation = "Screened native source-rule witness."
        reference.limits = sorted(set([*base.limits, "TYPED_SOURCE_WITNESS_NO_EXECUTION_VERDICT"]))
        if work is not None:
            work.charge(
                retained_extract_bytes=len(canonical_json(witness)),
                projection_bytes=len(reference.model_dump_json().encode()),
            )
        state.evidence.append(reference)
        return [identifier]

    @classmethod
    def source_rules(
        cls,
        state: Checkpoint,
        data: Json,
        refs: list[str],
        authority: Json,
        work: Work | None = None,
    ) -> None:
        if not refs or not str(data.get("locator", "")).endswith(".py"):
            return
        try:
            tree = ast.parse(str(data["text"]))
        except (SyntaxError, ValueError, RecursionError):
            state.limits.append("SOURCE_WINDOW_NOT_A_COMPLETE_PARSE_UNIT")
            return
        parents = {
            child: parent for parent in ast.walk(tree) for child in ast.iter_child_nodes(parent)
        }

        def unreachable(node: ast.AST) -> bool:
            child = node
            while child in parents:
                parent = parents[child]
                if isinstance(parent, ast.If) and isinstance(parent.test, ast.Constant):
                    if (
                        parent.test.value is False
                        and child in parent.body
                        or parent.test.value is True
                        and child in parent.orelse
                    ):
                        return True
                if isinstance(parent, ast.BoolOp) and isinstance(parent.op, ast.And):
                    index = parent.values.index(child) if child in parent.values else 0
                    if any(
                        isinstance(item, ast.Constant) and item.value is False
                        for item in parent.values[:index]
                    ):
                        return True
                child = parent
            return False

        definitions = {node.name: node for node in tree.body if isinstance(node, ast.FunctionDef)}
        for call in (node for node in ast.walk(tree) if isinstance(node, ast.Call)):
            if not isinstance(call.func, ast.Name) or call.func.id not in definitions:
                continue
            function = definitions[call.func.id]
            if any(isinstance(arg, ast.Starred) for arg in call.args) or any(
                key.arg is None for key in call.keywords
            ):
                continue
            positional = [*function.args.posonlyargs, *function.args.args]
            required = positional[: len(positional) - len(function.args.defaults)]
            supplied = {arg.arg for arg in positional[: len(call.args)]} | {
                key.arg for key in call.keywords
            }
            missing = [arg.arg for arg in required if arg.arg not in supplied]
            missing.extend(
                arg.arg
                for arg, default in zip(
                    function.args.kwonlyargs, function.args.kw_defaults, strict=True
                )
                if default is None and arg.arg not in supplied
            )
            if missing:
                decisive = (
                    cls.source_reference(
                        state,
                        refs,
                        {
                            "rule": "python-local-call-shape.v1",
                            "locator": data["locator"],
                            "fingerprint": data["digest"],
                            "line": int(str(data["start_line"])) + call.lineno - 1,
                            "declaration": str(data["text"]).splitlines()[function.lineno - 1][
                                :1000
                            ],
                            "call": (ast.get_source_segment(str(data["text"]), call) or "")[:1000],
                            "missing": missing[:32],
                            "missing_total": len(missing),
                            "condition": "IF_NAME_BINDS_TO_DISPLAYED_DECLARATION_AND_CALL_EXECUTES",
                            "constant_guard_refutes_path": unreachable(call),
                        },
                        work,
                    )
                    if "digest" in data
                    else refs
                )
                assessment = Assessment(
                    rule="python-local-call-shape.v1",
                    proposition=Proposition(
                        predicate="caller_omission",
                        subject=call.func.id,
                        property="required_arguments_omitted",
                        scope={
                            "snapshot": str(state.intent.snapshot_id),
                            "locator": data["locator"],
                            "line": int(cast(int, data["start_line"])) + call.lineno - 1,
                            "missing": missing[:32],
                            "missing_total": len(missing),
                        },
                        condition=["IF_NAME_BINDS_TO_DISPLAYED_DECLARATION", "IF_CALL_EXECUTED"],
                    ),
                    outcome="established",
                    producer="matching-byte-python-ast.v1",
                    witnesses=decisive,
                    limits=["LEXICAL_CALL_SHAPE_ONLY_DYNAMIC_BINDING_AND_PATH_UNVERIFIED"],
                )
                cls.hypothesis(
                    state,
                    assessment,
                    (
                        f"The displayed call to {call.func.id} omits required arguments: "
                        f"{', '.join(missing[:12])}. This can fail if it binds to the "
                        "displayed declaration and executes."
                    ),
                    (
                        "A different runtime binding, wrapper, or unexecuted path can refute this "
                        "symptom explanation."
                    ),
                )
                if unreachable(call):
                    card = next(
                        item
                        for item in state.hypotheses
                        if item.id == digest(assessment.proposition.model_dump(mode="json"))[:24]
                    )
                    guard = assessment.model_copy(deep=True)
                    guard.rule = "python-constant-guard.v1"
                    guard.proposition = Proposition(
                        predicate="guard_refutes_path",
                        subject=call.func.id,
                        property="displayed_call_path_feasible",
                        scope=assessment.proposition.scope,
                    )
                    guard.outcome = "refuted"
                    guard.limits = ["CONSTANT_SOURCE_GUARD_ONLY_OTHER_CALLS_AND_RUNTIME_UNEXAMINED"]
                    card.mechanical.append(guard)
                    card.interpretation.status = "contradicted"
                    card.interpretation.counterevidence = decisive
                    card.interpretation.text = (
                        "A compatible constant-false source guard refutes execution"
                        " of this displayed call path."
                    )
        if authority.get("source_window_complete"):
            for function in definitions.values():
                nodes = list(ast.walk(function))
                acquisitions = [
                    node
                    for node in nodes
                    if isinstance(node, ast.Assign)
                    and len(node.targets) == 1
                    and isinstance(node.targets[0], ast.Name)
                    and isinstance(node.value, ast.Call)
                    and isinstance(node.value.func, ast.Name)
                    and node.value.func.id == "open"
                ]
                for acquired in acquisitions:
                    target = cast(ast.Name, acquired.targets[0]).id
                    if any(isinstance(node, (ast.With, ast.AsyncWith, ast.Try)) for node in nodes):
                        continue
                    closes = [
                        node
                        for node in nodes
                        if isinstance(node, ast.Call)
                        and isinstance(node.func, ast.Attribute)
                        and node.func.attr == "close"
                        and isinstance(node.func.value, ast.Name)
                        and node.func.value.id == target
                    ]
                    if closes:
                        continue
                    assessment = Assessment(
                        rule="python-owned-stream-syntax.v1",
                        proposition=Proposition(
                            predicate="native_witness",
                            subject=function.name,
                            property="open_assignment_without_local_close_or_cleanup_construct",
                            scope={
                                "snapshot": str(state.intent.snapshot_id),
                                "locator": data["locator"],
                                "line": function.lineno,
                                "resource": target,
                                "coverage": "complete_displayed_function_ast",
                            },
                            condition=[
                                "IF_OPEN_IS_THE_BUILTIN_OWNED_STREAM",
                                "IF_OWNERSHIP_IS_NOT_TRANSFERRED",
                            ],
                        ),
                        outcome="established",
                        producer="matching-byte-python-ast.v1",
                        witnesses=refs,
                        limits=[
                            "LOCAL_SYNTAX_COVERAGE_ONLY_ESCAPE_AND_EXTERNAL_OWNERSHIP_UNRESOLVED"
                        ],
                    )
                    cls.hypothesis(
                        state,
                        assessment,
                        f"{function.name} assigns an opened stream to {target} "
                        "without a local close or cleanup construct. Ownership needs "
                        "review if this is an owned builtin stream.",
                        (
                            "Check whether ownership transfers to the caller or a wrapp"
                            "er closes the resource."
                        ),
                    )

    @classmethod
    def proposals(cls, state: Checkpoint, proposal: Proposal) -> None:
        references = {item.id for item in state.evidence}
        for item in proposal.hypotheses:
            if not set([*item.premises, *item.counterevidence]).issubset(references):
                state.limits.append("MODEL_REFERENCE_NOT_ADMITTED")
                continue
            identifier = digest(item.model_dump(mode="json"))[:24]
            if (
                any(card.id == identifier for card in state.hypotheses)
                or len(state.hypotheses) >= 32
            ):
                continue
            state.hypotheses.append(
                Hypothesis(
                    id=identifier,
                    prediction=item.prediction,
                    refuter_or_gap=item.refuter_or_gap,
                    interpretation=Interpretation(
                        attributed_to="model",
                        text=item.interpretation,
                        premises=item.premises,
                        counterevidence=item.counterevidence,
                        alternatives=item.alternatives,
                        status="unresolved",
                    ),
                )
            )
        for probe in proposal.probes:
            question = next((item for item in state.questions if item.id == probe.question), None)
            if question:
                cls.add(state, question.id, probe.tool, probe.arguments, origin="model")

    @staticmethod
    def finalize(state: Checkpoint, reason: str) -> None:
        for question in state.questions:
            if question.disposition == "open":
                question.disposition = "unresolved"
        state.stop_reason = reason
        if state.status not in {"cancelled", "stale"}:
            state.status = "completed"
        report = Report(
            run=state.id,
            objective=state.intent.question,
            status=state.status,
            stop_reason=reason,
            user_observations=[state.intent.question],
            questions=state.questions,
            hypotheses=state.hypotheses,
            evidence=state.evidence,
            surviving_alternatives=list(
                dict.fromkeys(
                    alt for card in state.hypotheses for alt in card.interpretation.alternatives
                )
            )[:12]
            or ["Runtime dispatch, configuration and external state remain unobserved."],
            next_check=(
                "Capture the failing request's inputs, actual binding and observed result; "
                "compare them with the conditional native witnesses."
            ),
            limits=sorted(set([*state.limits, "STATIC_INVESTIGATION_NO_RUNTIME_VERIFICATION"])),
            usage=state.usage,
            authority=state.authorities,
        )
        supported = next(
            (
                card
                for card in state.hypotheses
                if card.interpretation.status == "supported_conditional"
            ),
            None,
        )
        if supported is not None:
            report.next_check = supported.refuter_or_gap
        report.integrity_digest = digest(
            report.model_dump(mode="json", exclude={"integrity_digest"})
        )
        state.report = report
