#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_exec_capture_and_ownership.py
# Description: execute_indigo_python and run_script capture only what their
#              own worker thread prints, never touch the host's sys.stdout, a
#              job belongs to the key that started it, run_script puts back
#              sys.path, the working folder and the socket timeout, and a
#              failed run's output is redacted before it is clipped.
# Author:      CliveS & Claude Opus 5.5
# Date:        07-12-2026
# Version:     1.0

import builtins
import io
import logging
import os
import socket
import sys
import threading
import time

import pytest

from mcp_server.common import exec_lock, output_clip
from mcp_server.tools.scripting_shell.scripting_shell_handler import ScriptingShellHandler

_LOGGER = logging.getLogger("test-exec-capture")
GATED = "import builtins\nbuiltins._cb_gate.wait(5)\nprint('released')\n"
# Prints first, then waits: what it printed is already in its buffer when
# something else replaces sys.stdout.
EARLY = "import builtins\nprint('released')\nbuiltins._cb_gate.wait(5)\n"


@pytest.fixture(autouse=True)
def _gate(monkeypatch):
    gate = threading.Event()
    monkeypatch.setattr(builtins, "_cb_gate", gate, raising=False)
    exec_lock.reset_for_tests()
    yield gate
    gate.set()
    deadline = time.monotonic() + 5
    while exec_lock.status()["running"] and time.monotonic() < deadline:
        time.sleep(0.01)
    exec_lock.reset_for_tests()


class _HostStdout:
    """A stand-in for the plugin host's own stdout, put back afterwards. Set
    inside the test body: pytest re-installs its own capture between fixture
    set-up and the test call."""

    def __enter__(self):
        self.real = sys.stdout
        self.sentinel = io.StringIO()
        sys.stdout = self.sentinel
        return self.sentinel

    def __exit__(self, *exc):
        sys.stdout = self.real


def _shell():
    return ScriptingShellHandler(data_provider=None, logger=_LOGGER)


def _script_handler(tmp_path, monkeypatch, body, name="Job.py"):
    from mcp_server.tools.script_tools import script_tools_handler as sth
    script = tmp_path / name
    script.write_text(body, encoding="utf-8")
    monkeypatch.setattr(sth, "_resolve", lambda n: str(script))
    return sth.ScriptToolsHandler(data_provider=None, logger=_LOGGER)


def _wait_finished():
    deadline = time.monotonic() + 5
    while exec_lock.status()["running"] and time.monotonic() < deadline:
        time.sleep(0.01)


# ── capture is per thread ────────────────────────────────────────────────────

def test_the_host_still_prints_normally_after_a_run():
    with _HostStdout() as host_stdout:
        out = _shell().execute_indigo_python("print('inside')", wait_seconds=5)
        print("host line")
    assert out["stdout"] == "inside\n"
    assert "host line" in host_stdout.getvalue() and "inside" not in host_stdout.getvalue()


def test_another_threads_print_does_not_land_in_the_jobs_output(_gate):
    # Finding 83: the old process-wide swap caught every thread's output.
    with _HostStdout() as host_stdout:
        first = _shell().execute_indigo_python(GATED, wait_seconds=0.1)
        assert first["status"] == "running"
        print("dashboard thread chatter")
        _gate.set()
        done = _shell().execute_indigo_python(job_id=first["job_id"], wait_seconds=5)
    assert done["stdout"] == "released\n"
    assert "dashboard thread chatter" in host_stdout.getvalue()


@pytest.mark.parametrize("tool", ["execute_indigo_python", "run_script"])
def test_a_late_finishing_job_leaves_a_newer_stdout_alone(_gate, tmp_path, monkeypatch, tool):
    # Finding 92, through the real handlers: something else installs its own
    # stdout while the job runs; the job finishing must not undo that.
    if tool == "run_script":
        handler = _script_handler(tmp_path, monkeypatch, EARLY)
        first = handler.run_script("Job.py", wait_seconds=0.1)
    else:
        handler = _shell()
        first = handler.execute_indigo_python(EARLY, wait_seconds=0.1)
    assert first["status"] == "running"
    real = sys.stdout
    newer = io.StringIO()
    sys.stdout = newer
    try:
        _gate.set()
        _wait_finished()
        assert sys.stdout is newer
    finally:
        sys.stdout = real
    collect = getattr(handler, tool)
    assert collect(job_id=first["job_id"], wait_seconds=5)["stdout"] == "released\n"


# ── a job belongs to its key ─────────────────────────────────────────────────

def _as(key, fn, *a, **k):
    token = exec_lock.set_caller(key)
    try:
        return fn(*a, **k)
    finally:
        exec_lock.reset_caller(token)


def test_only_the_key_that_started_a_job_can_collect_it(_gate):
    shell = _shell()
    first = _as("desk-key-11223344", shell.execute_indigo_python, GATED, wait_seconds=0.1)
    job_id = first["job_id"]
    _gate.set()
    _wait_finished()
    other = _as("phone-key-55667788", shell.execute_indigo_python, job_id=job_id, wait_seconds=1)
    assert other["success"] is False and "another access key" in other["error"]
    mine = _as("desk-key-11223344", shell.execute_indigo_python, job_id=job_id, wait_seconds=1)
    assert mine["stdout"] == "released\n"


def test_another_key_is_told_to_wait_not_given_the_job_id(_gate):
    shell = _shell()
    first = _as("desk-key-11223344", shell.execute_indigo_python, GATED, wait_seconds=0.1)
    busy = _as("phone-key-55667788", shell.execute_indigo_python, "print(1)", wait_seconds=0)
    assert busy["busy"] is True and "did NOT run" in busy["error"]
    assert first["job_id"] not in busy["error"] and "job_id=" not in busy["error"]
    own = _as("desk-key-11223344", shell.execute_indigo_python, "print(1)", wait_seconds=0)
    assert first["job_id"] in own["error"]


def test_the_dispatcher_names_the_caller_for_a_job(tmp_path, _gate):
    # The key reaches exec_lock through the real dispatch path.
    from test_change_log import _handler, _tool
    shell = _shell()
    h = _handler(tmp_path, {"execute_indigo_python": _tool(
        lambda **kw: __import__("json").dumps(shell.execute_indigo_python(**kw)),
        {"code": {"type": "string"}, "job_id": {"type": "string"},
         "wait_seconds": {"type": "number"}})})
    reply = h._handle_tools_call(1, {"name": "execute_indigo_python",
                                     "arguments": {"code": GATED, "wait_seconds": 0.1}},
                                 headers={"authorization": "Bearer desk-key-11223344"})
    import json
    job_id = json.loads(reply["result"]["content"][0]["text"])["job_id"]
    _gate.set()
    _wait_finished()
    out = _as("phone-key-55667788", exec_lock.collect, "execute_indigo_python", job_id, 0)
    assert out["success"] is False and "another access key" in out["error"]

    # Audit C14: both collects go through the dispatcher too, so a dispatcher
    # that named every caller as one owner would let the second key in.
    def collect(key):
        resp = h._handle_tools_call(2, {"name": "execute_indigo_python",
                                        "arguments": {"job_id": job_id, "wait_seconds": 0}},
                                    headers={"authorization": f"Bearer {key}"})
        return json.loads(resp["result"]["content"][0]["text"])
    other = collect("phone-key-55667788")
    # The dispatcher scrubs this sensitive tool's failure text; the refusal
    # itself is what matters.
    assert other["success"] is False and "stdout" not in other
    mine = collect("desk-key-11223344")
    assert mine["stdout"] == "released\n"
    h.change_log.stop()


# ── run_script puts the host back ────────────────────────────────────────────

def test_run_script_puts_back_the_search_path_folder_and_timeout(tmp_path, monkeypatch):
    # Finding 19: the script runs inside the plugin host, so what it changes
    # there outlived it, and a sys.path.insert on every run grew for ever.
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    body = ("import os, socket, sys\n"
            f"sys.path.insert(0, {str(tmp_path)!r})\n"
            f"os.chdir({str(elsewhere)!r})\n"
            "socket.setdefaulttimeout(3)\n")
    handler = _script_handler(tmp_path, monkeypatch, body)
    path_before, cwd_before = list(sys.path), os.getcwd()
    timeout_before = socket.getdefaulttimeout()
    for _ in range(3):
        assert handler.run_script("Job.py", wait_seconds=5)["success"] is True
    assert sys.path == path_before
    assert os.getcwd() == cwd_before
    assert socket.getdefaulttimeout() == timeout_before


# ── a failed run is redacted before it is clipped ────────────────────────────

def test_a_secret_across_the_clip_point_is_redacted_whole(monkeypatch):
    # Finding 63: clipping first cut the secret, and the cut half no longer
    # matched the value redaction looks for.
    secret = "s3cr3t-value-0123456789abcdef"
    monkeypatch.setattr(output_clip, "_failure_redactor",
                        lambda text: text.replace(secret, "[REDACTED]"))
    pad = "x" * (8000 - 10)
    code = f"print({pad!r} + {secret!r})\nraise RuntimeError('stop')\n"
    out = _shell().execute_indigo_python(code, wait_seconds=5)
    assert out["success"] is False
    assert "s3cr3t" not in out["stdout"] and secret[:10] not in out["stdout"]


def test_a_redactor_that_fails_withholds_the_output(monkeypatch):
    def broken(text):
        raise RuntimeError("no secrets file")
    monkeypatch.setattr(output_clip, "_failure_redactor", broken)
    out = _shell().execute_indigo_python("print('k=abc')\nraise ValueError('x')", wait_seconds=5)
    assert "k=abc" not in out["stdout"] and "withheld" in out["stdout"]


def test_a_real_handler_installs_its_redactor_for_failed_output(tmp_path):
    from unittest.mock import MagicMock
    from mcp_server.mcp_handler import MCPHandler
    before = output_clip._failure_redactor
    h = MCPHandler(data_provider=MagicMock(), scopes_file=str(tmp_path / "scopes.json"))
    try:
        assert output_clip._failure_redactor == h._redact_error_text
    finally:
        h.stop()
        output_clip.set_failure_redactor(before)


# ── threads the script starts inherit its capture (audit C1) ────────────────
# 3.12.4 captured only the worker thread, so a script that printed from a
# threading.Thread or a ThreadPoolExecutor came back with stdout "" (3.12.3
# returned the lines). A thread the script starts now inherits the route.

THREAD_BODY = ("import threading\n"
               "t = threading.Thread(target=lambda: print('from thread'))\n"
               "t.start(); t.join()\n")
POOL_BODY = ("from concurrent.futures import ThreadPoolExecutor\n"
             "with ThreadPoolExecutor(2) as p:\n"
             "    list(p.map(lambda i: print(f'pool {i}'), range(2)))\n")
NESTED_BODY = ("import threading\n"
               "def inner():\n"
               "    print('grandchild')\n"
               "def outer():\n"
               "    t = threading.Thread(target=inner); t.start(); t.join()\n"
               "t = threading.Thread(target=outer); t.start(); t.join()\n")
OUTLIVES_BODY = ("import builtins, threading\n"
                 "def late():\n"
                 "    builtins._cb_late_gate.wait(5)\n"
                 "    print('after the run')\n"
                 "t = threading.Thread(target=late, daemon=True); t.start()\n"
                 "builtins._cb_late_thread = t\n"
                 "print('during the run')\n")
BACKGROUND_BODY = ("import builtins, threading\n"
                   "builtins._cb_gate.wait(5)\n"
                   "t = threading.Thread(target=lambda: print('bg thread')); t.start(); t.join()\n")


def _run(tool, tmp_path, monkeypatch, body, wait=5):
    if tool == "run_script":
        handler = _script_handler(tmp_path, monkeypatch, body)
        return handler, handler.run_script("Job.py", wait_seconds=wait)
    handler = _shell()
    return handler, handler.execute_indigo_python(body, wait_seconds=wait)


@pytest.mark.parametrize("tool", ["execute_indigo_python", "run_script"])
@pytest.mark.parametrize("body,expected", [
    (THREAD_BODY, ["from thread"]),
    (POOL_BODY, ["pool 0", "pool 1"]),
    (NESTED_BODY, ["grandchild"]),
])
def test_output_from_threads_the_script_starts_is_captured(tmp_path, monkeypatch, tool,
                                                           body, expected):
    with _HostStdout() as host_stdout:
        _, out = _run(tool, tmp_path, monkeypatch, body)
    assert out["success"] is True
    assert sorted(out["stdout"].splitlines()) == expected
    assert not any(line in host_stdout.getvalue() for line in expected)


@pytest.mark.parametrize("tool", ["execute_indigo_python", "run_script"])
def test_a_thread_that_outlives_the_run_prints_to_the_host(tmp_path, monkeypatch, tool):
    late_gate = threading.Event()
    monkeypatch.setattr(builtins, "_cb_late_gate", late_gate, raising=False)
    with _HostStdout() as host_stdout:
        _, out = _run(tool, tmp_path, monkeypatch, OUTLIVES_BODY)
        late_gate.set()
        builtins._cb_late_thread.join(5)
    assert out["stdout"] == "during the run\n"
    assert "after the run" in host_stdout.getvalue()


@pytest.mark.parametrize("tool", ["execute_indigo_python", "run_script"])
def test_a_background_jobs_thread_output_is_collected(_gate, tmp_path, monkeypatch, tool):
    handler, first = _run(tool, tmp_path, monkeypatch, BACKGROUND_BODY, wait=0.1)
    assert first["status"] == "running"
    _gate.set()
    done = getattr(handler, tool)(job_id=first["job_id"], wait_seconds=5)
    assert done["stdout"] == "bg thread\n"


def test_a_host_thread_started_during_a_run_is_not_captured(_gate):
    with _HostStdout() as host_stdout:
        first = _shell().execute_indigo_python(GATED, wait_seconds=0.1)
        t = threading.Thread(target=lambda: print("host worker"))
        t.start()
        t.join()
        _gate.set()
        done = _shell().execute_indigo_python(job_id=first["job_id"], wait_seconds=5)
    assert done["stdout"] == "released\n"
    assert "host worker" in host_stdout.getvalue()


def test_the_thread_hook_is_installed_once_across_a_reload():
    import importlib.util
    exec_lock._install_routing()
    hooked = threading.Thread.start
    original = hooked._cb_original_start
    exec_lock._install_routing()
    assert threading.Thread.start is hooked
    saved = sys.stdout, sys.stderr
    spec = importlib.util.spec_from_file_location(
        "mcp_server.common.cb_exec_lock_reloaded", exec_lock.__file__)
    fresh = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(fresh)
    try:
        fresh._install_routing()
        assert threading.Thread.start._cb_original_start is original
        assert threading.Thread.start._cb_routes is fresh._ROUTES
    finally:
        sys.stdout, sys.stderr = saved
        with exec_lock._INSTALL_LOCK:
            exec_lock._install_thread_inheritance()
    assert threading.Thread.start._cb_original_start is original
    assert threading.Thread.start._cb_routes is exec_lock._ROUTES


# ── run_script undoes only its own sys.path changes (audit C12) ─────────────

def test_run_script_keeps_a_path_another_thread_added_meanwhile(_gate, tmp_path, monkeypatch):
    mine = str(tmp_path / "script-lib")
    theirs = str(tmp_path / "host-lib")
    gone = sys.path[-1]
    body = ("import builtins, sys\n"
            f"sys.path.insert(0, {mine!r})\n"
            f"sys.path.remove({gone!r})\n"
            "builtins._cb_gate.wait(5)\n")
    handler = _script_handler(tmp_path, monkeypatch, body)
    before = list(sys.path)
    original = sys.path
    try:
        first = handler.run_script("Job.py", wait_seconds=0.1)
        assert first["status"] == "running"
        sys.path.append(theirs)             # another part of the host, meanwhile
        _gate.set()
        _wait_finished()
        assert sys.path is original
        assert theirs in sys.path
        assert mine not in sys.path
        assert gone in sys.path
        assert [p for p in sys.path if p != theirs] == before
    finally:
        sys.path[:] = before
