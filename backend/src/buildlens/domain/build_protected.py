"""Paths whose content runs outside review, so a Build cannot edit them by default.

These files start code when someone commits, pushes, opens the project or enters a directory. The
owner can lift one for a single grant by naming it in ``WriteScope.unprotected`` and confirming
that grant from the terminal. Build scripts, test configuration and package manifests are ordinary
source and are not listed: they run only when someone starts them, and edits to them are common.
"""

from unicodedata import normalize

_ROOT = (
    ".github/workflows",
    ".github/actions",
    ".circleci",
    ".buildkite",
    ".woodpecker",
    ".woodpecker.yml",
    ".woodpecker.yaml",
    ".gitlab-ci.yml",
    ".gitlab-ci.yaml",
    ".gitlab/ci",
    ".travis.yml",
    ".drone.yml",
    "appveyor.yml",
    ".appveyor.yml",
    "azure-pipelines.yml",
    "azure-pipelines.yaml",
    ".azure-pipelines",
    "bitbucket-pipelines.yml",
    "jenkinsfile",
    ".forgejo/workflows",
    ".gitea/workflows",
)
_ANYWHERE = frozenset(
    {
        ".git",
        ".gitattributes",
        ".gitmodules",
        ".husky",
        ".githooks",
        ".envrc",
        ".direnvrc",
        ".pre-commit-config.yaml",
        ".pre-commit-config.yml",
        "lefthook.yml",
        "lefthook.yaml",
        ".lefthook.yml",
        ".lefthook.yaml",
        ".vscode",
        ".idea",
        ".devcontainer",
        ".devcontainer.json",
        ".mise.toml",
        "mise.toml",
        ".claude",
        ".cursor",
        ".codex",
        ".mcp.json",
    }
)


def path_identity(path: str) -> str:
    """One spelling per file on a case-insensitive, normalising filesystem."""
    return normalize("NFC", normalize("NFC", path).casefold())


def protected_by_default(path: str) -> bool:
    identity = path_identity(path)
    return any(
        identity == prefix or identity.startswith(prefix + "/") for prefix in _ROOT
    ) or not _ANYWHERE.isdisjoint(identity.split("/"))
