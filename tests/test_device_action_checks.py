#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_device_action_checks.py
# Description: execute_device_action, through the real dispatcher: a device
#              the action's deviceFilter does not fit is refused before
#              anything is sent; one the filter cannot judge goes with a
#              warning; a call that could not be checked against Actions.xml
#              comes back marked unverified; an unowned device without
#              plugin_id is pointed at plugin_id.
# Author:      CliveS & Claude Opus 5.5
# Date:        07-12-2026
# Version:     1.0

import logging
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from conftest import dispatch_tool
from mcp_server.tools.plugin_control import plugin_control_handler as pch
from mcp_server.tools.plugin_control.plugin_control_handler import PluginControlHandler

PID = "com.example.timers"
XML = """<?xml version="1.0"?>
<Actions>
    <Action id="setTimer" deviceFilter="self.timer"><Name>Set</Name>
        <CallbackMethod>setTimer</CallbackMethod></Action>
    <Action id="anyRelay" deviceFilter="indigo.relay"><Name>Relay</Name>
        <CallbackMethod>anyRelay</CallbackMethod></Action>
</Actions>
"""


@pytest.fixture
def rig(tmp_path, monkeypatch):
    bundle = tmp_path / "Timers.indigoPlugin"
    (bundle / "Contents" / "Server Plugin").mkdir(parents=True)
    xml = bundle / "Contents" / "Server Plugin" / "Actions.xml"
    xml.write_text(XML, encoding="utf-8")
    calls = []
    plugin = SimpleNamespace(pluginFolderPath=str(bundle), isRunning=lambda: True,
                             isEnabled=lambda: True,
                             executeAction=lambda aid, **kw: calls.append((aid, kw)))
    devices = {
        482916031: SimpleNamespace(id=482916031, name="Fan Timer", pluginId=PID,
                                   deviceTypeId="timer"),
        482916032: SimpleNamespace(id=482916032, name="Hall Pester", pluginId=PID,
                                   deviceTypeId="pester"),
        482916033: SimpleNamespace(id=482916033, name="Porch Lamp", pluginId="",
                                   deviceTypeId=""),
    }
    fake = MagicMock()
    fake.devices.__contains__ = lambda self, k: k in devices
    fake.devices.__getitem__ = lambda self, k: devices[k]
    fake.devices.__iter__ = lambda self: iter(devices.values())
    fake.server.getPlugin.side_effect = lambda pid: plugin
    monkeypatch.setattr(pch, "indigo", fake)
    handler = PluginControlHandler(
        data_provider=MagicMock(), logger=logging.getLogger("t"),
        provider_tools=lambda pid, aid: ["timers_start"] if (pid, aid) == (PID, "run_tool") else [])

    def call(**args):
        return dispatch_tool(tmp_path, "execute_device_action", args,
                             plugin_control_handler=handler)
    return SimpleNamespace(call=call, calls=calls, xml=xml)


def test_a_device_the_filter_does_not_fit_is_refused_before_sending(rig):
    out = rig.call(action_type_id="setTimer", device_id=482916032)
    assert out["success"] is False and "self.timer" in out["error"]
    assert rig.calls == []


def test_a_device_that_fits_is_sent(rig):
    out = rig.call(action_type_id="setTimer", device_id=482916031)
    assert out["success"] is True and len(rig.calls) == 1
    assert "unverified" not in out


def test_a_filter_that_cannot_be_judged_is_sent_with_a_warning(rig):
    out = rig.call(action_type_id="anyRelay", device_id=482916033, plugin_id=PID)
    assert out["success"] is True and len(rig.calls) == 1
    assert any("indigo.relay" in w for w in out["warnings"])


def test_an_unchecked_call_is_marked_unverified(rig):
    rig.xml.write_text("<Actions><Action id=", encoding="utf-8")
    out = rig.call(action_type_id="setTimer", plugin_id=PID)
    assert out["unverified"] is True and "unchecked" in out["note"]
    assert out["validated_against_actions_xml"] is False


def test_an_unowned_device_without_plugin_id_is_pointed_at_plugin_id(rig):
    out = rig.call(action_type_id="anyRelay", device_id=482916033)
    assert out["success"] is False and "plugin_id" in out["error"]
    assert rig.calls == []


@pytest.mark.parametrize("args", [{"plugin_id": PID}, {"device_id": 482916031}])
def test_the_action_behind_a_plugins_own_tools_is_refused(rig, args):
    """Run directly it would pass by the admin key and the confirm step they ask for."""
    out = rig.call(action_type_id=" run_tool ", **args)
    assert out["success"] is False and out["tools"] == ["timers_start"]
    assert rig.calls == []


@pytest.mark.parametrize("manifest, action, refused", [
    ("{not json", "MCP_tool_invoke ", True),            # a manifest no scan would accept
    ('{"invoke_action_id": "setTimer", "tools": 5}', "setTimer", True),
    ('{"tools": [5, {"action_id": "setTimer"}]}', "setTimer", True),
    ('{"tools": []}', "setTimer", False),
])
def test_a_manifest_no_scan_accepted_still_names_the_action(rig, manifest, action, refused):
    folder = rig.xml.parent.parent / "Resources"
    folder.mkdir()
    (folder / "mcp-manifest.json").write_text(manifest, encoding="utf-8")
    out = rig.call(action_type_id=action, device_id=482916031)
    assert out["success"] is not refused and bool(rig.calls) is not refused


def test_a_real_handler_knows_which_actions_carry_tools(tmp_path):
    from mcp_server.mcp_handler import MCPHandler
    h = MCPHandler(data_provider=MagicMock(), scopes_file=str(tmp_path / "scopes.json"))
    try:
        assert h.plugin_control_handler.provider_tools == h._tools_behind_action
    finally:
        h.stop()
