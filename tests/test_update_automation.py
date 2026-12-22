#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_update_automation.py
# Description: Tests for update_trigger / update_schedule / update_action_group
#              and the enable/disable duration auto-revert parameters
#              (ClaudeBridge v2.12.0).
# Author:      CliveS & Claude Fable 5
# Date:        03-07-2026
# Version:     1.0

import json
import sys
import types
from unittest.mock import MagicMock

import pytest

import small_house as house
from mcp_server.common.device_props import MASK
from mcp_server.security.scope_manager import ScopeManager
from mcp_server.tools.schedule_control.schedule_control_handler import (
    ScheduleControlHandler,
)


class FakeCollection:
    """Duck-type of an Indigo element collection (in / [] / iteration)."""

    def __init__(self, items):
        self._items = dict(items)

    def __contains__(self, key):
        return key in self._items

    def __getitem__(self, key):
        return self._items[key]

    def __iter__(self):
        return iter(self._items)


class Member:
    """A member of an Indigo enumeration: an object, not its name."""

    def __init__(self, name):
        self.name = name

    def __str__(self):
        return self.name


STATE_CHANGE = types.SimpleNamespace(**{name: Member(name) for name in (
    "BecomesTrue", "BecomesFalse", "Changes")})


class FakeTrigger:
    """Device-state-change trigger double with replaceOnServer tracking."""

    _FIELDS = {"id", "name", "description", "enabled", "deviceId",
               "stateSelector", "stateSelectorIndex", "stateChangeType",
               "stateValue", "replaced"}

    def __init__(self, elem_id, name):
        object.__setattr__(self, "replaced", False)
        object.__setattr__(self, "id", elem_id)
        object.__setattr__(self, "name", name)
        object.__setattr__(self, "description", "")
        object.__setattr__(self, "enabled", True)
        object.__setattr__(self, "deviceId", 111222333)
        object.__setattr__(self, "stateSelector", "onOffState")
        object.__setattr__(self, "stateSelectorIndex", 0)
        object.__setattr__(self, "stateChangeType", STATE_CHANGE.BecomesTrue)
        object.__setattr__(self, "stateValue", "")

    def __setattr__(self, attr, value):
        # Mirror the IOM: only the subclass's real attributes are settable.
        if attr not in self._FIELDS:
            raise AttributeError(
                f'the attribute "{attr}" is read-only on this instance')
        object.__setattr__(self, attr, value)

    def replaceOnServer(self):
        object.__setattr__(self, "replaced", True)


class FakeSchedule:
    def __init__(self, elem_id, name):
        self.id = elem_id
        self.name = name
        self.description = ""
        self.enabled = True
        self.replaced = False

    def replaceOnServer(self):
        self.replaced = True


TRIG_ID = 565656565
SCHED_ID = 787878787
AG_ID = 121212121
DEV_ID = 111222333


@pytest.fixture()
def indigo_stub(monkeypatch):
    ind = sys.modules["indigo"]
    trigger = FakeTrigger(TRIG_ID, "Motion Turns On Lamp")
    schedule = FakeSchedule(SCHED_ID, "Nightly Lamp Off")
    action_group = FakeSchedule(AG_ID, "Inner Lamp Group")

    monkeypatch.setattr(ind, "triggers", FakeCollection({TRIG_ID: trigger}),
                        raising=False)
    monkeypatch.setattr(ind, "schedules", FakeCollection({SCHED_ID: schedule}),
                        raising=False)
    monkeypatch.setattr(ind, "actionGroups",
                        FakeCollection({AG_ID: action_group}), raising=False)
    monkeypatch.setattr(ind, "devices", FakeCollection({
        DEV_ID: types.SimpleNamespace(id=DEV_ID, name="Hall Sensor",
                                      states={"onOffState": True})}),
                        raising=False)
    monkeypatch.setattr(ind, "variables", FakeCollection({}), raising=False)
    monkeypatch.setattr(ind, "kStateChange", STATE_CHANGE, raising=False)
    # Like the server, enable() changes the flag at once unless it was delayed.
    def _enable(elem, value=True, delay=0, duration=0):
        if not delay:
            elem.enabled = value

    for kind in ("trigger", "schedule"):
        namespace = MagicMock()
        namespace.enable.side_effect = _enable
        monkeypatch.setattr(ind, kind, namespace, raising=False)
    return ind


@pytest.fixture()
def handler(indigo_stub):
    return ScheduleControlHandler(data_provider=None)


# ── update_trigger ───────────────────────────────────────────────────────────

def test_update_trigger_rename_reports_before_after(handler, indigo_stub):
    result = handler.update_trigger(TRIG_ID, {"name": "New Trigger Name"})
    assert result["success"] is True
    assert result["before"]["name"] == "Motion Turns On Lamp"
    assert result["after"]["name"] == "New Trigger Name"
    assert indigo_stub.triggers[TRIG_ID].replaced is True
    assert "warning" not in result


def test_update_trigger_event_settings_with_enum(handler, indigo_stub):
    result = handler.update_trigger(TRIG_ID, {
        "device_id": DEV_ID,
        "state_change_type": "becomes_false",
        "state_value": "42",
    })
    assert result["success"] is True
    trigger = indigo_stub.triggers[TRIG_ID]
    assert trigger.stateChangeType is STATE_CHANGE.BecomesFalse
    assert trigger.stateValue == "42"


def test_update_trigger_invalid_enum_lists_valid_values(handler):
    result = handler.update_trigger(TRIG_ID,
                                    {"state_change_type": "goes_sideways"})
    assert result["success"] is False
    assert "BecomesTrue" in result["error"]


def test_update_trigger_rejects_unknown_device(handler):
    result = handler.update_trigger(TRIG_ID, {"device_id": 999})
    assert result["success"] is False
    assert "device_id: No device has id 999" in result["error"]


def test_update_trigger_rejects_unknown_field(handler):
    result = handler.update_trigger(TRIG_ID, {"colour": "red"})
    assert result["success"] is False
    assert "not editable" in result["error"]


def test_update_trigger_wrong_subclass_surfaces_error(handler):
    # variable_* fields don't exist on a device-state-change trigger.
    result = handler.update_trigger(TRIG_ID, {"variable_value": "x"})
    assert result["success"] is False
    assert "variable-change triggers" in result["error"]


def test_update_trigger_not_found(handler):
    result = handler.update_trigger(424242, {"name": "x"})
    assert result["success"] is False


# ── update_schedule / update_action_group ────────────────────────────────────

def test_update_schedule_name_description_only(handler, indigo_stub):
    ok = handler.update_schedule(SCHED_ID, {"description": "tidied"})
    assert ok["success"] is True
    assert indigo_stub.schedules[SCHED_ID].description == "tidied"
    # Timing is read-only on live instances — the field map must refuse it.
    refused = handler.update_schedule(SCHED_ID, {"time_type": 0})
    assert refused["success"] is False
    assert "not editable" in refused["error"]


def test_update_action_group_rename(handler, indigo_stub):
    result = handler.update_action_group("Inner Lamp Group", {"name": "Renamed"})
    assert result["success"] is True
    assert indigo_stub.actionGroups[AG_ID].name == "Renamed"


# ── enable/disable timing parameters ─────────────────────────────────────────

def test_disable_trigger_with_auto_revert(handler, indigo_stub):
    result = handler.disable_trigger(TRIG_ID, duration_seconds=1800)
    assert result["success"] is True
    assert "auto-reverts to enabled after 1800s" in result["message"]
    _, kwargs = indigo_stub.trigger.enable.call_args
    assert kwargs == {"value": False, "duration": 1800}


def test_enable_schedule_with_delay_and_duration(handler, indigo_stub):
    indigo_stub.schedules[SCHED_ID].enabled = False
    result = handler.enable_schedule(SCHED_ID, delay_seconds=60,
                                     duration_seconds=3600)
    assert result["success"] is True
    _, kwargs = indigo_stub.schedule.enable.call_args
    assert kwargs == {"value": True, "delay": 60, "duration": 3600}


def test_enable_trigger_without_timing_keeps_plain_call(handler, indigo_stub):
    result = handler.enable_trigger(TRIG_ID)
    assert result["success"] is True
    assert "auto-revert" not in result["message"]
    _, kwargs = indigo_stub.trigger.enable.call_args
    assert kwargs == {"value": True}


# ── not_applied compares what was SENT, not the caller's spelling (3.0.1) ────

def test_an_enum_already_at_the_requested_value_is_not_reported_as_kept(handler):
    """before == after == BecomesTrue, and the caller wrote 'becomes_true'. The
    old test compared that text with 'BecomesTrue' and warned the server had
    kept the old value."""
    result = handler.update_trigger(TRIG_ID, {"state_change_type": "becomes_true"})
    assert result["success"] is True
    assert "warning" not in result


def test_an_enum_the_server_ignores_is_still_reported(handler, indigo_stub):
    trigger = indigo_stub.triggers[TRIG_ID]

    def _server_keeps_the_old_value():
        object.__setattr__(trigger, "stateChangeType", STATE_CHANGE.BecomesTrue)
        object.__setattr__(trigger, "replaced", True)

    object.__setattr__(trigger, "replaceOnServer", _server_keeps_the_old_value)
    result = handler.update_trigger(TRIG_ID, {"state_change_type": "becomes_false"})
    assert result["success"] is False
    assert "kept the old value for: state_change_type" in result["error"]


# ── what an edit's reply shows a key without admin ───────────────────────────

SECRET, NEW_SECRET = "4821", "7310"
KEYS = {"admin": ["read", "write", "admin"], "phone": ["read", "write"]}


@pytest.fixture()
def edited(monkeypatch, tmp_path):
    """edit(key, trigger's own settings, fields) -> (the reply, the trigger),
    through the dispatcher of a made-up house whose trigger is given those
    settings first."""
    desk_of = house.whole(monkeypatch, tmp_path, cache_ttl_seconds=0)
    desk = next(desk_of)
    scopes = tmp_path / "two-keys.json"
    scopes.write_text(json.dumps({"tokens": {
        f"key-{name}": {"name": name, "scopes": has} for name, has in KEYS.items()}}))
    desk.h.scope_manager = ScopeManager(scopes_file=str(scopes))

    def edit(key, settings, fields):
        trigger = desk.indigo.triggers.items[house.TRIGGER]
        for name, value in settings.items():
            setattr(trigger, name, value)
        reply = desk.h._handle_tools_call(
            1, {"name": "update_automation",
                "arguments": {"kind": "trigger", "id": house.TRIGGER, "fields": fields}},
            headers={"authorization": f"Bearer key-{key}"})
        return json.loads(reply["result"]["content"][0]["text"]), trigger
    edit.desk = desk
    yield edit
    next(desk_of, None)


def _state(name, value=SECRET):
    return {"deviceId": house.RELAY, "stateSelector": name, "stateValue": value}


@pytest.mark.parametrize("state, hidden", [("accessCode", True), ("doorPin", True),
                                           ("mode", False), ("tokenCount", False)])
def test_what_a_state_is_compared_with_is_hidden_when_it_is_a_credential(edited, state, hidden):
    reply, trigger = edited("phone", _state(state), {"state_value": NEW_SECRET})
    assert reply["success"] is True and trigger.stateValue == NEW_SECRET
    said = json.dumps(reply)
    assert (SECRET in said) is (NEW_SECRET in said) is not hidden
    if hidden:
        assert reply["before"] == reply["after"] == {"state_value": MASK}
        assert "warning" not in reply           # judged by the values, not by the masks
    reply, _ = edited("admin", _state(state), {"state_value": NEW_SECRET})
    assert (reply["before"], reply["after"]) == ({"state_value": SECRET},
                                                 {"state_value": NEW_SECRET})


def test_each_side_goes_by_the_state_it_had(edited):
    edited.desk.indigo.devices.items[house.RELAY].states.update(accessCode="", mode="")
    reply, _ = edited("phone", _state("accessCode"),
                      {"state_selector": "mode", "state_value": "away"})
    assert reply["before"] == {"state_selector": "accessCode", "state_value": MASK}
    assert reply["after"] == {"state_selector": "mode", "state_value": "away"}
    reply, _ = edited("phone", _state("mode", "away"),
                      {"state_selector": "accessCode", "state_value": SECRET})
    assert reply["before"] == {"state_selector": "mode", "state_value": "away"}
    assert reply["after"] == {"state_selector": "accessCode", "state_value": MASK}


@pytest.mark.parametrize("name, hidden", [("alarm_code", True), ("wifi_password", True),
                                          ("house_mode", False)])
def test_what_a_variable_is_compared_with_is_hidden_when_it_is_a_credential(edited, name, hidden):
    edited.desk.indigo.variables.items[house.VARIABLE].name = name
    settings = {"variableId": house.VARIABLE, "variableValue": SECRET}
    reply, trigger = edited("phone", settings, {"variable_value": NEW_SECRET})
    assert trigger.variableValue == NEW_SECRET
    assert (SECRET in json.dumps(reply)) is (NEW_SECRET in json.dumps(reply)) is not hidden
    reply, _ = edited("admin", settings, {"variable_value": NEW_SECRET})
    assert (reply["before"]["variable_value"], reply["after"]["variable_value"]) \
        == (SECRET, NEW_SECRET)


def test_a_value_whose_variable_cannot_be_looked_up_is_hidden(edited):
    settings = {"variableId": 999, "variableValue": SECRET}
    reply, _ = edited("phone", settings, {"variable_value": NEW_SECRET})
    assert reply["before"] == reply["after"] == {"variable_value": MASK}


def test_a_value_that_was_empty_is_shown_as_empty(edited):
    reply, _ = edited("phone", _state("accessCode", ""), {"state_value": SECRET})
    assert reply["before"] == {"state_value": ""} and reply["after"] == {"state_value": MASK}
