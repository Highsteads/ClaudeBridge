#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_what_switched_it.py
# Description: "What switched that light?", asked of made-up houses whose true
#              cause is known, through both tools that answer it. A wrong cause
#              is worse than "cannot tell", so none at all is allowed.
# Author:      CliveS & Claude Opus 5.6
# Date:        22-12-2026
# Version:     1.0

import builtins
import datetime

import pytest

import made_up_houses as mh
from mcp_server.tools.automation_detail import change_words as words
from test_history_postgres import fake_pg

TOOLS = ("explain_device_changes", mh.ONE)
HOUSES = {house.name: n for n, house in enumerate(mh.houses())}


def _house(name):
    return mh.houses()[HOUSES[name]]


def test_the_library_is_big_enough_and_has_no_two_houses_alike():
    assert len(HOUSES) == len(mh.houses()) >= 25
    truths = [house.truth for house in mh.houses()]
    assert truths.count(None) >= 10 and len([t for t in truths if t]) >= 10


@pytest.mark.parametrize("tool", TOOLS)
@pytest.mark.parametrize("name", list(HOUSES))
def test_the_right_cause_or_an_honest_cannot_tell(name, tool, tmp_path, monkeypatch):
    house = _house(name)
    reply = mh.ask(house, tool, tmp_path, monkeypatch)
    assert mh.judge(house, tool, reply) in ("right", "cannot tell"), reply
    if house.could_be:
        assert house.could_be in mh.answer(house, tool, reply)[1], reply
    if house.changes is not None and tool == "explain_device_changes":
        assert reply["change_count"] == house.changes, reply["events"]


# ── What counts as a change ──────────────────────────────────────────────────

@pytest.mark.parametrize("said, change", [
    ("sent on", True), ("received status update is off", True), ("is opening", True),
    ("received unlocked by code 2", True), ("sent set brightness to 0", True),
    ("sent set heat setpoint to 21.0", True), ("received status update main mode is heat", True),
    ("received status update is on, battery level 84%", True), ("power off", True),
    ("received status update battery level 84%", False), ("sent status request", False),
    ("sent raw command [2B 01 01 EA 5C]", False), ("received wakeup notification", False),
    ("sent on failed (no ack)", False), ("configuration parameter 5 is on", False),
    ("command confirmed", False), ("is on-line", False), ("is off-line", False),
    ("listening on port 80", False), ("added open state", False),
    ("received status update power is 40 W", False),
    ("was opened", True), ("was closed", True), ("was unlocked by code 2", True),
    (", was locked", True), ("motion seen, was turned on", True),
    ("set to 50%", True), ("sent 50%", True), ("toggle", True), ("toggled", True),
    ("set speed to high", True), ("armed", True), ("is disarmed", True),
    ("on (requested by app)", True), ("was turned off after timeout", True),
    ("turned on by request", True), ("turned on at 40% (retry 1)", True),
    ("mode is heat (requested by app)", True),
    ("is at 84% charge", False), ("humidity is 50%", False), ("sent request", False),
    ("requested status", False), ("status request (is on)", False), ("sent on timed out", False),
    ("on timeout", False), ("retrying", False), ("config set to on", False)])
def test_which_words_are_a_change(said, change):
    assert words.is_change(said) is change


@pytest.mark.parametrize("said, way", [
    ("sent set brightness to 0", "off"), ("brightness 0%", "off"), ("brightness 0.5%", "on"),
    ("received confirmed off", "off"), ("command confirmed", None), ("changed from on to off", "off"),
    ("doorState is now closed, was opening", "closed"), ("received unlocked", "unlocked"),
    ("sent locked", "locked"), ("was unlocked by code 2", "unlocked"), ("off (was on)", "off"),
    ("is jammed, was open", None), ("was on, now off", "off"), ("was on and is off", "off"),
    ("disarmed", "disarmed"), ("armed away", "armed"), ("set to 50%", "on"), ("sent 0%", "off"),
    ("toggled", None)])
def test_which_way_a_change_went(said, way):
    assert words.change_direction(said) == way


@pytest.mark.parametrize("one, other, answer", [
    ("on", "off", "opposite"), ("open", "closed", "opposite"), ("locked", "unlocked", "opposite"),
    ("armed", "disarmed", "opposite"), ("on", "unlocked", "opposite"),
    ("off", "locked", "opposite"), ("on", "locked", "same"), ("off", "unlocked", "same"),
    ("on", "on", "same"), ("on", "closed", "unknown"), (None, "on", "unknown")])
def test_two_directions_compared(one, other, answer):
    assert words.compare_directions(one, other) == answer
    assert words.compare_directions(other, one) == answer


@pytest.mark.parametrize("code, way", [
    ("indigo.device.turnOn(1)", "on"), ("indigo.device.turnOff(1)", "off"),
    ("indigo.device.turnOn(1)\nindigo.device.turnOff(2)", "either"),
    ("indigo.device.toggle(1)", "either"), ("print(indigo.devices[1].onState)", None),
    ("indigo.device.turnOn(1, duration=60)", "either"),
    ("indigo.dimmer.setBrightness(1, value=0)", "off"),
    ("indigo.dimmer.setBrightness(1, 40)", "on"),
    ("indigo.dimmer.setBrightness(1, value=level)", "either"),
    ("indigo.device.turnOn(1)\nplugin.executeAction('x')", "either"),
    ("# indigo.device.turnOff(1)\nindigo.device.turnOn(1)", "on"),
    ("indigo.device.lock(1)", "locked"), ("indigo.device.unlock(1)", "unlocked"), (None, None)])
def test_what_a_script_can_do(code, way):
    assert words.code_direction(code) == way


def test_a_short_word_asked_for_is_matched_whole():
    assert not words.matches_wanted("received confirmed off", "on")
    assert words.matches_wanted("sent on", "ON")
    assert words.matches_wanted("sent set brightness to 5", "bright")
    assert words.matches_wanted("now locked, was unlocked", "locked")
    assert not words.matches_wanted("now unlocked, was locked", "locked")


@pytest.mark.parametrize("asked, times", [("on", 1), ("off", 1), ("bright", 1)])
def test_contains_picks_the_right_changes(asked, times, tmp_path, monkeypatch):
    house = mh.House("three", None, [
        mh.lamp("on"), (60, "Example Lamps", 'sent "Reading Lamp" set brightness to 30'),
        (120, "Example Lamps", 'received "Reading Lamp" confirmed off')])
    out = mh.ask(house, "explain_device_changes", tmp_path, monkeypatch, contains=asked)
    assert out["change_count"] == times


def test_a_list_states_own_word_is_a_change(tmp_path, monkeypatch):
    house = mh.House("a door that jams", None, [(0, "Barn Doors", "Barn door is jammed")],
                     device=mh.DOOR, plugin=mh.DOOR_PLUGIN)

    def setup(h):
        for dev in (devices := h.device_control_map.devices_provider()):
            if dev.id == mh.DOOR:
                dev.states = {"doorState": "closed", "doorState.jammed": False}
        h.device_control_map.devices_provider = lambda: devices
    out = mh.ask(house, "explain_device_changes", tmp_path, monkeypatch, setup)
    assert [e["what"] for e in out["events"]] == ["is jammed"]


def test_lines_left_out_are_counted(tmp_path, monkeypatch):
    out = mh.ask(_house("battery and raw lines hide the real change"), "explain_device_changes",
                 tmp_path, monkeypatch)
    assert any(n.startswith("2 other log lines naming it are not changes") for n in out["notes"])


# ── Stored history ───────────────────────────────────────────────────────────

def _postgres(monkeypatch):
    from mcp_server.tools.plugin_dev_tools import plugin_dev_tools_handler as mod

    def setup(_h):
        monkeypatch.setattr(mod, "_sql_logger_type", lambda: "postgresql")
        monkeypatch.setattr(mod, "_pg_connect", lambda: fake_pg(mod, mod._sql_logger_db()))
    return setup


@pytest.mark.parametrize("database", ["sqlite", "postgresql"])
@pytest.mark.parametrize("name, before", [
    ("one change, and it is the first row in the window", True),
    ("a table that starts with the change", False)])
def test_the_oldest_change_in_the_window_counts(name, before, database, tmp_path, monkeypatch):
    setup = _postgres(monkeypatch) if database == "postgresql" else None
    out = mh.ask(_house(name), "explain_device_changes", tmp_path, monkeypatch, setup)
    assert out["change_count"] == 1 and out["change_source"] == "SQL Logger history", out
    said = out["events"][0]["what"]
    assert said == ("turned on" if before else
                    "turned on, from an earlier value that is not known")


@pytest.mark.parametrize("database", ["sqlite", "postgresql"])
def test_a_read_cut_short_still_knows_the_value_before(database, tmp_path, monkeypatch):
    house = mh.House("blinks", None, history={mh.LAMP: [
        (n * 60 - 600, {"onoffstate": n % 2}) for n in range(8)]})

    def setup(h):
        from mcp_server.tools.plugin_dev_tools import plugin_dev_tools_handler as mod
        if database == "postgresql":
            _postgres(monkeypatch)(h)
        monkeypatch.setattr(mod._hw, "MAX_LIMIT", 3)
    out = mh.ask(house, "explain_device_changes", tmp_path, monkeypatch, setup)
    assert [e["what"] for e in out["events"]] == ["turned on", "turned off", "turned on"]
    assert any("only changes from" in n for n in out["notes"])


REFUSED = {"success": False, "ran_out_of_time": True, "error": "The time ran out."}
NOTHING_YET = {"success": True, "rows": [], "value_before": {}}


def _cut(reply):
    """The same read, had it stopped part way."""
    return {**reply, "truncated": True, "ran_out_of_time": True,
            "searched_to": "2026-12-01 08:00:00"} if reply["success"] else reply


def _reads(device, change):
    """A setup: what is read for this device is changed on the way."""
    def setup(h):
        read = h.device_control_map.history_reader
        h.device_control_map.history_reader = lambda did, *more: (
            change(read(did, *more)) if did == device else read(did, *more))
    return setup


@pytest.mark.parametrize("tool", TOOLS)
def test_a_change_found_before_the_time_ran_out_is_given(tool, tmp_path, monkeypatch):
    house = _house("one change, and it is the first row in the window")
    out = mh.ask(house, tool, tmp_path, monkeypatch, _reads(mh.LAMP, _cut))
    assert mh.judge(house, tool, out) == "right" and out["change_source"] == "SQL Logger history"
    said, = [n for n in out["notes"] if "Time ran out" in n]
    assert "so changes up to 2026-12-01 08:00:00 were not looked for" in said
    assert "Ask again in a moment" in said
    assert "more rows than one read takes" not in str(out["notes"])


@pytest.mark.parametrize("change, words_used", [
    (lambda reply: _cut(NOTHING_YET), "changes up to 2026-12-01 08:00:00 were not looked for"),
    (lambda reply: dict(REFUSED), "could not be read in the time allowed, so whether Reading Lamp "
                                  "changed without a line in the event log was not checked")])
@pytest.mark.parametrize("tool", TOOLS)
def test_a_history_not_read_in_time_is_never_no_change(tool, change, words_used, tmp_path,
                                                       monkeypatch):
    out = mh.ask(_house("one change, and it is the first row in the window"), tool, tmp_path,
                 monkeypatch, _reads(mh.LAMP, change))
    assert any(words_used in n and "Ask again in a moment" in n for n in out["notes"]), out["notes"]
    if tool == mh.ONE:
        assert out["success"] is False
    else:
        assert out["change_count"] == 0 and out["change_source"] == "not checked"
        assert not any("No change to" in n for n in out["notes"])


@pytest.mark.parametrize("tool", TOOLS)
@pytest.mark.parametrize("change", [lambda reply: _cut(NOTHING_YET), lambda reply: dict(REFUSED)])
def test_a_watched_sensor_not_read_in_time_is_named(tool, change, tmp_path, monkeypatch):
    out = mh.ask(_house("a hidden trigger, seen through its sensor"), tool, tmp_path, monkeypatch,
                 _reads(mh.SENSOR, change))
    said, = [n for n in out["notes"] if "history of Porch Sensor" in n]
    assert "read only in part, or not at all" in said and "may be missing as a cause" in said


@pytest.mark.parametrize("whole, said", [
    (True, "so on and off changes up to 2026-12-01 08:00:00 were not looked for"),
    (False, "so changes up to 2026-12-01 09:30:00 were not looked for")])
def test_a_door_whose_on_and_off_was_read_only_in_part(whole, said, tmp_path, monkeypatch):
    def change(reply):
        if "doorstate" not in str(reply.get("rows")):
            return _cut(NOTHING_YET)
        return reply if whole else {**_cut(reply), "searched_to": "2026-12-01 09:30:00"}
    out = mh.ask(_house("a door, by its stored state"), "explain_device_changes", tmp_path,
                 monkeypatch, _reads(mh.DOOR, change))
    assert [e["what"] for e in out["events"]] == ["doorState is now open, was closed"]
    assert any(said in n for n in out["notes"]), out["notes"]


def test_no_other_columns_are_read_once_the_time_has_run_out(tmp_path, monkeypatch):
    asked = []

    def setup(h):
        h.device_control_map.history_reader = lambda did, hours, columns, seconds: (
            asked.append(columns) or dict(REFUSED))
    out = mh.ask(_house("a door, by its stored state"), "explain_device_changes", tmp_path,
                 monkeypatch, setup)
    assert asked == [["onoffstate", "brightnesslevel"]]
    assert any("in the time allowed" in n for n in out["notes"]) and not out["events"]


def test_the_reads_of_one_answer_share_the_time(tmp_path, monkeypatch):
    from mcp_server.tools.automation_detail import change_engine, history_reads
    asked = []

    def setup(h):
        read = h.device_control_map.history_reader
        h.device_control_map.history_reader = lambda *a: asked.append(a) or read(*a)
    house = mh.House("both read", None, [], [
        mh.auto("trigger", f"Hidden {n}", ("on",), hidden=True) for n in range(3)],
        history={mh.LAMP: [(0, {"onoffstate": 1})], mh.SENSOR: [(0, {"onoffstate": 1})]})
    mh.ask(house, "explain_device_changes", tmp_path, monkeypatch, setup)
    assert sorted((a[0], a[2]) for a in asked) == sorted([
        (mh.LAMP, ["onoffstate", "brightnesslevel"]), (mh.LAMP, ["onoffstate"]),
        (mh.SENSOR, ["onoffstate"])]), "three triggers watch one sensor: it is read once"
    assert all(0 < a[3] <= history_reads.SECONDS / 2 for a in asked)
    asked.clear()
    monkeypatch.setattr(change_engine, "HistoryReads",
                        lambda reader, variables: history_reads.HistoryReads(reader, 0))
    out = mh.ask(house, "explain_device_changes", tmp_path, monkeypatch, setup)
    assert asked == [] and any("in the time allowed" in n for n in out["notes"])


def test_a_row_that_repeats_the_value_before_is_no_change(tmp_path, monkeypatch):
    house = mh.House("said twice", None, history={mh.LAMP: [
        (-90000, {"onoffstate": 1}), (0, {"onoffstate": 1})]})
    out = mh.ask(house, "explain_device_changes", tmp_path, monkeypatch)
    assert out["change_count"] == 0 and out["change_source"] == "none found"
    assert any(n.startswith("No change to Reading Lamp was found") for n in out["notes"])


@pytest.mark.parametrize("history", [None, {mh.LAMP: [(0, {"temperature": 4.0})]}])
def test_what_cannot_be_read_is_not_called_no_change(history, tmp_path, monkeypatch):
    house = mh.House("nothing to read", None, history=history)
    out = mh.ask(house, "explain_device_changes", tmp_path, monkeypatch)
    assert out["change_count"] == 0 and out["change_source"] == "not checked"
    assert any("was not checked" in n for n in out["notes"])
    assert not any("No change to" in n for n in out["notes"])


def test_a_flood_of_readings_is_not_a_list_of_changes(tmp_path, monkeypatch):
    out = mh.ask(_house("a door, by its stored state"), "explain_device_changes",
                 tmp_path, monkeypatch)
    assert [e["what"] for e in out["events"]] == ["doorState is now open, was closed"]


# ── The cause ────────────────────────────────────────────────────────────────

def test_a_linked_script_is_named(tmp_path, monkeypatch):
    out = mh.ask(_house("a visible schedule runs a script file"), mh.ONE,
                 tmp_path, monkeypatch)
    assert out["candidates"][0]["relationship"]["role"] == "linked_script"
    assert any("Reading_Lamp_On.py" in e for e in out["likely_cause"]["evidence"])


def test_what_is_ruled_out_says_why(tmp_path, monkeypatch):
    out = mh.ask(_house("the off schedule ran, then a person switched it on"),
                 mh.ONE, tmp_path, monkeypatch)
    assert out["likely_cause"] is None
    assert "does not fit 'sent on'" in out["candidates"][0]["not_the_cause"]
    out = mh.ask(_house("the auto-off reacts to the lamp coming on"), "explain_device_changes",
                 tmp_path, monkeypatch)
    assert "reacted" in out["events"][0]["nearest_activity"]["note"]


def test_a_trigger_on_the_lamp_coming_on_did_not_turn_it_on(tmp_path, monkeypatch):
    """Its line can land just before the line that reports the change."""
    house = mh.House("quick reaction", None, [(-0.1, "Trigger", "Lamp Watch"), mh.lamp("on")],
                     [mh.auto("trigger", "Lamp Watch", ("toggle",), watches=mh.LAMP)])
    for tool in TOOLS:
        assert mh.judge(house, tool, mh.ask(house, tool, tmp_path, monkeypatch)) == "cannot tell"


def test_two_that_fit_equally_are_both_named(tmp_path, monkeypatch):
    house = mh.House("two at once", "Lamp On One", [
        (-0.4, "Trigger", "Lamp On Two"), (-0.3, "Trigger", "Lamp On One"), mh.lamp("on")],
        [mh.auto("trigger", "Lamp On One", ("on",)), mh.auto("trigger", "Lamp On Two", ("on",))])
    cause = mh.ask(house, mh.ONE, tmp_path, monkeypatch)["likely_cause"]
    assert cause["name"] == "Lamp On One" and cause["or_possibly"] == ["Lamp On Two"]


def test_an_unlinked_automation_that_ran_nearer_is_shown_as_well(tmp_path, monkeypatch):
    house = mh.House("a nearer one", "Porch Lamp On", [
        (-3, "Trigger", "Porch Lamp On"), (-0.2, "Trigger", "Boiler Check"), mh.lamp("on")],
        [mh.auto("trigger", "Porch Lamp On", ("on",))])
    event = mh.ask(house, "explain_device_changes", tmp_path, monkeypatch)["events"][0]
    assert event["likely_cause"]["name"] == "Porch Lamp On"
    assert event["nearest_activity"]["name"] == "Boiler Check"


def test_the_words_when_nothing_is_found(tmp_path, monkeypatch):
    hidden = _house("a hidden automation and nothing else to go on")
    out = mh.ask(hidden, mh.ONE, tmp_path, monkeypatch)
    said = " ".join(out["notes"])
    assert "Hidden Lamp On" in out["notes"][0] and "manual" not in said
    assert "change log" in said and "Indigo keeps no record of" in said
    out = mh.ask(hidden, "explain_device_changes", tmp_path, monkeypatch)
    assert out["by_cause"][0]["possible_causes"] == ["Hidden Lamp On"]


def test_a_hidden_schedule_for_another_hour_is_not_possible(tmp_path, monkeypatch):
    house = mh.House("wrong hour", None, [mh.lamp("off")],
                     [mh.auto("schedule", "Hidden Bedtime", ("off",), hidden=True, at=7200)])
    event = mh.ask(house, "explain_device_changes", tmp_path, monkeypatch)["events"][0]
    assert event["likely_cause"] is None and "possible_causes" not in event


def test_a_conditional_hidden_trigger_says_it_has_conditions(tmp_path, monkeypatch):
    house = mh.House("only when dark", "Hidden Lamp On", [mh.lamp("on")],
                     [mh.auto("trigger", "Hidden Lamp On", ("on",), hidden=True,
                              only_if_dark=True)],
                     history={mh.SENSOR: [(-90000, {"onoffstate": 0}), (0, {"onoffstate": 1})]})
    cause = mh.ask(house, "explain_device_changes", tmp_path, monkeypatch)["events"][0][
        "likely_cause"]
    assert any("conditions" in e for e in cause["evidence"])


@pytest.mark.parametrize("tool", TOOLS)
def test_an_unreadable_database_is_said(tool, tmp_path, monkeypatch):
    from mcp_server.mcp_handler import MCPHandler

    def setup(h):
        monkeypatch.setattr(MCPHandler, "_get_db_file_path", staticmethod(lambda: "/nowhere"))
        h.indidb_store._db_path_supplier = lambda: "/nowhere"
        monkeypatch.setattr(h.automation_detail_handler, "_lookup_name",
                            lambda kind, ident: "Reading Lamp" if ident == mh.LAMP else None)
    out = mh.ask(_house("a trigger turns it on"), tool, tmp_path, monkeypatch, setup)
    assert any("database file could not be read" in n for n in out["notes"]), out
    if tool == mh.ONE:
        assert out["structure_source"]["available"] is False
        assert "could not be checked" in out["candidates"][0]["evidence"][-1]
    else:
        assert "could not be checked" in out["events"][0]["nearest_activity"]["note"]


# ── Claude Bridge's own commands, and other plugins' lines ───────────────────

def test_claude_bridge_owns_up_from_its_real_change_log(tmp_path, monkeypatch):
    from mcp_server.security.change_log import ChangeLog
    house = mh.House("a real change log", "Claude Bridge", [mh.lamp("on")])
    log = ChangeLog(str(tmp_path / "written-log"), lambda: {},
                    clock=lambda: house.at(0.4).timestamp())
    log.record(key="desk", tool="device_control", args={"device": mh.LAMP, "action": "on"},
               outcome="ok", duration_ms=120, scope="write")
    log.flush()

    def setup(h):
        h.device_control_map.change_log_reader = log.read
    out = mh.ask(house, mh.ONE, tmp_path, monkeypatch, setup)
    log.stop()
    assert f"Claude Bridge did this at {house.when:%H:%M:%S}" in out["likely_cause"]["evidence"][0]


def test_a_failed_or_refused_command_is_not_a_cause(tmp_path, monkeypatch):
    house = _house("Claude Bridge switched it")
    house.claude = [(*call, {"outcome": "failed"}) for call in house.claude]
    assert mh.ask(house, mh.ONE, tmp_path, monkeypatch)["likely_cause"] is None


def test_an_automation_claude_bridge_ran_is_claude_bridges_doing(tmp_path, monkeypatch):
    house = mh.House("ran a group", "Claude Bridge", [mh.lamp("on")],
                     [mh.auto("action_group", "Lamp Group", ("on",))],
                     claude=[(0, "action_execute_group", {"action_group_id": mh.GROUP})])
    cause = mh.ask(house, mh.ONE, tmp_path, monkeypatch)["likely_cause"]
    assert cause["name"] == "Claude Bridge" and "ran Lamp Group" in cause["evidence"][0]


def test_an_admin_calls_arguments_are_not_given_away(tmp_path, monkeypatch):
    house = mh.House("ran code", "Claude Bridge", [mh.lamp("on")], claude=[
        (0, "execute_indigo_python", {"code": f"indigo.device.turnOn({mh.LAMP})  # private"},
         {"scope": "admin"})])
    cause = mh.ask(house, mh.ONE, tmp_path, monkeypatch)["likely_cause"]
    assert cause["evidence"] == [f"Claude Bridge did this at {house.when:%H:%M:%S} "
                                 f"(execute_indigo_python)"]


def test_an_automation_that_ran_after_the_command_is_the_cause(tmp_path, monkeypatch):
    house = mh.House("then the trigger", "Porch Lamp On", [
        (-0.3, "Trigger", "Porch Lamp On"), mh.lamp("on")],
        [mh.auto("trigger", "Porch Lamp On", ("on",))],
        claude=[(-5, "device_control", {"device": mh.LAMP, "action": "on"})])
    assert mh.ask(house, mh.ONE, tmp_path, monkeypatch)["likely_cause"][
        "name"] == "Porch Lamp On"


@pytest.mark.parametrize("line, prefs", [
    ("Barn door is moving", {mh.DOOR_PLUGIN: f'<l type="string">{mh.LAMP}</l>'}),
    ('passed "Reading Lamp" on', {})])
def test_another_plugins_line_is_a_hint_and_never_a_cause(line, prefs, tmp_path, monkeypatch):
    house = mh.House("a hint", None, [(-0.5, "Barn Doors", line), mh.lamp("on")], prefs=prefs)
    event = mh.ask(house, "explain_device_changes", tmp_path, monkeypatch)["events"][0]
    assert event["likely_cause"] is None
    assert event["nearby_plugin_line"]["plugin"] == "Barn Doors"


def test_the_devices_own_plugin_gives_no_hint(tmp_path, monkeypatch):
    house = mh.House("its own", None, [(-0.5, "Example Lamps", "polling"), mh.lamp("on")],
                     prefs={mh.OWN_PLUGIN: f'<l type="string">{mh.LAMP}</l>'})
    event = mh.ask(house, "explain_device_changes", tmp_path, monkeypatch)["events"][0]
    assert "nearby_plugin_line" not in event


# ── Which change was asked about ─────────────────────────────────────────────

def _long_ago():
    house = _house("a trigger turns it on")
    house.when -= datetime.timedelta(days=20)
    return house


def test_a_time_outside_the_searched_days_is_found(tmp_path, monkeypatch):
    house = _long_ago()
    near = (house.when + datetime.timedelta(seconds=40)).strftime("%Y-%m-%d %H:%M:%S")
    out = mh.ask(house, mh.ONE, tmp_path, monkeypatch, around_time=near)
    assert out["likely_cause"]["name"] == "Porch Lamp On", out
    assert out["target_event"]["seconds_from_around_time"] == -40


def test_a_time_with_nothing_near_it_is_refused(tmp_path, monkeypatch):
    house = _house("a trigger turns it on")
    far = (house.when - datetime.timedelta(minutes=20)).strftime("%Y-%m-%d %H:%M:%S")
    out = mh.ask(house, mh.ONE, tmp_path, monkeypatch, around_time=far)
    assert out["success"] is False and "20 minutes away" in out["error"]
    assert out["nearest"]["timestamp"].startswith(house.when.strftime("%Y-%m-%d %H:%M:%S"))


def test_a_day_with_no_log_file_is_said(tmp_path, monkeypatch):
    house = _house("a trigger turns it on")
    out = mh.ask(house, mh.ONE, tmp_path, monkeypatch,
                 around_time="2019-03-04 12:00:00")
    assert out["success"] is False
    assert "There is no event log file for 2019-03-04." in out["notes"]


def test_an_occurrence_beyond_the_count_is_refused_with_the_count(tmp_path, monkeypatch):
    house = _house("one script line is not used twice")
    out = mh.ask(house, mh.ONE, tmp_path, monkeypatch, around_time=None,
                 occurrence=4)
    assert out["success"] is False and out["match_count"] == 3 and "only 3" in out["error"]
    out = mh.ask(house, mh.ONE, tmp_path, monkeypatch, around_time=None,
                 occurrence=2)
    assert out["target_event"]["what"] == "sent off"


def test_a_search_by_text_takes_any_line_and_says_what_it_cannot_link(tmp_path, monkeypatch):
    house = _house("a newer status request is not the change")
    out = mh.ask(house, mh.ONE, tmp_path, monkeypatch, device=None,
                 search_text="status request", around_time=None)
    assert out["target_event"]["line"].endswith("status request")
    assert out["likely_cause"] is None and "give the device" in out["notes"][0]


# ── Counts ───────────────────────────────────────────────────────────────────

def test_the_summary_counts_every_change_and_not_only_those_listed(tmp_path, monkeypatch):
    log = []
    for n in range(25):
        at = n * 120 - 3000
        log += [(at - 0.5, "Trigger", "Porch Lamp On"),
                (at, "Example Lamps", 'sent "Reading Lamp" on'),
                (at + 60, "Example Lamps", 'sent "Reading Lamp" off')]
    house = mh.House("busy", None, log, [mh.auto("trigger", "Porch Lamp On", ("on",))])
    out = mh.ask(house, "explain_device_changes", tmp_path, monkeypatch, limit=1)
    assert out["change_count"] == 50 and len(out["events"]) == 1
    assert sorted(g["count"] for g in out["by_cause"]) == [25, 25]
    on = next(g for g in out["by_cause"] if g["cause"] == "trigger Porch Lamp On")
    first = house.at(-3000).strftime("%H:%M")
    assert on["times_shown"] == len(on["times"]) == 20 and first not in on["times"]
    assert first in (on["earliest"], on["latest"])


@pytest.mark.parametrize("second, reused", [
    ("received confirmed on", True), ("sent set brightness to 60", False)])
def test_a_slow_echo_keeps_its_cause_and_a_new_level_does_not(second, reused, tmp_path,
                                                              monkeypatch):
    log = [(-0.3, "Trigger", "Porch Lamp On"), mh.lamp("set brightness to 30"),
           (8, "Example Lamps", second.replace(" ", ' "Reading Lamp" ', 1))]
    house = mh.House("echo", None, log,
                     [mh.auto("trigger", "Porch Lamp On", ("level", {"percent": 30}))])
    newest = mh.ask(house, "explain_device_changes", tmp_path, monkeypatch)["events"][0]
    assert (newest["likely_cause"] is not None) is reused, newest


def test_a_narrowed_question_still_counts_what_happened_between(tmp_path, monkeypatch):
    """The off in between is not asked for, but it shows that the second on is
    a new change and not the first one reported again."""
    log = [(-0.3, "Trigger", "Porch Lamp On"), mh.lamp("on"),
           (10, "Example Lamps", 'sent "Reading Lamp" off'),
           (25, "Example Lamps", 'sent "Reading Lamp" on')]
    house = mh.House("on, off, on", None, log, [mh.auto("trigger", "Porch Lamp On", ("on",))])
    out = mh.ask(house, "explain_device_changes", tmp_path, monkeypatch, contains="on")
    assert out["change_count"] == 2
    assert [bool(e["likely_cause"]) for e in out["events"]] == [False, True]


def test_an_automation_after_the_change_is_said_to_be_after(tmp_path, monkeypatch):
    house = mh.House("too late", None, [mh.lamp("on"), (2, "Trigger", "Porch Lamp On")],
                     [mh.auto("trigger", "Porch Lamp On", ("on",))])
    out = mh.ask(house, mh.ONE, tmp_path, monkeypatch)
    assert out["likely_cause"] is None
    assert out["candidates"][0]["not_the_cause"] == "it ran after the change"


def test_a_hidden_automation_that_only_switches_off_is_not_possible(tmp_path, monkeypatch):
    house = mh.House("wrong way", None, [mh.lamp("on")],
                     [mh.auto("trigger", "Hidden Lamp Off", ("off",), hidden=True)])
    out = mh.ask(house, mh.ONE, tmp_path, monkeypatch)
    assert out["likely_cause"] is None and "possible_causes" not in out


def test_an_error_line_is_not_a_change_even_with_the_plugin_not_known(tmp_path, monkeypatch):
    def setup(h):
        h.device_control_map.plugin_name = lambda plugin_id: None
    house = mh.House("an error", None, [(0, "Example Lamps Error", '"Reading Lamp" is off')])
    out = mh.ask(house, "explain_device_changes", tmp_path, monkeypatch, setup)
    assert out["change_count"] == 0


def test_a_script_that_says_off_did_not_switch_it_on(tmp_path, monkeypatch):
    """The script can switch either way, so only its line tells which."""
    code = f"import indigo\nindigo.device.toggle({mh.LAMP})\n"
    house = mh.House("said off", None, [(-20, "Script", "Reading Lamp turned OFF"), mh.lamp("on")],
                     [mh.auto("trigger", "Hidden Lamp Script", ("file", {"name": "Lamp_Check.py"}),
                              hidden=True)], scripts={"Lamp_Check.py": code})
    event = mh.ask(house, "explain_device_changes", tmp_path, monkeypatch)["events"][0]
    assert event["likely_cause"] is None and "nearby_script_line" not in event
    assert [p["name"] for p in event["possible_causes"]] == ["Hidden Lamp Script"]


class _IndigoDict:
    """Like indigo.Dict: it has keys() and [], and is no dict."""

    def __init__(self, values):
        self._values = values

    def keys(self):
        return self._values.keys()

    def __iter__(self):
        return iter(self._values)

    def __len__(self):
        return len(self._values)

    def __getitem__(self, key):
        return self._values[key]


class _DeadDevice:
    id = 1

    @property
    def name(self):
        raise RuntimeError("device was deleted")


def test_live_devices_that_raise_or_hold_indigo_dicts_are_no_trouble(tmp_path, monkeypatch):
    house = mh.House("a door that jams", None, [(0, "Barn Doors", "Barn door is jammed")],
                     device=mh.DOOR, plugin=mh.DOOR_PLUGIN)

    def setup(h):
        devices = [_DeadDevice(), *h.device_control_map.devices_provider()]
        for dev in devices[1:]:
            dev.states = _IndigoDict({"doorState": "closed", "doorState.jammed": False})
        h.device_control_map.devices_provider = lambda: devices
    out = mh.ask(house, "explain_device_changes", tmp_path, monkeypatch, setup)
    assert [e["what"] for e in out["events"]] == ["is jammed"], out


def test_no_list_of_devices_still_gives_an_answer(tmp_path, monkeypatch):
    def broken():
        raise RuntimeError("server not ready")

    def setup(h):
        h.device_control_map.devices_provider = broken
    out = mh.ask(_house("a trigger turns it on"), mh.ONE, tmp_path, monkeypatch, setup)
    assert out["likely_cause"]["name"] == "Porch Lamp On", out


# ── States that are true or false ────────────────────────────────────────────

@pytest.mark.parametrize("database", ["sqlite", "postgresql"])
@pytest.mark.parametrize("yes, no", [(1, 0), ("true", "false"), ("t", "f"), ("True", "False")])
@pytest.mark.parametrize("column, words_for", [
    ("locked", ("locked", "unlocked")), ("islocked", ("locked", "unlocked")),
    ("open", ("open", "closed")), ("armed", ("armed", "disarmed"))])
def test_a_true_or_false_state_is_put_in_words(column, words_for, yes, no, database, tmp_path,
                                               monkeypatch):
    house = mh.House("a flag", None, history={mh.GATE: [
        (-90000, {column: no}), (-60, {column: yes}), (0, {column: no})]}, device=mh.GATE,
        plugin=mh.DOOR_PLUGIN)
    setup = _postgres(monkeypatch) if database == "postgresql" else None
    out = mh.ask(house, "explain_device_changes", tmp_path, monkeypatch, setup)
    on, off = words_for
    assert [e["what"] for e in out["events"]] == [f"now {off}, was {on}", f"now {on}, was {off}"]


def test_the_direction_is_the_values_and_never_the_states_name():
    rows = [{"ts": "2026-11-20 08:00:00", "lock": "unlocked", "lockstate": 2}]
    changes = words.state_changes(rows, {"lock": "lock", "lockstate": "lockState"},
                                  {"lock": "locked", "lockstate": 1})
    assert [(what, way) for _, what, way in changes] == [
        ("lock is now unlocked, was locked", "unlocked"), ("lockState is now 2, was locked", None)]


# ── What an automation does ──────────────────────────────────────────────────

def _cause(house, tmp_path, monkeypatch, **extra):
    """Both tools' answer for the change asked about, which must agree."""
    found = [mh.ask(house, mh.ONE, tmp_path, monkeypatch, **extra)["likely_cause"]]
    wanted = house.when.strftime("%Y-%m-%d %H:%M:%S")
    events = mh.ask(house, "explain_device_changes", tmp_path, monkeypatch, **extra)["events"]
    found += [e["likely_cause"] for e in events if e["time"].startswith(wanted)]
    names = [f and f["name"] for f in found]
    assert len(names) == 2 and names[0] == names[1], names
    return found[0]


def _one(step, change, tmp_path, monkeypatch, at=-0.4, device=mh.LAMP, history=None):
    log = [(at, "Trigger", "The One")] + ([] if history else [mh.lamp(change)])
    house = mh.House("one step", None, log, [mh.auto("trigger", "The One", step, device=device)],
                     device=device, history=history,
                     plugin=mh.ZWAVE if device == mh.STAT else mh.OWN_PLUGIN)
    return _cause(house, tmp_path, monkeypatch)


@pytest.mark.parametrize("step, change, fits", [
    (("level", {"percent": 0}), "off", True), (("level", {"percent": 0}), "on", False),
    (("level", {"percent": 40}), "off", False), (("status",), "on", False),
    (("utility", {"code": 11}), "on", False), (("utility", {"code": 30}), "on", False),
    (("utility", {"code": 77}), "on", True)])
def test_what_a_step_can_do_to_a_lamp(step, change, fits, tmp_path, monkeypatch):
    assert (_one(step, change, tmp_path, monkeypatch) is not None) is fits


@pytest.mark.parametrize("code, column, fits", [
    (0, "setpointheat", True), (0, "hvacmode", False), (100, "hvacmode", True),
    (100, "setpointheat", False), (8, "hvacmode", False), (13, "setpointheat", False),
    (55, "setpointheat", True)])
def test_what_a_step_can_do_to_a_thermostat(code, column, fits, tmp_path, monkeypatch):
    history = {mh.STAT: [(-90000, {column: 17.0}), (0, {column: 21.0})]}
    assert (_one(("thermostat", {"code": code}), None, tmp_path, monkeypatch, device=mh.STAT,
                 history=history) is not None) is fits


@pytest.mark.parametrize("step", ["on", "toggle"])
def test_on_for_a_while_is_the_cause_of_the_off_too(step, tmp_path, monkeypatch):
    house = mh.House("for a while", "Lamp Burst", [
        (-30.3, "Trigger", "Lamp Burst"), (-30, "Example Lamps", 'sent "Reading Lamp" on'),
        mh.lamp("off")], [mh.auto("trigger", "Lamp Burst", (step, {"for_": 30}))])
    cause = _cause(house, tmp_path, monkeypatch)
    assert cause["name"] == "Lamp Burst"
    house.log[0] = (-50.3, "Trigger", "Lamp Burst")
    house.automations = [mh.auto("trigger", "Lamp Burst", ("on", {"for_": 600}))]
    assert _cause(house, tmp_path, monkeypatch) is None


def test_a_toggle_went_one_way_and_not_both(tmp_path, monkeypatch):
    house = mh.House("one press", None, [
        (-20.3, "Trigger", "Lamp Button"), (-20, "Example Lamps", 'sent "Reading Lamp" on'),
        mh.lamp("off")], [mh.auto("trigger", "Lamp Button", ("toggle",))])
    assert _cause(house, tmp_path, monkeypatch) is None


def test_a_plugins_own_step_is_said_to_be_one_that_cannot_be_seen_into(tmp_path, monkeypatch):
    cause = _one(("plugin", {"label": "Turn Off Slowly"}), "on", tmp_path, monkeypatch)
    assert any("cannot be seen from here; its name points the other way (off)" in e
               for e in cause["evidence"]), cause
    cause = _one(("plugin", {"label": "Fade"}), "on", tmp_path, monkeypatch)
    assert cause["evidence"][-1] == "what it does to the device cannot be seen from here"


def test_a_name_puts_one_before_another_and_no_more(tmp_path, monkeypatch):
    files = {n: f"lamps.look_after({mh.LAMP})\n" for n in ("Lamp_One.py", "Lamp_Two.py")}
    house = mh.House("two scripts", "Lamp On", [
        (-3, "Trigger", "Lamp On"), (-0.2, "Trigger", "Lamp Off"), mh.lamp("on")],
        [mh.auto("trigger", "Lamp On", ("file", {"name": "Lamp_One.py"})),
         mh.auto("trigger", "Lamp Off", ("file", {"name": "Lamp_Two.py"}))], scripts=files)
    assert _cause(house, tmp_path, monkeypatch)["name"] == "Lamp On"
    house.log.pop(0)
    alone = _cause(house, tmp_path, monkeypatch)
    assert alone["name"] == "Lamp Off" and alone["confidence"] == "heuristic"


def test_two_that_ran_together_are_told_apart_by_their_names(tmp_path, monkeypatch):
    house = mh.House("together", "Lamp On", [
        (-0.4, "Trigger", "Lamp Job"), (-0.4, "Trigger", "Lamp On"), mh.lamp("on")],
        [mh.auto("trigger", "Lamp Job", ("plugin", {"label": "Scene"})),
         mh.auto("trigger", "Lamp On", ("plugin", {"label": "Turn On Slowly"}))])
    cause = _cause(house, tmp_path, monkeypatch)
    assert cause["name"] == "Lamp On" and cause["or_possibly"] == ["Lamp Job"]


def test_a_linked_script_may_have_done_it_and_no_more_is_claimed(tmp_path, monkeypatch):
    house = mh.House("hands it on", None, [(-3, "Schedule", "Lamp Report"), mh.lamp("on")],
                     [mh.auto("schedule", "Lamp Report", ("file", {"name": "Lamp_Report.py"}))],
                     scripts={"Lamp_Report.py": f"lamps.look_after({mh.LAMP})\n"})
    cause = _cause(house, tmp_path, monkeypatch)
    assert cause["confidence"] == "heuristic"
    assert any("so it may have changed it" in e for e in cause["evidence"])
    decoded = _cause(_house("a trigger turns it on"), tmp_path, monkeypatch)
    assert "confidence" not in decoded


@pytest.mark.parametrize("folder, named", [("python scripts", False), ("elsewhere", True)])
def test_a_file_of_the_same_name_elsewhere_is_not_read_for_it(folder, named, tmp_path,
                                                              monkeypatch):
    house = mh.House("not that file", None, [(-0.4, "Trigger", "Lamp Job"), mh.lamp("on")],
                     [mh.auto("trigger", "Lamp Job", ("file", {"name": "Lamp_Follow.py",
                                                               "folder": folder}))],
                     scripts={"Lamp_Follow.py": mh.ONLY_OFF})
    assert (_cause(house, tmp_path, monkeypatch) is not None) is named


def test_a_hidden_trigger_whose_name_points_the_other_way_is_only_possible(tmp_path, monkeypatch):
    house = mh.House("name against", None, [mh.lamp("on")],
                     [mh.auto("trigger", "Lamp Off", ("plugin", {"label": "Turn Off Slowly"}),
                              hidden=True),
                      mh.auto("trigger", "Lamp Scene", ("plugin", {"label": "Scene"}),
                              watches=mh.PLUG, hidden=True)],
                     history={mh.SENSOR: [(-3600, {"onoffstate": 0}), (0, {"onoffstate": 1})]})
    out = mh.ask(house, mh.ONE, tmp_path, monkeypatch)
    assert out["likely_cause"] is None
    assert [p["name"] for p in out["possible_causes"]] == ["Lamp Scene", "Lamp Off"]


def test_a_shorter_chain_goes_before_a_longer_one(tmp_path, monkeypatch):
    house = mh.House("group or straight", "Porch Lamp On", [
        (-2, "Trigger", "Porch Lamp On"), (-0.2, "Schedule", "Evening"), mh.lamp("on")],
        [mh.auto("trigger", "Porch Lamp On", ("on",)), mh.auto("schedule", "Evening", ("group",)),
         mh.auto("action_group", "Lamp Group", ("on",))])
    assert _cause(house, tmp_path, monkeypatch)["name"] == "Porch Lamp On"


def test_a_trigger_that_is_off_now_but_ran_then_is_named_and_that_is_said(tmp_path, monkeypatch):
    house = _house("a trigger turns it on")
    house.automations[0].enabled = False
    assert "it is disabled now" in _cause(house, tmp_path, monkeypatch)["evidence"]


def test_a_trigger_on_any_change_of_the_lamp_reacts_in_the_same_second(tmp_path, monkeypatch):
    """Stored history has whole seconds, so its line can look like the first."""
    house = mh.House("reacts", None, [(0.4, "Trigger", "Lamp Watch")],
                     [mh.auto("trigger", "Lamp Watch", ("on",), watches=mh.LAMP, change=116)],
                     history={mh.LAMP: [(-90000, {"onoffstate": 0}), (0, {"onoffstate": 1})]})
    assert _cause(house, tmp_path, monkeypatch) is None


# ── Hidden automations ───────────────────────────────────────────────────────

@pytest.mark.parametrize("change, value, now, fits", [
    (110, None, 1, True), (110, None, 0, False), (111, None, 0, True), (111, None, 1, False),
    (112, "1", 1, True), (112, "1", 0, False), (112, "true", 1, True), (112, "off", 1, False),
    (113, "1", 0, True), (113, "1", 1, False), (113, "true", 1, False)])
def test_a_hidden_trigger_needs_the_value_it_fires_on(change, value, now, fits, tmp_path,
                                                      monkeypatch):
    house = mh.House("its value", None, [mh.lamp("on")],
                     [mh.auto("trigger", "Hidden Lamp On", ("on",), hidden=True, change=change,
                              value=value)],
                     history={mh.SENSOR: [(-90000, {"onoffstate": 1 - now}),
                                          (0, {"onoffstate": now})]})
    if value:
        monkeypatch.setitem(mh.NAMES, mh.SENSOR, "Porch Sensor")
    assert (_cause(house, tmp_path, monkeypatch) is not None) is fits


@pytest.mark.parametrize("extra, likely, possible", [
    ({"at": 0}, True, False), ({"at": -30}, False, True), ({"at": 30}, False, False),
    ({"at": -300}, False, False), ({"at": 0, "only_if_dark": True}, False, True),
    ({"at": 0, "spread": 600}, False, True), ({"at": -300, "spread": 600}, False, True)])
def test_a_hidden_schedule_and_its_set_time(extra, likely, possible, tmp_path, monkeypatch):
    house = mh.House("its hour", None, [mh.lamp("off")],
                     [mh.auto("schedule", "Hidden Bedtime", ("off",), hidden=True, **extra)])
    out = mh.ask(house, mh.ONE, tmp_path, monkeypatch)
    assert (out["likely_cause"] is not None) is likely
    assert ("possible_causes" in out) is possible


def test_a_hidden_schedule_whose_name_points_the_other_way_is_only_possible(tmp_path, monkeypatch):
    house = mh.House("name against", None, [mh.lamp("on")],
                     [mh.auto("schedule", "Hidden Fade", ("plugin", {"label": "Turn Off Slowly"}),
                              hidden=True, at=0)])
    out = mh.ask(house, mh.ONE, tmp_path, monkeypatch)
    assert out["likely_cause"] is None
    assert [p["name"] for p in out["possible_causes"]] == ["Hidden Fade"]


@pytest.mark.parametrize("tool", TOOLS)
def test_a_disabled_hidden_automation_is_not_said_to_change_it(tool, tmp_path, monkeypatch):
    house = mh.House("one off, one on", None, [mh.lamp("on")],
                     [mh.auto("schedule", "Old Lamp Script", ("on",), hidden=True, enabled=False),
                      mh.auto("schedule", "New Lamp Script", ("on",), hidden=True)])
    out = mh.ask(house, tool, tmp_path, monkeypatch)
    assert [h["name"] for h in out["hidden_from_event_log"]] == ["New Lamp Script"]
    assert "Old Lamp Script" not in str(out["notes"])
    house.automations.pop()
    out = mh.ask(house, tool, tmp_path, monkeypatch)
    assert out["hidden_from_event_log"] == [] and "stay out of the event log" not in str(
        out["notes"])


def test_only_so_many_watched_devices_are_compared_and_that_is_said(tmp_path, monkeypatch):
    from mcp_server.tools.automation_detail import change_engine
    autos = [mh.auto("trigger", f"Hidden {n}", ("on",), hidden=True)
             for n in range(change_engine.MAX_WATCHED_SOURCES + 1)]
    asked = []

    def setup(h):
        read = h.device_control_map.history_reader
        h.device_control_map.history_reader = lambda *a: asked.append(a) or read(*a)
        watched = change_engine.DeviceInquiry._watched_sources
        monkeypatch.setattr(change_engine.DeviceInquiry, "_watched_sources", lambda self: [
            {**w, "id": n} for n, w in enumerate(watched(self), start=1)])
    for count, said in ((len(autos), True), (len(autos) - 1, False)):
        asked.clear()
        out = mh.ask(mh.House("many", None, [mh.lamp("on")], autos[:count]),
                     mh.ONE, tmp_path, monkeypatch, setup)
        watched = [a for a in asked if a[0] != mh.LAMP]        # its own history is read too
        assert len(watched) == change_engine.MAX_WATCHED_SOURCES
        monkeypatch.undo()
        assert any("were compared with the changes" in n for n in out["notes"]) is said


@pytest.mark.parametrize("cut", ["truncated", "hours_capped"])
def test_a_sensors_history_cut_short_is_said(cut, tmp_path, monkeypatch):
    def setup(h):
        read = h.device_control_map.history_reader
        h.device_control_map.history_reader = lambda *a: {**read(*a), cut: True}
    out = mh.ask(_house("a hidden trigger, seen through its sensor"), mh.ONE,
                 tmp_path, monkeypatch, setup)
    assert any("history of Porch Sensor could not be read all the way" in n for n in out["notes"]), out["notes"]


# ── Whose line it is ─────────────────────────────────────────────────────────

@pytest.mark.parametrize("source", ["Z-Wave", "INSTEON", "Insteon", "X10"])
def test_indigos_own_interfaces_report_changes(source, tmp_path, monkeypatch):
    for plugin in ("", mh.OWN_PLUGIN):
        house = mh.House("native", None, [mh.lamp("on", source)], plugin=plugin)
        assert mh.ask(house, "explain_device_changes", tmp_path, monkeypatch)["change_count"] == 1


@pytest.mark.parametrize("stored", [True, False])
def test_lines_that_cannot_be_placed_come_after_stored_history(stored, tmp_path, monkeypatch):
    def setup(h):
        h.device_control_map.plugin_name = lambda plugin_id: None
    house = mh.House("whose", None, [(300, "House Watcher", 'told everybody "Reading Lamp" is on')],
                     history={mh.LAMP: [(-90000, {"onoffstate": 0}), (0, {"onoffstate": 1})]}
                     if stored else None)
    out = mh.ask(house, "explain_device_changes", tmp_path, monkeypatch, setup)
    assert out["change_count"] == 1
    assert out["change_source"] == ("SQL Logger history" if stored else "event log")
    assert any("could not be told from another plugin's notices" in n for n in out["notes"])


@pytest.mark.parametrize("before, shown", [(-2, True), (-10, False)])
def test_a_plugins_line_is_a_hint_only_just_before(before, shown, tmp_path, monkeypatch):
    house = mh.House("a hint", None, [(before, "Barn Doors", 'passed "Reading Lamp" on'),
                                      mh.lamp("on")])
    event = mh.ask(house, "explain_device_changes", tmp_path, monkeypatch)["events"][0]
    assert ("nearby_plugin_line" in event) is shown


# ── Claude Bridge: when, what and how far back ───────────────────────────────

def _bridge(calls, change="on", log=(), autos=()):
    return mh.House("asked", None, [*log, mh.lamp(change)], autos, claude=calls)


@pytest.mark.parametrize("ended, took_ms, named", [
    (0, 200, True), (1, 200, False), (30, 200, False), (30, 40000, True), (30, 29000, False),
    (-4, 200, True), (-20, 200, False)])
def test_when_claude_bridges_command_can_have_done_it(ended, took_ms, named, tmp_path,
                                                      monkeypatch):
    house = _bridge([(ended, "device_control", {"device": mh.LAMP, "action": "on"},
                      {"duration_ms": took_ms})])
    assert (_cause(house, tmp_path, monkeypatch) is not None) is named


@pytest.mark.parametrize("change, named", [("off", True), ("on", False)])
@pytest.mark.parametrize("tool, args", [
    ("device_control", {"device": mh.LAMP, "action": "brightness", "value": 0}),
    ("speed_control", {"device": mh.LAMP, "level": 0})])
def test_claude_bridge_set_it_to_nothing(tool, args, change, named, tmp_path, monkeypatch):
    house = _bridge([(0, tool, args)], change)
    assert (_cause(house, tmp_path, monkeypatch) is not None) is named


def test_a_command_given_before_the_time_searched_still_undoes_itself(tmp_path, monkeypatch):
    house = _bridge([(-23 * 3600, "device_control", {
        "device": mh.LAMP, "action": "on", "duration": 23 * 3600})], "off")
    cause = _cause(house, tmp_path, monkeypatch)
    assert cause["name"] == "Claude Bridge" and "82800 seconds after" in cause["evidence"][1]


def test_a_slow_command_beats_an_automation_that_ran_long_before(tmp_path, monkeypatch):
    autos = [mh.auto("trigger", "Porch Lamp On", ("on",))]
    call = [(3, "device_control", {"device": mh.LAMP, "action": "on"}, {"duration_ms": 9000})]
    house = _bridge(call, log=[(-40, "Trigger", "Porch Lamp On")], autos=autos)
    assert _cause(house, tmp_path, monkeypatch)["name"] == "Claude Bridge"
    house = _bridge(call, log=[(-0.4, "Trigger", "Porch Lamp On")], autos=autos)
    assert _cause(house, tmp_path, monkeypatch)["name"] == "Porch Lamp On"


def test_the_line_of_a_run_claude_bridge_asked_for_is_claude_bridges(tmp_path, monkeypatch):
    autos = [mh.auto("action_group", "Lamp Group", ("on",))]
    call = (1, "action_execute_group", {"action_group_id": mh.GROUP}, {"duration_ms": 1500})
    house = _bridge([call], log=[(-0.2, "Action Group", "Lamp Group")], autos=autos)
    assert _cause(house, tmp_path, monkeypatch)["name"] == "Claude Bridge"
    house = _bridge([(-60, *call[1:])], log=[(-0.2, "Action Group", "Lamp Group")], autos=autos)
    assert _cause(house, tmp_path, monkeypatch)["name"] == "Lamp Group"


def test_claude_bridges_command_beats_a_script_that_may_only_read_it(tmp_path, monkeypatch):
    house = _bridge([(-2, "device_control", {"device": mh.LAMP, "action": "on"})],
                    log=[(-0.4, "Schedule", "Lamp Report")],
                    autos=[mh.auto("schedule", "Lamp Report", ("code", {
                        "source": f"print({mh.LAMP})"}))])
    assert _cause(house, tmp_path, monkeypatch)["name"] == "Claude Bridge"


@pytest.mark.parametrize("tool, args, said", [
    ("execute_device_action", {"device_id": mh.LAMP, "action_type_id": "setLedColour"},
     "ran the plugin action setLedColour on it"),
    ("execute_indigo_python", {"code": f"import helper\nhelper.go({mh.LAMP})"},
     "ran code that names it"),
    ("run_script", {"name": "Lamp_Follow.py"}, "ran the script lamp_follow.py, which names it")])
def test_what_claude_bridge_ran_is_not_claimed_to_have_done_it(tool, args, said, tmp_path,
                                                               monkeypatch):
    house = _bridge([(0, tool, args)], "off", autos=[
        mh.auto("trigger", "Lamp Job", ("file", {"name": "Lamp_Follow.py"}))])
    house.scripts = {"Lamp_Follow.py": mh.ONLY_OFF}
    cause = _cause(house, tmp_path, monkeypatch)
    assert cause["evidence"][0] == f"Claude Bridge {said} at {house.when:%H:%M:%S} ({tool})"
    assert cause["confidence"] == "heuristic"
    house.claude = [(0, tool, args, {"scope": "admin"})]
    told = _cause(house, tmp_path, monkeypatch)["evidence"][0]
    assert said not in told and "used a tool on it" in told


@pytest.mark.parametrize("tool", ["device_control", "variable_update"])
def test_a_command_behind_many_newer_ones_is_found(tool, tmp_path, monkeypatch):
    house = _bridge([(0, "device_control", {"device": mh.LAMP, "action": "on"})]
                    + [(10 + n / 30, tool, {"device": mh.PLUG, "action": "on"})
                       for n in range(1200)])
    assert _cause(house, tmp_path, monkeypatch)["name"] == "Claude Bridge"


def test_what_cannot_have_done_it_takes_no_room_in_the_read(tmp_path, monkeypatch):
    from mcp_server.tools.automation_detail import change_engine
    monkeypatch.setattr(change_engine, "MAX_BRIDGE_ENTRIES", 5)
    command = {"device": mh.LAMP, "action": "on"}
    house = _bridge([(0, "device_control", command)])
    house.claude += [(13 * 3600 + n, "device_control", command) for n in range(9)]
    house.claude += [(60 + n, "variable_update", {"variable_id": 1}) for n in range(9)]
    house.when -= datetime.timedelta(days=5)
    out = mh.ask(house, mh.ONE, tmp_path, monkeypatch)
    assert out["likely_cause"]["name"] == "Claude Bridge"


def test_a_change_log_read_cut_short_is_said_and_not_called_looked_at(tmp_path, monkeypatch):
    from mcp_server.security import change_log
    house = _bridge([(0, "device_control", {"device": mh.LAMP, "action": "on"})]
                    + [(60 + n, "device_control", {"device": mh.PLUG, "action": "on"})
                       for n in range(20)])
    monkeypatch.setattr(change_log, "MAX_LINES_SCANNED", 10)
    out = mh.ask(house, mh.ONE, tmp_path, monkeypatch)
    said = " ".join(out["notes"])
    assert out["likely_cause"] is None
    assert f"read only back to {house.at(70):%Y-%m-%d %H:%M:%S}" in said
    assert "these were looked at: automation and script lines in the event log. " in said


def test_a_change_log_that_cannot_be_read_is_not_called_looked_at(tmp_path, monkeypatch):
    def broken(**_):
        raise OSError("no disk")

    def setup(h):
        h.device_control_map.change_log_reader = broken
    out = mh.ask(_bridge([]), mh.ONE, tmp_path, monkeypatch, setup)
    said = " ".join(out["notes"])
    assert "could not be read (no disk)" in said and "event log, Claude" not in said


# ── How far back ─────────────────────────────────────────────────────────────

def test_stored_history_is_read_only_so_far_back_and_that_is_said(tmp_path, monkeypatch):
    house = _house("one change, and it is the first row in the window")
    house.when -= datetime.timedelta(days=45)
    out = mh.ask(house, mh.ONE, tmp_path, monkeypatch)
    assert out["success"] is False
    assert any("read 31 days back at most" in n and "was not checked" in n
               for n in out["notes"]), out["notes"]


def _at(monkeypatch, now):
    """The handler's clock, set to `now`."""
    from types import SimpleNamespace
    from mcp_server.tools.automation_detail import automation_detail_handler as handler

    class Clock(datetime.datetime):
        @classmethod
        def now(cls, tz=None):
            return now
    monkeypatch.setattr(handler, "datetime", SimpleNamespace(
        datetime=Clock, timedelta=datetime.timedelta, date=datetime.date))


@pytest.mark.parametrize("asked, day", [("08:56:52", 1), ("08:56", 1), ("07:10", 0),
                                        ("07:56", 0), ("07:57", 0)])
def test_a_time_still_to_come_today_was_yesterdays(asked, day, tmp_path, monkeypatch):
    now = datetime.datetime.now().replace(hour=7, minute=56, second=30, microsecond=0)
    house = _house("a trigger turns it on")
    clock = datetime.datetime.strptime(asked, "%H:%M:%S" if asked.count(":") == 2 else "%H:%M")
    house.when = datetime.datetime.combine(now.date() - datetime.timedelta(days=day), clock.time())
    _at(monkeypatch, now)
    out = mh.ask(house, mh.ONE, tmp_path, monkeypatch, around_time=asked)
    assert out["target_event"]["timestamp"].startswith(f"{house.when:%Y-%m-%d %H:%M:%S}"), out
    assert any("still to come today, so yesterday" in n for n in out["notes"]) is bool(day)
    house.log = []
    out = mh.ask(house, mh.ONE, tmp_path, monkeypatch, around_time=asked)
    assert any("still to come today, so yesterday" in n for n in out["notes"]) is bool(day)


def test_six_minutes_away_is_too_far(tmp_path, monkeypatch):
    house = _house("a trigger turns it on")
    for minutes, found in ((4, True), (6, False)):
        near = (house.when + datetime.timedelta(minutes=minutes)).strftime("%Y-%m-%d %H:%M:%S")
        out = mh.ask(house, mh.ONE, tmp_path, monkeypatch, around_time=near)
        assert out["success"] is found


@pytest.mark.parametrize("tool", TOOLS)
def test_an_older_copy_of_the_database_is_said(tool, tmp_path, monkeypatch):
    def setup(h):
        fresh = h.indidb_store.freshness
        monkeypatch.setattr(h.indidb_store, "freshness", lambda: {
            **fresh(), "stale": True, "note": "an older copy was used"})
    out = mh.ask(_house("a trigger turns it on"), tool, tmp_path, monkeypatch, setup)
    assert "an older copy was used" in out["notes"]


def test_the_earliest_and_latest_are_times_of_day(tmp_path, monkeypatch):
    house = mh.House("two days", None, [
        (-20 * 3600, "Example Lamps", 'sent "Reading Lamp" on'), mh.lamp("on"),
        (-9 * 3600, "Example Lamps", 'sent "Reading Lamp" on')])
    group = mh.ask(house, "explain_device_changes", tmp_path, monkeypatch, days=2)["by_cause"][0]
    times = sorted(house.at(s).strftime("%H:%M") for s in (-20 * 3600, -9 * 3600, 0))
    assert (group["earliest"], group["latest"]) == (times[0], times[-1])


# ── What this caller may not see ─────────────────────────────────────────────

SECRET = "zq7-hidden-value"


@pytest.mark.parametrize("hidden", [None, {SECRET: "A_KEY"}])
def test_a_guess_at_a_hidden_value_finds_nothing(hidden, tmp_path, monkeypatch):
    """A key without admin is shown the log with known secrets blanked, so
    neither tool may tell it that a guess at one was right. An admin key may
    look for whatever it may read."""
    house = mh.House("a secret in the log", None, [
        (0, "Example Lamps", f'sent "Reading Lamp" on by {SECRET}')])

    def ask(tool, **extra):
        return mh.ask(house, tool, tmp_path, monkeypatch, hidden=hidden, **extra)
    admin = hidden is None
    out = ask(mh.ONE, device=None, search_text="by zq7-hid")
    assert out["success"] is admin and out["log_scan"]["relevant_lines"] == int(admin), out
    assert ask("explain_device_changes", contains="zq7-hid")["change_count"] == int(admin)
    seen = SECRET if admin else "[redacted A_KEY]"
    out = ask(mh.ONE, device=None, search_text=f"on by {seen[:12]}")
    assert out["target_event"]["what"].endswith(f"on by {seen}"), out
    out = ask("explain_device_changes", contains=f"on by {seen[:12]}")
    assert out["change_count"] == 1 and out["events"][0]["what"].endswith(f"on by {seen}")


# ── What could not be looked at ──────────────────────────────────────────────

def _without(tmp_path, gone):
    """Take away the log files of the days `gone(day)` is true of."""
    def setup(_h):
        for path in (tmp_path / "Logs").iterdir():
            if gone(datetime.date.fromisoformat(path.name[:10])):
                path.unlink()
    return setup


@pytest.mark.parametrize("tool", TOOLS)
def test_a_day_of_the_log_with_no_file_is_said(tool, tmp_path, monkeypatch):
    house = _house("a trigger turns it on")
    two_days = {"days": 2} if tool == "explain_device_changes" else {
        "around_time": None, "occurrence": 1}
    out = mh.ask(house, tool, tmp_path, monkeypatch, **two_days)
    assert "no log file" not in str(out["notes"])
    out = mh.ask(house, tool, tmp_path, monkeypatch,
                 _without(tmp_path, lambda day: day < house.when.date()), **two_days)
    assert mh.answer(house, tool, out)[0] == "Porch Lamp On"
    said, = [n for n in out["notes"] if "There is no log file for" in n]
    assert f"{house.when.date() - datetime.timedelta(days=1)}" in said


@pytest.mark.parametrize("tool", TOOLS)
def test_nothing_is_claimed_of_a_log_nobody_read(tool, tmp_path, monkeypatch):
    house = _house("a hidden automation and nothing else to go on")
    house.history = {mh.LAMP: [(-90000, {"onoffstate": 0}), (0, {"onoffstate": 1})]}
    out = mh.ask(house, tool, tmp_path, monkeypatch, _without(tmp_path, lambda day: True))
    assert out["success"] is True and out["change_source"] == "SQL Logger history", out
    said = " ".join(out["notes"])
    assert "The event log could not be searched" in said and "Hidden Lamp On" in said
    for claim in ("does not log its changes", "in the event log is linked",
                  "lines in the event log"):
        assert claim not in said, said


@pytest.mark.parametrize("tool", TOOLS)
def test_more_lines_than_are_kept_is_said(tool, tmp_path, monkeypatch):
    from mcp_server.tools.automation_detail import automation_detail_handler, device_control_map
    monkeypatch.setattr(device_control_map, "EXPLAIN_MAX_ENTRIES", 5)
    monkeypatch.setattr(automation_detail_handler, "INVESTIGATE_MAX_ENTRIES", 5)
    house = mh.House("busy", None, [(-600 + n, "Trigger", f"Other {n}") for n in range(20)]
                     + [mh.lamp("on")])
    out = mh.ask(house, tool, tmp_path, monkeypatch)
    assert mh.answer(house, tool, out)[2] and out["log_scan"]["truncated"] is True
    said, = [n for n in out["notes"] if "only the newest were searched" in n]
    assert "(5)" in said and f"from {house.at(-584):%Y-%m-%d %H:%M:%S}" in said


@pytest.mark.parametrize("tool", TOOLS)
def test_a_script_that_could_not_be_read_is_named_here_too(tool, tmp_path, monkeypatch):
    """What runs it may be the cause, and nobody could look."""
    real = builtins.open

    def no_entry(path, *a, **kw):
        if str(path).endswith("Reading_Lamp_On.py"):
            raise PermissionError(13, "no")
        return real(path, *a, **kw)
    house = mh.House("a script nobody may read", None, [mh.lamp("on")], scripts=mh.ON_FILE)
    assert "Reading_Lamp_On.py" not in str(mh.ask(house, tool, tmp_path, monkeypatch))
    out = mh.ask(house, tool, tmp_path, monkeypatch,
                 lambda _h: monkeypatch.setattr(builtins, "open", no_entry))
    said, = [n for n in out["notes"] if "Reading_Lamp_On.py" in n]
    assert "could not be read" in said and "not known" in said


@pytest.mark.parametrize("tool", TOOLS)
def test_a_file_the_change_log_did_not_read_is_named(tool, tmp_path, monkeypatch):
    house = _bridge([(0, "device_control", {"device": mh.LAMP, "action": "on"})])

    def setup(_h):
        (tmp_path / "change-log" / "changes-old.jsonl").write_text("{}\n", encoding="utf-8")
    assert "changes-old" not in str(mh.ask(house, tool, tmp_path, monkeypatch))
    out = mh.ask(house, tool, tmp_path, monkeypatch, setup)
    assert mh.answer(house, tool, out)[0] == "Claude Bridge"
    said, = [n for n in out["notes"] if "changes-old.jsonl" in n]
    assert "change log" in said and "Not read" in said


def test_the_newest_lines_of_a_chatty_plugin_are_the_ones_kept(tmp_path, monkeypatch):
    from mcp_server.tools.automation_detail import change_engine
    monkeypatch.setattr(change_engine, "MAX_PLUGIN_LINES", 3)
    house = mh.House("a chatty plugin", None, [
        *[(-900 + n, "Barn Doors", f"door report {n}") for n in range(20)],
        (-0.5, "Barn Doors", "the door is moving"), mh.lamp("on")],
        prefs={mh.DOOR_PLUGIN: f'<l type="string">{mh.LAMP}</l>'})
    event = mh.ask(house, "explain_device_changes", tmp_path, monkeypatch)["events"][0]
    assert event["nearby_plugin_line"]["line"] == "the door is moving"


# ── Which device an id is ────────────────────────────────────────────────────

OTHER_ID = f"{mh.LAMP}4"        # a device of its own, whose id begins with the lamp's


def test_a_longer_id_in_an_automations_code_is_another_device(tmp_path, monkeypatch):
    house = mh.House("two pieces of code", None, [(-0.4, "Trigger", "Porch Code"),
                                                  mh.lamp("off")],
                     [mh.auto("trigger", "Porch Code",
                              ("code", {"source": f"indigo.device.turnOff({OTHER_ID})"}),
                              ("code", {"source": f"indigo.device.turnOn({mh.LAMP})"}))])
    assert _cause(house, tmp_path, monkeypatch) is None
    house.log[1] = mh.lamp("on")
    assert _cause(house, tmp_path, monkeypatch)["name"] == "Porch Code"


@pytest.mark.parametrize("ident, named", [(OTHER_ID, False), (mh.LAMP, True), ("'Reading Lamp'", True),
                                          ('"Reading Lamp"', True), ("'Reading Lamp 2'", False)])
def test_a_longer_id_in_code_claude_bridge_ran_is_another_device(ident, named, tmp_path,
                                                                 monkeypatch):
    cause = _cause(_bridge([(0, "execute_indigo_python",
                             {"code": f"indigo.device.turnOn({ident})"})]),
                   tmp_path, monkeypatch)
    assert (cause is not None) is named


LOOKS = [f"import json\nprint(json.dumps(indigo.devices[{mh.LAMP}].onState))",
         f"indigo.devices[{mh.LAMP}].states", f"print({mh.LAMP})",
         f"indigo.device.turnOn({OTHER_ID})\nprint(indigo.devices[{mh.LAMP}].name)"]


@pytest.mark.parametrize("code", LOOKS)
def test_code_claude_bridge_ran_only_to_look_at_it_is_not_the_cause(code, tmp_path, monkeypatch):
    assert _cause(_bridge([(-1, "execute_indigo_python", {"code": code})]),
                  tmp_path, monkeypatch) is None


@pytest.mark.parametrize("tool", TOOLS)
@pytest.mark.parametrize("code", LOOKS[:2])
def test_a_look_at_it_does_not_hide_the_trigger_that_switched_it(tool, code, tmp_path,
                                                                 monkeypatch):
    house = _house("a hidden trigger, seen through its sensor")
    house.claude = [(-4, "execute_indigo_python", {"code": code})]
    out = mh.ask(house, tool, tmp_path, monkeypatch)
    found = out if tool == mh.ONE else out["events"][0]
    assert found["likely_cause"]["name"] == house.truth


# ── A time counted back from now ─────────────────────────────────────────────

@pytest.mark.parametrize("asked", ["-2h", "-120m"])
def test_a_time_counted_back_from_now_is_taken_as_it_is(asked, tmp_path, monkeypatch):
    out = mh.ask(_house("a trigger turns it on"), mh.ONE, tmp_path, monkeypatch,
                 around_time=asked)
    assert out["likely_cause"]["name"] == "Porch Lamp On", out
    assert abs(out["target_event"]["seconds_from_around_time"]) < 60
    assert "yesterday" not in str(out["notes"])


def test_a_full_date_still_to_come_is_not_moved(tmp_path, monkeypatch):
    """Only a time of day alone can mean yesterday's."""
    tomorrow = datetime.datetime.now() + datetime.timedelta(days=1, hours=-2)
    out = mh.ask(_house("a trigger turns it on"), mh.ONE, tmp_path, monkeypatch,
                 around_time=tomorrow.strftime("%Y-%m-%d %H:%M:%S"))
    assert out["success"] is False and "yesterday" not in str(out["notes"]), out


def test_a_time_that_cannot_be_read_is_refused_with_the_forms_that_can(tmp_path, monkeypatch):
    from mcp_server.tools.log_query.log_query_handler import TIME_FORMS
    out = mh.ask(_house("a trigger turns it on"), mh.ONE, tmp_path, monkeypatch,
                 around_time="teatime")
    assert out["success"] is False and "'teatime'" in out["error"] and TIME_FORMS in out["error"]
