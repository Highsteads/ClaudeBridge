#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_list_plugin_actions.py
# Description: list_plugin_actions - what a plugin's Actions.xml offers, with
#              field details, hidden actions and the device-type fit, through
#              the real tool wrapper.
# Author:      CliveS & Claude Opus 5.5
# Date:        01-12-2026
# Version:     1.0

import logging
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from conftest import call_tool
from mcp_server.common import plugin_actions
from mcp_server.tools.plugin_control import plugin_control_handler as pch
from mcp_server.tools.plugin_control.plugin_control_handler import PluginControlHandler

ACTIONS_XML = """<?xml version="1.0"?>
<Actions>
    <Action id="setTimer" deviceFilter="self.timer" uiPath="DeviceActions">
        <Name>Set Timer</Name>
        <CallbackMethod>setTimer</CallbackMethod>
        <ConfigUI>
            <Field id="lbl" type="label"><Label>Layout only.</Label></Field>
            <Field id="amount" type="textfield" defaultValue="60">
                <Label>Amount:</Label>
            </Field>
            <Field id="amountType" type="menu" defaultValue="seconds">
                <Label>Units:</Label>
                <List>
                    <Option value="seconds">Seconds</Option>
                    <Option value="minutes">Minutes</Option>
                </List>
            </Field>
            <Field id="target" type="menu">
                <List class="indigo.devices" filter="indigo.relay"/>
            </Field>
            <Field id="computed" type="textfield" hidden="true"/>
            <Field id="pin" type="textfield" secure="true"/>
        </ConfigUI>
    </Action>
    <Action id="pulse" deviceFilter="self.relay">
        <Name>Pulse</Name>
        <CallbackMethod>pulse</CallbackMethod>
    </Action>
    <Action id="anyOfMine" deviceFilter="self">
        <Name>Any device of mine</Name>
        <CallbackMethod>anyOfMine</CallbackMethod>
    </Action>
    <Action id="classFilter" deviceFilter="indigo.relay">
        <Name>Any relay</Name>
        <CallbackMethod>classFilter</CallbackMethod>
    </Action>
    <Action id="sep1" uiPath="DeviceActions"/>
    <Action id="backgroundJob" uiPath="hidden">
        <Name>Background Job</Name>
        <CallbackMethod>backgroundJob</CallbackMethod>
    </Action>
</Actions>
"""

PID = "com.example.timers"


@pytest.fixture
def setup(tmp_path, monkeypatch):
    bundle = tmp_path / "Timers.indigoPlugin"
    sp = bundle / "Contents" / "Server Plugin"
    sp.mkdir(parents=True)
    (sp / "Actions.xml").write_text(ACTIONS_XML, encoding="utf-8")
    plugins = [
        {"id": PID, "name": "Timers and Pesters", "version": "2025.1.0",
         "path": str(bundle), "enabled": True},
        {"id": "com.example.timesheet", "name": "Timesheet", "version": "1.0",
         "path": str(tmp_path / "missing.indigoPlugin"), "enabled": True},
    ]
    timer = SimpleNamespace(id=11, name="Fan Timer", pluginId=PID, deviceTypeId="timer")
    lamp = SimpleNamespace(id=12, name="Lamp", pluginId="", deviceTypeId="")
    devices = {11: timer, 12: lamp}

    fake = MagicMock()
    fake.devices = MagicMock()
    fake.devices.__contains__ = lambda self, k: k in devices
    fake.devices.__getitem__ = lambda self, k: devices[k]
    fake.devices.__iter__ = lambda self: iter(devices.values())
    running = {"value": True}
    fake.server.getPlugin.side_effect = lambda pid: SimpleNamespace(
        isRunning=lambda: running["value"], isEnabled=lambda: True)
    monkeypatch.setattr(pch, "indigo", fake)

    handler = PluginControlHandler(data_provider=MagicMock(),
                                   logger=logging.getLogger("t"))
    monkeypatch.setattr(handler, "_get_cached_plugins", lambda include_disabled: plugins)
    ctx = SimpleNamespace(logger=logging.getLogger("t"), plugin_control_handler=handler)
    return SimpleNamespace(ctx=ctx, running=running)


def _by_id(reply):
    return {a["action_type_id"]: a for a in reply["actions"]}


def test_lists_every_action_with_its_device_need(setup):
    r = call_tool(setup.ctx, "list_plugin_actions", plugin_id=PID)
    assert r["success"] and r["running"] is True
    acts = _by_id(r)
    assert set(acts) == {"setTimer", "pulse", "anyOfMine", "classFilter", "backgroundJob"}
    assert acts["setTimer"]["needs_device"] is True
    assert acts["setTimer"]["device_filter"] == "self.timer"
    assert acts["backgroundJob"]["needs_device"] is False


def test_menu_separator_is_not_an_action(setup):
    """Found live: Timers and Pesters' sep1 was listed as a callable action."""
    acts = _by_id(call_tool(setup.ctx, "list_plugin_actions", plugin_id=PID))
    assert "sep1" not in acts


def test_field_details_carry_what_a_caller_sends(setup):
    props = {p["id"]: p for p in _by_id(
        call_tool(setup.ctx, "list_plugin_actions", plugin_id=PID))["setTimer"]["props"]}
    assert "lbl" not in props                     # layout, not input
    assert props["amount"] == {"id": "amount", "type": "textfield",
                               "label": "Amount:", "default": "60"}
    assert props["amountType"]["options"] == [{"value": "seconds", "text": "Seconds"},
                                              {"value": "minutes", "text": "Minutes"}]
    assert props["target"]["options_from"] == {"class": "indigo.devices",
                                               "filter": "indigo.relay"}
    assert props["computed"]["hidden"] is True
    assert props["pin"]["secure"] is True


def test_hidden_action_and_missing_dialog_are_flagged(setup):
    acts = _by_id(call_tool(setup.ctx, "list_plugin_actions", plugin_id=PID))
    assert acts["backgroundJob"]["hidden"] is True
    assert acts["backgroundJob"]["props"] == []
    assert "props_note" in acts["backgroundJob"]   # empty is not "takes nothing"
    assert acts["setTimer"]["menu"] == "DeviceActions"
    # A visible action with no dialog simply takes nothing: no note.
    assert acts["pulse"]["props"] == [] and "props_note" not in acts["pulse"]


def test_name_resolves_and_ambiguous_name_is_refused(setup):
    assert call_tool(setup.ctx, "list_plugin_actions",
                     plugin_id="timers and pesters")["plugin_id"] == PID
    r = call_tool(setup.ctx, "list_plugin_actions", plugin_id="Time")
    assert r["success"] is False and "several" in r["error"]
    r = call_tool(setup.ctx, "list_plugin_actions", plugin_id="nope")
    assert r["success"] is False


def test_device_narrows_to_actions_that_fit_it(setup):
    r = call_tool(setup.ctx, "list_plugin_actions", device_id="Fan Timer")
    assert r["plugin_id"] == PID and r["device"]["type"] == "timer"
    acts = _by_id(r)
    # pulse is for relays; backgroundJob is plugin-level
    assert set(acts) == {"setTimer", "anyOfMine", "classFilter"}
    assert acts["setTimer"]["fits_device"] is True
    assert acts["anyOfMine"]["fits_device"] is True
    assert acts["classFilter"]["fits_device"] is None   # cannot judge a class filter


def test_one_action_and_unknown_action(setup):
    r = call_tool(setup.ctx, "list_plugin_actions", plugin_id=PID, action_type_id="pulse")
    assert [a["action_type_id"] for a in r["actions"]] == ["pulse"]
    r = call_tool(setup.ctx, "list_plugin_actions", plugin_id=PID, action_type_id="puls")
    assert r["success"] is False and "pulse" in r["available_actions"]


def test_asked_for_action_that_does_not_fit_the_device_says_so(setup):
    r = call_tool(setup.ctx, "list_plugin_actions", device_id=11, action_type_id="pulse")
    assert r["actions"][0]["fits_device"] is False
    assert any("not this one" in n for n in r["notes"])


def test_a_device_with_no_plugin_needs_plugin_id(setup):
    r = call_tool(setup.ctx, "list_plugin_actions", device_id=12)
    assert r["success"] is False and "plugin_id" in r["error"]


def test_another_plugins_actions_are_listed_for_a_device(setup):
    # Actions are often declared for Indigo's own devices or another plugin's
    # (Action Collection's startDim for a Z-Wave dimmer); execute_device_action
    # takes them, so discovery must list them, judged by their deviceFilter.
    r = call_tool(setup.ctx, "list_plugin_actions", device_id=12, plugin_id=PID)
    assert r["success"] is True and r["plugin_id"] == PID
    acts = _by_id(r)
    assert set(acts) == {"classFilter"}            # the self.* ones do not fit
    assert acts["classFilter"]["fits_device"] is None


def test_device_of_one_plugin_with_another_plugin_id_is_judged_not_refused(setup):
    r = call_tool(setup.ctx, "list_plugin_actions", device_id=11, plugin_id=PID)
    assert r["success"] is True


def test_stopped_plugin_is_still_listed_with_a_warning(setup):
    setup.running["value"] = False
    r = call_tool(setup.ctx, "list_plugin_actions", plugin_id=PID)
    assert r["success"] and r["running"] is False
    assert any("not running" in n for n in r["notes"])


def test_no_actions_xml_is_an_empty_list_not_an_error(setup):
    r = call_tool(setup.ctx, "list_plugin_actions", plugin_id="com.example.timesheet")
    assert r["success"] and r["count"] == 0 and r["actions"] == []


def test_neither_argument_is_refused(setup):
    assert call_tool(setup.ctx, "list_plugin_actions")["success"] is False


@pytest.mark.parametrize("flt,ptype,expected", [
    ("self", "anything", True),
    ("self.timer", "timer", True),
    ("self.timer, self.relay", "relay", True),
    ("self.relay", "timer", False),
    ("indigo.relay", "timer", None),
    ("self.relay, com.other.plugin", "timer", False),   # another plugin's: does not fit
    ("indigo.relay, self.timer", "timer", True),         # a later part still counts
    ("indigo.relay, self.relay", "timer", None),
    (f"{PID}.timer", "timer", True),
    ("props.SupportsOnState", "timer", None),
    ("", "timer", None),
])
def test_device_filter_matching(flt, ptype, expected):
    assert plugin_actions.device_filter_matches(flt, PID, PID, ptype) is expected


def test_button_fields_are_not_props():
    xml = """<Actions><Action id="go" deviceFilter="self"><Name>Go</Name>
        <CallbackMethod>go</CallbackMethod><ConfigUI>
        <Field id="refresh" type="button"><Label>Refresh</Label></Field>
        <Field id="amount" type="textfield"/></ConfigUI></Action></Actions>"""
    assert plugin_actions.parse_actions_xml(xml)["go"]["fields"] == ["amount"]


def test_other_plugins_device_never_fits_self():
    assert plugin_actions.device_filter_matches("self", PID, "com.other", "x") is False


def test_plugin_level_action_asked_for_with_a_device_is_shown(setup):
    """Found live: asking for a plugin-level action with a device returned nothing."""
    r = call_tool(setup.ctx, "list_plugin_actions", device_id=11,
                  action_type_id="backgroundJob")
    assert [a["action_type_id"] for a in r["actions"]] == ["backgroundJob"]
    assert "fits_device" not in r["actions"][0]
    assert any("plugin-level" in n for n in r["notes"])
