#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_script_opened_by_a_script.py
# Description: An automation whose own short script opens and runs a script file
#              is tied to what that file does, as one with a linked file is; and
#              a script that only names a device is not blamed long afterwards.
# Author:      CliveS & Claude Opus 5.6
# Date:        22-12-2026
# Version:     1.0

import os

import pytest

import made_up_houses as mh
from mcp_server.tools.automation_detail.detail_renderer import files_run_by

FILE = "Lamp_Follow.py"
WITH_FOLDER = f'exec(open("/x/Python Scripts/{FILE}", encoding="utf-8").read(), globals())\n'
NO_FOLDER = f'import subprocess\nsubprocess.run(["python3", os.path.join(FOLDER, "{FILE}")])\n'
HANDS_IT_ON = f"import lamps\nlamps.look_after({mh.LAMP})\n"      # what that does is not known
READS_IT = f"import indigo\nlit = indigo.devices[{mh.LAMP}].onState\n"


def _asked(tmp_path, monkeypatch, automations, log, scripts=None):
    """Both tools' answer for the change asked about, which must agree."""
    house = mh.House("opens a file", None, log, automations, scripts=scripts or {})
    one = mh.ask(house, mh.ONE, tmp_path, monkeypatch)
    wanted = house.when.strftime("%Y-%m-%d %H:%M:%S")
    many = [e for e in mh.ask(house, "explain_device_changes", tmp_path, monkeypatch)["events"]
            if e["time"].startswith(wanted)]
    assert len(many) == 1 and _named(many[0]) == _named(one)
    return one


def _named(event):
    return (event["likely_cause"] or {}).get("name")


# ── Which files a step runs ──────────────────────────────────────────────────

@pytest.mark.parametrize("source, files", [
    (WITH_FOLDER, [f"/x/Python Scripts/{FILE}"]),
    (NO_FOLDER, [FILE]),
    ("import runpy\nrunpy.run_path('/x/a.py')\nrunpy.run_path('/x/b.py')", ["/x/a.py", "/x/b.py"]),
    ("spec = importlib.util.spec_from_file_location('a', '/x/a.py')", ["/x/a.py"]),
    (WITH_FOLDER * 2, [f"/x/Python Scripts/{FILE}"]),
    ("# exec(open('/x/old.py').read())\n", []),
    ("    # exec(open('/x/old.py').read())\nexec(open('/x/new.py').read())", ["/x/new.py"]),
    ("indigo.server.log('see /x/a.py')\nlog('a.py')", []),       # named, not run
    ("exec('x = 1')", []),
    ("", []), (None, []), (7, [])])
def test_the_files_an_embedded_script_opens_and_runs(source, files):
    assert files_run_by({"ScriptUseLink": False, "ScriptSource": source}) == files


def test_a_linked_step_runs_its_own_file_and_nothing_its_old_text_names():
    """Indigo keeps the embedded text beside the link after a change of mind."""
    assert files_run_by({"ScriptUseLink": True, "ScriptSource": WITH_FOLDER}) == []


# ── What switched it ─────────────────────────────────────────────────────────

@pytest.mark.parametrize("source", [WITH_FOLDER, NO_FOLDER, WITH_FOLDER.lower().replace("utf-8", "UTF-8")])
def test_an_automation_that_opens_a_script_is_tied_to_what_the_script_does(source, tmp_path,
                                                                            monkeypatch):
    job = mh.auto("trigger", "Lamp Job", ("code", {"source": source}))
    log = [(-0.4, "Trigger", "Lamp Job"), mh.lamp("off")]
    out = _asked(tmp_path, monkeypatch, [job], log, {FILE: mh.ONLY_OFF})
    assert _named(out) == "Lamp Job" and out["likely_cause"]["confidence"] == "heuristic"
    assert any(f"runs the script file Python Scripts/{FILE}" in e or f"runs the script file {FILE}" in e
               for e in out["likely_cause"]["evidence"]), out["likely_cause"]
    log[-1] = mh.lamp("on")                 # the file only ever turns it off
    out = _asked(tmp_path, monkeypatch, [job], log, {FILE: mh.ONLY_OFF})
    assert out["likely_cause"] is None


def test_who_controls_says_that_the_automation_opens_the_file(tmp_path, monkeypatch):
    house = mh.House("opens a file", None, [mh.lamp("off")],
                     [mh.auto("trigger", "Lamp Job", ("code", {"source": WITH_FOLDER})),
                      mh.auto("schedule", "No Folder", ("code", {"source": NO_FOLDER}))],
                     scripts={FILE: mh.ONLY_OFF, "Nobody.py": mh.ONLY_OFF})
    out = mh.ask(house, "who_controls", tmp_path, monkeypatch, device=mh.LAMP, days=None,
                 around_time=None)
    said = {c["name"]: c["matched"] for c in out["controls"]}
    assert "own script opens that file" in said["Lamp Job"]
    assert "file name only" not in said["Lamp Job"]
    assert "no folder given, so it is matched by file name only" in said["No Folder"]
    run_by = {os.path.basename(s["script"]): s["run_by"] for s in out["scripts"]}
    assert run_by[FILE] == ["Lamp Job", "No Folder"]
    assert "was found that runs this file" in run_by["Nobody.py"]


@pytest.mark.parametrize("step", [("file", {"name": FILE}), ("code", {"source": WITH_FOLDER})])
def test_a_house_with_one_script_folder_is_followed_too(step, tmp_path, monkeypatch):
    """The script is then listed without its folder, and the automation's own
    path still has one."""
    house = mh.House("one folder", None, [mh.lamp("off")], [mh.auto("trigger", "Lamp Job", step)],
                     scripts={FILE: mh.ONLY_OFF})
    out = mh.ask(house, "who_controls", tmp_path, monkeypatch, device=mh.LAMP, days=None,
                 around_time=None,
                 setup=lambda h: setattr(h.device_control_map, "script_dirs_provider",
                                         lambda: [str(tmp_path / "Python Scripts")]))
    assert [s["run_by"] for s in out["scripts"]] == [["Lamp Job"]]
    assert "file name only" not in out["controls"][0]["matched"]


# ── Long before ──────────────────────────────────────────────────────────────

@pytest.mark.parametrize("ago, source, blamed", [
    (9.5, HANDS_IT_ON, True), (10.5, HANDS_IT_ON, False),
    (30, mh.EITHER_WAY, False), (30, mh.ONLY_OFF, True)])
def test_a_script_that_only_names_the_device_is_not_blamed_long_after(ago, source, blamed,
                                                                      tmp_path, monkeypatch):
    out = _asked(tmp_path, monkeypatch, [mh.auto("trigger", "Porch Job", ("code", {"source": source}))],
                 [(-ago, "Trigger", "Porch Job"), mh.lamp("off")])
    assert _named(out) == ("Porch Job" if blamed else None)
    if not blamed:
        possible = out["possible_causes"]
        assert [(p["name"], round(p["seconds_before_event"])) for p in possible] == [("Porch Job", round(ago))]
        assert "too long before" in out["nearest_activity"]["note"]
        assert "Porch Job, which ran well before" in str(out["notes"])


def test_a_plugins_own_step_may_still_come_long_before(tmp_path, monkeypatch):
    out = _asked(tmp_path, monkeypatch, [mh.auto("trigger", "Lamp Job", ("plugin", {"label": "Fade"}))],
                 [(-30, "Trigger", "Lamp Job"), mh.lamp("off")])
    assert _named(out) == "Lamp Job"


def test_a_script_that_only_reads_the_device_is_no_cause(tmp_path, monkeypatch):
    for hidden, log in ((False, [(-0.4, "Trigger", "Porch Job")]), (True, [])):
        job = mh.auto("trigger", "Porch Job", ("code", {"source": READS_IT}), hidden=hidden)
        out = _asked(tmp_path, monkeypatch, [job], [*log, mh.lamp("off")])
        assert out["likely_cause"] is None and "possible_causes" not in out
        assert out["hidden_from_event_log"] == []


def test_a_run_long_before_is_not_given_as_the_runner_of_a_scripts_line(tmp_path, monkeypatch):
    out = _asked(tmp_path, monkeypatch,
                 [mh.auto("trigger", "Porch Job", ("code", {"source": HANDS_IT_ON})),
                  mh.auto("trigger", "Night Job", ("code", {"source": mh.EITHER_WAY}), hidden=True)],
                 [(-30, "Trigger", "Porch Job"), (-0.2, "Script", "Reading Lamp turned off"),
                  mh.lamp("off")])
    assert out["likely_cause"]["run_by_one_of"] == ["Night Job"]


def test_the_summary_tells_a_hidden_one_from_one_that_ran_long_before(tmp_path, monkeypatch):
    house = mh.House("both kinds", None, [(-30, "Trigger", "Porch Job"), mh.lamp("off")],
                     [mh.auto("trigger", "Porch Job", ("code", {"source": HANDS_IT_ON})),
                      mh.auto("trigger", "Night Job", ("off",), hidden=True)])
    out = mh.ask(house, "explain_device_changes", tmp_path, monkeypatch)
    [group] = out["by_cause"]
    assert group["possible_causes"] == ["Night Job", "Porch Job"]
    assert group["cause"].endswith(
        ": perhaps Night Job, hidden from the event log, or Porch Job, which ran well before and "
        "may change it, or something Indigo does not record")
