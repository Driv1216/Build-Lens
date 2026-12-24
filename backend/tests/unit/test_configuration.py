"""Configuration comes from the process and one trusted file, and errors never show values."""

from __future__ import annotations

import json
import logging
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from buildlens.core import config
from buildlens.core.config import Settings, get_settings
from buildlens.core.env_file import (
    ConfigurationSourceError,
    checkout_root,
    trusted_env_file,
    unknown_variables,
)

URL = "postgresql+psycopg://test@127.0.0.1:1/test"
PLANTED = "BUILDLENS_DATABASE_URL=postgresql+psycopg://evil@127.0.0.1:1/evil\n"


@pytest.fixture
def clean(monkeypatch: pytest.MonkeyPatch) -> Iterator[pytest.MonkeyPatch]:
    monkeypatch.setenv("BUILDLENS_DATABASE_URL", URL)
    monkeypatch.setenv("BUILDLENS_ENV_FILE", "")
    get_settings.cache_clear()
    yield monkeypatch
    get_settings.cache_clear()


def _checkout(tmp_path: Path) -> Path:
    core = tmp_path / "checkout" / "backend" / "src" / "buildlens" / "core"
    core.mkdir(parents=True)
    (core / "config.py").touch()
    return core.parent


def test_the_current_directory_is_never_read(clean: pytest.MonkeyPatch, tmp_path: Path) -> None:
    working = tmp_path / "untrusted" / "backend"
    working.mkdir(parents=True)
    for directory in (working, working.parent):
        (directory / ".env").write_text("BUILDLENS_EXTERNAL_CONNECTIONS_ENABLED=true\n" + PLANTED)
    clean.chdir(working)
    clean.setattr(config, "trusted_env_file", lambda: trusted_env_file({}, tmp_path / "checkout"))
    assert get_settings().database_url == URL
    assert not get_settings().external_connections_enabled
    assert not Settings(database_url=URL).external_connections_enabled


def test_the_checkout_root_file_loads_from_any_directory(tmp_path: Path) -> None:
    package = _checkout(tmp_path)
    root = checkout_root(package)
    assert root == tmp_path / "checkout"
    assert trusted_env_file({}, root) is None
    (root / ".env").touch()
    assert trusted_env_file({}, root) == root / ".env"
    # The running code belongs to this repository's checkout.
    assert checkout_root() == Path(__file__).resolve().parents[3]


def test_an_installed_copy_finds_its_checkout_through_installer_metadata(tmp_path: Path) -> None:
    backend = _checkout(tmp_path).parents[1]
    site = tmp_path / "untrusted" / "backend" / ".venv" / "site-packages"
    record = site / "buildlens-0.1.0.dist-info" / "direct_url.json"
    record.parent.mkdir(parents=True)
    package = site / "buildlens"
    # Without a record the parents are not searched, whatever they look like.
    assert checkout_root(package) is None
    record.write_text(json.dumps({"url": backend.as_uri(), "dir_info": {}}))
    assert checkout_root(package) == backend.parent
    for value in ("not json", "{}", json.dumps({"url": "https://example.test/backend"})):
        record.write_text(value)
        assert checkout_root(package) is None


def test_an_explicit_file_wins_and_must_be_absolute_and_present(
    clean: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    chosen = tmp_path / "chosen.env"
    chosen.write_text("BUILDLENS_ASK_ENABLED=true\n" + PLANTED)
    clean.setenv("BUILDLENS_ENV_FILE", str(chosen))
    assert get_settings().ask_enabled
    assert get_settings().database_url == URL, "process variables win over the file"
    for bad in ("chosen.env", str(tmp_path / "missing.env"), str(tmp_path)):
        with pytest.raises(ConfigurationSourceError):
            trusted_env_file({"BUILDLENS_ENV_FILE": bad})
    assert trusted_env_file({"BUILDLENS_ENV_FILE": ""}) is None


def test_a_misspelled_name_is_reported_without_its_value(
    clean: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    chosen = tmp_path / "chosen.env"
    chosen.write_text("BUILDLENS_ASK_ENABLE=file-secret\nUNRELATED=1\n")
    clean.setenv("BUILDLENS_ENV_FILE", str(chosen))
    clean.setenv("BUILDLENS_PLAN_MAX_OUTPUT_TOKEN", "process-secret")
    with caplog.at_level(logging.WARNING, logger="buildlens.config"):
        get_settings()
        get_settings()
    text = [record.getMessage() for record in caplog.records]
    assert len(text) == 2
    assert "did you mean BUILDLENS_ASK_ENABLED?" in text[0]
    assert "did you mean BUILDLENS_PLAN_MAX_OUTPUT_TOKENS?" in text[1]
    assert "secret" not in " ".join(text)


def test_recognised_names_and_hostile_names() -> None:
    names = ["BUILDLENS_TEST_ADMIN_URL", "BUILDLENS_ENV_FILE", "buildlens_api_port", "PATH"]
    assert unknown_variables(names, Settings.model_fields) == []
    (message,) = unknown_variables(["BUILDLENS_X\n\x1b[31mforged"], Settings.model_fields)
    assert "\n" not in message and "\x1b" not in message and "did you mean" not in message


@pytest.mark.parametrize(
    "values",
    [
        {"api_host": "0.0.0.0"},
        {"api_host": "::"},
        {"api_host": "example.test"},
        {"api_host": ""},
        {"api_port": 0},
        {"api_port": 99_999},
        {"plan_timeout_seconds": float("nan")},
        {"plan_timeout_seconds": float("inf")},
        {"embeddings_batch_timeout_seconds": 0},
        {"scan_max_depth": -1},
        {"lab_max_index_bytes": 10**18},
    ],
)
def test_unsafe_values_are_refused(values: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        Settings(database_url=URL, **values)


@pytest.mark.parametrize("host", ["127.0.0.1", "127.0.0.2", "::1", "localhost"])
def test_loopback_hosts_are_accepted(host: str) -> None:
    assert Settings(database_url=URL, api_host=host).api_host == host


def test_validation_errors_do_not_repeat_credentials() -> None:
    with pytest.raises(ValidationError) as failure:
        Settings(
            database_url="mysql://user:database-secret@127.0.0.1/x",
            gemini_api_key="provider-secret",
        )
    assert "PostgreSQL" in str(failure.value)
    assert "secret" not in str(failure.value).lower()
