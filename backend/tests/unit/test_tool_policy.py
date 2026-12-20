from threading import BoundedSemaphore
from time import monotonic
from uuid import uuid4

import pytest

from buildlens.application.tool_policy import Decision, Disclosure, combine
from buildlens.application.tools import Dispatcher, Observation, Scope, Tool, ToolError, Work
from buildlens.application.work_ledger import Ledger, WorkLimit
from buildlens.domain.source import digest
from buildlens.domain.tools import ItemPage, Json, PageArgs, Receipt


def test_children_share_counters_and_unsettled_work_stays_charged() -> None:
    ledger = Ledger({"rows": 10})
    work = Work(monotonic() + 2, ledger=ledger)
    work.child(1).charge(rows=4)
    reserved = ledger.reserve(rows=6)
    with pytest.raises(ToolError, match="WORK_LIMIT_ROWS"):
        work.child(1).charge(rows=1)
    assert ledger.snapshot() == {"rows": 10}
    reserved.settle({"rows": 2})
    assert ledger.remaining("rows") == 4
    with pytest.raises(ValueError):
        reserved.settle({"rows": 0})
    with pytest.raises(WorkLimit):
        ledger.reserve(rows=5)
    assert ledger.snapshot() == {"rows": 6}


def test_disclosure_is_transitive_and_missing_provenance_blocks_external() -> None:
    allowed = Disclosure(
        classification="approval_required", dependencies=["snapshot"], content_digest=digest("safe")
    )
    live = allowed.model_copy(update={"classification": "local_only"})
    assert combine([allowed], "summary").external()
    assert not combine([allowed, live], "summary").external()
    assert not combine([], "summary").external()


def test_real_dispatch_reauthorizes_cache_and_blocks_failed_audit_and_nested_scope() -> None:
    project, snapshot = uuid4(), uuid4()
    scope = Scope(project, snapshot, "plan")
    decisions: list[Decision] = []
    receipts: list[Receipt] = []
    allowed = True
    calls = 0
    fail_audit = False

    def authority(selected: Scope) -> Json:
        if not allowed or selected.project != project or selected.snapshot != snapshot:
            raise ToolError("SNAPSHOT_NOT_FOUND")
        return {"project": str(project), "snapshot": str(snapshot), "manifest": "m", "policy": "p"}

    def audit(decision: Decision) -> None:
        if fail_audit:
            raise RuntimeError("audit unavailable")
        decisions.append(decision)

    def handler(selected: Scope, args: PageArgs, work: Work) -> Observation:
        nonlocal calls
        calls += 1
        if args.prefix == "foreign":
            return Observation(ItemPage(items=[]), {"snapshot_dependencies": {str(uuid4()): {}}})
        return Observation(ItemPage(items=[]), {})

    dispatcher = Dispatcher(
        [
            Tool("list_files", "Inventory", "snapshot_read", PageArgs, ItemPage, handler),
            Tool("git_diff", "Live", "live_read", PageArgs, ItemPage, handler),
            Tool("run_test", "Unavailable", "target_execution", PageArgs, ItemPage, None),
        ],
        authority,
        receipts.append,
        BoundedSemaphore(1),
        4096,
        audit=audit,
    )
    assert dispatcher.invoke(scope, "list_files", {}, Work(monotonic() + 1)).data is not None
    cached = dispatcher.invoke(scope, "list_files", {}, Work(monotonic() + 1))
    assert cached.receipt.producing_attempt_id and calls == 1
    assert len(decisions) == 2
    allowed = False
    with pytest.raises(ToolError):
        dispatcher.invoke(scope, "list_files", {}, Work(monotonic() + 1))
    allowed = True
    for name in ("git_diff", "unknown", "run_test"):
        assert dispatcher.invoke(scope, name, {}, Work(monotonic() + 1)).data is None
    assert calls == 1
    foreign = dispatcher.invoke(scope, "list_files", {"prefix": "foreign"}, Work(monotonic() + 1))
    assert foreign.data is None and foreign.receipt.code == "SNAPSHOT_NOT_FOUND"
    fail_audit = True
    failed = dispatcher.invoke(scope, "list_files", {}, Work(monotonic() + 1))
    assert failed.data is None and calls == 2
    with pytest.raises(ToolError, match="NESTED_SNAPSHOT_DENIED"):
        scope.narrow(uuid4())


def test_child_allowance_cannot_reset_or_widen_shared_counters() -> None:
    root = Ledger({"rows": 12, "store_batches": 4})
    root.charge(rows=3)
    child = root.child({"rows": 2, "store_batches": 1})
    child.charge(rows=2, store_batches=1)
    assert root.snapshot() == {"rows": 5, "store_batches": 1}
    with pytest.raises(WorkLimit):
        child.child({"rows": 20}).charge(rows=1)
    root.charge(rows=7)
    assert root.remaining("rows") == 0
