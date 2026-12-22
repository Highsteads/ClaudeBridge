#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_runaway_output.py
# Description: A loop that prints for ever used to fill the plugin host's
#              memory. A run's output is now kept up to a limit and counted
#              after that: the reply gives the full count, /health shows it
#              while the run goes on, and a secret at the reply's cut is still
#              seen whole by the redaction.
# Author:      CliveS & Claude Opus 5.6
# Date:        22-12-2026
# Version:     1.0

import builtins
import subprocess
import sys
import threading

import pytest

from mcp_server.common import exec_lock, output_clip

from conftest import SERVER_PLUGIN
from test_exec_capture_and_ownership import _gate, _run, _shell  # noqa: F401 (a fixture)

TOOLS = ["execute_indigo_python", "run_script"]
LIMIT = 20_000


@pytest.fixture(autouse=True)
def _small_limit(monkeypatch):
    monkeypatch.setattr(exec_lock, "MAX_KEPT_CHARS", LIMIT)


def test_the_limit_is_one_megabyte(monkeypatch):
    monkeypatch.undo()
    assert exec_lock.MAX_KEPT_CHARS == 1024 * 1024


@pytest.mark.parametrize("tool", TOOLS)
def test_the_reply_counts_everything_and_keeps_the_start(tmp_path, monkeypatch, tool):
    body = ("import sys\nprint('START')\nfor _ in range(5000): print('x' * 99)\n"
            "sys.stderr.write('e' * 30000)\n")
    _, out = _run(tool, tmp_path, monkeypatch, body)
    assert out["stdout"].startswith("START\n")
    assert out["stdout_truncated"]["total"] == 6 + 5000 * 100
    assert out["stderr_truncated"]["total"] == 30000


def test_no_more_than_the_limit_is_held():
    with exec_lock.captured_output() as (out, _err):
        for _ in range(100):
            print("y" * 999)
    assert len(out.getvalue()) == LIMIT and out.total == 100_000
    with exec_lock.captured_output() as (out, _err):
        print("y" * 3 * LIMIT, end="")              # one write past the limit on its own
    assert len(out.getvalue()) == LIMIT and out.total == 3 * LIMIT


def test_threads_writing_at_once_lose_no_count():
    buf = exec_lock.BoundedText(500)
    threads = [threading.Thread(target=lambda: [buf.write("ab") for _ in range(2000)])
               for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert buf.total == 32_000 and buf.getvalue() == "ab" * 250


class _Text(str):
    """Text that does something at the moment the buffer cuts it, which is
    inside the write: the place where another write can come in."""

    during = staticmethod(lambda: None)

    def __getitem__(self, item):
        self.during()
        return str(self)[item]


def _ends_within(seconds, work):
    """Whether `work` ends in time. On a thread, so a hang fails one test."""
    thread = threading.Thread(target=work, daemon=True)
    thread.start()
    thread.join(seconds)
    return not thread.is_alive()


def test_two_writes_at_the_same_moment_keep_no_more_than_the_limit():
    buf = exec_lock.BoundedText(100)
    both = threading.Barrier(2)

    def together():
        try:
            both.wait(0.3)                  # only met if both are inside at once
        except threading.BrokenBarrierError:
            pass

    text = _Text("a" * 100)
    text.during = together
    threads = [threading.Thread(target=buf.write, args=(text,)) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(5)
    assert len(buf.getvalue()) == 100 and buf.total == 200


def test_a_print_from_inside_a_print_does_not_wait_for_itself():
    """Python can tidy away a script's object in the middle of a write, and the
    object's own clean-up may print."""
    buf = exec_lock.BoundedText(100)
    text = _Text("outer")
    text.during = lambda: buf.write("inner")
    assert _ends_within(5, lambda: buf.write(text))
    assert buf.total == 10 and sorted(buf.getvalue()) == sorted("outerinner")


def test_health_never_waits_for_a_run_that_is_printing(monkeypatch):
    inside, go = threading.Event(), threading.Event()
    text = _Text("abc")
    text.during = lambda: (inside.set(), go.wait(10))

    def work():
        with exec_lock.captured_output() as (out, _err):
            out.write("12345")
            out.write(text)
        return {"success": True}

    exec_lock.reset_for_tests()
    job, _busy = exec_lock.start("run_script", "'Demo.py'", work)
    seen = []
    try:
        assert inside.wait(5)
        monkeypatch.setattr(exec_lock, "HARD_CEILING_SECONDS", -1)
        assert _ends_within(3, lambda: seen.extend([exec_lock.status()["running"],
                                                    exec_lock.wedged_info()]))
        assert [s["printed_characters"] for s in seen] == [8, 8]
        assert job.output is not None
    finally:
        go.set()
    assert job.done.wait(5)
    assert job.output is None, "a finished run must not keep what it printed"
    exec_lock.reset_for_tests()


CLEAN_UP_PRINTS = """
import os
import sys
sys.path.insert(0, sys.argv[1])
from mcp_server.common import exec_lock
CODE = '''
class Node:
    def __init__(self):
        self.me = self
    def __del__(self):
        print("node closed")
for i in range(60000):
    Node()
    print("reading", i)
'''
def work():
    with exec_lock.captured_output() as (out, _err):
        exec(CODE, {"__name__": "__main__"})
    return {"success": True}
job, _busy = exec_lock.start("execute_indigo_python", "demo", work)
while not job.done.wait(0.01):
    exec_lock.status()
os._exit(0 if job.result["success"] else 3)     # objects still left would print on the way out
"""


def test_a_script_whose_objects_print_as_they_go_still_finishes():
    """In a process of its own: a hang here would hold the run slot for every
    test after it."""
    done = subprocess.run([sys.executable, "-c", CLEAN_UP_PRINTS, str(SERVER_PLUGIN)],
                          capture_output=True, text=True, encoding="utf-8", timeout=40)
    assert done.returncode == 0, done.stderr[-500:]


def test_what_is_shown_is_what_is_left_after_redaction(monkeypatch):
    """Redaction can take a cut-off text below the reply's limit. It is still
    cut off, and the count shown is of what is there."""
    monkeypatch.setattr(output_clip, "_failure_redactor", lambda text: "[redacted]")
    result = {}
    output_clip.clip_into(result, "stdout", "s" * 5000, 4000, failed=True, total=90_000)
    assert result["stdout"] == "[redacted]\n...[truncated]"
    assert result["stdout_truncated"] == {"shown": 10, "total": 90_000}


def test_only_text_is_taken():
    with pytest.raises(TypeError):
        exec_lock.BoundedText().write(b"x")


def test_health_shows_how_much_a_run_has_printed(_gate):  # noqa: F811
    code = "import builtins\nprint('z' * 40000)\nbuiltins._cb_ready.set()\nbuiltins._cb_gate.wait(5)"
    builtins._cb_ready = threading.Event()
    try:
        first = _shell().execute_indigo_python(code, wait_seconds=0)
        assert builtins._cb_ready.wait(5)
        running = exec_lock.status()["running"]
        assert running["job_id"] == first["job_id"]
        assert running["printed_characters"] == 40001
        _gate.set()
        done = _shell().execute_indigo_python(job_id=first["job_id"], wait_seconds=5)
    finally:
        del builtins._cb_ready
    assert done["stdout_truncated"]["total"] == 40001
    assert exec_lock.status()["running"] is None


@pytest.mark.parametrize("tool, cut", [("execute_indigo_python", 8000), ("run_script", 4000)])
def test_a_secret_at_the_replys_cut_is_still_redacted_whole(tmp_path, monkeypatch, tool, cut):
    secret = "sk-stand-in-0123456789abcdef"
    monkeypatch.setattr(output_clip, "_failure_redactor",
                        lambda text: text.replace(secret, "[redacted]"))
    body = (f"print('a' * {cut - 10} + '{secret}' + 'b' * 90000)\n"
            f"raise ValueError('no')\n")
    _, out = _run(tool, tmp_path, monkeypatch, body)
    assert out["success"] is False
    assert "sk-stand" not in out["stdout"]
    assert out["stdout_truncated"]["total"] == cut - 10 + len(secret) + 90_001


@pytest.mark.parametrize("tool", TOOLS)
def test_half_an_emoji_a_script_prints_does_not_reach_the_reply(tmp_path, monkeypatch, tool):
    _, out = _run(tool, tmp_path, monkeypatch, "print('hi ' + chr(0xD83D))\n")
    assert out["stdout"] == "hi \ufffd\n" and "stdout_truncated" not in out
