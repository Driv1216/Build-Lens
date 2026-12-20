"""Only an operator-qualified local image ID can launch native codecs."""

import base64
import json
import os
import re
import selectors
import subprocess
import tempfile
from hashlib import sha256
from time import monotonic
from uuid import uuid4

from buildlens.application.tools import ToolError
from buildlens.domain.multimodal import Page
from buildlens.infrastructure.runtime_artifacts import validate_visual_png


def decode(data: bytes, image: str | None) -> tuple[tuple[Page, bytes], ...]:
    if not image or not re.fullmatch("sha256:[0-9a-f]{64}", image):
        raise ToolError("MEDIA_DECODER_UNQUALIFIED", "denied")
    name = "buildlens-media-" + uuid4().hex
    cmd = [
        "/usr/local/bin/docker",
        "run",
        "--rm",
        "--pull=never",
        "-i",
        "--name",
        name,
        "--network=none",
        "--read-only",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
        "--user=65534:65534",
        "--memory=512m",
        "--memory-swap=512m",
        "--cpus=1",
        "--pids-limit=32",
        "--ulimit",
        "nofile=64:64",
        "--log-driver=none",
        "--tmpfs",
        "/tmp:rw,noexec,nosuid,nodev,size=32m",
        image,
    ]
    with tempfile.TemporaryFile() as source, selectors.DefaultSelector() as selector:
        source.write(data)
        source.seek(0)
        with subprocess.Popen(
            cmd, stdin=source, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL
        ) as proc:
            assert proc.stdout
            selector.register(proc.stdout, selectors.EVENT_READ)
            end = monotonic() + 45
            buf = bytearray()
            try:
                while monotonic() < end and selector.select(max(0, end - monotonic())):
                    block = os.read(proc.stdout.fileno(), 65536)
                    if not block:
                        break
                    buf.extend(block)
                    if len(buf) > 24 * 1024**2:
                        raise ValueError("Decoder output limit")
                else:
                    raise ValueError("Decoder deadline")
                if proc.wait(timeout=max(0.01, end - monotonic())):
                    raise ValueError("Decoder failed")
            finally:
                if proc.poll() is None:
                    proc.kill()
                    subprocess.run([cmd[0], "rm", "-f", name], timeout=5, capture_output=True)
    obj = json.loads(buf)
    if (
        not isinstance(obj, dict)
        or obj.get("version") != "decoder.v1"
        or obj.get("sha") != sha256(data).hexdigest()
        or not 1 <= len(obj["pages"]) <= 16
    ):
        raise ValueError("Decoder binding")
    result = []
    for payload in obj["pages"]:
        raw = base64.b64decode(payload.pop("png"), validate=True)
        page = Page.model_validate(payload)
        validate_visual_png(raw, page.sha, page.width, page.height, document=True)
        result.append((page, raw))
    if sum(p.width * p.height for p, _ in result) > 16777216:
        raise ValueError("Total pixel limit")
    return tuple(result)
