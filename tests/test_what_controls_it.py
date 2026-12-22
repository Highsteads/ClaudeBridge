#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_what_controls_it.py
# Description: What can change a device, and when: house-wide steps, kinds of
#              step that are not decoded, schedules by weekday and by date,
#              control page tiles, other devices' settings, and what a reply
#              says when a place could not be read.
# Author:      CliveS & Claude Opus 5.6
# Date:        22-12-2026
# Version:     1.0

import base64
import datetime
import logging
import os
import re
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from mcp_server.adapters.indidb.reverse_index import build_reverse_index
from mcp_server.adapters.indidb.store import IndiDbStructureStore, unread_warning
from mcp_server.common.broadcast_reach import reaches
from mcp_server.common.control_page import describe_action_steps, describe_element
from mcp_server.common.script_refs import find_script_references
from mcp_server.tools.automation_detail import automation_detail_handler as adh
from mcp_server.tools.automation_detail import detail_renderer as dr
from mcp_server.tools.automation_detail import device_control_map as dcm
from mcp_server.tools.log_query import log_query_handler as lq
from mcp_server.tools.schedule_control import schedule_control_handler as sch

LOG = logging.getLogger("test-what-controls-it")
LAMP, PLUG, FAN, MODE = 101010101, 202020202, 303030303, 404040404
ZWAVE = "com.perceptiveautomation.indigoplugin.zwave"
TRIG, NIGHT, GROUP, ORPHAN = 505050505, 606060606, 707070707, 808080808
CLOCK = {"TimeType": 0, "Time": 68400}


# ── A small house: its database file, its live objects, its folders ──────────

def _xml(tag, value):
    if isinstance(value, bool):
        return f'<{tag} type="bool">{str(value).lower()}</{tag}>'
    if isinstance(value, int):
        return f'<{tag} type="integer">{value}</{tag}>'
    if isinstance(value, dict):
        return (f'<{tag} type="dict">' + "".join(_xml(k, v) for k, v in value.items())
                + f"</{tag}>")
    if isinstance(value, list):
        return f'<{tag} type="vector">' + "".join(_xml("Item", v) for v in value) + f"</{tag}>"
    text = str(value).replace("&", "&amp;").replace("<", "&lt;")
    return f'<{tag} type="string">{text}</{tag}>'


def _step(action, device=None, **more):
    return {"Class": 1, "DeviceAction": action, **({"DeviceID": device} if device else {}), **more}


def _auto(ident, name, *steps, **more):
    return {"ID": ident, "Name": name, "Enabled": True, "Class": 100,
            "Condition": more.pop("condition", {"Type": 0}),
            "ActionGroup": {"ActionSteps": list(steps)}, **more}


def _group(ident, name, *steps):
    return {"ID": ident, "Name": name, "Condition": {"Type": 0}, "ActionSteps": list(steps)}


class House:
    def __init__(self, tmp_path, monkeypatch):
        self.tmp, self.mp = tmp_path, monkeypatch
        self.path = tmp_path / "House.indiDb"
        self.scripts = tmp_path / "Python Scripts"
        self.scripts.mkdir()
        (tmp_path / "Prefs").mkdir()
        self.live = SimpleNamespace(devices={}, variables={}, triggers={}, schedules={},
                                    actionGroups={}, device=MagicMock())
        for module in (adh, dcm, sch):
            monkeypatch.setattr(module, "indigo", self.live, raising=False)
        monkeypatch.setattr(adh, "server_dependencies", lambda namespace, oid: self.uses)
        self.uses, self.pages, self.others = {}, {}, []
        for ident, name in ((LAMP, "Hall Lamp"), (PLUG, "Fan Plug")):
            self.device(ident, name)

    def device(self, ident, name, cls="DimmerDevice", **more):
        dev = type(cls, (), {})()
        vars(dev).update({"id": ident, "name": name, "pluginId": "", "states": {},
                          "enabled": True, "globalProps": {}, **more})
        self.live.devices[ident] = dev
        return dev

    def write(self, triggers=(), schedules=(), groups=()):
        lists = {"TriggerList": triggers, "TDTriggerList": schedules, "ActionGroupList": groups}
        devices = [{"ID": d.id, "Name": d.name} for d in self.live.devices.values()]
        body = _xml("DeviceList", devices) + _xml("VariableList", [{"ID": MODE, "Name": "mode"}])
        body += "".join(_xml(tag, list(rows)) for tag, rows in lists.items())
        self.path.write_text(f'<?xml version="1.0"?><Database type="dict">{body}</Database>', encoding="utf-8")
        for attr, rows in (("triggers", triggers), ("schedules", schedules),
                           ("actionGroups", groups)):
            setattr(self.live, attr, {
                r["ID"]: SimpleNamespace(id=r["ID"], name=r["Name"], enabled=r.get("Enabled"))
                for r in rows})
        self.store = IndiDbStructureStore(lambda: str(self.path), stat_throttle_seconds=0.0)
        self.detail = adh.AutomationDetailHandler(
            data_provider=None, structure_store=self.store,
            log_query_handler=lq.LogQueryHandler(None, logger=LOG), logger=LOG,
            script_dirs_provider=lambda: [str(self.scripts)])
        self.map = dcm.DeviceControlMap(
            detail_handler=self.detail, structure_store=self.store,
            page_reader=lambda pid: (self.pages[pid], None),
            control_pages_provider=lambda: [(pid, f"Page {pid}") for pid in self.pages],
            devices_provider=lambda: self.others, variables_provider=lambda: [],
            prefs_dir_provider=lambda: str(self.tmp / "Prefs"),
            script_dirs_provider=lambda: [str(self.scripts)], logger=LOG)
        return self

    def who(self, ident=LAMP, **more):
        out = self.map.who_controls(ident, **more)
        assert out["success"] is True, out
        return out

    def refs(self, kind="device", ident=LAMP, **more):
        out = self.detail.find_automation_references(kind, ident, **more)
        assert out["success"] is True, out
        return out


@pytest.fixture()
def house(tmp_path, monkeypatch):
    return House(tmp_path, monkeypatch)


# ── A step that goes to every device ─────────────────────────────────────────

def test_a_house_wide_step_is_a_control_of_what_it_reaches(house):
    house.write(schedules=[_auto(NIGHT, "Bedtime", {"Class": 100, "ActionGroupID": GROUP}, **CLOCK,
                                 DateType=0, RepeatInterval=1)],
                groups=[_group(GROUP, "Lights Out", _step(2))])
    out = house.who()
    got = {(c["entity_type"], c["id"]): c for c in out["controls"]}
    assert set(got) == {("action_group", GROUP), ("schedule", NIGHT)}
    assert got["schedule", NIGHT]["how"] == "house-wide step"
    assert got["schedule", NIGHT]["action"] == "all lights off"
    assert got["schedule", NIGHT]["when"] == "at 19:00, every day"
    refs = {r["id"]: r["detail"] for r in house.refs()["references"]}
    assert refs == {GROUP: "house-wide step: all lights off", NIGHT: "house-wide step: all lights off"}


@pytest.mark.parametrize("more, code, reached", [
    ({}, 2, True), ({}, 0, True), ({"cls": "RelayDevice"}, 2, False),
    ({"cls": "RelayDevice"}, 0, True), ({"pluginId": "com.example.lamps"}, 0, False),
    ({"supportsAllLightsOnOff": False}, 2, False), ({"supportsAllLightsOnOff": False}, 0, True),
    ({"cls": "RelayDevice", "supportsAllLightsOnOff": True}, 1, True),
    ({"supportsAllOff": False}, 0, False), ({"supportsAllOff": None}, 0, True),
    # Indigo's own Z-Wave devices belong to a plugin of its own.
    ({"pluginId": ZWAVE, "supportsAllLightsOnOff": True}, 2, True), ({"pluginId": ZWAVE}, 0, True),
    ({"pluginId": "com.perceptiveautomation.indigoplugin.devicecollection"}, 0, False),
    # A class not known here may answer it.
    ({"cls": "NewKindOfDevice"}, 0, True)])
def test_only_what_answers_the_broadcast_is_reached(house, more, code, reached):
    house.device(LAMP, "Hall Lamp", **more)
    house.write(triggers=[_auto(TRIG, "Everything", _step(code), Class=502, VarID=MODE,
                                VarChange=0)])
    assert bool(house.who()["controls"]) is reached
    assert bool(house.refs()["references"]) is reached


def test_a_property_that_raises_leaves_the_class_to_decide():
    class DimmerDevice:
        pluginId = ""

        @property
        def supportsAllOff(self):
            raise RuntimeError("no such attribute")
    assert reaches(DimmerDevice(), "all_off") is True


def test_the_confirm_step_is_not_talked_out_of_holding_a_device():
    class RelayDevice:
        pluginId, supportsAllOff, supportsAllLightsOnOff = "", False, True
    assert reaches(RelayDevice(), "all_off") is False
    assert reaches(RelayDevice(), "all_off", holding=True) is True
    assert reaches(RelayDevice(), "lights_on", holding=True) is True


def test_explain_reads_a_house_wide_step_as_decoded(house, monkeypatch):
    house.write(schedules=[_auto(NIGHT, "Bedtime", _step(2), **CLOCK, DateType=0,
                                 RepeatInterval=1)])
    logs = house.tmp / "Logs"
    logs.mkdir()
    monkeypatch.setattr(lq, "_LOG_ROOT", str(logs))
    day = datetime.datetime.now() - datetime.timedelta(days=1)
    (logs / f"{day:%Y-%m-%d} Events.txt").write_text(
        f"{day:%Y-%m-%d} 19:00:00.100\tSchedule\tBedtime\n"
        f'{day:%Y-%m-%d} 19:00:00.900\tZ-Wave\tsent "Hall Lamp" off\n', encoding="utf-8")
    out = house.map.explain_device_changes(LAMP, days=2)
    group, = out["by_cause"]
    assert group["cause"] == "schedule Bedtime"
    assert "possible_causes" not in group


# ── Kinds of step and trigger that are not decoded ───────────────────────────

@pytest.mark.parametrize("field", ["DeviceID", "DevID"])
def test_a_step_of_a_kind_not_decoded_still_names_its_device(house, field):
    house.write(schedules=[_auto(NIGHT, "Fan Up", {"Class": 7, field: LAMP}, **CLOCK)])
    out = house.who()
    control, = out["controls"]
    assert control["confidence"] == "heuristic" and "speed control action" in control["matched"]
    assert any(n.startswith("1 step in 1 automation is of a kind") for n in out["notes"])
    assert any("1 step in 1 automation" in n for n in house.refs()["notes"])
    step, = house.detail.get_details("schedule", NIGHT)["action_steps"]
    assert step["type"] == "speed control action (class 7)"
    assert step["device"]["id"] == LAMP and "does not decode" in step["note"]


def test_the_two_tables_of_step_classes_agree():
    from mcp_server.adapters.indidb import schema
    from mcp_server.common.control_page import SERVER_ACTION_CLASSES
    named = set(schema.ACTION_CLASSES) | set(schema.UNDECODED_ACTION_CLASSES)
    assert set(SERVER_ACTION_CLASSES) - named == {0, 9999}


def test_what_only_indigo_lists_is_named_and_the_known_ones_are_not_repeated(house):
    house.write(schedules=[_auto(NIGHT, "Bedtime", _step(5, LAMP), **CLOCK)])
    house.pages = {7: [describe_element({"ControlType": 1, "TargetElemID": LAMP,
                                         "ServerActionClass": 1})]}
    house.uses = {"schedules": [{"ID": NIGHT, "Name": "Bedtime"}],
                  "triggers": [{"ID": TRIG, "Name": "Odd One"}],
                  "controlPages": [{"ID": 7, "Name": "Page 7"}, {"ID": 9, "Name": "Hall Page"}]}
    quotes = house.who()["quotes_it"]
    assert [(q["entity_type"], q["name"]) for q in quotes] == [
        ("trigger", "Odd One"), ("control_page", "Hall Page")]
    quotes = house.who(include_control_pages=False)["quotes_it"]
    assert [q["name"] for q in quotes] == ["Odd One"]


# ── The index ────────────────────────────────────────────────────────────────

def test_every_thing_one_automation_does_to_a_device_is_in_the_detail(house):
    house.write(schedules=[_auto(NIGHT, "Blink", _step(4, LAMP), _step(5, LAMP), _step(4, LAMP),
                                 **CLOCK)])
    ref, = house.refs()["references"]
    assert ref["detail"] == "turn on (code 4), turn off (code 5)"


def test_a_long_list_of_things_done_is_cut_short(house):
    house.write(schedules=[_auto(NIGHT, "Busy", *(_step(a, LAMP) for a in (4, 5, 6, 8, 9, 11)),
                                 **CLOCK)])
    ref, = house.refs()["references"]
    assert ref["detail"].count("code") == 4 and ref["detail"].endswith(" and more")


def test_one_record_that_cannot_be_read_does_not_cost_the_rest(house, monkeypatch):
    house.write(triggers=[_auto(TRIG, "Broken", _step(4, LAMP), Class=501, DeviceID=LAMP),
                          _auto(ORPHAN, "Good", _step(4, LAMP), Class=501, DeviceID=PLUG)])
    from mcp_server.adapters.indidb import reverse_index
    real = reverse_index._index_container

    def fails_for_one(index, kind, ident, *rest):
        if ident == TRIG:
            raise TypeError("unhashable")
        return real(index, kind, ident, *rest)
    monkeypatch.setattr(reverse_index, "_index_container", fails_for_one)
    out = house.who()
    assert [c["name"] for c in out["controls"]] == ["Good"]
    assert out["structure_source"]["skipped_records"] == 1
    assert out["notes"][0].startswith("1 automation record was not readable")


@pytest.mark.parametrize("source", ['"Dad\'s Lamp"', "'Dad\\'s Lamp'", '"Dad\\\'s Lamp"'])
def test_a_name_with_a_quote_in_it_is_found_however_it_is_written(tmp_path, source):
    parsed = SimpleNamespace(
        triggers={}, schedules={}, device_names={LAMP: "Dad's Lamp"}, variable_names={},
        action_groups={GROUP: {"Name": "G", "ActionSteps": [
            {"Class": 101, "ScriptSource": f"indigo.device.turnOn({source})"}]}})
    ref, = build_reverse_index(parsed).references_to("device", LAMP)
    assert ref["role"] == "script_reference" and "Dad's Lamp" in ref["detail"]
    hit, = find_script_references(LAMP, "Dad's Lamp", files=[("a.py", f"turnOn({source})")])
    assert hit["matched_by"] == ["name"]


# ── The database file ────────────────────────────────────────────────────────

def test_a_file_put_back_as_it_was_is_no_longer_called_old(house):
    house.write()
    good, stat = house.path.read_bytes(), os.stat(house.path)
    assert "stale" not in house.store.freshness()
    house.path.write_text("<torn", encoding="utf-8")
    assert house.store.freshness()["stale"] is True
    house.path.write_bytes(good)
    os.utime(house.path, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    assert "stale" not in house.store.freshness()


def test_every_reply_says_an_older_copy_was_used(house):
    house.write(schedules=[_auto(NIGHT, "Bedtime", _step(5, LAMP), **CLOCK)])
    house.store.freshness()
    house.path.write_text("<torn", encoding="utf-8")
    who, refs = house.who(), house.refs()
    assert "older copy" in who["summary"]
    for out in (who, refs):
        assert "could not be read" in out["notes"][0] and "copy written" in out["notes"][0]


def test_no_database_is_never_no_references(house):
    house.write()
    house.path.unlink()
    for out in (house.who(), house.refs()):
        assert out["notes"][0].startswith("Indigo's database file could not be read")
    assert "Indigo's automations," not in house.who()["summary"]
    assert "Indigo's automations were not checked" in house.who()["summary"]


@pytest.mark.parametrize("state, said", [
    ({"available": True}, None), ({}, "could not be read"),
    ({"available": True, "skipped_records": 2}, "2 automation records were not readable")])
def test_unread_warning(state, said):
    got = unread_warning(state)
    assert got is None if said is None else said in got


# ── The summary ──────────────────────────────────────────────────────────────

def test_the_summary_counts_automations_once_and_tells_watching_from_control(house):
    house.write(schedules=[_auto(NIGHT, "Bedtime", _step(5, LAMP), {
                    "Class": 101, "ScriptSource": f"indigo.device.turnOff({LAMP})"}, **CLOCK,
                    Enabled=False)],
                triggers=[_auto(TRIG, "Notices", _step(4, PLUG), Class=501, DeviceID=LAMP,
                                DeviceStateChange=110)])
    out = house.who()
    assert len(out["controls"]) == 2
    assert out["summary"] == ("Hall Lamp is referred to by 1 schedule. 1 of the automations is "
                              "disabled. 1 trigger reacts to it.")
    house.write(triggers=[_auto(TRIG, "Notices", _step(4, PLUG), Class=501, DeviceID=LAMP,
                                DeviceStateChange=110)])
    assert house.who()["summary"] == (
        "Nothing in Indigo's automations, control page buttons, scripts or plugin settings "
        "controls Hall Lamp. 1 trigger reacts to it.")
    assert house.who(include_plugins=False, include_control_pages=False)["summary"].startswith(
        "Nothing in Indigo's automations or scripts controls Hall Lamp.")


def test_a_trigger_that_watches_and_checks_is_counted_once(house):
    house.write(triggers=[_auto(TRIG, "Notices", _step(4, PLUG), Class=501, DeviceID=LAMP,
                                DeviceStateChange=110, condition={
                                    "Type": 7, "DevID": LAMP, "DevComp": 0})])
    assert house.who()["summary"].endswith("controls Hall Lamp. 1 trigger reacts to it.")
    house.write(schedules=[_auto(NIGHT, "Evening", _step(4, PLUG), **CLOCK, condition={
        "Type": 7, "DevID": LAMP, "DevComp": 0})])
    assert house.who()["summary"].endswith("1 automation checks it in a condition.")


# ── When a schedule runs ─────────────────────────────────────────────────────

@pytest.mark.parametrize("fields, phrase", [
    ({"DateType": 0, "RepeatInterval": 1}, "at 19:00, every day"),
    ({"DateType": 0, "RepeatInterval": 3}, "at 19:00, every 3 days"),
    ({"DateType": 1, "DayFlag": 1, "RepeatInterval": 1}, "at 19:00, every Sunday"),
    ({"DateType": 1, "DayFlag": 2 + 32 + 64, "RepeatInterval": 1},
     "at 19:00, every Monday, Friday and Saturday"),
    ({"DateType": 1, "DayFlag": 2, "RepeatInterval": 2}, "at 19:00, every 2 weeks on Monday"),
    ({"DateType": 1, "DayFlag": 0, "RepeatInterval": 1},
     "at 19:00, which days of the week: timing not decoded"),
    ({"DateType": 1, "DayFlag": 129, "RepeatInterval": 1},
     "at 19:00, which days of the week: timing not decoded"),
    ({"DateType": 2, "DateStartDay": 3, "DateStartMonth": 12, "DateStartYear": 2026,
      "RepeatInterval": 0}, "at 19:00 on 3 December 2026, once only"),
    ({"DateType": 2, "DateStartDay": 3, "DateStartMonth": 12, "DateStartYear": 2026,
      "RepeatInterval": 1}, "at 19:00, every year from 3 December 2026"),
    ({"DateType": 2, "DateStartDay": 31, "DateStartMonth": 2, "DateStartYear": 2026,
      "RepeatInterval": 0}, "at 19:00, on one date: timing not decoded"),
    ({"DateType": 3, "RepeatInterval": 1},
     "at 19:00, which days: timing not decoded (DateType 3)"),
    ({"DateType": 0, "RepeatInterval": 1, "UseStartCap": True, "TimeStartCap": 28800,
      "UseEndCap": True, "TimeEndCap": 72000}, "at 19:00, every day, between 08:00 and 20:00"),
    ({"DateType": 0, "RepeatInterval": 1, "UseStartCap": False, "TimeStartCap": 28800,
      "UseEndCap": True, "TimeEndCap": 72000}, "at 19:00, every day, not after 20:00"),
    ({"DateType": 0, "RepeatInterval": 1, "RandomizeAmount": 1800},
     "at 19:00, every day, moved at random by up to 30 minutes"),
    ({"DateType": 0, "RepeatInterval": 1, "UseEndLimit": True, "DateEndDay": 1,
      "DateEndMonth": 5, "DateEndYear": 2027}, "at 19:00, every day, until 1 May 2027"),
    ({"TimeType": 9, "DateType": 0, "RepeatInterval": 1},
     "at a time: timing not decoded (unknown (TimeType 9)), every day"),
])
def test_one_phrase_for_when_a_schedule_runs_in_all_three_tools(house, fields, phrase):
    house.write(schedules=[_auto(NIGHT, "Evening", _step(4, LAMP), **{**CLOCK, **fields})])
    assert house.detail.get_details("schedule", NIGHT)["when"] == phrase
    assert house.who()["controls"][0]["when"] == phrase
    lister = sch.ScheduleControlHandler(None, logger=LOG, structure_store=house.store)
    row, = lister.list_schedules()["schedules"]
    assert row["when"] == phrase


def test_list_schedules_says_when_the_timing_cannot_be_read(house):
    house.write(schedules=[_auto(NIGHT, "Evening", _step(4, LAMP), **CLOCK)])
    house.path.unlink()
    for store in (house.store, None):
        out = sch.ScheduleControlHandler(None, logger=LOG, structure_store=store).list_schedules()
        assert out["success"] is True and "when" not in out["schedules"][0]
        assert "could not be read" in out["note"]


def test_a_schedule_made_since_the_file_was_written_is_said_to_be(house):
    house.write()
    house.live.schedules = {NIGHT: SimpleNamespace(id=NIGHT, name="New", enabled=True)}
    out = sch.ScheduleControlHandler(None, logger=LOG, structure_store=house.store)
    assert out.list_schedules()["schedules"][0]["when"] == "not in the database file yet"


# ── What a condition reads, now ──────────────────────────────────────────────

def test_a_simple_condition_gives_what_it_reads_now_and_no_verdict(house):
    house.live.devices[LAMP].states = {"onOffState": True}
    house.live.variables = {MODE: SimpleNamespace(name="mode", value="away")}
    nested = [{"Type": 7, "DevID": LAMP, "DevState": "onOffState", "DevComp": 1},
              {"Type": 3, "VarID": MODE, "VarState": 2, "VarValue": ""},
              {"Type": 7, "DevID": FAN, "DevState": "onOffState", "DevComp": 0}]
    house.write(schedules=[_auto(NIGHT, "Evening", _step(4, LAMP), **CLOCK, condition={
        "Type": 100, "ConditionList": {"Logic": 1, "Conditions": nested}})])
    device, variable, gone = house.detail.get_details(
        "schedule", NIGHT)["condition"]["conditions"]
    assert device["value_now"] is True and "value" not in device
    assert variable["value_now"] == "away" and variable["value"] == ""
    assert "value_now" not in gone and "could not be read" in gone["value_now_note"]
    assert "holds" not in device


def test_a_secret_is_not_shown_as_the_value_now(house):
    house.live.variables = {MODE: SimpleNamespace(name="door_pin", value="4821")}
    house.write(schedules=[_auto(NIGHT, "Evening", _step(4, LAMP), **CLOCK, condition={
        "Type": 3, "VarID": MODE, "VarState": 0})])
    assert "4821" not in str(house.detail.get_details("schedule", NIGHT))


# ── Details that were dropped or cut ─────────────────────────────────────────

def test_a_window_that_ends_at_midnight_does_not_read_as_open():
    got = dr.render_condition({"Type": 5, "StartTimeDate": 3600, "EndTimeDate": 86400,
                               "TimeDateCompareOperator": 4}, lambda k, i: None)
    assert got["start"] == "01:00" and "86400" in got["end"]
    unset = dr.render_condition({"Type": 5, "StartTimeDate": 3600, "EndTimeDate": 4294967295},
                                lambda k, i: None)
    assert unset["end"] is None


def test_colour_levels_are_given():
    step, = dr.render_action_steps([_step(10, LAMP, DeviceActionValueDict={"redLevel": 80})],
                                   lambda k, i: None)
    assert step["levels"] == {"redLevel": 80}


@pytest.mark.parametrize("path", [
    "/library/scripts/lamp.py", "/library/my.shows/lamp.py", "/library/a.py.bak/lamp.py",
    "/library/scripts/caf\u00e9.py", "/library/lamp.scpt"])
@pytest.mark.parametrize("after", [b"\x00\x02", b";\x00"])
def test_a_script_link_gives_the_whole_path(path, after):
    blob = base64.b64encode(b"\x00book\x00\xff" + path.encode() + after).decode()
    assert dr.decode_script_link(blob) == path


def test_a_link_with_letters_straight_after_it_is_still_read():
    blob = base64.b64encode(b"\x00/library/scripts/lamp.pyQ\x00").decode()
    assert dr.decode_script_link(blob) == "/library/scripts/lamp.py"


def test_a_link_that_cannot_be_read_says_so():
    step, = dr.render_action_steps([{"Class": 101, "ScriptUseLink": True, "ScriptLink2": "AAAA"}],
                                   lambda k, i: None)
    assert step["script"]["path"] is None and "could not be read" in step["script"]["note"]


# ── Control pages ────────────────────────────────────────────────────────────

def _tile(*steps, **more):
    return describe_element({"ControlType": 4, "ServerIndex": 0, "CaptionName": "Tile",
                             "ActionGroup": {"ActionSteps": list(steps)}, **more})


def test_a_buttons_steps_say_what_get_automation_says():
    steps = describe_action_steps({"ActionSteps": [
        _step(7, LAMP, DeviceActionValue=600, DelayAction=True, DelayAmount=30),
        {"Class": 3, "HVACAction": 0, "HVACActionValue": "21", "DeviceID": LAMP},
        {"Class": 201, "VariableID": MODE, "VarAction": 0, "VarValue": "away"},
        {"Class": 999, "PluginID": "com.example.push", "TypeLabelPlugin": "Send push"},
        {"Class": 9, "UniversalAction": 30, "DeviceID": LAMP}]})
    bright, heat, var, push, beep = steps
    assert bright["brightness_percent"] == 60.0 and bright["delay_seconds"] == 30
    assert "value" not in bright and bright["device_id"] == LAMP
    assert heat["value"] == "21"
    assert var["value"] == "away" and var["variable_id"] == MODE
    assert push["action"] == "Send push" and push["plugin_id"] == "com.example.push"
    assert "beep" in beep["action"]


def test_a_button_that_puts_it_back_after_a_while_says_so():
    after, never = describe_action_steps({"ActionSteps": [
        _step(1, LAMP, AutoComplement=True, ComplementCountdown=300), _step(1, LAMP)]})
    assert after["reverts_after_seconds"] == 300 and "reverts_after_seconds" not in never


def test_a_buttons_script_and_secrets_are_not_printed():
    text = str(describe_action_steps({"ActionSteps": [
        {"Class": 101, "ScriptSource": f"code = 'open-sesame'\nturnOn({LAMP})"},
        {"Class": 999, "PluginID": "com.example.lock",
         "MetaProps": {"com.example.lock": {"password": "open-sesame"}}}]}))
    assert "open-sesame" not in text and str(LAMP) in text


def test_a_tile_whose_popup_controls_the_device_is_a_control(house):
    house.pages = {1: [describe_element({"ControlType": 1, "TargetElemID": LAMP,
                                         "ClientActionType": 1014, "ServerActionClass": 0}),
                       describe_element({"ControlType": 1, "TargetElemID": LAMP,
                                         "ServerActionClass": 0})]}
    page, = house.write().who()["control_pages"]
    assert page["does"] == "tapping it opens the device's own controls"
    house.device(LAMP, "Hall Sensor", cls="SensorDevice")
    assert house.write().who()["control_pages"] == []


def test_a_button_is_followed_through_scripts_and_groups_that_run_them(house):
    (house.scripts / "Lamp_On.py").write_text(f"indigo.device.turnOn({LAMP})\n")
    source = f"indigo.device.turnOn({LAMP})"
    house.pages = {1: [
        _tile({"Class": 100, "ActionGroupID": GROUP}, CaptionName="Group"),
        _tile({"Class": 101, "ScriptSource": source}, CaptionName="Script"),
        _tile({"Class": 101, "ScriptSource": 'exec(open("/x/Lamp_On.py").read())'},
              CaptionName="File"),
        _tile({"Class": 101, "ScriptUseLink": True, "ScriptLink2": "AAAA"}, CaptionName="Lost"),
        _tile({"Class": 101, "ScriptSource": "pass"}, CaptionName="Other")]}
    house.write(groups=[_group(GROUP, "By Script", {"Class": 101, "ScriptSource": source})])
    out = house.who()
    assert [(p["element"], p["confidence"]) for p in out["control_pages"]] == [
        ("Group", "heuristic"), ("Script", "heuristic"), ("File", "heuristic")]
    assert "may act on it" in out["control_pages"][0]["does"]
    assert any(n.startswith("1 control page button runs a script or a step") for n in out["notes"])


@pytest.mark.parametrize("kind, ident, text", [
    ("device", LAMP, f"Lamp: %%d:{LAMP}:onOffState%%"), ("variable", MODE, f"%%v:{MODE}%%")])
def test_text_on_a_page_that_shows_a_value_is_a_quote(house, kind, ident, text):
    house.pages = {1: [describe_element({"ControlType": 100, "CaptionName": text})], 2: []}
    house.write()
    ref, = house.refs(kind, ident)["references"]
    assert (ref["entity_type"], ref["id"], ref["role"], ref["confidence"]) == (
        "control_page", 1, "text_reference", "heuristic")
    other = {"device": PLUG, "variable": ORPHAN}[kind]
    assert house.refs(kind, other)["references"] == []
    if kind == "device":
        assert [q["id"] for q in house.who()["quotes_it"]] == [1]


# ── find_automation_references ───────────────────────────────────────────────

def test_an_id_that_does_not_exist_is_said_not_to(house):
    house.write(schedules=[_auto(NIGHT, "Bedtime", _step(5, ORPHAN), **CLOCK)])
    out = house.refs(ident=99999999)
    assert out["count"] == 0 and out["target"]["exists"] is False
    assert any("No device with id 99999999 exists" in n for n in out["notes"])
    left = house.refs(ident=ORPHAN)
    assert left["count"] == 1 and left["target"]["exists"] is False
    there = house.refs()
    assert there["target"]["exists"] is True
    assert not any("exists" in n for n in there["notes"])


@pytest.mark.parametrize("where", ["a script", "a plugin's settings"])
def test_a_deleted_device_that_is_still_named_somewhere_is_said_to_be(house, where):
    """The note was chosen before the scripts and settings had been searched,
    and said nothing had been found beside what had."""
    if where == "a script":
        (house.scripts / "Old_Lamp.py").write_text(f"indigo.device.turnOn({ORPHAN})\n")
    else:
        (house.tmp / "Prefs" / "com.example.watch.indiPref").write_text(
            f'<Prefs type="dict"><t type="string">{ORPHAN}</t></Prefs>', encoding="utf-8")
    house.write()
    out = house.refs(ident=ORPHAN)
    (said,) = [n for n in out["notes"] if "exists in Indigo now" in n]
    assert out["count"] == 1 and said.endswith("What is listed still refers to it.")


def test_a_lookup_that_fails_is_not_does_not_exist(house):
    house.write()

    class Broken:
        def __contains__(self, key):
            raise RuntimeError("server gone")
    house.live.devices = Broken()
    out = house.refs()
    assert out["target"]["exists"] is None
    assert any("could not be checked" in n for n in out["notes"])


@pytest.mark.parametrize("kind, value", [
    ("action_group", str(GROUP)), ("variable", f"%%v:{MODE}%%")])
def test_a_use_in_another_devices_settings_is_found_for_every_kind(house, kind, value):
    ident = {"action_group": GROUP, "variable": MODE}[kind]
    virtual = house.device(FAN, "Virtual Fan", globalProps={"com.example.v": {"onGroup": value}})
    house.others = [virtual]
    (house.tmp / "Prefs" / "com.example.watch.indiPref").write_text(
        f'<Prefs type="dict"><target type="string">{ident}</target></Prefs>', encoding="utf-8")
    house.write(groups=[_group(GROUP, "Fan On", _step(4, PLUG))])
    got = {r["name"]: r for r in house.refs(kind, ident)["references"]}
    assert set(got) == {"Virtual Fan", "com.example.watch"}
    assert got["Virtual Fan"]["role"] == "setting_reference"
    assert "onGroup" in got["Virtual Fan"]["detail"]


def test_a_script_reference_names_what_runs_the_file(house):
    (house.scripts / "Lamp_On.py").write_text(f"indigo.device.turnOn({LAMP})\n")
    (house.scripts / "Lonely.py").write_text(f"x = {LAMP}\n")
    house.write(
        groups=[_group(GROUP, "Run It", {"Class": 101, "ScriptSource":
                                         'exec(open("/x/Lamp_On.py").read())'})],
        schedules=[_auto(NIGHT, "Evening", {"Class": 100, "ActionGroupID": GROUP}, **CLOCK)])
    got = {re.split(r"[/]", r["name"])[-1]: r["run_by"] for r in house.refs()["references"]
           if r["entity_type"] == "script"}
    assert [r["name"] for r in got["Lamp_On.py"]] == ["Evening", "Run It"]
    assert "no trigger, schedule or action group was found" in got["Lonely.py"]
