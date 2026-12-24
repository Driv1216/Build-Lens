"""Investigator acquisition using existing native Build diagnostics and VM fencing."""

from __future__ import annotations

from datetime import UTC, datetime
from time import monotonic
from typing import Any
from uuid import UUID, uuid5

from buildlens.application.tools import ToolError, Work
from buildlens.application.tracing import traced
from buildlens.domain.agent_runtime import Workflow
from buildlens.domain.runtime_exploration import ServiceJob
from buildlens.domain.source import digest
from buildlens.infrastructure.build_runtime import read_private


class InvestigationEpisodes:
    def __init__(self, investigator: Any, diagnostics: Any) -> None:
        self.investigator, self.diagnostics = investigator, diagnostics
        self.builds = diagnostics.builds

    def records(self, workflow: Workflow) -> tuple[Any, Any, ServiceJob]:
        binding = workflow.spec.exploration
        if binding is None:
            raise ToolError("RUNTIME_EXPLORATION_REQUIRED", "invalid")
        parent = self.investigator.store.get(workflow.project, workflow.spec.native_run)
        build = self.builds.store.get(workflow.project, binding.build_run)
        revision = self.builds.store.approved_revision(build.grant)
        if (
            str(revision.intent.snapshot_id) != workflow.spec.revision
            or build.checkpoint != binding.checkpoint
            or self.diagnostics.executor.environment != binding.environment
            or build.status in {"cancelled", "applied"}
        ):
            raise ToolError("RUNTIME_EXPLORATION_SOURCE_CHANGED", "conflict")
        job = ServiceJob.model_validate(binding.job)
        return parent, build, job

    def result(self, workflow: Workflow) -> dict[str, Any] | None:
        parent = self.investigator.store.get(workflow.project, workflow.spec.native_run)
        if parent.runtime_execution is not None:
            return None
        return next(
            (
                result
                for result in parent.runtime_results.values()
                if result.get("workflow") == str(workflow.id)
            ),
            None,
        )

    def preview(self, workflow: Workflow) -> dict[str, Any]:
        parent, build, job = self.records(workflow)
        self.diagnostics.executor.admit_service(job)
        policy = job.scenario.exploration
        assert policy is not None
        if parent.runtime_execution is not None:
            raise ToolError("INVESTIGATION_RUNTIME_RECOVERY_REQUIRED", "conflict")
        if datetime.now(UTC) >= policy.expires_at:
            raise ToolError("EXPLORATION_GRANT_EXPIRED", "denied")
        if parent.status not in {"running", "awaiting_approval"}:
            raise ToolError("INVESTIGATION_RUNTIME_SCOPE_CHANGED", "conflict")
        seconds = min(
            job.seconds,
            (parent.effective_profile.active_ms - parent.usage.get("active_ms", 0) - 5000) // 1000,
        )
        attempts = len(job.scenario.actions) + policy.max_probes
        if (
            seconds <= 0
            or parent.usage.get("native_attempts", 0) + attempts
            > parent.effective_profile.native_attempts
        ):
            raise ToolError("INVESTIGATION_RUNTIME_BUDGET_EXHAUSTED", "denied")
        assert workflow.spec.exploration is not None
        body = {
            "workflow": str(workflow.id),
            "investigator": str(parent.id),
            "generation": parent.checkpoint,
            "build_generation": build.generation,
            "source": workflow.spec.exploration.model_dump(mode="json"),
            "seconds": seconds,
            "attempts": attempts,
            "effects": (
                "Disposable synthetic fixture; internal application effects "
                "within assigned resources remain unknown"
            ),
            "model_io": False,
            "oracle": None,
        }
        return {
            "kind": "investigation_episode",
            "body": body,
            "confirmation": digest(body),
            "pending_ref": str(uuid5(workflow.id, "exploration")),
            "review_required": False,
            "review": "",
        }

    @traced("runtime_episode.execute")
    def execute(
        self, workflow: Workflow, operation: UUID, inputs: dict[str, Any]
    ) -> dict[str, Any]:
        preview = self.preview(workflow)
        if inputs["confirmation"] != preview["confirmation"]:
            raise ToolError("RUNTIME_NATIVE_PREVIEW_CHANGED", "conflict")
        parent, build, job = self.records(workflow)
        body = preview["body"]
        reserved = self.investigator.store.reserve_runtime(
            workflow.project,
            parent.id,
            body["generation"],
            operation,
            preview["confirmation"],
            body["seconds"],
            body["attempts"],
        )
        began = monotonic()

        def cancelled() -> bool:
            current = self.investigator.store.get(workflow.project, parent.id)
            return bool(
                current.runtime_execution != operation
                or current.fence != reserved.fence
                or current.status != "running"
                or self.investigator.authority(self.investigator._scope(current))
                != current.authorities.get(str(current.intent.snapshot_id))
            )

        # The native reservation is intentionally retained on every uncertain return.
        self.diagnostics.run(
            workflow.project,
            build.grant.run,
            build.generation,
            operation,
            job,
            Work(began + body["seconds"]),
            cancelled,
        )
        return self.publish(workflow, operation, body["seconds"], int((monotonic() - began) * 1000))

    @traced("runtime_episode.publish")
    def publish(
        self, workflow: Workflow, operation: UUID, seconds: int, elapsed: int
    ) -> dict[str, Any]:
        parent, build, job = self.records(workflow)
        record = next((record for record in build.diagnostics if record.id == operation), None)
        if record is None:
            raise ToolError("RUNTIME_UNCERTAIN_EFFECT", "conflict")
        result = read_private(
            self.diagnostics.executor.root / operation.hex, "result.json", 8 * 1024**2
        )
        if (
            not isinstance(result, dict)
            or digest(result) != record.receipt.observations
            or result.get("scope", {}).get("project") != str(workflow.project)
            or result.get("scope", {}).get("run") != str(build.grant.run)
            or result.get("vm_stopped") is not True
        ):
            raise ToolError("RUNTIME_PHYSICAL_RECOVERY_REQUIRED", "conflict")
        from buildlens.application.runtime_reproduction import read_observation

        try:
            observation = read_observation(job, result)
            status = "complete"
        except ToolError:
            observation = {"completed_actions": [], "values": {}}
            status = "unresolved"
        # Only native digests, classifications, and stable references enter model context.
        summary = {
            "workflow": str(workflow.id),
            "build_run": str(build.grant.run),
            "checkpoint": build.checkpoint,
            "environment": self.diagnostics.executor.environment,
            "receipt": record.receipt.observations,
            "stopped": True,
            "status": status,
            "completed": observation["completed_actions"],
            "surviving": observation.get("surviving", []),
            "values": {key: digest(value) for key, value in observation["values"].items()},
            "journal": digest(observation.get("journal", [])),
            "attribution": "unresolved",
        }
        self.investigator.store.settle_runtime(
            workflow.project, parent.id, operation, summary, seconds, elapsed, True
        )
        return summary

    def reconcile(self, workflow: Workflow, operation: UUID, inputs: dict[str, Any]) -> bool:
        if self.result(workflow):
            return True
        try:
            # No elapsed refund after a crash and no uncertain dispatch retry.
            self.publish(workflow, operation, inputs["seconds"], inputs["seconds"] * 1000)
            return True
        except (ToolError, OSError, ValueError):
            # A stopped uncertain attempt may be closed conservatively. Its inputs
            # are never sent again, and it supplies no successful observation.
            from buildlens.domain.build_verification import VerificationScope

            binding = workflow.spec.exploration
            assert binding is not None
            job = ServiceJob.model_validate(binding.job)
            scope = VerificationScope(
                project=workflow.project,
                run=binding.build_run,
                checkpoint=binding.checkpoint,
                input_manifest=binding.checkpoint,
                environment=binding.environment,
                specification=digest(["diagnostic.v1", job.fingerprint]),
                material_impact_resolved=False,
            )
            if not self.diagnostics.executor.fence(scope, operation):
                return False
            current = self.builds.store.get(workflow.project, binding.build_run)
            if current.execution is not None and current.execution.id == operation:
                self.diagnostics.recover(
                    workflow.project,
                    binding.build_run,
                    current.generation,
                    uuid5(operation, "recover"),
                    current.fingerprint,
                )
            summary = {
                "workflow": str(workflow.id),
                "status": "uncertain",
                "stopped": True,
                "attribution": "unresolved",
                "automatic_redispatch": False,
            }
            self.investigator.store.settle_runtime(
                workflow.project,
                workflow.spec.native_run,
                operation,
                summary,
                inputs["seconds"],
                inputs["seconds"] * 1000,
                True,
            )
            return True
