"""Candidate-local projections of existing producers, run only in the source worker."""

import json
from dataclasses import asdict, replace
from typing import Any
from uuid import UUID, uuid5

from buildlens.application.recognizers import ArtifactView, recognize
from buildlens.domain.flow_evidence import PYTHON_FLOW, TS_FLOW, flow_pass_contract
from buildlens.domain.semantic import catalog_contract
from buildlens.domain.source import digest
from buildlens.domain.structural import ArtifactExtraction, ImportReference, Symbol
from buildlens.infrastructure.structural.impact import extract_impact, syntax_contract
from buildlens.infrastructure.structural.python_facts import extract_python_facts
from buildlens.infrastructure.structural.python_flow import extract_python_flow
from buildlens.infrastructure.structural.typescript_flow import extract_ts_flow


def region_contract() -> dict[str, object]:
    return {
        "projection": "candidate-regions.v2",
        "semantic": catalog_contract(),
        "python_flow": flow_pass_contract(PYTHON_FLOW),
        "ts_flow": flow_pass_contract(TS_FLOW),
        "impact": syntax_contract(),
    }


def _uuid(value: object) -> str:
    if isinstance(value, UUID):
        return str(value)
    raise TypeError("Unexpected candidate producer payload")


def _plain(value: object) -> Any:
    return json.loads(json.dumps(value, default=_uuid))


def _bounded(value: object, label: str, limit: int = 65536) -> object:
    encoded = json.dumps(value, default=_uuid, separators=(",", ":"))
    if len(encoded.encode()) > limit:
        return {"status": "truncated", "digest": digest(_plain(value)), "gap": label + "_LIMIT"}
    return json.loads(encoded)


def regions(
    path: str,
    raw: bytes,
    symbols: tuple[Symbol, ...],
    imports: tuple[ImportReference, ...],
    extraction: ArtifactExtraction | None,
) -> dict[str, Any]:
    """No source import, baseline-index publication or cross-file causal assertion."""
    namespace = UUID(digest([path, raw.hex()])[:32])
    stable = {s.id: uuid5(namespace, f"{s.ordinal}:{s.kind}:{s.qualified_name}") for s in symbols}
    owned = tuple(
        replace(
            s,
            id=stable[s.id],
            parent_id=stable.get(s.parent_id) if s.parent_id else None,
            artifact_analysis_id=namespace,
        )
        for s in symbols
    )
    python = path.endswith((".py", ".pyi"))
    if python:
        extraction = extract_python_facts(raw, symbols)
        positions = {
            (s.declaration_span.start_line or 0, s.declaration_span.start_column or 0, s.name): s.id
            for s in owned
        }
        flow = extract_python_flow(raw, positions)
    else:
        flow = extract_ts_flow(
            path,
            raw,
            [
                (s.id, s.kind, s.start_offset, s.end_offset)
                for s in owned
                if s.start_offset is not None and s.end_offset is not None
            ],
        )
    symbol_rows = tuple(_plain(asdict(s)) for s in symbols)
    import_rows = tuple(_plain(asdict(i)) for i in imports)
    facts = (
        {str(f.symbol_id): {"facts": _plain(f.facts)} for f in extraction.symbol_facts}
        if extraction
        else {}
    )
    references = tuple(_plain(asdict(r)) for r in extraction.references) if extraction else ()
    view = ArtifactView(
        {
            "locator": path,
            "language": "Python"
            if python
            else "TypeScript"
            if path.endswith((".ts", ".tsx"))
            else "JavaScript",
        },
        symbol_rows,
        import_rows,
        facts,
        references,
        extraction is not None and extraction.outcome in {"extracted", "partial"},
    )
    semantic = [
        {
            "id": digest([path, m.recognizer, m.subject.get("qualified_name"), m.ordinal]),
            "role": m.role,
            "recognizer": m.recognizer,
            "subject": m.subject.get("qualified_name"),
            "name": m.name,
            "strength": m.strength,
            "met": list(m.met),
            "unmet": list(m.unmet),
            "attributes": m.attributes,
        }
        for m in recognize(view)[:128]
    ]
    binding_imports = [
        {
            "module": i.from_module or i.name,
            "name": i.name if i.from_module else None,
            "alias": i.alias or (i.name if i.from_module else i.name.split(".")[0]),
            "relative": i.level,
            "line": i.span.start_line,
            "scope": "module" if i.owner_symbol_id is None else "local",
        }
        for i in imports[:512]
    ]
    mounts = []
    if python:
        import ast
        from collections import Counter

        tree = ast.parse(raw)
        shadowed = Counter(
            n.id for n in ast.walk(tree) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store)
        )
        declared = {
            n.name
            for n in tree.body
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
        }
        for item in binding_imports:
            item["unshadowed"] = not shadowed[str(item["alias"])] and item["alias"] not in declared
        for statement in tree.body:
            if not isinstance(statement, ast.Expr) or not isinstance(statement.value, ast.Call):
                continue
            call = statement.value
            if (
                isinstance(call.func, ast.Attribute)
                and call.func.attr == "include_router"
                and len(call.args) == 1
            ):
                prefix = next((k.value for k in call.keywords if k.arg == "prefix"), None)
                mounts.append(
                    {
                        "owner": ast.unparse(call.func.value),
                        "target": ast.unparse(call.args[0]),
                        "prefix": prefix.value
                        if isinstance(prefix, ast.Constant) and isinstance(prefix.value, str)
                        else ""
                        if prefix is None
                        else None,
                        "line": statement.lineno,
                        "coverage": "declaration_only",
                    }
                )
    else:
        from collections import Counter

        aliases = Counter(item["alias"] for item in binding_imports)
        declared = {symbol.name for symbol in symbols if symbol.parent_id is None}
        for item in binding_imports:
            item["unshadowed"] = item["alias"] not in declared and aliases[item["alias"]] == 1
    impact = extract_impact(path, raw)
    result: dict[str, Any] = _plain(
        {
            "semantic": _bounded(semantic, "SEMANTIC"),
            "binding_imports": _bounded(binding_imports, "BINDINGS"),
            "router_mounts": _bounded(mounts, "ROUTER_MOUNTS"),
            "architecture": {
                "scope": "local_module",
                "bindings": _bounded(impact.get("module_properties", []), "ARCHITECTURE"),
                "gap": "Imported router mounts require candidate inventory/binding witnesses",
            },
            "flow": _bounded(
                {
                    "producer": flow.contract_digest,
                    "outcome": flow.outcome,
                    "evidence_digest": flow.evidence_digest,
                    "scopes": [asdict(s) for s in flow.scopes],
                    "display": [asdict(d) for d in flow.display_texts],
                },
                "FLOW",
            ),
            "impact": _bounded(impact, "IMPACT"),
            "authority": "candidate_only",
        }
    )
    return result
