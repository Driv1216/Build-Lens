"""Where process configuration may come from, and which variable names it recognises.

BuildLens runs inside and around repositories it does not trust, so a ``.env`` in the current
directory is never read. The file comes from ``BUILDLENS_ENV_FILE`` in the process environment, or
from the checkout this code belongs to.
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Iterable, Mapping
from difflib import get_close_matches
from pathlib import Path
from urllib.parse import unquote, urlsplit

PREFIX = "BUILDLENS_"
ENV_FILE_VARIABLE = "BUILDLENS_ENV_FILE"
# Read directly by commands, lab workers and test suites; they are not settings.
OTHER_VARIABLES = frozenset(
    {
        ENV_FILE_VARIABLE,
        "BUILDLENS_BUILD_TEST_DATABASE_URL",
        "BUILDLENS_CRITICAL_RECEIPTS",
        "BUILDLENS_INVESTIGATION_EVALUATION_DIR",
        "BUILDLENS_LAB_ADMIN_URL",
        "BUILDLENS_LAB_GUARD",
        "BUILDLENS_LAB_GUARD_TRACE",
        "BUILDLENS_LAB_PG_URL",
        "BUILDLENS_REAL_PROVIDER_TEST",
    }
)
TEST_PREFIX = "BUILDLENS_TEST_"


class ConfigurationSourceError(ValueError):
    """The configured environment file cannot be used."""


def _root_of(backend: Path) -> Path | None:
    source = backend / "src" / "buildlens" / "core" / "config.py"
    return backend.parent if source.is_file() else None


def checkout_root(package: Path | None = None) -> Path | None:
    """The BuildLens checkout this code runs from or was installed from, or None for a wheel.

    An installed copy is located through the ``direct_url.json`` its installer wrote beside it, not
    by searching parent directories, which an unrelated repository could imitate.
    """
    package = package or Path(__file__).resolve().parents[1]
    if package.parent.name == "src":
        return _root_of(package.parents[1])
    for record in sorted(package.parent.glob("buildlens-*.dist-info/direct_url.json")):
        try:
            url = urlsplit(json.loads(record.read_text(encoding="utf-8"))["url"])
        except (OSError, ValueError, KeyError, TypeError):
            continue
        if url.scheme == "file" and url.netloc in {"", "localhost"}:
            return _root_of(Path(unquote(url.path)))
    return None


def trusted_env_file(
    environment: Mapping[str, str] | None = None, root: Path | None = None
) -> Path | None:
    """The one environment file to load. An empty ``BUILDLENS_ENV_FILE`` disables file loading."""
    environment = os.environ if environment is None else environment
    configured = environment.get(ENV_FILE_VARIABLE)
    if configured is not None:
        if not configured.strip():
            return None
        path = Path(configured).expanduser()
        if not path.is_absolute():
            raise ConfigurationSourceError(f"{ENV_FILE_VARIABLE} must be an absolute path")
        if not path.is_file():
            raise ConfigurationSourceError(f"{ENV_FILE_VARIABLE} does not name a readable file")
        return path
    root = root or checkout_root()
    if root is None or not (root / ".env").is_file():
        return None
    return root / ".env"


def unknown_variables(names: Iterable[str], settings: Iterable[str]) -> list[str]:
    """One message for each ``BUILDLENS_*`` name nothing reads. Values are never included."""
    known = {PREFIX + name.upper() for name in settings}
    messages = []
    for name in sorted({item.upper() for item in names}):
        if (
            not name.startswith(PREFIX)
            or name in known | OTHER_VARIABLES
            or name.startswith(TEST_PREFIX)
        ):
            continue
        shown = name if re.fullmatch(r"[A-Z0-9_]{1,100}", name) else ascii(name[:100])
        close = get_close_matches(name, sorted(known), n=1, cutoff=0.85)
        hint = f"; did you mean {close[0]}?" if close else ""
        messages.append(f"{shown} is not a BuildLens setting and has no effect{hint}")
    return messages
