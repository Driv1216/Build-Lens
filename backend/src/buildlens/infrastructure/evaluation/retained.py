"Rescore explicitly bound evidence bundles without invoking a benchmark or executing project code."

from pathlib import Path
from typing import Any, Literal
from uuid import UUID

from buildlens.application import (
    architecture_evaluation,
    flow_evaluation,
    lab_evaluation,
    semantic_review,
)
from buildlens.application.tools import ToolError, screen_output
from buildlens.domain.experiments import Fingerprint
from buildlens.domain.lab import lab_digest
from buildlens.domain.source import digest
from buildlens.domain.tools import Contract
from buildlens.infrastructure.evaluation.local import read_json

Data = dict[str, Any]


class Bundle(Contract):
    family: Literal[
        "semantic", "architecture_module", "architecture_api", "architecture_fixture", "flow", "lab"
    ]
    fingerprint: Fingerprint


def rescore(project: UUID, root: str | None, bundle: Bundle) -> Data:
    if not root:
        raise ToolError("ARCHIVE_DISABLED", "denied")
    directory = Path(root).resolve(strict=True) / ".buildlens-eval" / "bundles" / str(project)
    path = directory / (bundle.fingerprint + ".json")
    if (
        path.resolve(strict=True) != path
        or not path.is_file()
        or path.stat().st_size > 32 * 1024**2
    ):
        raise ToolError("BUNDLE_BOUNDARY", "denied")
    body = read_json(path)
    if (
        digest(body) != bundle.fingerprint
        or body["project"] != str(project)
        or body["family"] != bundle.family
    ):
        raise ToolError("BUNDLE_BINDING", "integrity_failed")
    data = body["inputs"]
    family = bundle.family
    if family == "lab":
        manifest, rows = data["manifest"], data["records"]
        hashes = {r["case_id"] + "." + r["pipeline"] + ".json": lab_digest(r) for r in rows}
        if (
            manifest["version"] != "stage12.lab-run.v1"
            or len(hashes) != len(rows)
            or hashes != manifest["result_digests"]
        ):
            raise ToolError("LAB_EVIDENCE_INVALID", "integrity_failed")
        summary = lab_evaluation.summarize(rows, sorted(manifest["pipelines"]))
        results = dict(
            status=manifest["status"],
            counts=manifest["counts"],
            dataset_review_status=manifest["dataset_review_status"],
            means=summary["means"],
            matched_count=len(summary["matched"]["cases"]),
            basis="Keep approved, span and derived tiers separate.",
        )
    elif family == "flow":
        results = flow_evaluation.score(
            data["preregistration"], data["packet"], data["labels"], data["system"]
        )
    elif family == "semantic":
        results = semantic_review.score(
            data["packet"],
            data["reviews"],
            data["preregistration"],
            data["sample"],
            data["metrics"],
        )
    elif family == "architecture_module":
        results = architecture_evaluation.score_module_units(
            data["preregistration"], data["oracle"], data["system"]
        )
    elif family == "architecture_fixture":
        results = architecture_evaluation.score_fixture_units(
            data["preregistration"], data["designed"], data["system"]
        )
    else:
        results = architecture_evaluation.score_api(
            data["preregistration"], data["packet"], data["sealed"], data["labels"]
        )
    summary = {
        k: results[k]
        for k in (
            "status",
            "basis",
            "summary",
            "criteria",
            "overall",
            "hard_gates",
            "quality",
            "version",
            "acceptance_scope",
            "acceptance_status",
            "independent_human_validation",
            "S1",
            "counts",
            "dataset_review_status",
            "matched_count",
            "means",
            "verdict_basis",
        )
        if k in results
    }
    if family == "flow":
        summary["S0"] = {k: v for k, v in results["S0"].items() if k != "cases"}
        summary["S3"] = results["S3"]
    screen_output(summary)
    return dict(
        family=family,
        source=bundle.fingerprint,
        result_digest=digest(results),
        summary=summary,
        original_qualification=body["qualification"],
        qualification=("Offline rescore of supplied evidence. Original acceptance unchanged."),
    )
