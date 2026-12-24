"""Defects of ``flow-model.v2`` found by the December 2026 audit, each reproduced as a designed
repository: a use must be found, or stated as a gap, and never silently missing."""

from __future__ import annotations

from pathlib import Path

import pytest
from sqlalchemy import Engine

from tests.flow_support import FlowStack
from tests.integration.test_flow_model import Graph

pytestmark = pytest.mark.integration

PYTHON = {
    "pyproject.toml": '[project]\nname = "shop"\ndependencies = ["fastapi", "sqlalchemy"]\n',
    "shop/__init__.py": "",
    "shop/deps.py": (
        "from typing import Annotated\n"
        "from fastapi import Depends, Security as Guard\n\n\n"
        "class Session:\n"
        "    def commit(self) -> None: ...\n\n\n"
        "def get_db():\n    yield Session()\n\n\n"
        "def current_user(db: 'SessionDep'):\n    return 1\n\n\n"
        "def audit() -> None: ...\n\n\n"
        "def verify_token() -> None: ...\n\n\n"
        "def tenant() -> None: ...\n\n\n"
        "class Pagination:\n"
        "    def __init__(self, db: 'SessionDep', limit: int = 10) -> None:\n"
        "        self.limit = limit\n\n\n"
        "class Checker:\n"
        "    def __init__(self, role: str) -> None:\n        self.role = role\n\n"
        "    def __call__(self) -> bool:\n        return True\n\n\n"
        "require_admin = Checker('admin')\n"
        "SessionDep = Annotated[Session, Depends(get_db)]\n"
        "UserDep = Annotated[int, Guard(current_user)]\n"
    ),
    "shop/api.py": (
        "from fastapi import APIRouter, BackgroundTasks, Depends, FastAPI\n"
        "from starlette.requests import HTTPConnection\n"
        "from shop.deps import (\n"
        "    Pagination, SessionDep, UserDep, audit, require_admin, tenant, verify_token,\n"
        ")\n\n"
        "router = APIRouter(dependencies=[Depends(verify_token)])\n"
        "outer = APIRouter()\n"
        "app = FastAPI()\n\n\n"
        "def notify(address: str) -> None: ...\n\n\n"
        "TASKS = {'notify': notify}\n\n\n"
        "@router.get('/items', dependencies=[Depends(audit)])\n"
        "def items(db: SessionDep, user: UserDep, page: Pagination = Depends()):\n"
        "    db.commit()\n    return page.limit\n\n\n"
        "@router.post('/admin')\n"
        "def admin(tasks: BackgroundTasks, kind: str, ok: bool = Depends(require_admin)):\n"
        "    tasks.add_task(notify, 'a')\n"
        "    tasks.add_task(TASKS[kind], 'a')\n    return ok\n\n\n"
        "@router.get('/raw')\n"
        "def raw(c=Depends(HTTPConnection), d=Depends(TASKS['notify'])):\n    return 1\n\n\n"
        "outer.include_router(router, dependencies=[Depends(tenant)])\n"
        "for item in (outer,):\n    app.include_router(item)\n"
    ),
    "shop/domain.py": (
        "import asyncio\n"
        "from abc import ABC, abstractmethod\n"
        "from functools import partial\n"
        "from typing import Self\n\n\n"
        "class Repo(ABC):\n"
        "    @abstractmethod\n    def save(self) -> None: ...\n\n"
        "    def flush(self) -> None:\n        self.save()\n        self.extra()\n\n\n"
        "class SqlRepo(Repo):\n    def save(self) -> None: ...\n\n"
        "    def extra(self) -> None: ...\n\n\n"
        "class MemoryRepo(Repo):\n    def save(self) -> None: ...\n\n\n"
        "class Audited(SqlRepo):\n    def save(self) -> None:\n        super().save()\n\n\n"
        "class Unrelated:\n    def save(self) -> None: ...\n\n\n"
        "class Service:\n"
        "    cache: MemoryRepo\n\n"
        "    def __init__(self, primary: Repo, fast: bool) -> None:\n"
        "        self.primary: Repo = primary\n"
        "        self.store = SqlRepo() if False else None\n"
        "        self.store = SqlRepo()\n"
        "        if fast:\n            self.store = MemoryRepo()\n\n"
        "    @property\n    def size(self) -> int:\n        return 1\n\n"
        "    @classmethod\n    def build(cls) -> Self:\n        return cls(SqlRepo(), True)\n\n"
        "    def run(self) -> int:\n"
        "        self.primary.save()\n        self.store.save()\n        self.cache.save()\n"
        "        return self.size\n\n\n"
        "def make_repo() -> SqlRepo:\n    return SqlRepo()\n\n\n"
        "def exact() -> None:\n    SqlRepo().save()\n\n\n"
        "def direct() -> None:\n    make_repo().save()\n\n\n"
        "def built() -> None:\n    Service.build().run()\n\n\n"
        "def many(repos: list[MemoryRepo]) -> None:\n"
        "    for repo in repos:\n        repo.save()\n\n\n"
        "async def work(n: int) -> SqlRepo:\n    return SqlRepo()\n\n\n"
        "async def schedule(tasks) -> None:\n"
        "    pending = work(1)\n    asyncio.create_task(pending)\n"
        "    async with asyncio.TaskGroup() as group:\n        group.create_task(work(2))\n"
        "    await asyncio.gather(*[work(n) for n in range(3)])\n"
        "    asyncio.create_task(tasks.pop())\n"
        "    (await work(3)).save()\n"
        "    await asyncio.to_thread(exact)\n\n\n"
        "def numbers():\n    yield 1\n\n\n"
        "def consume() -> list[int]:\n    return list(numbers())\n\n\n"
        "REGISTRY = {'exact': exact, 'partial': partial(direct)}\n\n\n"
        "def lookup(holder) -> object:\n    return holder.direct\n"
    ),
}


@pytest.fixture
def python(pg_engine: Engine, tmp_path: Path) -> Graph:
    stack = FlowStack(pg_engine, tmp_path, PYTHON)
    return Graph(stack, stack.build())


def _targets(g: Graph, source: str, relation: str) -> set[str]:
    return {e.target_key for e in g.out(source, relation) if e.target_key}


def _codes(g: Graph, source: str) -> set[str]:
    return {c for e in g.out(source, "unresolved") for c in e.conditions}


def test_fastapi_dependencies_are_found_wherever_they_are_declared(python: Graph) -> None:
    g, api, deps = python, "shop/api.py", "shop/deps.py"
    get_db, user = g.scope(deps, "get_db"), g.scope(deps, "current_user")
    verify, tenant = g.scope(deps, "verify_token"), g.scope(deps, "tenant")
    page = g.scope(deps, "Pagination", "__init__")
    items = g.scope(api, "items")
    # Annotated aliases (imported), an aliased ``Security``, a class through ``Depends()``, the
    # route decorator, the router, and the router's ``include_router``.
    assert _targets(g, items, "injects") == {
        get_db, user, page, g.scope(deps, "audit"), verify, tenant,
    }  # fmt: skip
    assert get_db in _targets(g, page, "injects")  # the constructor's own dependency
    assert get_db in _targets(g, user, "injects")
    assert {e.attributes.get("via") for e in g.out(items, "injects")} >= {
        "decorator", "router", "include_router",
    }  # fmt: skip
    assert not _codes(g, items)
    # The provider's yielded value types the parameter.
    commit = g.call(items, "db.commit()")
    assert _targets(g, commit, "invokes") == {g.scope(deps, "Session", "commit")}
    # A callable instance, an external class, and a provider that cannot be resolved.
    assert g.scope(deps, "Checker", "__call__") in _targets(g, g.scope(api, "admin"), "injects")
    raw = g.scope(api, "raw")
    assert _targets(g, raw, "crosses_boundary") == {"external:starlette"}
    assert "DEPENDENCY_UNRESOLVED" in _codes(g, raw)


def test_an_endpoint_mounted_in_a_loop_still_shows_its_own_path(python: Graph) -> None:
    labels = {n.label for n in python.nodes.values() if n.kind == "entry_point"}
    assert {"GET …/items", "POST …/admin", "GET …/raw"} <= labels


def test_background_tasks_are_registered_or_reported(python: Graph) -> None:
    g, api = python, "shop/api.py"
    sites = g.calls(g.scope(api, "admin"), "tasks.add_task()")
    assert _targets(g, sites[0], "registers") == {g.scope(api, "notify")}
    assert "BACKGROUND_TASK_UNRESOLVED" in _codes(g, sites[1])


def test_dispatch_follows_the_receiver_and_its_exactness(python: Graph) -> None:
    g, m = python, "shop/domain.py"
    sql, memory = g.scope(m, "SqlRepo", "save"), g.scope(m, "MemoryRepo", "save")
    audited, base = g.scope(m, "Audited", "save"), g.scope(m, "Repo", "save")
    run = g.scope(m, "Service", "run")
    primary = g.call(run, "self.primary.save()")
    assert _targets(g, primary, "invokes") == {base}
    assert _targets(g, primary, "dispatch_candidate") == {sql, memory, audited}
    # Constructed here: exactly SqlRepo, so no subclass can be selected.
    site = g.call(g.scope(m, "exact"), "….save()")
    assert _targets(g, site, "invokes") == {sql} and not g.out(site, "dispatch_candidate")
    # Every assigned type is an alternative, not the first one.
    stored = g.call(run, "self.store.save()")
    assert _targets(g, stored, "invokes") == {sql, memory}
    assert all("FIELD_ASSIGNED_SEVERAL_TYPES" in e.conditions for e in g.out(stored, "invokes"))
    assert _targets(g, g.call(run, "self.cache.save()"), "invokes") == {memory}
    # ``super()`` in a subclass; a method that only subclasses define stays a stated gap.
    assert _targets(g, g.call(audited, "….save()"), "invokes") == {sql}
    extra = g.call(g.scope(m, "Repo", "flush"), "self.extra()")
    assert "ATTRIBUTE_ONLY_IN_SUBCLASSES" in _codes(g, extra)
    assert _targets(g, extra, "dispatch_candidate") == {g.scope(m, "SqlRepo", "extra")}


def test_return_types_elements_and_coroutines(python: Graph) -> None:
    g, m = python, "shop/domain.py"
    sql, memory = g.scope(m, "SqlRepo", "save"), g.scope(m, "MemoryRepo", "save")
    work, schedule = g.scope(m, "work"), g.scope(m, "schedule")
    assert _targets(g, g.call(g.scope(m, "direct"), "….save()"), "invokes") == {sql}
    assert _targets(g, g.call(g.scope(m, "built"), "….run()"), "invokes") == {
        g.scope(m, "Service", "run")
    }
    assert _targets(g, g.call(g.scope(m, "many"), "repo.save()"), "invokes") == {memory}
    first, second = g.calls(schedule, "asyncio.create_task()")
    assert _targets(g, first, "registers") == {work}  # through a variable
    assert "SCHEDULED_TARGET_UNRESOLVED" in _codes(g, second)
    assert _targets(g, g.call(schedule, "group.create_task()"), "registers") == {work}
    assert _targets(g, g.call(schedule, "asyncio.gather()"), "awaits") == {work}
    assert _targets(g, g.call(schedule, "asyncio.to_thread()"), "registers") == {
        g.scope(m, "exact")
    }
    assert _targets(g, g.scope(m, "Service", "run"), "reads_property") == {
        g.scope(m, "Service", "size")
    }


def test_value_type_and_inheritance_references(python: Graph) -> None:
    g, m = python, "shop/domain.py"
    module = "scope:shop/domain.py#m"
    assert {g.scope(m, "exact"), g.scope(m, "direct")} <= _targets(g, module, "references_value")
    assert _targets(g, g.scope(m, "Audited"), "inherits") == {g.scope(m, "SqlRepo")}
    assert g.scope(m, "MemoryRepo") in _targets(g, g.scope(m, "many"), "references_type")
    # ``holder.direct`` may be the function: the name is kept as a possible use.
    assert g.nodes[g.scope(m, "lookup")].attributes["unresolved_references"] == ["direct"]


TYPESCRIPT = {
    "package.json": '{"name":"web","dependencies":{"react":"19"}}',
    "tsconfig.json": (
        "{\n  // the alias the app uses\n"
        '  "compilerOptions": {"baseUrl": ".", "paths": {"@/*": ["src/*"]}},\n}\n'
    ),
    "src/store.ts": (
        "export interface Clock { now(): number }\n"
        "export abstract class Repo {\n"
        "  flush() { this.save(); }\n"
        "  abstract save(): void;\n"
        "}\n"
        "export class SqlRepo extends Repo {\n"
        "  save() { return 1; }\n"
        "  get size() { return 2; }\n"
        "}\n"
        "export class AuditRepo extends SqlRepo {\n"
        "  save() { return super.save(); }\n"
        "}\n"
        "export class Service {\n"
        "  private audit = new AuditRepo();\n"
        "  constructor(private repo: SqlRepo, private clock: Clock) {}\n"
        "  run() { this.repo.save(); this.audit.save(); this.clock.now();\n"
        "    return this.repo.size; }\n"
        "  later = () => this.run();\n"
        "  static shared = new SqlRepo();\n"
        "  key = String(Math.random());\n"
        "}\n"
        "export async function open(): Promise<Service> { return load(); }\n"
        "declare function load(): Service;\n"
        "export async function boot() { const s = await open(); s.run(); }\n"
        "export function onTick() { return 1; }\n"
        "export function start(jobs: any) { setInterval(onTick, 5); setTimeout(jobs.next, 5); }\n"
        "export const service = new Service(new SqlRepo(), { now: () => 1 });\n"
        "export const table = { tick: onTick };\n"
    ),
    "src/ui/index.mts": "export { Card } from './Card';\nexport * as Menu from './Menu';\n",
    "src/ui/Card.tsx": (
        "import { memo } from 'react';\n"
        "function Base() { return <p />; }\n"
        "export const Card = memo(Base);\n"
    ),
    "src/ui/Menu.tsx": "export function Item() { return <li />; }\n",
    "src/App.tsx": (
        "import React from 'react';\n"
        "import { Card, Menu } from '@/ui';\n"
        "class Panel extends React.Component { render() { return <Card />; } }\n"
        "export function App(props: any) {\n"
        "  const Slot = props.slot;\n"
        "  return <><Panel /><Menu.Item /><Slot />{React.createElement(Card)}</>;\n"
        "}\n"
    ),
}


@pytest.fixture
def typescript(pg_engine: Engine, tmp_path: Path) -> Graph:
    stack = FlowStack(pg_engine, tmp_path, TYPESCRIPT)
    return Graph(stack, stack.build())


def test_components_are_rendered_through_aliases_wrappers_and_namespaces(typescript: Graph) -> None:
    g = typescript
    app, card = g.scope("src/App.tsx", "App"), g.scope("src/ui/Card.tsx", "Base")
    render = [
        k for k, n in g.nodes.items() if n.label == "render" and k.startswith("scope:src/App.tsx")
    ][0]
    assert _targets(g, app, "renders") == {
        "tsclass:src/App.tsx#Panel",
        render,
        g.scope("src/ui/Menu.tsx", "Item"),
        card,
    }
    assert _targets(g, render, "renders") == {card}
    gaps = [e for e in g.out(app, "unresolved") if "COMPONENT_UNRESOLVED" in e.conditions]
    assert [e.attributes["element"] for e in gaps] == ["Slot"]
    assert g.nodes["tsclass:src/App.tsx#Panel"].attributes["bases_incomplete"] is True


def test_class_members_resolve_by_declared_type_and_keep_overrides(typescript: Graph) -> None:
    g, m = typescript, "src/store.ts"
    saves = {k for k, n in g.nodes.items() if n.label == "save" and n.kind == "function"}
    named = {k: n.label for k, n in g.nodes.items() if k.startswith(f"scope:{m}")}
    run = next(k for k, label in named.items() if label == "run")
    flush = next(k for k, label in named.items() if label == "flush")
    repo = g.call(run, "this.repo.save()")
    (declared,) = _targets(g, repo, "invokes")
    (override,) = _targets(g, repo, "dispatch_candidate")
    assert {declared, override} == saves
    assert _targets(g, g.call(run, "this.audit.save()"), "invokes") == {override}
    assert _targets(g, g.call(flush, "this.save()"), "dispatch_candidate") == saves
    assert _targets(g, g.call(override, "….save()"), "invokes") == {declared}
    assert _codes(g, g.call(run, "this.clock.now()"))  # an interface has no body to call
    size = next(k for k, label in named.items() if label == "size")
    assert _targets(g, run, "reads_property") == {size}
    assert _targets(g, g.call(g.scope(m, "boot"), "s.run()"), "invokes") == {run}
    (made,) = g.into("tsclass:src/store.ts#Service", "constructs")
    assert "FIELD_INITIALISERS_NOT_LOWERED" in made.conditions
    assert _targets(g, "tsclass:src/store.ts#Service", "constructs") == {
        "tsclass:src/store.ts#AuditRepo"
    }
    assert _targets(g, "tsclass:src/store.ts#AuditRepo", "inherits") == {
        "tsclass:src/store.ts#SqlRepo"
    }


def test_callbacks_and_values_in_typescript(typescript: Graph) -> None:
    g, m = typescript, "src/store.ts"
    tick, start = g.scope(m, "onTick"), g.scope(m, "start")
    assert _targets(g, g.call(start, "setInterval()"), "registers") == {tick}
    assert "SCHEDULED_TARGET_UNRESOLVED" in _codes(g, g.call(start, "setTimeout()"))
    assert tick in _targets(g, f"scope:{m}#m", "references_value")
