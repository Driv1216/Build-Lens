"""Private PostgreSQL object ownership. No user-supplied paths or public blob URLs."""

import json
from hashlib import sha256
from typing import Any
from uuid import UUID, uuid4, uuid5

from sqlalchemy import text
from sqlalchemy.orm import Session, sessionmaker

from buildlens.application.multimodal import Search, pack
from buildlens.application.tool_policy import Disclosure, combine
from buildlens.application.tools import ToolError
from buildlens.domain.multimodal import (
    MAX_UPLOAD,
    Admission,
    EngineeringEvidenceSet,
    Evidence,
    Region,
    layout,
    topology,
)
from buildlens.domain.source import digest
from buildlens.infrastructure.media_decoder import decode
from buildlens.infrastructure.media_encoder import Encoder, MiniLM
from buildlens.infrastructure.persistence.media_schema import PUT_TABLES

Data = dict[str, Any]


def checked(row: Any) -> Data:
    if not row:
        raise ToolError("MEDIA_NOT_FOUND")
    if digest(row.payload) != row.fingerprint:
        raise ToolError("MEDIA_INTEGRITY", "integrity_failed")
    return dict(row.payload)


def put(s: Session, table: str, project: UUID, key: UUID, payload: Data, **columns: Any) -> None:
    if table not in PUT_TABLES:
        raise ValueError("Record kind")
    args = dict(
        project_id=project,
        id=key,
        fingerprint=digest(payload),
        payload=json.dumps(payload),
        **columns,
    )
    values = ",".join("CAST(:payload AS jsonb)" if k == "payload" else ":" + k for k in args)
    s.execute(text(f"INSERT INTO {table} ({','.join(args)}) VALUES ({values})"), args)


def revision(s: Session, p: UUID, key: UUID) -> Data:
    return checked(
        s.execute(
            text("""SELECT payload,fingerprint FROM media_revisions
        WHERE project_id=:p AND id=:id AND state='available'"""),
            dict(p=p, id=key),
        ).first()
    )


def blob(s: Session, p: UUID, key: UUID, page: int) -> bytes:
    row = s.execute(
        text("""SELECT b.content,b.sha FROM media_blobs b JOIN media_revisions r
        ON r.project_id=b.project_id AND r.id=b.revision WHERE r.project_id=:p AND r.id=:id
        AND r.state='available' AND b.page=:page"""),
        dict(p=p, id=key, page=page),
    ).first()
    if not row:
        raise ToolError("MEDIA_NOT_FOUND")
    data = bytes(row.content)
    if sha256(data).hexdigest() != row.sha:
        raise ToolError("MEDIA_INTEGRITY", "integrity_failed")
    return data


def event(s: Session, p: UUID, key: UUID, state: str) -> None:
    put(
        s,
        "media_events",
        p,
        uuid4(),
        dict(
            stage=state,
            ordinal=(
                "reserved",
                "staged",
                "validated",
                "stored",
                "published",
                "available",
                "abandoned",
            ).index(state),
            version="publication.v1",
            classification="local_only",
            dependencies=[str(key)],
        ),
        revision=key,
    )


def transition(s: Session, p: UUID, key: UUID, old: str, new: str) -> None:
    if not s.scalar(
        text("""UPDATE media_revisions SET state=:new,updated_at=now(),
        staged=CASE WHEN :new IN ('stored','abandoned') THEN NULL ELSE staged END
        WHERE project_id=:p AND id=:id AND state=:old RETURNING id"""),
        dict(p=p, id=key, old=old, new=new),
    ):
        raise ToolError("MEDIA_STATE_CHANGED", "conflict")
    event(s, p, key, new)


class Media:
    def __init__(self, sessions: sessionmaker[Session], project: UUID, settings: Any):
        self.sessions, self.p, self.settings = sessions, project, settings
        self.encoder = Encoder(settings.media_encoder_path)

    def admit(self, admission: Admission, data: bytes) -> UUID:
        signatures = {
            "image/png": b"\x89PNG\r\n\x1a\n",
            "image/jpeg": b"\xff\xd8\xff",
            "application/pdf": b"%PDF-",
        }
        if (
            not 0 < len(data) <= MAX_UPLOAD
            or sha256(data).hexdigest() != admission.sha
            or not data.startswith(signatures[admission.mime])
        ):
            raise ToolError("INVALID_MEDIA", "invalid")
        key = uuid4()
        p = self.p
        with self.sessions.begin() as s:
            if not s.scalar(text("SELECT id FROM projects WHERE id=:p FOR UPDATE"), dict(p=p)):
                raise ToolError("PROJECT_NOT_FOUND")
            if (
                s.scalar(
                    text("""SELECT count(*) FROM media_revisions WHERE project_id=:p
                AND state!='abandoned'"""),
                    dict(p=p),
                )
                >= 256
            ):
                raise ToolError("MEDIA_QUOTA", "denied")
            parent = revision(s, p, admission.parent) if admission.parent else None
            inherited = []
            info = admission.model_dump(mode="json")
            if s.scalar(
                text("""SELECT id FROM visual_observations WHERE project_id=:p
                AND payload->'frame'->>'digest'=:sha LIMIT 1"""),
                dict(p=p, sha=admission.sha),
            ):
                info.update(purpose="observation", classification="local_only")
            for duplicate in s.execute(
                text("""SELECT payload,fingerprint FROM media_revisions
                    WHERE project_id=:p AND state!='abandoned' AND (payload->>'sha'=:sha
                    OR id IN (SELECT revision FROM media_blobs
                        WHERE project_id=:p AND sha=:sha))"""),
                dict(p=p, sha=admission.sha),
            ):
                prior = checked(duplicate)
                inherited.append(Disclosure.model_validate(prior["disclosure"]))
                if prior["purpose"] == "observation":
                    info["purpose"] = "observation"
                if prior["disclosure"]["classification"] != "approval_required":
                    info["classification"] = "local_only"
            policies = [
                Disclosure(
                    classification=info["classification"],
                    dependencies=[str(key), admission.sha],
                    content_digest=admission.sha,
                )
            ]
            policies.extend(inherited)
            if parent:
                policies.append(Disclosure.model_validate(parent["disclosure"]))
                if parent["purpose"] == "observation":
                    info["purpose"] = "observation"
            info["classification"] = combine(policies, info).classification
            info.update(
                root=parent["root"] if parent else admission.sha,
                disclosure=combine(policies, info).model_dump(mode="json"),
            )
            put(s, "media_revisions", p, key, info, state="reserved", parent=admission.parent)
            event(s, p, key, "reserved")
        with self.sessions.begin() as s:
            s.execute(
                text("UPDATE media_revisions SET staged=:data WHERE project_id=:p AND id=:id"),
                dict(p=p, id=key, data=data),
            )
            transition(s, p, key, "reserved", "staged")
        self.process(key)
        return key

    def process(self, key: UUID) -> None:
        p = self.p
        with self.sessions.begin() as s:
            row = s.execute(
                text("""SELECT * FROM media_revisions WHERE project_id=:p
                AND id=:id AND state='staged'"""),
                dict(p=p, id=key),
            ).first()
            info = checked(row)
            assert row
            raw = bytes(row.staged)
            if sha256(raw).hexdigest() != info["sha"]:
                raise ValueError("Staged bytes changed")
        decoded = decode(raw, self.settings.media_decoder_image)
        pages = tuple(page for page, _ in decoded)
        regions = layout(pages)
        with self.sessions.begin() as s:
            transition(s, p, key, "staged", "validated")
            extraction = dict(
                pages=[page.model_dump(mode="json") for page in pages],
                disclosure=info["disclosure"],
                decoder=self.settings.media_decoder_image,
                regions=[r.model_dump(mode="json") for r in regions],
            )
            put(s, "media_extractions", p, key, extraction, revision=key)
            for n, content in enumerate([raw, *[v for _, v in decoded]]):
                s.execute(
                    text("""INSERT INTO media_blobs(project_id,id,revision,page,content,sha)
                    VALUES (:p,:id,:key,:n,:content,:sha)"""),
                    dict(
                        p=p,
                        id=uuid4(),
                        key=key,
                        n=n,
                        content=content,
                        sha=sha256(content).hexdigest(),
                    ),
                )
            transition(s, p, key, "validated", "stored")
        self.publish(key)

    def publish(self, key: UUID) -> None:
        with self.sessions.begin() as s:
            transition(s, self.p, key, "stored", "published")
            self.index(s, key, Encoder(None))
        with self.sessions.begin() as s:
            transition(s, self.p, key, "published", "available")

    def index(self, s: Session, key: UUID, encoder: Encoder | MiniLM) -> int:
        data = checked(
            s.execute(
                text("""SELECT payload,fingerprint FROM media_extractions
            WHERE project_id=:p AND revision=:id"""),
                dict(p=self.p, id=key),
            ).first()
        )
        count = 0
        for obj in data["regions"]:
            r = Region.model_validate(obj)
            identifier = uuid5(key, encoder.name + "/" + r.key)
            vector = None
            if encoder.name != "lexical.v1":
                if s.scalar(
                    text("SELECT id FROM media_regions WHERE project_id=:p AND id=:id"),
                    dict(p=self.p, id=identifier),
                ):
                    continue
                if isinstance(encoder, MiniLM) and not r.text.strip():
                    continue
                vector = encoder.encode(
                    r.text if isinstance(encoder, MiniLM) else blob(s, self.p, key, r.page), r.box
                )
                if not vector:
                    raise ToolError("MEDIA_ENCODER_UNAVAILABLE", "failed")
            payload = dict(region=obj, disclosure=data["disclosure"], topology=topology(r.text))
            s.execute(
                text("""INSERT INTO media_regions
                (project_id,id,revision,payload,fingerprint,encoder,embedding)
                VALUES (:p,:id,:key,CAST(:data AS jsonb),:fp,:name,CAST(:v AS vector))
                ON CONFLICT DO NOTHING"""),
                dict(
                    p=self.p,
                    id=identifier,
                    key=key,
                    data=json.dumps(payload),
                    fp=digest(payload),
                    name=encoder.name,
                    v=json.dumps(vector) if vector else None,
                ),
            )
            count += 1
            if vector and count >= 16:
                break
        return count

    def reindex(self, key: UUID) -> Data:
        with self.sessions.begin() as s:
            revision(s, self.p, key)
            baseline = MiniLM(self.settings)
            counts = {}
            try:
                if baseline.worker.status().available:
                    counts[baseline.name] = self.index(s, key, baseline)
                if self.encoder.name != "lexical.v1":
                    counts[self.encoder.name] = self.index(s, key, self.encoder)
            finally:
                baseline.worker.close()
            return dict(indexed=counts, fallback="lexical.v1")

    def reconcile(self) -> list[UUID]:
        with self.sessions.begin() as s:
            todo = s.execute(
                text("""SELECT id,state FROM media_revisions WHERE project_id=:p
                AND state NOT IN ('available','abandoned') AND updated_at<now()-interval '1 hour'
                ORDER BY updated_at LIMIT 8 FOR UPDATE SKIP LOCKED"""),
                dict(p=self.p),
            ).all()
            for key, state in todo:
                if state == "stored":
                    self.index(s, key, Encoder(None))
                    transition(s, self.p, key, state, "published")
                    state = "published"
                transition(
                    s, self.p, key, state, "available" if state == "published" else "abandoned"
                )
            return [row.id for row in todo]

    def search(
        self, req: Search, *, snapshot: UUID | None = None
    ) -> tuple[EngineeringEvidenceSet, list[Disclosure], bytes | None]:
        p = self.p
        with self.sessions.begin() as s:
            infos = {key: revision(s, p, key) for key in req.revisions}
            if req.image and req.image not in infos:
                raise ToolError("UNBOUND_QUERY_IMAGE", "denied")
            image = blob(s, p, req.image, req.page) if req.image else None
            policies = [Disclosure.model_validate(i["disclosure"]) for i in infos.values()]
            items = []
            semantic = {}
            encoder: Encoder | MiniLM = self.encoder
            if req.modality == "lexical":
                encoder = Encoder(None)
            elif req.modality == "text" or (
                req.modality == "auto" and encoder.name == "lexical.v1" and not image
            ):
                encoder = MiniLM(self.settings)
            query = None
            if encoder.name != "lexical.v1" and s.scalar(
                text("""
                SELECT id FROM media_regions WHERE project_id=:p AND revision=ANY(:keys)
                AND encoder=:name LIMIT 1"""),
                dict(p=p, keys=list(infos), name=encoder.name),
            ):
                try:
                    query = encoder.encode(
                        req.query if isinstance(encoder, MiniLM) else image or req.query
                    )
                finally:
                    if isinstance(encoder, MiniLM):
                        encoder.worker.close()
            for row in s.execute(
                text("""SELECT a.revision,a.payload,a.fingerprint,
                CASE WHEN b.embedding IS NOT NULL THEN 1-(b.embedding <=> CAST(:q AS vector))
                END AS score FROM media_regions a LEFT JOIN media_regions b ON
                a.project_id=b.project_id AND a.revision=b.revision AND a.fingerprint=b.fingerprint
                AND b.encoder=:encoder WHERE a.project_id=:p AND a.revision=ANY(:keys)
                AND a.encoder='lexical.v1' ORDER BY a.revision,a.id LIMIT 4096"""),
                dict(
                    p=p,
                    keys=list(infos),
                    encoder=encoder.name,
                    q=json.dumps(query) if query else None,
                ),
            ):
                r = Region.model_validate(checked(row)["region"])
                role = (
                    "observation" if infos[row.revision]["purpose"] == "observation" else "intent"
                )
                item = Evidence(
                    revision=row.revision,
                    key=r.key,
                    role=role,
                    page=r.page,
                    box=r.box,
                    text=r.text,
                    links=r.links,
                )
                items.append(item)
                if row.score is not None:
                    semantic[item.identity] = row.score
            for row in s.execute(
                text("""SELECT payload,fingerprint FROM media_relationships
                WHERE project_id=:p AND revision=ANY(:keys) ORDER BY created_at DESC LIMIT 128"""),
                dict(p=p, keys=list(infos)),
            ):
                link = checked(row)
                from buildlens.application.tools import Scope
                from buildlens.infrastructure.persistence.tool_inventory import current_authority

                scope = Scope(p, UUID(link["authority"]["snapshot"]), "api")
                if snapshot and scope.snapshot != snapshot:
                    continue
                if current_authority(s, scope) != link["authority"]:
                    continue
                policies.append(Disclosure.model_validate(link["disclosure"]))
                items.extend(Evidence.model_validate(i) for i in link["items"])
            base = pack(req, items, semantic)
            documents: dict[str, list[str]] = {}
            for item in base.items:
                documents.setdefault(str(item.revision), []).append(item.identity)
            packed = base.model_copy(
                update={
                    "documents": documents,
                    "encoder": encoder.name if query and semantic else "lexical.v1",
                    "incomplete_context": len(items) >= 4096
                    or bool(image and not semantic)
                    or (req.modality in {"visual", "text"} and not semantic)
                    or base.incomplete_context,
                }
            )
            return packed, policies, image

    def associate(
        self,
        key: UUID,
        snapshot: UUID,
        locator: str,
        region: str,
        impact: str | None,
        observation: UUID | None,
        contradiction: bool,
    ) -> Data:
        from sqlalchemy import select

        from buildlens.application.tools import Scope
        from buildlens.infrastructure.persistence.models import (
            ArchitectureNodeRecord,
            ArtifactRecord,
            FlowNodeRecord,
            ImpactReportRecord,
        )
        from buildlens.infrastructure.persistence.tool_inventory import (
            ToolInventory,
            current_authority,
        )

        with self.sessions.begin() as s:
            info = revision(s, self.p, key)
            scope = Scope(self.p, snapshot, "api")
            auth = current_authority(s, scope, lock=True)
            file = s.scalar(ToolInventory._files(scope).where(ArtifactRecord.locator == locator))
            if not file or not file.content_digest:
                raise ToolError("ARTIFACT_NOT_ADMITTED", "denied")
            extraction = checked(
                s.execute(
                    text("""SELECT payload,fingerprint FROM media_extractions
                WHERE project_id=:p AND revision=:id"""),
                    dict(p=self.p, id=key),
                ).first()
            )
            target = next(
                (r for r in extraction["regions"] if f"{r['page']}.{r['order']}" == region), None
            )
            if not target:
                raise ToolError("REGION_NOT_FOUND")
            links = []
            cls: Any
            for cls, column, kind in [
                (
                    ArchitectureNodeRecord,
                    ArchitectureNodeRecord.architecture_run_id,
                    "architecture",
                ),
                (FlowNodeRecord, FlowNodeRecord.flow_run_id, "flow"),
            ]:
                if auth[kind]:
                    for node in s.scalars(
                        select(cls)
                        .where(column == UUID(str(auth[kind])), cls.locator == locator)
                        .order_by(cls.ordinal)
                        .limit(12)
                    ):
                        links.append(dict(kind=kind, key=node.node_key, digest=node.node_digest))
            edges = topology(target["text"])[:12]
            if edges and auth["architecture"]:
                from buildlens.infrastructure.persistence.models import ArchitectureEdgeRecord

                run_id = UUID(str(auth["architecture"]))
                for a, b, direction in edges:
                    source, target_nodes = [
                        list(
                            s.scalars(
                                select(ArchitectureNodeRecord.node_key)
                                .where(
                                    ArchitectureNodeRecord.architecture_run_id == run_id,
                                    ArchitectureNodeRecord.name == name,
                                )
                                .limit(2)
                            )
                        )
                        for name in (a, b)
                    ]
                    status = "ambiguous_or_missing"
                    if len(source) == len(target_nodes) == 1:
                        left, right = source[0], target_nodes[0]
                        edge = ArchitectureEdgeRecord
                        pairs = set(
                            s.execute(
                                select(edge.source_key, edge.target_key)
                                .where(
                                    edge.architecture_run_id == run_id,
                                    edge.source_key.in_([left, right]),
                                    edge.target_key.in_([left, right]),
                                )
                                .distinct()
                            ).tuples()
                        )
                        forward = (left, right) in pairs
                        backward = (right, left) in pairs
                        if forward and (direction == "directed" or backward):
                            status = "direction_supported"
                        elif backward and not forward and direction == "directed":
                            status = "reverse_only"
                            contradiction = True
                        else:
                            status = "unresolved"
                    links.append(
                        dict(
                            kind="diagram",
                            source=a,
                            target=b,
                            direction=direction,
                            qualification=status,
                        )
                    )
            if impact:

                def contains(value: object, needle: str) -> bool:
                    if isinstance(value, dict):
                        return needle in value or any(contains(v, needle) for v in value.values())
                    if isinstance(value, list):
                        return any(contains(v, needle) for v in value)
                    return value == needle

                retained = s.get(ImpactReportRecord, (self.p, impact))
                if (
                    not retained
                    or not contains(retained.payload, str(snapshot))
                    or not contains(retained.payload, locator)
                ):
                    raise ToolError("IMPACT_SCOPE_CHANGED", "conflict")
                links.append(dict(kind="impact", key=impact))
            runtime_roles = []
            dependencies = [file.content_digest, digest(auth)]
            if impact:
                dependencies.append(impact)
            if observation:
                observed = checked(
                    s.execute(
                        text("""SELECT payload,fingerprint FROM visual_observations
                    WHERE project_id=:p AND id=:id"""),
                        dict(p=self.p, id=observation),
                    ).first()
                )
                if observed["snapshot"] != str(snapshot):
                    raise ToolError("VISUAL_SOURCE_CHANGED", "conflict")
                links.append(dict(kind="runtime", key=str(observation)))
                dependencies.extend(observed["disclosure"]["dependencies"])
                dependencies.append(str(observation))
                runtime_roles.append(("observation", "Protected observation " + str(observation)))
                measured = checked(
                    s.execute(
                        text("""SELECT payload,fingerprint FROM visual_measurements
                    WHERE project_id=:p AND observation=:id"""),
                        dict(p=self.p, id=observation),
                    ).one_or_none()
                )
                if measured["specification"]["predicate"]:
                    runtime_roles.append(
                        (
                            "verification",
                            "Individual host measurement only "
                            + json.dumps(measured["specification"]),
                        )
                    )
                    if measured["specification"]["matched"] is False:
                        contradiction = True
                run = s.execute(
                    text("""SELECT state,state_digest FROM build_runs
                    WHERE project_id=:p AND id=:id"""),
                    dict(p=self.p, id=UUID(observed["scope"]["run"])),
                ).one()
                if digest(run.state) != run.state_digest:
                    raise ToolError("VISUAL_SOURCE_CHANGED", "integrity_failed")
                baseline = run.state["grant"]["baseline"]
                checkpoint = observed["scope"]["checkpoint"]
                if baseline != checkpoint:
                    dependencies.append(baseline)
                    runtime_roles.append(
                        ("change", f"Candidate checkpoint {checkpoint} against {baseline}")
                    )
            identity = uuid4()
            items = []
            for kind, description in [
                ("implementation", locator),
                ("relationship", json.dumps(links)),
                *runtime_roles,
                *(([("counterevidence", "disputed association")]) if contradiction else []),
            ]:
                if kind == "relationship" and not links:
                    continue
                items.append(
                    dict(
                        revision=str(key),
                        key=str(identity) + kind,
                        role=kind,
                        page=target["page"],
                        box=target["box"],
                        text=f"{locator} {target['text'][:512]} {description}",
                        links=[["contradicts" if contradiction else "references", region]],
                    )
                )
            data = dict(
                authority=auth,
                locator=locator,
                source=file.content_digest,
                qualification="operator_association",
                links=links,
                items=items,
            )
            data["disclosure"] = combine(
                [
                    Disclosure.model_validate(info["disclosure"]),
                    Disclosure(
                        classification="local_only",
                        dependencies=dependencies,
                        content_digest=file.content_digest,
                    ),
                ],
                data,
            ).model_dump(mode="json")
            put(s, "media_relationships", self.p, identity, data, revision=key)
            return data


def search_tool(db: Media, snapshot: UUID, req: Search) -> Data:
    """A native Result and integrity-bound Receipt, stored only in the paired media scope."""
    from datetime import UTC, datetime
    from time import monotonic

    from buildlens.application.tools import Scope
    from buildlens.domain.tools import Receipt, Result
    from buildlens.infrastructure.persistence.tool_inventory import current_authority

    start = monotonic()
    scope = Scope(db.p, snapshot, "api")
    with db.sessions() as s:
        authority = current_authority(s, scope)
    packed, lineage, _ = db.search(req, snapshot=snapshot)
    content = packed.model_dump(mode="json")
    size = len(json.dumps(content).encode())
    if size > db.settings.tool_max_result_bytes:
        raise ToolError("MEDIA_TOOL_RESULT_LIMIT", "denied")
    disclosure = combine(lineage, content).model_dump(mode="json")
    invocation = uuid4()
    receipt = Receipt(
        invocation_id=invocation,
        name="media_search",
        version=1,
        project_id=db.p,
        snapshot_id=snapshot,
        caller="api",
        request_digest=digest(req.model_dump(mode="json")),
        result_digest=digest(content),
        result_bytes=size,
        observed_at=datetime.now(UTC).isoformat(),
        elapsed_ms=int((monotonic() - start) * 1000),
        outcome="completed",
        authority=authority,
        gaps=[*packed.missing, *(["incomplete_context"] if packed.incomplete_context else [])],
    )
    receipt.integrity_digest = digest(receipt.model_dump(mode="json", exclude={"integrity_digest"}))
    value: Data = Result(
        receipt=receipt, data=content, complete=not receipt.gaps, disclosure=disclosure
    ).model_dump(mode="json")
    with db.sessions.begin() as s:
        if current_authority(s, scope, lock=True) != authority:
            raise ToolError("MEDIA_SOURCE_CHANGED", "conflict")
        put(s, "media_interpretations", db.p, invocation, value, revision=req.revisions[0])
    return value
