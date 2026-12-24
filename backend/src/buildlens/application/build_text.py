"""Bounded, screened text from workload output for a coding agent or an operator.

Terminal escapes and control characters are removed before screening, so colour codes neither
hide a credential nor reject ordinary tool output. Text that still fails screening is withheld
whole: callers get the reason and never the matched content.
"""

import re

from buildlens.application.tools import ToolError, screen_output

_ESCAPES = re.compile(
    r"\x1b\][^\x07\x1b]{0,4096}(?:\x07|\x1b\\)|\x1b\[[0-?]*[ -/]*[@-~]|\x1b[@-Z\\-_]"
)
_CONTROLS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\u202a-\u202e\u2066-\u2069]")


def plain_text(data: bytes | str) -> str:
    text = data.decode("utf-8", errors="replace") if isinstance(data, bytes) else data
    return _CONTROLS.sub("", _ESCAPES.sub("", text)).replace("\r\n", "\n").replace("\r", "\n")


def excerpt(data: bytes | str, maximum: int) -> dict[str, object]:
    """The end of the output, where failures are reported, or why it is withheld."""
    text = plain_text(data)
    try:
        screen_output(text)
    except ToolError as error:
        return {"withheld": error.code}
    raw = text.encode()
    if len(raw) <= maximum:
        return {"text": text}
    return {
        "text": raw[len(raw) - maximum :].decode("utf-8", errors="ignore"),
        "omitted_bytes": len(raw) - maximum,
    }
