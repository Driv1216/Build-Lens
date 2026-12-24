"""A published review body is recorded as text BuildLens composed, and still needs approval."""

import asyncio
from typing import Any, cast
from uuid import uuid4

from buildlens.application.external_disclosure import ReceiptDisclosure
from buildlens.domain.external import ContentSource, PreviewRequest
from buildlens.infrastructure.reviews_runtime import ExternalPullRequests


def test_review_body_names_its_own_source(monkeypatch: Any) -> None:
    seen: list[PreviewRequest] = []

    class Service:
        async def preview(
            self, project: Any, actor: Any, request: PreviewRequest
        ) -> dict[str, Any]:
            seen.append(request)
            return {}

    monkeypatch.setattr(ExternalPullRequests, "_service", lambda _: Service())
    adapter = object.__new__(ExternalPullRequests)
    asyncio.run(
        adapter.preview_review(uuid4(), cast(Any, None), uuid4(), uuid4(), 1, {"body": "text"}, ())
    )
    assert seen[0].content_sources == (ContentSource(kind="generated_review", field="body"),)


def test_generated_text_needs_approval_like_operator_text() -> None:
    resolver = ReceiptDisclosure(None, None)  # type: ignore[arg-type]
    generated, typed = (
        resolver.resolve(uuid4(), ContentSource(kind=kind, field="body"), "text")
        for kind in ("generated_review", "operator_input")
    )
    assert generated.classification == typed.classification == "approval_required"
    assert generated.dependencies != typed.dependencies
