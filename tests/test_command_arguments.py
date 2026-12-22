#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_command_arguments.py
# Description: What the commands take and refuse: a sprinkler's schedule, a
#              sensor's toggle, a Z-Wave command for another kind of device, a
#              list for a variable, and a caller's mistake said plainly and
#              logged as one.
# Author:      CliveS & Claude Opus 5.6
# Date:        22-12-2026
# Version:     1.0

import json
import logging
from types import SimpleNamespace

import pytest

from conftest import dispatch_tool
from mcp_server import runtime_config
from mcp_server.common import timed_commands
from mcp_server.security import confirm_gate
from test_command_checks import (Device, DEV_ID, RelayDevice, SensorDevice, _make,
                                 handlers, house)  # noqa: F401
from test_command_readback import _acts, _run, modes  # noqa: F401
from test_toolsets import call_tool


# ── a sprinkler's schedule ───────────────────────────────────────────────────

def test_run_sends_the_minutes_for_each_zone_and_reads_the_first_back(house):  # noqa: F811
    house.holds(_make("sprinkler")).activeZone = None
    _acts(house, "sprinkler.run", {"activeZone": 2})
    reply = _run("sprinkler_control", action="run", schedule=[0, 5, 2.5, 0])
    assert house.sent == [("sprinkler.run", (DEV_ID,), {"schedule": [0.0, 5.0, 2.5, 0.0]})]
    assert (reply["requested"], reply["current"], reply["confirmed"]) == (2, 2, True)
    assert reply["total_minutes"] == 7.5


@pytest.mark.parametrize("schedule, said", [
    ("ten", "a list of minutes"), (10, "a list of minutes"),
    ([], "Got 0"), ([5, 5], "Got 2"), ([5, 5, 5, 5, 5], "Got 5"),
    ([5, -1, 0, 0], "zone 2 must be"), ([5, float("nan"), 0, 0], "zone 2 must be a number"),
    ([5, float("inf"), 0, 0], "zone 2 must be a number"),
    ([5, True, 0, 0], "zone 2 must be a number"), ([5, "x", 0, 0], "zone 2 must be a number"),
    ([31, 0, 0, 0], "zone 1 must be 0-30 minutes"), ([0, 0, 0, 0], "every zone has 0"),
])
def test_a_schedule_that_does_not_fit_is_refused(house, schedule, said):  # noqa: F811
    house.holds(_make("sprinkler")).zoneMaxDurations = [30, 60, 60, 60]
    reply = _run("sprinkler_control", action="run", schedule=schedule)
    assert reply["success"] is False and said in reply["error"], reply
    assert house.sent == []


def _idle(house, **attrs):  # noqa: F811
    """A sprinkler with nothing running."""
    dev = house.holds(_make("sprinkler"))
    dev.activeZone, dev.zoneScheduledDurations = None, []
    for name, value in attrs.items():
        setattr(dev, name, value)
    return dev


def test_no_schedule_repeats_the_last_one_and_says_what_runs(house, tmp_path):  # noqa: F811
    """Indigo keeps the last schedule a sprinkler was given, after a stop too."""
    _idle(house)
    _acts(house, "sprinkler.run", {"activeZone": 1,
                                   "zoneScheduledDurations": [10.0, 0.0, 1.0, 2.5]})
    reply = dispatch_tool(tmp_path, "sprinkler_control", {"device": DEV_ID, "action": "run"},
                          **handlers())
    assert house.sent == [("sprinkler.run", (DEV_ID,), {})]
    assert reply["success"] is True and reply["confirmed"] is True, reply
    assert (reply["previous"], reply["current"], reply["requested"]) == (0, 1,
                                                                         "the last schedule")
    assert reply["schedule"] == [10.0, 0.0, 1.0, 2.5] and reply["total_minutes"] == 13.5
    assert reply["message"] == ("Sprinkler 'Test Thing': run, its last schedule: zone 1 for 10 "
                                "minutes, zone 3 for 1 minute, zone 4 for 2.5 minutes")


def test_no_schedule_and_none_before_it_says_one_is_needed(house):  # noqa: F811
    _idle(house)
    reply = _run("sprinkler_control", action="run")
    assert house.sent == [("sprinkler.run", (DEV_ID,), {})]
    assert reply["success"] is False and reply["confirmed"] is False
    assert "no earlier schedule" in reply["error"] and "schedule is needed" in reply["error"]
    assert "each of the 4 zones" in reply["error"] and "[10, 0, 0, 0]" in reply["error"]


@pytest.mark.parametrize("attrs", [{}, {"zoneScheduledDurations": None}])
def test_a_last_schedule_that_cannot_be_read_is_not_called_none(house, attrs):  # noqa: F811
    dev = _idle(house, **attrs)
    if not attrs:
        del dev.zoneScheduledDurations
    reply = _run("sprinkler_control", action="run")
    assert reply["success"] is True and reply["confirmed"] is False
    assert "not seen to change" in reply["note"] and "cannot read which zones" in reply["note"]


def test_a_sprinkler_seen_to_start_did_start_whatever_its_schedule_reads(house):  # noqa: F811
    _idle(house)
    _acts(house, "sprinkler.run", {"activeZone": 2})
    reply = _run("sprinkler_control", action="run")
    assert reply["success"] is True and reply["confirmed"] is True and reply["current"] == 2
    assert "cannot read which zones" in reply["note"]


def test_a_schedule_taken_before_a_zone_shows_is_not_called_none(house):  # noqa: F811
    """A slow valve: Indigo holds the schedule, and no zone reads active yet."""
    _idle(house)
    _acts(house, "sprinkler.run", {"zoneScheduledDurations": [0.0, 5.0, 0.0, 0.0]})
    reply = _run("sprinkler_control", action="run")
    assert reply["success"] is True and reply["confirmed"] is False
    assert "zone 2 for 5 minutes (not yet confirmed)" in reply["message"]


@pytest.mark.parametrize("attrs", [{"zoneMaxDurations": [0, 5, 5, 5]},
                                   {"zoneEnableList": [False, True, True, True]}])
def test_a_zone_switched_off_in_the_settings_takes_no_minutes(house, attrs):  # noqa: F811
    _idle(house, **attrs)
    reply = _run("sprinkler_control", action="run", schedule=[10, 0, 0, 0])
    assert reply["success"] is False and house.sent == []
    assert "zone 1 is switched off in the device's settings" in reply["error"]
    assert _run("sprinkler_control", action="run", schedule=[0, 5, 0, 0])["success"] is True


@pytest.mark.parametrize("attrs, example", [
    ({}, "[10, 0, 0, 0]"), ({"zoneMaxDurations": [5, 5, 5, 5]}, "[5, 0, 0, 0]"),
    ({"zoneMaxDurations": [0, 2.5, 30, 30]}, "[0, 2.5, 0, 0]"),
    ({"zoneMaxDurations": [60, 60, 60, 60], "zoneEnableList": [False, False, True, True]},
     "[0, 0, 10, 0]")])
def test_the_example_in_a_refusal_would_be_taken(house, attrs, example):  # noqa: F811
    _idle(house, **attrs)
    assert example in _run("sprinkler_control", action="run", schedule=[])["error"]
    assert _run("sprinkler_control", action="run", schedule=json.loads(example))["success"] is True


def test_a_sprinkler_with_every_zone_off_says_so(house):  # noqa: F811
    _idle(house, zoneMaxDurations=[0, 0, 0, 0])
    error = _run("sprinkler_control", action="run", schedule=[])["error"]
    assert "Every zone of 'Test Thing' is switched off" in error and "[" not in error


def test_one_minute_is_not_minutes(house):  # noqa: F811
    _idle(house)
    reply = _run("sprinkler_control", action="run", schedule=[1, 0, 0, 0])
    assert "run, 1 minute in all" in reply["message"]


@pytest.fixture()
def held():
    """The confirm step holds every command to the device."""
    runtime_config.configure(confirm_step_enabled=True, confirm_devices=str(DEV_ID))
    yield
    runtime_config.configure(confirm_step_enabled=True, confirm_devices="")


@pytest.mark.parametrize("schedule, refused", [
    ([5], "Got 1"), ([0, 0, 0, 0], "every zone has 0"), ([5, 0, 0, 0], None), (None, None)])
def test_a_bad_schedule_is_refused_before_anyone_is_asked_to_confirm(house, tmp_path,  # noqa: F811
                                                                     held, schedule, refused):
    _idle(house)
    args = {} if schedule is None else {"schedule": schedule}
    reply = dispatch_tool(tmp_path, "sprinkler_control",
                          {"device": DEV_ID, "action": "run", **args}, **handlers())
    assert house.sent == []
    if refused:
        assert reply["success"] is False and refused in reply["error"], reply
    else:
        assert reply["confirmationRequired"] is True, reply


@pytest.mark.parametrize("longest", [None, [], "raises"])
def test_a_device_that_gives_no_longest_time_still_runs(house, longest):  # noqa: F811
    dev = house.holds(_make("sprinkler"))
    if longest == "raises":
        dev.__class__ = type("SprinklerDevice", (type(dev),), {
            "zoneMaxDurations": property(lambda self: (_ for _ in ()).throw(RuntimeError()))})
    else:
        dev.zoneMaxDurations = longest
    assert _run("sprinkler_control", action="run", schedule=[500, 0, 0, 0])["success"] is True


def test_a_schedule_sent_as_text_is_read(house, tmp_path):  # noqa: F811
    """A client that only sends text sends '[5, 0, 0, 0]'."""
    house.holds(_make("sprinkler"))
    dispatch_tool(tmp_path, "sprinkler_control",
                  {"device": DEV_ID, "action": "run", "schedule": "[5, 0, 0, 0]"}, **handlers())
    assert house.sent == [("sprinkler.run", (DEV_ID,), {"schedule": [5.0, 0.0, 0.0, 0.0]})]


# ── a sensor, and a lock's timer ─────────────────────────────────────────────

def test_a_sensor_that_cannot_be_switched_is_not_toggled(house):  # noqa: F811
    house.holds(SensorDevice(onState=False, supportsOnState=True, allowOnStateChange=False))
    reply = _run("device_control", action="toggle")
    assert reply["success"] is False and "sensor" in reply["error"] and house.sent == []
    target = confirm_gate.resolve_target(SimpleNamespace(), "device_control",
                                         {"device": DEV_ID, "action": "toggle"})
    assert target.refusal is not None


@pytest.mark.parametrize("action, command", [("on", "device.turnOn"), ("toggle", "device.toggle")])
def test_a_sensor_that_may_be_switched_says_what_that_changes(house, action, command):  # noqa: F811
    house.holds(SensorDevice(onState=False, supportsOnState=True, allowOnStateChange=True))
    _acts(house, command, {"onState": True})
    reply = _run("device_control", action=action)
    assert reply["confirmed"] is True and len(house.sent) == 1
    assert "only the state Indigo shows for it is changed" in reply["note"]


@pytest.mark.parametrize("args, said", [
    ({"action": "on", "duration": 60}, "unlock it"), ({"action": "off", "delay": 60}, "unlock it"),
    ({"action": "off", "duration": 60}, "lock it")])
def test_a_locks_timer_is_told_in_a_locks_words(house, monkeypatch, args, said):  # noqa: F811
    monkeypatch.setattr(timed_commands, "RECORD", type(timed_commands.RECORD)())
    house.holds(_make("lock"))
    note = _run("device_control", **args)["note"]
    assert said in note and "turn it" not in note
    later = _run("lock_control", action="lock")["note"]
    assert f"will still {said}" in later and "turn it" not in later


def test_a_bad_schedule_for_a_lamp_is_told_it_is_no_sprinkler(house, tmp_path):  # noqa: F811
    house.holds(_make("dimmer"))
    reply = dispatch_tool(tmp_path, "sprinkler_control",
                          {"device": DEV_ID, "action": "run", "schedule": [0]}, **handlers())
    assert "is not a sprinkler" in reply["error"] and house.sent == []


# ── a lock ───────────────────────────────────────────────────────────────────

NOT_LOCKS = {"dimmer": lambda: _make("dimmer"), "thermostat": lambda: _make("thermostat"),
             "sprinkler": lambda: _make("sprinkler"), "speed": lambda: _make("speed"),
             "sensor": lambda: SensorDevice(onState=True, supportsOnState=True,
                                            allowOnStateChange=True),
             "custom, no on or off": lambda: Device(supportsOnState=False)}


@pytest.mark.parametrize("action", ["lock", "unlock"])
@pytest.mark.parametrize("kind", NOT_LOCKS)
def test_what_cannot_be_a_lock_is_refused_by_the_tool_and_before_the_confirm(
        house, tmp_path, held, kind, action):  # noqa: F811
    house.holds(NOT_LOCKS[kind]())
    for reply in (_run("lock_control", action=action),
                  dispatch_tool(tmp_path, "lock_control", {"device": DEV_ID, "action": action},
                                **handlers())):
        assert reply["success"] is False and "is not a lock" in reply["error"], reply
        assert "Nothing was sent" in reply["error"] and "confirmationRequired" not in reply
    assert house.sent == []


@pytest.mark.parametrize("make", [
    lambda: _make("relay"), lambda: Device(supportsOnState=True, onState=False),
    lambda: Device(supportsOnState=None), lambda: RelayDevice(onState=False),
    lambda: Device(supportsOnState=False, ownerProps={"IsLockSubType": True})],
    ids=["relay", "custom with on and off", "does not say", "relay, no flag", "says it is"])
def test_a_device_that_may_be_a_lock_is_sent_the_command(house, make):  # noqa: F811
    house.holds(make())
    assert _run("lock_control", action="lock")["success"] is True
    assert [command for command, _args, _kwargs in house.sent] == ["device.lock"]


# ── Z-Wave commands ──────────────────────────────────────────────────────────

ZWAVE_CALLS = [
    {"action": "start_optimize", "device_id": DEV_ID},
    {"action": "set_config_parameter", "device_id": DEV_ID, "param_index": 1, "param_size": 1,
     "param_value": 2}]


@pytest.fixture()
def zwave(house, monkeypatch):  # noqa: F811
    from test_command_checks import Commands
    monkeypatch.setattr(house.ind, "zwave", Commands("zwave", house.sent), raising=False)

    def _call(args, **attrs):
        dev = house.holds(_make("relay"))
        dev.address = "12"
        for key, value in attrs.items():
            setattr(dev, key, value)
        ctx = SimpleNamespace(logger=logging.getLogger("t"), plugin=None, **handlers())
        return call_tool(ctx, "zwave", **args), house.sent
    return _call


@pytest.mark.parametrize("args", ZWAVE_CALLS, ids=lambda a: a["action"])
@pytest.mark.parametrize("attrs, said", [
    ({"protocol": "Plugin"}, "not one of Indigo's own Z-Wave devices"),
    ({"protocol": "indigo.kProtocol.Insteon"}, "not one of Indigo's own Z-Wave devices"),
    ({"protocol": "ZWave", "enabled": False}, "is disabled in Indigo")])
def test_a_zwave_command_that_would_go_nowhere_is_refused(zwave, args, attrs, said):
    reply, sent = zwave(args, **attrs)
    assert reply["success"] is False and said in reply["error"] and sent == []


@pytest.mark.parametrize("args", ZWAVE_CALLS, ids=lambda a: a["action"])
@pytest.mark.parametrize("attrs", [{"protocol": "ZWave"}, {"protocol": "indigo.kProtocol.ZWave"},
                                   {}])
def test_a_zwave_device_is_sent_it(zwave, args, attrs):
    _reply, sent = zwave(args, **attrs)
    assert len(sent) == 1


@pytest.mark.parametrize("args", ZWAVE_CALLS, ids=lambda a: a["action"])
def test_a_device_that_gives_no_protocol_is_sent_it(zwave, house, args):  # noqa: F811
    house.patch.setattr(house.ind, "kProtocol", SimpleNamespace(ZWave=3, Insteon=1),
                        raising=False)
    _reply, sent = zwave(args)
    assert len(sent) == 1


@pytest.mark.parametrize("number, goes", [(3, True), (1, False)])
def test_a_protocol_given_as_a_number_is_compared_with_indigos_own(zwave, house, number,  # noqa: F811
                                                                   goes):
    house.patch.setattr(house.ind, "kProtocol", SimpleNamespace(ZWave=3, Insteon=1),
                        raising=False)
    _reply, sent = zwave(ZWAVE_CALLS[0], protocol=number)
    assert bool(sent) is goes


# ── a variable ───────────────────────────────────────────────────────────────

class _Variables(dict):
    folders = ()


@pytest.fixture()
def variables(monkeypatch):
    import indigo
    from mcp_server.adapters.indigo_data_provider import IndigoDataProvider
    from mcp_server.tools.variable_control import VariableControlHandler
    held = _Variables({5: SimpleNamespace(id=5, name="Level", value="1", readOnly=False)})

    def _update(vid, value):
        held[vid] = SimpleNamespace(id=vid, name="Level", value=value, readOnly=False)

    def _create(name, value, folder):
        if name == "Level":
            raise ValueError("NameNotUniqueError -- an object with that name already exists")
        held[6] = SimpleNamespace(id=6, name=name, value=value, folderId=folder, readOnly=False)
        return held[6]
    monkeypatch.setattr(indigo, "variables", held, raising=False)
    monkeypatch.setattr(indigo, "variable",
                        SimpleNamespace(updateValue=_update, create=_create), raising=False)
    logger = logging.getLogger("test-command-arguments")
    provider = IndigoDataProvider(logger=logger)
    return held, SimpleNamespace(
        logger=logger, data_provider=provider,
        variable_control_handler=VariableControlHandler(provider, logger=logger))


@pytest.mark.parametrize("value", [{"on": True, "room": "Caf\u00e9", "n": None}, ["a", 1, False],
                                   {}, []])
def test_a_list_or_an_object_is_stored_as_json(variables, value):
    held, ctx = variables
    for tool, args, vid in (("variable_update", {"variable_id": 5}, 5),
                            ("variable_create", {"name": "Fresh"}, 6)):
        reply = call_tool(ctx, tool, value=value, **args)
        assert json.loads(held[vid].value) == value and "JSON text" in reply["note"]
    assert "\\u" not in held[5].value


@pytest.mark.parametrize("value, stored", [("x", "x"), (True, "true"), (None, ""), (2.5, "2.5")])
def test_other_values_are_stored_as_before_and_say_nothing(variables, value, stored):
    held, ctx = variables
    reply = call_tool(ctx, "variable_update", variable_id=5, value=value)
    assert held[5].value == stored and "note" not in reply


# ── a caller's mistake ───────────────────────────────────────────────────────

def _errors(caplog):
    return [r.getMessage() for r in caplog.records if r.levelno >= logging.ERROR]


@pytest.mark.parametrize("args, said", [
    ({"tool": "variable_update", "variable_id": 99, "value": "1"}, "search_entities"),
    ({"tool": "variable_create", "name": "Two words"}, "Two_words"),
    ({"tool": "variable_create", "name": "Level"}, "already"),
])
def test_a_mistake_with_a_variable_is_plain_and_not_an_error(variables, caplog, args, said):
    held, ctx = variables
    args = dict(args)
    with caplog.at_level(logging.DEBUG):
        reply = call_tool(ctx, args.pop("tool"), **args)
    assert reply["success"] is False and said in reply["error"], reply
    assert "Error" not in reply["error"] and "--" not in reply["error"]
    assert not _errors(caplog) and set(held) == {5}


@pytest.mark.parametrize("method, args", [
    ("device_toggle", (999,)), ("rename_device", (999, "x")), ("sprinkler_run", (999, [1])),
    ("beep_device", (999,)), ("ping_device", (999,)), ("zwave_start_network_optimize", (999,)),
    ("variable_delete", (999,)),
])
def test_an_id_that_does_not_exist_is_plain_and_not_an_error(house, caplog, method, args):  # noqa: F811
    ext = handlers()["extended_tools_handler"]
    for name in ("devices", "variables"):
        house.patch.setattr(house.ind, name, _Empty(), raising=False)
    with caplog.at_level(logging.DEBUG):
        reply = getattr(ext, method)(*args)
    assert reply["success"] is False and "999" in reply["error"], reply
    assert "search_entities" in reply["error"] and "KeyError" not in reply["error"]
    assert not _errors(caplog)


@pytest.mark.parametrize("tool, args", [
    ("device_control", {"action": "on"}), ("lock_control", {"action": "lock"}),
    ("thermostat_control", {"heat_setpoint": 20}), ("speed_control", {"level": 50}),
    ("sprinkler_control", {"action": "stop"}), ("get_device_by_id", {}),
    ("duplicate", {"kind": "device"}), ("who_controls", {})])
def test_an_id_that_is_no_devices_is_answered_the_same_by_every_tool(
        house, tmp_path, tool, args):  # noqa: F811
    """Through the dispatcher, where the confirm step looks the device up first."""
    from mcp_server.tools.automation_detail.device_control_map import DeviceControlMap
    house.holds(_make("relay"))
    arg = {"get_device_by_id": "device_id", "duplicate": "id"}.get(tool, "device")
    cmap = object.__new__(DeviceControlMap)
    cmap.detail = SimpleNamespace(_lookup_name=lambda kind, oid: None)
    reply = dispatch_tool(tmp_path, tool, {arg: 999, **args}, device_control_map=cmap,
                          **handlers())
    assert reply["error"] == "No device has id 999. search_entities finds the right one."


@pytest.mark.parametrize("bent", [DEV_ID + 0.5, f"+{DEV_ID}", f"{DEV_ID}.0", True, None])
def test_a_bent_id_is_never_cut_to_another_devices(house, bent):  # noqa: F811
    house.holds(_make("relay"))
    provider = handlers()["data_provider"]
    for send in (provider.turn_on_device, provider.request_status_update):
        reply = send(bent)
        assert reply["success"] is False and "must be a numeric id" in reply["error"], reply
    assert house.sent == []


def test_an_id_that_is_no_variables_or_groups_says_what_to_do_next(variables, monkeypatch):
    import indigo
    _held, ctx = variables
    monkeypatch.setattr(indigo, "actionGroups", _Empty(), raising=False)
    for error in (call_tool(ctx, "get_variable_by_id", variable_id=99)["error"],
                  call_tool(ctx, "variable_update", variable_id=99, value="1")["error"],
                  ctx.data_provider.execute_action_group(99)["error"]):
        assert "has id 99. search_entities finds" in error, error


@pytest.mark.parametrize("kind", ["trigger", "schedule", "action group"])
def test_an_automation_id_that_is_nothing_says_what_to_do_next(kind):
    from mcp_server.common import names
    _obj, why = names.resolve(_Empty(), 99, kind)
    assert f"No {kind} has id 99" in why and "search_entities finds the right one" in why


@pytest.mark.parametrize("said, answer", [
    ("ElementNotFoundError -- could not find trigger with element ID 4711",
     "Nothing in Indigo has the id or name 4711. search_entities"),
    ("plugin does not define method actionControlSensor", "does not define actionControlSensor"),
])
def test_indigos_own_refusals_are_put_plainly_and_are_not_errors(house, caplog,  # noqa: F811
                                                                 said, answer):
    house.holds(_make("relay"))

    def _refuses(*_args, **_kwargs):
        raise ValueError(said)
    house.patch.setattr(house.ind.device, "beep", _refuses, raising=False)
    with caplog.at_level(logging.DEBUG):
        reply = _run("device_control", action="beep")
    assert reply["success"] is False and answer in reply["error"], reply
    assert not _errors(caplog)


class _Empty(dict):
    def __missing__(self, key):          # as Indigo words it (measured on 2026.1)
        raise KeyError(f"key id {key} not found in database")


def test_the_wrong_kind_of_device_is_plain_and_not_an_error(house, caplog):  # noqa: F811
    house.holds(_make("relay"))
    with caplog.at_level(logging.DEBUG):
        reply = _run("sprinkler_control", action="stop")
    assert "'Test Thing' is not a sprinkler" in reply["error"] and house.sent == []
    assert not _errors(caplog)


def test_a_command_that_fails_in_indigo_is_still_an_error(house, caplog):  # noqa: F811
    house.holds(_make("relay"))

    def _fails(*_args, **_kwargs):
        raise RuntimeError("the server went away")
    house.patch.setattr(house.ind.device, "turnOn", _fails, raising=False)
    with caplog.at_level(logging.DEBUG):
        reply = _run("device_control", action="on")
    assert reply["success"] is False and "the server went away" in reply["error"]
    assert len(_errors(caplog)) == 1
