#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_external_tool_outcomes.py
# Description: Plugin-provided tools, deep review batch E (findings 102, 103,
#              112 and 173). One unreadable manifest cannot stop the scan; a
#              call past its own deadline says it may still finish; a call
#              that comes back "running" is recorded as running in the change
#              log and its late outcome is recorded when it lands; providers
#              claim a shared prefix in plugin-id order, whatever order Indigo
#              lists them in.
# Author:      CliveS & Claude Opus 5.5
# Date:        07-12-2026
# Version:     1.0

import json
import logging
import threading
import time
import types

import pytest

from mcp_server.external_tools import (
    ExternalToolManager,
    ManifestError,
    discover_manifests,
    parse_envelope,
    parse_manifest,
)
from mcp_server.external_tools.dispatch import invoke_provider_tool
from mcp_server.mcp_handler import MCPHandler
from mcp_server.security import scope_manager as sm

from test_external_tools import PID, _bundle, _handler, _text

_LOG = logging.getLogger("test-external-tool-outcomes")


class _GatedPlugin:
    """executeAction blocks until released, then returns its reply or raises."""

    def __init__(self, reply=None, raise_exc=None):
        self.release = threading.Event()
        self.reply, self.raise_exc = reply, raise_exc

    def isRunning(self):
        return True

    def executeAction(self, action_id, deviceId=0, props=None, waitUntilDone=True):
        self.release.wait(5)
        if self.raise_exc:
            raise self.raise_exc
        return self.reply


def _wait_for(pred, seconds=3.0):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if pred():
            return True
        time.sleep(0.02)
    return pred()


# ── 102: one bad manifest cannot stop the scan ──────────────────────────────

@pytest.mark.parametrize("text", ["[" * 100000, "1" * 5000], ids=["deep-nesting", "long-integer"])
def test_parse_manifest_turns_every_json_failure_into_a_manifest_error(text):
    with pytest.raises(ManifestError):
        parse_manifest(text, PID, path="/x/mcp-manifest.json")


@pytest.mark.parametrize("text", ["[" * 100000, "1" * 5000], ids=["deep-nesting", "long-integer"])
def test_parse_envelope_answers_a_pathological_reply(text):
    out = parse_envelope(text, PID, "Widgets: t", _LOG)
    assert out["success"] is False and "provider protocol" in out["error"]


def test_a_pathological_manifest_is_skipped_and_the_others_still_load(tmp_path, caplog):
    bad = _bundle(tmp_path, "com.example.broken", "[" * 100000, name="broken.indigoPlugin")
    good = _bundle(tmp_path, PID, _text())
    with caplog.at_level(logging.WARNING):
        found = discover_manifests(plugin_list=[bad, good], self_plugin_id="x", logger=_LOG)
    assert [m.plugin_id for m in found] == [PID]
    assert any("broken" in r.getMessage() for r in caplog.records)


def test_an_oversized_manifest_is_refused_before_it_is_read(tmp_path, caplog):
    big = _text(provider={"plugin_id": PID, "display_name": "Widgets", "pad": "x" * 300_000})
    with caplog.at_level(logging.WARNING):
        found = discover_manifests(plugin_list=[_bundle(tmp_path, PID, big)],
                                   self_plugin_id="x", logger=_LOG)
    assert found == []
    assert any("256 KB" in r.getMessage() for r in caplog.records)


def test_an_unexpected_error_reading_one_manifest_does_not_stop_the_scan(tmp_path, monkeypatch, caplog):
    from mcp_server.external_tools import discovery
    good = _bundle(tmp_path, PID, _text())
    odd = _bundle(tmp_path, "com.example.odd", _text(provider={"plugin_id": "com.example.odd"}),
                  name="odd.indigoPlugin")
    real = discovery.parse_manifest

    def flaky(text, expected_plugin_id=None, path=None):
        if expected_plugin_id == "com.example.odd":
            raise KeyError("surprise")
        return real(text, expected_plugin_id=expected_plugin_id, path=path)

    monkeypatch.setattr(discovery, "parse_manifest", flaky)
    with caplog.at_level(logging.WARNING):
        found = discover_manifests(plugin_list=[odd, good], self_plugin_id="x", logger=_LOG)
    assert [m.plugin_id for m in found] == [PID]
    assert any("KeyError" in r.getMessage() for r in caplog.records)


# ── 173: prefix ownership does not depend on Indigo's list order ────────────

def test_prefix_ownership_follows_plugin_id_order_not_list_order(tmp_path):
    a = _bundle(tmp_path, "com.aaa.widgets", _text(provider={"plugin_id": "com.aaa.widgets"}),
                name="a.indigoPlugin")
    z = _bundle(tmp_path, "com.zzz.widgets", _text(provider={"plugin_id": "com.zzz.widgets"}),
                name="z.indigoPlugin")
    owners = []
    for order in ([a, z], [z, a]):
        mgr = ExternalToolManager(logger=_LOG, self_plugin_id="x")
        entries = mgr.rescan(set(), plugin_list=order)
        owners.append({e["external_provider"] for e in entries.values()})
    assert owners == [{"com.aaa.widgets"}, {"com.aaa.widgets"}]


# ── 103: a call past its own deadline may still finish ──────────────────────

def test_a_call_past_its_own_deadline_says_it_may_still_finish(caplog):
    plugin = _GatedPlugin(reply=json.dumps({"status": "ok"}))
    try:
        out = invoke_provider_tool(PID, "a", "slow", "Widgets", {}, 0.2, logger=_LOG,
                                   get_plugin=lambda pid: plugin, max_wait_seconds=5)
    finally:
        plugin.release.set()
    assert out["success"] is False and out["timeout"] is True          # unchanged fields
    assert out["status"] == "running" and out["call_id"].startswith("ext-")
    assert "may still finish" in out["error"] and "before trying again" in out["error"]
    assert any("timed out" in m and out["call_id"] in m for m in caplog.messages)


# ── 112: the change log sees "running", then the real outcome ───────────────

class _FakeChangeLog:
    def __init__(self):
        self.records, self.finished = [], []

    def record(self, **kw):
        self.records.append(kw)

    def record_job_finished(self, **kw):
        self.finished.append(kw)


@pytest.mark.parametrize("late_ok", [True, False])
def test_a_running_provider_write_is_logged_running_then_its_late_outcome(tmp_path, monkeypatch, late_ok):
    from mcp_server.external_tools import dispatch
    monkeypatch.setattr(dispatch, "MAX_WAIT_SECONDS", 0.2)
    reply = (json.dumps({"status": "ok", "result": 1}) if late_ok
             else json.dumps({"status": "error", "error": {"message": "camera refused"}}))
    plugin = _GatedPlugin(reply=reply)
    owner = types.SimpleNamespace(external_tools_allow_writes=True,
                                  subscribe_to_provider_broadcasts=lambda ids: None)
    h = _handler(tmp_path, plugin_obj=owner, get_plugin=lambda pid: plugin)
    h.external_tools.late_outcome_listener = h._on_external_call_finished
    h.change_log = _FakeChangeLog()
    try:
        h.refresh_external_tools(plugin_list=[_bundle(tmp_path, PID, _text())])
        resp = h._handle_tools_call(1, {"name": "widgets_set_mode", "arguments": {"mode": "auto"}},
                                    headers={"authorization": "Bearer t"})
        body = json.loads(resp["result"]["content"][0]["text"])
        assert body["status"] == "running" and body["call_id"]
        assert [r["outcome"] for r in h.change_log.records] == ["running"]
        assert h.change_log.records[0]["job_id"] == body["call_id"]
        plugin.release.set()
        assert _wait_for(lambda: h.change_log.finished)
        done = h.change_log.finished[0]
        assert done["tool"] == "widgets_set_mode" and done["job_id"] == body["call_id"]
        assert done["ok"] is late_ok
        assert (done["error"] is None) if late_ok else ("camera refused" in done["error"])
    finally:
        plugin.release.set()
        sm.unregister_dynamic_scopes(["widgets_get_status", "widgets_set_mode"])


def test_change_outcome_reads_a_timed_out_provider_call_as_running():
    text = json.dumps({"success": False, "status": "running", "timeout": True,
                       "call_id": "ext-abc", "error": "did not reply"})
    assert MCPHandler._change_outcome(text, False, None) == ("running", "ext-abc", None)
    plain = json.dumps({"success": False, "error": "boom"})
    assert MCPHandler._change_outcome(plain, False, None) == ("failed", None, "boom")


def test_the_real_handler_wires_the_late_outcome_listener():
    import inspect
    src = inspect.getsource(MCPHandler._start)
    assert "late_outcome_listener=self._on_external_call_finished" in src
