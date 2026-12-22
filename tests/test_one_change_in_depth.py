"""One tool for "what switched it?": explain_device_changes lists every change,
or takes one in depth when a time, a number or a piece of a log line picks it."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import made_up_houses as mh

from mcp_server import registry

ON = mh.auto("trigger", "Porch Lamp On", ("on",))
OFF = mh.auto("schedule", "Lamp Out", ("off",))


def _house():
    return mh.House("on, off and on again", None, [
        (-7200, "Trigger", "Porch Lamp On"), (-7199, "Example Lamps", 'sent "Reading Lamp" on'),
        (-3600, "Schedule", "Lamp Out"), (-3599, "Example Lamps", 'sent "Reading Lamp" off'),
        (-1, "Trigger", "Porch Lamp On"), (0, "Example Lamps", 'sent "Reading Lamp" on')],
        [ON, OFF])


@pytest.mark.parametrize("picked, seconds, cause", [
    ({"occurrence": 1}, 0, "Porch Lamp On"), ({"occurrence": 2}, -3599, "Lamp Out"),
    ({"occurrence": 1, "contains": "off"}, -3599, "Lamp Out"),
    ({"occurrence": 2, "contains": "on"}, -7199, "Porch Lamp On")])
def test_one_change_in_depth(picked, seconds, cause, tmp_path, monkeypatch):
    made = _house()
    out = mh.ask(made, mh.ONE, tmp_path, monkeypatch, around_time=None, **picked)
    assert out["target_event"]["timestamp"][:19] == made.at(seconds).strftime("%Y-%m-%d %H:%M:%S")
    assert out["likely_cause"]["name"] == cause
    assert "candidates" in out and "events" not in out


def test_a_time_of_day_narrows_one_change_too(tmp_path, monkeypatch):
    made = _house()
    hour = made.at(-3599)
    out = mh.ask(made, mh.ONE, tmp_path, monkeypatch, around_time=None, occurrence=1,
                 between=f"{hour:%H:%M}-{hour:%H:%M}")
    assert out["likely_cause"]["name"] == "Lamp Out"
    (tmp_path / "2").mkdir()
    out = mh.ask(made, mh.ONE, tmp_path / "2", monkeypatch, around_time=None, occurrence=1,
                 between="late")
    assert out["success"] is False and "between must look like" in out["error"]


def test_without_a_time_or_a_number_it_lists_them_all(tmp_path, monkeypatch):
    out = mh.ask(_house(), "explain_device_changes", tmp_path, monkeypatch)
    assert out["change_count"] == 3 and "target_event" not in out


@pytest.mark.parametrize("args, says", [
    ({"device": None}, "give a device, or search_text"),
    ({"search_text": "on"}, "not both"), ({"occurrence": True}, "occurrence")])
def test_what_it_cannot_start_from_is_said(args, says, tmp_path, monkeypatch):
    out = mh.ask(_house(), mh.ONE, tmp_path, monkeypatch, **{"around_time": None, **args})
    assert out["success"] is False and says in out["error"], out


def test_the_old_name_is_told_where_it_went():
    assert registry.spec_for("investigate_event") is None
    said = registry.unknown_tool("investigate_event")
    assert said.startswith("Unknown tool: investigate_event") and "explain_device_changes" in said
    assert registry.unknown_tool("make_tea") == "Unknown tool: make_tea"
