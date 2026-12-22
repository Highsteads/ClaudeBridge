"""Indigo logs every command that its Z-Wave, INSTEON and X10 interfaces send.
So a change those interfaces only report, with no command before it, was made at
the device: its own switch, its own timer, or a controller it listens to."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import made_up_houses as mh

from mcp_server.tools.automation_detail import change_engine as engine
from mcp_server.tools.automation_detail import change_words as words

ITSELF = "the device itself"
OFF_BY_HAND = (0, "Z-Wave", 'received "Reading Lamp" status update is off')
OFF = mh.auto("schedule", "Lamp Out", ("off",))
SCRIPT = mh.auto("trigger", "Lamp Script", ("file", {"name": "lamp_off.py"}))
FILES = {"lamp_off.py": f"import indigo\nindigo.device.turnOff({mh.LAMP})\n"}


def _asked(tmp_path, monkeypatch, *before, plugin=mh.ZWAVE, automations=(), last=OFF_BY_HAND, **house):
    """What each tool names as the cause of the last line, with its reply."""
    seen = []
    for number, tool in enumerate(("explain_device_changes", mh.ONE)):
        folder = tmp_path / str(number)
        folder.mkdir()
        out = mh.ask(mh.House("at the device", None, [*before, last], automations, plugin=plugin,
                              **house), tool, folder, monkeypatch)
        event = out["events"][0] if "events" in out else out
        seen.append((event.get("likely_cause") or {}))
    assert seen[0].get("name") == seen[1].get("name"), seen
    return seen[0]


def test_a_report_with_no_command_before_it_was_made_at_the_device(tmp_path, monkeypatch):
    cause = _asked(tmp_path, monkeypatch)
    assert cause["name"] == ITSELF and cause["entity_type"] == "device_itself"
    assert "no command to the device in the 60 seconds before it" in cause["evidence"][0]
    assert "own switch or timer" in cause["means"]


@pytest.mark.parametrize("source, plugin", [
    ("INSTEON", ""), ("Insteon", ""), ("X10", ""), ("Z-Wave", mh.ZWAVE)])
def test_so_it_is_for_every_interface_of_indigos_own(source, plugin, tmp_path, monkeypatch):
    line = (0, source, 'received "Reading Lamp" off')
    assert _asked(tmp_path, monkeypatch, plugin=plugin, last=line).get("name") == ITSELF


def test_the_devices_own_words_are_quoted(tmp_path, monkeypatch):
    line = (0, "Z-Wave", 'received "Reading Lamp" status update is off (via timer)')
    assert "its report says: via timer" in _asked(tmp_path, monkeypatch, last=line)["evidence"]


@pytest.mark.parametrize("before", [
    (-1, "Z-Wave", 'sent "Reading Lamp" off'),              # slow to say so
    (-50, "Z-Wave", 'sent "Reading Lamp" off'),
    (-1, "Z-Wave", 'sent "Whole House Scene" off'),         # may hold the lamp
    (-1, "Z-Wave", "sent all lights off")])
def test_a_command_before_it_may_be_what_it_reports(before, tmp_path, monkeypatch):
    assert _asked(tmp_path, monkeypatch, before).get("name") != ITSELF


@pytest.mark.parametrize("before", [
    (-30, "Z-Wave", 'sent "Reading Lamp" on'),              # the other way
    (-70, "Z-Wave", 'sent "Reading Lamp" off'),             # too long before
    (-1, "Z-Wave", 'sent "Barn Door" off'),                 # another device of the house
    (-20, "Z-Wave", 'sent "Whole House Scene" off'),        # not just before
    (-1, "INSTEON", 'sent "Porch Scene" off'),              # another interface
    (-1, "Z-Wave", 'sent "Reading Lamp" status request'),
    (-1, "Z-Wave", 'sent "Reading Lamp" energy request')])
def test_a_command_that_cannot_be_it_changes_nothing(before, tmp_path, monkeypatch):
    assert _asked(tmp_path, monkeypatch, before).get("name") == ITSELF


@pytest.mark.parametrize("source", ["Z-Wave", "Example Lamps"])
def test_a_plugins_device_logs_as_it_likes_so_nothing_is_said(source, tmp_path, monkeypatch):
    line = (0, source, 'received "Reading Lamp" is off')
    assert _asked(tmp_path, monkeypatch, plugin=mh.OWN_PLUGIN, last=line) == {}


def test_a_line_that_neither_sends_nor_reports_says_nothing_of_it(tmp_path, monkeypatch):
    line = (0, "X10", '"Reading Lamp" is off')
    assert _asked(tmp_path, monkeypatch, plugin="", last=line).get("name") != ITSELF


def test_only_the_three_interfaces_log_all_they_send(tmp_path, monkeypatch):
    # Even for a device that counts as Indigo's own, when another source reported it.
    monkeypatch.setattr(engine, "is_native", lambda plugin_id: True)
    line = (0, "Example Lamps", 'received "Reading Lamp" is off')
    assert mh.OWN_PLUGIN.startswith("com.example.")
    assert _asked(tmp_path, monkeypatch, plugin=mh.OWN_PLUGIN, last=line).get("name") != ITSELF


def test_a_log_read_for_less_than_a_minute_before_it_cannot_say(tmp_path, monkeypatch):
    # Twenty seconds into the day that is asked about.
    house = mh.House("at the device", None, [(20 - 22 * 3600, *OFF_BY_HAND[1:])],
                     plugin=mh.ZWAVE)
    for number, (seconds, named) in enumerate(((10, False), (60, True))):
        folder = tmp_path / str(number)
        folder.mkdir()
        out = mh.ask(house, "explain_device_changes", folder, monkeypatch, days=1,
                     lookback_seconds=seconds)
        assert ((out["events"][0]["likely_cause"] or {}).get("name") == ITSELF) is named, seconds


@pytest.mark.parametrize("tool, args, itself", [
    ("device_control", {"device": mh.LAMP, "action": "off"}, False),
    ("execute_indigo_python", {"code": f"indigo.device.turnOff({mh.LAMP})"}, False),
    ("execute_indigo_python", {"code": f"print(indigo.devices[{mh.LAMP}])"}, True)])
def test_a_command_claude_bridge_gave_a_moment_before_stays(tool, args, itself, tmp_path,
                                                            monkeypatch):
    cause = _asked(tmp_path, monkeypatch, claude=[(-0.3, tool, args)])
    assert cause["name"] == (ITSELF if itself else "Claude Bridge")


def test_a_step_that_ran_a_moment_before_stays_the_cause(tmp_path, monkeypatch):
    # An action can keep its own command out of the log.
    ran = (-1, "Schedule", "Lamp Out")
    assert _asked(tmp_path, monkeypatch, ran, automations=[OFF]).get("name") == "Lamp Out"


def test_one_that_ran_well_before_it_is_not(tmp_path, monkeypatch):
    ran = (-20, "Schedule", "Lamp Out")
    out = mh.ask(mh.House("at the device", None, [ran, OFF_BY_HAND], [OFF], plugin=mh.ZWAVE),
                 mh.ONE, tmp_path, monkeypatch)
    assert out["likely_cause"]["name"] == ITSELF
    assert "only the device's own report" in out["candidates"][0]["not_the_cause"]


def test_a_script_that_names_it_is_not_the_cause_either(tmp_path, monkeypatch):
    ran, says = (-1, "Trigger", "Lamp Script"), (-0.5, "Script", "Reading Lamp left alone")
    assert _asked(tmp_path, monkeypatch, ran, says, automations=[SCRIPT],
                  scripts=FILES).get("name") == ITSELF


def test_a_log_that_could_not_all_be_read_says_nothing_of_it(tmp_path, monkeypatch):
    monkeypatch.setattr(engine, "scan_problem", lambda meta: "Part of the log could not be read.")
    assert _asked(tmp_path, monkeypatch).get("name") != ITSELF


def test_more_commands_than_are_kept_leave_it_open(tmp_path, monkeypatch):
    monkeypatch.setattr(engine, "MAX_COMMAND_LINES", 2)
    later = [(n, "Z-Wave", 'sent "Unknown Scene" on') for n in (1, 2, 3)]
    assert _asked(tmp_path, monkeypatch, *later).get("name") != ITSELF


@pytest.mark.parametrize("line, command, report", [
    ('sent "Reading Lamp" on', True, False), ('sent "Reading Lamp" status request', False, False),
    ('  sent "Reading Lamp" set brightness to 40%', True, False),
    ('received "Reading Lamp" status update is on', False, True),
    ('"Reading Lamp" sent on', False, False), ("", False, False)])
def test_which_lines_are_commands_and_which_are_reports(line, command, report):
    assert (words.is_command(line), words.is_report(line)) == (command, report)


@pytest.mark.parametrize("line, how", [
    ('received "Side Gate Lock" locked (via timer)', "via timer"),
    ('received "Side Gate Lock" unlocked (keypad (user 2))', "keypad (user 2)"),
    ('received "Lamp (Hall)" status update is on', None), ("", None), (None, None)])
def test_how_a_report_says_it_was_done(line, how):
    assert words.how_it_says(line) == how
