from uuid import uuid4

import pytest

from buildlens.cli import observability


def test_bounded_advance_stops_at_an_external_cursor_change(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    posts: list[object] = []
    heads = iter([0, 2])

    def endpoint(api: str, path: str, body: object | None = None) -> dict[str, object]:
        if body is None:
            return {"payload": {"cursor": next(heads)}, "state": "ready", "fingerprint": "a" * 64}
        posts.append(body)
        return {"state": "scored", "observed": {"gaps": []}}

    monkeypatch.setattr(observability, "call_endpoint", endpoint)
    experiment = uuid4()
    observability.advance_trials(uuid4(), experiment, 3)
    assert posts == [{"experiment": str(experiment), "fingerprint": "a" * 64, "action": "advance"}]


def test_bounded_advance_does_not_retry_an_error(monkeypatch: pytest.MonkeyPatch) -> None:
    posts: list[object] = []

    def endpoint(api: str, path: str, body: object | None = None) -> dict[str, object]:
        if body is None:
            return {"payload": {"cursor": len(posts)}, "state": "ready", "fingerprint": "a" * 64}
        posts.append(body)
        return {"state": "error"}

    monkeypatch.setattr(observability, "call_endpoint", endpoint)
    observability.advance_trials(uuid4(), uuid4(), 8)
    assert len(posts) == 1
