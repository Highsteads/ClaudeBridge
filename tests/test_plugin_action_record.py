#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_plugin_action_record.py
# Description: A plugin action that outlives its deadline is recorded as still
#              running, and its later end is recorded too. The plugin of an
#              action may be given by its exact name.
# Author:      CliveS & Claude Opus 5.6
# Date:        22-12-2026
# Version:     1.0

import logging
import threading
import time
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from conftest import dispatch_tool
from mcp_server.mcp_handler import MCPHandler
from mcp_server.tools.plugin_control import plugin_control_handler as pch

PID = "com.acme.valves"


class _ChangeLog:
    def __init__(self):
        self.records, self.finished = [], []

    def record(self, **kw):
        self.records.append(kw)

    def record_job_finished(self, **kw):
        self.finished.append(kw)


def _wait_for(pred, seconds=3.0):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if pred():
            return True
        time.sleep(0.02)
    return False


@pytest.fixture
def rig(tmp_path, monkeypatch):
    r = SimpleNamespace(action=lambda: None, calls=[], logged=[], log=_ChangeLog(),
                        plugins=[{"id": PID, "name": "Valves", "version": "1.0", "enabled": True,
                                  "path": str(tmp_path / "Valves.indigoPlugin")}])

    def get_plugin(pid):
        # Claude Bridge's own id is answered in any case, as a server may.
        known = pid == PID or pid.lower() == "com.clives.indigoplugin.claudebridge"

        def execute(action_type_id, **kwargs):
            r.calls.append((pid, action_type_id, kwargs))
            return r.action()
        return SimpleNamespace(pluginFolderPath=str(tmp_path) if known else "",
                               isRunning=lambda: known, isEnabled=lambda: known,
                               executeAction=execute)
    monkeypatch.setattr(pch.indigo.server, "getPlugin", get_plugin, raising=False)
    monkeypatch.setattr(pch.indigo.server, "log", lambda msg, *a, **k: r.logged.append(msg),
                        raising=False)
    handler = pch.PluginControlHandler(None, logger=logging.getLogger("t-record"))
    # The real listener, on a handler that has only what it touches.
    owner = SimpleNamespace(change_log=r.log, tool_cache=SimpleNamespace(clear=lambda: None))
    handler.late_outcome_listener = \
        lambda **kw: MCPHandler._on_external_call_finished(owner, **kw)
    handler._scan_plugins = lambda include_disabled: r.plugins
    handler.ACTION_DEADLINE_SECONDS, handler.STUCK_GRACE_SECONDS = 0.2, 0.1
    r.handler = handler
    r.call = lambda **args: dispatch_tool(tmp_path, "execute_device_action", args,
                                          plugin_control_handler=handler, change_log=r.log)
    return r


@pytest.mark.parametrize("ok", [True, False])
def test_an_action_past_its_deadline_is_running_then_ended(rig, ok, caplog):
    release = threading.Event()

    def slow():
        release.wait(5)
        if not ok:
            raise ValueError("the valve is stuck")
    rig.action = slow
    try:
        out = rig.call(action_type_id="open", plugin_id=PID, props={"zone": 3})
        assert out["success"] is False and out["still_running"] is True
        assert out["status"] == "running" and out["call_id"].startswith("act-")
        assert [(c["outcome"], c["job_id"]) for c in rig.log.records] == \
            [("running", out["call_id"])]
        assert rig.log.finished == []
    finally:
        release.set()
    assert _wait_for(lambda: rig.log.finished)
    end = rig.log.finished[0]
    assert end["job_id"] == out["call_id"] and end["tool"] == "execute_device_action"
    assert end["ok"] is ok and end["seconds"] >= 0.2
    assert (end["error"] is None) if ok else ("valve is stuck" in end["error"])
    for words in ("after its reply", "still running after"):
        assert any(words in line and out["call_id"] in line
                   for line in rig.logged + caplog.messages), words


def test_an_action_in_time_has_one_record_and_no_late_end(rig):
    out = rig.call(action_type_id="open", plugin_id=PID)
    assert out["success"] is True and "call_id" not in out
    assert [c["outcome"] for c in rig.log.records] == ["ok"]
    time.sleep(0.1)
    assert rig.log.finished == []


def test_a_real_handler_records_a_late_end_and_restarts_in_one_way(tmp_path):
    """As built, not as faked: a late end of either kind reaches the change log
    and drops the cached reads, and plugin_refresh_deps restarts a plugin the
    way restart_plugin does."""
    h = MCPHandler(data_provider=MagicMock(), scopes_file=str(tmp_path / "scopes.json"))
    real = h.change_log, h.tool_cache
    try:
        h.change_log, cleared = _ChangeLog(), []
        h.tool_cache = SimpleNamespace(clear=lambda: cleared.append(1))
        for owner in (h.plugin_control_handler, h.external_tools):
            owner.late_outcome_listener(tool="t", call_id="act-1", ok=True, error=None,
                                        seconds=2.0)
        assert [f["job_id"] for f in h.change_log.finished] == ["act-1", "act-1"]
        assert len(cleared) == 2
        assert h.plugin_dev_tools_handler.restarter == h.plugin_control_handler.restart_plugin
    finally:
        h.change_log, h.tool_cache = real
        h.stop()


@pytest.mark.parametrize("said", ["Valves", "valves", "VALVES.indigoPlugin", PID.upper()])
def test_the_plugin_of_an_action_may_be_given_by_name(rig, said):
    out = rig.call(action_type_id="open", plugin_id=said)
    assert out["success"] is True and rig.calls[0][0] == PID


def test_part_of_a_name_is_not_enough_to_drive_hardware(rig):
    out = rig.call(action_type_id="open", plugin_id="Valv")
    assert out["success"] is False and rig.calls == []


def test_a_name_two_plugins_share_is_refused(rig):
    rig.plugins.append({"id": "com.acme.other", "name": "Valves", "version": "1", "path": "",
                        "enabled": True})
    out = rig.call(action_type_id="open", plugin_id="Valves")
    assert out["success"] is False and "com.acme.other" in out["error"] and rig.calls == []


def test_claude_bridge_by_name_is_refused_as_it_is_by_id(rig):
    own = "com.clives.indigoplugin.claudebridge"
    rig.plugins.append({"id": own, "name": "Claude Bridge", "version": "1", "path": "",
                        "enabled": True})
    by_id = rig.call(action_type_id="open", plugin_id=own)
    by_name = rig.call(action_type_id="open", plugin_id="Claude Bridge")
    assert rig.call(action_type_id="open", plugin_id=own.upper())["error"] == by_id["error"]
    assert by_id["success"] is False and by_name["error"] == by_id["error"] and rig.calls == []
