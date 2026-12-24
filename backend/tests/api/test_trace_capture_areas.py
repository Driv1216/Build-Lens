"""Request tracing is opt-in: every mutating project area is deliberately in or out."""

from buildlens.api.main import create_app
from buildlens.api.trace_capture import CAPTURED_AREAS, PRIVATE_PREFIXES, UNCAPTURED_AREAS
from buildlens.core.config import Settings


def test_every_mutating_project_area_is_classified() -> None:
    app = create_app(Settings(database_url="postgresql+psycopg://test@127.0.0.1:1/test"))
    areas = {
        path.split("/")[5]
        for path, operations in app.openapi()["paths"].items()
        if path.startswith("/api/v1/projects/{") and path.count("/") >= 5 and "post" in operations
    }
    assert len(areas) > 15
    unclassified = areas - CAPTURED_AREAS - PRIVATE_PREFIXES - UNCAPTURED_AREAS
    assert not unclassified, f"add to one set in api/trace_capture.py: {sorted(unclassified)}"
    assert not CAPTURED_AREAS & (PRIVATE_PREFIXES | UNCAPTURED_AREAS)
