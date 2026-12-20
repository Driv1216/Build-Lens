"""Use only the disposable Alembic fixture. The codec boundary is stubbed here."""

from datetime import UTC, datetime
from hashlib import sha256
from uuid import UUID, uuid4

import pytest
from sqlalchemy import Engine, text
from sqlalchemy.orm import sessionmaker

from buildlens.application.multimodal import Search
from buildlens.application.tools import ToolError
from buildlens.core.config import Settings
from buildlens.domain.experiments import Revision
from buildlens.domain.multimodal import Admission, Page, Span
from buildlens.infrastructure.evaluation.media import groups
from buildlens.infrastructure.persistence import media, visual
from buildlens.infrastructure.persistence.models import ProjectRecord
from tests.unit.test_milestone_f import png

pytestmark = pytest.mark.integration


def test_publication_reconciliation_lineage_and_revocation(
    pg_engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    factory = sessionmaker(pg_engine)
    p, other = uuid4(), uuid4()
    with factory.begin() as s:
        for key in (p, other):
            s.add(
                ProjectRecord(
                    id=key, name="Private", root_path="/" + str(key), updated_at=datetime.now(UTC)
                )
            )
    store = media.Media(
        factory,
        p,
        Settings(
            database_url="postgresql+psycopg://test@127.0.0.1:1/test", media_encoder_path=None
        ),
    )
    data = png(390, 844)
    sha = sha256(data).hexdigest()
    admission = Admission(purpose="design", consent=True, mime="image/png", sha=sha)
    page = Page(
        width=390,
        height=844,
        sha=sha,
        ocr="applied",
        spans=(Span(text="Save", box=(2, 3, 60, 28), source="ocr", confidence=93),),
    )
    monkeypatch.setattr(media, "decode", lambda *_: ((page, data),))
    with monkeypatch.context() as patch:
        patch.setattr(store, "publish", lambda key: None)
        root = store.admit(admission, data)
    with factory.begin() as s:
        with pytest.raises(ToolError):
            media.blob(s, p, root, 1)
        s.execute(
            text(
                "UPDATE media_revisions SET updated_at=now()-interval '2 hours' WHERE project_id=:p"
            ),
            dict(p=p),
        )
    assert store.reconcile() == [root]
    child = store.admit(
        admission.model_copy(update=dict(parent=root, classification="approval_required")), data
    )
    packed, policies, _ = store.search(
        Search(query="Save", revisions=(root, child), modality="lexical")
    )
    assert len(packed.items) == 2 and all(not d.external() for d in policies)
    with factory.begin() as s:
        assert media.blob(s, p, root, 1) == data
        with pytest.raises(ToolError):
            media.blob(s, other, root, 1)
        review = visual.approve(s, p, child, 1, None)
        active = UUID(visual.approve(s, p, child, 1, review["confirmation"])["id"])
        assert visual.reference(s, p, active)["sha"] == sha
        s.execute(
            text("UPDATE visual_references SET revoked_at=now() WHERE project_id=:p AND id=:id"),
            dict(p=p, id=active),
        )
        with pytest.raises(ToolError):
            visual.reference(s, p, active)
        cases = [
            dict(
                name=x,
                cluster=x,
                stratum="layout",
                snapshot=str(uuid4()),
                query="Save",
                oracle=dict(outcome="returned"),
                provenance=sha,
                media=dict(
                    revision=str(rev),
                    document_family=x * 64,
                    component=x * 64,
                    application_state=x * 64,
                    mutation_family=x * 64,
                    scenario_family=x * 64,
                ),
            )
            for x, rev in (("a", root), ("b", child))
        ]
        dataset = Revision.model_validate(
            dict(name="layout", family="retrieval", rubric=sha, split="holdout", cases=cases)
        )
        with pytest.raises(ToolError, match="MEDIA_CLUSTER_SPLIT"):
            groups(s, p, dataset)
