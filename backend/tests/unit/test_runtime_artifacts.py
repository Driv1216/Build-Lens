"""Protected captures remain untrusted image bytes at the host retention boundary."""

import struct
import zlib
from hashlib import sha256

import pytest

from buildlens.application.tools import ToolError
from buildlens.infrastructure.runtime_artifacts import validate_png


def chunk(kind: bytes, payload: bytes) -> bytes:
    return (
        struct.pack(">I", len(payload))
        + kind
        + payload
        + struct.pack(">I", zlib.crc32(kind + payload))
    )


def png(width: int = 2, height: int = 1, pixels: bytes = b"\x00\xff\x00\xff\x00\x00\x00") -> bytes:
    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", zlib.compress(pixels))
        + chunk(b"IEND", b"")
    )


def test_valid_capture_requires_exact_digest_dimensions_and_size() -> None:
    data = png()
    observed = validate_png(data, sha256(data).hexdigest(), maximum=1024)
    assert (observed.width, observed.height, observed.bytes) == (2, 1, len(data))
    with pytest.raises(ToolError):
        validate_png(data, "a" * 64)
    with pytest.raises(ToolError):
        validate_png(data, sha256(data).hexdigest(), maximum=len(data) - 1)


@pytest.mark.parametrize(
    "data",
    [
        png(2049),
        png(2048, 2048),
        png(pixels=b"\x05" + b"\x00" * 6),
        png(pixels=b"\x00" * (2 * 1024**2)),
        png() + png(),
        png()[:-1] + b"\x01",
        png(pixels=b"\x00"),
    ],
)
def test_bombs_bad_crc_invalid_rows_and_trailing_frames_are_rejected(data: bytes) -> None:
    with pytest.raises(ToolError):
        validate_png(data, sha256(data).hexdigest())
