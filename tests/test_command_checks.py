#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_command_checks.py
# Description: Every tool that sends something to a device is refused for a
#              disabled device and for a stopped plugin, before the confirm
#              step and again in the tool itself, with nothing sent. The table
#              is checked against the registry, so a new action without a row
#              here fails.
# Author:      CliveS & Claude Opus 5.6
# Date:        22-12-2026
# Version:     1.0

import logging
import sys
from types import SimpleNamespace

import pytest

from conftest import call_tool, dispatch_tool
from mcp_server import registry
from mcp_server.common import command_check
from mcp_server.security import confirm_gate

LOG = logging.getLogger("test-command-checks")
DEV_ID = 412233445
OWNER = "com.example.plugin"


# Named as Indigo names its classes, since that is what the code goes by.
class Device:
    def __init__(self, **attrs):
        self.id, self.name, self.enabled = DEV_ID, "Test Thing", True
        self.pluginId, self.subType, self.states = OWNER, "", {}
        self.supportsOnState = False
        for key, value in attrs.items():
            setattr(self, key, value)


class RelayDevice(Device):
    pass


class DimmerDevice(Device):
    pass


class SensorDevice(Device):
    pass


class SpeedControlDevice(Device):
    pass


class SprinklerDevice(Device):
    pass


class ThermostatDevice(Device):
    pass


CLASSES = (Device, RelayDevice, DimmerDevice, SensorDevice, SpeedControlDevice,
           SprinklerDevice, ThermostatDevice)


def _make(kind):
    return {
        "relay": lambda: RelayDevice(onState=False, supportsOnState=True, energyAccumTotal=4.2),
        "lock": lambda: RelayDevice(onState=False, supportsOnState=True, subType="Lock"),
        "dimmer": lambda: DimmerDevice(onState=False, supportsOnState=True, brightness=40,
                                       supportsRGB=True, redLevel=0.0, greenLevel=0.0,
                                       blueLevel=0.0, whiteLevel=0.0),
        "thermostat": lambda: ThermostatDevice(heatSetpoint=20.0, coolSetpoint=25.0,
                                               temperatures=[19.0], hvacMode=0, fanMode=0),
        "speed": lambda: SpeedControlDevice(onState=False, supportsOnState=True, speedLevel=0,
                                            speedIndex=1, speedIndexCount=4),
        "sprinkler": lambda: SprinklerDevice(onState=False, activeZone=1, zoneCount=4,
                                             pausedScheduleZone=None),
        "paused": lambda: SprinklerDevice(onState=False, activeZone=None, zoneCount=4,
                                          pausedScheduleZone=2),
    }[kind]()


class Commands:
    """One indigo command namespace. Every call is noted; nothing happens."""

    def __init__(self, name, sent):
        self._name, self._sent = name, sent

    def __getattr__(self, command):
        if command.startswith("_"):
            raise AttributeError(command)

        def _call(*args, **kwargs):
            self._sent.append((f"{self._name}.{command}", args, kwargs))
        return _call


class House:
    def __init__(self, monkeypatch):
        self.ind = sys.modules["indigo"]
        self.patch = monkeypatch
        self.sent = []
        self.plugin = SimpleNamespace(
            pluginFolderPath="/nowhere/Example.indigoPlugin", isEnabled=lambda: True,
            isRunning=lambda: True, executeAction=self._action)
        for cls in CLASSES:
            monkeypatch.setattr(self.ind, cls.__name__, cls, raising=False)
        for name in ("device", "dimmer", "relay", "speedcontrol", "sprinkler", "thermostat"):
            monkeypatch.setattr(self.ind, name, Commands(name, self.sent), raising=False)
        monkeypatch.setattr(self.ind, "server", SimpleNamespace(
            getPlugin=lambda pid: self.plugin, log=lambda *a, **k: None), raising=False)
        monkeypatch.setattr(self.ind, "kHvacMode", SimpleNamespace(
            Off=0, Heat=1, Cool=2, HeatCool=3, ProgramHeat=4, ProgramCool=5,
            ProgramHeatCool=6), raising=False)
        monkeypatch.setattr(self.ind, "kFanMode", SimpleNamespace(Auto=0, AlwaysOn=1),
                            raising=False)

    def _action(self, *args, **kwargs):
        self.sent.append(("executeAction", args, kwargs))

    def holds(self, dev):
        self.dev = dev
        self.patch.setattr(self.ind, "devices", {dev.id: dev}, raising=False)
        return dev


@pytest.fixture()
def house(monkeypatch):
    return House(monkeypatch)


def handlers():
    from mcp_server.adapters.indigo_data_provider import IndigoDataProvider
    from mcp_server.tools.device_control import DeviceControlHandler
    from mcp_server.tools.extended_tools.extended_tools_handler import ExtendedToolsHandler
    from mcp_server.tools.plugin_control.plugin_control_handler import PluginControlHandler
    provider = IndigoDataProvider(logger=LOG)
    provider.CONFIRM_TIMEOUT_S = provider.ONOFF_CONFIRM_TIMEOUT_S = 0.05
    ext = ExtendedToolsHandler(provider, logger=LOG)
    ext.RESET_WAIT_S = 0.05
    ext.PING_WAIT_S = 0.05
    return {"data_provider": provider, "extended_tools_handler": ext,
            "device_control_handler": DeviceControlHandler(provider, logger=LOG),
            "plugin_control_handler": PluginControlHandler(provider, logger=LOG)}


# ── The table: every action of every tool that acts on one device ────────────

ROWS = [
    ("device_control", "relay", {"action": "on"}),
    ("device_control", "relay", {"action": "off"}),
    ("device_control", "relay", {"action": "toggle"}),
    ("device_control", "dimmer", {"action": "brightness", "value": 60}),
    ("device_control", "dimmer", {"action": "brighten", "value": 10}),
    ("device_control", "dimmer", {"action": "dim", "value": 10}),
    ("device_control", "dimmer", {"action": "color", "color": "red", "white": 20}),
    ("device_control", "relay", {"action": "status_request"}),
    ("device_control", "relay", {"action": "beep"}),
    ("device_control", "relay", {"action": "reset_energy"}),
    ("thermostat_control", "thermostat", {"heat_setpoint": 21}),
    ("thermostat_control", "thermostat", {"cool_setpoint": 24}),
    ("thermostat_control", "thermostat", {"heat_delta": 1}),
    ("thermostat_control", "thermostat", {"cool_delta": -1}),
    ("thermostat_control", "thermostat", {"hvac_mode": "heat"}),
    ("thermostat_control", "thermostat", {"fan_mode": "alwaysOn"}),
    ("speed_control", "speed", {"level": 50}),
    ("speed_control", "speed", {"index": 2}),
    ("speed_control", "speed", {"step": 1}),
    ("speed_control", "speed", {"step": -1}),
    ("sprinkler_control", "sprinkler", {"action": "run", "schedule": [0, 5, 0, 0]}),
    ("sprinkler_control", "sprinkler", {"action": "run"}),
    ("sprinkler_control", "sprinkler", {"action": "stop"}),
    ("sprinkler_control", "sprinkler", {"action": "pause"}),
    ("sprinkler_control", "paused", {"action": "resume"}),
    ("sprinkler_control", "sprinkler", {"action": "next_zone"}),
    ("sprinkler_control", "sprinkler", {"action": "previous_zone"}),
    ("sprinkler_control", "sprinkler", {"action": "set_zone", "zone": 3}),
    ("lock_control", "lock", {"action": "lock"}),
    ("lock_control", "lock", {"action": "unlock"}),
]

# What is left out on purpose, and why.
LEFT_OUT = {
    ("device_control", "ping"): "how to find out whether a device answers; it claims nothing",
    ("all_devices", None): "one broadcast to every native device, so there is none to ask about",
    ("execute_device_action", None): "goes by the action's plugin; has its own tests below",
}

# The arguments that are the command, for the tools with no `action`.
COMMAND_ARGS = {"thermostat_control": None, "speed_control": None}


def test_the_table_covers_every_action_of_every_device_tool():
    rows = {(tool, args.get("action")) for tool, _, args in ROWS}
    given = {(tool, arg) for tool, _, args in ROWS for arg in args}
    missing = []
    for name in registry.actuating_names():
        spec = registry.spec_for(name)
        if spec.actuates != "device" or (name, None) in LEFT_OUT:
            continue
        props = spec.input_schema["properties"]
        if "action" in props:
            missing += [(name, a) for a in props["action"]["enum"]
                        if (name, a) not in rows and (name, a) not in LEFT_OUT]
        else:
            assert name in COMMAND_ARGS, f"{name} is new: add its rows to this table"
            missing += [(name, p) for p in props if p != "device" and (name, p) not in given]
    assert missing == [], "add a row for each, and command_check.refused to what sends it"


def _stop(house, how):
    if how == "disabled device":
        house.dev.enabled = False
    elif how == "plugin off":
        house.plugin.isEnabled = house.plugin.isRunning = lambda: False
    else:
        house.plugin.isRunning = lambda: False


STOPS = ["disabled device", "plugin off", "plugin stopped"]


@pytest.mark.parametrize("how", STOPS)
@pytest.mark.parametrize("tool, kind, args", ROWS)
def test_a_command_that_would_go_nowhere_is_refused_before_the_confirm_step(
        house, tmp_path, tool, kind, args, how):
    house.holds(_make(kind))
    _stop(house, how)
    reply = dispatch_tool(tmp_path, tool, {"device": DEV_ID, **args}, **handlers())
    assert reply.get("success") is False, reply
    assert "confirmationRequired" not in reply
    assert "Nothing was sent" in reply["error"]
    assert ("disabled" if how == "disabled device" else OWNER) in reply["error"]
    assert house.sent == []


@pytest.mark.parametrize("how", STOPS)
@pytest.mark.parametrize("tool, kind, args", ROWS)
def test_the_tool_itself_refuses_too(house, tool, kind, args, how):
    house.holds(_make(kind))
    _stop(house, how)
    ctx = SimpleNamespace(logger=LOG, plugin=None, **handlers())
    reply = call_tool(ctx, tool, device=DEV_ID, **args)
    assert reply.get("success") is False, reply
    assert "Nothing was sent" in reply["error"]
    assert house.sent == []


@pytest.mark.parametrize("tool, kind, args", ROWS)
def test_a_working_device_is_sent_the_command(house, tool, kind, args):
    house.holds(_make(kind))
    ctx = SimpleNamespace(logger=LOG, plugin=None, **handlers())
    reply = call_tool(ctx, tool, device=DEV_ID, **args)
    assert reply["success"] is True, reply
    assert len(house.sent) == 1


# Each request and the one Indigo command it must send, arguments and all.
_NOW = {"delay": 0, "duration": 0}
SENT = [
    ("device_control", "relay", {"action": "on"}, "device.turnOn", _NOW),
    ("device_control", "relay", {"action": "off"}, "device.turnOff", _NOW),
    ("device_control", "relay", {"action": "on", "delay": 5, "duration": 9},
     "device.turnOn", {"delay": 5, "duration": 9}),
    ("device_control", "relay", {"action": "off", "delay": 5, "duration": 9},
     "device.turnOff", {"delay": 5, "duration": 9}),
    ("device_control", "relay", {"action": "toggle"}, "relay.toggle", {}),
    ("device_control", "dimmer", {"action": "brightness", "value": 60},
     "dimmer.setBrightness", {"value": 60}),
    ("device_control", "dimmer", {"action": "brightness", "value": 1},       # one per cent,
     "dimmer.setBrightness", {"value": 1}),                                  # not all of it
    ("device_control", "dimmer", {"action": "brightness", "value": 0.5},     # a fraction
     "dimmer.setBrightness", {"value": 50}),
    ("device_control", "dimmer", {"action": "brighten", "value": 10},
     "dimmer.brighten", {"by": 10}),
    ("device_control", "dimmer", {"action": "dim", "value": 10}, "dimmer.dim", {"by": 10}),
    ("device_control", "dimmer", {"action": "color", "red": 51, "green": 102, "blue": 255},
     "dimmer.setColorLevels", {"redLevel": 20.0, "greenLevel": 40.0, "blueLevel": 100.0}),
    ("device_control", "dimmer", {"action": "color", "white_temperature": 3000},
     "dimmer.setColorLevels", {"whiteTemperature": 3000}),
    ("thermostat_control", "thermostat", {"heat_setpoint": 21},
     "thermostat.setHeatSetpoint", {"value": 21.0}),
    ("thermostat_control", "thermostat", {"cool_setpoint": 24},
     "thermostat.setCoolSetpoint", {"value": 24.0}),
    ("thermostat_control", "thermostat", {"heat_delta": 1},
     "thermostat.increaseHeatSetpoint", {"delta": 1.0}),
    ("thermostat_control", "thermostat", {"heat_delta": -1},
     "thermostat.decreaseHeatSetpoint", {"delta": 1.0}),
    ("thermostat_control", "thermostat", {"cool_delta": 1},
     "thermostat.increaseCoolSetpoint", {"delta": 1.0}),
    ("thermostat_control", "thermostat", {"cool_delta": -1},
     "thermostat.decreaseCoolSetpoint", {"delta": 1.0}),
    ("thermostat_control", "thermostat", {"hvac_mode": "heat"},
     "thermostat.setHvacMode", {"value": 1}),
    ("thermostat_control", "thermostat", {"fan_mode": "auto"},
     "thermostat.setFanMode", {"value": 0}),
    ("thermostat_control", "thermostat", {"fan_mode": "alwaysOn"},
     "thermostat.setFanMode", {"value": 1}),
    ("speed_control", "speed", {"level": 50}, "speedcontrol.setSpeedLevel", {"value": 50}),
    ("speed_control", "speed", {"index": 2}, "speedcontrol.setSpeedIndex", {"value": 2}),
    ("speed_control", "speed", {"step": 1}, "speedcontrol.increaseSpeedIndex", {}),
    ("speed_control", "speed", {"step": -1}, "speedcontrol.decreaseSpeedIndex", {}),
    ("lock_control", "lock", {"action": "lock"}, "device.lock", {}),
    ("lock_control", "lock", {"action": "unlock"}, "device.unlock", {}),
]


@pytest.mark.parametrize("tool, kind, args, command, values", SENT)
def test_each_request_sends_the_command_it_names(house, tool, kind, args, command, values):
    dev = house.holds(_make(kind))
    dev.supportsWhiteTemperature = True
    mine = handlers()
    mine["data_provider"].CONFIRM_TIMEOUT_S = mine["data_provider"].ONOFF_CONFIRM_TIMEOUT_S = 0
    call_tool(SimpleNamespace(logger=LOG, plugin=None, **mine), tool, device=DEV_ID, **args)
    assert house.sent == [(command, (DEV_ID,), values)]


@pytest.mark.parametrize("has, asked", [("supportsCoolSetpoint", {"heat_setpoint": 21}),
                                        ("supportsHeatSetpoint", {"cool_setpoint": 24})])
def test_a_thermostat_is_asked_only_for_the_setpoint_it_has(house, has, asked):
    dev = house.holds(_make("thermostat"))
    dev.supportsHeatSetpoint = dev.supportsCoolSetpoint = False
    setattr(dev, has, True)
    ctx = SimpleNamespace(logger=LOG, plugin=None, **handlers())
    reply = call_tool(ctx, "thermostat_control", device=DEV_ID, **asked)
    assert reply["success"] is False and house.sent == []


@pytest.mark.parametrize("answer", ["raises", "no plugin", "none"])
def test_a_lookup_that_fails_lets_the_command_go(house, answer):
    dev = house.holds(_make("relay"))

    def _fail(*_a):
        raise RuntimeError("cannot say")

    if answer == "raises":
        house.plugin.isEnabled = house.plugin.isRunning = _fail
    elif answer == "no plugin":
        house.patch.setattr(house.ind.server, "getPlugin", _fail)
    else:
        house.plugin.isEnabled = house.plugin.isRunning = lambda: None
    assert command_check.refusal(dev) is None


def test_a_plugin_whose_first_answer_fails_is_still_asked_the_second(house):
    dev = house.holds(_make("relay"))

    def _fail():
        raise RuntimeError("cannot say")

    house.plugin.isEnabled = _fail
    house.plugin.isRunning = lambda: False
    assert "not running" in command_check.refusal(dev)


def test_a_refused_lock_is_not_answered_confirmed(house, tmp_path):
    """A disabled lock whose old state already read unlocked said it had unlocked."""
    house.holds(_make("lock")).enabled = False
    reply = dispatch_tool(tmp_path, "lock_control", {"device": DEV_ID, "action": "unlock"},
                          **handlers())
    assert reply["success"] is False and "confirmed" not in reply
    assert "enable_device" in reply["error"]


def test_ping_is_left_to_run_on_a_disabled_device(house):
    house.holds(_make("relay")).enabled = False
    target = confirm_gate.resolve_target(
        SimpleNamespace(), "device_control", {"device": DEV_ID, "action": "ping"})
    assert target.refusal is None


def test_a_zwave_setting_for_a_disabled_device_is_refused(house):
    """It answered "sent". A stopped plugin is no bar: Indigo's own Z-Wave
    interface sends the setting."""
    house.patch.setattr(house.ind, "zwave", Commands("zwave", house.sent), raising=False)
    house.holds(_make("relay"))
    ctx = SimpleNamespace(logger=LOG, plugin=None, **handlers())
    args = {"action": "set_config_parameter", "device_id": DEV_ID, "param_index": 3,
            "param_size": 1, "param_value": 5}
    _stop(house, "plugin off")
    assert call_tool(ctx, "zwave", **args)["success"] is True and len(house.sent) == 1
    _stop(house, "disabled device")
    reply = call_tool(ctx, "zwave", **args)
    assert reply["success"] is False and "Nothing was sent" in reply["error"]
    assert "enable_device" in reply["error"] and len(house.sent) == 1


# ── on and off for something that cannot be switched ─────────────────────────

@pytest.mark.parametrize("action", ["on", "off"])
@pytest.mark.parametrize("dev, word", [
    (SensorDevice(onState=False, supportsOnState=True, allowOnStateChange=False), "sensor"),
    (ThermostatDevice(), "no on/off control"),
    (Device(), "no on/off control"),
])
def test_on_and_off_are_refused_for_what_cannot_be_switched(house, tmp_path, dev, word, action):
    house.holds(dev)
    ctx = SimpleNamespace(logger=LOG, plugin=None, **handlers())
    for reply in (dispatch_tool(tmp_path, "device_control",
                                {"device": DEV_ID, "action": action}, **handlers()),
                  call_tool(ctx, "device_control", device=DEV_ID, action=action)):
        assert reply["success"] is False and word in reply["error"]
        assert "confirmed" not in reply
    assert house.sent == []


@pytest.mark.parametrize("action, held_back", [("on", True), ("off", True), ("beep", False)])
def test_the_confirm_step_itself_refuses_on_and_off_for_a_sensor(house, action, held_back):
    house.holds(SensorDevice(onState=False, supportsOnState=True, allowOnStateChange=False))
    target = confirm_gate.resolve_target(
        SimpleNamespace(), "device_control", {"device": DEV_ID, "action": action})
    assert (target.refusal is not None) is held_back


def test_a_refusal_before_the_confirm_step_names_the_device_a_name_was_taken_for(house):
    house.holds(_make("lock")).enabled = False
    match = {"device_id": DEV_ID, "matched_name": "Test Thing"}
    house.patch.setattr("mcp_server.toolsets.devices.resolve_device",
                        lambda ctx, value, tool_name=None: (DEV_ID, match, None))
    target = confirm_gate.resolve_target(
        SimpleNamespace(), "lock_control", {"device": "test thin", "action": "lock"})
    assert "disabled" in target.refusal["error"]
    assert target.refusal["matched_name"] == "Test Thing"


@pytest.mark.parametrize("dev", [
    SensorDevice(supportsOnState=True, allowOnStateChange=True),    # Indigo offers the buttons
    SensorDevice(supportsOnState=True),                             # could not tell
    RelayDevice(), DimmerDevice(), SpeedControlDevice(), SprinklerDevice(),
    Device(supportsOnState=True),
])
def test_what_may_be_switched_is_not_refused(dev):
    assert command_check.switch_refusal(dev) is None


# ── a plugin's own action ────────────────────────────────────────────────────

@pytest.mark.parametrize("args", [{"device_id": DEV_ID}, {"plugin_id": OWNER}])
@pytest.mark.parametrize("how", ["plugin off", "plugin stopped"])
def test_a_plugin_action_is_refused_when_its_plugin_is_stopped(house, tmp_path, args, how):
    house.holds(_make("lock"))                       # would otherwise be held for a confirm
    _stop(house, how)
    reply = dispatch_tool(tmp_path, "execute_device_action",
                          {"action_type_id": "openValve", **args}, **handlers())
    assert reply["success"] is False and "confirmationRequired" not in reply
    assert OWNER in reply["error"] and "Nothing was sent" in reply["error"]
    direct = handlers()["plugin_control_handler"].execute_device_action("openValve", **args)
    assert direct["success"] is False and "Nothing was sent" in direct["error"]
    assert house.sent == []


def test_a_plugin_action_on_a_disabled_device_is_sent_with_a_note(house, tmp_path):
    house.holds(_make("relay")).enabled = False
    reply = dispatch_tool(tmp_path, "execute_device_action",
                          {"action_type_id": "openValve", "device_id": DEV_ID}, **handlers())
    assert reply["success"] is True and len(house.sent) == 1
    assert any("disabled" in w and "may ignore" in w for w in reply["warnings"])


def test_an_id_no_plugin_has_is_called_that(house):
    house.plugin = SimpleNamespace(pluginFolderPath="", isEnabled=lambda: False,
                                   isRunning=lambda: False)
    assert "not installed" in command_check.plugin_refusal("com.example.typo")


def test_only_a_plain_no_from_the_plugin_refuses(house):
    """An empty folder path by itself is not a no."""
    house.plugin.pluginFolderPath = ""
    assert command_check.plugin_refusal(OWNER) is None


# ── a call refused whatever it acts on is not held first ─────────────────────

def test_a_bad_time_is_refused_before_a_lock_is_held_for_a_confirm(house, tmp_path):
    house.holds(_make("lock"))
    reply = dispatch_tool(tmp_path, "device_control",
                          {"device": DEV_ID, "action": "on", "duration": -5}, **handlers())
    assert reply["success"] is False and "whole seconds" in reply["error"]
    assert house.sent == []
