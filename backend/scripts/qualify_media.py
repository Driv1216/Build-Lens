"""Bounded qualification fixtures. Run with an operator-reviewed, immutable local image ID."""

import argparse
import json
from io import BytesIO
from time import perf_counter

from PIL import Image, ImageDraw, ImageFont

from buildlens.domain.multimodal import layout
from buildlens.infrastructure.media_decoder import decode


def native_pdf() -> bytes:
    """One positioned native text line, deliberately above the sparse-page threshold."""
    command = b"BT /F1 18 Tf 24 112 Td (BuildLens Save must remain inside the viewport.) Tj ET"
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Count 1 /Kids [3 0 R] >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 600 160] "
        b"/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Length %d >>\nstream\n" % len(command) + command + b"\nendstream",
    ]
    raw = b"%PDF-1.4\n"
    offsets = []
    for i, obj in enumerate(objects, 1):
        offsets.append(len(raw))
        raw += b"%d 0 obj\n" % i + obj + b"\nendobj\n"
    xref = len(raw)
    raw += b"xref\n0 6\n0000000000 65535 f \n"
    raw += b"".join(b"%010d 00000 n \n" % i for i in offsets)
    return raw + b"trailer\n<< /Size 6 /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % xref


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("image")
    args = parser.parse_args()
    fixtures = {"native": native_pdf()}
    page = Image.new("RGB", (1000, 220), "white")
    ImageDraw.Draw(page).text(
        (32, 80), "Save the project", fill="black", font=ImageFont.load_default(size=50)
    )
    for kind in ("PNG", "JPEG", "PDF"):
        output = BytesIO()
        page.save(output, format=kind, resolution=144)
        fixtures[kind] = output.getvalue()
    for kind, data in fixtures.items():
        start = perf_counter()
        decoded = decode(data, args.image)
        regions = layout(tuple(p for p, _ in decoded))
        source = "native" if kind == "native" else "ocr"
        if len(decoded) != 1 or not any("Save" in r.text and source in r.sources for r in regions):
            raise ValueError("Fixture failed: " + kind)
        print(
            json.dumps(
                dict(
                    kind=kind,
                    image=args.image,
                    seconds=perf_counter() - start,
                    input_bytes=len(data),
                    canonical_bytes=len(decoded[0][1]),
                    sha=decoded[0][0].sha,
                    ocr=decoded[0][0].ocr,
                    regions=len(regions),
                )
            )
        )


if __name__ == "__main__":
    main()
