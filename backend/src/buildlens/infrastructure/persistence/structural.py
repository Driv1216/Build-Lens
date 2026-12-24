"""PostgreSQL persistence for a replaceable structural-analysis aggregate."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import replace
from typing import Any, cast
from uuid import UUID, uuid4

from sqlalchemy import ColumnElement, and_, func, or_, select
from sqlalchemy.orm import Session, aliased, defer, sessionmaker

from buildlens.application.structural import StructuralAnalysisStore
from buildlens.domain.continuity import Baseline, BaselineSymbol, assign_identities
from buildlens.domain.entities import Artifact, Project, ProjectVersion
from buildlens.domain.extractors import (
    LANGUAGES,
    UNSUPPORTED_SOURCE_LANGUAGES,
    current_declaration_digests,
    extractor_contract_digest,
    identity_scheme,
)
from buildlens.domain.source import structural_contract
from buildlens.domain.structural import (
    ArchitectureLiteral,
    ArtifactAnalysis,
    ArtifactExtraction,
    DecoratorObservation,
    ExportReference,
    ImportReference,
    ObservedExpression,
    Parameter,
    ParseDiagnostic,
    Signature,
    SourceSpan,
    StructuralAnalysis,
    Symbol,
    SymbolFacts,
    SymbolReference,
)
from buildlens.infrastructure.persistence.bulk import bulk_insert
from buildlens.infrastructure.persistence.models import (
    ArchitectureLiteralRecord,
    ArtifactAnalysisRecord,
    ArtifactExtractionRecord,
    ArtifactRecord,
    ExportReferenceRecord,
    ImportReferenceRecord,
    ProjectRecord,
    ProjectVersionRecord,
    StructuralAnalysisRecord,
    SymbolFactsRecord,
    SymbolIdentityRecord,
    SymbolRecord,
    SymbolReferenceRecord,
)
from buildlens.infrastructure.persistence.repositories import _to_domain
from buildlens.infrastructure.persistence.snapshots import _artifact, _version

HYDRATION_BATCH = 500


def _span(value: SourceSpan | None) -> dict[str, int | None] | None:
    return (
        None
        if value is None
        else {
            "start_line": value.start_line,
            "end_line": value.end_line,
            "start_column": value.start_column,
            "end_column": value.end_column,
        }
    )


def _span_from(value: dict[str, Any] | None) -> SourceSpan | None:
    return (
        None
        if not value
        else SourceSpan(
            value.get("start_line"),
            value.get("end_line"),
            value.get("start_column"),
            value.get("end_column"),
        )
    )


def _expression(value: ObservedExpression | None) -> dict[str, object] | None:
    return (
        None
        if value is None
        else {
            "text": value.text,
            "span": _span(value.span),
            "omitted": value.omitted,
            "truncated": value.truncated,
        }
    )


def _expression_from(value: dict[str, Any] | None) -> ObservedExpression | None:
    return (
        None
        if value is None
        else ObservedExpression(
            cast(str | None, value.get("text")),
            _span_from(cast(dict[str, Any] | None, value.get("span"))),
            bool(value.get("omitted")),
            bool(value.get("truncated")),
        )
    )


def _diagnostic(value: ParseDiagnostic) -> dict[str, object]:
    return {
        "code": value.code,
        "message": value.message,
        "severity": value.severity,
        "span": _span(value.span),
    }


def _diagnostic_from(value: dict[str, Any]) -> ParseDiagnostic:
    return ParseDiagnostic(
        cast(str, value["code"]),
        cast(str, value["message"]),
        cast(Any, value["severity"]),
        _span_from(cast(dict[str, Any] | None, value.get("span"))),
    )


def _signature(value: Signature | None) -> dict[str, object] | None:
    if value is None:
        return None
    return {
        "parameters": [
            {
                "name": item.name,
                "kind": item.kind,
                "has_default": item.has_default,
                "default": _expression(item.default),
                "annotation": _expression(item.annotation),
                "span": _span(item.span),
            }
            for item in value.parameters
        ],
        "return_annotation": _expression(value.return_annotation),
    }


def _signature_from(value: dict[str, Any] | None) -> Signature | None:
    if value is None:
        return None
    return Signature(
        tuple(
            Parameter(
                cast(str, item["name"]),
                cast(Any, item["kind"]),
                bool(item["has_default"]),
                _expression_from(cast(dict[str, Any] | None, item.get("default"))),
                _expression_from(cast(dict[str, Any] | None, item.get("annotation"))),
                _span_from(cast(dict[str, Any] | None, item.get("span"))),
            )
            for item in cast(list[dict[str, Any]], value["parameters"])
        ),
        _expression_from(cast(dict[str, Any] | None, value.get("return_annotation"))),
    )


def _decorator(value: DecoratorObservation) -> dict[str, object]:
    return {
        "ordinal": value.ordinal,
        "form": value.form,
        "expression": _expression(value.expression),
        "span": _span(value.span),
    }


def _decorator_from(value: dict[str, Any]) -> DecoratorObservation:
    expression = _expression_from(cast(dict[str, Any] | None, value.get("expression")))
    assert expression is not None
    return DecoratorObservation(
        cast(int, value["ordinal"]),
        cast(str, value["form"]),
        expression,
        _span_from(cast(dict[str, Any] | None, value.get("span"))),
    )


def _current_declarations() -> ColumnElement[bool]:
    """Invariant M4: non-Python evidence is current only under its own current contract."""
    return or_(
        ArtifactAnalysisRecord.language.is_(None),
        ArtifactAnalysisRecord.language == "Python",
        ArtifactAnalysisRecord.declaration_extraction_id.in_(
            select(ArtifactExtractionRecord.id).where(
                ArtifactExtractionRecord.contract_digest.in_(
                    list(current_declaration_digests().values())
                )
            )
        ),
    )


def _extraction(
    record: ArtifactExtractionRecord,
    facts: Sequence[SymbolFactsRecord],
    references: Sequence[SymbolReferenceRecord],
    exports: Sequence[ExportReferenceRecord],
    literals: Sequence[ArchitectureLiteralRecord] = (),
) -> ArtifactExtraction:
    return ArtifactExtraction(
        record.id,
        record.extractor,
        cast(dict[str, str], record.contract),
        record.contract_digest,
        cast(Any, record.outcome),
        record.input_fingerprint,
        tuple(_diagnostic_from(cast(dict[str, Any], x)) for x in record.diagnostics),
        cast(Any, record.execution_mode),
        record.reuse_source_extraction_id,
        cast(dict[str, object] | None, record.artifact_facts),
        tuple(SymbolFacts(item.symbol_id, cast(dict[str, object], item.facts)) for item in facts),
        tuple(
            SymbolReference(
                item.ordinal,
                item.owner_symbol_id,
                item.kind,
                item.target,
                SourceSpan(item.start_line, item.end_line, item.start_column, item.end_column),
            )
            for item in references
        ),
        tuple(
            ExportReference(
                item.ordinal,
                item.owner_symbol_id,
                item.kind,
                item.name,
                item.local_name,
                item.source_module,
                SourceSpan(item.start_line, item.end_line, item.start_column, item.end_column),
            )
            for item in exports
        ),
        tuple(
            ArchitectureLiteral(
                item.ordinal,
                item.kind,
                SourceSpan(item.start_line, item.end_line, item.start_column, item.end_column),
                item.subject,
                cast(dict[str, object], item.attributes),
            )
            for item in literals
        ),
    )


def _batches(ids: Sequence[UUID]) -> Iterator[Sequence[UUID]]:
    for start in range(0, len(ids), HYDRATION_BATCH):
        yield ids[start : start + HYDRATION_BATCH]


def _run_record(analysis: StructuralAnalysis) -> StructuralAnalysisRecord:
    return StructuralAnalysisRecord(
        id=analysis.id,
        project_version_id=analysis.project_version_id,
        started_at=analysis.started_at,
        completed_at=analysis.completed_at,
        outcome=analysis.outcome,
        parser_version=analysis.parser_version,
        runtime_version=analysis.runtime_version,
        policy_version=analysis.policy_version,
        limits=analysis.limits,
        summary=analysis.summary,
        warnings=[_diagnostic(item) for item in analysis.warnings],
        revision=analysis.revision,
        captured_predecessor_analysis_id=analysis.captured_predecessor_analysis_id,
        producer_contract=analysis.producer_contract,
        quarantined=False,
        superseded=analysis.superseded,
        captured_active_analysis_id=analysis.captured_active_analysis_id,
        captured_latest_revision=analysis.captured_latest_revision,
        coverage=analysis.coverage,
    )


def _artifact_row(
    analysis_id: UUID, artifact: ArtifactAnalysis, identity_id: UUID | None
) -> dict[str, Any]:
    return {
        "artifact_identity_id": identity_id,
        "id": artifact.id,
        "structural_analysis_id": analysis_id,
        "project_version_id": artifact.project_version_id,
        "artifact_id": artifact.artifact_id,
        "locator": artifact.locator,
        "outcome": artifact.outcome,
        "read_started_at": artifact.read_started_at,
        "read_completed_at": artifact.read_completed_at,
        "encoding": artifact.encoding,
        "line_count": artifact.line_count,
        "is_package_initializer": artifact.is_package_initializer,
        "diagnostics": [_diagnostic(item) for item in artifact.diagnostics],
        "input_fingerprint": artifact.input_fingerprint,
        "snapshot_verified": artifact.snapshot_verified,
        "execution_mode": artifact.execution_mode,
        "baseline_artifact_analysis_id": artifact.baseline_artifact_analysis_id,
        "reuse_source_artifact_analysis_id": artifact.reuse_source_artifact_analysis_id,
        "language": artifact.language,
        "declaration_extraction_id": artifact.declaration_extraction_id,
    }


def _position(span: SourceSpan) -> dict[str, int | None]:
    return {
        "start_line": span.start_line or 0,
        "end_line": span.end_line or 0,
        "start_column": span.start_column,
        "end_column": span.end_column,
    }


def _symbol_row(
    analysis_id: UUID, owner_id: UUID, identity_id: UUID | None, symbol: Symbol
) -> dict[str, Any]:
    return {
        "artifact_identity_id": identity_id,
        "id": symbol.id,
        "artifact_analysis_id": owner_id,
        "structural_analysis_id": analysis_id,
        "parent_id": symbol.parent_id,
        "ordinal": symbol.ordinal,
        "kind": symbol.kind,
        "name": symbol.name,
        "qualified_name": symbol.qualified_name,
        "is_async": symbol.is_async,
        **_position(symbol.declaration_span),
        "full_start_line": symbol.full_start_line,
        "signature": _signature(symbol.signature),
        "decorators": [_decorator(item) for item in symbol.decorators],
        "type_parameters": [_expression(item) for item in symbol.type_parameters],
        "stable_identity_id": symbol.stable_identity_id,
        "continuity_reason": symbol.continuity_reason,
        "state_fingerprint": symbol.state_fingerprint,
        "declaration_form": symbol.declaration_form,
        "declaration_space": symbol.declaration_space,
        "name_source": symbol.name_source,
        "exported": symbol.exported,
        "start_offset": symbol.start_offset,
        "end_offset": symbol.end_offset,
        "additional_spans": [list(item) for item in symbol.additional_spans]
        if symbol.additional_spans
        else None,
    }


def _import_row(analysis_id: UUID, owner_id: UUID, item: ImportReference) -> dict[str, Any]:
    return {
        "id": item.id,
        "artifact_analysis_id": owner_id,
        "structural_analysis_id": analysis_id,
        "owner_symbol_id": item.owner_symbol_id,
        "statement_ordinal": item.statement_ordinal,
        "item_ordinal": item.item_ordinal,
        "form": item.form,
        "from_module": item.from_module,
        "name": item.name,
        "alias": item.alias,
        "level": item.level,
        **_position(item.span),
        "resolution_status": item.resolution_status,
        "resolution_reason": item.resolution_reason,
    }


def _extraction_row(analysis_id: UUID, owner_id: UUID, value: ArtifactExtraction) -> dict[str, Any]:
    return {
        "id": value.id,
        "artifact_analysis_id": owner_id,
        "structural_analysis_id": analysis_id,
        "extractor": value.extractor,
        "contract": value.contract,
        "contract_digest": value.contract_digest,
        "outcome": value.outcome,
        "execution_mode": value.execution_mode,
        "reuse_source_extraction_id": value.reuse_source_extraction_id,
        "input_fingerprint": value.input_fingerprint,
        "diagnostics": [_diagnostic(item) for item in value.diagnostics],
        "artifact_facts": value.artifact_facts,
    }


def _owned_by(artifact_analysis_id: UUID, value: ArtifactExtraction) -> dict[str, UUID]:
    return {
        "id": uuid4(),
        "extraction_id": value.id,
        "artifact_analysis_id": artifact_analysis_id,
    }


class SqlAlchemyStructuralAnalysisStore(StructuralAnalysisStore):
    def __init__(self, session_factory: sessionmaker[Session]) -> None:
        self._session_factory = session_factory

    def get_project(self, project_id: UUID) -> Project | None:
        with self._session_factory() as session:
            record = session.get(ProjectRecord, project_id)
            return _to_domain(record) if record else None

    def get_snapshot(self, project_id: UUID, snapshot_id: UUID) -> ProjectVersion | None:
        with self._session_factory() as session:
            record = session.scalar(
                select(ProjectVersionRecord).where(
                    ProjectVersionRecord.id == snapshot_id,
                    ProjectVersionRecord.project_id == project_id,
                    ProjectVersionRecord.scan_completed_at.is_not(None),
                )
            )
            return _version(record) if record else None

    def candidate_artifacts(self, project_id: UUID, snapshot_id: UUID) -> list[Artifact]:
        with self._session_factory() as session:
            records = session.scalars(
                select(ArtifactRecord)
                .join(
                    ProjectVersionRecord,
                    ProjectVersionRecord.id == ArtifactRecord.project_version_id,
                )
                .where(
                    ArtifactRecord.project_version_id == snapshot_id,
                    ProjectVersionRecord.project_id == project_id,
                    ArtifactRecord.kind == "file",
                    ArtifactRecord.inventory_status == "included",
                    ArtifactRecord.language.in_([*LANGUAGES, *UNSUPPORTED_SOURCE_LANGUAGES]),
                    ArtifactRecord.pruned.is_not(True),
                    ArtifactRecord.exclusion_reasons == [],
                )
                .order_by(ArtifactRecord.locator)
            ).all()
            return [_artifact(record) for record in records]

    def latest_analysis(self, project_id: UUID, snapshot_id: UUID) -> StructuralAnalysis | None:
        with self._session_factory() as session:
            record = session.scalar(
                select(StructuralAnalysisRecord)
                .join(
                    ProjectVersionRecord,
                    ProjectVersionRecord.id == StructuralAnalysisRecord.project_version_id,
                )
                .where(
                    ProjectVersionRecord.id == snapshot_id,
                    ProjectVersionRecord.project_id == project_id,
                    StructuralAnalysisRecord.id == ProjectVersionRecord.active_analysis_id,
                    StructuralAnalysisRecord.quarantined.is_(False),
                    StructuralAnalysisRecord.producer_contract == structural_contract(),
                )
            )
            return self._analysis(session, record) if record else None

    def latest_attempt(self, project_id: UUID, snapshot_id: UUID) -> StructuralAnalysis | None:
        with self._session_factory() as session:
            record = session.scalar(
                select(StructuralAnalysisRecord)
                .join(
                    ProjectVersionRecord,
                    ProjectVersionRecord.id == StructuralAnalysisRecord.project_version_id,
                )
                .where(
                    ProjectVersionRecord.project_id == project_id,
                    ProjectVersionRecord.id == snapshot_id,
                )
                .order_by(StructuralAnalysisRecord.revision.desc())
                .limit(1)
            )
            return self._analysis(session, record) if record else None

    def run(self, project_id: UUID, snapshot_id: UUID, run_id: UUID) -> StructuralAnalysis | None:
        with self._session_factory() as session:
            record = session.scalar(
                select(StructuralAnalysisRecord)
                .join(
                    ProjectVersionRecord,
                    ProjectVersionRecord.id == StructuralAnalysisRecord.project_version_id,
                )
                .where(
                    ProjectVersionRecord.project_id == project_id,
                    ProjectVersionRecord.id == snapshot_id,
                    StructuralAnalysisRecord.id == run_id,
                )
            )
            return self._analysis(session, record) if record else None

    def history(
        self, project_id: UUID, snapshot_id: UUID, limit: int, offset: int
    ) -> tuple[list[StructuralAnalysis], int]:
        with self._session_factory() as session:
            base = (
                select(StructuralAnalysisRecord)
                .join(
                    ProjectVersionRecord,
                    ProjectVersionRecord.id == StructuralAnalysisRecord.project_version_id,
                )
                .where(
                    ProjectVersionRecord.project_id == project_id,
                    ProjectVersionRecord.id == snapshot_id,
                )
            )
            total = session.scalar(select(func.count()).select_from(base.subquery())) or 0
            records = session.scalars(
                base.order_by(StructuralAnalysisRecord.revision.desc()).limit(limit).offset(offset)
            ).all()
            return [self._analysis(session, item) for item in records], total

    @staticmethod
    def _artifact_summary(record: Any) -> ArtifactAnalysis:
        return ArtifactAnalysis(
            record.id,
            record.structural_analysis_id,
            record.project_version_id,
            record.artifact_id,
            record.locator,
            cast(Any, record.outcome),
            record.read_started_at,
            record.read_completed_at,
            record.encoding,
            record.line_count,
            record.is_package_initializer,
            tuple(_diagnostic_from(x) for x in record.diagnostics),
            input_fingerprint=record.input_fingerprint,
            snapshot_verified=record.snapshot_verified,
            execution_mode=cast(Any, record.execution_mode),
            reuse_source_artifact_analysis_id=record.reuse_source_artifact_analysis_id,
            language=record.language,
            declaration_extraction_id=record.declaration_extraction_id,
        )

    def reusable_artifacts(
        self, project_id: UUID, snapshot_id: UUID
    ) -> dict[UUID, ArtifactAnalysis]:
        """Verified analyses of the snapshot's exact bytes under the current contracts.

        Python rows need the run's producer contract; every other language needs only its own
        declaration contract (invariant M4). Rows may come from any snapshot of the project, but
        never from a quarantined run or a legacy-unverified snapshot.
        """
        authority = [
            and_(
                ArtifactRecord.language == "Python",
                or_(
                    ArtifactAnalysisRecord.language.is_(None),
                    ArtifactAnalysisRecord.language == "Python",
                ),
                StructuralAnalysisRecord.producer_contract == structural_contract(),
            )
        ]
        for support in LANGUAGES.values():
            if support.declaration_extractor is None:
                continue
            contract_digest = extractor_contract_digest(support.declaration_extractor)
            if contract_digest is not None:
                authority.append(
                    and_(
                        ArtifactRecord.language == support.language,
                        ArtifactExtractionRecord.extractor == support.declaration_extractor,
                        ArtifactExtractionRecord.contract_digest == contract_digest,
                        ArtifactExtractionRecord.outcome.in_(["extracted", "partial"]),
                    )
                )
        with self._session_factory() as session:
            found = self._earlier_evidence(
                session,
                project_id,
                snapshot_id,
                or_(*authority),
                ArtifactRecord.fingerprint_status == "fingerprinted",
                ArtifactAnalysisRecord.input_fingerprint == ArtifactRecord.content_digest,
            )
            sources = {item.id: item for item in self._artifact_analyses(session, found.values())}
            return {current: sources[source] for current, source in found.items()}

    def baselines(
        self, project_id: UUID, snapshot_id: UUID, artifact_ids: Sequence[UUID]
    ) -> dict[UUID, UUID]:
        """The analysis each artifact continues from, whatever its content or parser version was.

        Only the identity scheme has to match, so identities survive interpreter, reader and
        screening upgrades that make the parsed rows themselves unusable.
        """
        if not artifact_ids:
            return {}
        schemes = [
            and_(
                ArtifactRecord.language == language,
                ArtifactAnalysisRecord.language == language,
                ArtifactExtractionRecord.contract["identity"].astext == identity_scheme(language),
            )
            for language, support in LANGUAGES.items()
            if support.declaration_extractor is not None
        ]
        with self._session_factory() as session:
            return self._earlier_evidence(
                session,
                project_id,
                snapshot_id,
                or_(
                    and_(
                        ArtifactRecord.language == "Python",
                        or_(
                            ArtifactAnalysisRecord.language.is_(None),
                            ArtifactAnalysisRecord.language == "Python",
                        ),
                        StructuralAnalysisRecord.producer_contract["extraction"].astext
                        == structural_contract()["extraction"],
                    ),
                    *schemes,
                ),
                ArtifactRecord.id.in_(artifact_ids),
            )

    @staticmethod
    def _earlier_evidence(
        session: Session, project_id: UUID, snapshot_id: UUID, *conditions: ColumnElement[bool]
    ) -> dict[UUID, UUID]:
        """Newest verified analysis per artifact of the snapshot: {artifact id: analysis id}.

        The snapshot's own runs win, then the nearest earlier snapshot, then the nearest later
        one; inside a snapshot the active run wins, then runs that were not superseded.
        """
        version = session.get(ProjectVersionRecord, snapshot_id)
        if version is None or version.project_id != project_id or version.legacy_unverified:
            return {}
        source = aliased(ProjectVersionRecord)
        rows = session.execute(
            select(ArtifactRecord.id, ArtifactAnalysisRecord.id)
            .distinct(ArtifactRecord.id)
            .join(
                ArtifactAnalysisRecord,
                ArtifactAnalysisRecord.artifact_identity_id == ArtifactRecord.stable_identity_id,
            )
            .join(
                StructuralAnalysisRecord,
                StructuralAnalysisRecord.id == ArtifactAnalysisRecord.structural_analysis_id,
            )
            .join(source, source.id == ArtifactAnalysisRecord.project_version_id)
            .outerjoin(
                ArtifactExtractionRecord,
                ArtifactExtractionRecord.id == ArtifactAnalysisRecord.declaration_extraction_id,
            )
            .where(
                ArtifactRecord.project_version_id == snapshot_id,
                source.project_id == project_id,
                source.legacy_unverified.is_(False),
                StructuralAnalysisRecord.quarantined.is_(False),
                ArtifactAnalysisRecord.snapshot_verified,
                ArtifactAnalysisRecord.outcome == "parsed",
                *conditions,
            )
            .order_by(
                ArtifactRecord.id,
                (source.id != snapshot_id),
                (source.sequence > version.sequence),
                func.abs(source.sequence - version.sequence),
                source.active_analysis_id.is_distinct_from(StructuralAnalysisRecord.id),
                StructuralAnalysisRecord.superseded,
                StructuralAnalysisRecord.revision.desc(),
            )
        ).all()
        return {current: found for current, found in rows}

    def aggregate(
        self, project_id: UUID, snapshot_id: UUID, run_id: UUID
    ) -> StructuralAnalysis | None:
        """One stored run with every artifact, symbol and extraction row."""
        with self._session_factory() as session:
            record = session.scalar(
                select(StructuralAnalysisRecord)
                .join(
                    ProjectVersionRecord,
                    ProjectVersionRecord.id == StructuralAnalysisRecord.project_version_id,
                )
                .where(
                    ProjectVersionRecord.project_id == project_id,
                    ProjectVersionRecord.id == snapshot_id,
                    StructuralAnalysisRecord.id == run_id,
                )
            )
            return self._analysis(session, record, True) if record else None

    def save_replacement(
        self, project_id: UUID, snapshot_id: UUID, analysis: StructuralAnalysis
    ) -> StructuralAnalysis:
        """Publish one immutable run and activate it when nothing newer was published meanwhile.

        Writers of the same snapshot are serialised by a transaction-scoped advisory lock. The
        snapshot row itself is locked only for the final authority check, so searches that hold it
        in share mode are not blocked while the rows are written.
        """
        with self._session_factory.begin() as session:
            session.execute(
                select(
                    func.pg_advisory_xact_lock(func.hashtextextended(f"structure:{snapshot_id}", 0))
                )
            )
            if (
                session.scalar(
                    select(ProjectVersionRecord.id).where(
                        ProjectVersionRecord.id == snapshot_id,
                        ProjectVersionRecord.project_id == project_id,
                    )
                )
                is None
            ):
                raise RuntimeError("Snapshot disappeared before persistence.")
            latest_revision = (
                session.scalar(
                    select(func.max(StructuralAnalysisRecord.revision)).where(
                        StructuralAnalysisRecord.project_version_id == snapshot_id
                    )
                )
                or 0
            )
            analysis = replace(analysis, revision=latest_revision + 1, superseded=False)
            record = _run_record(analysis)
            session.add(record)
            session.flush()
            analysis = self._save_artifacts(session, project_id, snapshot_id, analysis)
            version = session.scalar(
                select(ProjectVersionRecord)
                .where(ProjectVersionRecord.id == snapshot_id)
                .with_for_update(key_share=True)
                .execution_options(populate_existing=True)
            )
            assert version is not None
            predecessor_active = (
                session.scalar(
                    select(ProjectVersionRecord.active_analysis_id).where(
                        ProjectVersionRecord.id == version.predecessor_id
                    )
                )
                if version.predecessor_id
                else None
            )
            superseded = (
                latest_revision != analysis.captured_latest_revision
                or version.active_analysis_id != analysis.captured_active_analysis_id
                or predecessor_active != analysis.captured_predecessor_analysis_id
            )
            if superseded:
                record.superseded = True
            elif (
                analysis.outcome in {"complete", "partial"}
                and (analysis.coverage or {}).get("activation") != "withheld_limit_loss"
            ):
                version.active_analysis_id = analysis.id
            return replace(analysis, superseded=superseded)

    def _save_artifacts(
        self, session: Session, project_id: UUID, snapshot_id: UUID, analysis: StructuralAnalysis
    ) -> StructuralAnalysis:
        """Write every child row in batches and return the aggregate with its identities."""
        identity_of = {
            artifact_id: identity
            for artifact_id, identity in session.execute(
                select(ArtifactRecord.id, ArtifactRecord.stable_identity_id).where(
                    ArtifactRecord.project_version_id == snapshot_id
                )
            )
        }
        baselines = self._baseline_symbols(
            session,
            [
                item.baseline_artifact_analysis_id
                for item in analysis.artifact_analyses
                if item.execution_mode != "reused" and item.baseline_artifact_analysis_id
            ],
        )
        artifacts: list[ArtifactAnalysis] = []
        identities: list[dict[str, Any]] = []
        for artifact in analysis.artifact_analyses:
            assigned = assign_identities(
                artifact.symbols,
                baselines.get(artifact.baseline_artifact_analysis_id)
                if artifact.baseline_artifact_analysis_id
                else None,
                artifact.input_fingerprint,
            )
            scheme = identity_scheme(artifact.language)
            identities.extend(
                {
                    "id": value.identity_id,
                    "project_id": project_id,
                    "artifact_identity_id": identity_of[artifact.artifact_id],
                    "parent_identity_id": value.parent_identity_id,
                    "kind": symbol.kind,
                    "name": symbol.name,
                    "scheme": scheme,
                    "declaration_space": symbol.declaration_space,
                }
                for symbol in artifact.symbols
                if (value := assigned[symbol.id]).created
            )
            artifacts.append(
                replace(
                    artifact,
                    symbols=tuple(
                        replace(
                            symbol,
                            stable_identity_id=assigned[symbol.id].identity_id,
                            continuity_reason=assigned[symbol.id].reason,
                        )
                        for symbol in artifact.symbols
                    ),
                )
            )
        analysis = replace(analysis, artifact_analyses=tuple(artifacts))
        bulk_insert(
            session,
            ArtifactAnalysisRecord,
            (_artifact_row(analysis.id, item, identity_of[item.artifact_id]) for item in artifacts),
        )
        bulk_insert(session, SymbolIdentityRecord, identities)
        bulk_insert(
            session,
            SymbolRecord,
            (
                _symbol_row(analysis.id, item.id, identity_of[item.artifact_id], symbol)
                for item in artifacts
                for symbol in item.symbols
            ),
        )
        bulk_insert(
            session,
            ImportReferenceRecord,
            (
                _import_row(analysis.id, item.id, value)
                for item in artifacts
                for value in item.imports
            ),
        )
        passes = [(item.id, value) for item in artifacts for value in item.extractions]
        bulk_insert(
            session,
            ArtifactExtractionRecord,
            (_extraction_row(analysis.id, owner, value) for owner, value in passes),
        )
        bulk_insert(
            session,
            SymbolFactsRecord,
            (
                {**_owned_by(owner, value), "symbol_id": fact.symbol_id, "facts": fact.facts}
                for owner, value in passes
                for fact in value.symbol_facts
            ),
        )
        bulk_insert(
            session,
            SymbolReferenceRecord,
            (
                {
                    **_owned_by(owner, value),
                    "owner_symbol_id": item.owner_symbol_id,
                    "ordinal": item.ordinal,
                    "kind": item.kind,
                    "target": item.target,
                    **_position(item.span),
                }
                for owner, value in passes
                for item in value.references
            ),
        )
        bulk_insert(
            session,
            ExportReferenceRecord,
            (
                {
                    **_owned_by(owner, value),
                    "owner_symbol_id": item.owner_symbol_id,
                    "ordinal": item.ordinal,
                    "kind": item.kind,
                    "name": item.name,
                    "local_name": item.local_name,
                    "source_module": item.source_module,
                    **_position(item.span),
                }
                for owner, value in passes
                for item in value.exports
            ),
        )
        bulk_insert(
            session,
            ArchitectureLiteralRecord,
            (
                {
                    **_owned_by(owner, value),
                    "ordinal": item.ordinal,
                    "kind": item.kind,
                    "subject": item.subject,
                    "attributes": item.attributes,
                    **_position(item.span),
                }
                for owner, value in passes
                for item in value.literals
            ),
        )
        return analysis

    @staticmethod
    def _baseline_symbols(session: Session, ids: Sequence[UUID]) -> dict[UUID, Baseline]:
        fingerprints: dict[UUID, str | None] = {}
        symbols: dict[UUID, list[BaselineSymbol]] = defaultdict(list)
        for batch in _batches(ids):
            for owner, fingerprint in session.execute(
                select(ArtifactAnalysisRecord.id, ArtifactAnalysisRecord.input_fingerprint).where(
                    ArtifactAnalysisRecord.id.in_(batch)
                )
            ):
                fingerprints[owner] = fingerprint
            for owner, *values in session.execute(
                select(
                    SymbolRecord.artifact_analysis_id,
                    SymbolRecord.id,
                    SymbolRecord.parent_id,
                    SymbolRecord.ordinal,
                    SymbolRecord.kind,
                    SymbolRecord.name,
                    SymbolRecord.qualified_name,
                    SymbolRecord.stable_identity_id,
                    SymbolRecord.state_fingerprint,
                )
                .where(SymbolRecord.artifact_analysis_id.in_(batch))
                .order_by(SymbolRecord.ordinal)
            ):
                symbols[owner].append(BaselineSymbol(*values))
        return {
            owner: Baseline(owner, fingerprint, tuple(symbols[owner]))
            for owner, fingerprint in fingerprints.items()
        }

    def artifact_page(
        self,
        project_id: UUID,
        snapshot_id: UUID,
        limit: int,
        offset: int,
        outcome: str | None,
        run_id: UUID | None = None,
    ) -> tuple[list[ArtifactAnalysis], int, UUID | None]:
        with self._session_factory() as session:
            analysis_id = self._analysis_id(session, project_id, snapshot_id, run_id)
            if analysis_id is None:
                return [], 0, None
            base = select(ArtifactAnalysisRecord).where(
                ArtifactAnalysisRecord.structural_analysis_id == analysis_id
            )
            if outcome:
                base = base.where(ArtifactAnalysisRecord.outcome == outcome)
            total = session.scalar(select(func.count()).select_from(base.subquery())) or 0
            records = session.scalars(
                base.order_by(ArtifactAnalysisRecord.locator).limit(limit).offset(offset)
            ).all()
            ids = [x.id for x in records]
            symbols = {
                key: count
                for key, count in session.execute(
                    select(SymbolRecord.artifact_analysis_id, func.count())
                    .where(SymbolRecord.artifact_analysis_id.in_(ids))
                    .group_by(SymbolRecord.artifact_analysis_id)
                )
            }
            imports = {
                key: count
                for key, count in session.execute(
                    select(ImportReferenceRecord.artifact_analysis_id, func.count())
                    .where(ImportReferenceRecord.artifact_analysis_id.in_(ids))
                    .group_by(ImportReferenceRecord.artifact_analysis_id)
                )
            }
            extractions: dict[UUID, list[ArtifactExtraction]] = {}
            for item in session.scalars(
                select(ArtifactExtractionRecord)
                .where(ArtifactExtractionRecord.artifact_analysis_id.in_(ids))
                .order_by(ArtifactExtractionRecord.extractor)
            ):
                extractions.setdefault(item.artifact_analysis_id, []).append(
                    _extraction(item, (), (), ())
                )
            return (
                [
                    replace(
                        self._artifact_summary(record),
                        stored_symbol_count=symbols.get(record.id, 0),
                        stored_import_count=imports.get(record.id, 0),
                        extractions=tuple(extractions.get(record.id, ())),
                    )
                    for record in records
                ],
                total,
                analysis_id,
            )

    def symbol_page(
        self,
        project_id: UUID,
        snapshot_id: UUID,
        limit: int,
        offset: int,
        artifact_id: UUID | None,
        kind: str | None,
        name: str | None,
        run_id: UUID | None = None,
        current_only: bool = False,
    ) -> tuple[list[Symbol], int, UUID | None]:
        with self._session_factory() as session:
            analysis_id = self._analysis_id(session, project_id, snapshot_id, run_id)
            if analysis_id is None:
                return [], 0, None
            base = (
                select(SymbolRecord, ArtifactAnalysisRecord.locator)
                .join(
                    ArtifactAnalysisRecord,
                    ArtifactAnalysisRecord.id == SymbolRecord.artifact_analysis_id,
                )
                .where(SymbolRecord.structural_analysis_id == analysis_id)
            )
            if run_id is None or current_only:
                base = base.where(_current_declarations())
            if artifact_id:
                base = base.where(ArtifactAnalysisRecord.artifact_id == artifact_id)
            if kind:
                base = base.where(SymbolRecord.kind == kind)
            if name:
                base = base.where(SymbolRecord.name.ilike(f"%{name}%"))
            total = (
                session.scalar(
                    select(func.count()).select_from(
                        base.with_only_columns(SymbolRecord.id).subquery()
                    )
                )
                or 0
            )
            records = session.execute(
                base.options(
                    defer(SymbolRecord.signature, raiseload=True),
                    defer(SymbolRecord.decorators, raiseload=True),
                    defer(SymbolRecord.type_parameters, raiseload=True),
                )
                .order_by(
                    ArtifactAnalysisRecord.locator, SymbolRecord.start_line, SymbolRecord.ordinal
                )
                .limit(limit)
                .offset(offset)
            ).all()
            return (
                [
                    replace(self._symbol(record, include_content=False), locator=locator)
                    for record, locator in records
                ],
                total,
                analysis_id,
            )

    def symbol(
        self,
        project_id: UUID,
        snapshot_id: UUID,
        symbol_id: UUID,
        run_id: UUID | None = None,
        current_only: bool = False,
    ) -> Symbol | None:
        with self._session_factory() as session:
            analysis_id = self._analysis_id(session, project_id, snapshot_id, run_id)
            record = (
                session.scalar(
                    select(SymbolRecord)
                    .join(
                        ArtifactAnalysisRecord,
                        ArtifactAnalysisRecord.id == SymbolRecord.artifact_analysis_id,
                    )
                    .where(
                        SymbolRecord.id == symbol_id,
                        SymbolRecord.structural_analysis_id == analysis_id,
                        _current_declarations() if run_id is None or current_only else True,
                    )
                )
                if analysis_id
                else None
            )

            return self._symbol(record) if record is not None else None

    def import_page(
        self,
        project_id: UUID,
        snapshot_id: UUID,
        limit: int,
        offset: int,
        artifact_id: UUID | None,
        owner_id: UUID | None,
        run_id: UUID | None = None,
        current_only: bool = False,
    ) -> tuple[list[ImportReference], int, UUID | None]:
        with self._session_factory() as session:
            analysis_id = self._analysis_id(session, project_id, snapshot_id, run_id)
            if analysis_id is None:
                return [], 0, None
            base = (
                select(ImportReferenceRecord, ArtifactAnalysisRecord.locator)
                .join(
                    ArtifactAnalysisRecord,
                    ArtifactAnalysisRecord.id == ImportReferenceRecord.artifact_analysis_id,
                )
                .where(ImportReferenceRecord.structural_analysis_id == analysis_id)
            )
            if run_id is None or current_only:
                base = base.where(_current_declarations())
            if artifact_id:
                base = base.where(ArtifactAnalysisRecord.artifact_id == artifact_id)
            if owner_id:
                base = base.where(ImportReferenceRecord.owner_symbol_id == owner_id)
            total = session.scalar(select(func.count()).select_from(base.subquery())) or 0
            records = session.execute(
                base.order_by(
                    ArtifactAnalysisRecord.locator,
                    ImportReferenceRecord.start_line,
                    ImportReferenceRecord.statement_ordinal,
                    ImportReferenceRecord.item_ordinal,
                )
                .limit(limit)
                .offset(offset)
            ).all()
            return (
                [replace(self._import(record), locator=locator) for record, locator in records],
                total,
                analysis_id,
            )

    @staticmethod
    def _analysis_id(
        session: Session, project_id: UUID, snapshot_id: UUID, run_id: UUID | None = None
    ) -> UUID | None:
        return cast(
            UUID | None,
            session.scalar(
                select(StructuralAnalysisRecord.id)
                .join(
                    ProjectVersionRecord,
                    ProjectVersionRecord.id == StructuralAnalysisRecord.project_version_id,
                )
                .where(
                    ProjectVersionRecord.id == snapshot_id,
                    ProjectVersionRecord.project_id == project_id,
                    StructuralAnalysisRecord.id
                    == (run_id if run_id else ProjectVersionRecord.active_analysis_id),
                    StructuralAnalysisRecord.quarantined.is_(False),
                    StructuralAnalysisRecord.producer_contract == structural_contract(),
                )
            ),
        )

    def _analysis(
        self, session: Session, record: StructuralAnalysisRecord, include_artifacts: bool = False
    ) -> StructuralAnalysis:
        artifacts = (
            tuple(
                sorted(
                    self._artifact_analyses(
                        session,
                        session.scalars(
                            select(ArtifactAnalysisRecord.id).where(
                                ArtifactAnalysisRecord.structural_analysis_id == record.id
                            )
                        ),
                    ),
                    key=lambda item: item.locator,
                )
            )
            if include_artifacts
            else ()
        )
        return StructuralAnalysis(
            record.id,
            record.project_version_id,
            record.started_at,
            record.completed_at,
            cast(Any, record.outcome),
            record.parser_version,
            record.runtime_version,
            record.policy_version,
            cast(dict[str, int], record.limits),
            tuple(_diagnostic_from(cast(dict[str, Any], value)) for value in record.warnings),
            artifacts,
            record.revision,
            record.captured_predecessor_analysis_id,
            cast(dict[str, str] | None, record.producer_contract),
            quarantined=record.quarantined,
            superseded=record.superseded,
            captured_active_analysis_id=record.captured_active_analysis_id,
            captured_latest_revision=record.captured_latest_revision,
            summary_data=cast(dict[str, int], record.summary),
            coverage=record.coverage,
        )

    def _artifact_analyses(self, session: Session, ids: Iterable[UUID]) -> list[ArtifactAnalysis]:
        """Hydrate whole analyses with a fixed number of statements per batch."""
        values: list[ArtifactAnalysis] = []
        for batch in _batches(tuple(ids)):

            def grouped(
                model: Any, owner: Any, keys: Sequence[UUID], *order: Any
            ) -> dict[UUID, list[Any]]:
                rows: dict[UUID, list[Any]] = defaultdict(list)
                if keys:
                    statement = select(model.__table__).where(owner.in_(keys)).order_by(*order)
                    for row in session.execute(statement):
                        rows[getattr(row, owner.key)].append(row)
                return rows

            symbols = grouped(
                SymbolRecord, SymbolRecord.artifact_analysis_id, batch, SymbolRecord.ordinal
            )
            imports = grouped(
                ImportReferenceRecord,
                ImportReferenceRecord.artifact_analysis_id,
                batch,
                ImportReferenceRecord.statement_ordinal,
                ImportReferenceRecord.item_ordinal,
            )
            passes = grouped(
                ArtifactExtractionRecord,
                ArtifactExtractionRecord.artifact_analysis_id,
                batch,
                ArtifactExtractionRecord.extractor,
            )
            pass_ids = [row.id for rows in passes.values() for row in rows]
            facts = grouped(SymbolFactsRecord, SymbolFactsRecord.extraction_id, pass_ids)
            references = grouped(
                SymbolReferenceRecord,
                SymbolReferenceRecord.extraction_id,
                pass_ids,
                SymbolReferenceRecord.ordinal,
            )
            exports = grouped(
                ExportReferenceRecord,
                ExportReferenceRecord.extraction_id,
                pass_ids,
                ExportReferenceRecord.ordinal,
            )
            literals = grouped(
                ArchitectureLiteralRecord,
                ArchitectureLiteralRecord.extraction_id,
                pass_ids,
                ArchitectureLiteralRecord.ordinal,
            )
            for row in session.execute(
                select(ArtifactAnalysisRecord.__table__).where(ArtifactAnalysisRecord.id.in_(batch))
            ):
                order = {item.id: item.ordinal for item in symbols[row.id]}
                values.append(
                    replace(
                        self._artifact_summary(row),
                        baseline_artifact_analysis_id=row.baseline_artifact_analysis_id,
                        symbols=tuple(self._symbol(item) for item in symbols[row.id]),
                        imports=tuple(self._import(item) for item in imports[row.id]),
                        extractions=tuple(
                            _extraction(
                                item,
                                sorted(facts[item.id], key=lambda fact: order[fact.symbol_id]),
                                references[item.id],
                                exports[item.id],
                                literals[item.id],
                            )
                            for item in passes[row.id]
                        ),
                    )
                )
        return values

    @staticmethod
    def _symbol(item: SymbolRecord, include_content: bool = True) -> Symbol:
        return Symbol(
            item.id,
            item.artifact_analysis_id,
            item.parent_id,
            item.ordinal,
            cast(Any, item.kind),
            item.name,
            item.qualified_name,
            item.is_async,
            SourceSpan(item.start_line, item.end_line, item.start_column, item.end_column),
            item.full_start_line,
            _signature_from(cast(dict[str, Any] | None, item.signature))
            if include_content
            else None,
            tuple(_decorator_from(cast(dict[str, Any], value)) for value in item.decorators)
            if include_content
            else (),
            tuple(
                value
                for raw in item.type_parameters
                if (value := _expression_from(cast(dict[str, Any], raw))) is not None
            )
            if include_content
            else (),
            item.stable_identity_id,
            item.continuity_reason,
            item.state_fingerprint,
            declaration_form=item.declaration_form,
            declaration_space=item.declaration_space,
            name_source=item.name_source,
            exported=item.exported,
            start_offset=item.start_offset,
            end_offset=item.end_offset,
            additional_spans=tuple(
                (int(pair[0]), int(pair[1])) for pair in (item.additional_spans or [])
            ),
        )

    @staticmethod
    def _import(item: ImportReferenceRecord) -> ImportReference:
        return ImportReference(
            item.id,
            item.artifact_analysis_id,
            item.owner_symbol_id,
            item.statement_ordinal,
            item.item_ordinal,
            cast(Any, item.form),
            item.from_module,
            item.name,
            item.alias,
            item.level,
            SourceSpan(item.start_line, item.end_line, item.start_column, item.end_column),
            cast(Any, item.resolution_status),
            cast(Any, item.resolution_reason),
        )
