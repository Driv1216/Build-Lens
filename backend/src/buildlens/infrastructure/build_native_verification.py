"""Fixed guest interfaces and host-owned exact-value oracles; no repository test oracle."""

import base64
import json
from typing import Annotated, Literal, cast
from uuid import UUID, uuid5

from pydantic import BaseModel, ConfigDict, Field, model_validator

from buildlens.application.build_text import excerpt
from buildlens.application.builds import BuildService
from buildlens.application.tools import ToolError, Work
from buildlens.domain.build_execution import GuestJob
from buildlens.domain.build_verification import (
    CheckSpec,
    Classification,
    EvidenceBasis,
    ExecutionReceipt,
    VerificationObligation,
    VerificationScope,
)
from buildlens.domain.repository_policy import PolicyCheck
from buildlens.domain.runtime_exploration import RuntimePropertyBinding, ServiceJob
from buildlens.domain.source import digest
from buildlens.domain.visual import VisualPredicate
from buildlens.infrastructure.build_receipts import HostReceiptKey
from buildlens.infrastructure.build_runtime import read_private
from buildlens.infrastructure.build_vm import NativeVM


class ExpectedResponse(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    status: int = Field(ge=100, le=599)
    body: str = Field(max_length=4096)


class NativeCheck(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    visual: VisualPredicate | None = Field(default=None, exclude_if=lambda v: v is None)
    id: str = Field(min_length=1, max_length=160)
    obligation: str = Field(min_length=1, max_length=160)
    kind: Literal[
        "exit",
        "stdout",
        "http",
        "persistence",
        "static",
        "browser",
        "browser_persistence",
        "visual",
    ]
    job: Annotated[GuestJob | ServiceJob, Field(discriminator="recipe")]
    expected_stdout: str = Field(default="", max_length=16384)
    application_interface: bool = False
    expected_responses: tuple[ExpectedResponse, ...] = Field(default=(), max_length=2)
    repeats: int = Field(default=2, ge=1, le=3)
    comparison_order: Literal["grouped.v1", "paired.v1"] = "paired.v1"
    property_bindings: tuple[RuntimePropertyBinding, ...] = Field(default=(), max_length=6)

    @model_validator(mode="after")
    def exact_interface(self) -> "NativeCheck":
        if (
            self.visual
            or self.kind == "visual"
            or isinstance(self.job, ServiceJob)
            and self.job.scenario.visual
        ):
            if (
                not isinstance(self.job, ServiceJob)
                or self.kind != "visual"
                or not self.visual
                or self.job.scenario.visual != self.visual.capture
                or self.visual.scenario != self.job.fingerprint
                or self.id != self.visual.identity
                or self.obligation != self.id
                or self.repeats != 2
                or self.comparison_order != "paired.v1"
                or self.expected_stdout
                or self.expected_responses
                or self.property_bindings
                or self.application_interface
            ):
                raise ValueError("Frozen visual job or predicate changed")
            return self
        if isinstance(self.job, ServiceJob):
            if self.job.scenario.observation_mode != "standard":
                raise ValueError(
                    "Corroborate instrumented behavior using a standard frozen scenario"
                )
            if self.job.scenario.exploration is not None:
                raise ValueError("Freeze the selected action journal before approving an oracle")
            if self.kind not in {"browser", "browser_persistence"} or self.expected_responses:
                raise ValueError("Browser scenarios require a protected browser oracle")
            if (self.kind == "browser_persistence") != (self.job.scenario.restart != "none"):
                raise ValueError(
                    "Persistence requires the exact admitted restart and fresh readback"
                )
            expected = json.loads(self.expected_stdout)
            observed = {a.id for a in self.job.scenario.actions if a.kind == "dom"}
            if self.kind == "browser_persistence":
                observed.add("datastore")
            actions = {a.id: a for a in self.job.scenario.actions}
            if len({p.name for p in self.property_bindings}) != len(self.property_bindings):
                raise ValueError("Property identities must be unique")
            for binding in self.property_bindings:
                if (
                    binding.input_step not in actions
                    or actions[binding.input_step].kind != "fill"
                    or binding.observed_step not in observed
                ):
                    raise ValueError("Property binding requires exact input and observation steps")
            if (
                not isinstance(expected, dict)
                or set(expected) != observed
                or any(not isinstance(v, str) or len(v) > 1024 for v in expected.values())
            ):
                raise ValueError("Bind an exact expected value for each DOM observation")
        elif self.kind in {"browser", "browser_persistence"}:
            raise ValueError("Workload output is not a protected browser observation")
        elif self.property_bindings:
            raise ValueError("Runtime property bindings require a browser scenario")
        elif self.kind in {"http", "persistence"}:
            if not self.job.probes or len(self.expected_responses) != len(self.job.probes):
                raise ValueError("Each protocol request needs an exact protected response oracle")
            if (self.kind == "persistence") != self.job.restart_between_probes:
                raise ValueError("Persistence requires an observed process restart")
        elif self.job.probes or self.expected_responses or self.job.restart_between_probes:
            raise ValueError("Unexpected protocol parameters")
        return self

    def compile(self, obligation: VerificationObligation) -> CheckSpec:
        if self.obligation != obligation.id:
            raise ValueError("Unknown obligation")
        if self.kind == "stdout" and (
            not self.application_interface
            or not isinstance(self.job, GuestJob)
            or not self.job.stdin
        ):
            raise ValueError(
                "Independent stdio requires an owner-admitted application interface and input; "
                "candidate test reports are execution evidence only"
            )
        if self.kind == "static" and self.job.recipe not in {"python_syntax", "typescript_strict"}:
            raise ValueError("Static evidence requires a protected parser/compiler configuration")
        # Exit status can only prove execution. Candidate test reports cannot
        # become a correctness oracle through an operator-supplied label.
        allowed = {
            "visual": {"behavior"},
            "exit": {"toolchain"},
            "static": {"static"},
            "stdout": {"behavior"},
            "http": {"behavior", "contract", "security"},
            "persistence": {"persistence", "behavior", "contract"},
            "browser": {"behavior", "contract"},
            "browser_persistence": {"persistence", "behavior", "contract"},
        }
        if obligation.property_class not in allowed[self.kind]:
            raise ValueError("Interface cannot establish this obligation class")
        parameters = self.model_dump(mode="json")
        if not self.property_bindings:
            parameters.pop("property_bindings")
        if self.comparison_order == "grouped.v1":
            parameters.pop("comparison_order")
        oracle = digest(
            [
                "host-exact-oracle.v1",
                self.kind,
                self.expected_stdout,
                [item.model_dump(mode="json") for item in self.expected_responses],
            ]
        )
        if self.visual:
            oracle = digest(["host-visual.v1", self.visual.model_dump(mode="json")])
        if self.property_bindings:
            oracle = digest(
                [
                    "host-bound-property-oracle.v1",
                    oracle,
                    [p.model_dump(mode="json") for p in self.property_bindings],
                ]
            )
        return CheckSpec(
            id=self.id,
            obligation=obligation,
            recipe=self.job.fingerprint,
            oracle=oracle,
            selectors=digest(self.job.scenario.model_dump(mode="json"))
            if isinstance(self.job, ServiceJob)
            else digest([self.job.target, self.job.model_dump(mode="json")["probes"]]),
            assertion=obligation.property,
            evidence_kind="supervised_execution"
            if self.kind == "exit"
            else "controlled_check"
            if self.kind in {"static", "browser"}
            else "independent_probe",
            parameters=parameters,
        )


class NativeVerification:
    def __init__(self, builds: BuildService, vm: NativeVM, key: HostReceiptKey) -> None:
        self.builds, self.vm, self.key = builds, vm, key

    def definition(self, check: CheckSpec) -> NativeCheck:
        definition: NativeCheck = NativeCheck.model_validate(
            {"comparison_order": "grouped.v1", **check.parameters}
        )
        if definition.compile(check.obligation) != check:
            raise ToolError("VERIFICATION_NATIVE_SPEC_CHANGED", "integrity_failed")
        return definition

    def admit(self, scope: VerificationScope, check: CheckSpec) -> bool:
        try:
            definition = self.definition(check)
            if isinstance(definition.job, ServiceJob):
                self.vm.admit_service(definition.job)
            return bool(scope.environment == self.vm.environment)
        except (ValueError, ToolError):
            return False

    def cost(self, check: CheckSpec) -> tuple[int, int]:
        definition = self.definition(check)
        jobs = 2 * definition.repeats
        return jobs, jobs * definition.job.output_bytes

    def preflight(self, state: object, checks: tuple[CheckSpec, ...]) -> None:
        from buildlens.domain.build_run import BuildRun

        assert isinstance(state, BuildRun)
        budget = state.grant.budget
        jobs = size = seconds = 0
        for check in checks:
            item = self.definition(check)
            count, output = self.cost(check)
            if item.visual and self.vm.visual_seconds() > item.job.seconds + 15:
                raise ToolError("VISUAL_DEADLINE_INSUFFICIENT", "denied")
            jobs += count
            size += output
            seconds += count * (self.vm.visual_seconds() if item.visual else item.job.seconds + 15)
        if (
            jobs + state.used.get("verification_jobs", 0) > budget.work.verification_jobs
            or size + state.used.get("output_bytes", 0) > budget.work.output_bytes
            or seconds + state.used.get("active_seconds", 0) > budget.work.active_seconds
            or any(
                value > getattr(budget.vm, k) for k, value in self.vm.resources.model_dump().items()
            )
        ):
            raise ToolError("VISUAL_MATRIX_EXCEEDS_GRANT", "denied")

    def deadline(self, check: CheckSpec) -> int:
        """Seconds every baseline and candidate job could use, including VM start and stop."""
        item = self.definition(check)
        each = self.vm.visual_seconds() if item.visual else item.job.seconds + 15
        return int(2 * item.repeats * each)

    def policy_check(
        self, item: PolicyCheck, obligation: VerificationObligation, environment: str
    ) -> CheckSpec | None:
        """Compile one owner policy check, or None when this environment cannot run it."""
        try:
            check: CheckSpec = NativeCheck(
                id=obligation.id, obligation=obligation.id, kind="exit", job=item.recipe
            ).compile(obligation)
        except ValueError:
            return None
        if environment != self.vm.environment or item.recipe.dependencies != "none":
            return None
        return check

    def fence(self, scope: VerificationScope, execution: UUID) -> bool:
        return bool(self.vm.fence(scope, execution))

    def execute(
        self, scope: VerificationScope, check: CheckSpec, execution: UUID, work: Work
    ) -> ExecutionReceipt:
        definition = self.definition(check)
        state = self.builds.store.get(scope.project, scope.run)
        if any(
            value > getattr(state.grant.budget.vm, key)
            for key, value in self.vm.resources.model_dump().items()
        ):
            raise ToolError("VERIFICATION_VM_PROFILE_EXCEEDS_GRANT", "denied")
        records: list[dict[str, object]] = []
        compared_values: list[dict[str, object]] = []
        outcomes: dict[str, list[bool | None]] = {"baseline": [], "candidate": []}
        absent: set[str] = set()
        children: list[tuple[VerificationScope, UUID]] = []
        # Parent lease serializes every child start against recovery. If its
        # worker disappears, no receipt is promoted without physical-stop proof.
        with self.vm.fences.claim(scope, execution) as lease:
            try:
                sides = {"baseline": state.grant.baseline, "candidate": scope.checkpoint}
                order = (
                    [
                        (label, repeat)
                        for repeat in range(definition.repeats)
                        for label in (
                            ("baseline", "candidate")
                            if repeat % 2 == 0
                            else ("candidate", "baseline")
                        )
                    ]
                    if definition.comparison_order == "paired.v1"
                    else [
                        (label, repeat) for label in sides for repeat in range(definition.repeats)
                    ]
                )
                for label, repeat in order:
                    if definition.visual:
                        self.builds.store.approved_revision(state.grant)
                    checkpoint = sides[label]
                    tree = self.builds.checkpoints(scope.run).open(checkpoint, work)
                    if lease.revoked():
                        raise ToolError("EXECUTION_FENCED", "cancelled")
                    physical_scope = scope.model_copy(
                        update={
                            "checkpoint": checkpoint,
                            "input_manifest": checkpoint,
                        }
                    )
                    child = uuid5(execution, f"{label}:{repeat}")
                    if definition.job.target not in tree.files:
                        absent.add(label)
                        outcomes[label].append(None)
                        records.append(
                            {"label": label, "repeat": repeat, "not_runnable": "target_absent"}
                        )
                        continue
                    children.append((physical_scope, child))
                    result = self.vm.execute(
                        physical_scope,
                        child,
                        tree,
                        definition.job,
                        work,
                        lambda: (
                            lease.revoked()
                            or self.builds.store.get(scope.project, scope.run).checkpoint
                            != scope.checkpoint
                            or self.builds.store.get(scope.project, scope.run).status
                            != "ready_for_verification"
                        ),
                    )
                    comparison = None
                    if definition.visual:
                        passed = None
                        if result.get("outcome") == "exit" and result.get("code") == 0:
                            from buildlens.infrastructure.persistence.visual import observe

                            revision = self.builds.store.approved_revision(state.grant)
                            sessions = getattr(self.builds.store, "sessions", None)
                            if sessions is None:
                                raise ToolError("VISUAL_STORE_REQUIRED", "denied")
                            with sessions.begin() as session:
                                measured_visual = observe(
                                    session,
                                    scope.project,
                                    scope.run,
                                    revision.intent.snapshot_id,
                                    definition.job,
                                    result,
                                    definition.visual,
                                )
                            passed = measured_visual["specification"]["matched"]
                            comparison = measured_visual["comparison"]
                    else:
                        passed = self._matches(definition, result)
                    captured = {
                        name: result.get(name)
                        for name in (
                            "outcome",
                            "code",
                            "stdout",
                            "stderr",
                            "probes",
                            "truncated",
                            "restart_confirmed",
                            "restarts_observed",
                            "vm_stopped",
                            "descendants_stopped",
                        )
                    }
                    if isinstance(definition.job, ServiceJob):
                        try:
                            measured = json.loads(
                                base64.b64decode(str(result.get("stdout", "")), validate=True)
                            )
                        except (ValueError, UnicodeError):
                            measured = {}
                        # Process IDs, namespace IDs and renderer counts are confinement
                        # facts, not new evidence about a repeated property failure.
                        captured.pop("stdout")
                        captured.pop("stderr")
                        captured["properties"] = (
                            measured.get("values") if isinstance(measured, dict) else None
                        )
                        captured["matched"] = passed
                    if definition.visual:
                        captured = {"comparison": comparison, "matched": passed}
                    compared_values.append({"side": label, "repeat": repeat, **captured})
                    outcomes[label].append(passed)
                    records.append(
                        {
                            "label": label,
                            "repeat": repeat,
                            "execution": str(child),
                            "capture": digest(result),
                            "matched": passed,
                        }
                    )
                lease.observe_stopped()
            except BaseException:
                if all(self.vm.fence(child_scope, child) for child_scope, child in children):
                    lease.observe_stopped()
                raise
        current = outcomes["candidate"]
        baseline = outcomes["baseline"]
        outcome: Literal["satisfied", "violated", "unresolved"] = "unresolved"
        if current and all(value is True for value in current):
            outcome = "satisfied"
        elif current and all(value is False for value in current):
            outcome = "violated"
        # An absent baseline target is a fact about new code. An inconclusive baseline run is not.
        new_target = "baseline" in absent
        if len(set(baseline)) > 1 or (None in baseline and not new_target) or None in current:
            outcome = "unresolved"
        classification: Classification = (
            "fail_to_pass"
            if outcome == "satisfied" and all(x is False for x in baseline)
            else "regression"
            if outcome == "violated" and all(x is True for x in baseline)
            else "preexisting_failure"
            if outcome == "violated" and all(x is False for x in baseline)
            else "new_target"
            if new_target and outcome != "unresolved"
            else "stable_pass"
            if outcome == "satisfied" and all(x is True for x in baseline)
            else "unresolved_or_conflicting"
        )
        observation: dict[str, object] = {
            "scope": scope.model_dump(mode="json"),
            "execution": str(execution),
            "check": check.fingerprint,
            "records": records,
            "classification": classification,
            "comparison_evidence": digest(compared_values),
            "limits": "Only approved encoded cases; process restart, not power loss",
        }
        self.vm._retain(self.vm.root / execution.hex / "verification.json", observation)
        receipt: ExecutionReceipt = self.key.issue(
            scope,
            check,
            outcome,
            "completed",
            digest(observation),
            EvidenceBasis(
                observation_source="host",
                assertion_source="host_oracle",
                oracle=check.oracle,
                candidate_controls_oracle=False,
                boundary="browser"
                if definition.kind in {"browser", "visual"}
                else "persistence_restart"
                if definition.kind in {"persistence", "browser_persistence"}
                else "protocol"
                if definition.kind == "http"
                else "stdio",
            ),
            classification,
        )
        self.vm._retain(
            self.vm.root / execution.hex / "receipt.json", receipt.model_dump(mode="json")
        )
        from buildlens.infrastructure.build_runtime import _private

        index = self.vm.root / "receipt-index"
        index.mkdir(mode=0o700, exist_ok=True)
        _private(index)
        entry = index / receipt.id.hex
        entry.mkdir(mode=0o700)
        self.vm._retain(entry / "native.json", {"execution": str(execution)})
        return receipt

    def reconcile(
        self, scope: VerificationScope, check: CheckSpec, execution: UUID
    ) -> ExecutionReceipt | None:
        """Reopen a protected, authenticated completion without executing again."""
        from buildlens.infrastructure.build_receipts import ReceiptVerifier

        try:
            payload = read_private(self.vm.root / execution.hex, "receipt.json")
            capture = read_private(self.vm.root / execution.hex, "verification.json", 8 * 1024**2)
        except FileNotFoundError:
            return None
        receipt: ExecutionReceipt = ExecutionReceipt.model_validate(payload)
        authenticate = ReceiptVerifier({self.key.key_id: self.key.public_key}).authenticate
        if (
            not authenticate(receipt)
            or receipt.scope != scope
            or receipt.check != check.fingerprint
            or not isinstance(capture, dict)
            or digest(capture) != receipt.observations
            or capture.get("execution") not in {None, str(execution)}
        ):
            raise ToolError("VERIFICATION_RECOVERY_RECEIPT_INVALID", "integrity_failed")
        if any(
            UUID(record["execution"]) != uuid5(execution, f"{record['label']}:{record['repeat']}")
            for record in capture.get("records", [])
            if record.get("execution")
        ):
            raise ToolError("VERIFICATION_RECOVERY_EXECUTION_CHANGED", "integrity_failed")
        return receipt

    def proven_non_execution(self, scope: VerificationScope, execution: UUID) -> bool:
        return bool(self.vm.fences.never_admitted(scope, execution))

    def failure_excerpt(
        self, check: CheckSpec, receipt: ExecutionReceipt
    ) -> dict[str, object] | None:
        """What one violated check expected and saw. Service output other than DOM values stays
        local, because it can contain another service's logs.
        """
        try:
            capture = self._capture(receipt)
        except FileNotFoundError:
            return None
        records = cast(list[dict[str, str | bool | None]], capture.get("records") or [])
        failed = next(
            (
                item
                for item in records
                if item.get("label") == "candidate" and item.get("matched") is False
            ),
            None,
        )
        if failed is None:
            return None
        try:
            result = read_private(self.vm.root / UUID(str(failed["execution"])).hex, "result.json")
        except FileNotFoundError:
            return None
        if not isinstance(result, dict) or digest(result) != failed["capture"]:
            raise ToolError("VERIFICATION_CAPTURE_INTEGRITY_FAILED", "integrity_failed")
        definition = self.definition(check)
        found: dict[str, object] = {
            "check": check.id,
            "obligation": check.obligation.id,
            "kind": definition.kind,
            "classification": receipt.classification or capture.get("classification"),
            "exit_code": result.get("code"),
        }
        if definition.visual:
            return found
        if isinstance(definition.job, ServiceJob):
            observed = self._decoded(result, "stdout")
            try:
                values = json.loads(observed)
            except (ValueError, UnicodeError):
                values = None
            values = values.get("values") if isinstance(values, dict) else None
            found["expected"] = excerpt(definition.expected_stdout, 1024)
            found["actual"] = excerpt(json.dumps(values, sort_keys=True, ensure_ascii=False), 1024)
            return found
        if definition.expected_responses:
            found["expected"] = [
                {"status": item.status, "body": excerpt(item.body, 1024)}
                for item in definition.expected_responses
            ]
            probes = result.get("probes")
            found["actual"] = [
                {
                    "status": item.get("status"),
                    "body": excerpt(self._decoded(item, "body"), 1024),
                }
                for item in (probes if isinstance(probes, list) else [])
                if isinstance(item, dict)
            ]
        else:
            if definition.kind == "stdout":
                found["expected"] = excerpt(definition.expected_stdout, 1024)
            found["stdout"] = excerpt(self._decoded(result, "stdout"), 2048)
        found["stderr"] = excerpt(self._decoded(result, "stderr"), 2048)
        return found

    @staticmethod
    def _decoded(value: dict[str, object], name: str) -> bytes:
        try:
            return base64.b64decode(str(value.get(name) or ""), validate=True)
        except ValueError:
            return b""

    def _capture(self, receipt: ExecutionReceipt) -> dict[str, object]:
        """The private capture a signed receipt names, checked against the signed digest."""
        reference = read_private(self.vm.root / "receipt-index" / receipt.id.hex, "native.json")
        if not isinstance(reference, dict) or not isinstance(reference.get("execution"), str):
            raise ToolError("VERIFICATION_CAPTURE_INDEX_INVALID", "integrity_failed")
        execution = UUID(reference["execution"])
        capture = read_private(self.vm.root / execution.hex, "verification.json", 8 * 1024**2)
        if not isinstance(capture, dict) or digest(capture) != receipt.observations:
            raise ToolError("VERIFICATION_CAPTURE_INTEGRITY_FAILED", "integrity_failed")
        return capture

    def comparison_evidence(self, receipts: tuple[ExecutionReceipt, ...]) -> str:
        """Hash measured property values without volatile execution/receipt identities."""
        from buildlens.infrastructure.build_receipts import ReceiptVerifier

        authenticate = ReceiptVerifier({self.key.key_id: self.key.public_key}).authenticate
        values: list[list[object]] = []
        for receipt in receipts:
            if not authenticate(receipt):
                raise ToolError("VERIFICATION_RECEIPT_INTEGRITY_FAILED", "integrity_failed")
            try:
                capture = self._capture(receipt)
            except FileNotFoundError:
                # Legacy captures have no identity index. Unknown coverage
                # cannot count as new discriminating evidence.
                values.append([receipt.check, receipt.outcome, receipt.termination])
                continue
            values.append([receipt.check, capture.get("comparison_evidence", receipt.outcome)])
        return str(digest(values))

    @staticmethod
    def _matches(definition: NativeCheck, result: dict[str, object]) -> bool | None:
        if result.get("truncated") or result.get("outcome") != "exit":
            return None
        if definition.kind in {"exit", "static"}:
            return result.get("code") == 0
        if definition.kind in {"browser", "browser_persistence"}:
            try:
                observation = json.loads(
                    base64.b64decode(str(result.get("stdout", "")), validate=True)
                )
            except (ValueError, UnicodeError):
                return None
            if (
                result.get("code") != 0
                or not isinstance(definition.job, ServiceJob)
                or not isinstance(observation, dict)
                or observation.get("observer") != "protected_browser"
                or observation.get("renderer_isolation") is not True
                or observation.get("browser_children_stopped") is not True
                or observation.get("completed_actions")
                != [a.id for a in definition.job.scenario.actions]
            ):
                return None
            if definition.kind == "browser_persistence":
                restart = observation.get("restart")
                if not isinstance(restart, dict) or (
                    restart.get("target") != definition.job.scenario.restart
                    or restart.get("old_cgroup_empty") is not True
                    or restart.get("fresh_client") is not True
                    or type(restart.get("old_process")) is not int
                    or type(restart.get("new_process")) is not int
                    or restart["old_process"] <= 0
                    or restart["new_process"] <= 0
                    or restart["old_process"] == restart["new_process"]
                ):
                    return None
            expected = json.loads(definition.expected_stdout)
            values = observation.get("values")
            return bool(
                isinstance(values, dict)
                and all(key in values for key in expected)
                and {key: values[key] for key in expected} == expected
            )
        if definition.kind == "stdout":
            return (
                result.get("code") == 0
                and base64.b64decode(str(result.get("stdout", "")), validate=True)
                == definition.expected_stdout.encode()
            )
        if definition.kind == "persistence" and (
            result.get("restart_confirmed") is not True or result.get("restarts_observed") != 1
        ):
            return None
        expected = [
            {"status": item.status, "body": base64.b64encode(item.body.encode()).decode()}
            for item in definition.expected_responses
        ]
        return result.get("probes") == expected

    def observation(self, execution: UUID, receipt: ExecutionReceipt) -> object:
        result = read_private(self.vm.root / execution.hex, "verification.json")
        if digest(result) != receipt.observations:
            raise ToolError("VERIFICATION_CAPTURE_CHANGED", "integrity_failed")
        return result
