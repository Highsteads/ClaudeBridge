#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_list_devices_choices.py
# Description: Choosing devices and what each row carries in list_devices and
#              get_device_by_id: by id, part of a name, a plugin's name, and
#              fields that name settings, a folder or part of a state's name. A
#              setting that a full read hides is hidden here too.
# Author:      CliveS & Claude Opus 5.6
# Date:        22-12-2026
# Version:     1.0

import json
import sys
from datetime import datetime
from types import SimpleNamespace

import pytest

from list_house import DimmerDevice, House, RelayDevice, SensorDevice, names_in
from mcp_server import registry
from mcp_server.common.device_rows import last_changed

SECRET = "hunter2-hunter2-hunter2"
LAMPS, PLUGS, GUARD = "com.example.lamps", "com.example.plugs", "com.other.guard"


def _devices():
    return [
        DimmerDevice(1, "Hall Lamp", onState=True, brightness=40, folderId=7,
                     states={"brightnessLevel": 40, "updateCount": 3, "updateCount.ui": "3 x",
                             "lastUpdate": "10:00"}),
        RelayDevice(2, "Porch Lamp Plug", pluginId=PLUGS, folderId=99, onState=False,
                    lastChanged=datetime(2000, 1, 1),
                    pluginProps={"pollSecs": 30, "password": SECRET, "nested": {"token": SECRET}},
                    globalProps={PLUGS: {"pollSecs": 30, "password": SECRET,
                                         "nested": {"token": SECRET}},
                                 GUARD: {"watch": True, "apiKey": SECRET}}),
        SensorDevice(3, "Loft Door", pluginId=PLUGS, onState=False, errorState="no answer",
                     states={"accessToken": SECRET, "contact": False}),
    ]


@pytest.fixture
def house(monkeypatch, tmp_path):
    return House(monkeypatch, tmp_path, devices=_devices(), folders=[(7, "Hall"), (8, "Loft")],
                 plugins=[(LAMPS, "Lamps"), (PLUGS, "Smart Plugs"),
                          ("com.example.sockets", "Smart Sockets")])


def _row(house, device_id, *fields):
    reply = house.ask("list_devices", ids=[device_id], fields=list(fields))
    assert reply["success"] is True, reply
    return reply["devices"][0], reply


# ── ids and name_contains ───────────────────────────────────────────────────

def test_ids_gives_those_devices_and_names_the_ones_that_do_not_exist(house):
    reply = house.ask("list_devices", ids=[2, "1", 555, 1])
    assert names_in(reply) == ["Hall Lamp", "Porch Lamp Plug"] and reply["not_found"] == [555]
    assert reply["total"] == 2


def test_ids_reads_only_the_devices_asked_for(house):
    house.handlers()
    house.devices.fetches.clear()
    house.ask("list_devices", ids=[2])
    assert house.devices.fetches == [2]


def test_an_id_that_could_not_be_read_is_not_called_missing(house):
    house.handlers()
    house.devices.down = True
    reply = house.ask("list_devices", ids=[1])
    assert reply["not_found"] == [] and reply["could_not_read"] == [1]
    assert reply["unreadable"] == 1


@pytest.mark.parametrize("ids", [[], ["porch"], [True], [1.5], {"a": 1}])
def test_ids_that_are_not_ids_are_refused(house, ids):
    reply = house.ask("list_devices", ids=ids)
    assert reply.get("success") is not True and "devices" not in reply


def test_too_many_ids_are_refused(house):
    assert "at most 1000" in house.ask("list_devices", ids=list(range(1, 1002)))["error"]


@pytest.mark.parametrize("part, found", [("LAMP", ["Hall Lamp", "Porch Lamp Plug"]),
                                         ("ch la", ["Porch Lamp Plug"]), ("h.*p", []),
                                         ("greenhouse", [])])
def test_name_contains_is_plain_text_without_case(house, part, found):
    assert names_in(house.ask("list_devices", name_contains=part)) == found


def test_an_empty_name_contains_is_refused(house):
    assert "name_contains is empty" in house.ask("list_devices", name_contains="  ")["error"]


def test_the_choices_narrow_each_other(house):
    reply = house.ask("list_devices", ids=[1, 2, 3], name_contains="lamp",
                      state_filter={"onState": False})
    assert names_in(reply) == ["Porch Lamp Plug"]


# ── plugin_id by name ───────────────────────────────────────────────────────

@pytest.mark.parametrize("wanted", [PLUGS, "Smart Plugs", "plugs"])
def test_a_plugin_is_found_by_its_id_its_name_or_part_of_it(house, wanted):
    reply = house.ask("list_devices", plugin_id=wanted)
    assert names_in(reply) == ["Loft Door", "Porch Lamp Plug"] and reply["plugin_id"] == PLUGS


def test_part_of_two_plugins_names_is_refused_with_both_ids(house):
    error = house.ask("list_devices", plugin_id="smart")["error"]
    assert PLUGS in error and "com.example.sockets" in error


def test_a_plugin_nobody_has_is_refused_and_not_an_empty_list(house):
    reply = house.ask("list_devices", plugin_id="com.example.nothing")
    assert reply["success"] is False and "devices" not in reply


def test_a_plugin_that_is_gone_is_still_found_by_the_devices_it_left(house):
    house.plugins = [p for p in house.plugins if p["id"] != PLUGS]
    assert len(names_in(house.ask("list_devices", plugin_id="example.plugs"))) == 2


def test_plugins_that_cannot_be_listed_are_said_to_be_so(house):
    house.plugins = None
    error = house.ask("list_devices", plugin_id="Smart Plugs")["error"]
    assert "could not be read" in error and "bundle id" in error
    assert len(names_in(house.ask("list_devices", plugin_id=PLUGS))) == 2


# ── fields ──────────────────────────────────────────────────────────────────

def test_a_setting_of_the_owning_plugin_and_of_another(house):
    row, _ = _row(house, 2, "props.pollSecs", f"props[{GUARD}].watch")
    assert row == {"id": 2, "name": "Porch Lamp Plug", "props.pollSecs": 30,
                   f"props[{GUARD}].watch": True}


def test_a_setting_is_not_taken_from_another_plugin(house):
    row, reply = _row(house, 2, "props[com.nobody.here].pollSecs", "props.watch")
    assert row == {"id": 2, "name": "Porch Lamp Plug"}
    assert reply["fields_not_found"] == ["props[com.nobody.here].pollSecs", "props.watch"]


@pytest.mark.parametrize("field", ["props.password", "props.nested", f"props[{GUARD}].apiKey",
                                   f"props[{PLUGS}].password", "pluginProps", "globalProps",
                                   "ownerProps", "accessToken", "access*", "*Token", "states"])
def test_a_picked_value_is_masked_as_in_a_full_read(house, field):
    for device_id in (2, 3):
        listed = house.ask("list_devices", ids=[device_id], fields=[field])
        one = house.ask("get_device_by_id", device_id=device_id, fields=[field])
        full = house.ask("get_device_by_id", device_id=device_id, detail="full")
        for reply in (listed, one, full):
            assert SECRET not in json.dumps(reply), field
        assert listed["devices"][0].get(field) == one.get(field)


def test_folder_gives_its_name(house):
    assert _row(house, 1, "folder")[0]["folder"] == "Hall"
    assert _row(house, 3, "folder")[0]["folder"] == "(top level)"
    assert "99" in _row(house, 2, "folder")[0]["folder"]


def test_folders_that_cannot_be_read_are_said_to_be_so(house):
    del house.devices.folders
    row, reply = _row(house, 1, "folder")
    assert "folder" not in row and "could not be read" in reply["note"]


@pytest.mark.parametrize("field, states", [
    ("update*", {"updateCount": 3}), ("*update", {"lastUpdate": "10:00"}),
    ("*UPDATE*", {"updateCount": 3, "lastUpdate": "10:00"}),
    ("*count.ui", {"updateCount.ui": "3 x"}), ("*zzz", {})])
def test_part_of_a_state_name(house, field, states):
    row, reply = _row(house, 1, field)
    assert {k: v for k, v in row.items() if k not in ("id", "name")} == states
    assert reply.get("fields_not_found", []) == ([] if states else [field])


@pytest.mark.parametrize("field", ["*", "**", "a*b", "props.", "props[x]", "props[x].", "props[",
                                   "", 5])
def test_a_field_that_cannot_be_used_is_refused_in_words(house, field):
    for tool, more in (("list_devices", {}), ("get_device_by_id", {"device_id": 1})):
        reply = house.ask(tool, fields=[field], **more)
        assert reply["success"] is False and "fields" in reply["error"], tool


def test_a_field_nobody_has_is_named_but_not_when_nothing_matched(house):
    reply = house.ask("list_devices", fields=["nothingLikeIt", "address"])
    assert reply["fields_not_found"] == ["nothingLikeIt"]
    none = house.ask("list_devices", fields=["nothingLikeIt"], name_contains="greenhouse")
    assert "fields_not_found" not in none and none["note"] == "No device matched."


@pytest.mark.parametrize("tool, more", [("list_devices", {}),
                                        ("get_device_by_id", {"device_id": 1})])
def test_a_hundred_fields_are_the_most(house, tool, more):
    names = [f"state{i}" for i in range(101)]
    assert house.ask(tool, fields=["name", *names[:99]], **more).get("success") is not False
    reply = house.ask(tool, fields=names, **more)
    assert reply["success"] is False
    assert "at most 100, got 101" in reply["error"]


def test_an_id_that_is_nothings_is_told_so_with_fields_too(house):
    for more in ({}, {"fields": ["address"]}):
        reply = house.ask("get_device_by_id", device_id=555, **more)
        assert reply["error"].startswith("No device has id 555. ") and "id" not in reply


def test_get_device_by_id_takes_the_same_fields(house):
    row = house.ask("get_device_by_id", device_id=1, fields=["folder", "update*", "nope"])
    assert row["folder"] == "Hall" and row["updateCount"] == 3 and "states" not in row
    assert row["fields_not_found"] == ["nope"] and "This device does not have" in row["fields_note"]
    both = house.ask("get_device_by_id", device_id=1, fields=["folder"], detail="full")
    assert both["success"] is False and "not both" in both["error"]


def test_everything_in_a_full_read_can_be_picked_by_name(house, monkeypatch):
    monkeypatch.setattr(sys.modules["indigo"], "device",
                        SimpleNamespace(getGroupList=lambda oid: [2, 3]), raising=False)
    full = house.ask("get_device_by_id", device_id=2, detail="full")
    picked = house.ask("get_device_by_id", device_id=2, fields=list(full))
    assert "group" in full and "fields_not_found" not in picked
    assert {**full, "lastChanged": "never"} == picked           # a time is put in words


# ── what a row says ─────────────────────────────────────────────────────────

@pytest.mark.parametrize("args", [{}, {"device_type": "relay"}, {"plugin_id": PLUGS},
                                  {"state_filter": {"onState": False}},
                                  {"ids": [2], "fields": ["lastChanged"]}])
def test_a_device_that_never_reported_says_never(house, args):
    rows = {r["id"]: r for r in house.ask("list_devices", **args)["devices"]}
    assert rows[2]["lastChanged"] == "never"
    if 3 in rows:
        assert rows[3]["lastChanged"] != "never"
        assert args.get("fields") or rows[3]["errorState"] == "no answer"


def test_light_says_that_it_means_dimmers(house):
    for args in ({}, {"state_filter": {"onState": True}}, {"name_contains": "lamp"}):
        reply = house.ask("list_devices", device_type="light", **args)
        assert names_in(reply) == ["Hall Lamp"]
        assert "'light' lists dimmers only" in reply["type_note"]
        assert "type_note" not in house.ask("list_devices", device_type="dimmer", **args)
    found = house.ask("search_entities", query="lamp", device_types=["light"])
    assert names_in(found) == ["Hall Lamp"] and "dimmers only" in found["type_note"]


def test_an_unknown_folder_is_refused_with_the_folders_and_their_ids(house):
    error = house.ask("list_devices", folder="Garden")["error"]
    assert "Hall (7)" in error and "Loft (8)" in error
    assert names_in(house.ask("list_devices", folder="hall")) == ["Hall Lamp"]


def test_the_tool_costs_no_more_to_describe_than_it_did():
    spec = registry.spec_for("list_devices")
    size = len(spec.description) + len(json.dumps(spec.input_schema()
                                                  if callable(getattr(spec, "input_schema", None))
                                                  else spec.properties))
    assert size <= 2881, size


@pytest.mark.parametrize("ts, never", [
    ("2000-01-01T00:00:00", True), ("2001-12-31 23:59:59", True), ("2002-01-01", False),
    ("2026-12-22T08:00:00", False), (946684800, True), (1766390400.0, False),
    (datetime(2000, 1, 1), True), (datetime(2026, 12, 22), False), (None, False)])
def test_never_is_read_from_a_time_in_any_form(ts, never):
    assert (last_changed(ts) == "never") is never
    assert never or last_changed(ts) == ts
