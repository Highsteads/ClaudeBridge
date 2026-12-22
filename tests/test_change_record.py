#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_change_record.py
# Description: The change log keeps what an object was just before a call
#              changed it: kind, id, name, and its old value or state. Checked
#              through the dispatcher, with the tool really changing the
#              object, so an entry taken too late would show the new one.
# Author:      CliveS & Claude Opus 5.6
# Date:        22-12-2026
# Version:     1.0

import json
from types import SimpleNamespace

import indigo
import pytest

from mcp_server import registry
from mcp_server.security import change_record, delete_gate
from test_change_log import SECRET, _call, _entries, _handler, _tool

HIDDEN = change_record.REDACTED


class _Folders(list):
    pass


class _Things:
    """indigo.variables and the like, counting how often an object is read."""

    def __init__(self, *things, folders=()):
        self.held = {t.id: t for t in things}
        self.folders = _Folders(folders)
        self.reads = 0
        self.broken = False

    def __contains__(self, key):
        if self.broken:
            raise RuntimeError("the server did not answer")
        return key in self.held

    def __getitem__(self, key):
        self.reads += 1
        return self.held[key]

    def __iter__(self):
        if self.broken:
            raise RuntimeError("the server did not answer")
        self.reads += 1
        return iter(list(self.held.values()))


class _Mode:
    def __str__(self):
        return "indigo.kHvacMode.Heat"


class _Numbered(int):
    """An enum member that is also a number, as Indigo's own may be."""

    def __new__(cls, number, name):
        member = super().__new__(cls, number)
        member.word = name
        return member

    def __str__(self):
        return self.word


def _thing(oid, name, **extra):
    return SimpleNamespace(id=oid, name=name, **extra)


@pytest.fixture
def house(monkeypatch):
    held = SimpleNamespace(
        variables=_Things(_thing(1, "gate_code", value="4821", folderId=5),
                          _thing(2, "mode", value="away", folderId=0),
                          _thing(3, "camera", value="rtsp://bob:pw123@192.0.2.9/1", folderId=0),
                          _thing(4, "note", value=f"it is {SECRET}", folderId=0),
                          folders=[_thing(5, "Codes")]),
        devices=_Things(_thing(10, "Lamp", onState=True, brightness=40, enabled=True, folderId=7),
                        _thing(11, "Hall", heatSetpoint=19.5, coolSetpoint=None, hvacMode=_Mode(),
                               enabled=True, folderId=7),
                        _thing(12, "Fan", onState=True, speedLevel=66, speedIndex=2),
                        _thing(13, "Lawn", onState=True, activeZone=3)),
        triggers=_Things(_thing(20, "Dusk", enabled=True, folderId=8, deviceId=10,
                                stateSelector="pincode", stateValue="4821",
                                stateChangeType=_Numbered(3, "BecomesEqual")),
                         _thing(21, "Mode", enabled=True, folderId=8, variableId=2,
                                variableChangeType=_Numbered(1, "Changes"), variableValue="away")),
        schedules=_Things(_thing(30, "Night", enabled=False, folderId=9)),
        actionGroups=_Things(_thing(40, "All off", folderId=0)))
    for name in ("variables", "devices", "triggers", "schedules", "actionGroups"):
        monkeypatch.setattr(indigo, name, getattr(held, name), raising=False)
    monkeypatch.setattr(delete_gate, "is_enabled", lambda: True)
    return held


def _run(tmp_path, tool, args, change=lambda: None, scopes=None, bearer=None, reply=None):
    """Call `tool` through the dispatcher; `change` is what it does."""
    def runs(**kw):
        change()
        return reply or '{"success": true}'
    h = _handler(tmp_path, {tool: _tool(runs, registry.spec_for(tool).properties)}, scopes)
    try:
        answer = _call(h, tool, args, bearer)
        return answer, _entries(h.change_log)
    finally:
        h.change_log.stop()


def test_a_deleted_variable_leaves_its_name_and_value(tmp_path, house):
    _, (e,) = _run(tmp_path, "variable_delete", {"variable_id": 2, "confirm": True},
                   lambda: house.variables.held.pop(2))
    assert e["object"] == {"kind": "variable", "id": 2, "name": "mode",
                           "was": {"value": "away", "folder_id": 0}}


def test_an_overwritten_variable_leaves_its_old_value(tmp_path, house):
    def change():
        house.variables.held[2].value = "home"
    _, (e,) = _run(tmp_path, "variable_update", {"variable_id": 2, "value": "home"}, change)
    assert e["object"]["was"] == {"value": "away"} and e["args"]["value"] == "home"


@pytest.mark.parametrize("vid, old", [(1, HIDDEN), (3, None), (4, None)])
def test_an_old_credential_is_never_kept(tmp_path, house, vid, old):
    _, (e,) = _run(tmp_path, "variable_update", {"variable_id": vid, "value": "7777-new"})
    text = json.dumps(e)
    assert "4821" not in text and "pw123" not in text and SECRET not in text
    if old:
        assert e["object"]["was"]["value"] == old
        assert "7777-new" not in text, "the new code is a credential too"
    else:
        assert e["args"]["value"] == "7777-new"


def test_the_value_given_to_a_new_credential_is_not_kept(tmp_path, house):
    _, (e,) = _run(tmp_path, "variable_create", {"name": "alarm_code", "value": "4821"})
    assert e["args"]["value"] == HIDDEN
    _, (_, e) = _run(tmp_path, "variable_create", {"name": "mode_2", "value": "away"})
    assert e["args"]["value"] == "away"


def test_a_refused_change_of_a_credential_keeps_neither_value(tmp_path, house):
    scopes = {"tokens": {"reader": {"name": "reader", "scopes": ["read"]}}}
    answer, (e,) = _run(tmp_path, "variable_update", {"variable_id": 1, "value": "7777-new"},
                        scopes=scopes, bearer="reader")
    assert "error" in answer and e["outcome"] == "refused"
    assert e["args"]["value"] == HIDDEN and "object" not in e
    # Nor when no variable has the name the call gave.
    _, entries = _run(tmp_path, "variable_update", {"variable_id": "door_code", "value": "7777"},
                      scopes=scopes, bearer="reader")
    assert entries[-1]["args"]["value"] == HIDDEN


@pytest.mark.parametrize("tool, args, expected", [
    ("rename_device", {"device_id": 10, "new_name": "Porch"},
     {"kind": "device", "id": 10, "name": "Lamp"}),
    ("rename_device", {"device_id": "Lamp", "new_name": "Porch"},
     {"kind": "device", "id": 10, "name": "Lamp"}),
    ("enable_device", {"device_id": 10, "enable": False},
     {"kind": "device", "id": 10, "name": "Lamp", "was": {"enabled": True}}),
    ("delete_device", {"device_id": 10, "confirm": True},
     {"kind": "device", "id": 10, "name": "Lamp", "was": {"enabled": True, "folder_id": 7}}),
    ("delete_automation", {"kind": "schedule", "id": 30, "confirm": True},
     {"kind": "schedule", "id": 30, "name": "Night", "was": {"enabled": False, "folder_id": 9}}),
    ("set_enabled", {"kind": "trigger", "id": 20, "enabled": False},
     {"kind": "trigger", "id": 20, "name": "Dusk", "was": {"enabled": True}}),
    ("move_to_folder", {"kind": "action_group", "id": 40, "folder_id": 3},
     {"kind": "action_group", "id": 40, "name": "All off", "was": {"folder_id": 0}}),
    ("update_automation", {"kind": "trigger", "id": 20,
                           "fields": {"name": "Dawn", "device_id": 11, "state_value": "9999"}},
     {"kind": "trigger", "id": 20, "name": "Dusk",
      "was": {"name": "Dusk", "device_id": 10, "state_selector": "pincode",
              "state_value": HIDDEN}}),
    ("update_automation", {"kind": "trigger", "id": 20,
                           "fields": {"state_change_type": "becomes_true"}},
     {"kind": "trigger", "id": 20, "name": "Dusk", "was": {"state_change_type": "BecomesEqual"}}),
    ("update_automation", {"kind": "trigger", "id": 21,
                           "fields": {"variable_id": 4, "variable_change_type": "becomes_true"}},
     {"kind": "trigger", "id": 21, "name": "Mode",
      "was": {"variable_id": 2, "variable_change_type": "Changes"}}),
    ("write_script", {"name": "old.py", "content": "x = 1"}, {"kind": "script", "name": "old.py"}),
    ("delete_folder", {"kind": "variable", "folder": "Codes", "confirm": True},
     {"kind": "variable folder", "id": 5, "name": "Codes"}),
    ("delete_script", {"name": "old.py"}, {"kind": "script", "name": "old.py"}),
])
def test_what_each_kind_of_change_leaves(tmp_path, house, tool, args, expected):
    def change():
        for things in vars(house).values():
            things.held.clear()
            things.folders.clear()
    _, (e,) = _run(tmp_path, tool, args, change)
    assert e["object"] == expected


def test_a_device_command_leaves_the_state_it_changed(house):
    keep = change_record.before_call
    assert keep("device_control", {"device": 10, "action": "off"})["was"] \
        == {"on": True, "brightness": 40}
    assert keep("thermostat_control", {"device": 11})["was"] \
        == {"heat_setpoint": 19.5, "hvac_mode": "Heat"}
    for tool, args in (("lock_control", {"device": 10}), ("execute_device_action", {"device_id": 10})):
        assert keep(tool, args)["was"] == {"on": True, "brightness": 40}, tool
    assert keep("speed_control", {"device": 12})["was"] == {"on": True, "level": 66, "index": 2}
    assert keep("sprinkler_control", {"device": 13})["was"] == {"on": True, "zone": 3}


@pytest.mark.parametrize("heat, auto", [
    (_Numbered(1, "Heat"), _Numbered(0, "Auto")),       # members that are numbers
    (1, 0),                                             # the numbers themselves
    ("Heat", "Auto")])
def test_a_thermostats_modes_are_kept_as_words(tmp_path, house, monkeypatch, heat, auto):
    for name, members in (("kHvacMode", {"Off": 0, "Heat": 1}), ("kFanMode", {"Auto": 0})):
        monkeypatch.setattr(indigo, name, SimpleNamespace(**members), raising=False)
    hall = house.devices.held[11]
    hall.hvacMode, hall.fanMode = heat, auto
    assert change_record.before_call("thermostat_control", {"device": 11})["was"] \
        == {"heat_setpoint": 19.5, "hvac_mode": "Heat", "fan_mode": "Auto"}


@pytest.mark.parametrize("args, held", [
    ({"state_value": "9999"}, None),
    ({"state_value": "9999"}, ""),                      # nothing to hide in the old value
    ({"state_value": "9999", "state_selector": "accessCode"}, "x")])
def test_the_new_value_a_trigger_compares_a_credential_with_is_not_kept(tmp_path, house, args, held):
    if held is not None:
        house.triggers.held[20].stateValue = held
    if "state_selector" in args:
        house.triggers.held[20].stateSelector = "mode"
    _, (e,) = _run(tmp_path, "update_automation", {"kind": "trigger", "id": 20, "fields": args})
    assert "9999" not in json.dumps(e)


def test_an_ordinary_new_value_a_trigger_compares_with_is_kept(tmp_path, house):
    house.triggers.held[20].stateSelector = "mode"
    _, (e,) = _run(tmp_path, "update_automation",
                   {"kind": "trigger", "id": 20, "fields": {"state_value": "9999"}})
    assert e["args"]["fields"] == {"state_value": "9999"}


def test_a_refused_edit_keeps_no_value_whose_state_was_not_looked_up(tmp_path, house):
    scopes = {"tokens": {"reader": {"name": "reader", "scopes": ["read"]}}}
    _, (e,) = _run(tmp_path, "update_automation",
                   {"kind": "trigger", "id": 20, "fields": {"state_value": "9999"}},
                   scopes=scopes, bearer="reader")
    assert e["outcome"] == "refused" and "9999" not in json.dumps(e)
    assert "left out" in e["args"]["fields"]["state_value"]


def test_a_variables_new_comparison_is_left_out_as_its_old_one_is(tmp_path, house):
    _, (e,) = _run(tmp_path, "update_automation", {
        "kind": "trigger", "id": 21, "fields": {"variable_id": 1, "variable_value": "4821x"}})
    assert "4821x" not in json.dumps(e) and "left out" in e["args"]["fields"]["variable_value"]
    assert e["args"]["fields"]["variable_id"] == 1


def test_a_count_of_tokens_is_kept(house):
    house.variables.held[6] = _thing(6, "happy_hour_tokens", value="4", folderId=0)
    assert change_record.before_call("variable_update", {"variable_id": 6})["was"] == {"value": "4"}


def test_a_known_secret_held_as_a_number_is_not_kept(tmp_path, house, monkeypatch):
    import test_change_log
    monkeypatch.setitem(test_change_log.VALUES, "73519024", "PIN_CODE")
    _, (e,) = _run(tmp_path, "execute_device_action", {
        "device_id": 10, "action": "go", "props": {"slot": 73519024, "note": "73519024"}})
    assert e["args"]["props"] == {"slot": "[redacted PIN_CODE]", "note": "[redacted PIN_CODE]"}


def test_a_webhook_leaves_its_description_and_host(house):
    class Hooks:
        def list_subscriptions(self, subscription_id=None):
            return {"success": True, "subscription": {
                "description": "Phone", "webhook_url": "https://example.com/...",
                "entity_type": "device", "entity_id": 10, "enabled": True, "auth_token": "***"}}
    plugin = SimpleNamespace(webhook_handler=Hooks())
    assert change_record.before_call("webhook_delete", {"subscription_id": "ab"}, None, plugin) == {
        "kind": "webhook", "id": "ab", "name": "Phone",
        "was": {"webhook_url": "https://example.com/...", "entity_type": "device",
                "entity_id": 10, "enabled": True}}


def test_a_webhook_without_a_description_has_no_name(tmp_path, house):
    class Hooks:
        def list_subscriptions(self, subscription_id=None):
            return {"success": True, "subscription": {"description": None, "enabled": True}}
    spec = registry.spec_for("webhook_delete")
    h = _handler(tmp_path, {"webhook_delete": _tool(lambda **kw: '{"success": true}',
                                                    spec.properties)})
    h.plugin = SimpleNamespace(webhook_handler=Hooks())
    try:
        _call(h, "webhook_delete", {"subscription_id": "ab"})
        (e,) = _entries(h.change_log)
    finally:
        h.change_log.stop()
    assert e["object"]["name"] == "" and e["object"]["id"] == "ab"
    assert e["object"]["was"]["enabled"] is True


def test_the_dispatcher_uses_the_object_it_has_already_found(tmp_path, house, monkeypatch):
    from mcp_server.security import confirm_gate
    lamp = house.devices.held[10]
    monkeypatch.setattr(confirm_gate, "is_enabled", lambda: False)
    monkeypatch.setattr(confirm_gate, "device_control_scope", lambda *a: None)
    monkeypatch.setattr(confirm_gate, "resolve_target", lambda h, tool, args: SimpleNamespace(
        obj=lamp, refusal=None, args=args))
    _, (e,) = _run(tmp_path, "device_control", {"device": 10, "action": "off"})
    assert e["object"]["name"] == "Lamp" and house.devices.reads == 0


def test_one_lookup_and_none_when_the_object_is_already_known(house):
    change_record.before_call("variable_delete", {"variable_id": 2})
    assert house.variables.reads == 1
    lamp = house.devices.held[10]
    assert change_record.before_call("device_control", {"device": 10}, lamp)["name"] == "Lamp"
    assert house.devices.reads == 0


def test_a_lookup_that_fails_never_fails_the_call_and_the_entry_says_so(tmp_path, house):
    house.variables.broken = True
    answer, (e,) = _run(tmp_path, "variable_update", {"variable_id": 1, "value": "7777-new"})
    assert json.loads(answer["result"]["content"][0]["text"]) == {"success": True}
    assert e["outcome"] == "ok" and "could not be read" in e["object"]["not_known"]
    assert "7777-new" not in json.dumps(e), "its name is not known, so it may be a credential"


def test_an_object_that_is_not_there_is_left_out(house):
    assert change_record.before_call("variable_delete", {"variable_id": 999}) is None


def test_nothing_is_looked_up_without_a_change_log(tmp_path, house):
    h = _handler(tmp_path, {"variable_update": _tool(
        lambda **kw: '{"success": true}', registry.spec_for("variable_update").properties)})
    h.change_log.stop()
    h.change_log = None
    _call(h, "variable_update", {"variable_id": 2, "value": "home"})
    assert house.variables.reads == 0


def test_a_key_without_admin_does_not_see_what_an_admin_call_changed():
    from mcp_server.security import change_log as cl
    entries = [{"tool": "variable_delete", "scope": "admin", "outcome": "ok",
                "args": {"variable_id": 2}, "object": {"name": "mode", "was": {"value": "away"}}}]
    assert "away" not in json.dumps(cl.withhold_admin_args({"entries": entries}))


def test_the_printed_list_names_the_object():
    from mcp_server.security import change_log as cl
    line = cl.describe({"time": "2026-12-22T10:00:00+00:00", "key": "phone", "tool": "device_control",
                        "outcome": "ok", "args": {"action": "off"},
                        "object": {"kind": "device", "id": 10, "name": "Lamp"}})
    assert "device_control off on device 'Lamp'" in line


# Tools that change something but no one object Indigo holds, or whose
# arguments already say everything there is to say.
NO_OBJECT = {
    "all_devices", "confirm", "create_folder", "execute_client_menu_item", "execute_indigo_python",
    "execute_plugin_menu_item", "fire_indigo_event", "log_message", "plugin_refresh_deps",
    "raw_server_request", "restart_plugin", "run_script", "send_email", "send_notification",
    "variable_create", "webhook_create", "webhook_list"}


def test_every_tool_that_changes_something_is_accounted_for():
    changing = {n for n, s in registry.load().items() if s.scope != "read"}
    covered = set(change_record.RULES) | {"delete_folder", "webhook_delete", "delete_script",
                                          "write_script"}
    assert changing - covered - NO_OBJECT == set()
    assert not covered - changing, "a rule for a tool that is not there"
    for name, rule in change_record.RULES.items():
        assert rule.arg in registry.spec_for(name).properties, name
