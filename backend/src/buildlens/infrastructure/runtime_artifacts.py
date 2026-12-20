"""Validate bounded protected screenshots before private retention or scoped serving."""

import struct
import zlib
from dataclasses import dataclass
from hashlib import sha256

from buildlens.application.tools import ToolError


@dataclass(frozen=True)
class PNG:
    digest: str
    bytes: int
    width: int
    height: int


def validate_png(data: bytes, expected: str, *, maximum: int = 1024**2) -> PNG:
    return _decode(data, expected, maximum, 2048, 1024**2)[0]


def validate_visual_png(
    data: bytes, expected: str, width: int, height: int, *, document: bool = False
) -> PNG:
    png, _, _ = _decode(
        data, expected, 8 * 1024**2 if document else 245760, 4096, 4194304 if document else 3100000
    )
    if (png.width, png.height) != (width, height):
        raise ToolError("VISUAL_DIMENSIONS_CHANGED", "integrity_failed")
    return png


def _decode(
    data: bytes, expected: str, maximum: int, axis: int, area: int
) -> tuple[PNG, bytes, int]:
    """Accept the single-frame 8-bit RGB/RGBA profile emitted by the measured driver.

    Check CRCs and the entire bounded deflate stream, rather than trusting extension,
    MIME or IHDR dimensions. No image codec or image-supplied code runs on the host.
    """

    def reject() -> None:
        raise ToolError("RUNTIME_CAPTURE_INVALID", "integrity_failed")

    if (
        not 0 < len(data) <= maximum
        or sha256(data).hexdigest() != expected
        or data[:8] != b"\x89PNG\r\n\x1a\n"
    ):
        reject()
    offset = 8
    header = None
    compressed = bytearray()
    ended = False
    image_started = False
    image_closed = False
    chunks = 0
    while offset < len(data):
        if offset + 12 > len(data) or chunks > 4096:
            reject()
        size = struct.unpack_from(">I", data, offset)[0]
        kind = data[offset + 4 : offset + 8]
        if size > maximum or offset + 12 + size > len(data):
            reject()
        payload = data[offset + 8 : offset + 8 + size]
        crc = struct.unpack_from(">I", data, offset + 8 + size)[0]
        if zlib.crc32(kind + payload) != crc or len(kind) != 4 or not kind.isalpha():
            reject()
        if header is None and kind != b"IHDR":
            reject()
        if kind == b"IHDR":
            if header is not None or size != 13:
                reject()
            width, height, depth, color, compression, filtering, interlace = struct.unpack(
                ">IIBBBBB", payload
            )
            if (
                not 0 < width <= axis
                or not 0 < height <= axis
                or width * height > area
                or depth != 8
                or color not in (2, 6)
                or (compression, filtering, interlace) != (0, 0, 0)
            ):
                reject()
            header = (width, height, 3 if color == 2 else 4)
        elif kind == b"IDAT":
            if image_closed:
                reject()
            image_started = True
            compressed.extend(payload)
        elif kind == b"IEND":
            if size or not image_started or offset + 12 != len(data):
                reject()
            ended = True
        else:
            if kind[:1].isupper() or kind in (b"acTL", b"fcTL", b"fdAT"):
                reject()
            if image_started:
                image_closed = True
        offset += 12 + size
        chunks += 1
    if not ended or header is None:
        reject()
    assert header is not None
    width, height, channels = header
    stride = 1 + width * channels
    expected_bytes = height * stride
    try:
        decoder = zlib.decompressobj()
        pixels = decoder.decompress(compressed, expected_bytes + 1)
    except zlib.error:
        reject()
        raise AssertionError("unreachable") from None
    if (
        len(pixels) != expected_bytes
        or not decoder.eof
        or decoder.unused_data
        or decoder.unconsumed_tail
        or any(pixels[row * stride] > 4 for row in range(height))
    ):
        reject()
    return PNG(expected, len(data), width, height), pixels, channels


def rgb(data: bytes) -> tuple[int, int, bytes]:
    """Undo PNG filters without loading untrusted image codecs in the API process."""
    png, raw, n = _decode(data, sha256(data).hexdigest(), 8 * 1024**2, 4096, 4194304)
    stride = png.width * n
    prior = bytearray(stride)
    result = bytearray()
    for offset in range(0, len(raw), stride + 1):
        kind = raw[offset]
        row = bytearray(raw[offset + 1 : offset + stride + 1])
        if kind:
            for i in range(stride):
                a = row[i - n] if i >= n else 0
                b = prior[i]
                if kind == 1:
                    delta = a
                elif kind == 2:
                    delta = b
                elif kind == 3:
                    delta = (a + b) // 2
                else:
                    c = prior[i - n] if i >= n else 0
                    pa, pb, pc = abs(b - c), abs(a - c), abs(a + b - 2 * c)
                    delta = a if pa <= pb and pa <= pc else b if pb <= pc else c
                row[i] = (row[i] + delta) & 255
        if n == 4:
            if any(alpha != 255 for alpha in row[3::4]):
                raise ToolError("VISUAL_ALPHA_UNSUPPORTED", "invalid")
            opaque = bytearray(row)
            del opaque[3::4]
            result.extend(opaque)
        else:
            result.extend(row)
        prior = row
    return png.width, png.height, bytes(result)
