#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_who_ran_the_script.py
# Description: A script's log line leads to the file that wrote it, and from
#              there to the automation that ran it, or to no more than is known.
# Author:      CliveS & Claude Opus 5.6
# Date:        22-12-2026
# Version:     1.0

import datetime

import pytest

import made_up_houses as mh

BOTH = {"Hall_Off.py": mh.HALL_FILES["Hall_Off.py"],
        "Night_Off.py": f"indigo.device.turnOff({mh.LAMP})\n"
                        f"indigo.server.log(f'{{name}} turned off{{why}}')\n"}


def _cause(tmp_path, monkeypatch, automations, scripts, log=None, history=None, setup=None,
           when=None):
    house = mh.House("who ran it", None, log or [mh.SAID_OFF, mh.lamp("off")], automations,
                     scripts=scripts, history=history)
    if when is not None:
        house.when = when
        house.clock_seconds = when.hour * 3600 + when.minute * 60 + when.second
    return mh.ask(house, mh.ONE, tmp_path, monkeypatch, setup)["likely_cause"]


def _runs(name, file, kind="trigger", hidden=True, **how):
    step = {"name": file, **{k: how.pop(k) for k in ("delay", "folder") if k in how}}
    return mh.auto(kind, name, ("file", step), hidden=hidden, **how)


def _event(name="By Event", file="Hall_Off.py", **how):
    """One whose event leaves nothing behind to tell when it ran."""
    return _runs(name, file, watches=mh.TIMER, event=True, **how)


def test_the_line_and_the_file_are_the_evidence(tmp_path, monkeypatch):
    house = next(h for h in mh.houses() if h.truth == "Hall_Off.py")
    cause = mh.ask(house, mh.ONE, tmp_path, monkeypatch)["likely_cause"]
    assert cause["entity_type"] == "script" and cause["script"] == "Python Scripts/Hall_Off.py"
    assert cause["run_by_one_of"] == ["Hall Empty", "Hall Quiet"], "and not who runs another file"
    assert cause["script_line"].endswith("the hall is quiet")
    many = mh.ask(house, "explain_device_changes", tmp_path, monkeypatch)
    assert [g["cause"] for g in many["by_cause"]] == ["the script Hall_Off.py"]


def test_a_line_that_two_files_can_write_names_neither(tmp_path, monkeypatch):
    autos = [_runs("Quiet", "Hall_Off.py"), _runs("Night", "Night_Off.py"),
             _runs("Dusk", "Hall_On.py")]
    cause = _cause(tmp_path, monkeypatch, autos, {**mh.HALL_FILES, **BOTH})
    assert "name" not in cause and cause["run_by_one_of"] == ["Night", "Quiet"]
    assert "2 scripts" in str(cause["evidence"])


def test_a_line_no_script_can_have_written_says_so(tmp_path, monkeypatch):
    cause = _cause(tmp_path, monkeypatch, [_runs("Quiet", "Hall_Off.py"), _runs("On", "Hall_On.py")],
                   mh.HALL_FILES, [(-0.1, "Script", "Reading Lamp put to off"), mh.lamp("off")])
    assert "name" not in cause and cause["run_by_one_of"] == ["Quiet"], "the other turns it on"
    assert "which script wrote it is not known" in str(cause["evidence"])


def test_an_automation_that_opens_the_file_runs_it_too(tmp_path, monkeypatch):
    opens = mh.auto("trigger", "Opener", hidden=True, *[
        ("code", {"source": 'exec(open("/x/Python Scripts/Hall_Off.py").read(), globals())\n'})])
    cause = _cause(tmp_path, monkeypatch, [opens, _runs("On", "Hall_On.py")], mh.HALL_FILES)
    assert cause["name"] == "Opener"


def test_the_automations_own_script_can_have_written_the_line(tmp_path, monkeypatch):
    own = mh.auto("trigger", "Own Words", ("code", {"source": (
        f"indigo.device.turnOff({mh.LAMP})\nindigo.server.log('Reading Lamp turned off: "
        f"the hall is quiet')\n")}), hidden=True)
    cause = _cause(tmp_path, monkeypatch, [own, _runs("On", "Hall_On.py")], {
        "Hall_On.py": mh.HALL_FILES["Hall_On.py"]})
    assert cause["name"] == "Own Words"


@pytest.mark.parametrize("change, value, stored, named", [
    (110, None, [(-900, 0), (-2, 1)], True), (111, None, [(-900, 0), (-2, 1)], False),
    (110, None, [(-900, 1), (-2, 1)], False),       # on already: it did not become on
    (116, None, [(-900, 0), (-2, 1)], True)])
def test_the_one_whose_condition_was_met_is_named(change, value, stored, named, tmp_path,
                                                  monkeypatch):
    autos = [_runs("By Sensor", "Hall_Off.py", change=change, value=value),
             _runs("By Timer", "Hall_Off.py", watches=mh.TIMER, event=True)]
    history = {mh.SENSOR: [(t, {"onoffstate": v}) for t, v in stored]}
    cause = _cause(tmp_path, monkeypatch, autos, mh.HALL_FILES, history=history)
    assert cause["name"] == ("By Sensor" if named else "By Timer")
    assert ("2.1 seconds before" in str(cause["evidence"]) or "1.9" in str(cause["evidence"])) is named


@pytest.mark.parametrize("change, value, now, met", [
    (0, None, "true", True), (0, None, "false", False), (1, None, "false", True),
    (2, "done", "done", True), (2, "done", "dusk", False), (3, "done", "dusk", True),
    (4, "5", "6", True), (4, "5", "4", False), (5, "5", "4", True), (6, None, "x", True)])
def test_a_variables_trigger_goes_by_the_value_it_waits_for(change, value, now, met, tmp_path,
                                                            monkeypatch):
    autos = [_runs("By Variable", "Hall_Off.py", variable=True, change=change, value=value),
             _runs("By Timer", "Hall_Off.py", watches=mh.TIMER, event=True)]
    history = {mh.VARIABLE: [(-900, {"value": "done" if change == 3 else "before"}), (-2, {"value": now})]}
    cause = _cause(tmp_path, monkeypatch, autos, mh.HALL_FILES, history=history)
    assert cause["name"] == ("By Variable" if met else "By Timer")


def test_a_text_that_is_nearly_all_gaps_does_not_name_the_file(tmp_path, monkeypatch):
    files = {"A.py": f"indigo.device.turnOff({mh.LAMP})\nlog(f'{{name}} turned off')\n"}
    cause = _cause(tmp_path, monkeypatch, [_runs("One", "A.py"), _runs("Two", "A.py")], files,
                   [(-0.1, "Script", "Reading Lamp turned off"), mh.lamp("off")])
    assert "name" not in cause and cause["run_by_one_of"] == ["One", "Two"]
    assert "fits a text in Python Scripts/A.py" in str(cause["evidence"])


def test_a_running_timers_rows_say_nothing_of_its_event(tmp_path, monkeypatch):
    autos = [_runs("By Timer", "Hall_Off.py", watches=mh.TIMER, event=True),
             _runs("By Sensor", "Hall_Off.py")]
    ticking = {mh.TIMER: [(-n, {"status": str(n)}) for n in range(1, 300)]}
    cause = _cause(tmp_path, monkeypatch, autos, mh.HALL_FILES, history=ticking)
    assert cause["name"] == "Hall_Off.py" and len(cause["run_by_one_of"]) == 2


def test_two_scripts_that_both_say_it_are_both_given(tmp_path, monkeypatch):
    log = [(-0.3, "Script", "All quiet, so Reading Lamp turned off for the night"), mh.SAID_OFF,
           mh.lamp("off")]
    night = {"Night_Off.py": f"indigo.device.turnOff({mh.LAMP})\nindigo.server.log("
                             f"'All quiet, so Reading Lamp turned off for the night')\n"}
    cause = _cause(tmp_path, monkeypatch, [_runs("Quiet", "Hall_Off.py"),
                                           _runs("Night", "Night_Off.py")],
                   {**mh.HALL_FILES, **night}, log)
    assert "name" not in cause and cause["run_by_one_of"] == ["Night", "Quiet"]


def test_a_list_that_may_lack_one_says_so(tmp_path, monkeypatch):
    def setup(h):
        shut = tmp_path / "Python Scripts" / "Shut.py"
        shut.write_text("pass", encoding="utf-8")
        shut.chmod(0)
    house = next(h for h in mh.houses() if h.truth == "Hall_Off.py")
    cause = mh.ask(house, mh.ONE, tmp_path, monkeypatch, setup)["likely_cause"]
    assert "the list may not be complete" in str(cause["evidence"])


@pytest.mark.parametrize("said, now, named", [
    ("Dusk: Reading Lamp -> 30%", "on", True), ("Dusk: Reading Lamp \u2192 30 %", "on", True),
    ("Dusk: Reading Lamp -> 0%", "off", True), ("Dusk: Reading Lamp -> 30%", "off", False),
    ("Reading Lamp: humidity -> 30%", "on", False), ("Reading Lamp -> 30% charged", "on", False)])
def test_an_arrow_to_a_level_is_a_level(said, now, named, tmp_path, monkeypatch):
    house = mh.House("claims", None, [mh.lamp(now), (0.2, "House Watcher", said)])
    cause = mh.ask(house, mh.ONE, tmp_path, monkeypatch)["likely_cause"]
    assert (cause or {}).get("name") == ("House Watcher" if named else None)


@pytest.mark.parametrize("scripts, script", [
    (mh.HALL_FILES, "Python Scripts/Hall_Off.py"), ({}, None),
    ({**mh.HALL_FILES, "Again.py": mh.HALL_FILES["Hall_Off.py"]}, None)],
    ids=["one can have written it", "none is here", "two can have"])
def test_a_plugin_that_runs_scripts_is_named_with_the_script(scripts, script, tmp_path,
                                                             monkeypatch):
    house = mh.House("runner", None, [mh.lamp("off"), (-0.1, "House Runner", mh.SAID_OFF[2])],
                     scripts=scripts)
    cause = mh.ask(house, mh.ONE, tmp_path, monkeypatch)["likely_cause"]
    assert (cause["entity_type"], cause["name"]) == ("plugin", "House Runner")
    assert cause.get("script") == script and len(cause["evidence"]) == (2 if script else 1)
    many = mh.ask(house, "explain_device_changes", tmp_path, monkeypatch)
    (group,) = many["by_cause"]
    assert group["cause"] == ("plugin House Runner, running Hall_Off.py" if script else
                              "plugin House Runner")


@pytest.mark.parametrize("does", ["pass", "indigo.device.turnOff(d)"])
def test_a_script_not_seen_to_switch_the_device_is_not_named_with_the_plugin(does, tmp_path,
                                                                             monkeypatch):
    """It can have written the line. Whether it switched the lamp is not known."""
    report = (f"for d in indigo.devices:\n    if d.onState:\n        {does}\n"
              "        indigo.server.log(f'{d.name} turned off: the room had been empty')\n")
    house = mh.House("report", None, [mh.lamp("off"), (
        -0.1, "House Watcher", "Reading Lamp turned off: the room had been empty")],
        scripts={"Report.py": report})
    cause = mh.ask(house, mh.ONE, tmp_path, monkeypatch)["likely_cause"]
    assert cause["name"] == "House Watcher" and "script" not in cause
    assert len(cause["evidence"]) == 1


@pytest.mark.parametrize("said, line_at, named", [
    ("Reading Lamp turned off", 4, True), ("Reading Lamp turned off", 6, False),
    ("Reading Lamp turned off", -6, False),
    ("Turned off Hall Fan and Reading Lamp", 1, True),
    ("Night: Hall Fan -> on, Reading Lamp -> off", 1, True),
    ("Night: Hall Fan -> off, Reading Lamp -> on", 1, False),
    ("Night: Hall Fan -> off, Reading Lamp left alone", 1, False),
    ("Reading Lamp is off", 1, False), ("Reading Lamp was already turned off", 1, False),
    ("Reading Lamp will be turned off", 1, False), ("Reading Lamp Plug turned off", 1, False),
    ("Set Reading Lamp to off", 1, True), ("sent off to Reading Lamp", 1, True),
    ("sent Reading Lamp off", 1, True), ("Reading Lamp set to off", 1, True),
    ("Reading Lamp set off", 1, False), ("Reading Lamp Off trigger set", 1, False),
    ("Scene set, Reading Lamp off", 1, False),
    # It only passes the news on.
    ("Sent notification: Reading Lamp turned off", 1, False),
    ('Sent "Reading Lamp turned off" to Phone', 1, False),
    ("Sent 'Reading Lamp turned off' to Phone", 1, False),
    ("Sent \u201cReading Lamp turned off\u201d to Phone", 1, False),
    ("Sent Reading Lamp turned off to Phone", 1, False),
    ("email sent: Reading Lamp turned off", 1, False),
    ("Announcement: Reading Lamp turned off", 1, False),
    ("GET /reading: Reading Lamp turned off", 1, False),
    ("Told Phone: Reading Lamp turned off", 1, False),
    ("Posted to log: Reading Lamp turned off", 1, False),
    ("Reading Lamp turned off, notification sent", 1, False)])
def test_what_another_plugin_says_it_did(said, line_at, named, tmp_path, monkeypatch):
    house = mh.House("claims", None, [mh.lamp("off"), (line_at, "House Watcher", said)])
    cause = mh.ask(house, mh.ONE, tmp_path, monkeypatch)["likely_cause"]
    if named:
        assert (cause["entity_type"], cause["name"]) == ("plugin", "House Watcher")
        assert cause["confidence"] == "heuristic" and cause["plugin_line"] == said
        assert cause["evidence"] == ["House Watcher logged this change"]
    else:
        assert cause is None


def test_a_script_run_long_before_gives_way_to_a_plugin_that_says_it_did_it(tmp_path, monkeypatch):
    house = mh.House("long before", None, [(-30, "Trigger", "Lamp Job"), mh.lamp("off"),
                                           (0.2, "House Watcher", "Reading Lamp turned off")],
                     [mh.auto("trigger", "Lamp Job", ("file", {"name": "Hall_Off.py"}))],
                     scripts=mh.HALL_FILES)
    out = mh.ask(house, mh.ONE, tmp_path, monkeypatch)
    assert out["likely_cause"]["name"] == "House Watcher"


def test_a_plugin_whose_name_begins_with_script_is_a_plugin(tmp_path, monkeypatch):
    log = [(-0.1, "Script Minder", "Reading Lamp turned off: the hall is quiet"), mh.lamp("off")]
    cause = _cause(tmp_path, monkeypatch, [_runs("Quiet", "Hall_Off.py")], mh.HALL_FILES, log)
    assert (cause["entity_type"], cause["name"]) == ("plugin", "Script Minder")


# ── An action group, and what ran it ─────────────────────────────────────────

GROUP_AUTOS = [mh.auto("action_group", "Lamp Group", ("off",)),
               mh.auto("trigger", "Bedtime", ("group",)), mh.auto("schedule", "Late", ("group",))]


@pytest.mark.parametrize("log, named, also", [
    ([(-0.2, "Trigger", "Bedtime"), (-0.1, "Action Group", "Lamp Group")], "Bedtime", None),
    ([(-0.1, "Action Group", "Lamp Group"), (-0.1, "Trigger", "Bedtime")], "Bedtime", None),
    ([(-0.3, "Trigger", "Bedtime"), (-0.2, "Schedule", "Late"),
      (-0.1, "Action Group", "Lamp Group")], "Late", ["Bedtime"]),
    ([(-30, "Trigger", "Bedtime"), (-0.1, "Action Group", "Lamp Group")], "Lamp Group", None),
    ([(-0.1, "Action Group", "Lamp Group")], "Lamp Group", None)])
def test_what_ran_the_group_is_the_answer_and_the_group_is_how(log, named, also, tmp_path,
                                                              monkeypatch):
    house = mh.House("by group", None, [*log, mh.lamp("off")], GROUP_AUTOS)
    cause = mh.ask(house, mh.ONE, tmp_path, monkeypatch)["likely_cause"]
    assert cause["name"] == named and cause.get("or_possibly") == also
    if named != "Lamp Group":
        assert cause["through_action_group"] == {"id": mh.GROUP, "name": "Lamp Group"}
        many = mh.ask(house, "explain_device_changes", tmp_path, monkeypatch)
        assert many["by_cause"][0]["cause"].endswith(f"{named}, through Lamp Group")


@pytest.mark.parametrize("step, also", [(("plugin", {"label": "Fade"}), ["Hidden Off"]),
                                        (("off",), None)])
def test_a_hidden_one_that_may_have_done_it_is_given_beside_a_likelihood(step, also, tmp_path,
                                                                         monkeypatch):
    house = mh.House("beside it", None, [(-0.4, "Trigger", "Lamp Job"), mh.lamp("off")],
                     [mh.auto("trigger", "Lamp Job", step),
                      mh.auto("trigger", "Hidden Off", ("off",), hidden=True),
                      mh.auto("trigger", "Hidden On", ("on",), hidden=True)])
    cause = mh.ask(house, mh.ONE, tmp_path, monkeypatch)["likely_cause"]
    assert cause["name"] == "Lamp Job" and cause.get("or_possibly") == also


# ── A script that switches it in a roundabout way is still a cause ───────────

ROUNDABOUT = {
    "gathered first": f"todo = []\ntodo.append({mh.LAMP})\nfor d in todo:\n"
                      f"    indigo.device.turnOff(d)\n",
    "picked out by id": f"IDS = [{mh.LAMP}, 5]\nfor dev in indigo.devices:\n"
                        f"    if dev.id in IDS:\n        indigo.device.turnOff(dev.id)\n",
    "picked out by name": "for dev in indigo.devices:\n    if dev.name == 'Reading Lamp':\n"
                          "        indigo.device.turnOff(dev)\n",
    "a helper named as the command": f"def turnOff(dev):\n    indigo.device.turnOff(dev)\n"
                                     f"turnOff({mh.LAMP})\n",
    "ids in one text": f"for i in '{mh.LAMP},444'.split(','):\n"
                       f"    indigo.device.turnOff(int(i))\n"}


@pytest.mark.parametrize("how", ["file", "code"])
@pytest.mark.parametrize("shape", ROUNDABOUT)
def test_a_roundabout_switch_is_still_a_cause(shape, how, tmp_path, monkeypatch):
    source = ROUNDABOUT[shape]
    step = ("file", {"name": "Night.py"}) if how == "file" else ("code", {"source": source})
    files = {"Night.py": source} if how == "file" else {}
    logged = mh.House(shape, None, [(-0.4, "Schedule", "Night Off"), mh.lamp("off")],
                      [mh.auto("schedule", "Night Off", step)], scripts=files)
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    cause = mh.ask(logged, mh.ONE, tmp_path / "a", monkeypatch)["likely_cause"]
    assert cause["name"] == "Night Off"
    hidden = mh.House(shape, None, [mh.lamp("off")], [mh.auto("trigger", "Night", step, hidden=True)],
                      scripts=files, history={mh.SENSOR: [(-3600, {"onoffstate": 0}),
                                                          (0, {"onoffstate": 1})]})
    cause = mh.ask(hidden, mh.ONE, tmp_path / "b", monkeypatch)["likely_cause"]
    assert cause["name"] == "Night"


def test_a_roundabout_writer_is_not_passed_over_for_a_plain_one(tmp_path, monkeypatch):
    says = "indigo.server.log('Reading Lamp turned off: the hall is quiet')\n"
    files = {"Round.py": ROUNDABOUT["gathered first"] + says,
             "Plain.py": f"indigo.device.turnOff({mh.LAMP})\n" + says}
    autos = [_runs("Real", "Round.py"), _runs("Innocent", "Plain.py", watches=mh.TIMER, event=True)]
    cause = _cause(tmp_path, monkeypatch, autos, files, history={
        mh.SENSOR: [(-900, {"onoffstate": 0}), (-1, {"onoffstate": 1})]})
    assert cause["name"] == "Real"


# ── When each of them was due ────────────────────────────────────────────────

WENT_ON = {mh.SENSOR: [(-9000, {"onoffstate": 0}), (-600, {"onoffstate": 1})]}


@pytest.mark.parametrize("ran, log, history", [
    (_runs("Ran", "Hall_Off.py", delay=600), [], WENT_ON),
    (_runs("Ran", "Hall_Off.py", "schedule", at=-600, delay=600), [], None),
    (_runs("Ran", "Hall_Off.py", hidden=False, delay=600), [(-600.2, "Trigger", "Ran")], None),
    (_runs("Ran", "Hall_Off.py", hidden=False, delay=600),
     [(-0.3, "Schedule", 'trigger "Ran" (delayed action)')], None)])
def test_the_wait_of_its_own_step_is_counted(ran, log, history, tmp_path, monkeypatch):
    cause = _cause(tmp_path, monkeypatch, [ran, _event()], mh.HALL_FILES,
                   [*log, mh.SAID_OFF, mh.lamp("off")], history)
    assert cause["name"] == "Ran"
    assert "waits 600 seconds" in str(cause["evidence"]) or "(delayed action)" in str(log)


def test_the_wait_of_the_step_that_runs_its_group_is_counted_too(tmp_path, monkeypatch):
    autos = [mh.auto("trigger", "Ran", ("group", {"delay": 400}), hidden=True),
             mh.auto("action_group", "Lamp Group", ("file", {"name": "Hall_Off.py", "delay": 200})),
             _event()]
    cause = _cause(tmp_path, monkeypatch, autos, mh.HALL_FILES, history=WENT_ON)
    assert cause["name"] == "Ran" and "waits 600 seconds" in str(cause["evidence"])


def test_a_run_at_the_wrong_distance_for_its_wait_is_not_it(tmp_path, monkeypatch):
    autos = [_runs("Waits", "Hall_Off.py", delay=300), _event()]
    cause = _cause(tmp_path, monkeypatch, autos, mh.HALL_FILES, history=WENT_ON)
    assert cause["name"] == "By Event"


def test_a_wait_that_reaches_past_what_was_read_rules_nothing_out(tmp_path, monkeypatch):
    for hidden in (True, False):
        folder = tmp_path / str(hidden)
        folder.mkdir()
        autos = [_runs("Waits", "Hall_Off.py", hidden=hidden, delay=50000), _event()]
        cause = _cause(folder, monkeypatch, autos, mh.HALL_FILES, history=WENT_ON)
        assert cause["run_by_one_of"] == ["By Event", "Waits"]


@pytest.mark.parametrize("wait, known", [
    ("time.sleep(2)", True), ("time.sleep(120)", False), ("time.sleep(minutes)", False),
    ("DELAY = 90\ntime.sleep(DELAY)", False),
    ("DELAY = 1\nDELAY = 90\ntime.sleep(DELAY)", False), ("while busy:\n    time.sleep(1)", False),
    ("def rest():\n    time.sleep(1)\nfor i in range(99):\n    rest()", False),
    ("def rest():\n    time.sleep(1)\nrest()", True)])
def test_a_script_that_waits_before_it_logs_rules_nothing_out(wait, known, tmp_path, monkeypatch):
    files = {"Slow.py": f"{wait}\n{mh.HALL_FILES['Hall_Off.py']}"}
    autos = [_runs("By Sensor", "Slow.py"), _event(file="Slow.py")]
    cause = _cause(tmp_path, monkeypatch, autos, files, history=WENT_ON)
    if known:
        assert cause["name"] == "By Event"
    else:
        assert cause["run_by_one_of"] == ["By Event", "By Sensor"]


NOT_DUE = [(_runs("Dawn Job", "Hall_Off.py", "schedule", at=5 * 3600), None),
           (_runs("Visible", "Hall_Off.py", hidden=False), None),
           (_runs("Hidden", "Hall_Off.py"), WENT_ON)]


@pytest.mark.parametrize("auto, history", NOT_DUE)
def test_the_only_one_that_runs_it_is_not_blamed_when_it_was_not_due(auto, history, tmp_path,
                                                                     monkeypatch):
    cause = _cause(tmp_path, monkeypatch, [auto], mh.HALL_FILES, history=history)
    assert (cause["entity_type"], cause["name"]) == ("script", "Hall_Off.py")
    assert "run_by_one_of" not in cause and "id" not in cause
    assert ("the only automation that runs it was not due then; a person, a plugin or another "
            "script may have run it") in cause["evidence"]


def test_when_none_of_several_was_due_none_is_listed(tmp_path, monkeypatch):
    cause = _cause(tmp_path, monkeypatch, [a for a, _ in NOT_DUE], mh.HALL_FILES, history=WENT_ON)
    assert cause["name"] == "Hall_Off.py" and "run_by_one_of" not in cause
    assert "none of the 3 automations that run it was due then" in str(cause["evidence"])


def test_its_own_script_ran_whether_it_was_due_or_not(tmp_path, monkeypatch):
    own = mh.auto("schedule", "By Hand", ("code", {"source": mh.HALL_FILES["Hall_Off.py"]}),
                  hidden=True, at=5 * 3600)
    cause = _cause(tmp_path, monkeypatch, [own], {})
    assert cause["name"] == "By Hand" and "it was not due then" in str(cause["evidence"])


def _day_fields(offset, **more):
    day = datetime.datetime.now() - datetime.timedelta(hours=2) + datetime.timedelta(days=offset)
    flag = 1 << ((day.weekday() + 1) % 7)       # Sunday 1, Monday 2, up to Saturday 64
    return {"DayFlag": flag, "DateStartDay": day.day, "DateStartMonth": day.month,
            "DateStartYear": day.year, "DateEndDay": day.day, "DateEndMonth": day.month,
            "DateEndYear": day.year, **more}


@pytest.mark.parametrize("days, verdict", [
    ({}, "due"), (_day_fields(0, DateType=1), "due"), (_day_fields(1, DateType=1), "not"),
    (_day_fields(0, DateType=1, RepeatInterval=2), "unknown"),
    (_day_fields(0, DateType=1, DayFlag=0), "unknown"),
    (_day_fields(0, DateType=2, RepeatInterval=0), "due"),
    (_day_fields(-20, DateType=2, RepeatInterval=0), "not"),
    (_day_fields(0, DateType=2, RepeatInterval=0, DateStartYear=2020), "not"),
    (_day_fields(0, DateType=2, RepeatInterval=1, DateStartYear=2020), "due"),
    (_day_fields(0, DateType=2, RepeatInterval=1, DateStartYear=2999), "not"),
    (_day_fields(0, DateType=2, RepeatInterval=3, DateStartYear=2020), "unknown"),
    ({"RepeatInterval": 3}, "unknown"), ({"DateType": 3}, "unknown"),
    (_day_fields(-1, UseEndLimit=True), "not"), (_day_fields(1, UseEndLimit=True), "due"),
    ({"UseEndLimit": True}, "unknown")])
def test_a_set_time_counts_only_on_a_day_it_runs(days, verdict, tmp_path, monkeypatch):
    autos = [_runs("By Clock", "Hall_Off.py", "schedule", at=0, days=days), _event()]
    cause = _cause(tmp_path, monkeypatch, autos, mh.HALL_FILES)
    if verdict == "unknown":
        assert cause["run_by_one_of"] == ["By Clock", "By Event"]
    else:
        assert cause["name"] == ("By Clock" if verdict == "due" else "By Event")
        assert ("its set time" in str(cause["evidence"])) is (verdict == "due")
    # The same rule for a hidden schedule with a step of its own on the lamp.
    (tmp_path / "own").mkdir()
    house = mh.House("own step", None, [mh.lamp("off")], [
        mh.auto("schedule", "By Clock", ("off",), hidden=True, at=0, days=days)])
    out = mh.ask(house, mh.ONE, tmp_path / "own", monkeypatch)
    named = out["likely_cause"] and out["likely_cause"]["name"]
    assert named == ("By Clock" if verdict == "due" else None)
    assert bool(out.get("possible_causes")) is (verdict == "unknown")


def test_a_set_time_just_before_midnight_is_just_before_it(tmp_path, monkeypatch):
    midnight = datetime.datetime.combine(datetime.date.today(), datetime.time())
    autos = [_runs("By Clock", "Hall_Off.py", "schedule", at=-2,
                   days=_day_fields(0, DateType=1, DayFlag=1 << (midnight.isoweekday() - 1) % 7)),
             _event()]
    # After midnight by a second; its set time was the last of the day before.
    log = [(0.5, *mh.SAID_OFF[1:]), (1, *mh.lamp("off")[1:])]
    cause = _cause(tmp_path, monkeypatch, autos, mh.HALL_FILES, log, when=midnight)
    assert cause["name"] == "By Clock"


def test_one_whose_condition_was_met_long_before_does_not_go_first(tmp_path, monkeypatch):
    history = {mh.SENSOR: [(-900, {"onoffstate": 0}), (-40, {"onoffstate": 1})]}
    cause = _cause(tmp_path, monkeypatch, [_runs("By Sensor", "Hall_Off.py"), _event()],
                   mh.HALL_FILES, history=history)
    assert cause["run_by_one_of"] == ["By Event", "By Sensor"]


def test_its_own_line_in_the_log_says_that_a_visible_one_ran(tmp_path, monkeypatch):
    autos = [_runs("Seen", "Hall_Off.py", hidden=False), _event()]
    (tmp_path / "ran").mkdir()
    # Its line, and its step ruled out by a change it already explains, so the
    # script's own line has to lead to it.
    from mcp_server.tools.automation_detail import change_engine
    monkeypatch.setattr(change_engine, "UNREAD_SCRIPT_SECONDS", -1.0)
    monkeypatch.setattr(change_engine.DeviceInquiry, "rank", lambda self, change: [])
    cause = _cause(tmp_path / "ran", monkeypatch, autos, mh.HALL_FILES,
                   [(-0.4, "Trigger", "Seen"), mh.SAID_OFF, mh.lamp("off")])
    assert cause["name"] == "Seen" and "ran 0.3 seconds before the line" in str(cause["evidence"])
    # A step that waits has a line of its own when it acts.
    (tmp_path / "waited").mkdir()
    cause = _cause(tmp_path / "waited", monkeypatch,
                   [_runs("Seen", "Hall_Off.py", hidden=False, delay=600), _event()],
                   mh.HALL_FILES, [(-0.4, "Schedule", 'trigger "Seen" (delayed action)'),
                                   mh.SAID_OFF, mh.lamp("off")])
    assert cause["name"] == "Seen" and "ran 0.3 seconds before the line" in str(cause["evidence"])
    cause = _cause(tmp_path, monkeypatch, autos, mh.HALL_FILES)
    assert cause["name"] == "By Event", "no line, so it did not run"


@pytest.mark.parametrize("meta", ["truncated", "unread"])
def test_a_log_not_read_whole_does_not_say_that_one_did_not_run(meta, tmp_path, monkeypatch):
    from mcp_server.tools.automation_detail import change_engine
    read = change_engine.DeviceInquiry._read_log

    def short(self):
        read(self)
        if meta == "truncated":
            self.log_meta = {**self.log_meta, "truncated": True}
        else:
            self.log_unread = "The event log could not be read."
    monkeypatch.setattr(change_engine.DeviceInquiry, "_read_log", short)
    autos = [_runs("Seen", "Hall_Off.py", hidden=False), _event()]
    cause = _cause(tmp_path, monkeypatch, autos, mh.HALL_FILES)
    assert cause["run_by_one_of"] == ["By Event", "Seen"]


def test_one_that_is_switched_off_did_not_run_it(tmp_path, monkeypatch):
    autos = [_event("Off", enabled=False), _event()]
    cause = _cause(tmp_path, monkeypatch, autos, mh.HALL_FILES)
    assert cause["name"] == "By Event" and "the only automation" in str(cause["evidence"])


def test_the_conditions_of_the_one_named_are_said(tmp_path, monkeypatch):
    for dark in (True, False):
        folder = tmp_path / str(dark)
        folder.mkdir()
        cause = _cause(folder, monkeypatch, [_event(only_if_dark=dark)], mh.HALL_FILES)
        assert ("it has conditions, and whether they were met then is not known"
                in cause["evidence"]) is dark


# ── Which file it is ─────────────────────────────────────────────────────────

def test_a_file_matched_by_its_name_alone_is_said_to_be(tmp_path, monkeypatch):
    far = _event("Elsewhere", folder="old backup")
    cause = _cause(tmp_path, monkeypatch, [far], mh.HALL_FILES)
    assert cause["name"] == "Elsewhere"
    assert "matched by file name only" in str(cause["evidence"])
    assert "the only automation that runs it" not in str(cause["evidence"])
    # The other tool that answers this says so as well.
    (tmp_path / "explain").mkdir()
    house = mh.House("by name", None, [mh.SAID_OFF, mh.lamp("off")], [far], scripts=mh.HALL_FILES)
    out = mh.ask(house, "explain_device_changes", tmp_path / "explain", monkeypatch)
    cause = out["events"][0]["likely_cause"]
    assert cause["name"] == "Elsewhere" and "matched by file name only" in str(cause["evidence"])
    (tmp_path / "two").mkdir()
    cause = _cause(tmp_path / "two", monkeypatch, [far, _event("Afar", folder="older")],
                   mh.HALL_FILES)
    assert cause["run_by_one_of"] == ["Afar", "Elsewhere"]
    assert str(cause["evidence"]).count("matched by file name only") == 2
    (tmp_path / "sure").mkdir()
    cause = _cause(tmp_path / "sure", monkeypatch, [far, _event("Here")], mh.HALL_FILES)
    assert cause["name"] == "Here" and "file name only" not in str(cause["evidence"])


def test_the_other_script_folders_file_of_that_name_is_another_file(tmp_path, monkeypatch):
    autos = [_event("Other", folder="scripts"), _event("Here")]
    cause = _cause(tmp_path, monkeypatch, autos, mh.HALL_FILES)
    assert cause["name"] == "Here" and "the only automation" in str(cause["evidence"])
    (tmp_path / "alone").mkdir()
    cause = _cause(tmp_path / "alone", monkeypatch, autos[:1], mh.HALL_FILES)
    assert cause["entity_type"] == "script" and "Other" not in str(cause)


def test_a_link_that_cannot_be_read_may_be_the_one_missing(tmp_path, monkeypatch):
    autos = [_event("One"), _event("Two"), _event("Lost", file="nothing")]
    cause = _cause(tmp_path, monkeypatch, autos, mh.HALL_FILES)
    assert cause["run_by_one_of"] == ["One", "Two"]
    assert "1 automation's linked script could not be read" in str(cause["evidence"])


@pytest.mark.parametrize("text, named", [("{name} went {way}", False),
                                         ("{name} turned off: the hall is quiet", True)])
def test_a_script_that_does_not_name_the_device_needs_a_telling_line(text, named, tmp_path,
                                                                     monkeypatch):
    files = {"All.py": f"for lamp in lit():\n    indigo.device.turnOff(lamp)\n"
                       f"    indigo.server.log(f'{text}')\n"}
    said = "Reading Lamp turned off: the hall is quiet" if named else "Reading Lamp went off"
    out = mh.ask(mh.House("all", None, [(-0.1, "Script", said), mh.lamp("off")],
                          [_event(file="All.py")], scripts=files),
                 mh.ONE, tmp_path, monkeypatch)
    assert bool(out["likely_cause"]) is named


# ── A plugin's word beside what else may have done it ────────────────────────

def test_a_plugins_word_does_not_hide_what_else_may_have_done_it(tmp_path, monkeypatch):
    autos = [mh.auto("trigger", f"Hidden {n}", ("off",), hidden=True) for n in range(3)]
    house = mh.House("beside a claim", None, [mh.lamp("off"),
                                              (0.4, "House Watcher", "Reading Lamp turned off")], autos)
    cause = mh.ask(house, mh.ONE, tmp_path, monkeypatch)["likely_cause"]
    assert cause["name"] == "House Watcher"
    assert cause["or_possibly"] == ["Hidden 0", "Hidden 1", "Hidden 2"]


def test_a_plugins_word_does_not_go_before_a_script_run_just_then(tmp_path, monkeypatch):
    house = mh.House("just before", None, [(-3, "Trigger", "Lamp Job"), mh.lamp("off"),
                                           (0.2, "House Watcher", "Reading Lamp turned off")],
                     [mh.auto("trigger", "Lamp Job", ("file", {"name": "Hall_Off.py"}))],
                     scripts=mh.HALL_FILES)
    assert mh.ask(house, mh.ONE, tmp_path, monkeypatch)["likely_cause"]["name"] \
        == "Lamp Job"


def test_one_word_of_a_plugin_is_for_one_change(tmp_path, monkeypatch):
    log = [(-4, "Example Lamps", 'sent "Reading Lamp" off'),
           (-2, "Example Lamps", 'sent "Reading Lamp" on'), mh.lamp("off"),
           (-3.9, "House Watcher", "Reading Lamp turned off")]
    out = mh.ask(mh.House("twice", None, log), "explain_device_changes", tmp_path, monkeypatch)
    named = [(e.get("likely_cause") or {}).get("name") for e in out["events"]]
    assert named.count("House Watcher") == 1 and len(named) == 3


def _porch(tmp_path, monkeypatch, script, hidden):
    """What is given for an off, when Porch Motion runs this and nothing else did."""
    log = [mh.lamp("off")] if hidden else [(-0.3, "Trigger", "Porch Motion"), mh.lamp("off")]
    house = mh.House("porch", None, log, [_runs("Porch Motion", "Porch.py", hidden=hidden)],
                     scripts={"Porch.py": f"LAMP = {mh.LAMP}\n{script}\n"})
    out = mh.ask(house, mh.ONE, tmp_path, monkeypatch)
    return [c["name"] for c in [out["likely_cause"], *out.get("possible_causes", [])] if c]


@pytest.mark.parametrize("hidden", [True, False], ids=["it leaves no line", "its run is logged"])
@pytest.mark.parametrize("otherwise", [
    "import threading\nthreading.Timer(60, indigo.device.turnOff, [LAMP]).start()",
    "if not dark:\n    indigo.actionGroup.execute(777888999)",
    "if not dark:\n    requests.get('http://192.0.2.4/relay/0?turn=off')",
    "if not dark:\n    indigo.device.turnOff(LAMP)",
])
def test_a_script_seen_to_switch_on_may_have_switched_off_another_way(otherwise, hidden, tmp_path,
                                                                      monkeypatch):
    # It was ruled out as one that only ever goes the other way.
    script = f"indigo.device.turnOn(LAMP)\n{otherwise}"
    assert _porch(tmp_path, monkeypatch, script, hidden) == ["Porch Motion"]


@pytest.mark.parametrize("hidden", [True, False], ids=["it leaves no line", "its run is logged"])
def test_a_script_that_can_only_switch_on_did_not_switch_off(hidden, tmp_path, monkeypatch):
    assert _porch(tmp_path, monkeypatch, "indigo.device.turnOn(LAMP)", hidden) == []
