"""Operator-only bounded transport gate on a sealed, reviewed template09 fixture."""

import argparse
import json
from math import ceil
from pathlib import Path
from time import monotonic
from typing import Any
from uuid import UUID, uuid4

from buildlens.application.tools import Work
from buildlens.application.visual_comparison import frame, measure
from buildlens.domain.build_verification import VerificationScope
from buildlens.domain.runtime_exploration import (
    BrowserAction,
    BrowserLocator,
    BrowserScenario,
    ServiceJob,
)
from buildlens.domain.visual import Capture
from buildlens.infrastructure.build_checkpoints import GitCheckpoints
from buildlens.infrastructure.build_runtime import load_runtime


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("installation", type=Path)
    parser.add_argument("workspace", type=Path)
    parser.add_argument("run", type=UUID)
    parser.add_argument("fixture_digest")
    args = parser.parse_args()
    vm = load_runtime(args.installation)
    tree = GitCheckpoints(args.workspace, args.run).open(
        args.fixture_digest, Work(monotonic() + 30)
    )
    samples: list[dict[str, Any]] = []
    for width, height, scale in [(1440, 900, 1), (390, 844, 3)]:
        job = ServiceJob(
            output_bytes=393216,
            scenario=BrowserScenario(
                actions=(
                    BrowserAction(id="login", kind="fixture_login"),
                    BrowserAction(
                        id="items",
                        kind="dom",
                        locator=BrowserLocator(by="role", role="link", name="Items"),
                    ),
                ),
                visual=Capture(
                    width=width, height=height, dsf=scale, target="items", state="dashboard"
                ),
            ),
        )
        # The ordinary signed image, root, broker and stack gates remain mandatory.
        vm._qualification_job = job.fingerprint
        scope = VerificationScope(
            project=UUID(int=0),
            run=args.run,
            checkpoint=tree.fingerprint,
            input_manifest=tree.fingerprint,
            environment=vm.environment,
            specification=job.fingerprint,
            material_impact_resolved=False,
        )
        for side in ("baseline", "candidate", "candidate", "baseline"):
            execution = uuid4()
            started = monotonic()
            result = vm.execute(scope, execution, tree, job, Work(started + 150))
            capture, png = frame(job, result)
            assert job.scenario.visual
            report = measure(job.scenario.visual, capture, png, png, None)
            if not report["coherent"] or report["pixel"]["changed"] != 0 or not capture.pre.present:
                raise ValueError("Unqualified capture")
            samples.append(
                dict(
                    side=side,
                    seconds=monotonic() - started,
                    execution=str(execution),
                    pixels=capture.width * capture.height,
                    compressed=len(png),
                    encoded=len(capture.data),
                )
            )
    seconds = ceil(max(x["seconds"] for x in samples) * 1.2) + 2
    if seconds > 150:
        raise ValueError("Measured attempt exceeds invocation limit")
    profile = dict(
        visual_protocol="visual-capture.v1",
        environment=vm.environment,
        visual_qualified=True,
        visual_attempt_seconds=seconds,
        samples=samples,
    )
    vm._retain(vm.root / "visual-profile.json", profile)
    print(json.dumps(profile))


if __name__ == "__main__":
    main()
