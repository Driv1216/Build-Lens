"""Conservative candidate-specific source witnesses. Never execute source map URLs."""

import json
import re
from typing import Any

from buildlens.application.runtime_localization import Prediction, select_probe
from buildlens.domain.runtime_exploration import Probe
from buildlens.domain.source import digest

Data = dict[str, Any]
PROPERTIES = {
    "display",
    "opacity",
    "width",
    "height",
    "min-width",
    "max-width",
    "position",
    "left",
    "top",
    "overflow",
    "pointer-events",
    "visibility",
    "z-index",
}


def source_map(raw: bytes, line: int, column: int) -> Data | None:
    """Resolve only inline v3 segment coordinates in a supplied sealed map."""
    if len(raw) > 524288:
        return None
    alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/"
    try:
        obj = json.loads(raw)
        if obj["version"] != 3 or obj.get("sourceRoot") or not isinstance(obj["sources"], list):
            return None
        source = original = offset = 0
        match = None
        for row, segments in enumerate(obj["mappings"].split(";")):
            if row > line:
                break
            generated = 0
            for segment in segments.split(","):
                if not segment:
                    continue
                values = []
                value = shift = 0
                for char in segment:
                    digit = alphabet.index(char)
                    value |= (digit & 31) << shift
                    shift += 5
                    if shift > 35:
                        return None
                    if digit < 32:
                        values.append(-(value >> 1) if value & 1 else value >> 1)
                        shift = value = 0
                if shift or len(values) not in (1, 4, 5):
                    return None
                generated += values[0]
                if len(values) > 1:
                    source += values[1]
                    original += values[2]
                    offset += values[3]
                if row == line and generated <= column:
                    match = None
                    if len(values) > 1 and min(source, original, offset) >= 0:
                        path = obj["sources"][source]
                        if (
                            re.fullmatch(r"[\w./-]{1,512}", path)
                            and not path.startswith("/")
                            and ".." not in path.split("/")
                        ):
                            match = dict(source=path, line=original + 1, column=offset)
        return match
    except (TypeError, ValueError, IndexError, AttributeError, KeyError, RecursionError):
        return None


def producers(
    path: str, source: bytes, projection: Data, mapping: bytes | None = None
) -> list[Data]:
    if len(source) > 524288:
        return []
    content = source.decode(errors="replace")
    records = []
    if path.endswith((".css", ".scss")):
        for rule in re.finditer(r"([^{}]{1,128})\{([^{}]{1,4096})\}", content):
            selector = rule[1].strip()
            for declaration in rule[2].split(";"):
                name, _, value = declaration.partition(":")
                name, value = name.strip(), value.strip()
                if name not in PROPERTIES or not value:
                    continue
                key = digest([selector, name, value.removesuffix("!important").strip()])
                matched = key in projection.get("declarations", [])
                # Matching CSSOM records establish applicability only for the supported
                # top-level subset. Equal computed values do not identify a cascade winner.
                simple = not any(
                    token in content for token in ("@", "var(", "!important", "/*", "&")
                )
                records.append(
                    dict(
                        path=path,
                        line=content.count("\n", 0, rule.start(1)) + 1,
                        property=name,
                        declaration=key,
                        selector_matches=True if matched else None,
                        applicable=True if matched and simple else None,
                        survives_cascade=True
                        if matched and simple and key in projection.get("winners", [])
                        else None,
                        contributes=None,
                        change_affects=None,
                        uncertainty="contribution and causality unproven"
                        if simple
                        else "unsupported cascade",
                    )
                )
                if len(records) >= 32:
                    return records
    elif path.endswith((".tsx", ".jsx", ".js", ".ts")):
        owner = None
        for line, text in enumerate(content.splitlines()):
            component = re.search(r"(?:function|const|class)\s+([A-Z]\w*)", text)
            if component:
                owner = component[1][:100]
            tag = re.search(r"<([A-Za-z][\w.]*)\b", text)
            if tag:
                records.append(
                    dict(
                        path=path,
                        line=line + 1,
                        tag=tag[1][:80],
                        possible_owner=owner,
                        source_map=source_map(mapping, line, tag.start()) if mapping else None,
                        uncertainty="lexical owner only",
                    )
                )
                if len(records) >= 32:
                    break
    return records


def hypotheses(
    checkpoint: str, measurement: Data, witnesses: list[Data], changed: list[str]
) -> Data:
    props = measurement["browser"]
    options = {"parent": "min-width", "child": "width", "position": "left", "overlay": "z-index"}
    probes = []
    predictions = []
    records = []
    for name, prop in options.items():
        probes.append(
            Probe(
                id=name,
                kind="dom",
                service="template09",
                action=digest([name, prop]),
                selectors=digest(checkpoint),
                cost=1 if name == "overlay" and props["occlusion"] else 2,
            )
        )
        for h in options:
            predictions.append(Prediction(h, name, "improves" if h == name else "unchanged", 1))
        support = [w for w in witnesses if w.get("property") == prop]
        records.append(
            dict(
                hypothesis=name,
                source=support,
                observed=props,
                competing=[n for n in options if n != name],
                contradictory=["no sampled obstruction"]
                if name == "overlay" and props["occlusion"] is False
                else [],
                prediction=f"Changing {prop} alone should reduce the discrepancy",
                experiment=f"Review one isolated {prop} change and repeat the same approved check",
                result=None,
                uncertainty="No causal intervention observed",
            )
        )
    selected = select_probe(tuple(probes), tuple(predictions), frozenset(options), frozenset())
    return dict(
        checkpoint=checkpoint,
        changed=changed,
        witnesses=witnesses,
        alternatives=records,
        next_probe=selected.id if selected else None,
        impact="selected changed paths only",
        qualification="hypothesis",
    )
