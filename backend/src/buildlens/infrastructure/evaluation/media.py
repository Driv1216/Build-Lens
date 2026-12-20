"""Private provenance keys supplement native query and trace membership."""

from typing import Any
from uuid import UUID, uuid5

from sqlalchemy import text
from sqlalchemy.orm import Session

from buildlens.application.tools import ToolError
from buildlens.domain.experiments import Revision
from buildlens.domain.source import digest
from buildlens.infrastructure.persistence.media import checked, put, revision


def groups(s: Session, project: UUID, dataset: Revision) -> set[str]:
    clusters: dict[str, str] = {}
    for case in dataset.cases:
        media = case.media
        if not media:
            continue
        info = revision(s, project, media.revision)
        ids = {digest(["media", v]) for v in [info["root"], info["sha"]]}
        for field, value in media.model_dump(
            mode="json", exclude={"revision", "observation", "classification"}
        ).items():
            if value:
                ids.add(digest([field, value]))
        for sha in s.scalars(
            text("""SELECT sha FROM media_blobs WHERE project_id=:p AND revision=:id"""),
            dict(p=project, id=media.revision),
        ):
            ids.add(digest(["media", sha]))
        if media.observation:
            native = checked(
                s.execute(
                    text("""SELECT payload,fingerprint FROM visual_observations
                WHERE project_id=:p AND id=:id"""),
                    dict(p=project, id=media.observation),
                ).first()
            )
            if case.snapshot and native["snapshot"] != str(case.snapshot):
                raise ToolError("MEDIA_SOURCE_CHANGED", "conflict")
            ids.update(
                (
                    digest(["media", native["frame"]["digest"]]),
                    digest(["scenario", native["job"]]),
                    digest(["journey", native["journey"]]),
                    digest(["target", native["target"]]),
                    digest(["state", native["snapshot"], native["profile"]["state"]]),
                )
            )
        for identity in ids:
            if clusters.setdefault(identity, case.cluster) != case.cluster:
                raise ToolError("MEDIA_CLUSTER_SPLIT", "invalid")
    return set(clusters)


def persist(s: Session, p: UUID, dataset: UUID, split: str, identities: set[str]) -> None:
    for key in sorted(identities):
        identifier = uuid5(dataset, "media/" + key)
        if not s.scalar(
            text("SELECT id FROM evaluation_media_groups WHERE project_id=:p AND id=:id"),
            dict(p=p, id=identifier),
        ):
            put(
                s,
                "evaluation_media_groups",
                p,
                identifier,
                dict(classification="local_only", dependencies=[key]),
                dataset=dataset,
                identity_digest=key,
                split=split,
            )


def metrics(required: dict[str, set[str]], retained: dict[str, list[str]]) -> dict[str, Any]:
    hits = {role: values <= set(retained.get(role, [])) for role, values in required.items()}
    items = [i for group in retained.values() for i in group]
    return dict(
        complete=bool(hits) and all(hits.values()),
        roles=hits,
        role_coverage=sum(hits.values()) / len(hits) if hits else None,
        redundancy=1 - len(set(items)) / len(items) if items else None,
    )


def projection(s: Session, project: UUID, keys: set[UUID]) -> str:
    """Bind the selected region index, vector values and graph to the registered arms."""
    rows = s.execute(
        text("""SELECT revision,encoder,count(*),
        encode(sha256(convert_to(string_agg(encode(sha256(
            convert_to(fingerprint || COALESCE(embedding::text,''),'UTF8')),'hex'),
                ',' ORDER BY id),'UTF8')),'hex')
        FROM media_regions WHERE project_id=:p AND revision=ANY(:keys)
        GROUP BY revision,encoder UNION ALL
        SELECT revision,'relationship',count(*),
            encode(sha256(convert_to(string_agg(fingerprint,',' ORDER BY id),'UTF8')),'hex')
        FROM media_relationships WHERE project_id=:p AND revision=ANY(:keys)
        GROUP BY revision ORDER BY 1,2"""),
        dict(p=project, keys=list(keys)),
    )
    return digest([[str(r), name, n, fp] for r, name, n, fp in rows])
