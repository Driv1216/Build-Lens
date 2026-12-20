"""Candidate parsing reuses the supervised native declaration producers."""

from hashlib import sha256
from importlib.metadata import version
from pathlib import PurePosixPath
from uuid import uuid4

from buildlens.application.tools import Work
from buildlens.domain.build_intelligence import CandidateFacts, CandidateImport, CandidateSymbol
from buildlens.domain.source import PARSER_VERSION, SCREENING_VERSION, decode_source, digest
from buildlens.infrastructure.structural.supervisor import SupervisedSourceReader


def candidate_contract() -> str:
    from buildlens.infrastructure.build_candidate_regions import region_contract

    return str(
        digest(
            {
                "candidate": "candidate-declarations-and-regions.v2",
                "regions": region_contract(),
                "python": PARSER_VERSION,
                "screening": SCREENING_VERSION,
                "grammars": [
                    version(name)
                    for name in ("tree-sitter", "tree-sitter-typescript", "tree-sitter-javascript")
                ],
            }
        )
    )


class SupervisedCandidateAnalyzer:
    def __init__(self, worker: SupervisedSourceReader) -> None:
        self.worker = worker
        self._contract = candidate_contract()

    @property
    def contract(self) -> str:
        return self._contract

    def analyze(self, path: str, raw: bytes, work: Work) -> CandidateFacts:
        facts: CandidateFacts = CandidateFacts.model_validate(
            self.worker.candidate_declarations(path, raw, min(3, work.remaining()))
        )
        return facts


def _payload(facts: CandidateFacts, gap: str | None = None) -> dict[str, object]:
    if gap is not None:
        facts = facts.model_copy(update={"gaps": (gap,)})
    payload: dict[str, object] = facts.model_dump(mode="json")
    return payload


def declarations(path: str, raw: bytes) -> dict[str, object]:
    """Runs inside the existing supervised parser process, never executes source."""
    from buildlens.infrastructure.structural import typescript
    from buildlens.infrastructure.structural.parser import PythonAstParser

    contract, blob = candidate_contract(), sha256(raw).hexdigest()
    suffix = PurePosixPath(path).suffix.lower()
    failure = CandidateFacts(contract=contract, blob=blob, path=path, status="unavailable")
    if len(raw) > 1024 * 1024 or suffix not in {".py", ".pyi", ".ts", ".tsx", ".js", ".jsx"}:
        return _payload(failure, "UNSUPPORTED_CANDIDATE_SOURCE")
    try:
        text, encoding = decode_source(raw, python=suffix in {".py", ".pyi"})
        if encoding not in {"utf-8", "utf-8-sig"}:
            return _payload(failure, "SYMBOL_BYTE_MAPPING_UNAVAILABLE")
        if suffix in {".py", ".pyi"}:
            parsed = PythonAstParser().parse(
                analysis_id=uuid4(),
                version_id=uuid4(),
                artifact_id=uuid4(),
                locator=path,
                data=raw,
            )
            symbols, imports, outcome = parsed.symbols, parsed.imports, parsed.outcome
            extraction = None
        else:
            if typescript.verify_canary() is not None:
                return _payload(failure)
            extracted = typescript.extract(path, raw)
            symbols, imports, outcome = extracted.symbols, extracted.imports, extracted.outcome
            extraction = extracted.extraction
        if outcome != "parsed":
            return _payload(failure, "CANDIDATE_PARSE_INCOMPLETE")
        observed: list[CandidateSymbol] = []
        bom = 3 if raw.startswith(b"\xef\xbb\xbf") else 0
        lines = text.encode("utf-8").splitlines(keepends=True)
        offsets = [bom]
        for line in lines:
            offsets.append(offsets[-1] + len(line))
        for symbol in symbols[:512]:
            if suffix in {".py", ".pyi"}:
                span = symbol.declaration_span
                first = symbol.full_start_line or span.start_line
                if first is None or span.end_line is None or span.end_column is None:
                    continue
                start, end = offsets[first - 1], offsets[span.end_line - 1] + span.end_column
            else:
                if symbol.start_offset is None or symbol.end_offset is None:
                    continue
                start = bom + len(text[: symbol.start_offset].encode("utf-8"))
                end = bom + len(text[: symbol.end_offset].encode("utf-8"))
            if 0 <= start < end <= len(raw):
                observed.append(
                    CandidateSymbol(
                        name=symbol.qualified_name, kind=symbol.kind, start=start, end=end
                    )
                )
        dependencies: list[CandidateImport] = []
        for item in imports[:512]:
            module = item.from_module or item.name
            if module and len(module) <= 1024:
                dependencies.append(CandidateImport(module=module, relative=item.level))
        partial = len(symbols) > 512 or len(imports) > 512 or len(observed) != len(symbols)
        from buildlens.infrastructure.build_candidate_regions import regions

        derived = regions(path, raw, tuple(symbols), tuple(imports), extraction)
        return _payload(
            CandidateFacts(
                contract=contract,
                blob=blob,
                path=path,
                status="partial" if partial else "observed",
                symbols=tuple(observed),
                imports=tuple(dependencies),
                gaps=("CANDIDATE_FACT_LIMIT",) if partial else (),
                derived=derived,
            )
        )
    except (ValueError, TypeError, SyntaxError, UnicodeError, LookupError):
        return _payload(failure, "CANDIDATE_PARSE_FAILED")
