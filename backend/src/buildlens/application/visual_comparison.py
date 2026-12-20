"""Host observations, predicates and interpretation never substitute for one another."""

import base64
import json
from math import ceil, floor
from typing import Annotated, Any, Literal

from pydantic import Field, StrictBool

from buildlens.application.runtime_reproduction import read_observation
from buildlens.application.tools import ToolError
from buildlens.domain.build_verification import Contract, Digest
from buildlens.domain.runtime_exploration import ServiceJob
from buildlens.domain.source import digest
from buildlens.domain.visual import Capture, VisualPredicate
from buildlens.infrastructure.runtime_artifacts import rgb, validate_visual_png

Number = Annotated[float, Field(strict=True, allow_inf_nan=False, ge=-100000, le=100000)]
Rect = tuple[Number, Number, Number, Number]
Data = dict[str, Any]


class Projection(Contract):
    masks: tuple[Rect, ...] = Field(max_length=32)
    viewport: tuple[Number, Number, Number]
    present: StrictBool | None
    box: Rect | None = None
    boxes: StrictBool | None = None
    opacity: float | None = Field(default=None, ge=0, le=1, allow_inf_nan=False)
    visible: StrictBool | None = None
    pointer: StrictBool | None = None
    disabled: StrictBool | None = None
    focusable: StrictBool | None = None
    focused: StrictBool | None = None
    clipped: StrictBool | None = None
    complex: StrictBool | None = None
    hit: tuple[StrictBool, ...] = Field(default=(), max_length=9)
    declarations: tuple[Digest, ...] = Field(default=(), max_length=64)
    winners: tuple[Digest, ...] = Field(default=(), max_length=16)
    display: Literal["none", "flex", "grid", "block", "inline", "inline-block", "other"] | None = (
        None
    )


class Frame(Contract):
    version: Literal["visual-capture.v1"]
    mime: Literal["image/png"]
    masked: Literal[True]
    policy: str
    target: str
    state: str
    mask: Literal["sensitive.v1"]
    width: int = Field(strict=True)
    height: int = Field(strict=True)
    elapsed_ms: int = Field(ge=0, le=120000)
    pre: Projection
    post: Projection
    stable: StrictBool
    trial: StrictBool | None = None
    digest: Digest
    data: str = Field(max_length=327680)


def bounds(rect: Rect, v: Capture) -> tuple[int, int, int, int]:
    x, y, w, h = rect
    return (
        max(0, floor(x * v.dsf)),
        max(0, floor(y * v.dsf)),
        min(v.width * v.dsf, ceil((x + w) * v.dsf)),
        min(v.height * v.dsf, ceil((y + h) * v.dsf)),
    )


def frame(job: ServiceJob, result: Data) -> tuple[Frame, bytes]:
    v = job.scenario.visual
    if not v:
        raise ToolError("VISUAL_JOB_REQUIRED", "invalid")
    try:
        if (
            len(result["stdout"]) > 524288
            or result.get("stderr")
            or result.get("descendants_stopped") is not True
        ):
            raise ValueError()
        obs = read_observation(job, result)
        f = Frame.model_validate(obs["capture"])
        if (
            set(obs)
            - {
                "values",
                "observer",
                "version",
                "completed_actions",
                "capture",
                "renderer_isolation",
                "browser_children_stopped",
            }
            or obs["values"]
            or obs.get("version") != "protected-browser-observation.v1"
            or len(json.dumps(obs).encode()) - len(f.data) > 65536
            or (f.width, f.height) != (v.width * v.dsf, v.height * v.dsf)
            or (f.target, f.policy, f.state) != (v.target, v.policy, v.state)
            or f.pre.viewport != (v.width, v.height, v.dsf)
            or f.post.viewport != f.pre.viewport
            or f.pre.masks != f.post.masks
            or not set(f.pre.winners) <= set(f.pre.declarations)
            or not set(f.post.winners) <= set(f.post.declarations)
            or (v.policy == "transient" and f.elapsed_ms > v.window_ms)
        ):
            raise ValueError()
        png = base64.b64decode(f.data, validate=True)
        validate_visual_png(png, f.digest, f.width, f.height)
        if f.pre.masks:
            width, _, pixels = rgb(png)
            for rect in f.pre.masks:
                x, y, r, b = bounds(rect, v)
                if (
                    x >= r
                    or y >= b
                    or any(
                        pixels[(j * width + x) * 3 : (j * width + r) * 3]
                        != b"\xff\x00\xff" * (r - x)
                        for j in range(y, b)
                    )
                ):
                    raise ValueError()
        return f, png
    except (ValueError, KeyError, TypeError) as exc:
        raise ToolError("VISUAL_CAPTURE_INVALID", "integrity_failed") from exc


def difference(a: bytes, b: bytes, width: int) -> Data:
    if len(a) != len(b) or len(a) % 3:
        raise ValueError("Pixel extent")
    if a == b:
        return dict(changed=0, bounds=None)
    x0, y0, x1, y1, count = width, len(a), 0, 0, 0
    for i in range(0, len(a), 3):
        if a[i : i + 3] != b[i : i + 3]:
            y, x = divmod(i // 3, width)
            count += 1
            x0, y0, x1, y1 = min(x0, x), min(y0, y), max(x1, x + 1), max(y1, y + 1)
    return dict(changed=count, bounds=[x0, y0, x1, y1])


def measure(
    v: Capture, f: Frame, png: bytes, reference: bytes | None, case: VisualPredicate | None
) -> Data:
    p = f.pre
    coherent = p == f.post and f.stable and v.policy in {"native", "reduced"}
    props: Data = dict.fromkeys(
        (
            "presence",
            "layout",
            "intersection",
            "containment",
            "painted",
            "occlusion",
            "pointer",
            "keyboard",
            "functional",
            "pixels",
            "width",
            "height",
            "left",
            "top",
        )
    )
    props["presence"] = p.present
    diff: Data = {"changed": None, "bounds": None}
    width, height, pixels = rgb(png)
    baseline = None
    if reference is not None:
        rw, rh, baseline = rgb(reference)
        if (rw, rh) == (width, height):
            if case and case.region:
                left, top, right, bottom = case.region

                def crop_region(data: bytes) -> bytes:
                    return b"".join(
                        data[(i * width + left) * 3 : (i * width + right) * 3]
                        for i in range(top, bottom)
                    )

                diff = difference(crop_region(pixels), crop_region(baseline), right - left)
                diff["region"] = case.region
                hidden = any(
                    a < right and c > left and y < bottom and d > top
                    for a, y, c, d in (bounds(rect, v) for rect in p.masks)
                )
            else:
                diff = difference(pixels, baseline, width)
                hidden = bool(p.masks)
            if not hidden and p.present is True:
                props["pixels"] = diff["changed"]
        else:
            baseline = None
    if p.present and p.box and p.boxes is not None:
        x, y, w, h = p.box
        layout = p.boxes and w > 0 and h > 0
        visible = layout and x < v.width and y < v.height and x + w > 0 and y + h > 0
        props.update(
            layout=layout,
            intersection=visible,
            containment=layout and x >= 0 and y >= 0 and x + w <= v.width and y + h <= v.height,
            width=w,
            height=h,
            left=x,
            top=y,
        )
        masked = any(a < x + w and a + c > x and b < y + h and b + d > y for a, b, c, d in p.masks)
        if len(p.hit) == 9 and visible:
            props["occlusion"] = not all(p.hit) if p.pointer else None
            if (
                v.interaction == "pointer_trial"
                and f.trial
                and p.pointer
                and p.disabled is False
                and p.hit[4]
            ):
                props["pointer"] = True
            if v.interaction == "tab" and p.focused and p.focusable:
                props["keyboard"] = True
            if p.disabled is True or p.pointer is False or not p.hit[4]:
                props["pointer"] = False
        if not visible or p.opacity == 0 or p.visible is False:
            props["painted"] = False
        elif (
            not masked
            and p.opacity
            and p.visible
            and p.complex is False
            and p.clipped is False
            and props["occlusion"] is False
            and baseline
            and props["containment"]
        ):
            left, t, r, bottom = bounds(p.box, v)
            crop = b"".join(
                pixels[(j * width + left) * 3 : (j * width + r) * 3] for j in range(t, bottom)
            )
            expected = b"".join(
                baseline[(j * width + left) * 3 : (j * width + r) * 3] for j in range(t, bottom)
            )
            if crop == expected and crop and crop != crop[:3] * (len(crop) // 3):
                props["painted"] = True
        if masked:
            for name in ("painted", "pointer", "keyboard", "occlusion"):
                props[name] = None
    matched = None
    delta = None
    if (
        case
        and coherent
        and case.capture == v
        and (p.present is True or case.property == "presence")
    ):
        value = props.get(case.property)
        if value is not None:
            delta = round(float(value) - case.expected, 2)
            matched = abs(float(value) - case.expected) <= case.tolerance
    material = dict(
        version="visual-repair.v1",
        predicate=case.identity if case else None,
        matched=matched,
        delta=delta if case and case.property != "pixels" else None,
    )
    return dict(
        pixel=diff,
        browser=props,
        coherent=coherent,
        specification=material,
        semantic="uninterpreted",
        audit=digest(f.model_dump(mode="json")),
        comparison=digest(material),
        limits=["sampled hit testing", "no functional inference"],
    )


def compare_observations(
    left: Data, right: Data, first: Data, second: Data, a: bytes, b: bytes
) -> Data:
    """Compare only a unique semantic target in the same protected execution environment."""
    if (
        left["target"] != right["target"]
        or left["snapshot"] != right["snapshot"]
        or left["scope"]["environment"] != right["scope"]["environment"]
        or left["profile"]["policy"] != right["profile"]["policy"]
    ):
        raise ToolError("VISUAL_CORRESPONDENCE_UNRESOLVED", "conflict")
    for record, png in ((left, a), (right, b)):
        f = record["frame"]
        if f["pre"]["present"] is not True or f["post"]["present"] is not True:
            raise ToolError("VISUAL_CORRESPONDENCE_UNRESOLVED", "conflict")
        validate_visual_png(png, f["digest"], f["width"], f["height"])
    dimensions = ("width", "height", "dsf")
    responsive = any(left["profile"][k] != right["profile"][k] for k in dimensions)
    changed = left["scope"]["checkpoint"] != right["scope"]["checkpoint"]
    state = (
        left["journey"] != right["journey"] or left["profile"]["state"] != right["profile"]["state"]
    )
    pixel = None
    if not responsive and not left["frame"]["pre"]["masks"] and not right["frame"]["pre"]["masks"]:
        w, _, one = rgb(a)
        pixel = difference(one, rgb(b)[2], w)
    changes = {
        k: [v, second["browser"][k]]
        for k, v in first["browser"].items()
        if v != second["browser"][k] and k != "pixels"
    }
    comparable = bool(
        first["coherent"]
        and second["coherent"]
        and not state
        and not responsive
        and left["profile"]["interaction"] == right["profile"]["interaction"]
    )
    old, new = first["specification"], second["specification"]
    experiment = None
    if (
        comparable
        and changed
        and old["predicate"]
        and old["predicate"] == new["predicate"]
        and old["matched"] is not None
        and new["matched"] is not None
    ):
        experiment = dict(
            before=old["matched"],
            after=new["matched"],
            qualification="paired observations only, no causal attribution",
        )
    return dict(
        target=left["target"],
        responsive=responsive,
        state_changed=state,
        checkpoint_changed=changed,
        structural=changes,
        pixel=pixel,
        experiment=experiment,
        qualification="diagnostic_only",
        disclosure=dict(
            classification="local_only",
            dependencies=sorted(
                set(left["disclosure"]["dependencies"] + right["disclosure"]["dependencies"])
            ),
        ),
    )
