"""Offline image entry point. No file paths, options or network supplied by clients."""

import base64
import csv
import hashlib
import io
import json
import math
import subprocess
import sys
import warnings

from PIL import Image, ImageOps

warnings.simplefilter("error", Image.DecompressionBombWarning)
Image.MAX_IMAGE_PIXELS = 4_194_304


def ocr(image):
    png = io.BytesIO()
    image.save(png, format="PNG")
    try:
        data = subprocess.run(
            ["/usr/bin/tesseract", "stdin", "stdout", "-l", "eng", "tsv"],
            input=png.getvalue(),
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=10,
            check=True,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return [], "unavailable"
    spans = []
    for row in csv.DictReader(io.StringIO(data.decode()), delimiter="\t", quoting=csv.QUOTE_NONE):
        if row["level"] != "5" or not row["text"].strip():
            continue
        x, y, w, h = [int(row[k]) for k in ("left", "top", "width", "height")]
        if w and h:
            spans.append(
                dict(
                    box=[x, y, x + w, y + h],
                    text=row["text"],
                    source="ocr",
                    confidence=max(0, int(float(row["conf"]))),
                )
            )
    return spans, "applied"


def render(content):
    if content.startswith(b"%PDF-"):
        import pypdfium2 as pdf

        doc = pdf.PdfDocument(content)
        if not 1 <= len(doc) <= 16:
            raise ValueError("Page limit")
        for page in doc:
            width, height = page.get_size()
            if page.get_rotation() or min(width, height) <= 0:
                raise ValueError("Unsupported rotation or extent")
            scale = min(2, 2000 / max(width, height))
            image = page.render(scale=scale, draw_annots=False).to_pil().convert("RGB")
            text = page.get_textpage()
            spans = []
            if text.count_chars() > 16000:
                raise ValueError("Glyph limit")
            for i in range(text.count_chars()):
                char = text.get_text_range(i, 1)
                if not char.strip():
                    continue
                left, bottom, right, top = text.get_charbox(i)
                x, y = max(0, int(left * scale)), max(0, int((height - top) * scale))
                r, b = (
                    min(image.width, math.ceil(right * scale)),
                    min(image.height, math.ceil((height - bottom) * scale)),
                )
                if r > x and b > y:
                    spans.append(dict(text=char, box=[x, y, r, b], source="native", confidence=100))
            yield image, spans
    else:
        image = Image.open(io.BytesIO(content), formats=["PNG", "JPEG"])
        if getattr(image, "n_frames", 1) != 1 or image.width * image.height > 4194304:
            raise ValueError("Image limit")
        rgba = ImageOps.exif_transpose(image).convert("RGBA")
        canvas = Image.new("RGB", rgba.size, "white")
        canvas.paste(rgba, mask=rgba.getchannel("A"))
        yield canvas, []


def main():
    data = sys.stdin.buffer.read(8388609)
    if not 0 < len(data) <= 8388608:
        raise ValueError("Size")
    pages = []
    pixels = 0
    for image, spans in render(data):
        pixels += image.width * image.height
        if pixels > 16777216:
            raise ValueError("Render limit")
        status = "unused"
        if len(spans) < 32 or any("\ufffd" in s["text"] for s in spans):
            words, status = ocr(image)
            spans.extend(words)
        output = io.BytesIO()
        image.info.clear()
        image.save(output, format="PNG")
        raw = output.getvalue()
        pages.append(
            dict(
                width=image.width,
                height=image.height,
                spans=spans,
                ocr=status,
                sha=hashlib.sha256(raw).hexdigest(),
                png=base64.b64encode(raw).decode(),
            )
        )
    print(json.dumps(dict(version="decoder.v1", sha=hashlib.sha256(data).hexdigest(), pages=pages)))


if __name__ == "__main__":
    main()
