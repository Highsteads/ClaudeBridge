#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_which_device.py
# Description: Which device a control tool acts on: a name made of digits, only
#              the kind of device the tool can drive, and a refusal that counts
#              the devices that have every word and not those that are alike. The
#              confirm step and the tool must find the same one.
# Author:      CliveS & Claude Opus 5.6
# Date:        22-12-2026
# Version:     1.0

import logging
import sys
from types import SimpleNamespace

import pytest

from conftest import call_tool, dispatch_tool
from list_house import (LOG, Collection, DimmerDevice, House, RelayDevice, SensorDevice,
                        SpeedControlDevice, SprinklerDevice, ThermostatDevice, Thing)
from mcp_server.security import confirm_gate
from mcp_server.tools.action_control.action_control_handler import ActionControlHandler
from mcp_server.tools.device_control.device_control_handler import DeviceControlHandler
from mcp_server.tools.variable_control.variable_control_handler import VariableControlHandler
from mcp_server.toolsets.devices import resolve_device


class Lock(RelayDevice):
    """A relay whose settings say it is a lock."""


Lock.__name__ = "RelayDevice"


@pytest.fixture
def house(monkeypatch, tmp_path):
    def build(*devices):
        h = House(monkeypatch, tmp_path, devices=devices)
        monkeypatch.setattr(confirm_gate, "indigo", sys.modules["indigo"], raising=False)
        ctx = SimpleNamespace(**h.handlers())
        h.find = lambda asked, tool=None: resolve_device(ctx, asked, tool)
        h.gate = lambda asked, tool: confirm_gate.resolve_target(
            ctx, tool, {"device": asked, "action": "off"})
        return h
    return build


# ── A name made of digits ───────────────────────────────────────────────────

@pytest.mark.parametrize("asked", ["42", 42, " 42 "])
def test_a_device_called_a_number_is_reached_when_no_id_is_that_number(house, asked):
    found, match, refusal = house(RelayDevice(100, "42")).find(asked)
    assert (found, refusal) == (100, None) and match["matched_device"] == "42"


def test_an_id_comes_before_a_name(house):
    found, match, _ = house(RelayDevice(42, "Pump"), RelayDevice(100, "42")).find("42")
    assert found == 42 and match == {}


def test_two_devices_called_the_number_are_refused_with_their_ids(house):
    found, _, refusal = house(RelayDevice(100, "42"), RelayDevice(101, "42")).find("42")
    assert found is None and "100" in refusal["error"] and "101" in refusal["error"]


def test_a_number_that_is_nothing_goes_on_as_the_id_it_looks_like(house):
    assert house(RelayDevice(100, "Pump")).find("42") == (42, {}, None)


def test_names_that_cannot_be_read_stop_the_call(house, monkeypatch):
    h = house(RelayDevice(100, "42"))
    monkeypatch.setattr(Collection, "__iter__", lambda self: 1 / 0)
    found, _, refusal = h.find("42")
    assert found is None and "could not be read" in refusal["error"]


# ── The kind of device ──────────────────────────────────────────────────────

def _rooms():
    return [ThermostatDevice(1, "Kitchen Valve Upper"), DimmerDevice(2, "Kitchen Valve Lamp"),
            SpeedControlDevice(3, "Kitchen Valve Fan"), SensorDevice(4, "Kitchen Valve Battery"),
            SprinklerDevice(5, "Kitchen Valve Beds")]


@pytest.mark.parametrize("tool, meant", [("thermostat_control", 1), ("speed_control", 3),
                                        ("sprinkler_control", 5)])
def test_a_tool_that_drives_one_kind_looks_among_those(house, tool, meant):
    h = house(*_rooms())
    assert h.find("kitchen valve", tool)[0] == meant
    assert h.find("kitchen valve")[0] is None                      # any kind: which one?


@pytest.mark.parametrize("tool, args, meant", [
    ("thermostat_control", {"heat_setpoint": 20}, 1), ("speed_control", {"index": 1}, 3),
    ("sprinkler_control", {"action": "stop"}, 5), ("lock_control", {"action": "lock"}, 6)])
def test_each_control_tool_names_itself_when_it_looks(house, monkeypatch, tool, args, meant):
    """Called without the confirm step, which looks the name up for it: a tool
    that did not say which it is would be told that several devices fit."""
    from mcp_server.toolsets import devices as mod
    monkeypatch.setattr(mod, "lock_state", lambda dev: "locked" if dev.id == 6 else False)
    sent = []

    class Recorder:
        def __getattr__(self, _name):
            return lambda device_id, *_a, **_k: sent.append(device_id) or {"success": True}
    h = house(*_rooms(), Lock(6, "Kitchen Valve Bolt"))
    ctx = SimpleNamespace(**{**h.handlers(), "extended_tools_handler": Recorder(),
                             "device_control_handler": Recorder()})
    reply = call_tool(ctx, tool, device="kitchen valve", **args)
    assert set(sent) == {meant}, reply


@pytest.mark.parametrize("tool, meant", [("thermostat_control", 1), ("speed_control", 3),
                                        ("sprinkler_control", 5)])
def test_the_confirm_step_finds_the_same_one(house, tool, meant):
    target = house(*_rooms()).gate("kitchen valve", tool)
    assert target.refusal is None and target.args["device"] == meant


def test_a_name_that_is_exactly_another_kinds_is_not_passed_over(house):
    h = house(DimmerDevice(1, "Kitchen Valve"), ThermostatDevice(2, "Kitchen Valve Upper"))
    found, _, _ = h.find("kitchen valve", "thermostat_control")
    assert found != 2


def test_with_none_of_the_kind_the_others_are_named(house):
    _, _, refusal = house(DimmerDevice(1, "Kitchen Valve A"), DimmerDevice(
        2, "Kitchen Valve B")).find("kitchen valve", "thermostat_control")
    assert "Kitchen Valve A" in refusal["error"] and "Kitchen Valve B" in refusal["error"]


def test_a_relay_that_is_plainly_no_lock_is_no_rival_and_an_unknown_kind_is(house, monkeypatch):
    from mcp_server.toolsets import devices as mod
    monkeypatch.setattr(mod, "lock_state", lambda dev: {1: "locked", 2: False}.get(dev.id))
    h = house(Lock(1, "Back Door Bolt"), RelayDevice(2, "Back Door Lamp"))
    assert h.find("back door", "lock_control")[0] == 1
    h = house(Lock(1, "Back Door Bolt"), RelayDevice(3, "Back Door Thing"))
    assert h.find("back door", "lock_control")[0] is None


# ── What a refusal counts ───────────────────────────────────────────────────

def test_only_devices_with_every_word_are_counted(house):
    h = house(*(RelayDevice(i, n) for i, n in enumerate(
        ("Hall Lamp Left", "Hall Lamp Right", "Hall Lampshade", "Hall Clamp"), 1)))
    error = h.find("hall lamp")[2]["error"]
    assert "fits 2 devices" in error and "Nothing was switched" in error
    assert "Hall Lamp Left" in error and "Lampshade" not in error


def test_when_none_has_every_word_none_is_said_to_match(house):
    error = house(RelayDevice(1, "Hall Lampshade"), RelayDevice(2, "Hall Lampstand")).find(
        "hall lamp")[2]["error"]
    assert "No device is called 'hall lamp'" in error and "fits" not in error


# ── The log line's name ─────────────────────────────────────────────────────

def test_a_name_that_cannot_be_read_does_not_stop_the_command():
    sent = []

    class Provider:
        def get_device(self, _device_id):
            raise RuntimeError("could not be read")

        def turn_off_device(self, device_id, **more):
            sent.append(device_id)
            return {"success": True, "changed": True}
    assert DeviceControlHandler(Provider(), LOG).turn_off(7)["success"] is True and sent == [7]


class Unread(Thing):
    """A variable or action group that is there, and whose record cannot be read."""

    def keys(self):
        raise RuntimeError("the server did not answer")


def _errors(caplog):
    return [r.getMessage() for r in caplog.records if r.levelno >= logging.ERROR]


def test_nor_does_it_stop_a_variable_update(monkeypatch, tmp_path, caplog):
    h = House(monkeypatch, tmp_path, variables=[Unread(20, "Mode", value="x", readOnly=False)])
    sent = []

    def update(variable_id, value):
        sent.append((variable_id, value))
        h.variables.items[variable_id].value = value
    monkeypatch.setattr(sys.modules["indigo"], "variable", SimpleNamespace(updateValue=update),
                        raising=False)
    reply = dispatch_tool(tmp_path, "variable_update", {"variable_id": 20, "value": "y"},
                          **h.handlers(),
                          variable_control_handler=VariableControlHandler(h.provider, LOG))
    assert sent == [(20, "y")] and "error" not in reply and _errors(caplog) == []


def test_nor_an_action_group(monkeypatch, tmp_path, caplog):
    h = House(monkeypatch, tmp_path, groups=[Unread(30, "Goodnight")])
    run = []
    monkeypatch.setattr(sys.modules["indigo"], "actionGroup", SimpleNamespace(execute=run.append),
                        raising=False)
    assert ActionControlHandler(h.provider, LOG).execute(30)["success"] is True and run == [30]
    assert _errors(caplog) == []
