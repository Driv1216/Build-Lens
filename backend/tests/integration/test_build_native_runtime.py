"""Opt-in real Apple Virtualization checks; no host repository workload execution."""

import base64
import os
from pathlib import Path
from time import monotonic
from uuid import uuid4

import pytest

from buildlens.application.tools import Work
from buildlens.domain.build_execution import GuestJob, GuestProbe
from buildlens.domain.build_verification import VerificationScope
from buildlens.domain.build_workspace import Checkpoint, File
from buildlens.domain.source import digest
from buildlens.infrastructure.build_runtime import load_runtime

pytestmark = pytest.mark.integration


def test_real_locked_python_typescript_and_process_restart() -> None:
    configured = os.environ.get("BUILDLENS_TEST_NATIVE_RUNTIME")
    inputs = os.environ.get("BUILDLENS_TEST_NATIVE_INPUTS")
    if not configured or not inputs:
        pytest.skip("Explicit admitted native runtime and immutable fixture inputs required")
    assert configured is not None and inputs is not None
    vm = load_runtime(Path(configured))
    fixtures = Path(inputs)
    jobs = [
        (
            {
                "main.py": File(
                    b"import jinja2,markupsafe._speedups;"
                    b"print(jinja2.Template('{{n*2}}').render(n=21))\n"
                ),
                "requirements.txt": File((fixtures / "python/requirements.txt").read_bytes()),
            },
            GuestJob(
                recipe="python_script",
                target="main.py",
                dependencies="python_locked",
                lock_path="requirements.txt",
                seconds=45,
            ),
            b"42\n",
        ),
        (
            {
                "main.js": File(
                    b"const e=require('esbuild');const w=require('@buildlens/shared');"
                    b"if(w.add(20,22)!==42)throw Error('workspace');"
                    b"console.log(e.transformSync('const n:number=42',{loader:'ts'})"
                    b".code.includes('42')?'42':'bad')"
                ),
                "package.json": File((fixtures / "package.json").read_bytes()),
                "package-lock.json": File((fixtures / "package-lock.json").read_bytes()),
                "packages/shared/package.json": File(
                    b'{"name":"@buildlens/shared","version":"1.0.0","main":"index.js"}'
                ),
                "packages/shared/index.js": File(b"exports.add=(a,b)=>a+b;"),
            },
            GuestJob(
                recipe="node_script",
                target="main.js",
                dependencies="npm_locked",
                lock_path="package-lock.json",
                seconds=45,
            ),
            b"42\n",
        ),
    ]
    jobs.append(
        (
            {"main.ts": File(b"const value: number = 42; console.log(value);\n")},
            GuestJob(recipe="typescript_strict", target="main.ts", seconds=30),
            b"",
        )
    )
    for files, job, expected in jobs:
        tree = Checkpoint.from_files(files)
        scope = VerificationScope(
            project=uuid4(),
            run=uuid4(),
            checkpoint=tree.fingerprint,
            input_manifest=tree.fingerprint,
            environment=vm.environment,
            specification=digest(job.model_dump(mode="json")),
            material_impact_resolved=False,
        )
        observed = vm.execute(scope, uuid4(), tree, job, Work(monotonic() + 90))
        assert observed["vm_stopped"] is True and observed["descendants_stopped"] is True
        assert observed["code"] == 0, base64.b64decode(str(observed["stderr"]))
        assert base64.b64decode(str(observed["stdout"])) == expected

    server = b"""import sqlite3
from http.server import BaseHTTPRequestHandler,HTTPServer
class Handler(BaseHTTPRequestHandler):
 def log_message(self,*args): pass
 def do_POST(self):
  value=self.rfile.read(int(self.headers['Content-Length'])).decode()
  c=sqlite3.connect('/scratch/state.db')
  c.execute('create table if not exists data(value text)');c.execute('delete from data')
  c.execute('insert into data values (?)',(value,));c.commit();c.close()
  self.send_response(200);self.end_headers();self.wfile.write(value.encode())
 def do_GET(self):
  c=sqlite3.connect('/scratch/state.db')
  value=c.execute('select value from data').fetchone()[0];c.close()
  self.send_response(200);self.end_headers();self.wfile.write(value.encode())
HTTPServer(('127.0.0.1',8087),Handler).serve_forever()
"""
    tree = Checkpoint.from_files({"server.py": File(server)})
    job = GuestJob(
        recipe="python_script",
        target="server.py",
        seconds=30,
        probes=(
            GuestProbe(port=8087, path="/", method="POST", body="persisted"),
            GuestProbe(port=8087, path="/"),
        ),
        restart_between_probes=True,
    )
    scope = VerificationScope(
        project=uuid4(),
        run=uuid4(),
        checkpoint=tree.fingerprint,
        input_manifest=tree.fingerprint,
        environment=vm.environment,
        specification=digest(job.model_dump(mode="json")),
        material_impact_resolved=False,
    )
    observed = vm.execute(scope, uuid4(), tree, job, Work(monotonic() + 75))
    assert observed["vm_stopped"] is True and observed["restart_confirmed"] is True
    assert observed["restarts_observed"] == 1
    assert observed["probes"] == [{"status": 200, "body": "cGVyc2lzdGVk"}] * 2
