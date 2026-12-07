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
