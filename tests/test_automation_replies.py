#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_automation_replies.py
# Description: What a tool that changes or runs an automation answers: which
#              ids it takes, whether a change is read back, whether an edit
#              took effect, whether a trigger can fire on its new device, and
#              what running an action group can honestly claim.
# Author:      CliveS & Claude Opus 5.6
# Date:        22-12-2026
# Version:     1.0

import copy
import logging
import sys
import time
from types import SimpleNamespace

import pytest

from conftest import call_tool, dispatch_tool, refusal_of

LOG = logging.getLogger("test-automation-replies")

TRIG, SCHED, GROUP = 401000001, 501000001, 601000001
MOTION, RELAY, BARE = 301000001, 301000002, 301000003
WATCHED = 701000001


class Coll(dict):
    """An Indigo collection: iterates ids, and every look gives a fresh copy,
    so what a caller holds does not change under it."""

    def __getitem__(self, oid):
        return copy.copy(dict.__getitem__(self, oid))

    def real(self, oid):
        return dict.__getitem__(self, oid)


class Elem:
    """A trigger, schedule or action group. `stubborn` names the attributes
    the server keeps whatever it is sent, `trims` those it tidies."""

    def __init__(self, home, **attrs):
        self.__dict__.update(attrs, home=home, stubborn=(), trims=())

    def __setattr__(self, attr, value):
        if attr not in self.__dict__:
            raise AttributeError(f'the attribute "{attr}" is read-only on this instance')
        self.__dict__[attr] = value

    def replaceOnServer(self):
        kept = self.home.real(self.id)
        for attr, value in self.__dict__.items():
            if attr in kept.stubborn or attr in ("home", "stubborn", "trims", "id"):
                continue
            kept.__dict__[attr] = value.strip() if attr in kept.trims else value


class Member:
    """A member of one of Indigo's enumerations: an object that reads as its
    name in text and equals no text."""

    def __init__(self, name):
        self.name = name

    def __str__(self):
        return self.name


def enumeration(*names):
    return SimpleNamespace(**{name: Member(name) for name in names})


class Store:
    """The structures read from Indigo's database file."""

    def __init__(self, records=None, failing=False, broken=False):
        self.records, self.failing, self.broken = records or {}, failing, broken

    def get_structure(self, kind, oid):
        if self.broken:
            raise OSError("the disk went away")
        return self.records.get((kind, oid))

    def current_file_failing(self):
        return self.failing


@pytest.fixture
def server(monkeypatch):
    ind, sent = sys.modules["indigo"], []
    trigs, scheds, groups = Coll(), Coll(), Coll()
    changes = enumeration("BecomesTrue", "BecomesFalse", "Changes")
    dict.__setitem__(trigs, TRIG, Elem(
        trigs, id=TRIG, name="Hall Motion", description="", enabled=True, deviceId=MOTION,
        stateSelector="motion", stateSelectorIndex=0, stateChangeType=changes.BecomesTrue,
        stateValue=""))
    dict.__setitem__(scheds, SCHED, Elem(scheds, id=SCHED, name="Night Check", description="",
                                         enabled=True))
    dict.__setitem__(groups, GROUP, Elem(groups, id=GROUP, name="Evening", description=""))
    devices = Coll({
        MOTION: SimpleNamespace(id=MOTION, name="Hall Sensor", states={"motion": True}),
        RELAY: SimpleNamespace(id=RELAY, name="Hall Lamp",
                               states={"onOffState": True, "onOffState.ui": "on"}),
        BARE: SimpleNamespace(id=BARE, name="Odd One")})
    obeys = SimpleNamespace(on=True, unread=False)

    def switcher(kind, coll):
        def enable(elem, value=True, delay=0, duration=0):
            oid = getattr(elem, "id", elem)
            sent.append((f"{kind}.enable", oid, value, delay, duration))
            if obeys.on and not delay:
                coll.real(oid).enabled = value
            if obeys.unread:
                dict.clear(coll)
        return enable

    def note(what):
        return lambda oid, **kw: sent.append((what, getattr(oid, "id", oid)))

    for name, coll in (("triggers", trigs), ("schedules", scheds), ("actionGroups", groups),
                       ("devices", devices),
                       ("variables", Coll({WATCHED: SimpleNamespace(id=WATCHED,
                                                                    name="Someone_In")}))):
        monkeypatch.setattr(ind, name, coll, raising=False)
    monkeypatch.setattr(ind, "trigger", SimpleNamespace(
        enable=switcher("trigger", trigs), execute=note("trigger.execute"),
        removeDelayedActions=note("trigger.remove"), delete=note("trigger.delete")),
        raising=False)
    monkeypatch.setattr(ind, "schedule", SimpleNamespace(
        enable=switcher("schedule", scheds), execute=note("schedule.execute"),
        removeDelayedActions=note("schedule.remove"), delete=note("schedule.delete")),
        raising=False)
    monkeypatch.setattr(ind, "actionGroup", SimpleNamespace(
        execute=note("group.execute"), delete=note("group.delete")), raising=False)
    monkeypatch.setattr(ind, "kStateChange", changes, raising=False)
    # The documents name indigo.kStateSelector. Indigo 2026.1 has no such thing.
    monkeypatch.delattr(ind, "kStateSelector", raising=False)
    return SimpleNamespace(ind=ind, sent=sent, obeys=obeys, triggers=trigs, schedules=scheds,
                           groups=groups, devices=devices)


@pytest.fixture
def own_names(server, monkeypatch):
    """A server with the enumeration of Indigo's own names for states."""
    members = enumeration("OnOffState", "BrightnessLevel")
    monkeypatch.setattr(server.ind, "kStateSelector", members, raising=False)
    return members


def parts(store=None):
    from mcp_server.adapters.indigo_data_provider import IndigoDataProvider
    from mcp_server.tools.action_control import ActionControlHandler
    from mcp_server.tools.extended_tools import ExtendedToolsHandler
    from mcp_server.tools.schedule_control.schedule_control_handler import (
        ScheduleControlHandler)
    provider = IndigoDataProvider(logger=LOG)
    store = store if store is not None else Store()
    return {"data_provider": provider, "indidb_store": store, "plugin": None,
            "schedule_control_handler": ScheduleControlHandler(provider, LOG),
            "extended_tools_handler": ExtendedToolsHandler(provider, LOG),
            "action_control_handler": ActionControlHandler(provider, LOG)}


def ctx(store=None):
    return SimpleNamespace(logger=LOG, **parts(store))


# ── one finder: an id is never cut down ──────────────────────────────────────

CALLS = [
    ("set_enabled", "id", TRIG, {"kind": "trigger", "enabled": False}),
    ("set_enabled", "id", SCHED, {"kind": "schedule", "enabled": False}),
    ("fire_trigger", "trigger_id", TRIG, {}),
    ("execute_schedule_now", "schedule_id", SCHED, {}),
    ("action_execute_group", "action_group_id", GROUP, {}),
    ("update_automation", "id", TRIG, {"kind": "trigger", "fields": {"name": "New"}}),
    ("update_automation", "id", SCHED, {"kind": "schedule", "fields": {"name": "New"}}),
    ("update_automation", "id", GROUP, {"kind": "action_group", "fields": {"name": "New"}}),
    ("remove_delayed_actions", "id", TRIG, {"kind": "trigger"}),
    ("remove_delayed_actions", "id", SCHED, {"kind": "schedule"}),
    ("delete_automation", "id", TRIG, {"kind": "trigger"}),
    ("delete_automation", "id", SCHED, {"kind": "schedule"}),
    ("delete_automation", "id", GROUP, {"kind": "action_group"}),
]
NAMES = {TRIG: "Hall Motion", SCHED: "Night Check", GROUP: "Evening"}


def _names(server):
    return [coll.real(oid).name for coll, oid in (
        (server.triggers, TRIG), (server.schedules, SCHED), (server.groups, GROUP))]


@pytest.mark.parametrize("bend", [lambda i: i + 0.9, lambda i: True, lambda i: f"{i:_}",
                                  lambda i: float("inf"), lambda i: f"+{i}", lambda i: f"{i}.9"],
                         ids=["fraction", "true", "underscores", "infinity", "plus", "text .9"])
@pytest.mark.parametrize("tool, arg, oid, rest", CALLS)
def test_a_mangled_id_is_refused_and_nothing_is_touched(server, tool, arg, oid, rest, bend):
    reply = call_tool(ctx(), tool, **{arg: bend(oid)}, **rest)
    assert reply["success"] is False
    assert any(words in reply["error"] for words in
               ("must be a whole number", "is required", "is called")), reply["error"]
    assert server.sent == [] and _names(server) == list(NAMES.values())


@pytest.mark.parametrize("form", [lambda i: i, lambda i: float(i), str,
                                  lambda i: NAMES[i], lambda i: NAMES[i].upper()],
                         ids=["id", "whole float", "text", "name", "name in capitals"])
@pytest.mark.parametrize("tool, arg, oid, rest", CALLS)
def test_every_form_the_finder_takes_works_in_every_tool(server, tool, arg, oid, rest, form):
    reply = call_tool(ctx(), tool, **{arg: form(oid)}, **rest)
    if tool != "delete_automation":            # the stub's delete deletes nothing
        assert reply["success"] is True, reply
    if tool != "update_automation":
        assert [s[1] for s in server.sent] == [oid]


@pytest.mark.parametrize("tool, arg, oid, rest", CALLS)
def test_an_unknown_one_is_named_and_a_failed_read_is_not_called_missing(
        server, monkeypatch, tool, arg, oid, rest):
    reply = call_tool(ctx(), tool, **{arg: 999}, **rest)
    assert reply["success"] is False and "has id 999" in reply["error"]

    class Broken(Coll):
        def __contains__(self, oid):
            raise RuntimeError("the server did not answer")
    for name in ("triggers", "schedules", "actionGroups"):
        monkeypatch.setattr(server.ind, name, Broken())
    reply = call_tool(ctx(), tool, **{arg: oid}, **rest)
    assert reply["success"] is False
    assert "is called" not in reply["error"] and "has id" not in reply["error"]
    assert server.sent == []


@pytest.mark.parametrize("field, right, wrong", [("device_id", MOTION, "device"),
                                                 ("variable_id", WATCHED, "variable")])
@pytest.mark.parametrize("bend", [lambda i: i + 0.7, lambda i: True, lambda i: f"{i:_}"])
def test_the_ids_inside_an_edit_are_not_cut_either(server, field, right, wrong, bend):
    before = dict(server.triggers.real(TRIG).__dict__)
    reply = call_tool(ctx(), "update_automation", kind="trigger", id=TRIG,
                      fields={field: bend(right)})
    assert reply["success"] is False and wrong in reply["error"]
    assert server.triggers.real(TRIG).__dict__ == before


@pytest.mark.parametrize("bent", [TRIG + 0.9, True, f"{TRIG:_}"])
def test_get_automation_does_not_cut_an_id_down(server, bent):
    from mcp_server.tools.automation_detail import AutomationDetailHandler
    record = {"ID": TRIG, "Name": "Hall Motion", "Class": 501}
    store = SimpleNamespace(
        get_all_structures=lambda kind: {TRIG: record, 1: {"ID": 1, "Name": "First"}},
        freshness=lambda: {}, lookup_name=lambda *a: None)
    handler = AutomationDetailHandler(None, store, logger=LOG)
    reply = handler.get_details("trigger", bent)
    assert reply["success"] is False, reply
    assert handler.get_details("trigger", float(TRIG))["success"] is True


@pytest.mark.parametrize("bent", [MOTION + 0.9, True, f"{MOTION:_}"])
def test_the_other_automation_lookups_do_not_cut_an_id_down(server, bent):
    from mcp_server.tools.automation_detail import AutomationDetailHandler
    asked = []
    store = SimpleNamespace(find_references=lambda kind, oid: asked.append(oid) or [],
                            lookup_name=lambda kind, oid: asked.append(oid))
    handler = AutomationDetailHandler(None, store, logger=LOG)
    handler.log_query_handler = object()
    for reply in (handler.find_automation_references("device", bent),
                  handler.explain_one_change(device_id=bent)):
        assert reply["success"] is False and "numeric" in reply["error"]
    assert asked == []


# ── switching on and off is read back ────────────────────────────────────────

KINDS = pytest.mark.parametrize("kind, oid", [("trigger", TRIG), ("schedule", SCHED)])


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch):
    """Cuts the wait short, and gives the wait the plugin ships with."""
    from mcp_server.common import delete_effects
    from mcp_server.tools.schedule_control import schedule_control_handler as module
    shipped = module._READBACK_WAIT
    monkeypatch.setattr(module, "_READBACK_WAIT", 0.02)
    monkeypatch.setattr(delete_effects, "_GONE_WAIT", 0)
    return shipped


@pytest.fixture
def clock(monkeypatch):
    """Time that moves only when the handler sleeps. Gives the sleeps."""
    from mcp_server.tools.schedule_control import schedule_control_handler as module
    slept = []
    monkeypatch.setattr(module, "time", SimpleNamespace(
        monotonic=lambda: sum(slept), sleep=slept.append, time=time.time))
    return slept


@KINDS
@pytest.mark.parametrize("wanted", [True, False])
def test_the_state_found_is_what_is_reported(server, kind, oid, wanted):
    getattr(server, kind + "s").real(oid).enabled = not wanted
    reply = call_tool(ctx(), "set_enabled", kind=kind, id=oid, enabled=wanted)
    assert reply["success"] is True and reply["enabled"] is wanted
    assert reply["confirmed"] is True and reply["previous_enabled"] is (not wanted)
    assert ("enabled" if wanted else "disabled") in reply["message"]


@KINDS
@pytest.mark.parametrize("wanted, still", [(True, "disabled"), (False, "enabled")])
def test_a_switch_the_server_ignored_is_a_failure(server, kind, oid, wanted, still):
    getattr(server, kind + "s").real(oid).enabled = not wanted
    server.obeys.on = False
    reply = call_tool(ctx(), "set_enabled", kind=kind, id=oid, enabled=wanted)
    assert reply["success"] is False and reply["enabled"] is (not wanted)
    assert f"still {still}" in reply["error"] and str(oid) in reply["error"]
    assert "message" not in reply


@KINDS
def test_a_switch_that_cannot_be_read_back_is_not_claimed(server, kind, oid):
    server.obeys.unread = True
    reply = call_tool(ctx(), "set_enabled", kind=kind, id=oid, enabled=False)
    assert reply["success"] is True and reply["enabled"] is None
    assert reply["confirmed"] is False
    assert reply["message"].startswith("Asked Indigo to disable")
    assert "could not read" in reply["note"]


@KINDS
@pytest.mark.parametrize("duration", [None, 60])
def test_a_delayed_switch_is_asked_for_not_done(server, kind, oid, duration):
    reply = call_tool(ctx(), "set_enabled", kind=kind, id=oid, enabled=False, delay_seconds=30,
                      duration_seconds=duration)
    assert reply["success"] is True and reply["message"].startswith("Asked for: ")
    assert reply["enabled"] is True and reply["confirmed"] is False


@KINDS
def test_a_later_switch_to_what_it_is_now_is_not_called_done(server, kind, oid):
    """It is enabled now, and may not be when the 30 seconds are up."""
    reply = call_tool(ctx(), "set_enabled", kind=kind, id=oid, enabled=True, delay_seconds=30)
    assert reply["success"] is True and reply["message"].startswith("Asked for: ")
    assert reply["enabled"] is True and reply["confirmed"] is False


def test_a_server_that_takes_a_moment_is_waited_for(server, monkeypatch):
    from mcp_server.tools.schedule_control import schedule_control_handler as module
    monkeypatch.setattr(module, "_READBACK_WAIT", 1.0, raising=False)
    looks, real = [], server.triggers.real(TRIG)

    class Slow:
        id, name = TRIG, "Hall Motion"

        @property
        def enabled(self):
            looks.append(1)
            return len(looks) < 4
    server.obeys.on = False
    dict.__setitem__(server.triggers, TRIG, Slow())
    reply = call_tool(ctx(), "set_enabled", kind="trigger", id=TRIG, enabled=False)
    assert reply["success"] is True and reply["enabled"] is False and real.enabled is True


@KINDS
def test_a_delayed_switch_is_not_waited_for(server, clock, kind, oid):
    reply = call_tool(ctx(), "set_enabled", kind=kind, id=oid, enabled=False, delay_seconds=30)
    assert reply["success"] is True and clock == []


@KINDS
def test_the_web_server_is_never_held_for_long(server, clock, monkeypatch, no_waiting, kind, oid):
    """Indigo's web server waits with the read-back, so a server that never
    changes the flag must not hold it for more than about a second."""
    from mcp_server.tools.schedule_control import schedule_control_handler as module
    monkeypatch.setattr(module, "_READBACK_WAIT", no_waiting)
    server.obeys.on = False
    reply = call_tool(ctx(), "set_enabled", kind=kind, id=oid, enabled=False)
    assert reply["success"] is False
    assert 0 < sum(clock) <= 1.0


@KINDS
def test_a_timer_that_came_with_a_failed_switch_is_still_told(server, kind, oid):
    server.obeys.on = False
    reply = call_tool(ctx(), "set_enabled", kind=kind, id=oid, enabled=False,
                      duration_seconds=600)
    assert reply["success"] is False
    assert "enable it at" in reply["note"]
    assert (f"remove_delayed_actions (needs the admin scope) with kind '{kind}' and id {oid}"
            in reply["note"])


# ── an edit says what took effect ────────────────────────────────────────────

def test_an_edit_the_server_ignored_is_a_failure(server):
    server.triggers.real(TRIG).__dict__["stubborn"] = ("name",)
    reply = call_tool(ctx(), "update_automation", kind="trigger", id=TRIG,
                      fields={"name": "New"})
    assert reply["success"] is False
    assert "kept the old value for: name" in reply["error"]
    assert reply["after"]["name"] == "Hall Motion"


def test_an_edit_taken_in_part_names_the_rest(server):
    server.triggers.real(TRIG).__dict__["stubborn"] = ("name",)
    reply = call_tool(ctx(), "update_automation", kind="trigger", id=TRIG,
                      fields={"name": "New", "description": "by the stairs"})
    assert reply["success"] is True and "error" not in reply
    assert "kept the old value for: name" in reply["warning"]
    assert "description" not in reply["warning"]


@pytest.mark.parametrize("attr, stored, fields", [
    ("name", "Hall Motion", {"name": "Hall Motion"}),
    ("name", "Hall Motion", {"name": " Hall Motion "}),
    ("stateValue", "80", {"state_value": 80.0}),
    ("stateValue", "80.0", {"state_value": "80"}),
    ("stateValue", "true", {"state_value": True}),
    ("stateValue", "True", {"state_value": "true"}),
    ("stateSelectorIndex", 1, {"state_selector_index": 1.0})])
def test_what_is_already_so_is_not_a_failure(server, attr, stored, fields):
    real = server.triggers.real(TRIG)
    real.__dict__.update({attr: stored, "stubborn": (attr,)})
    reply = call_tool(ctx(), "update_automation", kind="trigger", id=TRIG, fields=fields)
    assert reply["success"] is True and "warning" not in reply


def _watch_a_variable(server, value):
    dict.__setitem__(server.triggers, TRIG, Elem(
        server.triggers, id=TRIG, name="Someone Came", description="", enabled=True,
        variableId=WATCHED, variableChangeType="BecomesEqual", variableValue=value))
    return server.triggers.real(TRIG)


@pytest.mark.parametrize("stored, asked", [("80", 80.0), ("true", True)])
def test_a_variable_triggers_value_is_compared_as_a_value_too(server, stored, asked):
    _watch_a_variable(server, stored).__dict__["stubborn"] = ("variableValue",)
    reply = call_tool(ctx(), "update_automation", kind="trigger", id=TRIG,
                      fields={"variable_value": asked})
    assert reply["success"] is True and "warning" not in reply


@pytest.mark.parametrize("fields", [{"state_selector": "onOffState"}, {"state_selector": None},
                                    {"device_id": RELAY, "state_selector": "onOffState"}])
def test_a_trigger_that_watches_no_device_says_why_a_state_cannot_be_set(server, fields):
    before = dict(_watch_a_variable(server, "true").__dict__)
    reply = call_tool(ctx(), "update_automation", kind="trigger", id=TRIG, fields=fields)
    assert reply["success"] is False
    assert "only apply to device-state-change triggers" in reply["error"]
    assert server.triggers.real(TRIG).__dict__ == before


def test_a_name_that_looks_like_a_number_is_compared_as_a_name(server):
    server.triggers.real(TRIG).__dict__.update(name="7", stubborn=("name",))
    reply = call_tool(ctx(), "update_automation", kind="trigger", id=TRIG,
                      fields={"name": "07"})
    assert reply["success"] is False


def test_a_change_of_capitals_the_server_refused_is_told(server):
    server.triggers.real(TRIG).__dict__["stubborn"] = ("name",)
    reply = call_tool(ctx(), "update_automation", kind="trigger", id=TRIG,
                      fields={"name": "HALL MOTION"})
    assert reply["success"] is False


def test_text_the_server_trims_counts_as_taken(server):
    server.triggers.real(TRIG).__dict__["trims"] = ("name",)
    reply = call_tool(ctx(), "update_automation", kind="trigger", id=TRIG,
                      fields={"name": "Porch "})
    assert reply["success"] is True and "warning" not in reply
    assert reply["after"]["name"] == "Porch"


def test_an_edit_that_cannot_be_read_back_is_not_claimed(server, monkeypatch):
    monkeypatch.setattr(Elem, "replaceOnServer", lambda self: dict.clear(self.home))
    reply = call_tool(ctx(), "update_automation", kind="trigger", id=TRIG,
                      fields={"name": "New"})
    assert reply["success"] is True and reply["after"] == {"name": None}
    assert "could not read back: name" in reply["warning"]


def test_an_edit_partly_kept_and_partly_unread_does_not_say_nothing_changed(server, monkeypatch):
    real = server.triggers.real(TRIG)
    real.__dict__["stubborn"] = ("name",)
    send = Elem.replaceOnServer

    def loses_the_description(self):
        send(self)
        del real.__dict__["description"]

    monkeypatch.setattr(Elem, "replaceOnServer", loses_the_description)
    reply = call_tool(ctx(), "update_automation", kind="trigger", id=TRIG,
                      fields={"name": "New", "description": "by the stairs"})
    assert reply["success"] is True
    assert "kept the old value for: name" in reply["warning"]
    assert "could not read back: description" in reply["warning"]


def test_a_value_the_server_changed_to_its_own_is_told(server, monkeypatch):
    monkeypatch.setattr(Elem, "replaceOnServer", lambda self: self.home.real(TRIG).__dict__.update(
        name="Hall Motion 1"))
    reply = call_tool(ctx(), "update_automation", kind="trigger", id=TRIG,
                      fields={"name": "Porch"})
    assert reply["success"] is True and reply["after"]["name"] == "Hall Motion 1"
    assert "stored a value of its own for: name" in reply["warning"]


# ── a trigger pointed at another device ──────────────────────────────────────

def _point(fields):
    return call_tool(ctx(), "update_automation", kind="trigger", id=TRIG, fields=fields)


def test_a_state_the_new_device_lacks_is_refused_with_its_states(server):
    before = dict(server.triggers.real(TRIG).__dict__)
    reply = _point({"device_id": RELAY, "state_selector": "motion"})
    assert reply["success"] is False
    assert "Hall Lamp" in reply["error"] and "'motion'" in reply["error"]
    assert "onOffState" in reply["error"] and ".ui" not in reply["error"]
    assert server.triggers.real(TRIG).__dict__ == before


def test_a_state_the_same_device_lacks_is_refused_too(server):
    reply = _point({"state_selector": "onOffState"})
    assert reply["success"] is False and "Hall Sensor" in reply["error"]
    assert "motion" in reply["error"]


def test_a_long_list_of_states_is_cut_short(server):
    server.devices.real(RELAY).states = {f"state{n:02}": 0 for n in range(33)}
    reply = _point({"device_id": RELAY, "state_selector": "motion"})
    assert "state29 and 3 more" in reply["error"] and "state30" not in reply["error"]


def test_a_device_alone_is_moved_with_a_warning(server):
    reply = _point({"device_id": RELAY})
    assert reply["success"] is True and server.triggers.real(TRIG).deviceId == RELAY
    assert "'motion'" in reply["warning"] and "onOffState" in reply["warning"]
    assert "state_selector" in reply["warning"]


def test_the_event_is_shown_whenever_the_device_changed(server):
    reply = _point({"device_id": RELAY, "state_selector": "onOffState"})
    assert reply["success"] is True and "warning" not in reply
    assert reply["after"] == {"device_id": str(RELAY), "state_selector": "onOffState",
                              "state_change_type": "BecomesTrue", "state_value": ""}
    assert reply["before"]["state_selector"] == "motion"


def test_the_event_shown_is_not_counted_as_asked_for(server):
    """state_value was only shown. Keeping it is not a part that failed, and
    it cannot make up for a device the server did not take."""
    server.triggers.real(TRIG).__dict__["stubborn"] = ("deviceId",)
    reply = _point({"device_id": RELAY, "state_selector": "onOffState"})
    assert reply["success"] is True
    assert "kept the old value for: device_id" in reply["warning"]
    assert "state_value" not in reply["warning"]


@pytest.mark.parametrize("fields", [{"device_id": BARE}, {"device_id": BARE,
                                                          "state_selector": "motion"}])
def test_states_that_cannot_be_read_do_not_stop_the_edit(server, fields):
    reply = _point(fields)
    assert reply["success"] is True
    assert "could not read the states of 'Odd One'" in reply["warning"]


def test_a_state_the_device_lacks_is_still_told_when_another_part_was_kept(server):
    server.triggers.real(TRIG).__dict__["stubborn"] = ("name",)
    reply = _point({"device_id": RELAY, "name": "New"})
    assert reply["success"] is True
    assert "still watches the state 'motion'" in reply["warning"]
    assert "kept the old value for: name" in reply["warning"]


@pytest.mark.parametrize("given", [None, 5, 12.5, True, {"a": 1}, ["onOffState"], "", "  "],
                         ids=repr)
@pytest.mark.parametrize("device", [RELAY, BARE])
def test_a_state_that_is_not_text_is_refused(tmp_path, server, device, given):
    """BARE's states cannot be read, which is no reason to write such a thing."""
    before = dict(server.triggers.real(TRIG).__dict__)
    reply = dispatch_tool(tmp_path, "update_automation",
                          {"kind": "trigger", "id": TRIG,
                           "fields": {"device_id": device, "state_selector": given}}, **parts())
    assert reply["success"] is False
    assert "state_selector must be the name of a state" in reply["error"]
    assert "Nothing was changed" in reply["error"]
    assert ("onOffState" in reply["error"].split("Nothing")[1]) is (device == RELAY)
    assert server.triggers.real(TRIG).__dict__ == before


# Measured on Indigo 2026.1: it keeps any text it is given as the state, and
# only the device's own state id, spelled as the device spells it, ever fires.

@pytest.mark.parametrize("given", ["onOffState", "OnOffState", "ONOFFSTATE", "onoffstate",
                                   " onOffState "])
def test_a_state_is_written_the_way_the_device_spells_it(server, given):
    reply = _point({"device_id": RELAY, "state_selector": given})
    assert reply["success"] is True and "warning" not in reply
    assert reply["after"]["state_selector"] == "onOffState"
    held = server.triggers.real(TRIG).stateSelector
    assert held == "onOffState" and type(held) is str


@pytest.mark.parametrize("given", ["BrightnessLevel", "on Off State", "onOffState.ui",
                                   "nonsense", "x" * 5000])
def test_a_text_that_would_never_fire_is_not_written(server, given):
    before = dict(server.triggers.real(TRIG).__dict__)
    reply = _point({"device_id": RELAY, "state_selector": given})
    assert reply["success"] is False
    assert "has no state called" in reply["error"] and "Its states: onOffState." in reply["error"]
    assert len(reply["error"]) < 500
    assert server.triggers.real(TRIG).__dict__ == before


def test_states_that_differ_only_in_capitals_are_not_picked_from(server):
    server.devices.real(RELAY).states = {"Level": 1, "level": 2, "mode": 3}
    reply = _point({"device_id": RELAY, "state_selector": "LEVEL"})
    assert reply["success"] is False and "Level, level" in reply["error"]
    assert "mode" not in reply["error"]
    assert server.triggers.real(TRIG).stateSelector == "motion"
    assert _point({"device_id": RELAY, "state_selector": "level"})["success"] is True
    assert server.triggers.real(TRIG).stateSelector == "level"


def test_a_state_held_in_other_capitals_is_warned_of_when_the_device_moves(server):
    """The state was not named, so it is left as it is, and it never fires."""
    server.triggers.real(TRIG).__dict__["stateSelector"] = "OnOffState"
    server.devices.real(RELAY).states = {**{f"a{n:02}": 0 for n in range(40)}, "onOffState": 1}
    reply = _point({"device_id": RELAY})
    assert reply["success"] is True
    assert reply["warning"].endswith("Set state_selector to one of its states: onOffState.")
    assert server.triggers.real(TRIG).stateSelector == "OnOffState"


def test_a_spelling_the_server_did_not_take_is_a_failure(server):
    """The trigger still holds a text that never fires."""
    server.triggers.real(TRIG).__dict__.update(
        deviceId=RELAY, stateSelector="OnOffState", stubborn=("stateSelector",))
    reply = _point({"state_selector": "OnOffState"})
    assert reply["success"] is False
    assert "kept the old value for: state_selector" in reply["error"]


# ── a server that has names of its own for states ────────────────────────────

def test_indigos_own_state_names_are_set_as_indigos_own(server, own_names):
    """Where the server has such names a trigger may watch one. As plain text
    Indigo would look for a state of that name, which the device does not have."""
    reply = _point({"device_id": RELAY, "state_selector": "BrightnessLevel"})
    assert reply["success"] is True and "could not check" in reply["warning"]
    assert server.triggers.real(TRIG).stateSelector is own_names.BrightnessLevel


@pytest.mark.parametrize("states, given, held", [
    ({"onOffState": True}, "OnOffState", "onOffState"),
    ({"BrightnessLevel": 5}, "BrightnessLevel", "BrightnessLevel"),
    ({"brightnesslevel": 5}, "BrightnessLevel", "brightnesslevel")])
def test_a_state_the_device_has_is_set_as_text_whatever_indigo_calls_its_own(
        server, own_names, states, given, held):
    server.devices.real(RELAY).states = states
    reply = _point({"device_id": RELAY, "state_selector": given})
    assert reply["success"] is True and "warning" not in reply
    assert server.triggers.real(TRIG).stateSelector == held


def test_indigos_own_name_is_not_used_when_the_states_cannot_be_read(server, own_names):
    """Then nobody can say that the device has no state of that name."""
    reply = _point({"device_id": BARE, "state_selector": "BrightnessLevel"})
    assert reply["success"] is True and "could not read the states" in reply["warning"]
    assert server.triggers.real(TRIG).stateSelector == "BrightnessLevel"


def test_one_state_under_its_two_spellings_is_one_state(server, own_names, monkeypatch):
    """A server with names of its own that keeps its own spelling of a state
    has still set it."""
    monkeypatch.setattr(Elem, "replaceOnServer", lambda self: None)
    server.triggers.real(TRIG).__dict__.update(
        deviceId=RELAY, stateSelector=own_names.OnOffState)
    reply = _point({"state_selector": "onOffState"})
    assert reply["success"] is True and "warning" not in reply


@pytest.mark.parametrize("held, warned", [("OnOffState", False), ("BrightnessLevel", True),
                                          ("NewerThanThisList", True)])
def test_a_trigger_already_on_one_of_indigos_own_states_can_be_moved(
        server, own_names, held, warned):
    server.triggers.real(TRIG).__dict__["stateSelector"] = Member(held)
    reply = _point({"device_id": RELAY})
    assert reply["success"] is True and ("warning" in reply) is warned
    assert not warned or "could not check" in reply["warning"]


def test_a_state_named_like_part_of_the_enumeration_is_still_refused(server, own_names):
    own_names.values = {}
    reply = _point({"device_id": RELAY, "state_selector": "values"})
    assert reply["success"] is False and "no state called 'values'" in reply["error"]


def test_a_device_may_be_given_by_name(server):
    assert _point({"device_id": "Hall Lamp",
                   "state_selector": "onOffState"})["success"] is True
    assert server.triggers.real(TRIG).deviceId == RELAY


# ── running an action group ──────────────────────────────────────────────────

DEVICE_STEP = {"Class": 1, "DeviceID": RELAY, "DeviceAction": 4}


def _run(store, **more):
    return call_tool(ctx(store), "action_execute_group", action_group_id=GROUP, **more)


def _group(*steps):
    return Store({("action_group", GROUP): {"ID": GROUP, "ActionSteps": list(steps)}})


def test_a_run_group_is_named_and_not_called_done(server):
    reply = _run(_group(DEVICE_STEP))
    assert reply["success"] is True
    assert (reply["action_group_id"], reply["name"]) == (GROUP, "Evening")
    assert "asked to run" in reply["message"] and "not checked" in reply["message"]
    assert "job_id" not in reply
    assert reply["acts_on"] == ["Hall Lamp"] and "may do more" not in reply["note"]
    assert server.sent == [("group.execute", GROUP)]


def test_the_list_names_each_kind_of_step_once(server):
    reply = _run(_group(DEVICE_STEP, DEVICE_STEP, {"Class": 201, "VarID": WATCHED},
                        {"Class": 100, "ActionGroupID": GROUP}, {"Class": 1, "DeviceAction": 0},
                        {"Class": 3, "DeviceID": 999}))
    assert reply["acts_on"] == ["Hall Lamp", "the variable 'Someone_In'",
                                "the action group 'Evening'", "all off (every native device)",
                                "device 999"]


@pytest.mark.parametrize("step, said", [
    ({"Class": 101, "ScriptSource": "pass"}, "a script"),
    ({"Class": 999, "PluginID": "com.example.lamps", "TypeIdPlugin": "go"}, "a plugin action")])
def test_a_script_or_a_plugin_action_may_do_more(server, step, said):
    reply = _run(_group(DEVICE_STEP, step))
    assert reply["acts_on"] == ["Hall Lamp", said]
    assert "includes a script or a plugin action, so it may do more" in reply["note"]


def test_a_plugin_action_names_its_device_too(server):
    reply = _run(_group({"Class": 999, "PluginID": "com.example.lamps", "DeviceID": RELAY}))
    assert reply["acts_on"] == ["Hall Lamp", "a plugin action"]


def test_a_step_of_an_unknown_kind_is_not_left_out(server):
    reply = _run(_group(DEVICE_STEP, {"Class": 4242}))
    assert reply["acts_on"] == ["Hall Lamp", "a step Claude Bridge does not recognise"]


@pytest.mark.parametrize("step, said", [
    ({"Class": 9, "DeviceID": RELAY}, "Hall Lamp"),
    ({"Class": 9}, "a step Claude Bridge does not recognise"),
    ({"Class": 1, "DeviceID": 0, "DeviceAction": 4}, "a step Claude Bridge does not recognise"),
    ({"Class": 1, "DeviceID": RELAY, "DeviceAction": False}, "Hall Lamp"),
    ({"Class": 100, "ActionGroupID": 999}, "action group 999"),
    ({"Class": 201, "VarID": 999}, "variable 999")])
def test_an_odd_step_is_told_as_far_as_it_can_be(server, step, said):
    assert _run(_group(step))["acts_on"] == [said]


def test_a_long_list_is_cut_with_its_count(server):
    steps = [{"Class": 1, "DeviceID": 900 + n, "DeviceAction": 4} for n in range(14)]
    reply = _run(_group(*steps))
    assert len(reply["acts_on"]) == 11 and reply["acts_on"][-1] == "and 4 more"


@pytest.mark.parametrize("store, said", [
    (Store(), "could not read"),
    (Store(broken=True), "could not read"),
    (Store({("action_group", GROUP): {"ActionSteps": [DEVICE_STEP]}}, failing=True),
     "could not read"),
    (Store({("action_group", GROUP): {"ActionSteps": "odd"}}), "could not read"),
    (_group(), "no steps")])
def test_no_list_is_given_without_a_reason(server, store, said):
    reply = _run(store)
    assert reply["success"] is True and "acts_on" not in reply
    assert said in reply["note"]


def test_a_group_indigo_would_not_run_is_a_failure(server):
    def no(oid):
        raise RuntimeError("busy")
    server.ind.actionGroup.execute = no
    reply = _run(_group(DEVICE_STEP))
    assert reply["success"] is False and "busy" in reply["error"]
    assert "acts_on" not in reply


def test_a_group_deleted_while_it_was_being_asked_for_is_a_failure(server, monkeypatch):
    class Going(Coll):
        """There when the tool looks it up, gone when it is run."""
        looks = 0

        def __contains__(self, oid):
            self.looks += 1
            return self.looks == 1 and dict.__contains__(self, oid)
    monkeypatch.setattr(server.ind, "actionGroups", Going(server.groups))
    reply = _run(_group(DEVICE_STEP))
    assert reply["success"] is False and f"No action group has id {GROUP}" in reply["error"]
    assert "message" not in reply and server.sent == []


# ── the delay that never worked ──────────────────────────────────────────────

def test_the_delay_is_no_longer_offered():
    from mcp_server import registry
    assert "delay" not in registry.spec_for("action_execute_group").input_schema["properties"]


@pytest.mark.parametrize("delay", [30, 0.5, "30", -1, True, "soon"])
def test_an_old_clients_delay_is_refused_before_anything_else(tmp_path, server, delay):
    """Even beside a group that does not exist and an argument it never had."""
    reply = dispatch_tool(tmp_path, "action_execute_group",
                          {"action_group_id": 999, "delay": delay, "colour": 1}, **parts())
    assert reply["success"] is False
    assert "cannot execute an action group after a delay" in reply["error"]
    assert "without delay" in reply["error"] and "schedule" in reply["error"]
    assert "confirmationRequired" not in reply and server.sent == []


def test_the_refused_delay_is_marked_as_an_error_and_written_down(tmp_path, server, monkeypatch):
    from mcp_server.mcp_handler import MCPHandler
    replies, written = [], []
    real = MCPHandler._handle_tools_call

    def keep(self, *args, **kwargs):
        replies.append(real(self, *args, **kwargs))
        return replies[-1]

    monkeypatch.setattr(MCPHandler, "_handle_tools_call", keep)
    monkeypatch.setattr(MCPHandler, "_log_change",
                        lambda self, bearer, tool, args, outcome, **kw: written.append(
                            (tool, args["delay"], outcome)))
    dispatch_tool(tmp_path, "action_execute_group", {"action_group_id": GROUP, "delay": 30},
                  **parts())
    assert "cannot execute an action group after a delay" in refusal_of(replies[0])
    assert written == [("action_execute_group", 30, "refused")]


def test_an_argument_cannot_be_both_taken_and_retired():
    from mcp_server import registry
    with pytest.raises(ValueError, match="both taken and retired"):
        registry.tool("made_up_tool", description="Made up", scope="write",
                      properties={"delay": {"type": "integer"}}, retired={"delay": "no"})


@pytest.mark.parametrize("delay", [0, 0.0, "0", "", "  ", None])
def test_an_old_client_that_sends_no_delay_still_runs_it(tmp_path, server, delay):
    reply = dispatch_tool(tmp_path, "action_execute_group",
                          {"action_group_id": GROUP, "delay": delay},
                          **parts(_group(DEVICE_STEP)))
    assert reply["success"] is True and server.sent == [("group.execute", GROUP)]


def test_an_argument_that_was_never_taken_is_still_refused_by_name(tmp_path, server):
    reply = dispatch_tool(tmp_path, "action_execute_group",
                          {"action_group_id": GROUP, "duration": 0}, **parts())
    assert "Unknown argument" in reply["error"] and "duration" in reply["error"]
    assert "delay" not in reply["error"]


# ── the confirm step is mentioned ────────────────────────────────────────────

def test_every_tool_that_may_be_held_says_so_once():
    from mcp_server import registry
    for name, spec in registry.load().items():
        said = spec.description.count(registry.HELD_NOTE)
        assert said == (1 if spec.actuates else 0), name
    assert "confirmationRequired: true" in registry.HELD_NOTE
    assert "nothing has happened yet" in registry.HELD_NOTE


@pytest.mark.parametrize("ending", ["", ".", ". "])
def test_the_sentence_does_not_run_into_the_one_before(monkeypatch, ending):
    from mcp_server import registry
    monkeypatch.setattr(registry, "REGISTRY", {})
    registry.tool("made_up_tool", description=f"Opens the gate{ending}", scope="write",
                  actuates="device")(lambda ctx: None)
    text = registry.REGISTRY["made_up_tool"].description
    assert text.startswith(f"Opens the gate. {registry.HELD_NOTE}")


def test_lock_control_keeps_the_two_confirms_apart():
    from mcp_server import registry
    text = registry.spec_for("lock_control").description
    assert "(confirmed)" not in text and "`confirmed`" in text


def test_another_plugins_tool_that_asks_to_be_held_says_so_too(tmp_path):
    import json

    from mcp_server import registry
    from mcp_server.security import scope_manager
    from test_external_tools import PID, FakePlugin, _bundle, _handler, _text
    manifest = json.loads(_text())
    manifest["tools"][-1]["confirm"] = True
    bundle = _bundle(tmp_path, PID, json.dumps(manifest))
    handler = _handler(tmp_path, get_plugin=lambda pid: FakePlugin(reply="{}"))
    try:
        handler.refresh_external_tools(plugin_list=[bundle])
        listed = handler._handle_tools_list(1, {})["result"]["tools"]
    finally:
        scope_manager.unregister_dynamic_scopes(["widgets_get_status", "widgets_set_mode"])
    said = {t["name"]: f". {registry.HELD_NOTE}" in t["description"] for t in listed
            if t["name"].startswith("widgets_")}
    assert said == {"widgets_get_status": False, "widgets_set_mode": True}


# ── Exactly what was asked is what is sent ───────────────────────────────────

@pytest.mark.parametrize("asked, sent", [(None, False), (False, False), (True, True)])
def test_a_schedule_run_by_hand_keeps_its_conditions_unless_told(server, monkeypatch, asked,
                                                                 sent):
    given = []
    monkeypatch.setattr(server.ind.schedule, "execute",
                        lambda oid, ignoreConditions: given.append((oid, ignoreConditions)))
    args = {} if asked is None else {"ignore_conditions": asked}
    assert call_tool(ctx(), "execute_schedule_now", schedule_id=SCHED, **args)["success"]
    assert given == [(SCHED, sent)]


@pytest.mark.parametrize("args, sent", [
    ({"kind": "device", "id": RELAY}, [("device.remove", RELAY)]),
    ({"kind": "all"}, [("server.remove all",)]),
])
def test_only_the_waiting_actions_named_are_cancelled(server, monkeypatch, args, sent):
    monkeypatch.setattr(server.ind, "device", SimpleNamespace(
        removeDelayedActions=lambda oid: server.sent.append(("device.remove", oid))),
        raising=False)
    monkeypatch.setattr(server.ind, "server", SimpleNamespace(
        removeAllDelayedActions=lambda: server.sent.append(("server.remove all",))),
        raising=False)
    assert call_tool(ctx(), "remove_delayed_actions", **args)["success"] is True
    assert server.sent == sent
