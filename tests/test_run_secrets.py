#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_run_secrets.py
# Description: No part of a stored secret leaves in what is said about a run:
#              a text is checked for secrets whole and only then cut. The
#              refusal a second run gets, the change log's copy of it, and the
#              errors that are cut short.
# Author:      CliveS & Claude Opus 5.6
# Date:        22-12-2026
# Version:     1.0

import json

import pytest

from mcp_server.common import exec_lock, output_clip, run_host
from mcp_server.security import change_log as change_log_mod
from mcp_server.security.secret_redactor import SecretRedactor
from test_tasks_extension import LOG, PLAIN, run, server  # noqa: F401 - a fixture

# Forty characters, none of them real.
KEY = "Zx9Kq2Lm8Vb4Nc6Tr1Ys3Wd5Pf7Gh0Jk2Qa4Se6u"
VALUES = {KEY: "LAMP_KEY"}
WAITS = "\nimport builtins\nbuiltins._cb_gate.wait(5)\n"


@pytest.fixture()
def hidden(server, tmp_path, monkeypatch):      # noqa: F811
    """A server that knows KEY, with a real change log."""
    monkeypatch.setattr(output_clip, "_failure_redactor",
                        lambda text: SecretRedactor.redact_text(text, VALUES))
    server._secret_redactor.load = lambda: VALUES
    server.change_log = change_log_mod.ChangeLog(str(tmp_path / "log"), lambda: VALUES,
                                                 logger=LOG)
    yield server
    server.change_log.stop()


def _refused(h, code):
    """The reply to a second run while `code` goes on, and the log's text."""
    run(h, code + WAITS, caps=PLAIN)
    reply = run(h, "print(2)", caps=PLAIN)["result"]
    assert h.change_log.flush()
    log = "".join(open(p, encoding="utf-8").read() for p in h.change_log.files())
    assert "did NOT run" in reply["content"][0]["text"] and "did NOT run" in log
    return reply["content"][0]["text"], log


def _no_part_of_the_key(*texts):
    parts = {KEY[i:i + 6] for i in range(len(KEY) - 5)}
    for text in texts:
        assert not [p for p in parts if p in text], text


@pytest.mark.parametrize("before", [0, 30, 45, 60, 75, 79])
def test_a_secret_that_crosses_the_cut_in_the_first_line_is_hidden(hidden, before):
    line = "u = '" + "a" * max(0, before - 5) + KEY + "'"
    reply, log = _refused(hidden, line)
    _no_part_of_the_key(reply, log)
    assert "first line: u = 'aaa" in reply or before == 0


def test_a_secret_that_runs_on_past_the_first_line_is_hidden(hidden, monkeypatch):
    split = KEY[:20] + "\n" + KEY[20:]
    monkeypatch.setitem(VALUES, split, "LAMP_PEM")
    reply, log = _refused(hidden, f'pem = """{split}"""')
    _no_part_of_the_key(reply, log)
    assert "first line: pem = " in reply


def test_a_line_that_cannot_be_checked_is_left_out(hidden, monkeypatch):
    def broken(text):
        raise OSError("no secrets file")
    monkeypatch.setattr(output_clip, "_failure_redactor", broken)
    run(hidden, "lamp = 'hall'" + WAITS, caps=PLAIN)
    said = exec_lock.busy_error("run_script")["error"]
    assert "lamp" not in said and "first line" not in said
    assert "execute_indigo_python" in said and exec_lock._running.job_id in said


def test_the_handlers_own_check_says_when_it_could_not_be_made(tmp_path):
    from unittest.mock import MagicMock
    from mcp_server.mcp_handler import MCPHandler
    before = output_clip._failure_redactor
    h = MCPHandler(data_provider=MagicMock(), scopes_file=str(tmp_path / "scopes.json"))
    try:
        h._secret_redactor = MagicMock()
        h._secret_redactor.load.return_value = VALUES
        assert output_clip.without_secrets(f"a {KEY} b") == "a [redacted LAMP_KEY] b"
        h._secret_redactor.load.side_effect = OSError("no secrets file")
        assert output_clip.without_secrets("a b") is None
    finally:
        h.stop()
        assert output_clip._failure_redactor is None
        output_clip.set_failure_redactor(before)


def test_the_error_of_a_run_that_dies_outside_the_code_is_checked_then_cut(hidden):
    def work():
        raise RuntimeError("x" * (exec_lock.MAX_ERROR_CHARS - 34) + KEY + "y" * 5000)
    job, _busy = exec_lock.start("run_script", "x", work)
    out = exec_lock.wait(job, 5)
    _no_part_of_the_key(json.dumps(out))
    assert len(out["error"]) < exec_lock.MAX_ERROR_CHARS + 50
    assert out["error_truncated"]["shown"] == exec_lock.MAX_ERROR_CHARS


def test_why_something_was_not_put_back_is_checked_then_cut(hidden, monkeypatch):
    def refuse(level):
        raise ValueError("x" * 170 + KEY)
    monkeypatch.setattr(run_host.logging, "disable", refuse)
    monkeypatch.setattr(run_host.logging.root.manager, "disable", 0)
    out = run(hidden, "import logging\nlogging.root.manager.disable = 30\nprint(1)\n",
              caps=PLAIN, wait_seconds=5)["result"]["content"][0]["text"]
    assert "could not be put back" in out
    _no_part_of_the_key(out)
