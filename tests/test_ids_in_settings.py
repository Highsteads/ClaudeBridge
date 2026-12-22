#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_ids_in_settings.py
# Description: Ids wherever a setting keeps them: behind Indigo's own virtual
#              devices, in lists held as text, JSON text, dictionary keys and
#              %%d:..%% / %%v:..%% substitutions. The confirm step follows what
#              is acted on; who_controls and find_automation_references also
#              report what is only quoted.
# Author:      CliveS & Claude Opus 5.6
# Date:        22-12-2026
# Version:     1.0

import datetime
from types import SimpleNamespace

import pytest

import test_confirm_gate as house
import test_device_control_map as control_map
from conftest import FakeIndigoDict, FakeIndigoList
from mcp_server import runtime_config
from mcp_server.adapters.indidb.parser import parse_indidb
from mcp_server.adapters.indidb.reverse_index import build_reverse_index
from mcp_server.common import id_text
from mcp_server.security import confirm_gate
from mcp_server.tools.automation_detail import automation_detail_handler as adh
from test_confirm_gate import _call, _dev, _handler, _held, _payload, _steps
from test_indidb_adapter import DEV_LAMP, DEV_SENSOR, SYNTHETIC_DB, TRIG_MOTION, VAR_MODE

rig = control_map.rig
fake_indigo = house.fake_indigo

VIRTUAL = "com.perceptiveautomation.indigoplugin.devicecollection"
LOCK, FIRE, LAMP = 100000101, 100000103, 100000104
GARAGE_GROUP, LAMP_GROUP, SCRIPT_GROUP = 100000201, 100000202, 100000204
FRONT = 100000501
WRITE_KEY = {"tokens": {"key-w": {"name": "phone", "scopes": ["read", "write"]}}}


@pytest.fixture()
def add(fake_indigo, monkeypatch):
    """Put a device in the house. Its settings go where the owner's settings
    are, as Indigo's own containers, unless `plain` says otherwise."""
    def _add(did, name, plugin=VIRTUAL, cls=house.RelayDevice, plain=False, **settings):
        dev = _dev(cls, did, name, plugin=plugin)
        dev.ownerProps = settings if plain else FakeIndigoDict(settings)
        dev.ownerProps = _with_get(dev.ownerProps)
        monkeypatch.setitem(fake_indigo.devices, did, dev)
        return dev
    return _add


class _Settings(FakeIndigoDict):
    def get(self, key, default=None):
        return self._d.get(key, default)

    def values(self):
        return self._d.values()


def _with_get(props):
    return props if isinstance(props, dict) else _Settings(props._d)


@pytest.fixture()
def structure(monkeypatch):
    """Give an action group (known to the house or not) these steps."""
    def _set(gid, *steps, name=None, kind="action_group"):
        monkeypatch.setitem(house.STRUCTURES, (kind, gid), _steps(*steps))
        if name:
            monkeypatch.setitem(house.GROUPS, gid, SimpleNamespace(id=gid, name=name))
    return _set


def _switch(h, did, action="on", key="key-a", **extra):
    return _call(h, "device_control", {"device": did, "action": action, **extra}, key=key)


def _ran(resp):
    return "result" in resp and not resp["result"]["isError"] and not _held(resp)


# ── Indigo's virtual devices, switched directly ──────────────────────────────

def test_a_virtual_device_that_runs_a_held_action_group_is_held(tmp_path, add):
    add(FRONT, "Side Door Opener", onActionGroup=str(SCRIPT_GROUP),
        offActionGroup=str(LAMP_GROUP))
    h = _handler(tmp_path)
    resp = _switch(h, FRONT)
    assert _held(resp), resp
    body = _payload(resp)
    assert body["reason"].startswith("it runs the action group 'Scripted', which runs a script")
    assert body["object"] == "Side Door Opener" and body["acts_on"] == ["a script", "Hall Lamp"]
    assert h.calls == []
    assert _ran(_call(h, "confirm", {"token": body["token"]}))
    assert [c[0] for c in h.calls] == ["turn_on"]


@pytest.mark.parametrize("action,held", [
    ("on", False), ("off", False), ("toggle", True), ("status_request", False),
    ("beep", False), ("ping", False)])
def test_only_the_group_the_action_names_is_followed(tmp_path, add, action, held):
    add(FRONT, "Virtual", onActionGroup=str(LAMP_GROUP), offActionGroup=str(LAMP_GROUP),
        toggleActionGroup=str(GARAGE_GROUP), statusRequestActionGroup="")
    assert _held(_switch(_handler(tmp_path), FRONT, action)) is held


def test_an_action_that_names_no_group_follows_them_all(tmp_path, add):
    add(FRONT, "Virtual", onActionGroup=str(LAMP_GROUP), offActionGroup=str(GARAGE_GROUP))
    h = _handler(tmp_path)
    assert _held(_switch(h, FRONT, "brightness", value=40))
    assert _held(_call(h, "execute_device_action", {
        "device_id": FRONT, "plugin_id": "com.example.x", "action_type_id": "doIt"}))


def test_a_toggle_with_no_group_of_its_own_is_judged_as_on_and_off(tmp_path, add):
    add(FRONT, "Virtual", onActionGroup=str(LAMP_GROUP), offActionGroup=str(GARAGE_GROUP),
        toggleActionGroup="")
    assert _held(_switch(_handler(tmp_path), FRONT, "toggle"))


@pytest.mark.parametrize("ticked,toggles,held", [
    (True, LAMP_GROUP, False), ("true", LAMP_GROUP, False), (True, GARAGE_GROUP, True),
    (False, LAMP_GROUP, True), ("false", LAMP_GROUP, True), (None, LAMP_GROUP, True),
    (True, "", True)])
def test_a_toggle_group_stands_alone_only_while_its_box_is_ticked(tmp_path, add, ticked,
                                                                  toggles, held):
    # A group chosen once can stay in the settings after "Supports Toggle" is
    # unticked; the toggle then turns the device on or off.
    box = {} if ticked is None else {"doToggle": ticked}
    add(FRONT, "Virtual", onActionGroup=str(LAMP_GROUP if held is False else GARAGE_GROUP),
        offActionGroup=str(LAMP_GROUP), toggleActionGroup=str(toggles), **box)
    assert _held(_switch(_handler(tmp_path), FRONT, "toggle")) is held


# ── A virtual sensor's script, and the plugin's own actions ──────────────────

def _plugin_action(h, did, action, plugin_id=None):
    args = {"device_id": did, "action_type_id": action}
    return _call(h, "execute_device_action",
                 {**args, "plugin_id": plugin_id} if plugin_id else args)


@pytest.mark.parametrize("settings", [
    {"scriptFile": "average.py"},
    {"scriptFile": "", "useCustomFileLocation": True, "customFileLocation": "/tmp/x.py"}])
def test_a_virtual_sensors_script_is_held_like_any_script(tmp_path, add, structure, settings):
    add(FRONT, "Average", **settings)
    h = _handler(tmp_path)
    body = _payload(_switch(h, FRONT, "status_request"))
    assert body["reason"] == confirm_gate.RUNS_A_SCRIPT and body["acts_on"] == ["a script"]
    assert _held(_plugin_action(h, FRONT, "updateVirtualSensor", VIRTUAL))
    assert not _held(_switch(h, FRONT, "ping")) and not _held(_switch(h, FRONT, "beep"))
    # The same request and the same update kept in an action group.
    for step in ({"Class": 1, "DeviceAction": 11, "DeviceID": FRONT},
                 {"Class": 999, "PluginID": VIRTUAL, "TypeIdPlugin": "updateVirtualSensor",
                  "DeviceID": FRONT}):
        structure(LAMP_GROUP, step)
        held = _payload(_call(h, "action_execute_group", {"action_group_id": LAMP_GROUP}))
        assert "'Average', which runs a script" in held["reason"], step
        assert held["acts_on"] == ["Average", "a script"], step


def test_a_virtual_sensor_with_no_script_chosen_runs_at_once(tmp_path, add):
    add(FRONT, "Average", scriptFile=" ", customFileLocation="", SupportsOnState=True)
    assert _ran(_switch(_handler(tmp_path), FRONT, "status_request"))


@pytest.mark.parametrize("action,plugin_id,held", [
    ("setVirtualDeviceState", VIRTUAL, False), ("setVirtualDeviceState", None, False),
    ("updateSnapshot", VIRTUAL, False), ("somethingNew", VIRTUAL, True),
    ("setVirtualDeviceState", "com.example.x", True)])
def test_the_plugins_own_actions_that_only_write_states_are_not_held(
        tmp_path, add, structure, action, plugin_id, held):
    add(FRONT, "Virtual", onActionGroup=str(GARAGE_GROUP), deviceList=[LOCK])
    h = _handler(tmp_path)
    assert _held(_plugin_action(h, FRONT, action, plugin_id)) is held
    structure(LAMP_GROUP, {"Class": 999, "PluginID": plugin_id or VIRTUAL,
                           "TypeIdPlugin": action, "DeviceID": FRONT})
    assert _held(_call(h, "action_execute_group", {"action_group_id": LAMP_GROUP})) is held


@pytest.mark.parametrize("said,held", [
    ("Virtual Devices", False), ("virtual devices", False), ("Example", True)])
def test_a_plugin_given_by_name_is_judged_by_its_id(tmp_path, add, said, held):
    """The confirm step and the tool must mean the same plugin, or a name
    would be judged as one plugin and sent to another."""
    add(FRONT, "Virtual", onActionGroup=str(GARAGE_GROUP), deviceList=[LOCK])
    h = _handler(tmp_path)
    assert _held(_plugin_action(h, FRONT, "setVirtualDeviceState", said)) is held
    if not held:
        name, args, kwargs = h.calls[-1]
        assert name == "execute_device_action" and VIRTUAL in (*args, *kwargs.values())


def test_a_plugin_name_that_two_share_is_refused_before_the_confirm_step(tmp_path, monkeypatch):
    h = _handler(tmp_path)
    monkeypatch.setattr(type(h.plugin_control_handler), "_scan_plugins", staticmethod(
        lambda include_disabled: [{"id": "com.example.a", "name": "Gate"},
                                  {"id": "com.example.b", "name": "gate"}]))
    body = _payload(_call(h, "execute_device_action", {"plugin_id": "GATE", "action_type_id": "go"}))
    assert body["success"] is False and "confirmationRequired" not in body
    assert "com.example.a" in body["error"] and "com.example.b" in body["error"]


def test_a_listed_virtual_device_is_held_for_a_state_only_action_too(tmp_path, add):
    add(FRONT, "Virtual", onActionGroup=str(LAMP_GROUP))
    runtime_config.configure(confirm_step_enabled=True, confirm_devices=str(FRONT))
    assert _held(_plugin_action(_handler(tmp_path), FRONT, "setVirtualDeviceState", VIRTUAL))


# ── On for a while, then off ─────────────────────────────────────────────────

@pytest.mark.parametrize("action,other", [("on", "offActionGroup"), ("off", "onActionGroup")])
@pytest.mark.parametrize("key", ["key-a", "key-w"])
def test_a_timed_switch_is_judged_by_both_groups(tmp_path, add, action, other, key):
    first = "onActionGroup" if action == "on" else "offActionGroup"
    add(FRONT, "Timed", **{first: str(LAMP_GROUP), other: str(GARAGE_GROUP),
                           "statusRequestActionGroup": str(SCRIPT_GROUP)})
    scopes = {"tokens": {**WRITE_KEY["tokens"],
                         "key-a": {"name": "laptop", "scopes": ["read", "write", "admin"]}}}
    h = _handler(tmp_path, scopes=scopes)
    assert _ran(_switch(h, FRONT, action, key=key))
    assert _ran(_switch(h, FRONT, action, key=key, duration=0))
    assert _ran(_switch(h, FRONT, action, key=key, delay=5))
    h.calls.clear()
    body = _payload(_switch(h, FRONT, action, key=key, duration=1))
    assert body["reason"].startswith("it runs the action group 'Open Garage'")
    assert sorted(body["acts_on"]) == ["Garage Opener", "Hall Lamp"]      # not the status group
    assert h.calls == []


def test_a_timed_switch_of_harmless_groups_runs_at_once(tmp_path, add):
    add(FRONT, "Timed", onActionGroup=str(LAMP_GROUP), offActionGroup=str(LAMP_GROUP),
        toggleActionGroup=str(GARAGE_GROUP))
    assert _ran(_switch(_handler(tmp_path), FRONT, "on", duration=60))


def test_a_timed_switch_that_may_reach_a_lock_needs_admin(tmp_path, add):
    # Its off names no group, so what else its settings name is looked at.
    add(FRONT, "Timed", onActionGroup=str(LAMP_GROUP), offActionGroup="", other=str(LOCK))
    h = _handler(tmp_path, scopes=WRITE_KEY)
    assert _ran(_switch(h, FRONT, "on", key="key-w"))
    assert _switch(h, FRONT, "on", key="key-w", duration=1)["error"]["code"] == -32099


@pytest.mark.parametrize("code,reverts,held", [
    (4, True, True), (4, "true", True), (4, 1, True), (4, False, False), (4, "false", False),
    (4, 0, False), (4, None, False), (5, True, True), (6, True, True), (6, False, False)])
def test_a_step_that_reverts_by_itself_is_judged_by_both_groups(tmp_path, add, structure,
                                                                code, reverts, held):
    safe, risky = (("offActionGroup", "onActionGroup") if code == 5
                   else ("onActionGroup", "offActionGroup"))
    add(FRONT, "Timed", doToggle=True, toggleActionGroup=str(LAMP_GROUP),
        **{safe: str(LAMP_GROUP), risky: str(GARAGE_GROUP)})
    structure(FRONT + 100, {"Class": 1, "DeviceAction": code, "DeviceID": FRONT,
                            "AutoComplement": reverts, "ComplementCountdown": 5}, name="Step")
    resp = _call(_handler(tmp_path), "action_execute_group", {"action_group_id": FRONT + 100})
    assert _held(resp) is held
    if held:
        assert "Garage Opener" in _payload(resp)["acts_on"]


def test_a_status_request_is_held_only_for_the_group_it_runs(tmp_path, add):
    add(FRONT, "Asks", statusRequestActionGroup=str(SCRIPT_GROUP),
        onActionGroup=str(LAMP_GROUP))
    add(FRONT + 1, "Group", deviceList=[str(FIRE)])
    add(FRONT + 2, "Asks another", deviceList=[str(FRONT)])
    h = _handler(tmp_path)
    assert _payload(_switch(h, FRONT + 2, "status_request"))["reason"].startswith(
        "it asks 'Asks' for its status, which runs the action group 'Scripted', which runs")
    assert _held(_switch(h, FRONT, "status_request"))
    assert _ran(_switch(h, FRONT + 1, "status_request"))       # its members are only asked
    assert _ran(_switch(h, FIRE, "status_request"))            # never held for what it is


def test_a_status_group_left_behind_by_an_unticked_box_still_holds(tmp_path, add):
    # Whether Indigo still runs it is not known, so it is held.
    add(FRONT, "Asks", onActionGroup=str(LAMP_GROUP), offActionGroup=str(LAMP_GROUP),
        supportsStatusRequest=False, statusRequestActionGroup=str(SCRIPT_GROUP))
    assert _held(_switch(_handler(tmp_path), FRONT, "status_request"))


@pytest.mark.parametrize("members", [
    [str(LAMP), str(FIRE)], FakeIndigoList([str(FIRE)]), f"{LAMP},{FIRE}", f'["{FIRE}"]'])
def test_a_device_group_with_a_listed_member_is_held(tmp_path, add, members):
    add(FRONT, "Downstairs", deviceList=members)
    body = _payload(_switch(_handler(tmp_path), FRONT, "off"))
    assert body["reason"] == ("it switches 'Fire Plug' (device is on Claude Bridge's "
                              "confirm list)")


@pytest.mark.parametrize("place", ["sprinkler1", "sprinkler2", "sprinkler3", "sprinkler4"])
def test_a_sprinkler_group_is_held_for_its_member(tmp_path, add, place):
    add(FRONT, "Garden", **{"sprinkler1": "0", place: str(FIRE)})
    # An id in any setting would hold the run below, so the member settings are
    # also read by themselves, as a status request reads them.
    refs = confirm_gate._virtual_refs(confirm_gate.indigo.devices[FRONT], "status_request")
    assert refs == [("device", FIRE)]
    assert _held(_call(_handler(tmp_path), "sprinkler_control",
                       {"device": FRONT, "action": "run"}))


def test_harmless_virtual_devices_run_at_once(tmp_path, add):
    add(FRONT, "Virtual Lamp", onActionGroup=str(LAMP_GROUP), offActionGroup=str(LAMP_GROUP),
        statusVariable=str(FIRE))                    # a variable's id, whatever else has it
    add(FRONT + 1, "Lamps", deviceList=[str(LAMP)], deviceListDict=f"{{'{LAMP}': 100}}")
    h = _handler(tmp_path)
    assert _ran(_switch(h, FRONT)) and _ran(_switch(h, FRONT + 1, "toggle"))
    assert _ran(_switch(h, FRONT, "brightness", value=5))


def test_an_id_in_a_setting_not_known_is_followed_unless_the_action_has_a_group(tmp_path,
                                                                                add):
    add(FRONT, "No group", onActionGroup="", offActionGroup=str(LAMP_GROUP),
        somethingNew=str(GARAGE_GROUP))
    h = _handler(tmp_path)
    assert _held(_switch(h, FRONT, "on"))
    assert _held(_switch(h, FRONT, "brightness", value=5))
    assert _ran(_switch(h, FRONT, "off"))


def test_another_tools_action_word_is_not_taken_for_device_controls(add):
    add(FRONT, "Virtual", onActionGroup=str(LAMP_GROUP), offActionGroup=str(GARAGE_GROUP))
    dev = confirm_gate.indigo.devices[FRONT]
    for tool in ("speed_control", "sprinkler_control", "thermostat_control",
                 "execute_device_action"):
        assert confirm_gate.check(tool, {"action": "on"}, confirm_gate.Target({}, obj=dev),
                                  house._read), tool


def test_settings_read_through_global_props_are_followed(tmp_path, add):
    dev = add(FRONT, "Virtual", plain=True)
    dev.globalProps = _Settings({VIRTUAL: _Settings({"onActionGroup": str(SCRIPT_GROUP)})})
    assert _held(_switch(_handler(tmp_path), FRONT))


@pytest.mark.parametrize("settings", [
    {}, {"onActionGroup": "%%v:777888999%%"}, {"onActionGroup": "none of them"},
    {"onActionGroup": -4}, {"deviceList": {"a": 1}}])
def test_settings_that_cannot_be_read_are_held(tmp_path, add, settings):
    add(FRONT, "Virtual", **settings)
    body = _payload(_switch(_handler(tmp_path), FRONT))
    assert "could not read what this virtual device" in body["reason"]


def test_only_the_virtual_devices_plugin_is_followed(tmp_path, add):
    add(FRONT, "Lookalike", plugin="com.example.other", onActionGroup=str(SCRIPT_GROUP))
    assert _ran(_switch(_handler(tmp_path), FRONT))


def test_virtual_devices_that_name_each_other_do_not_loop(tmp_path, add, structure):
    add(FRONT, "One", deviceList=[str(FRONT + 1)])
    add(FRONT + 1, "Two", deviceList=[str(FRONT)], offActionGroup=str(FRONT + 9))
    structure(FRONT + 9, {"Class": 1, "DeviceAction": 4, "DeviceID": FRONT}, name="Round")
    h = _handler(tmp_path)
    assert _ran(_switch(h, FRONT)) and _ran(_switch(h, FRONT + 1, "off"))


def test_virtual_devices_nested_too_deep_are_held(tmp_path, add):
    for n in range(8):
        add(FRONT + n, f"Level {n}", deviceList=[str(FRONT + n + 1)])
    add(FRONT + 8, "Bottom", deviceList=[str(LAMP)])
    assert "nested too deep" in _payload(_switch(_handler(tmp_path), FRONT))["reason"]


@pytest.mark.parametrize("enabled", [True, False])
def test_a_group_with_a_lock_in_it_needs_admin(tmp_path, add, enabled):
    add(FRONT, "All Doors", deviceList=[str(FRONT + 1)])
    add(FRONT + 1, "Inner", deviceList=[str(LOCK)])
    add(FRONT + 2, "Lamps", deviceList=[str(LAMP)])
    runtime_config.configure(confirm_step_enabled=enabled)
    h = _handler(tmp_path, scopes=WRITE_KEY)
    resp = _switch(h, FRONT, "off", key="key-w")
    assert resp["error"]["code"] == -32099 and h.calls == []
    assert "a group that has a lock in it" in resp["error"]["message"]
    assert _ran(_switch(h, FRONT + 2, "off", key="key-w"))


def test_an_unreadable_virtual_device_needs_admin(tmp_path, add):
    add(FRONT, "Virtual")
    add(FRONT + 1, "Holds it", deviceList=[str(FRONT), str(LAMP)])
    h = _handler(tmp_path, scopes=WRITE_KEY)
    for did in (FRONT, FRONT + 1):
        resp = _switch(h, did, key="key-w")
        assert "could not read this device's settings" in resp["error"]["message"]


def test_a_virtual_device_whose_own_lock_setting_cannot_be_read_needs_admin(tmp_path, add):
    class NoGet(_Settings):
        def get(self, key, default=None):
            raise RuntimeError("no")
    dev = add(FRONT, "Lamps", deviceList=[str(LAMP)])
    dev.ownerProps = NoGet({"deviceList": [str(LAMP)]})
    resp = _switch(_handler(tmp_path, scopes=WRITE_KEY), FRONT, key="key-w")
    assert "could not read this device's settings" in resp["error"]["message"]


def test_two_virtual_devices_naming_each_other_do_not_need_admin(tmp_path, add):
    add(FRONT, "One", deviceList=[str(FRONT + 1)])
    add(FRONT + 1, "Two", deviceList=[str(FRONT)])
    assert _ran(_switch(_handler(tmp_path, scopes=WRITE_KEY), FRONT, key="key-w"))


def test_a_torn_database_holds_a_virtual_device_and_not_a_lamp(tmp_path, add):
    add(FRONT, "Virtual Lamp", onActionGroup=str(LAMP_GROUP))
    h = _handler(tmp_path)
    h.indidb_store.current_file_failing = lambda: True
    assert "not reading cleanly" in _payload(_switch(h, FRONT))["reason"]
    assert _ran(_switch(h, LAMP))


def test_a_copy_of_a_virtual_device_is_judged_by_what_it_runs(tmp_path, add):
    add(FRONT, "Opener", offActionGroup=str(GARAGE_GROUP))
    add(FRONT + 1, "Lamps", deviceList=[str(LAMP)])
    h = _handler(tmp_path)
    body = _payload(_call(h, "duplicate", {"kind": "device", "id": FRONT, "new_name": "B"}))
    assert body["reason"].startswith("switching the copy does what this device does: it runs "
                                     "the action group 'Open Garage', which acts on "
                                     "'Garage Opener'")
    assert _ran(_call(h, "duplicate", {"kind": "device", "id": FRONT + 1, "new_name": "C"}))


def test_a_torn_database_holds_the_copy_of_a_virtual_device(tmp_path, add):
    add(FRONT, "Virtual Lamp", onActionGroup=str(LAMP_GROUP))
    h = _handler(tmp_path)
    h.indidb_store.current_file_failing = lambda: True
    copy = {"kind": "device", "new_name": "B"}
    assert "not reading cleanly" in _payload(_call(h, "duplicate", {**copy, "id": FRONT}))["reason"]
    assert _ran(_call(h, "duplicate", {**copy, "id": LAMP}))


# ── Virtual devices and short ids inside automations ─────────────────────────

def test_a_step_that_switches_a_virtual_device_follows_the_action_it_takes(tmp_path, add,
                                                                         structure):
    add(FRONT, "Opener", onActionGroup=str(SCRIPT_GROUP), offActionGroup=str(LAMP_GROUP))
    h = _handler(tmp_path)
    structure(LAMP_GROUP + 700, {"Class": 1, "DeviceAction": 4, "DeviceID": FRONT}, name="On")
    structure(LAMP_GROUP + 701, {"Class": 1, "DeviceAction": 5, "DeviceID": FRONT}, name="Off")
    structure(LAMP_GROUP + 702, {"Class": 999, "DeviceID": FRONT}, name="Plugin")
    body = _payload(_call(h, "action_execute_group", {"action_group_id": LAMP_GROUP + 700}))
    assert body["reason"].startswith("it acts on 'Opener', which runs the action group "
                                     "'Scripted', which runs a script")
    assert body["acts_on"] == ["Opener", "a script", "Hall Lamp"]
    assert _ran(_call(h, "action_execute_group", {"action_group_id": LAMP_GROUP + 701}))
    assert _held(_call(h, "action_execute_group", {"action_group_id": LAMP_GROUP + 702}))


@pytest.mark.parametrize("cls,code,risky,held", [
    (1, 6, "toggleActionGroup", True), (1, 6, "onActionGroup", False),
    (1, 11, "statusRequestActionGroup", True), (1, 11, "onActionGroup", False),
    (9, 11, "statusRequestActionGroup", True), (9, 11, "onActionGroup", False),
    (9, 30, "onActionGroup", False), (1, 7, "offActionGroup", True)])
def test_each_kind_of_step_is_judged_by_the_group_it_runs(tmp_path, add, structure, cls, code,
                                                          risky, held):
    groups = {k: str(LAMP_GROUP) for k in ("onActionGroup", "offActionGroup",
                                           "toggleActionGroup", "statusRequestActionGroup")}
    add(FRONT, "Virtual", doToggle=True, **{**groups, risky: str(SCRIPT_GROUP)})
    structure(FRONT + 100, {"Class": cls, "DeviceAction": code, "DeviceID": FRONT}, name="S")
    assert _held(_call(_handler(tmp_path), "action_execute_group",
                       {"action_group_id": FRONT + 100})) is held


def test_an_action_group_named_in_a_stored_plugin_step_is_followed(tmp_path, structure):
    h = _handler(tmp_path)
    for gid, held in ((GARAGE_GROUP, True), (LAMP_GROUP, False)):
        structure(FRONT, {"Class": 999, "MetaProps": {"com.example.x": {"group": str(gid)}}},
                  name="Step")
        assert _held(_call(h, "action_execute_group", {"action_group_id": FRONT})) is held


@pytest.mark.parametrize("step", [
    {"Class": 1, "DeviceAction": 29, "DeviceID": 50123}, {"Class": 999, "DeviceID": 50123},
    {"Class": 100, "ActionGroupID": 777}])
def test_a_short_id_in_a_steps_own_field_is_followed(tmp_path, add, structure, step):
    add(50123, "Side Lock", plugin="", IsLockSubType=True)
    structure(777, {"ScriptSource": "pass"}, name="Short")
    structure(FRONT, step, name="Uses it")
    assert _held(_call(_handler(tmp_path), "action_execute_group", {"action_group_id": FRONT}))


def test_a_short_number_loose_in_a_steps_settings_is_not_an_id(tmp_path, add, structure):
    add(50123, "Side Lock", plugin="", IsLockSubType=True)
    structure(FRONT, {"Class": 999, "MetaProps": {"port": "50123", "n": 50123}}, name="Port")
    assert _ran(_call(_handler(tmp_path), "action_execute_group", {"action_group_id": FRONT}))


def test_an_unknown_device_step_is_not_excused_by_a_number_in_its_text(tmp_path, structure):
    structure(FRONT, {"Class": 1, "DeviceAction": 99, "Description": f"x{LAMP}"}, name="Odd")
    assert "does not recognise" in _payload(_call(
        _handler(tmp_path), "action_execute_group", {"action_group_id": FRONT}))["reason"]


# ── Ids in a plugin action's settings ────────────────────────────────────────

HOLDING_FORMS = [
    {"ids": f'["{LOCK}"]'}, {"ids": f"[{LOCK}]"}, {"ids": {str(LOCK): "on"}},
    {"ids": f"id:{LOCK}"}, {"ids": f"{LAMP};{LOCK}"}, {"ids": f"a|{LOCK}"},
    {"ids": f'{{"device": {LOCK}}}'}, {"text": f"%%d:{LOCK}"}, {"a": [{"b": float(LOCK)}]},
    {"text": f"%%d:{LOCK}:%%"},                                  # no state, so not a substitution
    {"ids": "".join(chr(0xFF10 + int(d)) for d in str(LOCK))}]     # int() reads these too


@pytest.mark.parametrize("props", HOLDING_FORMS)
def test_a_lock_named_in_any_form_holds_the_call_and_the_automation(tmp_path, structure,
                                                                    props):
    h = _handler(tmp_path)
    assert "its settings name 'Front Door Lock'" in _payload(_call(h, "execute_device_action", {
        "plugin_id": "com.example.x", "action_type_id": "go", "props": props}))["reason"]
    structure(FRONT, {"Class": 999, "MetaProps": {"com.example.x": props}}, name="Step")
    assert _held(_call(h, "action_execute_group", {"action_group_id": FRONT}))


def test_an_action_group_named_in_the_settings_is_followed(tmp_path):
    h = _handler(tmp_path)
    call = {"plugin_id": "com.example.x", "action_type_id": "go"}
    body = _payload(_call(h, "execute_device_action", {**call, "props": {
        "group": str(GARAGE_GROUP)}}))
    assert body["reason"].startswith("its settings name the action group 'Open Garage', "
                                     "which acts on 'Garage Opener'")
    assert body["object"] == "Open Garage"
    assert _ran(_call(h, "execute_device_action", {**call, "props": {
        "group": str(LAMP_GROUP)}}))


def test_an_id_that_is_a_device_and_an_action_group_is_judged_as_both(tmp_path, add):
    add(GARAGE_GROUP, "Harmless Lamp", plugin="")
    assert _held(_call(_handler(tmp_path), "execute_device_action", {
        "plugin_id": "com.example.x", "action_type_id": "go",
        "props": {"target": str(GARAGE_GROUP)}}))


@pytest.mark.parametrize("text", [
    f"The door is %%d:{LOCK}:onOffState%%", f"%%v:{LOCK}%% and %%d:{LOCK}:lockState.ui%%"])
def test_quoting_a_lock_in_a_message_holds_nothing(tmp_path, structure, text):
    h = _handler(tmp_path)
    assert _ran(_call(h, "execute_device_action", {
        "plugin_id": "com.example.x", "action_type_id": "send", "props": {"body": text}}))
    structure(FRONT, {"Class": 999, "MetaProps": {"x": {"body": text}}},
              {"Class": 201, "VarID": 777888999, "VarValue": text}, name="Message")
    assert _ran(_call(h, "action_execute_group", {"action_group_id": FRONT}))
    assert _held(_call(h, "execute_device_action", {
        "plugin_id": "com.example.x", "action_type_id": "send",
        "props": {"body": text, "device": str(LOCK)}}))


# ── Reading a value ──────────────────────────────────────────────────────────

def test_hits_say_the_kind_the_text_and_the_setting():
    value = FakeIndigoDict({"body": "pw=hunter2 %%d:123:a.ui%% %%v:777888999%% 1234567 12345",
                            "n": True, "when": 1.5, "111222333": None})
    hits = [(h.id, h.kind, h.text, h.where) for h in id_text.hits_in(value)]
    assert hits == [(123, "device", "%%d:123:a.ui%%", "body"),
                    (777888999, "variable", "%%v:777888999%%", "body"),
                    (1234567, None, "1234567", "body"), (111222333, None, "111222333", "")]
    assert id_text.ids_in(value) == [1234567, 111222333]


@pytest.mark.parametrize("value,ids", [
    ("123456789012", [123456789012]), ("1234567890123", []), ("000123", []),
    ("123%%v:5%%456", []), (b"a 123456789,", [123456789]), (bytearray(b"123456789"), [123456789])])
def test_which_numbers_in_text_are_ids(value, ids):
    assert id_text.ids_in(value) == ids


def test_a_value_that_cannot_be_read_raises():
    class Broken:
        def keys(self):
            raise RuntimeError("no")
    with pytest.raises(RuntimeError):
        id_text.ids_in({"a": Broken()})


@pytest.mark.parametrize("value,entity,kind,held", [
    ("%%v:111222333%%", 111222333, "variable", True),
    ("%%v:111222333%%", 111222333, "device", False),
    ("5, 777", 777, "device", True), ("port 1777", 777, "device", False),
    ("1112223334445", 111222333, "device", False), (True, 1, "device", False)])
def test_holds_id_goes_by_kind_and_size(value, entity, kind, held):
    assert id_text.holds_id(value, entity, kind) is held


# ── find_automation_references and who_controls ──────────────────────────────

AG_QUOTES = 232323232
AG_OTHER = 454545454


def _group(gid, body, condition='<Type type="integer">0</Type>'):
    return (f'<ActionGroup type="dict"><ID type="integer">{gid}</ID>'
            f'<Name type="string">Group {gid}</Name>'
            f'<Condition type="dict">{condition}</Condition>'
            f'<ActionSteps type="vector"><Action type="dict">{body}</Action></ActionSteps>'
            f'</ActionGroup>')


def _plugin_step(text):
    return (f'<Class type="integer">999</Class><MetaProps type="dict"><com.example.x type="dict">'
            f'<body type="string">{text}</body></com.example.x></MetaProps>')


def _index(tmp_path, *groups, db=SYNTHETIC_DB):
    path = tmp_path / "db.indiDb"
    path.write_text(db.replace("</ActionGroupList>", "".join(groups) + "</ActionGroupList>"),
                    encoding="utf-8")
    return build_reverse_index(parse_indidb(str(path)))


def _refs(index, kind, eid, container=AG_QUOTES):
    return [(r["role"], r.get("confidence"), r.get("detail")) for r in
            index.references_to(kind, eid) if r["id"] == container]


@pytest.mark.parametrize("step", [
    _plugin_step("It is {q}"),
    '<Class type="integer">201</Class><VarID type="integer">5</VarID>'
    '<VarValue type="string">{q}</VarValue>',
    '<Class type="integer">1</Class><Description type="string">Mail {q}</Description>',
    '<Class type="integer">300</Class><EmailBody type="string">{q}</EmailBody>'])
@pytest.mark.parametrize("quote,kind,eid", [
    (f"%%d:{DEV_SENSOR}:temperature%%", "device", DEV_SENSOR),
    (f"%%v:{VAR_MODE}%%", "variable", VAR_MODE)])
def test_a_substitution_in_a_step_is_a_likely_use(tmp_path, step, quote, kind, eid):
    index = _index(tmp_path, _group(AG_QUOTES, step.replace("{q}", quote)))
    (role, confidence, detail), = _refs(index, kind, eid)
    assert (role, confidence) == ("text_reference", "heuristic") and quote in detail


def test_a_substitution_goes_by_kind(tmp_path):
    index = _index(tmp_path, _group(AG_QUOTES, _plugin_step(f"%%v:{DEV_SENSOR}%%")))
    assert _refs(index, "device", DEV_SENSOR) == []


@pytest.mark.parametrize("text", [f"{DEV_SENSOR},999999999", f"[{DEV_SENSOR}, 5]",
                                  f"{{&quot;device&quot;: {DEV_SENSOR}}}", f"id:{DEV_SENSOR}"])
def test_an_id_in_a_list_or_json_text_is_found(tmp_path, text):
    index = _index(tmp_path, _group(AG_QUOTES, _plugin_step(text)))
    assert _refs(index, "device", DEV_SENSOR) == [
        ("plugin_config_reference", "heuristic", f"id {DEV_SENSOR} found in setting 'body'")]


def test_the_text_round_an_id_is_never_shown(tmp_path):
    index = _index(tmp_path, _group(AG_QUOTES, _plugin_step(
        f"{{&quot;password&quot;: &quot;hunter2&quot;, &quot;d&quot;: {DEV_SENSOR}}}")))
    assert "hunter2" not in str(_refs(index, "device", DEV_SENSOR))


def test_a_condition_value_and_a_trigger_value_are_read(tmp_path):
    condition = ('<Type type="integer">3</Type><VarID type="integer">5</VarID>'
                 f'<VarValue type="string">%%d:{DEV_SENSOR}:x%%</VarValue>')
    db = SYNTHETIC_DB.replace(
        "<DeviceStateSelector", f'<DeviceStateValue type="string">%%v:{VAR_MODE}%%'
        '</DeviceStateValue><DeviceStateSelector', 1)
    index = _index(tmp_path, _group(AG_QUOTES, "<Class type='integer'>1</Class>", condition),
                   db=db)
    assert _refs(index, "device", DEV_SENSOR)[0][0] == "text_reference"
    assert "text_reference" in [r[0] for r in _refs(index, "variable", VAR_MODE, TRIG_MOTION)]


def test_a_variable_triggers_compared_value_is_read(tmp_path):
    trigger = ('<Trigger type="dict"><ID type="integer">717171717</ID><Name type="string">V</Name>'
               f'<Class type="integer">502</Class><VarID type="integer">{VAR_MODE}</VarID>'
               f'<VarValue type="string">%%d:{DEV_SENSOR}:x%%</VarValue></Trigger>')
    index = _index(tmp_path, db=SYNTHETIC_DB.replace("</TriggerList>",
                                                     trigger + "</TriggerList>", 1))
    assert [r[:2] for r in _refs(index, "device", DEV_SENSOR, 717171717)] == [
        ("text_reference", "heuristic")]


def test_steps_after_one_that_is_not_decoded_are_still_read(tmp_path):
    index = _index(tmp_path, _group(
        AG_QUOTES, f'<Class type="integer">7</Class></Action><Action type="dict">'
                   f'<Class type="integer">1</Class><DeviceAction type="integer">4</DeviceAction>'
                   f'<DeviceID type="integer">{DEV_SENSOR}</DeviceID>'))
    assert [r[0] for r in _refs(index, "device", DEV_SENSOR)] == ["acts_on"]


def test_a_kind_of_step_or_trigger_not_decoded_still_uses_its_device(tmp_path):
    db = SYNTHETIC_DB.replace('<Class type="integer">501</Class>',
                              '<Class type="integer">555</Class>', 1)
    index = _index(tmp_path, _group(
        AG_QUOTES, f'<Class type="integer">7</Class><DeviceID type="integer">{DEV_SENSOR}'
                   f'</DeviceID>'), db=db)
    assert _refs(index, "device", DEV_SENSOR)[0][:2] == ("acts_on", "heuristic")
    assert ("watches", "heuristic") in [r[:2] for r in
                                        _refs(index, "device", DEV_SENSOR, TRIG_MOTION)]


def _use_db(cmap, group):
    """Put one more action group in the rig's database file."""
    path = cmap.store._db_path_supplier()
    with open(path, encoding="utf-8") as fh:
        text = fh.read()
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text.replace("</ActionGroupList>", group + "</ActionGroupList>"))


def _variables(monkeypatch, *values):
    held = house.Coll({vid: SimpleNamespace(id=vid, name=name, value=value, readOnly=False)
                       for vid, name, value in values})
    fake = SimpleNamespace(variables=held, variable=SimpleNamespace(
        getDependencies=lambda vid: {}))
    monkeypatch.setattr(adh, "indigo", fake, raising=False)
    return fake


def test_who_controls_never_calls_a_quoted_device_unused(rig, monkeypatch):
    cmap, _logs = rig
    monkeypatch.setattr(cmap.detail, "_lookup_name",
                        lambda kind, eid: "Porch" if eid == AG_OTHER else None)
    _variables(monkeypatch, (VAR_MODE, "lamps", f"5,{AG_OTHER}"))
    out = cmap.who_controls(AG_OTHER, include_scripts=False)
    assert out["controls"] == [] and out["quotes_it"] == [
        {"entity_type": "variable", "id": VAR_MODE, "name": "lamps",
         "role": "text_reference", "detail": f"id {AG_OTHER} found in its value",
         "confidence": "heuristic"}]
    assert "refers to" not in out["summary"]
    assert "1 automation or variable watches, checks or quotes it." in out["summary"]


def test_who_controls_lists_a_message_apart_from_what_switches(rig, monkeypatch):
    cmap, _logs = rig
    _variables(monkeypatch)
    _use_db(cmap, _group(AG_QUOTES, _plugin_step(f"Lamp: %%d:{DEV_LAMP}:onOffState%%")))
    out = cmap.who_controls(DEV_LAMP)
    assert [q["id"] for q in out["quotes_it"]] == [AG_QUOTES]
    assert AG_QUOTES not in [c["id"] for c in out["controls"]]


def test_find_references_reports_a_value_that_holds_the_id_and_never_the_value(rig,
                                                                             monkeypatch):
    cmap, _logs = rig
    _variables(monkeypatch, (VAR_MODE, "secret", f"hunter2 %%d:{DEV_SENSOR}:x%%"),
               (VAR_MODE + 1, "other", f"%%v:{DEV_SENSOR}%%"))
    out = cmap.detail.find_automation_references("device", DEV_SENSOR,
                                                 include_server_check=False,
                                                 include_scripts=False)
    held = [r for r in out["references"] if r["entity_type"] == "variable"]
    assert [(r["id"], r["source"]) for r in held] == [(VAR_MODE, "variable_value")]
    assert "hunter2" not in str(out)
    assert any("would break without it" in n for n in out["notes"])


def test_a_variable_is_not_a_use_of_itself_nor_listed_twice(rig, monkeypatch):
    cmap, _logs = rig
    fake = _variables(monkeypatch, (VAR_MODE, "mode", str(VAR_MODE)),
                      (VAR_MODE + 1, "holder", f"%%v:{VAR_MODE}%%"))
    held = adh.variables_holding(fake.variables, "variable", VAR_MODE)
    assert [v["name"] for v in held] == ["holder"]
    listed = [{"entity_type": "variable", "id": VAR_MODE + 1}]
    cmap.detail._append_variable_references("variable", VAR_MODE, listed, [])
    assert len(listed) == 1


def test_find_references_says_when_the_variables_cannot_be_read(rig, monkeypatch):
    cmap, _logs = rig
    monkeypatch.setattr(adh, "indigo", SimpleNamespace(), raising=False)
    out = cmap.detail.find_automation_references("device", DEV_SENSOR,
                                                 include_server_check=False,
                                                 include_scripts=False)
    assert any("Variables' values could not be read" in n for n in out["notes"])


@pytest.mark.parametrize("kind,entity,points_on", [
    ("action_group", AG_QUOTES, False), ("device", DEV_SENSOR, True)])
def test_find_references_says_other_devices_settings_are_not_searched(rig, monkeypatch, kind,
                                                                      entity, points_on):
    cmap, _logs = rig
    _variables(monkeypatch)
    out = cmap.detail.find_automation_references(kind, entity, include_server_check=False,
                                                 include_scripts=False)
    note, = [n for n in out["notes"] if n.startswith("Other devices' settings are not searched")]
    assert "virtual device" in note and ("who_controls" in note) is points_on


def test_other_devices_and_plugin_files_holding_json_or_keys_are_found(tmp_path):
    from mcp_server.tools.automation_detail import device_control_map as dcm
    assert dcm._matching_keys({"a": f"[{DEV_LAMP}]", "b": {str(DEV_LAMP): 1}, "c": 5},
                              DEV_LAMP) == ["a", f"b.{DEV_LAMP}"]
    path = tmp_path / "x.indiPref"
    path.write_text(f'<Prefs><list>["{DEV_LAMP}"]</list><dev{DEV_LAMP}>1</dev{DEV_LAMP}>'
                    f'<other>%%v:{DEV_LAMP}%%</other></Prefs>', encoding="utf-8")
    assert dcm.prefs_file_keys(str(path), DEV_LAMP) == ["list", f"dev{DEV_LAMP}"]


# ── explain_device_changes' watched devices ──────────────────────────────────

def _watch(cmap, monkeypatch, props):
    """The devices compared with the changes for one hidden trigger, on an
    event with these settings, and what was said about them."""
    from mcp_server.tools.automation_detail import change_engine
    lookup = cmap.detail._lookup_name
    monkeypatch.setattr(cmap, "_controllers", lambda did, unreadable=None: [
        {"entity_type": "trigger", "id": 1, "name": "T", "how": "plugin action setting",
         "enabled": True}])
    monkeypatch.setattr(cmap, "_record", lambda kind, eid: {
        "Class": 598, "MetaProps": props, "Stealth": True})
    monkeypatch.setattr(cmap.detail, "_lookup_name", lambda kind, eid: f"S{eid}")
    inquiry = change_engine.DeviceInquiry(
        cmap, 9, "Nine", datetime.datetime.now() - datetime.timedelta(hours=1))
    monkeypatch.setattr(cmap.detail, "_lookup_name", lookup)
    return ([w["device_id"] for w in inquiry.watchers],
            [n for n in inquiry.notes if "watch" in n])


def test_a_quoted_device_is_not_watched_and_the_limit_is_said(rig, monkeypatch):
    cmap, _logs = rig
    assert _watch(cmap, monkeypatch, {"x": f"%%d:{DEV_LAMP}:a%% [{DEV_SENSOR}]"}) == (
        [DEV_SENSOR], [])
    twelve = ",".join(str(DEV_SENSOR + n) for n in range(12))
    ids, notes = _watch(cmap, monkeypatch, {"x": twelve})
    assert len(ids) == 12 and notes == []
    ids, notes = _watch(cmap, monkeypatch, {"x": f"{twelve},{DEV_LAMP}"})
    assert len(ids) == 12 and "watch 13 devices" in notes[0] and "first 12" in notes[0]
    assert "may have no cause shown" in notes[0]


def test_the_reason_reads_as_one_sentence():
    join = confirm_gate._with_reason
    assert join("it runs 'X'", "it runs a script") == "it runs 'X', which runs a script"
    assert join("it runs 'X'", "its condition is a script") == (
        "it runs 'X', whose condition is a script")
    assert join("it acts on 'X'", "device is a lock") == "it acts on 'X' (device is a lock)"
