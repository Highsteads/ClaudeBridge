#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_code_run_host.py
# Description: What execute_indigo_python and run_script do whatever the code
#              they run does: the printed text and the error are kept, the slot
#              is freed, and what the run changed in the shared plugin host is
#              put back and named.
# Author:      CliveS & Claude Opus 5.6
# Date:        22-12-2026
# Version:     1.0

import builtins
import io
import logging
import os
import socket
import sys
import threading
import time
import types
from types import SimpleNamespace

import pytest

import indigo  # the conftest stub
from conftest import dispatch_tool
from mcp_server.common import exec_lock, run_host
from mcp_server.common.text_safety import exception_text
from mcp_server.tools.script_tools.script_tools_handler import ScriptToolsHandler
from mcp_server.tools.scripting_shell.scripting_shell_handler import ScriptingShellHandler

LOG = logging.getLogger("test-code-run-host")


@pytest.fixture(autouse=True)
def gate(tmp_path, monkeypatch):
    install = tmp_path / "Indigo 2025.2"
    install.mkdir()
    (tmp_path / "Python Scripts").mkdir()
    monkeypatch.setattr(indigo.server, "getInstallFolderPath", lambda: str(install),
                        raising=False)
    event = threading.Event()
    monkeypatch.setattr(builtins, "_cb_gate", event, raising=False)
    exec_lock.reset_for_tests()
    yield event
    event.set()
    deadline = time.monotonic() + 5
    while exec_lock.status()["running"] and time.monotonic() < deadline:
        time.sleep(0.01)
    exec_lock.reset_for_tests()


def _handlers():
    return dict(_secret_redactor=SimpleNamespace(load=lambda: {}),
                scripting_shell_handler=ScriptingShellHandler(None, LOG),
                script_tools_handler=ScriptToolsHandler(None, LOG))


def _code(tmp_path, code, **args):
    return dispatch_tool(tmp_path, "execute_indigo_python",
                         {"code": code, "wait_seconds": 5, **args}, **_handlers())


def _script(tmp_path, code):
    (tmp_path / "Python Scripts" / "Job.py").write_text(code, encoding="utf-8")
    return dispatch_tool(tmp_path, "run_script", {"name": "Job", "wait_seconds": 5},
                         **_handlers())


@pytest.fixture(params=[_code, _script], ids=["code", "script"])
def run(request, tmp_path):
    return lambda code: request.param(tmp_path, code)


# ── whatever the code raises ─────────────────────────────────────────────────

BAD_TEXT = """
class Odd(Exception):
    def __str__(self):
        raise RuntimeError('no text')
print('before')
raise Odd()
"""


def test_an_exception_whose_text_cannot_be_read_keeps_what_was_printed(run):
    out = run(BAD_TEXT)
    assert out["success"] is False
    assert out["error"] == "Odd: (its text could not be read)"
    assert out["stdout"] == "before\n"
    assert "line 6, in <module>" in out["traceback"]
    assert exec_lock.status()["running"] is None


@pytest.mark.parametrize("name", ["KeyboardInterrupt", "GeneratorExit", "BaseException"])
def test_what_is_not_an_ordinary_exception_keeps_what_was_printed(run, name):
    out = run(f"print('before')\nraise {name}('stop')\n")
    assert out["success"] is False and out["error"] == f"{name}: stop"
    assert out["stdout"] == "before\n" and "line 2, in <module>" in out["traceback"]


def test_a_very_long_error_is_cut_and_says_how_long_it_was(run):
    out = run("raise ValueError('x' * 50_000)\n")
    assert len(out["error"]) <= run_host.MAX_ERROR_CHARS + 200
    assert out["error_truncated"] == {"shown": 2000, "total": 50_000 + len("ValueError: ")}


def test_an_exit_code_that_cannot_be_compared_or_read_is_a_failure(run):
    out = run("""
class Code:
    def __eq__(self, other):
        raise RuntimeError('no')
    def __str__(self):
        raise RuntimeError('no')
import sys
print('before')
sys.exit(Code())
""")
    assert out["success"] is False and out["error"].startswith("SystemExit: ")
    assert out["stdout"] == "before\n"


@pytest.mark.parametrize("ending,ok", [("sys.exit()", True), ("sys.exit(0)", True),
                                       ("sys.exit(3)", False), ("sys.exit('no lamp')", False),
                                       # As Python itself ends: status 0 and status 1.
                                       ("sys.exit(False)", True), ("sys.exit('')", False)])
def test_an_exit_is_judged_by_its_code(run, ending, ok):
    out = run(f"import sys\nprint('x')\n{ending}\n")
    assert out["success"] is ok
    assert ok or out["error"].startswith("SystemExit: ")


def test_an_expression_whose_repr_fails_in_any_way_still_answers(tmp_path):
    out = _code(tmp_path, "type('T', (), {'__repr__': lambda s: (_ for _ in ()).throw(KeyboardInterrupt())})()",
                mode="eval")
    assert out["success"] is True
    assert out["value"].startswith("<repr failed: KeyboardInterrupt")


def test_an_exceptions_text_is_never_the_fault():
    class Odd(Exception):
        def __str__(self):
            raise SystemExit(1)
    assert exception_text(ValueError("a")) == "ValueError: a"
    assert exception_text(Odd()) == "Odd: (its text could not be read)"


def test_a_worker_that_fails_outside_the_code_frees_the_slot():
    class Odd(BaseException):
        def __str__(self):
            raise RuntimeError("no")

    def work():
        raise Odd()
    job, _busy = exec_lock.start("run_script", "x", work)
    out = exec_lock.wait(job, 5)
    assert out == {"success": False, "error": "Odd: (its text could not be read)"}
    assert exec_lock.status()["running"] is None


def test_an_error_whose_traceback_cannot_be_written_still_answers(run, monkeypatch):
    def broken(*args):
        raise RecursionError("too deep")
    monkeypatch.setattr(run_host.traceback, "format_exception", broken)
    out = run("print('before')\nraise ValueError('a')\n")
    assert out["error"] == "ValueError: a" and out["stdout"] == "before\n"
    assert out["traceback"] == "(the traceback could not be written)"


def test_a_thread_that_cannot_be_started_frees_the_slot(tmp_path, monkeypatch):
    def refuse(self):
        raise RuntimeError("can't start new thread")
    with monkeypatch.context() as m:
        m.setattr(threading.Thread, "start", refuse)
        with pytest.raises(RuntimeError):
            exec_lock.start("run_script", "x", dict)
    assert exec_lock.busy_error("run_script") is None
    assert _code(tmp_path, "print(1)")["stdout"] == "1\n"


@pytest.mark.parametrize("ask", [exec_lock.status, lambda: exec_lock.busy_error("run_script")])
def test_a_worker_that_is_only_just_starting_is_not_taken_for_dead(monkeypatch, ask):
    """For a moment a starting thread has its id and is not yet alive."""
    seen, set_id = [], threading.Thread._set_native_id

    def starting(self):
        set_id(self)
        if self.name.startswith("mcp-"):
            seen.append((self.ident is not None, self.is_alive(), ask()))
    monkeypatch.setattr(threading.Thread, "_set_native_id", starting)
    job, _busy = exec_lock.start("run_script", "x", lambda: {"success": True})
    assert exec_lock.wait(job, 5) == {"success": True}
    ((has_id, alive, answer),) = seen
    assert has_id and not alive, "the moment this test is about"
    assert (answer.get("running") or {}).get("job_id", answer.get("running_job_id")) == job.job_id


def test_health_frees_the_slot_of_a_dead_worker_too():
    dead = threading.Thread(target=lambda: None)
    dead.start()
    dead.join()
    job = exec_lock.Job("run_script", "x")
    job.thread, job.began = dead, True
    exec_lock._running = job
    assert exec_lock.status() == {"running": None, "uncollected": [job.job_id]}


def test_a_run_is_done_in_the_same_step_as_its_slot_is_freed(gate):
    """Otherwise a caller could find the slot free and the run not done."""
    job, _busy = exec_lock.start("run_script", "x", lambda: gate.wait(5) and {"success": True})
    done, held = job.done.set, []
    job.done.set = lambda: held.append((exec_lock._lock.locked(), exec_lock._running)) or done()
    gate.set()
    assert exec_lock.wait(job, 5) == {"success": True}
    assert held == [(True, None)]


def test_a_worker_found_dead_frees_the_slot():
    dead = threading.Thread(target=lambda: None)
    dead.start()
    dead.join()
    job = exec_lock.Job("run_script", "x")
    job.thread, job.began = dead, True
    exec_lock._running = job
    assert exec_lock.busy_error("run_script") is None
    assert exec_lock.collect("run_script", job.job_id, 0)["error"] == "the run's thread died"


# ── a run that printed nothing ───────────────────────────────────────────────

def test_a_run_that_printed_nothing_says_so(run):
    assert "printed nothing" in run("x = 1\n")["note"]
    assert "note" not in run("print(1)\n")
    assert "note" not in run("import sys; sys.stderr.write('x')\n")
    assert "note" not in run("raise ValueError(1)\n")


def test_an_expression_needs_no_such_note(tmp_path):
    out = _code(tmp_path, "None", mode="eval")
    assert out["value"] == "None" and "note" not in out


# ── the module a run is ──────────────────────────────────────────────────────

QUOTED = """
from __future__ import annotations
import dataclasses, pickle, sys, typing
@dataclasses.dataclass
class Lamp:
    kind: typing.ClassVar[str] = 'lamp'
    level: int = 3
print(len(dataclasses.fields(Lamp)), pickle.loads(pickle.dumps(Lamp())).level)
print(sys.modules[__name__].Lamp is Lamp)
"""


def test_the_code_is_a_real_module_while_it_runs(run):
    before = {n: sys.modules.get(n) for n in ("__main__", "__mcp_exec__")}
    out = run(QUOTED)
    assert out["success"] is True, out
    assert out["stdout"] == "1 3\nTrue\n"
    assert {n: sys.modules.get(n) for n in before} == before


def test_a_module_already_there_under_the_name_is_put_back(run, monkeypatch):
    there = {n: types.ModuleType(n) for n in ("__main__", "__mcp_exec__")}
    for name, module in there.items():
        monkeypatch.setitem(sys.modules, name, module)
    assert run("import sys\nprint(sys.modules[__name__].__dict__ is globals())\n")[
        "stdout"] == "True\n"
    assert all(sys.modules.get(n) is module for n, module in there.items())


def test_a_scripts_name_is_main_and_it_knows_its_file(tmp_path):
    out = _script(tmp_path, "print(__name__, __file__.endswith('Job.py'))\n")
    assert out["stdout"] == "__main__ True\n"


def test_the_plugins_own_future_imports_do_not_reach_the_code(run):
    assert run("def f(x: undefined_name): pass\n")["success"] is False


# ── what is put back ─────────────────────────────────────────────────────────

def test_what_a_run_changes_in_the_host_is_put_back_and_named(run, tmp_path, monkeypatch):
    monkeypatch.setenv("CB_TEST_KEPT", "old")
    root = logging.getLogger()
    quiet = logging.getLogger("cb-test-quiet")
    before = (list(sys.path), sys.path, sys.stdout, sys.stderr, list(root.handlers), root.handlers,
              root.level, logging.root.manager.disable, os.getcwd(), socket.getdefaulttimeout(),
              os.environ, dict(os.environ), type(sys))
    out = run(f"""
import io, logging, os, socket, sys
sys.path.insert(0, '/nowhere')
os.chdir({str(tmp_path)!r})
socket.setdefaulttimeout(7)
logging.basicConfig(level=logging.DEBUG, force=True)
logging.disable(logging.ERROR)
logging.getLogger('cb-test-quiet').disabled = True
os.environ['CB_TEST_KEPT'] = 'the new value'
os.environ['CB_TEST_ADDED'] = 'secret value'
print('said')
sys.stdout = io.StringIO()
sys.stderr = io.StringIO()
""")
    assert out["success"] is True, out
    assert out["stdout"] == "said\n"
    after = (list(sys.path), sys.path, sys.stdout, sys.stderr, list(root.handlers), root.handlers,
             root.level, logging.root.manager.disable, os.getcwd(), socket.getdefaulttimeout(),
             os.environ, dict(os.environ), type(sys))
    # The first run puts the routing streams in place, so the streams are
    # checked by what they are.
    assert before[:2] == after[:2] and before[4:] == after[4:]
    assert before[1] is after[1] and before[5] is after[5] and before[10] is after[10]
    assert all(isinstance(s, exec_lock._ThreadRoutedStream) for s in after[2:4])
    assert quiet.disabled is False and type(sys) is types.ModuleType
    assert out["put_back"] == [
        "sys.path", "sys.stdout, sys.stderr", "root log handlers", "root log level",
        "logging.disable", "loggers switched off", "working folder", "default socket timeout",
        "environment (CB_TEST_ADDED, CB_TEST_KEPT)"]
    assert "secret value" not in str(out)


def test_a_run_that_changed_nothing_says_nothing_of_it(run):
    assert "put_back" not in run("print(1)\n")


def test_what_a_run_added_and_took_away_again_is_no_change(run):
    before = list(sys.path)
    assert "put_back" not in run("import sys\nsys.path.append('/x')\nsys.path.remove('/x')\n")
    assert sys.path == before


def test_an_entry_a_run_took_away_is_back_in_its_old_place(run):
    before = list(sys.path)
    assert len(before) > 1
    assert run("import sys\ndel sys.path[0]\n")["put_back"] == ["sys.path"]
    assert sys.path == before
    assert run("import sys\nsys.path = sys.path[1:]\n")["put_back"] == ["sys.path"]
    assert sys.path == before


def test_a_long_list_of_names_is_cut_and_counted(run):
    out = run("import os\nfor n in range(7):\n    os.environ[f'CB_TEST_{n}'] = '1'\n")
    assert out["put_back"] == ["environment (CB_TEST_0, CB_TEST_1, CB_TEST_2, CB_TEST_3, "
                               "CB_TEST_4 and 2 more)"]


def test_a_stream_a_run_deletes_is_put_back(run):
    out = run("import sys\nprint('before')\ndel sys.stdout, sys.stderr\n")
    assert out["stdout"] == "before\n" and out["put_back"] == ["sys.stdout, sys.stderr"]
    assert run("print(1)\n")["stdout"] == "1\n"


def test_it_is_put_back_after_a_failure_too(run):
    out = run("import os\nos.environ['CB_TEST_ADDED'] = '1'\nraise KeyboardInterrupt()\n")
    assert out["put_back"] == ["environment (CB_TEST_ADDED)"]
    assert "CB_TEST_ADDED" not in os.environ


def test_things_replaced_outright_are_put_back(run):
    path, environ, handlers = sys.path, os.environ, logging.root.handlers
    out = run("import logging, os, sys\nsys.path = ['/x']\nos.environ = {}\n"
              "logging.root.handlers = []\nprint(1)\n")
    assert sys.path is path and os.environ is environ and logging.root.handlers is handlers
    assert out["put_back"][0] == "sys.path" and out["put_back"][-1] == "environment"


def test_a_step_that_fails_does_not_stop_the_rest(run, tmp_path):
    here = os.getcwd()
    gone = tmp_path / "gone"
    gone.mkdir()
    os.chdir(gone)
    try:
        out = run(f"import os, socket\nos.chdir('/')\nos.rmdir({str(gone)!r})\n"
                  "socket.setdefaulttimeout(9)\nprint(1)\n")
    finally:
        os.chdir(here)
    assert socket.getdefaulttimeout() is None
    assert out["put_back"][0].startswith("working folder (could not be put back: ")
    assert out["put_back"][1] == "default socket timeout"


def test_what_another_part_of_the_host_does_meanwhile_is_kept(tmp_path, gate):
    """The run goes on in the background while the host puts a log handler and
    a stream of its own in place; only the run's own changes are undone."""
    mine, stream = logging.NullHandler(), sys.stderr
    handlers = list(logging.root.handlers)
    job = _code(tmp_path, "import logging, builtins\n"
                          "logging.root.addHandler(logging.NullHandler())\n"
                          "builtins._cb_gate.wait(5)\n", wait_seconds=0)["job_id"]
    try:
        deadline = time.monotonic() + 5
        while len(logging.root.handlers) == len(handlers) and time.monotonic() < deadline:
            time.sleep(0.01)
        logging.root.addHandler(mine)
        host_stream = sys.stderr = SimpleNamespace(write=len, flush=lambda: None)
        gate.set()
        out = dispatch_tool(tmp_path, "execute_indigo_python",
                            {"job_id": job, "wait_seconds": 5}, **_handlers())
        assert out["put_back"] == ["root log handlers"]
        assert logging.root.handlers == handlers + [mine]
        assert sys.stderr is host_stream
    finally:
        sys.stderr = stream
        logging.root.removeHandler(mine)


def test_the_hosts_own_changes_to_the_search_path_meanwhile_are_kept(tmp_path, gate, monkeypatch):
    path = ["/a", "/b", "/c", *sys.path]
    monkeypatch.setattr(sys, "path", path)
    job = _code(tmp_path, "import builtins, sys\nsys.path.insert(0, '/run')\n"
                          "sys.path.remove('/a')\nbuiltins._cb_gate.wait(5)\n",
                wait_seconds=0)["job_id"]
    deadline = time.monotonic() + 5
    while "/a" in sys.path and time.monotonic() < deadline:
        time.sleep(0.01)
    assert sys.path is not path and sys.path[:3] == ["/run", "/b", "/c"]
    sys.path.remove("/b")
    sys.path.insert(0, "/host")
    gate.set()
    out = dispatch_tool(tmp_path, "execute_indigo_python", {"job_id": job, "wait_seconds": 5},
                        **_handlers())
    assert out["put_back"] == ["sys.path"]
    assert sys.path is path and path[:3] == ["/host", "/a", "/c"]
    assert "/run" not in path and "/b" not in path


def test_a_stream_the_host_sets_after_the_run_set_its_own_is_kept(tmp_path, gate):
    stream = sys.stderr
    job = _code(tmp_path, "import builtins, io, sys\nsys.stderr = io.StringIO()\n"
                          "sys.stderr.write('mine')\nbuiltins._cb_gate.wait(5)\n",
                wait_seconds=0)["job_id"]
    try:
        deadline = time.monotonic() + 5
        while not isinstance(sys.stderr, io.StringIO) and time.monotonic() < deadline:
            time.sleep(0.01)
        host_stream = sys.stderr = SimpleNamespace(write=len, flush=lambda: None)
        gate.set()
        out = dispatch_tool(tmp_path, "execute_indigo_python",
                            {"job_id": job, "wait_seconds": 5}, **_handlers())
        assert sys.stderr is host_stream and "put_back" not in out
    finally:
        sys.stderr = stream


# ── the job ──────────────────────────────────────────────────────────────────

GATED = "# a note\n\nlamp = 'hall'\nimport builtins\nbuiltins._cb_gate.wait(5)\nprint('done')\n"


def test_a_job_that_came_back_running_is_given_twice_and_kept_its_time(tmp_path, gate,
                                                                       monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(exec_lock, "_now", lambda: now[0])
    job = _code(tmp_path, GATED, wait_seconds=0)["job_id"]
    gate.set()
    collect = lambda: dispatch_tool(tmp_path, "execute_indigo_python",      # noqa: E731
                                    {"job_id": job, "wait_seconds": 5}, **_handlers())
    assert collect()["stdout"] == "done\n"
    now[0] += exec_lock.RESULT_TTL_SECONDS
    assert collect()["stdout"] == "done\n"
    now[0] += 1
    gone = collect()
    assert gone["success"] is False and "restarted" in gone["error"]


def test_a_run_that_ended_inside_its_call_is_not_kept(tmp_path):
    _code(tmp_path, "print(1)")
    assert exec_lock._finished == {}


def test_a_refused_session_is_told_whose_run_it_is(tmp_path, gate):
    first = _code(tmp_path, GATED, wait_seconds=0)
    second = _code(tmp_path, "print(2)")
    said = second["error"]
    assert "first line: lamp = 'hall'" in said and first["job_id"] in said
    assert exec_lock._running.started_local in said
    assert "leave its result alone" in said


def test_another_key_is_told_neither_the_job_nor_its_code(tmp_path, gate):
    first = _code(tmp_path, GATED, wait_seconds=0)
    token = exec_lock.set_caller("another key")
    try:
        said = exec_lock.busy_error("run_script")["error"]
    finally:
        exec_lock.reset_caller(token)
    assert "lamp" not in said and first["job_id"] not in said


def test_the_first_line_of_code_is_not_in_health(tmp_path, gate):
    _code(tmp_path, GATED, wait_seconds=0)
    assert "lamp" not in str(exec_lock.status())


# ── stopping with a run still going ──────────────────────────────────────────

def test_a_run_cut_off_by_a_stop_is_recorded_and_said_once(caplog, gate):
    from mcp_server.mcp_handler import MCPHandler
    records, order = [], []
    log = SimpleNamespace(record_job_finished=lambda **kw: records.append(kw) or order.append("r"),
                          stop=lambda: order.append("stop"))
    h = object.__new__(MCPHandler)
    h.logger, h.change_log, h.entity_index_manager = LOG, log, None
    job, _busy = exec_lock.start("run_script", "Job.py", lambda: gate.wait(5) and {"success": True})
    with caplog.at_level(logging.WARNING, logger=LOG.name):
        h.stop()
    assert [r["job_id"] for r in records] == [job.job_id]
    assert records[0]["ok"] is False and "cut off" in records[0]["error"]
    assert order == ["r", "stop"], "the record goes in before the log closes"
    assert len(caplog.records) == 1 and "may have done only part" in caplog.text


def test_a_stop_with_nothing_running_says_nothing(caplog):
    from mcp_server.mcp_handler import MCPHandler
    h = object.__new__(MCPHandler)
    h.logger, h.change_log, h.entity_index_manager = LOG, None, None
    with caplog.at_level(logging.WARNING, logger=LOG.name):
        h.stop()
    assert caplog.records == []
