"""OCI inputs must never gain host path authority while building the sealed root."""

import io
import tarfile
from pathlib import Path

import pytest

from scripts.assemble_browser_root import Entry, Overlay


def layer(tmp_path: Path, name: str, items: list[tuple[str, str, str | bytes]]) -> Path:
    path = tmp_path / name
    with tarfile.open(path, "w") as archive:
        for path_name, kind, value in items:
            item = tarfile.TarInfo(path_name)
            item.mode = 0o6755
            if kind == "symlink":
                assert isinstance(value, str)
                item.type, item.linkname = tarfile.SYMTYPE, value
                archive.addfile(item)
            else:
                assert isinstance(value, bytes)
                item.size = len(value)
                archive.addfile(item, io.BytesIO(value))
    return path


def test_absolute_linux_links_are_virtual_and_cannot_write_host(tmp_path: Path) -> None:
    overlay = Overlay(tmp_path / "objects")
    source = layer(
        tmp_path,
        "one.tar",
        [
            ("usr/bin/python", "file", b"linux"),
            ("bin", "symlink", "/usr/bin"),
            ("bin/other", "file", b"not executed"),
        ],
    )
    overlay.layer(source)
    assert overlay.entries["usr/bin/other"].kind == "file"
    assert overlay.entries["usr/bin/python"].mode == 0o755
    assert not (tmp_path / "objects/bin").exists()
    stream = io.BytesIO()
    overlay.write_tar(stream)
    with tarfile.open(fileobj=io.BytesIO(stream.getvalue())) as archive:
        assert archive.getmember("bin").linkname == "/usr/bin"
        content = archive.extractfile("usr/bin/other")
        assert content is not None and content.read() == b"not executed"
    assert all(not path.is_symlink() for path in (tmp_path / "objects").iterdir())


def test_whiteouts_affect_previous_layer_only_and_remove_descendants(tmp_path: Path) -> None:
    overlay = Overlay(tmp_path / "objects")
    overlay.layer(
        layer(tmp_path, "one.tar", [("dir/old", "file", b"old"), ("remove/child", "file", b"old")])
    )
    overlay.layer(
        layer(
            tmp_path,
            "two.tar",
            [
                ("dir/new", "file", b"new"),
                ("dir/.wh..wh..opq", "file", b""),
                (".wh.remove", "file", b""),
            ],
        )
    )
    assert set(overlay.entries) == {"dir/new"}


def test_traversal_cycles_and_escape_are_denied(tmp_path: Path) -> None:
    overlay = Overlay(tmp_path / "objects")
    with pytest.raises(ValueError):
        overlay.layer(layer(tmp_path, "bad.tar", [("../escaped", "file", b"bad")]))
    overlay.entries["escape"] = Entry("symlink", 0o777, "../../outside")
    with pytest.raises(ValueError):
        overlay.resolve("escape/file")
    overlay.entries["cycle"] = Entry("symlink", 0o777, "cycle")
    with pytest.raises(ValueError):
        overlay.resolve("cycle/file")
    assert not (tmp_path / "escaped").exists()
