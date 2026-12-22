#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_changes_from_log_and_history.py
# Description: "What switched that light?" finds the changes that left no line
#              in the event log beside those that did, counts none twice, and
#              does not put a change down to a run that had nothing to do.
# Author:      CliveS & Claude Opus 5.6
# Date:        22-12-2026
# Version:     1.0

import json

import pytest

import made_up_houses as mh
from mcp_server.tools.automation_detail import change_engine as engine
from mcp_server.tools.automation_detail import change_words as words
from mcp_server.tools.automation_detail.device_control_map import state_event_matcher

DAY = 86400
BOTH = "event log and SQL Logger history"


def _house(log=(), automations=(), rows=None, device=mh.LAMP, plugin=mh.OWN_PLUGIN):
    return mh.House("both", None, log, automations, device=device, plugin=plugin,
                    history={device: rows} if rows else None)


def _on(at, on=1, level=None):
    values = {"onoffstate": on}
    if level is not None:
        values["brightnesslevel"] = level
    return at, values


def _all(house, tmp_path, monkeypatch, **extra):
    """explain_device_changes, and its events as (seconds from the change asked
    about, words, cause), oldest first."""
    out = mh.ask(house, "explain_device_changes", tmp_path, monkeypatch, **extra)
    events = []
    for e in reversed(out["events"]):
        when = engine.datetime.datetime.strptime(e["time"][:19], "%Y-%m-%d %H:%M:%S")
        events.append((round((when - house.when).total_seconds()), e["what"],
                       (e["likely_cause"] or {}).get("name")))
    return out, events


def _one(house, tmp_path, monkeypatch, **extra):
    return mh.ask(house, mh.ONE, tmp_path, monkeypatch, **extra)


# ── Both records ─────────────────────────────────────────────────────────────

def test_a_press_the_log_says_nothing_of_is_found_beside_a_logged_command(tmp_path, monkeypatch):
    house = _house([(1500, "Example Lamps", 'sent "Reading Lamp" off')],
                   rows=[_on(-DAY, 0), _on(-3600), _on(-1800, 0), _on(0), _on(1500, 0)])
    out, events = _all(house, tmp_path, monkeypatch)
    assert [e[:2] for e in events] == [(-3600, "turned on"), (-1800, "turned off"),
                                       (0, "turned on"), (1500, "sent off")]
    assert out["change_count"] == 4 and out["change_source"] == BOTH
    assert any(n.startswith("3 of the changes left no line in the event log. They come")
               for n in out["notes"]), out["notes"]
    one = _one(house, tmp_path, monkeypatch)
    assert one["success"] and one["target_event"]["what"] == "turned on"
    assert one["target_event"]["seconds_from_around_time"] == 0
    # Asked for the logged one alone, that is all it speaks of.
    out, events = _all(house, tmp_path, monkeypatch, contains="sent")
    assert len(events) == 1 and out["change_source"] == "event log"
    assert "left no line" not in str(out["notes"])


@pytest.mark.parametrize("line_at, words_, row, kept", [
    (-0.4, "on", _on(0), 1),                    # the command, then the state
    (-50, "on", _on(0), 1),                     # a device slow to answer
    (-70, "on", _on(0), 2),                     # too long before to be the same
    (2.5, "status update is on", _on(0), 1),    # the line a moment after
    (6, "status update is on", _on(0), 2),
    (-0.4, "off", _on(0), 2),                   # the other way is another change
    (-0.4, "set brightness to 50%", _on(0, 1, 50), 1),
    (-40, "set brightness to 50%", _on(0, 1, 49), 1),
    (-10, "set brightness to 50%", _on(0, 1, 30), 1),       # on its way there
    (-40, "set brightness to 50%", _on(0, 1, 80), 2),       # somebody else's
    (-40, "on", _on(0, 1, 80), 2)])
def test_what_both_records_have_counts_once(line_at, words_, row, kept, tmp_path, monkeypatch):
    house = _house([(line_at, "Example Lamps", f'sent "Reading Lamp" {words_}')],
                   rows=[_on(-DAY, 0, 0), row])
    out, events = _all(house, tmp_path, monkeypatch)
    assert len(events) == kept == out["change_count"], events
    assert out["change_source"] == ("event log" if kept == 1 else BOTH)


def test_a_line_belongs_to_the_change_it_came_with_and_no_later_one(tmp_path, monkeypatch):
    """On by a command, off by hand, on by hand, all inside the time a line
    may come before its state."""
    house = _house([(-20, "Example Lamps", 'sent "Reading Lamp" on')],
                   rows=[_on(-DAY, 0), _on(-20), _on(-9, 0), _on(0)])
    _, events = _all(house, tmp_path, monkeypatch)
    assert [e[0] for e in events] == [-20, -9, 0]


def test_a_thermostats_line_and_its_slow_state_are_one_change(tmp_path, monkeypatch):
    rows = [(-DAY, {"setpointheat": 17.0}), (0, {"setpointheat": 21.0}),
            (900, {"setpointheat": 19.0})]
    house = _house([(-40, "Example Lamps", 'set "Study Stat" heat setpoint to 21.0'),
                    (880, "Example Lamps", 'set "Study Stat" heat setpoint to 25.0')],
                   rows=rows, device=mh.STAT)
    out, events = _all(house, tmp_path, monkeypatch)
    assert [e[0] for e in events] == [-40, 880, 900], events


def test_a_thermostats_mode_and_its_set_point_are_two_changes(tmp_path, monkeypatch):
    house = _house([(-0.4, "Example Lamps", '"Study Stat" mode is now heat')],
                   rows=[(-DAY, {"setpointheat": 17.0}), (0, {"setpointheat": 21.0})],
                   device=mh.STAT)
    out, events = _all(house, tmp_path, monkeypatch)
    assert len(events) == 2 and out["change_source"] == BOTH, events


def test_history_that_cannot_be_read_is_said_beside_the_logged_changes(tmp_path, monkeypatch):
    out, events = _all(_house([mh.lamp("on")]), tmp_path, monkeypatch)
    assert len(events) == 1 and out["change_source"] == "event log"
    assert "without a line in the event log was not checked" in " ".join(out["notes"])


def test_a_reading_in_the_display_state_is_not_a_change(tmp_path, monkeypatch):
    def setup(h):
        devices = h.device_control_map.devices_provider()
        next(d for d in devices if d.id == mh.STAT).displayStateId = "temperatureInputsAll"
        h.device_control_map.devices_provider = lambda: devices
    rows = [(-DAY, {"temperatureinputsall": "14", "hvacmode": "off"}),
            (-600, {"temperatureinputsall": "14.5"}), (-300, {"temperatureinputsall": "14.0, 15"}),
            (0, {"hvacmode": "heat"})]
    house = _house(rows=rows, device=mh.STAT)
    out, events = _all(house, tmp_path, monkeypatch, setup=setup)
    assert len(events) == 1 and "heat" in events[0][1], events


def test_two_rows_of_one_second_are_read_in_the_order_they_were_written(tmp_path, monkeypatch):
    house = _house(rows=[_on(-DAY, 0), _on(0, 1), _on(0.4, 0)])
    _, events = _all(house, tmp_path, monkeypatch)
    assert [e[1] for e in events] == ["turned on", "turned off"], events


@pytest.mark.parametrize("state", ["lastUserPinUsed", "lastUserCode", "doorCode"])
def test_a_code_in_the_display_state_is_not_given_in_a_change(state, tmp_path, monkeypatch):
    def setup(h):
        devices = h.device_control_map.devices_provider()
        gate = next(d for d in devices if d.id == mh.GATE)
        gate.displayStateId, gate.states = state, {state: "9999"}
        h.device_control_map.devices_provider = lambda: devices
    rows = [(-DAY, {state.lower(): "4821"}), (0, {state.lower(): "9999"})]
    house = _house(rows=rows, device=mh.GATE, plugin=mh.DOOR_PLUGIN)
    for tool in ("explain_device_changes", mh.ONE):
        for extra in ({}, {"contains": "9999"} if tool == "explain_device_changes" else {}):
            text = json.dumps(mh.ask(house, tool, tmp_path, monkeypatch, setup, **extra))
            assert "4821" not in text and "9999" not in text.replace('"contains": "9999"', "")
            assert "was not checked" in text        # and never "it did not change"


@pytest.mark.parametrize("wanted, value, fires", [
    ("20", 20.0, True), ("20.0", 20, True), ("20", "20", True), ("20", 21.0, False),
    ("heat", "Heat", True), ("heat", 1.0, False), ("", 0.0, False)])
def test_a_trigger_set_to_a_number_fires_on_the_stored_one(wanted, value, fires):
    assert state_event_matcher(112, wanted)(value) is fires
    assert state_event_matcher(113, wanted)(value) is not fires


def test_the_first_day_that_the_log_was_read_from_is_said(tmp_path, monkeypatch):
    house = _house([mh.lamp("on")])
    said = "so what ran before that day was not looked for"
    assert said in " ".join(_all(house, tmp_path, monkeypatch, days=14)[0]["notes"])
    assert said not in " ".join(_all(house, tmp_path, monkeypatch, days=2)[0]["notes"])


# ── A run that did nothing ───────────────────────────────────────────────────

HALF = mh.auto("trigger", "Porch Lamp Half", ("level", {"percent": 50}))
ON = mh.auto("trigger", "Porch Lamp On", ("on",))
OFF = mh.auto("schedule", "Lamp Out", ("off",))


def _ran(at, auto):
    return at, "Trigger" if auto.kind == "trigger" else "Schedule", auto.name


@pytest.mark.parametrize("auto, ran, rows, why", [
    # Already at 50%, and a hand sets 80%.
    (HALF, -10, [_on(-DAY, 1, 50), (0, {"brightnesslevel": 80})], "does not fit"),
    (HALF, -4, [_on(-DAY, 1, 20), (-60, {"brightnesslevel": 50}), (0, {"brightnesslevel": 80})],
     "does not fit"),
    # On already when it ran; then off and on by hand.
    (ON, -50, [_on(-DAY), _on(-20, 0), _on(0)], "changed the other way after it ran"),
    (ON, -12, [_on(-DAY), _on(-6, 0), _on(0)], "changed the other way after it ran"),
    # Off already when it ran; then on and off by hand.
    (OFF, -40, [_on(-DAY, 0), _on(-20), _on(0, 0)], "changed the other way after it ran")])
def test_a_run_with_nothing_to_do_is_not_the_cause_of_a_later_change(auto, ran, rows, why,
                                                                     tmp_path, monkeypatch):
    house = _house([_ran(ran, auto)], [auto], rows)
    out, events = _all(house, tmp_path, monkeypatch)
    assert events[-1][0] == 0 and events[-1][2] is None, events
    one = _one(house, tmp_path, monkeypatch)
    assert one["likely_cause"] is None and "possible_causes" not in one
    assert why in next(c for c in one["candidates"])["not_the_cause"], one["candidates"]


@pytest.mark.parametrize("ran, rows, blamed", [
    # What it was before is not known, so 80% may be a step on the way to 50%
    # just after the run, and no more than that.
    (-3, [(0, {"brightnesslevel": 80})], True), (-10, [(0, {"brightnesslevel": 80})], False),
    # On its way from 10% to 50%, for as long as a slow dimmer takes.
    (-12, [_on(-DAY, 1, 10), (0, {"brightnesslevel": 30})], True),
    (-20, [_on(-DAY, 1, 10), (0, {"brightnesslevel": 30})], False)])
def test_a_level_on_the_way_is_one_soon_after_the_run(ran, rows, blamed, tmp_path, monkeypatch):
    one = _one(_house([_ran(ran, HALF)], [HALF], rows), tmp_path, monkeypatch)
    assert (one["likely_cause"] is not None) is blamed and "possible_causes" not in one
    if not blamed:
        assert "does not fit" in one["candidates"][0]["not_the_cause"]


@pytest.mark.parametrize("level, possible", [(50, True), (80, False)])
def test_a_hidden_automation_is_possible_only_for_the_level_it_sets(level, possible, tmp_path,
                                                                    monkeypatch):
    hidden = mh.auto("trigger", "Night Half", ("level", {"percent": 50}), hidden=True)
    one = _one(_house([], [hidden], [(0, {"brightnesslevel": level})]), tmp_path, monkeypatch)
    assert ("possible_causes" in one) is possible


@pytest.mark.parametrize("ago, blamed", [(14, True), (16, False)])
def test_a_step_of_indigos_own_that_ran_long_before_is_only_possible(ago, blamed, tmp_path,
                                                                     monkeypatch):
    house = _house([_ran(-ago, ON)], [ON], [_on(-DAY, 0), _on(0)])
    one = _one(house, tmp_path, monkeypatch)
    assert (one["likely_cause"] or {}).get("name") == ("Porch Lamp On" if blamed else None)
    if not blamed:
        assert [p["name"] for p in one["possible_causes"]] == ["Porch Lamp On"]
        assert "Porch Lamp On, which ran well before and may change it" in str(one["notes"])


@pytest.mark.parametrize("ago, blamed", [(29, True), (32, False)])
def test_a_lock_is_given_longer(ago, blamed, tmp_path, monkeypatch):
    lock = mh.auto("trigger", "Lock Up", ("lock",), device=mh.GATE)
    house = _house([_ran(-ago, lock)], [lock], [(-DAY, {"locked": 0}), (0, {"locked": 1})],
                   device=mh.GATE, plugin=mh.DOOR_PLUGIN)
    one = _one(house, tmp_path, monkeypatch)
    assert (one["likely_cause"] or {}).get("name") == ("Lock Up" if blamed else None)


def test_a_thermostat_may_take_as_long_as_it_likes(tmp_path, monkeypatch):
    warm = mh.auto("trigger", "Warm Study", ("setpoint", {"degrees": 21}), device=mh.STAT)
    house = _house([_ran(-55, warm)], [warm],
                   [(-DAY, {"setpointheat": 17.0}), (0, {"setpointheat": 21.0})], device=mh.STAT)
    assert _one(house, tmp_path, monkeypatch)["likely_cause"]["name"] == "Warm Study"


@pytest.mark.parametrize("percent, rows, wanted", [
    (50, [_on(-DAY, 0, 0), _on(0, 1, 12), (4, {"brightnesslevel": 31}),
          (8, {"brightnesslevel": 50})], [True] * 3),
    # Down from 80%, and the hand's own 90% a moment later.
    (20, [_on(-DAY, 1, 60), (-900, {"brightnesslevel": 80}), (0, {"brightnesslevel": 55}),
          (4, {"brightnesslevel": 20}), (8, {"brightnesslevel": 90})], [False, True, True, False]),
    # A level past the one it was sent to is not on the way there.
    (50, [_on(-DAY, 0, 0), _on(0, 1, 90)], [False])])
def test_a_slow_dimmer_passes_other_levels_on_its_way(percent, rows, wanted, tmp_path,
                                                      monkeypatch):
    fade = mh.auto("trigger", "Fade", ("level", {"percent": percent}))
    house = _house([_ran(-1, fade)], [fade], rows)
    _, events = _all(house, tmp_path, monkeypatch)
    assert [e[2] == "Fade" for e in events] == wanted, events


def test_claude_bridges_own_level_is_compared_as_well(tmp_path, monkeypatch):
    def named(level):
        house = _house(rows=[_on(-DAY, 1, 50), (0, {"brightnesslevel": level})])
        house.claude = [(-1, "device_control", {"device": mh.LAMP, "action": "brightness",
                                                "value": 40})]
        return (_one(house, tmp_path, monkeypatch)["likely_cause"] or {}).get("name")
    assert named(40) == "Claude Bridge" and named(80) is None


def test_a_script_that_only_switches_on_is_possible_after_the_lamp_went_off(tmp_path,
                                                                            monkeypatch):
    """Its code may wait before it acts, so it is not ruled out."""
    script = mh.auto("trigger", "Porch Job", ("code", {
        "source": f"import indigo\nindigo.device.turnOn({mh.LAMP})\n"}))
    house = _house([_ran(-50, script)], [script], [_on(-DAY), _on(-20, 0), _on(0)])
    one = _one(house, tmp_path, monkeypatch)
    assert one["likely_cause"] is None
    assert [p["name"] for p in one["possible_causes"]] == ["Porch Job"]


@pytest.mark.parametrize("what, level", [
    ("brightness 80%", 80.0), ("turned on at 40%", 40.0), ("sent set brightness to 25.5%", 25.5),
    ("status update is on, battery level 84%", None), ("turned on", None),
    ("brightness 30%, was 80%", 30.0)])
def test_the_level_in_a_changes_words(what, level):
    assert words.change_level(what) == level


@pytest.mark.parametrize("what, level", [
    ("brightness 30%, was 80%", 80.0), ("turned on at 40%", 0.0), ("turned on", 0.0),
    (f"turned on at 40%, {words.UNKNOWN_BEFORE}", None), ("sent on", None), ("turned off", None)])
def test_the_level_it_had_before(what, level):
    assert words.level_before(what) == level


def test_going_off_slowly_is_the_off_steps_work(tmp_path, monkeypatch):
    house = _house([_ran(-1, OFF)], [OFF],
                   [_on(-DAY, 1, 80), (0, {"brightnesslevel": 40}), _on(4, 0, 0)])
    _, events = _all(house, tmp_path, monkeypatch)
    assert [e[1:] for e in events] == [("brightness 40%, was 80%", "Lamp Out"),
                                       ("turned off", "Lamp Out")]
    house = _house([_ran(-1, OFF)], [OFF], [_on(-DAY, 1, 80), (0, {"brightnesslevel": 95})])
    assert _all(house, tmp_path, monkeypatch)[1][0][2] is None


# ── When the log could not be read ───────────────────────────────────────────

def test_the_summary_does_not_say_nothing_was_logged_when_the_log_was_not_read(tmp_path,
                                                                                monkeypatch):
    def setup(h):
        for path in (tmp_path / "Logs").iterdir():
            path.unlink()
    house = _house(rows=[_on(-DAY, 0), _on(0)])
    out = mh.ask(house, "explain_device_changes", tmp_path, monkeypatch, setup)
    assert out["change_count"] == 1 and "could not be read" in out["by_cause"][0]["cause"]
    assert "nothing logged" not in out["by_cause"][0]["cause"]


# ── A lamp that fades out, and a hand on the dimmer ──────────────────────────

SENT_OFF = (-5.5, "Example Lamps", 'sent "Reading Lamp" off')
FADE = [_on(-DAY, 1, 100), (-5, {"brightnesslevel": 60}), (-2, {"brightnesslevel": 20}),
        _on(0, 0, 0)]
OPENS = mh.auto("trigger", "Lamp Script Off", ("code", {"source": f"indigo.device.turnOff({mh.LAMP})"}))
TO_NOTHING = mh.auto("trigger", "Dim To Nothing", ("level", {"percent": 0}))


@pytest.mark.parametrize("auto", [OFF, OPENS, TO_NOTHING])
def test_a_fade_out_is_one_change_beside_its_command(auto, tmp_path, monkeypatch):
    out, events = _all(_house([_ran(-6, auto), SENT_OFF], [auto], FADE), tmp_path, monkeypatch)
    assert [e[1:] for e in events] == [("sent off", auto.name)], events
    assert out["change_count"] == 1
    one = _one(_house([_ran(-6, auto), SENT_OFF], [auto], FADE), tmp_path, monkeypatch)
    assert one["likely_cause"]["name"] == auto.name


@pytest.mark.parametrize("auto", [OFF, OPENS, TO_NOTHING])
def test_a_fade_out_with_no_line_is_all_the_work_of_the_run(auto, tmp_path, monkeypatch):
    _, events = _all(_house([_ran(-6, auto)], [auto], FADE), tmp_path, monkeypatch)
    assert [e[2] for e in events] == [auto.name] * len(events) and len(events) >= 2, events
    assert events[-1][1] == "turned off"


def test_a_long_fade_and_claude_bridges_own_off_count_once(tmp_path, monkeypatch):
    slow = [_on(-DAY, 1, 100), (-9, {"brightnesslevel": 80}), (-5, {"brightnesslevel": 40}),
            _on(3, 0, 0)]
    out, events = _all(_house([_ran(-10, OFF), (-9.5, *SENT_OFF[1:])], [OFF], slow),
                       tmp_path, monkeypatch)
    assert out["change_count"] == 1 and events[0][2] == "Lamp Out"
    house = _house([SENT_OFF], [], FADE)
    house.claude = [(-5.6, "device_control", {"device": mh.LAMP, "action": "off"})]
    out, events = _all(house, tmp_path, monkeypatch)
    assert [e[1:] for e in events] == [("sent off", "Claude Bridge")]


@pytest.mark.parametrize("level", [80, 20])
def test_a_hand_on_the_dimmer_just_after_a_command_is_a_change(level, tmp_path, monkeypatch):
    rows = [_on(-DAY, 0, 0), _on(-8, 1, 50), (0, {"brightnesslevel": level})]
    log = [_ran(-8.4, HALF), (-8, "Example Lamps", 'sent "Reading Lamp" set brightness to 50%')]
    _, events = _all(_house(log, [HALF], rows), tmp_path, monkeypatch)
    assert [e[1:] for e in events] == [("sent set brightness to 50%", HALF.name),
                                       (f"brightness {level}%, was 50%", None)]


def test_a_hand_that_dims_a_lamp_just_after_an_on_is_a_change(tmp_path, monkeypatch):
    rows = [_on(-DAY, 0, 0), _on(-8, 1, 100), (0, {"brightnesslevel": 40})]
    _, events = _all(_house([(-8, "Example Lamps", 'sent "Reading Lamp" on')], [], rows),
                     tmp_path, monkeypatch)
    assert [e[1] for e in events] == ["sent on", "brightness 40%, was 100%"]


@pytest.mark.parametrize("ran, rows, named", [
    # A script's slow way up, seen in steps.
    (-1, [_on(-DAY, 0, 0), _on(0, 1, 12), (4, {"brightnesslevel": 31}),
          (8, {"brightnesslevel": 50})], [True] * 3),
    # Up, and then a hand that takes it down again.
    (-1, [_on(-DAY, 0, 0), _on(0, 1, 60), (6, {"brightnesslevel": 20})], [True, False]),
    # Too long after to be a slow way up.
    (-1, [_on(-DAY, 0, 0), _on(0, 1, 12), (20, {"brightnesslevel": 50})], [True, False])])
def test_what_a_script_does_slowly_is_all_its_work(ran, rows, named, tmp_path, monkeypatch):
    lit = mh.auto("trigger", "Lamp Script", ("code", {
        "source": f"indigo.dimmer.setBrightness({mh.LAMP}, value=indigo.variables[7].getValue(int))"}))
    _, events = _all(_house([_ran(ran, lit)], [lit], rows), tmp_path, monkeypatch)
    assert [e[2] == lit.name for e in events] == named, events


@pytest.mark.parametrize("ran, named", [(-10, True), (-40, False)])
def test_a_scripts_off_is_not_a_hand_dimming_it_later(ran, named, tmp_path, monkeypatch):
    rows = [_on(-DAY, 1, 80), (0, {"brightnesslevel": 30})]
    _, events = _all(_house([_ran(ran, OPENS)], [OPENS], rows), tmp_path, monkeypatch)
    assert (events[0][2] == OPENS.name) is named


@pytest.mark.parametrize("line", ["on", "set brightness to 100%"])
def test_levels_on_the_way_up_belong_to_the_command(line, tmp_path, monkeypatch):
    rows = [_on(-DAY, 0, 0), _on(0, 1, 12), (5, {"brightnesslevel": 60}),
            (10, {"brightnesslevel": 100})]
    out, events = _all(_house([(-0.4, "Example Lamps", f'sent "Reading Lamp" {line}')], [], rows),
                       tmp_path, monkeypatch)
    assert out["change_count"] == 1, events


def test_a_lamp_that_comes_on_at_its_old_level_first(tmp_path, monkeypatch):
    rows = [_on(-DAY, 0, 0), _on(0, 1, 100), (1, {"brightnesslevel": 50})]
    _, events = _all(_house([_ran(-0.4, HALF)], [HALF], rows), tmp_path, monkeypatch)
    assert events == [(0, "turned on at 50%", HALF.name)]
    rows = [_on(-DAY, 0), _on(0, 1), (1, {"brightnesslevel": 50})]
    _, events = _all(_house([_ran(-0.4, HALF)], [HALF], rows), tmp_path, monkeypatch)
    assert events == [(0, "turned on at 50%", HALF.name)]


def test_off_and_on_again_by_hand_is_not_the_run_a_second_time(tmp_path, monkeypatch):
    for ran, first, out in ((-9, -8, -4), (-5.4, -5, -3)):
        rows = [_on(-DAY, 0, 0), _on(first, 1, 50), _on(out, 0, 0), _on(0, 1, 50)]
        _, events = _all(_house([_ran(ran, HALF)], [HALF], rows), tmp_path, monkeypatch)
        assert [e[2] for e in events] == [HALF.name, None, None], ran


@pytest.mark.parametrize("junk", ["nan", "--", float("inf"), True])
def test_a_level_that_is_no_number_is_left_out(junk, tmp_path, monkeypatch):
    rows = [_on(-DAY, 0, 0), _on(0, 1, junk)]
    _, events = _all(_house([_ran(-0.4, ON)], [ON], rows), tmp_path, monkeypatch)
    assert events[0][1] == ("turned on at 1%" if junk is True else "turned on")
    assert events[0][2] == ON.name


@pytest.mark.parametrize("what, later, settled", [
    ("turned on at 100%", "brightness 50%, was 100%", "turned on at 50%"),
    ("turned on", "brightness 50%, was 10%", "turned on at 50%"),
    ("brightness 60%, was 80%", "brightness 40%, was 60%", "brightness 40%, was 80%"),
    ("turned on at 40%", "turned on", "turned on at 40%"), ("turned off", "turned off", "turned off")])
def test_the_level_a_change_settled_at(what, later, settled):
    assert words.settled_at(what, later) == settled
