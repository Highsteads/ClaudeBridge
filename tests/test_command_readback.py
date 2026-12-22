#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_command_readback.py
# Description: After a command the reply says what the device reads: confirmed
#              only when it reads as asked, and plain words where that cannot be
#              read or proves nothing.
# Author:      CliveS & Claude Opus 5.6
# Date:        22-12-2026
# Version:     1.0

import copy
import enum
import json
import logging
from types import SimpleNamespace

import pytest

from conftest import call_tool
from test_command_checks import DEV_ID, ROWS, _make, handlers, house  # noqa: F401

LOG = logging.getLogger("test-command-readback")


class Mode(int, enum.Enum):
    """An Indigo enum as its host gives it: a number whose text is its name."""
    Off = 0
    Heat = 1
    Cool = 2
    HeatCool = 3
    ProgramHeat = 4
    ProgramCool = 5
    ProgramHeatCool = 6

    def __str__(self):
        return self.name


class Fan(int, enum.Enum):
    Auto = 0
    AlwaysOn = 1

    def __str__(self):
        return self.name


def _run(tool, **args):
    reply = call_tool(SimpleNamespace(logger=LOG, plugin=None, **handlers()), tool,
                      device=DEV_ID, **args)
    if tool == "thermostat_control":          # one result for each change asked for
        step = (reply.get("done") or [reply.get("failed")])[0]["result"]
        assert reply.get("confirmed") == step.get("confirmed")
        return step
    return reply


# tool, device, arguments, indigo command, what the device then reads
READ_BACK = [
    ("device_control", "relay", {"action": "on"}, "device.turnOn", {"onState": True}),
    ("device_control", "relay", {"action": "toggle"}, "relay.toggle", {"onState": True}),
    ("device_control", "dimmer", {"action": "brightness", "value": 60},
     "dimmer.setBrightness", {"brightness": 60}),
    ("device_control", "dimmer", {"action": "brighten", "value": 15},
     "dimmer.brighten", {"brightness": 55}),
    ("device_control", "dimmer", {"action": "dim", "value": 70}, "dimmer.dim", {"brightness": 0}),
    ("device_control", "dimmer", {"action": "color", "color": "red", "white": 20},
     "dimmer.setColorLevels", {"redLevel": 100.0, "whiteLevel": 20.2}),
    ("speed_control", "speed", {"level": 50}, "speedcontrol.setSpeedLevel", {"speedLevel": 50}),
    ("speed_control", "speed", {"index": 3}, "speedcontrol.setSpeedIndex", {"speedIndex": 3}),
    ("speed_control", "speed", {"step": 1}, "speedcontrol.increaseSpeedIndex", {"speedIndex": 2}),
    ("speed_control", "speed", {"step": -1}, "speedcontrol.decreaseSpeedIndex",
     {"speedIndex": 0}),
    ("sprinkler_control", "sprinkler", {"action": "stop"}, "sprinkler.stop", {"activeZone": None}),
    ("sprinkler_control", "sprinkler", {"action": "set_zone", "zone": 4},
     "sprinkler.setActiveZone", {"activeZone": 4}),
    ("sprinkler_control", "sprinkler", {"action": "next_zone"}, "sprinkler.nextZone",
     {"activeZone": 2}),
    ("sprinkler_control", "sprinkler", {"action": "previous_zone"}, "sprinkler.previousZone",
     {"activeZone": 0}),
    ("sprinkler_control", "sprinkler", {"action": "pause"}, "sprinkler.pause",
     {"pausedScheduleZone": 1, "activeZone": None}),
    ("thermostat_control", "thermostat", {"hvac_mode": "heat"}, "thermostat.setHvacMode",
     {"hvacMode": Mode.Heat}),
    ("thermostat_control", "thermostat", {"fan_mode": "alwaysOn"}, "thermostat.setFanMode",
     {"fanMode": Fan.AlwaysOn}),
]


def _acts(house, command, then):  # noqa: F811
    space, name = command.split(".")

    def _do(*args, **kwargs):
        house.sent.append((command, args, kwargs))
        for attr, value in then.items():
            setattr(house.dev, attr, value)
    setattr(getattr(house.ind, space), name, _do)


@pytest.fixture()
def modes(house):  # noqa: F811
    house.patch.setattr(house.ind, "kHvacMode", Mode, raising=False)
    house.patch.setattr(house.ind, "kFanMode", Fan, raising=False)
    return house


@pytest.mark.parametrize("tool, kind, args, command, then", READ_BACK)
def test_a_device_that_follows_is_confirmed(modes, tool, kind, args, command, then):
    modes.holds(_make(kind))
    _acts(modes, command, then)
    reply = _run(tool, **args)
    assert len(modes.sent) == 1
    assert (reply["success"], reply["confirmed"], reply["changed"]) == (True, True, True), reply
    assert "note" not in reply


@pytest.mark.parametrize("tool, kind, args, command, then",
                         [row for row in READ_BACK if row[2].get("action") != "pause"])
def test_a_device_that_does_not_move_is_not_confirmed(modes, tool, kind, args, command, then):
    modes.holds(_make(kind))
    reply = _run(tool, **args)
    assert (reply["success"], reply["confirmed"], reply["changed"]) == (True, False, False), reply
    assert "not yet confirmed" in reply["note"]


@pytest.mark.parametrize("tool, kind, args, already", [
    ("device_control", "relay", {"action": "off"}, {}),
    ("device_control", "dimmer", {"action": "brightness", "value": 40}, {}),
    ("device_control", "dimmer", {"action": "brighten", "value": 5}, {"brightness": 100}),
    ("lock_control", "lock", {"action": "lock"}, {"onState": True}),
    ("speed_control", "speed", {"index": 1}, {}),
    ("sprinkler_control", "sprinkler", {"action": "stop"}, {"activeZone": 0}),
    ("sprinkler_control", "sprinkler", {"action": "pause"},
     {"activeZone": None, "pausedScheduleZone": 2}),
    ("thermostat_control", "thermostat", {"hvac_mode": "off"}, {"hvacMode": Mode.Off}),
])
def test_reading_as_asked_beforehand_proves_nothing(modes, tool, kind, args, already):
    dev = modes.holds(_make(kind))
    for attr, value in already.items():
        setattr(dev, attr, value)
    reply = _run(tool, **args)
    assert reply["changed"] is False
    assert "does not prove the command arrived" in reply["note"]


@pytest.mark.parametrize("tool, kind, args", [
    ("device_control", "relay", {"action": "beep"}),
    ("device_control", "relay", {"action": "status_request"}),
])
def test_what_cannot_be_read_back_is_said_in_words(house, tool, kind, args):  # noqa: F811
    house.holds(_make(kind))
    reply = _run(tool, **args)
    assert reply["success"] is True and "confirmed" not in reply
    assert "annot" in reply.get("note", "") + reply.get("message", "")


# ── a sprinkler: what it shows, and what it does not ─────────────────────────

class Unreadable:
    """A device whose zones raise when they are read."""
    @property
    def activeZone(self):
        raise RuntimeError("no")

    pausedScheduleZone = activeZone


def _hide_zones(dev, raising):
    del dev.activeZone, dev.pausedScheduleZone
    if raising:
        dev.__class__ = type("SprinklerDevice", (Unreadable, type(dev)), {})


def test_resume_is_confirmed_once_the_programme_is_no_longer_paused(house):  # noqa: F811
    dev = house.holds(_make("sprinkler"))
    dev.activeZone, dev.pausedScheduleZone = None, 2
    held = _run("sprinkler_control", action="resume")
    assert held["confirmed"] is False
    assert "still reads paused rather than not paused" in held["note"]
    _acts(house, "sprinkler.resume", {"pausedScheduleZone": None, "activeZone": 2})
    done = _run("sprinkler_control", action="resume")
    assert done["confirmed"] is True and "note" not in done
    assert (done["previous"], done["current"]) == ("paused", "not paused")


@pytest.mark.parametrize("action", ["pause", "resume"])
@pytest.mark.parametrize("shows", ["has no such property", "raises"])
def test_a_pause_the_device_does_not_show_is_not_called_confirmed(house, action,  # noqa: F811
                                                                  shows):
    _hide_zones(house.holds(_make("sprinkler")), raising=shows == "raises")
    reply = _run("sprinkler_control", action=action)
    assert (reply["success"], reply["confirmed"], reply["current"]) == (True, False, None)
    assert "cannot read the programme back, so it was not seen to change" in reply["note"]
    assert len(house.sent) == 1


@pytest.mark.parametrize("action, active, paused, said", [
    ("pause", None, None, "nothing to pause"), ("pause", 0, 0, "nothing to pause"),
    ("resume", 1, None, "nothing to resume"), ("resume", None, 0, "nothing to resume")])
def test_pause_and_resume_with_nothing_to_act_on_are_refused(house, action,  # noqa: F811
                                                             active, paused, said):
    dev = house.holds(_make("sprinkler"))
    dev.activeZone, dev.pausedScheduleZone = active, paused
    reply = _run("sprinkler_control", action=action)
    assert reply["success"] is False and said in reply["error"]
    assert "Nothing was sent" in reply["error"] and house.sent == []


@pytest.mark.parametrize("shows", ["raises", "has no such property"])
@pytest.mark.parametrize("args", [{"action": "stop"}, {"action": "next_zone"},
                                  {"action": "set_zone", "zone": 2}])
def test_a_zone_that_cannot_be_read_does_not_hold_the_command_back(house, args,  # noqa: F811
                                                                   shows):
    """Reading the zone first must not keep the water running."""
    _hide_zones(house.holds(_make("sprinkler")), raising=shows == "raises")
    reply = _run("sprinkler_control", **args)
    assert len(house.sent) == 1 and reply["success"] is True, reply
    assert reply["confirmed"] is False
    assert "cannot read the active zone back, so it was not seen to change" in reply["note"]


# ── the words, the waits and the margins ─────────────────────────────────────

@pytest.mark.parametrize("tool, kind, args, said", [
    ("device_control", "relay", {"action": "on"}, "still reads off rather than on"),
    ("device_control", "relay", {"action": "off"}, "already read off beforehand"),
    ("device_control", "relay", {"action": "toggle"}, "still reads off rather than on"),
    ("lock_control", "lock", {"action": "lock"}, "still reads unlocked rather than locked"),
    ("lock_control", "lock", {"action": "unlock"}, "already read unlocked beforehand"),
    ("device_control", "dimmer", {"action": "color", "color": "red"},
     "the colour was not seen to change: it does not read as asked"),
    ("device_control", "dimmer", {"action": "color", "color": "black"},
     "The colour already read as asked beforehand"),
])
def test_a_note_uses_words_and_not_python_values(house, tool, kind, args, said):  # noqa: F811
    house.holds(_make(kind))
    note = _run(tool, **args)["note"]
    assert said in note
    assert not any(code in note for code in ("True", "False", "None", "{"))


# These three keep the longer wait they had: a lock's motor or a radiator valve
# is slow to answer. Everything else waits no longer than on and off.
LONGER_WAIT = {"heat_setpoint", "cool_setpoint", "heat_delta", "cool_delta", "level",
               "lock", "unlock"}


def test_the_waits_themselves():
    from mcp_server.adapters.indigo_data_provider import IndigoDataProvider
    from mcp_server.tools.schedule_control import schedule_control_handler
    assert schedule_control_handler._READBACK_WAIT == 0.5
    assert IndigoDataProvider.ONOFF_CONFIRM_TIMEOUT_S == 0.5
    assert IndigoDataProvider.CONFIRM_TIMEOUT_S == 1.0


@pytest.mark.parametrize("tool, kind, args", ROWS)
def test_no_read_back_waits_longer_than_it_should(house, monkeypatch, tool, kind, args):  # noqa: F811
    """The wait holds the web server's request thread."""
    house.holds(_make(kind))
    made, waits = handlers(), []
    provider = made["data_provider"]
    monkeypatch.setattr(provider, "ONOFF_CONFIRM_TIMEOUT_S", 0.5)
    monkeypatch.setattr(provider, "CONFIRM_TIMEOUT_S", 1.0)
    monkeypatch.setattr(provider, "_poll_for_change",
                        lambda did, attr, previous, timeout=0.5, **_k: waits.append(timeout))
    call_tool(SimpleNamespace(logger=LOG, plugin=None, **made), tool, device=DEV_ID, **args)
    slow = bool(({args.get("action")} | set(args)) & LONGER_WAIT)
    if args.get("action") in ("status_request", "beep"):
        assert waits == []
    elif args.get("action") != "reset_energy":                 # which has a wait of its own
        assert waits == [1.0 if slow else 0.5]


def test_a_thermostat_is_confirmed_only_when_every_change_is(modes):
    modes.holds(_make("thermostat"))
    _acts(modes, "thermostat.setHeatSetpoint", {"heatSetpoint": 21.0})
    ctx = SimpleNamespace(logger=LOG, plugin=None, **handlers())
    reply = call_tool(ctx, "thermostat_control", device=DEV_ID, heat_setpoint=21,
                      hvac_mode="heat")
    assert [step["result"]["confirmed"] for step in reply["done"]] == [True, False]
    assert reply["confirmed"] is False


def test_a_level_well_off_the_mark_is_not_confirmed(house, caplog):  # noqa: F811
    house.holds(_make("dimmer"))
    _acts(house, "dimmer.setBrightness", {"brightness": 57})
    with caplog.at_level(logging.INFO):
        reply = _run("device_control", action="brightness", value=60)
    assert reply["confirmed"] is False
    assert "the brightness has moved but is not there yet: it reads 57" in reply["note"]
    assert "40 -> 57; not yet confirmed" in caplog.text
    house.dev.brightness = 40
    _acts(house, "dimmer.setBrightness", {"brightness": 60})
    caplog.clear()
    with caplog.at_level(logging.INFO):
        assert _run("device_control", action="brightness", value=60)["confirmed"] is True
    assert "40 -> 60" in caplog.text and "not yet confirmed" not in caplog.text


@pytest.mark.parametrize("value", [True, False])
def test_true_and_false_are_not_a_brightness(house, value):  # noqa: F811
    house.holds(_make("dimmer"))
    reply = handlers()["data_provider"].set_device_brightness(DEV_ID, value)
    assert reply["success"] is False and "Invalid brightness" in reply["error"]
    assert house.sent == []


def test_a_lamp_that_shows_no_colour_levels_is_said_to_show_none(house):  # noqa: F811
    dev = house.holds(_make("dimmer"))
    for level in ("redLevel", "greenLevel", "blueLevel", "whiteLevel"):
        delattr(dev, level)
    reply = _run("device_control", action="color", color="red")
    assert reply["confirmed"] is False and "cannot read the colour back" in reply["note"]


@pytest.mark.parametrize("reads", [Mode.Heat, 1, "Heat", "indigo.kHvacMode.Heat", "heat"])
def test_a_mode_is_compared_and_shown_by_name(modes, reads):
    """One platform gives the enum member, another may give its number or word."""
    modes.holds(_make("thermostat")).hvacMode = Mode.Off
    _acts(modes, "thermostat.setHvacMode", {"hvacMode": reads})
    reply = _run("thermostat_control", hvac_mode="heat")
    assert reply["confirmed"] is True, reply
    assert reply["previous"] == "Off" and reply["requested"] == "Heat"
    assert str(reply["current"]).lower() == "heat"
    json.dumps(reply)


def test_another_mode_is_not_taken_for_the_one_asked(modes):
    modes.holds(_make("thermostat")).hvacMode = Mode.Off
    _acts(modes, "thermostat.setHvacMode", {"hvacMode": "ProgramHeat"})
    reply = _run("thermostat_control", hvac_mode="heat")
    assert reply["confirmed"] is False and reply["current"] == "ProgramHeat"


@pytest.mark.parametrize("args, flag", [
    ({"hvac_mode": "cool"}, "supportsHvacOperationMode"),
    ({"fan_mode": "auto"}, "supportsHvacFanMode"),
    ({"heat_setpoint": 21}, "supportsHeatSetpoint"), ({"heat_delta": 1}, "supportsHeatSetpoint"),
    ({"cool_setpoint": 24}, "supportsCoolSetpoint"), ({"cool_delta": 1}, "supportsCoolSetpoint")])
def test_a_thermostat_without_the_control_is_refused(modes, args, flag):
    setattr(modes.holds(_make("thermostat")), flag, False)
    reply = _run("thermostat_control", **args)
    assert reply["success"] is False and reply["unsupported_capability"] == flag
    assert modes.sent == []


def test_a_lamp_that_rounds_is_confirmed_only_once_it_has_moved(house):  # noqa: F811
    house.holds(_make("dimmer")).brightness = 59
    assert _run("device_control", action="brightness", value=60)["confirmed"] is False
    house.dev.brightness = 20
    _acts(house, "dimmer.setBrightness", {"brightness": 59})
    assert _run("device_control", action="brightness", value=60)["confirmed"] is True


@pytest.mark.parametrize("reads, confirmed", [(6493, True), (6300, False), (4000, False)])
def test_a_white_temperature_is_matched_loosely(house, reads, confirmed):  # noqa: F811
    dev = house.holds(_make("dimmer"))
    dev.supportsWhiteTemperature, dev.whiteTemperature = True, 2700
    _acts(house, "dimmer.setColorLevels", {"redLevel": 100.0, "whiteTemperature": reads})
    reply = _run("device_control", action="color", color="red", white_temperature=6500)
    assert reply["confirmed"] is confirmed, reply


def test_the_level_a_dimmer_was_at_is_kept_in_the_reply(house):  # noqa: F811
    """"On" sends a lamp to its own default level, so nothing else has it."""
    house.holds(_make("dimmer"))
    for action in ("on", "off", "toggle"):
        assert _run("device_control", action=action)["previous_brightness"] == 40
    house.holds(_make("relay"))
    assert "previous_brightness" not in _run("device_control", action="on")


def test_a_failed_brightness_call_says_so(house):  # noqa: F811
    house.holds(_make("dimmer"))
    assert _run("device_control", action="brightness", value=400)["success"] is False


def test_a_colour_the_lamp_already_rounds_to_is_confirmed_with_the_caution(house):  # noqa: F811
    dev = house.holds(_make("dimmer"))
    dev.redLevel, dev.whiteLevel = 99.6, 20.2
    reply = _run("device_control", action="color", color="red", white=20)
    assert reply["confirmed"] is True and "does not prove" in reply["note"]


def test_a_fan_at_its_top_speed_has_nowhere_to_go(house):  # noqa: F811
    house.holds(_make("speed")).speedIndex = 3               # the top of four
    reply = _run("speed_control", step=1)
    assert reply["requested"] == 3 and "does not prove" in reply["note"]


# ── Enabling and renaming: the reply is what the server then holds ───────────

def _admin(tool, **args):
    return call_tool(SimpleNamespace(logger=LOG, plugin=None, **handlers()), tool,
                     device_id=DEV_ID, **args)


class Copies(dict):
    """As Indigo's collections do: every look gives a fresh copy."""

    def __getitem__(self, key):
        return copy.copy(dict.__getitem__(self, key))


@pytest.mark.parametrize("tool, args", [("enable_device", {"value": False}),
                                        ("rename_device", {"new_name": "New Name"})])
def test_a_change_the_server_did_not_take_is_a_failure(house, monkeypatch,  # noqa: F811
                                                       tool, args):
    dev = house.holds(_make("relay"))
    type(dev).replaceOnServer = lambda self: None       # the server keeps nothing
    monkeypatch.setattr(house.ind, "devices", Copies({DEV_ID: dev}), raising=False)
    try:
        reply = _admin(tool, **args)
    finally:
        del type(dev).replaceOnServer
    assert reply["success"] is False and reply["confirmed"] is False, reply
    assert dev.name == "Test Thing" and dev.enabled is True


@pytest.mark.parametrize("word, wanted", [("false", False), ("off", False), ("0", False),
                                          ("true", True)])
def test_enable_reads_a_yes_or_no_given_as_a_word(house, monkeypatch, word, wanted):  # noqa: F811
    dev = house.holds(_make("relay"))
    dev.enabled = not wanted
    monkeypatch.setattr(house.ind.device, "enable",
                        lambda did, value: setattr(dev, "enabled", value), raising=False)
    handler = handlers()["extended_tools_handler"]
    reply = handler.enable_device(DEV_ID, value=word)
    assert reply["success"] is True and dev.enabled is wanted, reply
