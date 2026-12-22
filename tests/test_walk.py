#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_walk.py
# Description: Reading a whole collection: each object is fetched once, one that
#              cannot be read is left out and counted in the reply, a collection
#              that cannot be read fails, and a reply that is short is not kept.
# Author:      CliveS & Claude Opus 5.6
# Date:        22-12-2026
# Version:     1.0

import json
import logging
import re
import sys
from types import SimpleNamespace

import pytest

from list_house import (LOG, Broken, Collection, Device, DimmerDevice, House, RelayDevice, Thing,
                        names_in)
from mcp_server.common import walk as walk_mod
from mcp_server.common.device_props import MASK
from mcp_server.common.walk import count_of, having, note_counts, note_unreadable, walk
from mcp_server.mcp_handler import MCPHandler
from mcp_server.tools.audit import audit_handler
from mcp_server.tools.audit.audit_handler import AuditHandler
from mcp_server.tools.extended_tools.extended_tools_handler import ExtendedToolsHandler
from mcp_server.tools.home_status import home_status_handler
from mcp_server.tools.home_status.home_status_handler import HomeStatusHandler
from mcp_server.tools.schedule_control.schedule_control_handler import ScheduleControlHandler


def _lamps(count=2):
    return [DimmerDevice(100 + i, f"Lamp {i}", onState=False, brightness=0,
                         supportsOnState=True) for i in range(count)]


@pytest.fixture
def house(monkeypatch, tmp_path):
    return lambda **more: House(monkeypatch, tmp_path, **more)


def test_an_object_that_raises_is_left_out_and_counted(caplog):
    walk_mod._said.clear()
    things = Collection([*_lamps(), Broken(9, "gone")])
    with caplog.at_level(logging.WARNING):
        rows = walk(things, dict, "device", LOG)
        walk(things, dict, "device", LOG)
    assert [r["name"] for r in rows] == ["Lamp 0", "Lamp 1"] and rows.unreadable == 1
    said = [r.getMessage() for r in caplog.records if "could not be read" in r.getMessage()]
    assert len(said) == 1 and said[0].startswith("1 device could not be read and is left out")


def test_a_collection_that_cannot_be_read_raises():
    things = Collection(_lamps())
    things.down = True
    with pytest.raises(RuntimeError, match="did not answer"):
        walk(things)


def test_objects_are_not_fetched_a_second_time_and_ids_are_looked_up():
    things = Collection(_lamps())
    assert len(walk(things)) == 2 and things.fetches == []
    assert walk({5: "five"}) == ["five"]


def test_having_lets_an_object_through_only_when_its_facts_can_be_read():
    rows = walk(Collection([*_lamps(1), Broken(9, "gone")]), having("id", "name"))
    assert [r.id for r in rows] == [100] and rows.unreadable == 1


def test_the_words_for_what_is_missing():
    assert (count_of(1, "device"), count_of(2, "device")) == ("1 device", "2 devices")
    assert "unreadable" not in note_unreadable({}, 0, "device")
    assert "1 device could not be read" in note_unreadable({}, 1, "device")["unreadable_note"]
    short = walk(Collection([Broken(9, "gone")]), dict)
    reply = note_counts({}, devices=short, action_groups=[1, 2])
    assert reply["unreadable"] == {"devices": 1} and "1 of the devices" in reply["unreadable_note"]
    assert note_counts({}, devices=[1]) == {}


@pytest.mark.parametrize("args", [{}, {"device_type": "dimmer"}, {"name_contains": "lamp"},
                                  {"state_filter": {"onState": False}}])
def test_every_way_of_listing_devices_says_what_it_could_not_read(house, args):
    h = house(devices=[*_lamps(), Broken(9, "gone")])
    reply = h.ask("list_devices", **args)
    assert names_in(reply) == ["Lamp 0", "Lamp 1"]
    assert reply["unreadable"] == 1 and "this list is not complete" in reply["unreadable_note"]
    assert "unreadable" not in house(devices=_lamps()).ask("list_devices", **args)


def test_listing_does_not_fetch_each_device_again(house):
    h = house(devices=_lamps(5), variables=[Thing(1, "One", value="1", readOnly=False)])
    h.handlers()
    h.devices.fetches.clear()
    h.variables.fetches.clear()
    assert h.ask("list_devices")["total"] == 5 and h.devices.fetches == []
    assert h.ask("list_variables")["total"] == 1 and h.variables.fetches == []


def test_a_list_that_cannot_be_read_at_all_is_an_error_and_not_an_empty_list(house):
    h = house(devices=_lamps(), variables=[Thing(1, "One", value="1", readOnly=False)])
    h.handlers()
    h.devices.down = h.variables.down = True
    for tool in ("list_devices", "list_variables"):
        reply = h.ask(tool)
        assert reply.get("success") is False and "total" not in reply, tool


def test_one_device_that_cannot_be_read_is_not_called_missing(house):
    h = house(devices=[*_lamps(), Broken(9, "gone")])
    broken = h.ask("get_device_by_id", device_id=9)
    assert broken["success"] is False and "could not be read" in broken["error"]
    assert "not found" not in broken["error"]
    assert h.ask("get_device_by_id", device_id=777)["error"].startswith("No device has id 777.")


def test_one_variable_that_cannot_be_read_is_not_called_missing(house):
    h = house(variables=[Thing(1, "One", value="1", readOnly=False)])
    h.handlers()
    h.variables.down = True
    reply = h.ask("get_variable_by_id", variable_id=1)
    assert reply["success"] is False and "whether it exists is not known" in reply["error"]
    h.variables.down = False
    assert h.ask("get_variable_by_id", variable_id=2)["error"].startswith("No variable has id 2.")


@pytest.mark.parametrize("tool, args", [
    ("get_device_by_id", {"device_id": 100}), ("get_variable_by_id", {"variable_id": 1}),
    ("list_devices", {"ids": [100, 101, 102]}), ("search_entities", {"query": "lamp"})])
def test_a_failed_read_that_is_the_answer_is_one_error_in_the_log(house, caplog, tool, args):
    h = house(devices=_lamps(3), variables=[Thing(1, "One", value="1", readOnly=False)])
    h.handlers()
    h.devices.items.update({oid: Broken(oid, "Lamp") for oid in (100, 101)})
    h.variables.items[1] = Broken(1, "One")
    h.ask(tool, **args)
    said, = [r.getMessage() for r in caplog.records if r.levelno >= logging.ERROR]
    assert re.search(r"could not be read.*: \w+\('", said), said          # ...and says why


def test_a_search_says_what_the_index_is_short_of(house):
    h = house(devices=[*_lamps(), Broken(9, "gone")])
    reply = h.ask("search_entities", query="greenhouse")
    assert reply["unreadable"] == ["devices"] and "no_match" not in reply
    assert "1 device could not be read and was not searched" in reply["unreadable_note"]
    # ...and not when the kind it is short of was not asked for
    assert "unreadable" not in h.ask("search_entities", query="greenhouse",
                                     entity_types=["variables"])


def test_a_hit_that_cannot_be_read_now_is_kept_and_marked(house):
    h = house(devices=_lamps(1))
    ctx = h.handlers()
    h.devices.items[100] = Broken(100, "Lamp 0")
    reply = ctx["search_handler"].search("lamp")
    row = reply["results"]["devices"][0]
    assert row["name"] == "Lamp 0" and row["out_of_date"] is True
    assert reply["unreadable"] == ["devices"] and "out_of_date" in reply["unreadable_note"]


def test_a_state_filter_does_not_judge_a_hit_that_cannot_be_read_now(house):
    h = house(devices=[*_lamps(2)])
    ctx = h.handlers()
    h.devices.items[100] = Broken(100, "Lamp 0")
    for wanted, found in ((True, []), (False, ["Lamp 1"])):
        reply = ctx["search_handler"].search("lamp", state_filter={"onState": wanted})
        assert names_in(reply) == found
        assert "1 of 1 device has 'onState'" in reply["state_filter_note"]
        assert "1 device could not be read, so it was not judged" in reply["unreadable_note"]
        assert reply["unreadable"] == ["devices"]
        assert "no_match" not in reply and "note" not in reply


def test_a_near_miss_that_cannot_be_read_is_not_judged_either(house):
    h = house(devices=_lamps(2))
    ctx = h.handlers()
    h.devices.items[100] = Broken(100, "Lamp 0")
    reply = ctx["search_handler"].search("lamp greenhouse", state_filter={"onState": False})
    assert names_in(reply) == ["Lamp 1"]
    assert reply["results"]["devices"][0]["partial_match"] is True
    assert "1 device could not be read, so it was not judged" in reply["unreadable_note"]


def test_when_no_hit_can_be_read_nothing_is_said_to_have_failed_the_filter(house):
    h = house(devices=_lamps(2))
    ctx = h.handlers()
    for oid in (100, 101):
        h.devices.items[oid] = Broken(oid, "gone")
    reply = ctx["search_handler"].search("lamp", state_filter={"onState": True})
    assert "2 devices could not be read, so they were not judged" in reply["unreadable_note"]
    assert "no_match" not in reply and "note" not in reply


def test_a_real_handler_wires_the_search_and_the_home_view(house, monkeypatch, tmp_path):
    """The search and the health page are told what the index is short of,
    home_status is given the plugin list, and a short list is not cached: by
    the plugin's own handler, not by a test's."""
    from mcp_server.common import output_clip
    h = house(devices=[*_lamps(), Broken(9, "gone")])
    before = output_clip._failure_redactor
    handler = MCPHandler(data_provider=h.provider, logger=LOG,
                         scopes_file=str(tmp_path / "scopes.json"))
    try:
        handler.entity_index_manager._warmup_thread.join(10)
        reply = handler.search_handler.search("greenhouse")
        assert reply["unreadable"] == ["devices"]
        assert handler.home_status_handler._plugins == handler.plugin_control_handler.list_plugins
        assert handler.get_health_data()["entity_index"]["unreadable"] == {"devices": 1}

        # A list that was short is read again the next time, not kept.
        def listed():
            reply = handler._handle_tools_call(1, {"name": "list_devices", "arguments": {}}, {})
            return json.loads(reply["result"]["content"][0]["text"])
        assert listed()["unreadable"] == 1
        h.devices.items[9] = RelayDevice(9, "back again")
        assert "back again" in names_in(listed())
    finally:
        handler.stop()
        output_clip.set_failure_redactor(before)


def test_a_short_reply_is_not_cached():
    handler = MCPHandler.__new__(MCPHandler)
    assert handler._storable('{"success": true, "devices": []}')
    assert not handler._storable('{"success": true, "devices": [], "unreadable": 1}')


# ── The other tools that read a whole collection ────────────────────────────

def _automation(oid, name, enabled=True):
    return Thing(oid, name, enabled=enabled, configured=True, pluginId="", pluginTypeId="")


@pytest.fixture
def wide(house):
    """A house with one unreadable object of each kind."""
    def build(broken=True):
        gone = [Broken(9, "gone")] if broken else []
        return house(
            devices=[*_lamps(), RelayDevice(200, "Fan Plug", errorState="no answer",
                                            batteryLevel=5, folderId=3), *gone],
            variables=[Thing(1, "battery_soc", value="", readOnly=False), *gone],
            triggers=[_automation(20, "Dusk"), _automation(21, "Dawn", False), *gone],
            schedules=[_automation(30, "Nightly"), *gone],
            groups=[_automation(40, "Goodnight")], folders=[(3, "Utility")])
    return build


def _audit(monkeypatch):
    monkeypatch.setattr(audit_handler, "indigo", sys.modules["indigo"], raising=False)
    monkeypatch.setattr(audit_handler, "_scripts_dirs", lambda: [])
    return AuditHandler(None, LOG)


def test_the_audit_leaves_out_and_counts_what_it_cannot_read(wide, monkeypatch):
    h = wide()
    reply = _audit(monkeypatch).audit_home()
    assert reply["success"] is True
    assert reply["unreadable"] == {"devices": 1, "variables": 1, "triggers": 1, "schedules": 1}
    # The totals are what the house has, read or not.
    assert (reply["summary"]["total_devices"], reply["summary"]["total_triggers"]) == (4, 3)
    assert reply["summary"]["disabled_triggers"] == 1
    assert h.devices.fetches == h.triggers.fetches == h.schedules.fetches == []


@pytest.mark.parametrize("check, args, listed", [
    ("find_devices_in_error", {}, ["Fan Plug"]), ("find_low_battery", {}, ["Fan Plug"]),
    ("find_stale_devices", {"days": 0}, ["Lamp 0", "Lamp 1", "Fan Plug"])])
def test_each_check_does_the_same(wide, monkeypatch, check, args, listed):
    wide()
    reply = getattr(_audit(monkeypatch), check)(**args)
    assert names_in(reply) == listed and reply["unreadable"] == 1
    wide(broken=False)
    assert "unreadable" not in getattr(_audit(monkeypatch), check)(**args)


def test_the_variable_and_conflict_audits_do_too(wide, monkeypatch):
    wide()
    audit = _audit(monkeypatch)
    variables = audit.audit_variables()
    assert variables["success"] is True and variables["unreadable"] == 1
    assert variables["total_variables"] == 1
    conflicts = audit.find_conflicts()
    assert conflicts["success"] is True
    assert conflicts["unreadable"] == {"devices": 1, "triggers": 1}


def test_low_battery_and_stale_rows_say_which_room(wide, monkeypatch):
    wide()
    audit = _audit(monkeypatch)
    assert audit.find_low_battery()["devices"][0]["folderName"] == "Utility"
    stale = {d["name"]: d for d in audit.find_stale_devices(0)["devices"]}
    assert stale["Fan Plug"]["folderName"] == "Utility" and "folderName" not in stale["Lamp 0"]


@pytest.mark.parametrize("answer, listed, noted", [([5, 6], False, False), ([5], True, False),
                                                   (None, True, True)])
def test_a_group_that_cannot_be_read_is_said_beside_the_shared_address(
        house, monkeypatch, answer, listed, noted):
    house(devices=[Device(5, "A", address="41"), Device(6, "B", address="41")])

    def groups(_dev_id):
        if answer is None:
            raise RuntimeError("the server did not answer")
        return answer
    monkeypatch.setattr(sys.modules["indigo"], "device", SimpleNamespace(getGroupList=groups),
                        raising=False)
    shared = _audit(monkeypatch).find_conflicts()["device_conflicts"]["shared_addresses"]
    assert bool(shared) is listed
    assert any("could not be read" in s.get("note", "") for s in shared) is noted


def _home(monkeypatch, plugins=None):
    monkeypatch.setattr(home_status_handler, "indigo", sys.modules["indigo"], raising=False)
    return HomeStatusHandler(None, LOG, plugins)


def test_home_status_leaves_out_and_counts_what_it_cannot_read(wide, monkeypatch):
    h = wide()
    reply = _home(monkeypatch).home_status()
    assert reply["success"] is True and reply["lights_on_total"] == 0
    assert reply["unreadable"] == {"devices": 1, "variables": 1, "triggers": 1, "schedules": 1}
    assert reply["automation"] == {"enabled_triggers": 1, "enabled_schedules": 1,
                                   "total_triggers": 3, "total_schedules": 2,
                                   "total_action_groups": 1}
    assert h.devices.fetches == h.triggers.fetches == h.variables.fetches == []
    whole = _home(monkeypatch).home_status_report()
    assert whole["unreadable"] == {"devices": 1, "triggers": 1, "schedules": 1}
    assert not MCPHandler._storable(json.dumps(whole))
    report = whole["report"]
    assert "1 device could not be read" in report
    assert "2 triggers or schedules could not be read" in report


def test_home_status_hides_a_key_variables_login(wide, monkeypatch):
    h = wide()
    h.variables.items.update({2: Thing(2, "octopus_api_key", value="made-up-key-19"),
                              3: Thing(3, "octopus_rate", value="7.5")})
    reply = _home(monkeypatch).home_status()
    assert {v["name"]: v["value"] for v in reply["key_variables"]} == {
        "battery_soc": "", "octopus_api_key": MASK, "octopus_rate": "7.5"}


def test_the_report_counts_only_what_its_sections_read(wide, monkeypatch):
    wide()
    home = _home(monkeypatch)
    assert home.home_status_report(["heating"])["unreadable"] == {"devices": 1}
    wide(broken=False)
    assert "unreadable" not in _home(monkeypatch).home_status_report()


@pytest.mark.parametrize("view", ["heating_status", "security_status"])
def test_the_other_views_say_so_too(wide, monkeypatch, view):
    wide()
    assert getattr(_home(monkeypatch), view)()["unreadable"] == 1


def test_the_energy_view_does_too(wide, monkeypatch):
    wide()
    reply = _home(monkeypatch).energy_status()
    assert reply["success"] is True and reply["unreadable"] == {"devices": 1, "variables": 1}
    assert not MCPHandler._storable(json.dumps(reply))
    wide(broken=False)
    assert "unreadable" not in _home(monkeypatch).energy_status()


@pytest.mark.parametrize("tool, kind", [("list_triggers", "triggers"),
                                        ("list_schedules", "schedules")])
def test_the_automation_lists_do_too(wide, monkeypatch, tool, kind):
    h = wide()
    from mcp_server.tools.schedule_control import schedule_control_handler as mod
    monkeypatch.setattr(mod, "indigo", sys.modules["indigo"], raising=False)
    reply = getattr(ScheduleControlHandler(None, LOG), tool)()
    assert reply["success"] is True and reply["unreadable"] == 1 and reply["count"] >= 1
    assert getattr(h, kind).fetches == []


def test_control_pages_do_too(house, monkeypatch):
    house()
    from mcp_server.tools.extended_tools import extended_tools_handler as mod
    monkeypatch.setattr(sys.modules["indigo"], "controlPages",
                        Collection([Thing(1, "Hall"), Broken(9, "gone")]), raising=False)
    monkeypatch.setattr(mod, "indigo", sys.modules["indigo"], raising=False)
    reply = ExtendedToolsHandler(None, LOG).list_control_pages()
    assert reply["count"] == 1 and reply["unreadable"] == 1
