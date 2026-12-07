#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_exec_capture_threads.py
# Description: Audit D of 3.12.5 (D1 to D3). Through the real
#              execute_indigo_python and run_script handlers: a thread, a
#              Timer and a pool task the script starts that raise put their
#              traceback in the reply and nothing in the host's stderr; a pool
#              kept between runs sends each run's work to that run's reply; a
#              host pool first started during a run never feeds host output
#              into the reply; and a run's buffers are released when it ends.
# Author:      CliveS & Claude Opus 5.5
# Date:        07-12-2026
# Version:     1.0

import builtins
import io
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest

from mcp_server.common import exec_lock

from test_exec_capture_and_ownership import _run, _shell

TOOLS = ["execute_indigo_python", "run_script"]


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    gate = threading.Event()
    monkeypatch.setattr(builtins, "_cb_gate", gate, raising=False)
    exec_lock.reset_for_tests()
    yield gate
    gate.set()
    deadline = time.monotonic() + 5
    while exec_lock.status()["running"] and time.monotonic() < deadline:
        time.sleep(0.01)
    exec_lock.reset_for_tests()


class _Host:
    """Stand-ins for the host's stdout and stderr, and Python's own
    threading.excepthook in place of pytest's (which would swallow a thread's
    traceback before it reached any stream). Set inside the test body."""

    def __enter__(self):
        self.saved = sys.stdout, sys.stderr, threading.excepthook
        self.out, self.err = io.StringIO(), io.StringIO()
        sys.stdout, sys.stderr = self.out, self.err
        threading.excepthook = threading.__excepthook__
        return self

    def __exit__(self, *exc):
        sys.stdout, sys.stderr, threading.excepthook = self.saved


RAISING_THREAD = ("import threading\n"
                  "t = threading.Thread(target=lambda: 1/0); t.start(); t.join()\n"
                  "print('main carried on')\n")
RAISING_TIMER = ("import threading\n"
                 "t = threading.Timer(0.01, lambda: 1/0); t.start(); t.join()\n"
                 "print('main carried on')\n")
RAISING_POOL_TASK = ("import concurrent.futures as cf\n"
                     "p = cf.ThreadPoolExecutor(1)\n"
                     "f = p.submit(lambda: 1/0)\n"
                     "cf.wait([f])\n"
                     "p.shutdown()\n"
                     "print('main carried on')\n")


@pytest.mark.parametrize("tool", TOOLS)
@pytest.mark.parametrize("body", [RAISING_THREAD, RAISING_TIMER, RAISING_POOL_TASK],
                         ids=["thread", "timer", "pool-task-never-read"])
def test_a_raising_thread_puts_its_traceback_in_the_reply(tmp_path, monkeypatch, tool, body):
    with _Host() as host:
        _, out = _run(tool, tmp_path, monkeypatch, body)
    assert out["success"] is True
    assert out["stdout"] == "main carried on\n"
    assert "ZeroDivisionError" in out.get("stderr", "")
    assert "ZeroDivisionError" not in host.err.getvalue()
    assert "ZeroDivisionError" not in host.out.getvalue()


@pytest.mark.parametrize("tool", TOOLS)
def test_a_pool_kept_between_runs_sends_each_runs_work_to_that_run(tmp_path, monkeypatch, tool):
    pool = ThreadPoolExecutor(1)            # one worker, so both runs reuse it
    monkeypatch.setattr(builtins, "_cb_pool", pool, raising=False)
    body = ("import builtins\n"
            "builtins._cb_pool.submit(print, builtins._cb_word).result()\n")
    try:
        with _Host() as host:
            monkeypatch.setattr(builtins, "_cb_word", "run1 work", raising=False)
            _, first = _run(tool, tmp_path, monkeypatch, body)
            monkeypatch.setattr(builtins, "_cb_word", "run2 work", raising=False)
            _, second = _run(tool, tmp_path, monkeypatch, body)
    finally:
        pool.shutdown()
    assert first["stdout"] == "run1 work\n"
    assert second["stdout"] == "run2 work\n"
    assert "work" not in host.out.getvalue()


def test_a_host_pool_first_started_during_a_run_keeps_host_work_out(_clean, monkeypatch):
    pool = ThreadPoolExecutor(1)
    monkeypatch.setattr(builtins, "_cb_hostpool", pool, raising=False)
    body = ("import builtins\n"
            "builtins._cb_hostpool.submit(lambda: None).result()\n"   # starts the worker
            "builtins._cb_gate.wait(5)\n"
            "print('released')\n")
    try:
        with _Host() as host:
            first = _shell().execute_indigo_python(body, wait_seconds=0.2)
            assert first["status"] == "running"
            pool.submit(print, "HOSTWORK_IN_RUN").result()         # the host, meanwhile
            _clean.set()
            done = _shell().execute_indigo_python(job_id=first["job_id"], wait_seconds=5)
            pool.submit(print, "HOSTWORK_AFTER").result()
    finally:
        pool.shutdown()
    assert done["stdout"] == "released\n"
    assert "HOSTWORK_IN_RUN" in host.out.getvalue()
    assert "HOSTWORK_AFTER" in host.out.getvalue()


def test_a_run_drops_its_buffers_when_it_ends():
    with exec_lock.captured_output() as (out, err):
        route = exec_lock.current_route()
        print("inside")
    assert out.getvalue() == "inside\n"            # the caller's own reference is kept
    assert route.live is False and route.out is None and route.err is None


def test_a_thread_outliving_its_run_prints_to_the_host_not_a_dead_buffer():
    release = threading.Event()
    with _Host() as host:
        with exec_lock.captured_output() as (out, _err):
            t = threading.Thread(target=lambda: (release.wait(5), print("late line")))
            t.start()
        release.set()
        t.join(5)
    assert out.getvalue() == ""
    assert "late line" in host.out.getvalue()


class _RouteEndingMidway:
    """A route whose run ends between the hook's reads of its error buffer:
    the first read finds the buffer, every later one finds it dropped."""

    def __init__(self, err):
        self.out, self._err, self.live, self.reads = None, err, True, 0

    @property
    def err(self):
        self.reads += 1
        return self._err if self.reads == 1 else None


@pytest.mark.parametrize("buffer", ["dropped", "closed"])
def test_a_pool_task_keeps_its_own_error_when_its_run_ends_meanwhile(buffer):
    # Audit E7: the run ending between the check and the write raised
    # AttributeError, which replaced the task's own error in its future.
    exec_lock._install_routing()
    err = io.StringIO()
    if buffer == "closed":
        err.close()                     # a write now raises ValueError
    route = _RouteEndingMidway(err)
    pool = ThreadPoolExecutor(1)
    saved = getattr(exec_lock._ROUTES, "route", None)
    exec_lock._ROUTES.route = route
    try:
        future = pool.submit(lambda: 1 / 0)
    finally:
        exec_lock._ROUTES.route = saved
    try:
        with pytest.raises(ZeroDivisionError):
            future.result(timeout=5)
    finally:
        pool.shutdown()
