#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_timed_commands.py
# Description: Whole seconds only, the timers Claude Bridge set and what later
#              replies say about them, and "off for a while" on something that
#              is already off.
# Author:      CliveS & Claude Opus 5.6
# Date:        22-12-2026
# Version:     1.0

import logging
import re
import sys
from datetime import datetime
from types import SimpleNamespace

import pytest

from conftest import call_tool, dispatch_tool
from mcp_server import registry
from mcp_server.common import timed_commands
from mcp_server.common.arg_coercion import whole_number, whole_seconds
from test_command_checks import DEV_ID, ROWS, _make, handlers, house  # noqa: F401

LOG = logging.getLogger("test-timed-commands")
AT = r"\d\d:\d\d:\d\d"


@pytest.fixture()
def automations(monkeypatch):
    """One trigger and one schedule, and a record of what was asked of them.
    Like Indigo, enable() leaves the object in hand as it was and changes the
    server's own, at once unless there is a delay."""
    ind, sent = sys.modules["indigo"], []
    made = SimpleNamespace(sent=sent)

    def _enable(kind, obj, value=True, delay=0, duration=0):
        asked = {"value": value, "delay": delay, "duration": duration}
        sent.append((f"{kind}.enable", obj.id,
                     {k: v for k, v in asked.items() if v or k == "value"}))
        if not delay:
            _put(kind, value)

    def _put(kind, enabled):
        item = SimpleNamespace(id=77, name="Hall Motion", enabled=enabled, description="")
        setattr(made, kind, item)
        monkeypatch.setattr(ind, f"{kind}s", {77: item}, raising=False)

    for kind in ("trigger", "schedule"):
        _put(kind, True)
        monkeypatch.setattr(ind, kind, SimpleNamespace(
            enable=lambda obj, _k=kind, **kw: _enable(_k, obj, **kw),
            removeDelayedActions=lambda i, _k=kind: sent.append((f"{_k}.remove", i, {}))),
            raising=False)
    return made


def _with_schedules():
    from mcp_server.tools.schedule_control.schedule_control_handler import ScheduleControlHandler
    ctx = handlers()
    ctx["schedule_control_handler"] = ScheduleControlHandler(ctx["data_provider"], logger=LOG)
    return ctx


def _ctx(**extra):
    return SimpleNamespace(logger=LOG, plugin=None, **(extra or handlers()))


# ── whole seconds ────────────────────────────────────────────────────────────

@pytest.mark.parametrize("value, expected", [
    (None, 0), ("", 0), (" ", 0), (0, 0), (600, 600), (600.0, 600), ("600", 600), ("600.0", 600)])
def test_whole_seconds_accepts(value, expected):
    assert whole_seconds(value, "delay") == expected


@pytest.mark.parametrize("value", [0.5, "0.5", 2.5, -1, "-5", True, "soon", float("nan"),
                                   float("inf"), [1], {}])
def test_whole_seconds_refuses_and_says_what_indigo_takes(value):
    with pytest.raises(ValueError, match="duration.*Indigo takes whole seconds, 1 or more, "
                                         "or 0 for none"):
        whole_seconds(value, "duration")


def test_a_time_longer_than_indigo_can_hold_is_refused_in_plain_words(house):  # noqa: F811
    assert whole_seconds(2_147_483_647, "delay") == 2_147_483_647
    house.holds(_make("relay"))
    for name in ("delay", "duration"):
        reply = call_tool(_ctx(), "device_control", device=DEV_ID, action="on",
                          **{name: 2_147_483_648})
        assert reply["success"] is False and f"{name} is too long" in reply["error"]
    assert house.sent == []


@pytest.mark.parametrize("value, bounds, said", [
    (0, (1, 4), "1 to 4"), (5, (1, 4), "1 to 4"), (-1, (0, None), "0 or more"),
    (9, (None, 8), "8 or less")])
def test_whole_number_keeps_to_its_bounds(value, bounds, said):
    with pytest.raises(ValueError, match=said):
        whole_number(value, "zone", *bounds)


@pytest.mark.parametrize("name", ["delay", "duration"])
@pytest.mark.parametrize("value", ["0.5", 2.5])
def test_part_of_a_second_is_refused_at_the_door(house, tmp_path, name, value):  # noqa: F811
    """Half a second was cut to 0, which means no timer: the relay stayed on."""
    from test_command_checks import handlers as made
    house.holds(_make("relay"))
    text = _refused_call(tmp_path, "device_control",
                         {"device": DEV_ID, "action": "on", name: value}, **made())
    assert name in text and "whole seconds, 1 or more, or 0 for none" in text
    reply = call_tool(_ctx(), "device_control", device=DEV_ID, action="on", **{name: value})
    assert reply["success"] is False and "whole seconds" in reply["error"]
    assert house.sent == []


def _refused_call(tmp_path, tool, args, **ctx):
    """The text of a refusal, whether the dispatcher or the tool made it."""
    reply = dispatch_tool(tmp_path, tool, args, **ctx)
    assert reply.get("success") is not True, reply
    return reply.get("error") or reply["message"]


def test_the_provider_refuses_part_seconds_for_other_callers(house):  # noqa: F811
    house.holds(_make("relay"))
    provider = handlers()["data_provider"]
    for call in (provider.turn_on_device, provider.turn_off_device):
        assert "whole seconds" in call(DEV_ID, duration=0.5)["error"]
        assert "whole seconds" in call(DEV_ID, delay=2.5)["error"]
    assert house.sent == []


@pytest.mark.parametrize("tool, names", [
    ("device_control", ("delay", "duration")), ("action_execute_group", ("delay",)),
    ("set_enabled", ("delay_seconds", "duration_seconds")),
    ("sprinkler_control", ("zone",)), ("speed_control", ("index", "step"))])
def test_the_schemas_ask_for_whole_numbers(tool, names):
    props = registry.spec_for(tool).input_schema["properties"]
    for name in names:
        assert props[name]["type"] == "integer", name


@pytest.mark.parametrize("tool, kind, args", [
    ("sprinkler_control", "sprinkler", {"action": "set_zone", "zone": 2.7}),
    ("sprinkler_control", "sprinkler", {"action": "set_zone", "zone": True}),
    ("speed_control", "speed", {"index": 1.5}),
    ("speed_control", "speed", {"step": True}),
])
def test_other_whole_numbers_are_not_cut_either(house, tool, kind, args):  # noqa: F811
    house.holds(_make(kind))
    reply = call_tool(_ctx(), tool, device=DEV_ID, **args)
    assert reply["success"] is False and "whole number" in reply["error"]
    assert house.sent == []


def test_an_action_group_with_a_delay_is_refused_before_the_confirm_step(tmp_path, monkeypatch):
    group = SimpleNamespace(id=5, name="Evening", description="")
    monkeypatch.setattr(sys.modules["indigo"], "actionGroups", {5: group}, raising=False)
    reply = dispatch_tool(tmp_path, "action_execute_group",
                          {"action_group_id": 5, "delay": 30}, **_group_ctx())
    assert reply["success"] is False and "cannot execute an action group after a delay" in \
        reply["error"]
    assert "confirmationRequired" not in reply


def test_the_action_group_tool_does_not_cut_a_fraction_itself():
    from mcp_server.tools.action_control import ActionControlHandler
    ran = []
    provider = SimpleNamespace(
        get_action_group=lambda gid: {"name": "Evening"},
        execute_action_group=lambda gid, delay: ran.append(delay) or {"success": True})
    handler = ActionControlHandler(provider, logger=LOG)
    reply = handler.execute(5, delay=0.5)
    assert reply["success"] is False and "whole seconds" in reply["error"] and ran == []
    assert handler.execute(5, delay="")["success"] is True and ran == [0]


def _group_ctx():
    from mcp_server.tools.action_control import ActionControlHandler
    ctx = handlers()
    ctx["action_control_handler"] = ActionControlHandler(ctx["data_provider"], logger=LOG)
    return ctx


# ── the record ───────────────────────────────────────────────────────────────

@pytest.fixture()
def clock():
    now = SimpleNamespace(t=1_800_000_000.0)
    now.record = timed_commands.TimedCommands(clock=lambda: now.t)
    return now


def test_a_timer_is_known_until_it_has_run(clock):
    clock.record.add("device", 1, "turn it on", "turn it off", duration=60)
    assert clock.record.pending("device", 1) == [(clock.t + 60, "turn it off")]
    clock.t += 61
    assert clock.record.pending("device", 1) == []


def test_a_step_that_has_run_is_no_longer_to_come(clock):
    clock.record.add("device", 1, "turn it on", "turn it off", delay=30, duration=60)
    clock.t += 31
    assert clock.record.pending("device", 1) == [(clock.t + 59, "turn it off")]


def test_adding_is_done_under_the_lock(clock):
    """The web server's thread and a job's thread can both add."""
    held = []

    class Lock:
        def __enter__(self):
            held.append("in")

        def __exit__(self, *_a):
            held.append("out")

    class Sent(dict):
        def __setitem__(self, key, value):
            assert held and held[-1] == "in", "written outside the lock"
            super().__setitem__(key, value)

    clock.record._lock, clock.record._sent = Lock(), Sent()
    clock.record.add("device", 1, "turn it on", "turn it off", duration=60)
    assert held == ["in", "out"] and clock.record.pending("device", 1)


def test_a_new_timed_command_replaces_the_last_ones_timer(clock):
    clock.record.add("device", 1, "turn it on", "turn it off", duration=60)
    clock.record.add("device", 1, "turn it on", "turn it off", duration=600)
    assert clock.record.pending("device", 1) == [(clock.t + 600, "turn it off")]


def test_a_command_still_to_start_is_kept_beside_a_new_timer(clock):
    clock.record.add("device", 1, "turn it on", "turn it off", delay=30, duration=60)
    clock.record.add("device", 1, "turn it off", "turn it on", duration=10)
    assert clock.record.pending("device", 1) == [
        (clock.t + 10, "turn it on"), (clock.t + 30, "turn it on"), (clock.t + 90, "turn it off")]


def test_a_plain_command_is_not_recorded_and_clears_nothing(clock):
    clock.record.add("device", 1, "turn it on", "turn it off", duration=60)
    clock.record.add("device", 1, "turn it on", "turn it off")
    assert len(clock.record.pending("device", 1)) == 1


def test_clearing_one_leaves_the_others(clock):
    clock.record.add("device", 1, "a", "b", duration=60)
    clock.record.add("trigger", 1, "a", "b", duration=60)
    clock.record.add("device", 2, "a", "b", delay=5, duration=60)
    assert clock.record.clear("device", 1) == 1
    assert clock.record.pending("trigger", 1) and clock.record.pending("device", 2)
    assert clock.record.clear() == 3


def test_the_record_does_not_grow_for_ever(clock):
    for number in range(timed_commands.MAX_OBJECTS + 20):
        clock.record.add("device", number, "a", "b", duration=60)
    assert len(clock.record._sent) == timed_commands.MAX_OBJECTS
    clock.t += 100
    clock.record.add("device", 1, "a", "b", duration=60)
    assert len(clock.record._sent) == 1


def test_a_time_on_another_day_carries_its_date():
    now = 1_800_000_000.0
    assert re.fullmatch(AT, timed_commands.clock_text(now, now))
    assert re.fullmatch(AT + r" on \d\d-\d\d-\d{4}", timed_commands.clock_text(now + 90000, now))


# ── what later replies say ───────────────────────────────────────────────────

@pytest.fixture()
def noon(monkeypatch):
    """Midday, for the record and for the words: near midnight a time a minute
    away carries tomorrow's date."""
    at = datetime(2027, 1, 15, 12, 0, 0).timestamp()
    monkeypatch.setattr(timed_commands, "time", SimpleNamespace(time=lambda: at))
    monkeypatch.setattr(timed_commands.RECORD, "_clock", lambda: at)
    return at


SAYS_NOTHING_OF_TIMERS = ("status_request", "beep", "reset_energy")


@pytest.mark.parametrize("tool, kind, args",
                         [row for row in ROWS if row[2].get("action") not in SAYS_NOTHING_OF_TIMERS])
@pytest.mark.parametrize("answers", [True, False])
def test_every_command_tells_of_a_timer_still_to_come(noon, house, tool, kind, args,  # noqa: F811
                                                      answers):
    """Locking a lock said nothing of the timer that would unlock it. Told
    whether or not the device can be read back."""
    dev = house.holds(_make(kind))
    if not answers:
        for name in ("brightness", "redLevel", "greenLevel", "blueLevel", "whiteLevel",
                     "activeZone", "pausedScheduleZone"):
            if hasattr(dev, name) and args.get("action") != "brightness":
                delattr(dev, name)
    timed_commands.RECORD.add("device", DEV_ID, "turn it on", "turn it off", duration=600)
    reply = call_tool(_ctx(), tool, device=DEV_ID, **args)
    assert reply["success"] is True, reply
    if tool == "thermostat_control":
        reply = reply["done"][0]["result"]
    assert reply["note"].count("earlier timer set by Claude Bridge will still turn it off at "
                               "12:10:00") == 1
    assert f"remove_delayed_actions (needs the admin scope) with kind 'device' and id {DEV_ID}" \
        in reply["note"]


@pytest.mark.parametrize("args, does", [
    ({"action": "on"}, "turn it off"), ({"action": "off"}, "turn it off"),
    ({"action": "toggle"}, "turn it off")])
def test_a_plain_command_says_the_earlier_timer_still_runs(noon, house, args, does):  # noqa: F811
    house.holds(_make("relay"))
    first = call_tool(_ctx(), "device_control", device=DEV_ID, action="on", duration=600)
    assert re.search(f"turn it off at {AT}", first["note"])
    assert "earlier timer" not in first["note"]
    later = call_tool(_ctx(), "device_control", device=DEV_ID, **args)
    assert re.search(f"earlier timer set by Claude Bridge will still {does} at {AT}",
                     later["note"])
    assert "remove_delayed_actions" in later["note"]


def test_a_delayed_command_says_when_and_is_remembered(noon, house):  # noqa: F811
    house.holds(_make("relay"))
    first = call_tool(_ctx(), "device_control", device=DEV_ID, action="on", delay=30, duration=60)
    assert first["scheduled"] is True
    assert re.search(f"turn it on at {AT}, then turn it off at {AT}", first["note"])
    later = call_tool(_ctx(), "device_control", device=DEV_ID, action="off")
    assert re.search(f"still turn it on at {AT}, then turn it off at {AT}", later["note"])


def test_a_delayed_command_tells_of_the_one_before_it_but_not_of_itself(noon, house):  # noqa: F811
    house.holds(_make("relay"))
    call_tool(_ctx(), "device_control", device=DEV_ID, action="on", duration=600)
    later = call_tool(_ctx(), "device_control", device=DEV_ID, action="off", delay=30)
    assert later["note"].startswith("Turn-off scheduled in 30s: Indigo will turn it off at "
                                    "12:00:30. An earlier timer")
    assert "still turn it off at 12:10:00: this" in later["note"]


def test_removing_the_timers_clears_the_record(house):  # noqa: F811
    house.holds(_make("relay"))
    call_tool(_ctx(), "device_control", device=DEV_ID, action="on", duration=600)
    gone = call_tool(_ctx(), "remove_delayed_actions", kind="device", id=DEV_ID)
    assert gone["success"] is True and "1 of them set by Claude Bridge" in gone["message"]
    later = call_tool(_ctx(), "device_control", device=DEV_ID, action="on")
    assert "earlier timer" not in later.get("note", "")
    # It only knows its own, so it must not say there are none.
    again = call_tool(_ctx(), "remove_delayed_actions", kind="device", id=DEV_ID)
    assert "Claude Bridge" not in again["message"]


def test_removing_every_timer_clears_the_whole_record(house):  # noqa: F811
    house.holds(_make("relay"))
    house.ind.server.removeAllDelayedActions = lambda: None
    call_tool(_ctx(), "device_control", device=DEV_ID, action="on", duration=600)
    gone = call_tool(_ctx(), "remove_delayed_actions", kind="all")
    assert "1 of them set by Claude Bridge" in gone["message"]
    assert timed_commands.RECORD.pending("device", DEV_ID) == []


def test_a_removal_indigo_refused_keeps_the_record(house):  # noqa: F811
    house.holds(_make("relay"))
    call_tool(_ctx(), "device_control", device=DEV_ID, action="on", duration=600)

    def _fail(*_a):
        raise RuntimeError("no")
    house.ind.device.removeDelayedActions = _fail
    assert call_tool(_ctx(), "remove_delayed_actions", kind="device", id=DEV_ID)["success"] is False
    assert timed_commands.RECORD.pending("device", DEV_ID)


def test_a_command_indigo_refused_leaves_no_timer(house):  # noqa: F811
    house.holds(_make("relay"))

    def _fail(*_a, **_k):
        raise RuntimeError("no")
    house.ind.device.turnOn = _fail
    assert call_tool(_ctx(), "device_control", device=DEV_ID, action="on",
                     duration=600)["success"] is False
    assert timed_commands.RECORD.pending("device", DEV_ID) == []


# ── set_enabled ──────────────────────────────────────────────────────────────

KINDS = pytest.mark.parametrize("kind", ["trigger", "schedule"])


@KINDS
@pytest.mark.parametrize("is_on, now, opposite", [(False, "disabled", "ON"),
                                                  (True, "enabled", "OFF")])
@pytest.mark.parametrize("delay", [0, 20])
def test_for_a_while_is_refused_when_it_is_already_so(automations, monkeypatch, kind, is_on,
                                                      now, opposite, delay):
    """At the end Indigo switches it to the opposite of what was asked, so a
    trigger someone had turned off for good came on three seconds later."""
    noon = datetime(2027, 1, 15, 12, 0, 0).timestamp()
    monkeypatch.setattr(timed_commands.RECORD, "_clock", lambda: noon)
    getattr(automations, kind).enabled = is_on
    reply = call_tool(_ctx(**_with_schedules()), "set_enabled", kind=kind, id=77,
                      enabled=is_on, duration_seconds=1800, delay_seconds=delay)
    assert reply["success"] is False and f"already {now}" in reply["error"]
    assert f"switch it {opposite} at 12:30:{delay:02d}." in reply["error"]
    assert (f"call set_enabled with enabled {'false' if is_on else 'true'} and delay_seconds"
            in reply["error"])
    assert "leave the duration out" in reply["error"]
    assert automations.sent == []


@KINDS
def test_the_refusal_tells_of_a_timer_claude_bridge_set(noon, automations, kind):
    ctx = _ctx(**_with_schedules())
    first = call_tool(ctx, "set_enabled", kind=kind, id=77, enabled=False, duration_seconds=1800)
    assert first["success"] is True and first["previous_enabled"] is True
    assert re.match(AT, first["changes_back_at"])
    second = call_tool(ctx, "set_enabled", kind=kind, id=77, enabled=False, duration_seconds=60)
    assert second["success"] is False
    assert re.search(f"will enable it at {AT}", second["error"])
    assert (f"remove_delayed_actions (needs the admin scope) with kind '{kind}' and id 77, then "
            f"set_enabled with enabled true") in second["error"]
    assert "leave the duration out" not in second["error"]      # it will not stay off by itself
    plain = call_tool(ctx, "set_enabled", kind=kind, id=77, enabled=False)
    assert plain["success"] is True and "will still enable it at" in plain["note"]
    assert f"with kind '{kind}' and id 77" in plain["note"]
    call_tool(ctx, "remove_delayed_actions", kind=kind, id=77)
    assert timed_commands.RECORD.pending(kind, 77) == []


@KINDS
def test_changes_back_at_is_when_the_change_ends(noon, automations, kind):
    reply = call_tool(_ctx(**_with_schedules()), "set_enabled", kind=kind, id=77, enabled=False,
                      delay_seconds=60, duration_seconds=600)
    assert reply["success"] is True and reply["changes_back_at"] == "12:11:00"
    assert "confirmed" not in reply                             # it has not changed yet


@KINDS
@pytest.mark.parametrize("enabled", [True, False])
def test_the_change_is_read_back(automations, monkeypatch, kind, enabled):
    from mcp_server.tools.schedule_control.schedule_control_handler import ScheduleControlHandler
    monkeypatch.setattr(ScheduleControlHandler, "ENABLED_WAIT_S", 0.05, raising=False)
    getattr(automations, kind).enabled = not enabled
    args = {"kind": kind, "id": 77, "enabled": enabled}
    done = call_tool(_ctx(**_with_schedules()), "set_enabled", **args)
    assert (done["success"], done["confirmed"]) == (True, True)
    getattr(automations, kind).enabled = not enabled
    getattr(sys.modules["indigo"], kind).enable = lambda *_a, **_k: None        # takes it, does nothing
    kept = call_tool(_ctx(**_with_schedules()), "set_enabled", **args)
    assert (kept["success"], kept["confirmed"]) == (False, False)
    assert f"still reports the {kind}" in kept["error"]
    assert ("as disabled" if enabled else "as enabled") in kept["error"]


@KINDS
def test_a_plain_change_is_still_made_when_it_is_already_so(automations, kind):
    getattr(automations, kind).enabled = False
    reply = call_tool(_ctx(**_with_schedules()), "set_enabled", kind=kind, id=77, enabled=False)
    assert reply["success"] is True
    assert automations.sent == [(f"{kind}.enable", 77, {"value": False})]


def test_an_answer_that_is_not_yes_or_no_claims_nothing(automations):
    sys.modules["indigo"].triggers[77].enabled = "unknown"
    sys.modules["indigo"].trigger.enable = lambda *_a, **_k: None
    reply = call_tool(_ctx(**_with_schedules()), "set_enabled", kind="trigger", id=77,
                      enabled=False)
    assert reply["success"] is True and "confirmed" not in reply


def test_an_enabled_flag_that_cannot_be_read_does_not_stop_it(automations):
    class Blind:
        id, name = 77, "Hall Motion"

        @property
        def enabled(self):
            raise RuntimeError("cannot say")
    sys.modules["indigo"].triggers[77] = Blind()
    sys.modules["indigo"].trigger.enable = lambda *_a, **_k: None
    reply = call_tool(_ctx(**_with_schedules()), "set_enabled", kind="trigger", id=77,
                      enabled=False, duration_seconds=60)
    assert reply["success"] is True and reply["previous_enabled"] is None
    assert "confirmed" not in reply


@pytest.mark.parametrize("name", ["delay_seconds", "duration_seconds"])
def test_set_enabled_refuses_part_seconds(automations, name):
    reply = call_tool(_ctx(**_with_schedules()), "set_enabled", kind="trigger", id=77,
                      enabled=False, **{name: 0.5})
    assert reply["success"] is False and name in reply["error"]
    assert automations.sent == []
