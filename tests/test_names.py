#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_names.py
# Description: One answer to "which object is this id or name?" (common/names.py)
#              and every tool that asks it. Indigo allows two names that differ
#              only in case, so a name that fits several is refused with their
#              ids and never acted on.
# Author:      CliveS & Claude Opus 5.6
# Date:        22-12-2026
# Version:     1.0

import logging
import sys
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from conftest import dispatch_tool
from mcp_server.adapters.indigo_data_provider import IndigoDataProvider
from mcp_server.common import delete_effects, names
from mcp_server.common.entity_index.entity_index_manager import EntityIndexManager
from mcp_server.common.entity_index.main import EntityIndex
from mcp_server.common.refusals import CallerError
from mcp_server.handlers.list_handlers import ListHandlers
from mcp_server.security import confirm_gate
from mcp_server.tools.action_control.action_control_handler import ActionControlHandler
from mcp_server.tools.automation_detail.automation_detail_handler import AutomationDetailHandler
from mcp_server.tools.plugin_control.plugin_control_handler import PluginControlHandler
from mcp_server.tools.plugin_control.plugin_scanner import find_plugin
from mcp_server.tools.schedule_control.schedule_control_handler import ScheduleControlHandler
from mcp_server.tools.extended_tools.extended_tools_handler import (ExtendedToolsHandler,
                                                                    _coerce_id)
from mcp_server.tools.system_tools.system_tools_handler import SystemToolsHandler
from mcp_server.tools.variable_control.variable_control_handler import VariableControlHandler
from mcp_server.toolsets import automations
from mcp_server.toolsets.devices import resolve_device

_LOG = logging.getLogger("test-names")

PUMP, PUMP_LOW, FAN, YEAR = 48213371, 59102284, 73310452, 81234567


class Coll(dict):
    """As Indigo's collections: `in` and [] by id, iteration over objects."""

    folders = ()

    def __iter__(self):
        return iter(list(self.values()))

    def iter(self):
        return iter(list(self.values()))


def _dev(oid, name, folder=0):
    return SimpleNamespace(id=oid, name=name, folderId=folder, enabled=True)


def _folder(fid, name):
    return SimpleNamespace(id=fid, name=name)


def _coll(*objects, folders=()):
    coll = Coll({o.id: o for o in objects})
    coll.folders = list(folders)
    coll.folder = MagicMock()
    return coll


@pytest.fixture
def house(monkeypatch):
    mod = sys.modules["indigo"]
    monkeypatch.setattr(mod, "devices", _coll(
        _dev(PUMP, "Pump"), _dev(PUMP_LOW, "pump"), _dev(FAN, "Loft Fan "),
        _dev(YEAR, "2025"),
        folders=[_folder(11, "Pantry"), _folder(12, "pantry"), _folder(13, "Loft")]),
        raising=False)
    monkeypatch.setattr(mod, "variables", _coll(
        _dev(501, "Level"), _dev(502, "level"),
        folders=[_folder(21, "Pantry"), _folder(22, "pantry")]), raising=False)
    return mod


# ── the resolver ─────────────────────────────────────────────────────────────

@pytest.mark.parametrize("value, found", [
    (PUMP, PUMP), (str(PUMP), PUMP), (float(PUMP), PUMP), (f" {PUMP} ", PUMP),
    ("Pump", PUMP), ("pump", PUMP_LOW), ("loft fan", FAN), ("  LOFT FAN ", FAN),
    ("2025", YEAR), (2025, YEAR)])
def test_the_id_then_the_exact_name_then_one_without_case(house, value, found):
    assert names.find(house.devices, value, "device").obj.id == found


@pytest.mark.parametrize("value", ["PUMP", " Pump "])
def test_several_that_differ_only_in_case_are_refused_with_their_ids(house, value):
    found = names.find(house.devices, value, "device")
    assert found.obj is None and found.several
    assert str(PUMP) in found.why and str(PUMP_LOW) in found.why


@pytest.mark.parametrize("value", [None, True, "", "  ", 1.5, "+48213371", "48_213_371",
                                   "\u0664\u0668", "Loft", 9])
def test_anything_else_names_nothing(house, value):
    found = names.find(house.devices, value, "device")
    assert found.obj is None and found.why and not found.several


def test_digits_of_another_alphabet_are_not_an_id(house):
    written = str(PUMP).translate({ord(str(n)): 0x0660 + n for n in range(10)})
    assert int(written) == PUMP
    assert names.find(house.devices, written, "device").obj is None


def test_a_read_that_fails_is_not_answered_as_none_found():
    class Broken:
        folders = ()

        def __contains__(self, key):
            return False

        def __iter__(self):
            raise RuntimeError("server gone")

    with pytest.raises(RuntimeError):
        names.find(Broken(), "Pump", "device")


def test_the_confirm_step_and_the_tools_share_it():
    assert confirm_gate.resolve_automation is names.resolve


# ── the tools that use it ────────────────────────────────────────────────────

def test_a_device_action_names_no_device_when_two_share_the_name(house):
    dev, why = PluginControlHandler._resolve_device(MagicMock(), "PUMP")
    assert dev is None and str(PUMP) in why and str(PUMP_LOW) in why
    dev, why = PluginControlHandler._resolve_device(MagicMock(), "pump")
    assert dev.id == PUMP_LOW and why == ""


def _by_name(tmp_path, name):
    return dispatch_tool(tmp_path, "get_device_by_name", {"name": name},
                         data_provider=IndigoDataProvider(_LOG))


@pytest.fixture
def lamps(monkeypatch):
    mod = sys.modules["indigo"]
    monkeypatch.setattr(mod, "devices", _coll(
        _dev(PUMP, "Pump"), _dev(PUMP_LOW, "pump"), _dev(FAN, "Socket 12 Pump Timer"),
        _dev(YEAR, "Theater Plug")), raising=False)
    monkeypatch.setattr("mcp_server.adapters.indigo_data_provider.device_dict",
                        lambda dev: {"id": dev.id, "name": dev.name})
    return mod


def test_get_device_by_name(lamps, tmp_path):
    assert _by_name(tmp_path, "pump")["device"]["id"] == PUMP_LOW
    assert _by_name(tmp_path, "socket 12")["device"]["id"] == FAN
    twins = _by_name(tmp_path, "PUMP")
    assert twins["success"] is False
    assert {c["id"] for c in twins["candidates"]} == {PUMP, PUMP_LOW}


@pytest.mark.parametrize("name, near", [("heater", YEAR), ("socket 1", FAN)])
def test_get_device_by_name_does_not_take_part_of_a_word(lamps, tmp_path, name, near):
    reply = _by_name(tmp_path, name)
    assert reply["success"] is False and "device" not in reply
    assert [c["id"] for c in reply["candidates"]] == [near]


def test_get_device_by_name_does_not_pick_one_of_several(lamps, tmp_path, monkeypatch):
    monkeypatch.setattr(lamps, "devices", _coll(
        _dev(PUMP, "Socket 12 Pump"), _dev(FAN, "Socket 12 Fan")), raising=False)
    reply = _by_name(tmp_path, "socket 12")
    assert reply["success"] is False and "device" not in reply
    assert {c["id"] for c in reply["candidates"]} == {PUMP, FAN}


def test_get_device_by_name_refuses_a_text_too_long_for_a_name(lamps, tmp_path):
    reply = _by_name(tmp_path, "pump " * 41)
    assert reply["success"] is False and "200" in reply["error"]


def test_two_devices_of_one_exact_name_are_both_refused(monkeypatch):
    # The loose match would take in a third that is only spelt like them.
    three = [_dev(1, "Pump"), _dev(2, "Pump"), _dev(3, "PUMP")]
    assert [d.id for d in names.called(three, "Pump")] == [1, 2]
    found = names.find(_coll(*three), "Pump", "device")
    assert found.several and "2 devices" in found.why and "3)" not in found.why


def test_the_folder_names_reach_the_search(house, monkeypatch):
    """From Indigo's folders, through the provider and the index's own manager,
    to a device only its folder places."""
    provider = IndigoDataProvider(_LOG)
    monkeypatch.setattr(provider, "get_all_devices_unfiltered",
                        lambda: [{"id": FAN, "name": "Pendant", "folderId": 13}])
    monkeypatch.setattr(provider, "get_all_variables_unfiltered", lambda: [])
    monkeypatch.setattr(provider, "get_all_actions", lambda: [])
    manager = EntityIndexManager(provider, _LOG, update_interval=0)
    manager.entity_index = EntityIndex(_LOG)
    manager.update_now()
    found, _ = manager.entity_index.search("loft pendant")
    assert [(f["id"], f["_match_kind"]) for f in found] == [(FAN, "folder")]


def test_get_device_by_name_says_when_it_could_not_look(monkeypatch, tmp_path):
    broken = MagicMock()
    broken.__contains__.side_effect = RuntimeError("server gone")
    broken.__iter__.side_effect = RuntimeError("server gone")
    monkeypatch.setattr(sys.modules["indigo"], "devices", broken, raising=False)
    reply = _by_name(tmp_path, "Pump")
    assert reply["success"] is False and "could not be read" in reply["error"]


def _system():
    return SystemToolsHandler(data_provider=MagicMock(), logger=_LOG)


@pytest.mark.parametrize("kind, coll, ids", [
    ("device", "devices", ("11", "12")), ("variable", "variables", ("21", "22"))])
def test_folders_that_differ_only_in_case(house, kind, coll, ids):
    h = _system()
    delete = getattr(h, f"delete_{kind}_folder")
    create = getattr(h, f"create_{kind}_folder")
    folder_api = getattr(house, coll).folder

    refused = delete("PANTRY")
    assert refused["success"] is False and all(i in refused["error"] for i in ids)
    folder_api.delete.assert_not_called()
    assert delete("pantry")["success"] is True
    assert folder_api.delete.call_args.args[0].id == int(ids[1])
    assert ids[1] in delete("pantry")["message"]

    refused = create("PANTRY")
    assert refused["success"] is False and all(i in refused["error"] for i in ids)
    there = create("pantry")
    assert there["created"] is False and there["folder_id"] == int(ids[1])
    folder_api.create.assert_not_called()


def test_the_delete_warning_is_about_the_folder_that_would_go(house, monkeypatch):
    house.devices[PUMP].folderId = 11
    house.devices[FAN].folderId = 12

    def watcher(oid, name, **watches):
        return SimpleNamespace(id=oid, name=name, **watches)

    monkeypatch.setattr(house, "triggers", _coll(
        watcher(901, "Pump Watch", deviceId=PUMP), watcher(902, "Low Watch", deviceId=PUMP_LOW),
        watcher(903, "Fan Watch", deviceId=FAN), watcher(904, "Level Watch", variableId=502)),
        raising=False)
    monkeypatch.setattr(house, "device", MagicMock(), raising=False)
    house.device.getGroupList.side_effect = lambda oid: [oid]
    note = delete_effects.refusal_note("delete_folder", {
        "kind": "device", "folder": "pantry", "delete_children": True})
    assert "Fan Watch" in note and "Pump Watch" not in note
    several = delete_effects.refusal_note("delete_folder", {
        "kind": "device", "folder": "PANTRY", "delete_children": True})
    assert "11" in several and "12" in several and "Watch" not in several
    assert "Low Watch" in delete_effects.refusal_note("delete_device", {"device_id": "pump"})
    assert "Level Watch" in delete_effects.refusal_note("variable_delete",
                                                        {"variable_id": "level"})


def test_a_device_is_renamed_or_disabled_by_its_exact_name_too(house, monkeypatch, caplog):
    done = []
    monkeypatch.setattr(house, "device", SimpleNamespace(
        enable=lambda did, value: done.append((did, value)) or
        setattr(house.devices[did], "enabled", value)), raising=False)
    house.devices[PUMP_LOW].replaceOnServer = lambda: done.append("renamed")
    ext = ExtendedToolsHandler(MagicMock(), _LOG)
    for refused in (ext.enable_device("PUMP", False), ext.rename_device("PUMP", "x")):
        assert refused["success"] is False and str(PUMP) in refused["error"]
    assert done == [] and not [r for r in caplog.records if r.levelno >= logging.ERROR]
    assert ext.enable_device("Pump", False)["success"] is True and done == [(PUMP, False)]
    reply = ext.rename_device("pump", "Sump")
    assert reply["device_id"] == PUMP_LOW and reply["success"] is True and done[1:] == ["renamed"]


def test_the_folder_filter_of_list_devices():
    provider = MagicMock()
    provider.get_device_folders.return_value = [
        {"id": 11, "name": "Pantry"}, {"id": 12, "name": "pantry"}, {"id": 13, "name": "Loft"}]
    h = ListHandlers(data_provider=provider, logger=_LOG)
    assert h.resolve_device_folder("pantry") == (12, None)
    assert h.resolve_device_folder(" loft ") == (13, None)
    assert h.resolve_device_folder(0) == (0, None)
    fid, why = h.resolve_device_folder("PANTRY")
    assert fid is None and "11" in why and "12" in why
    assert "Loft" in h.resolve_device_folder("Attic")[1]


def test_a_trigger_given_in_another_case_is_not_guessed(house, monkeypatch):
    monkeypatch.setattr(house, "triggers", _coll(_dev(31, "Bell"), _dev(32, "bell")),
                        raising=False)
    monkeypatch.setattr(house, "trigger", MagicMock(), raising=False)
    h = ScheduleControlHandler(data_provider=MagicMock(), logger=_LOG)
    refused = h.fire_trigger("BELL")
    assert refused["success"] is False and "31" in refused["error"] and "32" in refused["error"]
    house.trigger.execute.assert_not_called()
    assert h.fire_trigger("bell")["trigger_id"] == 32


def test_a_plugin_name_in_another_case_is_not_guessed():
    plugins = [{"id": "com.example.a", "name": "Relay"}, {"id": "com.example.b", "name": "relay"}]
    assert find_plugin(plugins, "relay")[0]["id"] == "com.example.b"
    entry, why = find_plugin(plugins, "RELAY")
    assert entry is None and "com.example.a" in why and "com.example.b" in why


def test_an_automation_in_the_database_by_name():
    h = object.__new__(AutomationDetailHandler)
    h.structure_store = MagicMock()
    h.structure_store.get_all_structures.return_value = {
        31: {"Name": "Bell"}, 32: {"Name": "bell"}, 33: {"Name": "2025"}}
    h.structure_store.lookup_name.return_value = None
    assert h._resolve_structure("trigger", "bell")[0] == 32
    assert h._resolve_structure("trigger", "2025")[0] == 33
    assert "31" in h._resolve_structure("trigger", "BELL")[2]
    for asked in (31, "31", " 31 ", 31.0):
        assert h._resolve_structure("trigger", asked)[0] == 31
    for asked in ("+31", "3_1", "\u0663\u0661", 31.5, True):
        found, _, why = h._resolve_structure("trigger", asked)
        assert found is None and "not found" in why, asked
    assert "database file" in h._resolve_structure("trigger", 99)[2]


# A superscript 2 passes str.isdigit() and then makes int() raise; Arabic digits
# pass both and quietly become an id nobody typed.
@pytest.mark.parametrize("written", ["\u00b2", "\u0663\u0661", "--31"])
def test_only_plain_digits_are_an_id(written):
    assert names.whole_id(written) is None and names.whole_id(written, signed=True) is None


def test_what_counts_as_an_id():
    assert [names.whole_id(v) for v in (31, 31.0, "31", " 31 ")] == [31] * 4
    assert [names.whole_id(v) for v in (True, None, 31.5, "", "+31", "3_1", "-31", "x")] == [None] * 8
    assert names.whole_id("-31", signed=True) == -31
    assert names.whole_id("9" * 5000) is None and names.whole_id("-" + "9" * 5000, signed=True) is None


ODD = "\u00b2"


def test_a_device_tool_takes_odd_digits_for_a_name():
    looked_for = []

    def search(query, **_):
        looked_for.append(query)
        return {"results": {"devices": []}}

    ctx = SimpleNamespace(search_handler=SimpleNamespace(search=search))
    found, _, refusal = resolve_device(ctx, ODD)
    assert found is None and looked_for == [ODD]
    assert "No device found" in refusal["error"]


def test_every_tool_that_takes_an_id_refuses_odd_digits_plainly(house, tmp_path, monkeypatch):
    for kind in ("actionGroups", "schedules"):
        monkeypatch.setattr(house, kind, _coll(), raising=False)
    monkeypatch.setattr(house, "schedule", MagicMock(), raising=False)
    provider = MagicMock()
    provider.get_all_variables.return_value = []
    sent = {"data_provider": provider, "plugin_dev_tools_handler": MagicMock(),
            "extended_tools_handler": ExtendedToolsHandler(provider, _LOG),
            "variable_control_handler": VariableControlHandler(provider, _LOG),
            "action_control_handler": ActionControlHandler(provider, _LOG)}
    for tool, args in (("variable_history", {"variable": ODD}),
                       ("get_variable_by_id", {"variable_id": ODD}),
                       ("get_device_by_id", {"device_id": ODD}),
                       ("action_execute_group", {"action_group_id": ODD}),
                       ("execute_schedule_now", {"schedule_id": ODD}),
                       ("variable_update", {"variable_id": ODD, "value": "1"})):
        reply = dispatch_tool(tmp_path, tool, args, **sent)
        said = str(reply.get("error") or reply.get("message"))
        assert reply.get("success") is not True, tool
        assert "invalid literal" not in said and said != "None", (tool, said)
    # The confirm step answers those two first; the tools must say the same.
    ctx = SimpleNamespace(**sent)
    for run in (automations.action_execute_group, automations.execute_schedule_now):
        assert "is called" in run(ctx, ODD)["error"]
    assert "is not a variable folder" in \
        sent["variable_control_handler"].create("Level", "", ODD)["error"]
    with pytest.raises(ValueError, match="must be a numeric id"):
        _coerce_id(ODD)
    provider.update_variable.assert_not_called()
    provider.execute_action_group.assert_not_called()
    house.schedule.execute.assert_not_called()


@pytest.mark.parametrize("bent", ["Q" * 3000, "x\n2026-12-22 10:00 forged", True, None, 12.5, [7]])
def test_what_is_no_id_is_refused_in_one_short_line(bent):
    with pytest.raises(CallerError) as refused:
        names.must_be_id(bent, "schedule_id")
    said = str(refused.value)
    assert said.startswith("schedule_id must be a numeric id, got ")
    assert len(said) < 250 and "\n" not in said
    assert names.must_be_id(" 42 ") == names.must_be_id(42.0) == 42
