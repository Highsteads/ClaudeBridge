#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_command_reply_shape.py
# Description: What each device command answers, through the tools: the keys
#              and values clients already read, held here so that the commands
#              could be moved onto one path, and the four every reply has.
# Author:      CliveS & Claude Opus 5.6
# Date:        22-12-2026
# Version:     1.0

import json

import pytest

from test_command_checks import DEV_ID, _make, house  # noqa: F401
from test_command_readback import Fan, Mode, _acts, _run, modes  # noqa: F401

# tool, device, arguments, indigo command, what the device then reads
COMMANDS = [
    ("device_control", "relay", {"action": "on"}, "device.turnOn", {"onState": True}),
    ("device_control", "relay", {"action": "on", "duration": 600}, "device.turnOn",
     {"onState": True}),
    ("device_control", "dimmer", {"action": "off"}, "device.turnOff", {"onState": False}),
    ("device_control", "relay", {"action": "toggle"}, "relay.toggle", {"onState": True}),
    ("device_control", "dimmer", {"action": "toggle"}, "dimmer.toggle", {"onState": True}),
    ("device_control", "speed", {"action": "toggle"}, "speedcontrol.toggle", {"onState": True}),
    ("device_control", "dimmer", {"action": "brightness", "value": 60}, "dimmer.setBrightness",
     {"brightness": 60}),
    ("device_control", "dimmer", {"action": "brighten", "value": 15}, "dimmer.brighten",
     {"brightness": 55}),
    ("device_control", "dimmer", {"action": "dim", "value": 70}, "dimmer.dim", {"brightness": 0}),
    ("device_control", "dimmer", {"action": "color", "color": "red", "white": 20},
     "dimmer.setColorLevels", {"redLevel": 100.0, "whiteLevel": 20.0}),
    ("thermostat_control", "thermostat", {"heat_setpoint": 21}, "thermostat.setHeatSetpoint",
     {"heatSetpoint": 21.0}),
    ("thermostat_control", "thermostat", {"cool_setpoint": 24}, "thermostat.setCoolSetpoint",
     {"coolSetpoint": 24.0}),
    ("thermostat_control", "thermostat", {"heat_delta": 1}, "thermostat.increaseHeatSetpoint",
     {"heatSetpoint": 21.0}),
    ("thermostat_control", "thermostat", {"cool_delta": -1}, "thermostat.decreaseCoolSetpoint",
     {"coolSetpoint": 24.0}),
    ("thermostat_control", "thermostat", {"hvac_mode": "heat"}, "thermostat.setHvacMode",
     {"hvacMode": Mode.Heat}),
    ("thermostat_control", "thermostat", {"fan_mode": "alwaysOn"}, "thermostat.setFanMode",
     {"fanMode": Fan.AlwaysOn}),
    ("speed_control", "speed", {"level": 50}, "speedcontrol.setSpeedLevel", {"speedLevel": 50}),
    ("speed_control", "speed", {"index": 3}, "speedcontrol.setSpeedIndex", {"speedIndex": 3}),
    ("speed_control", "speed", {"step": 1}, "speedcontrol.increaseSpeedIndex", {"speedIndex": 2}),
    ("speed_control", "speed", {"step": -1}, "speedcontrol.decreaseSpeedIndex",
     {"speedIndex": 0}),
    ("sprinkler_control", "sprinkler", {"action": "stop"}, "sprinkler.stop", {"activeZone": None}),
    ("sprinkler_control", "sprinkler", {"action": "pause"}, "sprinkler.pause",
     {"pausedScheduleZone": 1, "activeZone": None}),
    ("sprinkler_control", "sprinkler", {"action": "next_zone"}, "sprinkler.nextZone",
     {"activeZone": 2}),
    ("sprinkler_control", "sprinkler", {"action": "previous_zone"}, "sprinkler.previousZone",
     {"activeZone": 0}),
    ("sprinkler_control", "sprinkler", {"action": "set_zone", "zone": 3},
     "sprinkler.setActiveZone", {"activeZone": 3}),
    ("lock_control", "lock", {"action": "lock"}, "device.lock", {"onState": True}),
    ("lock_control", "lock", {"action": "unlock"}, "device.unlock", {"onState": False}),
]


def _name(row):
    tool, kind, args, _command, _then = row
    return f"{kind} " + " ".join(f"{k}={v}" for k, v in args.items())


def _plain(value):
    return json.loads(json.dumps(value))


def _answers(house, row, follows):  # noqa: F811
    tool, kind, args, command, then = row
    house.holds(_make(kind))
    if follows:
        _acts(house, command, then)
    return _run(tool, **args), house.sent


# What each answered on the day the commands were moved: what it read before,
# what was asked for, what it reads afterwards, the arguments Indigo was given,
# the keys of its own, and the start of its message.
ANSWERS = {
    "relay action=on": (False, True, True, {"delay": 0, "duration": 0}, {}, None),
    "relay action=on duration=600": (False, True, True, {"delay": 0, "duration": 600},
        {"duration_seconds": 600}, None),
    "dimmer action=off": (False, False, False, {"delay": 0, "duration": 0},
        {"previous_brightness": 40}, None),
    "relay action=toggle": (False, True, True, {}, {"kind": "relay", "device_id": DEV_ID},
        "Toggled relay 'Test Thing': now on"),
    "dimmer action=toggle": (False, True, True, {}, {"previous_brightness": 40, "kind":
        "dimmer", "device_id": DEV_ID}, "Toggled dimmer 'Test Thing': now on"),
    "speed action=toggle": (False, True, True, {}, {"kind": "speedcontrol", "device_id":
        DEV_ID}, "Toggled speedcontrol 'Test Thing': now on"),
    "dimmer action=brightness value=60": (40, 60, 60, {"value": 60}, {}, None),
    "dimmer action=brighten value=15": (40, 55, 55, {"by": 15}, {"amount": 15, "device_id":
        DEV_ID}, "Brightened 'Test Thing' by 15%: 40 -> 55"),
    "dimmer action=dim value=70": (40, 0, 0, {"by": 70}, {"amount": 70, "device_id":
        DEV_ID}, "Dimmed 'Test Thing' by 70%: 40 -> 0"),
    "dimmer action=color color=red white=20": ({"redLevel": 0.0, "greenLevel": 0.0,
        "blueLevel": 0.0, "whiteLevel": 0.0}, {"redLevel": 100.0, "greenLevel": 0.0,
        "blueLevel": 0.0, "whiteLevel": 20.0}, {"redLevel": 100.0, "greenLevel": 0.0,
        "blueLevel": 0.0, "whiteLevel": 20.0}, {"redLevel": 100.0, "greenLevel": 0.0,
        "blueLevel": 0.0, "whiteLevel": 20.0}, {"requested_rgb": [255, 0, 0], "levels_sent":
        {"redLevel": 100.0, "greenLevel": 0.0, "blueLevel": 0.0, "whiteLevel": 20.0}},
        None),
    "thermostat heat_setpoint=21": (20.0, 21.0, 21.0, {"value": 21.0}, {"unit": "C"}, None),
    "thermostat cool_setpoint=24": (25.0, 24.0, 24.0, {"value": 24.0}, {"unit": "C"}, None),
    "thermostat heat_delta=1": (20.0, 21.0, 21.0, {"delta": 1.0}, {"delta": 1.0, "unit":
        "C"}, None),
    "thermostat cool_delta=-1": (25.0, 24.0, 24.0, {"delta": 1.0}, {"delta": -1.0, "unit":
        "C"}, None),
    "thermostat hvac_mode=heat": ("Off", "Heat", "Heat", {"value": 1}, {"mode": "heat"}, None),
    "thermostat fan_mode=alwaysOn": ("Auto", "AlwaysOn", "AlwaysOn", {"value": 1}, {"mode":
        "alwaysOn", "device_id": DEV_ID}, "Set fan mode on 'Test Thing' to alwaysOn"),
    "speed level=50": (0, 50, 50, {"value": 50}, {}, None),
    "speed index=3": (1, 3, 3, {"value": 3}, {"index": 3, "device_id": DEV_ID},
        "Set 'Test Thing' speed index to 3 (reads 3)"),
    "speed step=1": (1, 2, 2, {}, {"device_id": DEV_ID},
        "Increased speed index on 'Test Thing': 1 -> 2"),
    "speed step=-1": (1, 0, 0, {}, {"device_id": DEV_ID},
        "Decreased speed index on 'Test Thing': 1 -> 0"),
    "sprinkler action=stop": (1, 0, 0, {}, {"action": "stop", "device_id": DEV_ID},
        "Sprinkler 'Test Thing': stop"),
    "sprinkler action=pause": ("not paused", "paused", "paused", {}, {"action": "pause",
        "device_id": DEV_ID}, "Sprinkler 'Test Thing': pause"),
    "sprinkler action=next_zone": (1, None, 2, {}, {"action": "next_zone", "device_id":
        DEV_ID}, "Sprinkler 'Test Thing': next_zone"),
    "sprinkler action=previous_zone": (1, None, 0, {}, {"action": "previous_zone",
        "device_id": DEV_ID}, "Sprinkler 'Test Thing': previous_zone"),
    "sprinkler action=set_zone zone=3": (1, 3, 3, {"index": 3}, {"zone_index": 3,
        "device_id": DEV_ID}, "Set sprinkler 'Test Thing' to zone 3"),
    "lock action=lock": (False, True, True, {}, {}, None),
    "lock action=unlock": (False, False, False, {}, {}, None),
}


@pytest.mark.parametrize("follows", [True, False], ids=["follows", "does not move"])
@pytest.mark.parametrize("row", COMMANDS, ids=_name)
def test_a_reply_keeps_every_key_and_value_it_had(modes, row, follows):  # noqa: F811
    previous, requested, after, given, extra, said = ANSWERS[_name(row)]
    reply, sent = _answers(modes, row, follows)
    current = after if follows else previous
    confirmed = follows or previous == requested
    want = {"success": True, "device_name": "Test Thing", "previous": previous,
            "current": current, "confirmed": confirmed, "changed": current != previous, **extra}
    if requested is not None:
        want["requested"] = requested
    reply = _plain(reply)
    assert {key: reply.get(key) for key in want} == want
    if said and follows:
        assert reply["message"] == said
    assert [(command, args, kwargs) for command, args, kwargs in sent] == [
        (row[3], (DEV_ID,), given)]


# ── The four keys, whatever the device does ──────────────────────────────────

FOUR = {"requested", "previous", "current", "confirmed"}
MORE = COMMANDS + [
    ("sprinkler_control", "sprinkler", {"action": "run", "schedule": [0, 5, 0, 0]},
     "sprinkler.run", {"activeZone": 2}),
    ("sprinkler_control", "sprinkler", {"action": "run"}, "sprinkler.run", {"activeZone": 2}),
    ("sprinkler_control", "paused", {"action": "resume"}, "sprinkler.resume",
     {"activeZone": 2, "pausedScheduleZone": None}),
    ("device_control", "relay", {"action": "on", "delay": 60}, "device.turnOn", {}),
]


def _unreadable(kind):
    """The same device, with nothing on it that shows what a command did."""
    dev = _make(kind)
    for name in ("onState", "brightness", "speedLevel", "speedIndex", "activeZone",
                 "pausedScheduleZone", "redLevel", "greenLevel", "blueLevel", "whiteLevel",
                 "hvacMode", "fanMode", "heatSetpoint", "coolSetpoint"):
        if hasattr(dev, name):
            delattr(dev, name)
    return dev


@pytest.mark.parametrize("shows", ["follows", "does not move", "cannot be read"])
@pytest.mark.parametrize("row", MORE, ids=_name)
def test_every_reply_says_what_was_asked_read_before_read_after_and_whether_it_was_seen(
        modes, row, shows):  # noqa: F811
    tool, kind, args, command, then = row
    modes.holds(_unreadable(kind) if shows == "cannot be read" else _make(kind))
    if shows == "follows":
        _acts(modes, command, then)
    if shows == "cannot be read" and (args.keys() & {"heat_delta", "cool_delta"}
                                      or args.get("action") == "brightness" or "level" in args):
        return                    # refused: there is nothing to move, or no level at all
    reply = _run(tool, **args)
    assert reply["success"] is True and FOUR <= set(reply), reply
    assert reply["requested"] is not None and len(modes.sent) == 1
    delayed = "delay" in args
    assert reply["confirmed"] is (shows == "follows" and not delayed
                                  or shows != "cannot be read" and not delayed
                                  and reply["previous"] == reply["requested"])
    if not reply["confirmed"] and not delayed:
        assert "not seen to change" in reply["note"]
    json.dumps(reply)


@pytest.mark.parametrize("row", MORE, ids=_name)
def test_a_plugin_that_cannot_be_looked_up_does_not_hold_a_command_back(modes, row):  # noqa: F811
    tool, kind, args, _command, _then = row
    modes.holds(_make(kind))

    def _fails(_plugin_id):
        raise RuntimeError("the server did not answer")
    modes.patch.setattr(modes.ind.server, "getPlugin", _fails)
    assert _run(tool, **args)["success"] is True and len(modes.sent) == 1
