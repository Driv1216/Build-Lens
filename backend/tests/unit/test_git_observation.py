"""Onboarding never runs a program that a repository names, whatever the name looks like."""

import os
import subprocess
from pathlib import Path

import pytest

from buildlens.infrastructure.discovery.filesystem import LocalRepositoryInspector
from buildlens.infrastructure.discovery.git import observe_repository

ENV = {
    "PATH": "/usr/bin:/bin:/opt/homebrew/bin:/usr/local/bin",
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_AUTHOR_NAME": "t",
    "GIT_AUTHOR_EMAIL": "t@example.invalid",
    "GIT_COMMITTER_NAME": "t",
    "GIT_COMMITTER_EMAIL": "t@example.invalid",
}


def git(root: Path, *arguments: str, check: bool = True) -> str:
    return subprocess.run(
        ["git", *arguments], cwd=root, env=ENV, check=check, capture_output=True, text=True
    ).stdout.strip()


def repository(root: Path, *init: str) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    git(root, "init", "-q", "-b", "main", *init)
    (root / "a.txt").write_text("one\n")
    git(root, "add", "a.txt")
    git(root, "commit", "-qm", "first")
    return root.resolve()


@pytest.fixture
def marker(tmp_path: Path) -> Path:
    return tmp_path / "executed"


def program(tmp_path: Path, marker: Path) -> str:
    path = tmp_path / "program.sh"
    path.write_text(f'#!/bin/sh\necho "$0 $*" >> "{marker}"\ncat\n')
    path.chmod(0o755)
    return str(path)


def modify(root: Path) -> None:
    # Same size as the committed content, so Git must hash the file to decide.
    (root / "a.txt").write_text("two\n")
    os.utime(root / "a.txt", (1, 1))


@pytest.mark.parametrize(
    "subsection",
    ["plain", "a=b", "a=b.clean=", "=", "a.b", 'q\\"uote', "a\\nb", " spaced ", "é", "x\ty"],
)
@pytest.mark.parametrize("key", ["clean", "process"])
def test_filters_with_any_name_never_run(
    tmp_path: Path, marker: Path, subsection: str, key: str
) -> None:
    root = repository(tmp_path / "repository")
    command = program(tmp_path, marker)
    name = subsection.replace('\\"', '"').replace("\\n", "n")
    with (root / ".git/config").open("a") as stream:
        stream.write(f'[filter "{subsection}"]\n\t{key} = {command}\n\trequired = true\n')
    # Attribute names cannot express every subsection, so the catch-all uses the plain spelling.
    attribute = name if name.strip() == name and not set(name) & set(' "\t') else "plain"
    (root / ".gitattributes").write_text(f"* filter={attribute}\n")
    modify(root)

    value = observe_repository(str(root), 10)

    assert not marker.exists()
    assert value.state == "available" and value.dirty is True and value.branch == "main"
    assert value.head == git(root, "rev-parse", "HEAD")


def test_the_hostile_filter_is_live_under_plain_git(tmp_path: Path, marker: Path) -> None:
    root = repository(tmp_path / "repository")
    with (root / ".git/config").open("a") as stream:
        stream.write(f'[filter "a=b"]\n\tclean = {program(tmp_path, marker)}\n')
    (root / ".gitattributes").write_text("* filter=a=b\n")
    modify(root)
    git(root, "-c", "filter.a=b.clean=", "status", "--porcelain")
    assert marker.exists()


def test_a_real_newline_in_a_name_fails_closed(tmp_path: Path, marker: Path) -> None:
    root = repository(tmp_path / "repository")
    with (root / ".git/config").open("a") as stream:
        stream.write(f'[filter "a\nb"]\n\tclean = {program(tmp_path, marker)}\n')
    modify(root)
    value = observe_repository(str(root), 10)
    assert not marker.exists()
    assert value.state == "unavailable" and value.dirty is None
    result = LocalRepositoryInspector().inspect(str(root))
    assert [warning.code for warning in result.warnings] == ["GIT_UNAVAILABLE"]
    assert not marker.exists()


def test_every_other_configured_program_is_inert(tmp_path: Path, marker: Path) -> None:
    root = repository(tmp_path / "repository")
    command = program(tmp_path, marker)
    hooks = tmp_path / "hooks"
    hooks.mkdir()
    for name in ("post-index-change", "fsmonitor-watchman", "pre-commit"):
        for directory in (hooks, root / ".git/hooks"):
            directory.mkdir(exist_ok=True)
            (directory / name).write_text(Path(command).read_text())
            (directory / name).chmod(0o755)
    settings = f"""
[core]
\tfsmonitor = {command}
\thooksPath = {hooks}
\tpager = {command}
\tsshCommand = {command}
\taskPass = {command}
\tattributesFile = {tmp_path}/attributes
[hook "x"]
\tcommand = {command}
\tevent = post-index-change
[credential]
\thelper = !{command}
[diff "t=x"]
\ttextconv = {command}
\tcommand = {command}
[diff]
\texternal = {command}
[merge "t"]
\tdriver = {command}
[pager]
\tstatus = {command}
[alias]
\tstatus = !{command}
[gpg]
\tprogram = {command}
[remote "origin"]
\turl = ext::{command}
\tpromisor = true
\tpartialclonefilter = blob:none
[extensions]
\tpartialClone = origin
\tworktreeConfig = true
[filter "in=line"]
\tclean = {command}
"""
    included = tmp_path / "included"
    included.write_text(settings)
    (tmp_path / "attributes").write_text("* filter=in=line\n")
    with (root / ".git/config").open("a") as stream:
        stream.write(
            settings
            + f'[include]\n\tpath = {included}\n[includeIf "gitdir:/"]\n\tpath = {included}\n'
        )
    (root / ".git/config.worktree").write_text(settings)
    (root / ".git/info/attributes").write_text("* filter=in=line diff=t=x\n")
    (root / ".gitattributes").write_text("* filter=in=line diff=t=x merge=t\n")
    git(root, "status", "--porcelain", check=False)
    assert marker.exists(), "the control repository must be able to run programs"
    marker.unlink()
    modify(root)

    value = observe_repository(str(root), 10)
    result = LocalRepositoryInspector().inspect(str(root))

    assert not marker.exists()
    assert value.state == "available" and value.dirty is True
    assert result.git_metadata.dirty is True


def test_nested_and_linked_repositories_cannot_run_programs(tmp_path: Path, marker: Path) -> None:
    root = repository(tmp_path / "repository")
    command = program(tmp_path, marker)
    nested = repository(root / "nested")
    linked = tmp_path / "linked"
    git(root, "worktree", "add", "-q", "-b", "side", str(linked))
    hostile = f'[filter "a=b"]\n\tclean = {command}\n[core]\n\tfsmonitor = {command}\n'
    for config in (nested / ".git/config", root / ".git/config"):
        with config.open("a") as stream:
            stream.write(hostile)
    for directory in (root, nested, linked):
        (directory / ".gitattributes").write_text("* filter=a=b\n")
        modify(directory)
    git(root, "add", "-f", "nested", check=False)
    marker.unlink(missing_ok=True)

    assert observe_repository(str(root), 10).dirty is True
    side = observe_repository(str(linked.resolve()), 10)
    assert (side.state, side.branch, side.dirty) == ("available", "side", True)
    assert side.head == git(linked, "rev-parse", "HEAD")
    assert not marker.exists()


def test_ordinary_observations_match_git(tmp_path: Path) -> None:
    root = repository(tmp_path / "repository")
    head = git(root, "rev-parse", "HEAD")
    clean = observe_repository(str(root), 10)
    assert clean == type(clean)("available", str(root), "main", head, False)

    git(root, "pack-refs", "--all")
    git(root, "gc", "-q")
    assert observe_repository(str(root), 10) == clean

    (root / ".git/info/exclude").write_text("ignored.txt\n")
    (root / "ignored.txt").write_text("x")
    assert observe_repository(str(root), 10).dirty is False
    (root / "new.txt").write_text("x")
    assert observe_repository(str(root), 10).dirty is True
    (root / "new.txt").unlink()

    # A rewrite with an unchanged size right after the commit is still noticed.
    (root / "a.txt").write_text("two\n")
    assert observe_repository(str(root), 10).dirty is True
    git(root, "checkout", "-q", "a.txt")

    child = root / "sub"
    child.mkdir()
    assert observe_repository(str(child), 10) == clean
    (child / "file").write_text("x")
    assert observe_repository(str(child), 10).dirty is True
    (child / "file").unlink()

    git(root, "checkout", "-q", "--detach")
    detached = observe_repository(str(root), 10)
    assert (detached.branch, detached.head, detached.dirty) == (None, head, False)


def test_unborn_absent_and_unsupported_repositories(tmp_path: Path) -> None:
    empty = tmp_path / "empty"
    empty.mkdir()
    git(empty, "init", "-q", "-b", "main")
    value = observe_repository(str(empty.resolve()), 10)
    assert (value.state, value.branch, value.head, value.dirty) == (
        "available",
        "main",
        None,
        False,
    )
    plain = tmp_path / "plain"
    plain.mkdir()
    assert observe_repository(str(plain.resolve()), 10).state == "not_repository"
    (plain / ".git").write_text("gitdir: /nonexistent\n")
    assert observe_repository(str(plain.resolve()), 10).state == "not_repository"

    root = repository(tmp_path / "future")
    git(root, "config", "core.repositoryformatversion", "1")
    git(root, "config", "extensions.unknownThing", "true")
    assert observe_repository(str(root), 10).state == "unavailable"

    piped = repository(tmp_path / "piped")
    (piped / ".git/config").unlink()
    os.mkfifo(piped / ".git/config")
    assert observe_repository(str(piped), 10).state == "unavailable"


@pytest.mark.parametrize(
    "init", [("--object-format=sha256",), ("--ref-format=reftable",)], ids=["sha256", "reftable"]
)
def test_repository_format_extensions(tmp_path: Path, init: tuple[str, ...]) -> None:
    probe = tmp_path / "probe"
    probe.mkdir()
    if subprocess.run(["git", "init", "-q", *init], cwd=probe, env=ENV).returncode:
        pytest.skip("this Git does not support the format")
    root = repository(tmp_path / "repository", *init)
    value = observe_repository(str(root), 10)
    assert (value.state, value.branch, value.dirty) == ("available", "main", False)
    assert value.head == git(root, "rev-parse", "HEAD")


def test_a_split_index_is_captured(tmp_path: Path) -> None:
    root = repository(tmp_path / "repository")
    git(root, "update-index", "--split-index")
    assert list((root / ".git").glob("sharedindex.*"))
    assert observe_repository(str(root), 10).dirty is False
