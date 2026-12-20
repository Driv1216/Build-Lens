"""Host acceptance of a protected report cannot bypass the renderer/capture floor."""

import base64
from hashlib import sha256
from pathlib import Path
from typing import Any

import pytest

from buildlens.application.tools import ToolError
from buildlens.infrastructure.browser_qualification import validate_browser_report


def report() -> dict[str, Any]:
    image = (Path(__file__).parents[1] / "fixtures/runtime/masked-gate.png").read_bytes()
    return {
        "version": "browser-renderer-gate.v1",
        "renderer_isolation": True,
        "traffic_confined": True,
        "private_pipe": True,
        "browser_children_stopped": True,
        "network_interfaces": ["lo"],
        "browser_baseline_filters": 2,
        "renderer_count": 1,
        "renderers": [
            {"uid": 65533, "capabilities": 0, "no_new_privs": True, "seccomp": 2, "filters": 3}
        ],
        "traffic_events": [
            {"Allowed": False, "Status": 403, "TargetDigest": sha256(url.encode()).hexdigest()}
            for url in (
                "http://blocked.guest/pixel",
                "http://blocked.guest/background",
                "http://forbidden.guest/secret",
            )
        ]
        + [{"Allowed": False, "Status": 502}],
        "capture": {
            "format": "png",
            "mask_policy": "private-fields.v1",
            "masked_elements": 1,
            "data": base64.b64encode(image).decode(),
            "digest": sha256(image).hexdigest(),
            "bytes": len(image),
            "width": 480,
            "height": 240,
        },
    }


def test_projection_contains_private_artifact_reference_without_payload() -> None:
    safe, image = validate_browser_report(report())
    capture = safe["capture"]
    assert isinstance(capture, dict)
    assert "data" not in capture
    assert sha256(image).hexdigest() == capture["digest"]


@pytest.mark.parametrize(
    "attack",
    [
        "root_uid",
        "no_renderer_filter",
        "privileges",
        "extra_interface",
        "unobserved_denial",
        "missing_mask",
        "mismatched_capture",
    ],
)
def test_renderer_and_capture_floors_reject_forged_or_weakened_reports(attack: str) -> None:
    value = report()
    if attack == "root_uid":
        value["renderers"][0]["uid"] = 0
    elif attack == "no_renderer_filter":
        value["renderers"][0]["filters"] = 2
    elif attack == "privileges":
        value["renderers"][0]["no_new_privs"] = False
    elif attack == "extra_interface":
        value["network_interfaces"].append("eth0")
    elif attack == "unobserved_denial":
        value["traffic_events"].pop(0)
    elif attack == "missing_mask":
        value["capture"]["masked_elements"] = 0
    else:
        value["capture"]["digest"] = "a" * 64
    with pytest.raises(ToolError):
        validate_browser_report(value)
