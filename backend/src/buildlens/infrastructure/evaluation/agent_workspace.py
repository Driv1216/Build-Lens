"""Disposable BuildService backing for a single, deterministic coding trial."""

from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

from buildlens.application.agent_experiments import RoleEnd
from buildlens.application.build_agent import AgentInputs, CodingAgent
from buildlens.application.build_queries import CandidateQueries
from buildlens.application.builds import BuildService
from buildlens.application.outbound_gate import ProviderResult, StructuredGenerator
from buildlens.application.tools import ToolError, Work
from buildlens.application.work_ledger import Ledger
from buildlens.domain.agent_experiments import AgentTask, Handoff, RoleSpec, TotalBudget
from buildlens.domain.build_agent import AgentStop, RunDiagnostic, TaskImplemented, TaskNoChange
from buildlens.domain.build_budget import STANDARD
from buildlens.domain.build_run import BuildGrant, BuildRun, WriteScope
from buildlens.domain.build_workspace import Checkpoint, CheckpointIndex, File, FileIdentity
from buildlens.domain.planning import Draft, Intent, Revision, Strategy, Task
from buildlens.domain.source import digest
from buildlens.domain.tools import Json


class Trees:
    def __init__(self) -> None:
        self.trees: dict[str, Checkpoint] = {}

    def initialize(self, work: Work) -> None:
        work.remaining()

    def retain(self, checkpoint: Checkpoint, work: Work) -> str:
        work.remaining()
        self.trees[checkpoint.fingerprint] = checkpoint
        return str(checkpoint.fingerprint)

    def open(self, checkpoint: str, work: Work) -> Checkpoint:
        work.remaining()
        return self.trees[checkpoint]

    def collect(self, pins: frozenset[str], work: Work) -> dict[str, int]:
        raise ToolError("OFFLINE_COLLECTION_DISABLED", "denied")

    def index(self, checkpoint: str, work: Work) -> CheckpointIndex:
        files = self.open(checkpoint, work).files
        return CheckpointIndex(
            checkpoint,
            {
                path: FileIdentity(f.fingerprint, f.executable, len(f.content))
                for path, f in files.items()
            },
        )

    def read(self, checkpoint: str, path: str, work: Work) -> File:
        return self.open(checkpoint, work).files[path]

    def page(self, checkpoint: str, after: str, limit: int, work: Work) -> dict[str, File]:
        files = self.open(checkpoint, work).files
        return {k: files[k] for k in sorted(k for k in files if k > after)[:limit]}


class Journal:
    """One isolated run. The role journal and model returns die with the session."""

    def __init__(self, revision: Revision) -> None:
        self.revision = revision
        self.state: BuildRun
        self.events: dict[UUID, tuple[str, BuildRun]] = {}
        self.responses: dict[UUID, tuple[str, str]] = {}
        self.latest: UUID | None = None

    def approved_revision(self, grant: BuildGrant) -> Revision:
        if grant.revision_digest != digest(self.revision.model_dump(mode="json")):
            raise ToolError("AGENT_FIXTURE_DRIFT", "conflict")
        return self.revision

    def create(self, run: BuildRun) -> BuildRun:
        self.state = run
        return run

    def get(self, project: UUID, run: UUID) -> BuildRun:
        if (project, run) != (self.state.grant.project, self.state.grant.run):
            raise ToolError("AGENT_WORKSPACE_MISMATCH", "conflict")
        return self.state

    def compare_swap(
        self, before: BuildRun, after: BuildRun, request: UUID, action: str, command: str
    ) -> BuildRun:
        if self.state != before:
            raise ToolError("BUILD_GENERATION_CHANGED", "conflict")
        self.events[request] = (command, after)
        self.latest = request
        self.state = after
        return after

    def replay(self, project: UUID, run: UUID, request: UUID, command: str) -> BuildRun | None:
        if request not in self.events:
            return None
        key, state = self.events[request]
        if key != command:
            raise ToolError("BUILD_IDEMPOTENCY_CONFLICT", "conflict")
        return state

    def latest_request(self, state: BuildRun) -> UUID | None:
        return self.latest if self.state == state else None

    def retain(
        self, project: UUID, run: UUID, attempt: UUID, request: str, result: ProviderResult
    ) -> None:
        self.responses[attempt] = (request, result.response_digest)


class OfflineInputs(AgentInputs):
    """Only range reads and search are available. No dispatcher or analyzer is constructed."""

    def __init__(self, builds: BuildService, incoming: Handoff | None) -> None:
        self.builds = builds
        self.queries = CandidateQueries(builds)
        self.incoming = incoming

    def context(self, state: BuildRun, paths: tuple[str, ...], allowance: int, work: Work) -> Json:
        context = super().context(state, paths, allowance, work)
        # Reproducible only inside this offline adapter. Actual gate tickets remain single use.
        context["authorization_nonce"] = str(uuid5(state.grant.run, str(state.generation)))
        if self.incoming:
            context["untrusted_handoff"] = self.incoming.model_dump(mode="json")
        return context


def fixture_revision(task: AgentTask, baseline: str) -> Revision:
    key = uuid5(NAMESPACE_URL, digest(task.model_dump(mode="json")))
    return Revision(
        plan_id=uuid5(key, "plan"),
        id=key,
        intent=Intent(
            snapshot_id=uuid5(key, baseline), objective=task.objective, locators=list(task.paths)
        ),
        authority={},
        evidence=[],
        analysis=[],
        receipts=[],
        draft=Draft(
            strategies=[
                Strategy(
                    id="chosen",
                    title="Scoped edit",
                    rationale="Original task",
                    tasks=[
                        Task(id="source", title="Implement the objective", phase="implementation")
                    ],
                )
            ]
        ),
        obligations=[],
        assertions=[],
        order={"chosen": ["source"]},
        checks=[],
        gaps=[],
        completeness="qualified",
        analytical_validity="qualified",
    )


class Workspace:
    def __init__(
        self, task: AgentTask, baseline: Checkpoint, budget: TotalBudget, work: Work
    ) -> None:
        revision = fixture_revision(task, baseline.fingerprint)
        self.store = Journal(revision)
        self.trees = Trees()
        self.builds = BuildService(self.store, lambda _: self.trees)
        self.project = uuid5(revision.id, "offline")
        self.run = uuid5(revision.id, "candidate")
        # Native active time rounds every transition up to a second. The outer ledger
        # enforces the actual shared wall deadline and separate input and output caps.
        native = STANDARD.work.model_copy(
            update=dict(
                model_admissions=budget.model_calls,
                model_tokens=budget.input_tokens + budget.output_tokens,
                edit_batches=budget.edit_batches,
                diagnostic_jobs=budget.diagnostic_jobs,
                graph_pages=2 * budget.model_calls,
            )
        )
        grant = BuildGrant(
            project=self.project,
            run=self.run,
            plan=revision.plan_id,
            revision=revision.id,
            revision_digest=digest(revision.model_dump(mode="json")),
            strategy="chosen",
            baseline=baseline.fingerprint,
            scope=WriteScope(paths=task.paths, effects=("replace", "create", "delete")),
            budget=STANDARD.model_copy(update={"work": native}),
        )
        initial = self.builds.prepare(grant, baseline, work)
        self.ready = self.builds.approve(
            self.project, self.run, initial.generation, uuid4(), grant.fingerprint
        )

    @property
    def checkpoint(self) -> str:
        return str(self.store.state.checkpoint)

    async def run_role(
        self,
        spec: RoleSpec,
        incoming: Handoff | None,
        generator: StructuredGenerator,
        ledger: Ledger,
        work: Work,
    ) -> RoleEnd:
        state = self.store.state
        if incoming:
            # Present the original task even after the writer marked it implemented.
            state = self.store.compare_swap(
                state,
                state.changed(agent=None, status="ready", tasks=self.ready.tasks),
                uuid4(),
                "fresh_context",
                incoming.checkpoint,
            )
        agent = CodingAgent(
            self.builds, OfflineInputs(self.builds, incoming), lambda: generator, self.store
        )
        while True:
            work.remaining()
            state = await agent.preview(self.project, self.run, state.generation, uuid4(), (), work)
            if not state.agent or not state.agent.pending:
                raise ToolError("BUILD_AGENT_BUDGET_EXHAUSTED", "denied")
            pending = state.agent.pending
            ledger.charge(
                model_calls=1,
                input_reserved=pending.token_reservation - agent.output_tokens,
                output_reserved=agent.output_tokens,
            )
            state = await agent.generate(
                self.project, self.run, state.generation, uuid4(), pending.request_digest, work
            )
            assert state.agent is not None
            if not state.agent.decision:
                code = state.agent.observations[-1].payload["code"]
                if (
                    code in ("MODEL_REPLAY_MISS", "MODEL_SCRIPT_MISMATCH")
                    or state.agent.phase == "paused"
                ):
                    raise ToolError(str(code), "conflict")
                continue
            action = state.agent.decision.action
            if not isinstance(action, AgentStop):
                ledger.charge(tool_calls=1)
            if action.kind == "edit_candidate":
                if not spec.may_edit:
                    raise ToolError("AGENT_READ_ONLY", "denied")
                ledger.charge(edit_batches=1)
            if isinstance(action, RunDiagnostic):
                ledger.charge(diagnostic_jobs=1)
            if action.kind not in spec.tools:
                raise ToolError("AGENT_TOOL_DISABLED", "denied")
            state = agent.advance(self.project, self.run, state.generation, uuid4(), work)
            if isinstance(action, AgentStop):
                return RoleEnd(
                    action.explanation,
                    action.reason == "implementation_ready",
                    has_findings=(
                        spec.role == "reviewer" and action.reason != "implementation_ready"
                    ),
                )
            if (
                isinstance(action, (TaskImplemented, TaskNoChange))
                and state.status == "ready_for_verification"
            ):
                return RoleEnd("Implementation claimed. Review the candidate.", True)
            if state.agent and state.agent.phase == "paused":
                raise ToolError("AGENT_REPEATED_WORK", "conflict")
