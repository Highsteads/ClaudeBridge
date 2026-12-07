#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_change_log_completeness.py
# Description: The change log tells the truth about itself: the refusals the
#              docs promise are recorded (rate limit once a minute, arguments,
#              delete gate), a write that fails is counted and reported, a
#              `since` with an offset reads the right month, reading is
#              bounded and says so, and a key without admin reads admin calls
#              without their arguments.
# Author:      CliveS & Claude Opus 5.5
# Date:        07-12-2026
# Version:     1.0

import json
import os
from datetime import datetime, timedelta, timezone

import pytest

from mcp_server import registry
from mcp_server.security import change_log as cl
from test_change_log import SECRET, _entries, _handler, _log, _tool

ADMIN = "aZ3xC8vB1nM6qW2eR7tY4uI9"
READ = "rL5kJ0hG3fD8sA2pO7iU1yT6"
SCOPES = {"tokens": {ADMIN: {"name": "desk", "scopes": ["read", "write", "admin"]},
                     READ: {"name": "phone", "scopes": ["read"]}}}


def _call(h, name, args, key=ADMIN):
    return h._handle_tools_call(1, {"name": name, "arguments": args},
                                headers={"authorization": f"Bearer {key}"})


# ── refusals that are recorded ───────────────────────────────────────────────

def test_an_unknown_argument_on_a_write_tool_is_recorded(tmp_path):
    h = _handler(tmp_path, {"variable_update": _tool(lambda **kw: "{}", {"variable": {}})}, SCOPES)
    assert _call(h, "variable_update", {"variable": "v", "valeu": "1"})["error"]["code"] == -32602
    (e,) = _entries(h.change_log)
    assert e["outcome"] == "refused" and "valeu" in e["error"] and e["key"] == "desk"
    h.change_log.stop()


def test_a_missing_argument_on_a_read_tool_is_not_recorded(tmp_path):
    spec = {"description": "t", "inputSchema": {"type": "object", "properties": {"q": {}},
                                                "required": ["q"]},
            "function": lambda **kw: "[]"}
    h = _handler(tmp_path, {"search_entities": spec}, SCOPES)
    assert _call(h, "search_entities", {})["error"]["code"] == -32602
    assert _entries(h.change_log) == []
    h.change_log.stop()


def test_a_rate_limited_write_is_recorded_once_a_minute(tmp_path):
    h = _handler(tmp_path, {"variable_update": _tool(lambda **kw: "{}", {"variable": {}})}, SCOPES)
    h.rate_limiter.per_minute = 1
    h.rate_limiter.admin_multiplier = 1.0
    for _ in range(6):
        _call(h, "variable_update", {"variable": "v"})
    entries = _entries(h.change_log)
    refused = [e for e in entries if e["outcome"] == "refused"]
    assert len(entries) == 2 and len(refused) == 1
    assert "Rate limit exceeded" in refused[0]["error"]
    h.change_log.stop()


def test_a_delete_gate_refusal_is_recorded(tmp_path):
    spec = registry.spec_for("delete_device")
    h = _handler(tmp_path, {"delete_device": {"description": "d",
                                              "inputSchema": spec.input_schema,
                                              "function": lambda **kw: "{}"}}, SCOPES)
    _call(h, "delete_device", {"device_id": 123456789})
    (e,) = _entries(h.change_log)
    assert e["outcome"] == "refused" and "deletion is disabled" in e["error"]
    h.change_log.stop()


# ── a write that fails is counted ────────────────────────────────────────────

def test_a_failed_write_is_counted_and_reported_in_the_next_entry(tmp_path, monkeypatch):
    log = _log(tmp_path)
    real = log._write
    calls = {"n": 0}

    def flaky(out):
        calls["n"] += 1
        if calls["n"] <= 2:
            raise OSError("disk full")
        real(out)
    monkeypatch.setattr(log, "_write", flaky)
    for i in range(3):
        log.record(key="k", tool="fire_trigger", args={"i": i}, outcome="ok")
    assert log.flush()
    assert log.stats()["write_failures_total"] == 2
    (e,) = _entries(log)
    assert e["not_written_before_this"] == 2
    assert log.stats()["lost_not_yet_reported"] == 0
    assert "disk full" in log.stats()["last_write_error"]
    log.stop()


def test_an_overflow_count_survives_a_failed_write(tmp_path, monkeypatch):
    log = _log(tmp_path)
    log._dropped = 4                                    # four lost to the full queue
    real = log._write
    calls = {"n": 0}

    def flaky(out):
        calls["n"] += 1
        if calls["n"] == 1:
            raise OSError("folder unwritable")
        real(out)
    monkeypatch.setattr(log, "_write", flaky)
    log.record(key="k", tool="fire_trigger", args={}, outcome="ok")
    log.record(key="k", tool="fire_trigger", args={}, outcome="ok")
    (e,) = _entries(log)
    assert e["missed_before_this"] == 4 and e["not_written_before_this"] == 1
    log.stop()


def test_health_reports_the_change_log_to_an_admin(tmp_path):
    h = _handler(tmp_path, {}, SCOPES)
    import threading
    h._sessions_lock = threading.Lock()
    h._sessions = {}
    h._resources = {}
    assert h.get_health_data()["change_log"]["write_failures_total"] == 0
    assert "change_log" not in h.health_for_caller({"Authorization": f"Bearer {READ}"})
    h.change_log.stop()


# ── reading ──────────────────────────────────────────────────────────────────

def test_a_since_with_an_offset_reads_last_months_file(tmp_path):
    local = datetime.now().astimezone().tzinfo
    first = datetime(2026, 10, 1, 0, 30, tzinfo=local)
    late_sept = first - timedelta(hours=1)               # 30 Sep 23:30 local
    log = _log(tmp_path, clock=lambda: late_sept.timestamp())
    log.record(key="k", tool="fire_trigger", args={}, outcome="ok")
    assert log.flush()
    # The same instant as two hours before late_sept, written in a zone well
    # east of local time, so its own year and month may say October.
    since = (late_sept - timedelta(hours=2)).astimezone(timezone(timedelta(hours=14)))
    assert [e["tool"] for e in log.read(since=since.isoformat())["entries"]] == ["fire_trigger"]
    log.stop()


def test_a_search_that_matches_nothing_stops_and_says_so(tmp_path, monkeypatch):
    monkeypatch.setattr(cl, "MAX_LINES_SCANNED", 5)
    log = _log(tmp_path)
    for i in range(12):
        log.record(key="k", tool="fire_trigger", args={"i": i}, outcome="ok")
    assert log.flush()
    got = log.read(tool="no_such_tool")
    assert got["scan_limit_reached"] is True and got["lines_scanned"] == 5
    assert log.read(limit=3)["entries"][0]["args"] == {"i": 11}
    log.stop()


def test_reading_stops_after_the_file_cap(tmp_path, monkeypatch):
    monkeypatch.setattr(cl, "MAX_FILES_SCANNED", 2)
    folder = tmp_path / "change-log"
    os.makedirs(folder)
    for month in range(1, 6):
        (folder / f"changes-2026-{month:02d}.jsonl").write_text(
            json.dumps({"time": f"2026-{month:02d}-02T10:00:00+00:00", "tool": "x"}) + "\n")
    log = cl.ChangeLog(str(folder), secret_values=dict)
    got = log.read(tool="nothing")
    assert got["scan_limit_reached"] is True and got["lines_scanned"] == 2
    log.stop()


# ── a key without admin ──────────────────────────────────────────────────────

def _change_log_tool(h):
    spec = registry.spec_for("change_log")
    h._tools["change_log"] = {"description": spec.description, "inputSchema": spec.input_schema,
                              "function": lambda **kw: json.dumps(spec.func(h, **kw))}


@pytest.mark.parametrize("full", [False, True])
def test_a_read_key_sees_admin_calls_without_their_arguments(tmp_path, full):
    code = "unlock('front door', pin='0000')\nprint('a private note')"
    h = _handler(tmp_path, {
        "execute_indigo_python": _tool(lambda **kw: '{"success": false, "error": "boom"}',
                                       {"code": {"type": "string"}}),
        "variable_update": _tool(lambda **kw: '{"success": true}',
                                 {"variable": {"type": "string"}, "value": {"type": "string"}}),
    }, SCOPES)
    _change_log_tool(h)
    h._get_secret_redactor = lambda: type("R", (), {"load": staticmethod(lambda: {})})()
    _call(h, "execute_indigo_python", {"code": code})
    _call(h, "variable_update", {"variable": "mode", "value": "away"})
    assert h.change_log.flush()

    def read(key):
        resp = _call(h, "change_log", {"full": full}, key=key)
        return json.loads(resp["result"]["content"][0]["text"])["entries"]

    admin_view = read(ADMIN)
    assert any("a private note" in json.dumps(e) for e in admin_view)
    phone_view = read(READ)
    py = next(e for e in phone_view if e["tool"] == "execute_indigo_python")
    assert "args" not in py and "error" not in py and "admin" in py["args_withheld"]
    assert py["key"] == "desk" and py["outcome"] == "failed" and "time" in py
    var = next(e for e in phone_view if e["tool"] == "variable_update")
    assert var["args"] == {"variable": "mode", "value": "away"}
    assert "a private note" not in json.dumps(phone_view) and "0000" not in json.dumps(phone_view)
    h.change_log.stop()


def test_withholding_fails_closed_on_a_reply_it_cannot_read():
    out = json.loads(cl.withhold_admin_args("not json at all"))
    assert out["success"] is False


def test_an_entry_without_a_stored_scope_is_judged_by_its_tool():
    reply = json.dumps({"entries": [{"tool": "run_script", "event": "job finished",
                                     "error": f"failed with {SECRET}"},
                                    {"tool": "fire_trigger", "error": "no such trigger"}]})
    out = json.loads(cl.withhold_admin_args(reply))["entries"]
    assert "error" not in out[0] and out[1]["error"] == "no such trigger"
