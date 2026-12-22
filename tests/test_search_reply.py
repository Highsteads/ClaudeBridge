#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_search_reply.py
# Description: What a search reply says: a short row that still carries the main
#              reading, a share of the places for each kind asked for, five near
#              misses and no more, how a row was matched, and, when nothing was
#              found, what was searched and where else to look.
# Author:      CliveS & Claude Opus 5.6
# Date:        22-12-2026
# Version:     1.0

from datetime import datetime

import pytest

from list_house import DimmerDevice, House, RelayDevice, SensorDevice, Thing, names_in


@pytest.fixture
def house(monkeypatch, tmp_path):
    def build(**more):
        return House(monkeypatch, tmp_path, **more)
    return build


def _row(house, device, **args):
    h = house(devices=[device], folders=[(7, "Hall")])
    return h.ask("search_entities", query=device.name, **args)["results"]["devices"][0]


# ── The short row ───────────────────────────────────────────────────────────

def test_a_short_row_is_what_it_is_where_it_is_and_what_it_says(house):
    lamp = DimmerDevice(1, "Hall Lamp", folderId=7, onState=True, brightness=40,
                        displayStateId="onOffState", states={"onOffState": True, "power": 9},
                        pluginProps={"a": 1}, errorState="no answer", batteryLevel=80,
                        description="by the door", model="X1")
    row = _row(house, lamp)
    assert {k: v for k, v in row.items() if k not in ("lastChanged", "relevance_score",
                                                      "state")} == {
        "id": 1, "name": "Hall Lamp", "type": "dimmer", "deviceTypeId": "thing",
        "pluginId": "com.example.lamps", "folder": "Hall", "enabled": True, "onState": True,
        "brightness": 40, "errorState": "no answer", "batteryLevel": 80}
    full = _row(house, lamp, detail="full")
    assert full["states"]["power"] == 9 and full["pluginProps"] == {"a": 1}


@pytest.mark.parametrize("attrs, reading", [
    ({"displayStateId": "temperature", "states": {"temperature": 21.4,
                                                  "temperature.ui": "21.4 C"}},
     {"state": "21.4 C", "stateName": "temperature"}),
    ({"displayStateId": "doorState", "states": {"doorState": "closed"}},
     {"state": "closed", "stateName": "doorState"}),
    ({"displayStateId": "level", "states": {"level": 0}}, {"state": 0, "stateName": "level"}),
    ({"displayStateValUi": "Open", "displayStateId": "x"}, {"state": "Open", "stateName": "x"}),
    ({"onState": False}, {"onState": False}),
])
def test_the_main_reading_is_always_there(house, attrs, reading):
    row = _row(house, SensorDevice(1, "Hall Sensor", **attrs))
    assert {k: row[k] for k in ("state", "stateName", "onState") if k in row} == reading


def test_a_device_that_never_reported_and_one_with_a_flat_battery(house):
    row = _row(house, SensorDevice(1, "Hall Sensor", lastChanged=datetime(2000, 1, 1),
                                   states={"batteryLevel": 0}))
    assert row["lastChanged"] == "never" and row["batteryLevel"] == 0
    assert "errorState" not in row and "folder" not in row


# ── Several kinds ───────────────────────────────────────────────────────────

def _many(house, devices=30, variables=30):
    return house(devices=[RelayDevice(100 + i, f"Porch Plug {i}") for i in range(devices)],
                 variables=[Thing(500 + i, f"porch_{i}", value="1", readOnly=False)
                            for i in range(variables)])


def test_each_kind_asked_for_gets_a_share_and_the_rest_are_counted(house):
    reply = _many(house).ask("search_entities", query="porch",
                             entity_types=["devices", "variables"])
    shown = {kind: len(rows) for kind, rows in reply["results"].items() if rows}
    assert shown["devices"] == shown["variables"] == sum(shown.values()) // 2
    assert reply["not_shown"] == {kind: 30 - n for kind, n in shown.items()}


def test_places_one_kind_does_not_need_go_to_the_other(house):
    reply = _many(house, variables=2).ask("search_entities", query="porch",
                                          entity_types=["devices", "variables"])
    shown = {kind: len(rows) for kind, rows in reply["results"].items() if rows}
    assert shown["variables"] == 2 and shown["devices"] > 5
    assert reply["not_shown"] == {"devices": 30 - shown["devices"]}


def test_nothing_is_said_to_be_missing_when_all_is_shown(house):
    assert "not_shown" not in _many(house, 2, 2).ask("search_entities", query="porch")


# ── Near misses, and nothing ────────────────────────────────────────────────

def test_near_misses_alone_are_five_and_marked(house):
    reply = _many(house).ask("search_entities", query="porch gate")
    assert sum(len(rows) for rows in reply["results"].values()) == 5
    assert reply["no_match"] is True and "share only some of its words" in reply["note"]
    assert all(r["partial_match"] for rows in reply["results"].values() for r in rows)


def test_nothing_found_says_what_was_searched_and_where_else_to_look(house):
    reply = _many(house).ask("search_entities", query="submarine")
    assert reply["no_match"] is True and reply["total_count"] == 0
    for words in ("Names, descriptions, kinds of device and device folders", "list_devices"):
        assert words in reply["note"]
    assert "get_device_by_id" not in reply["note"]
    assert "get_device_by_id" in _many(house).ask("search_entities", query="4711")["note"]


@pytest.mark.parametrize("kinds, listed, by_id", [
    (["trigger"], "list_triggers", "get_automation"),
    (["schedule", "control_page"], "list_schedules, control_pages",
     "get_automation or control_pages"),
    (["variable"], "list_variables", "get_variable_by_id")])
def test_a_search_without_devices_does_not_say_devices_were_searched(house, kinds, listed,
                                                                     by_id):
    h = _many(house)
    note = h.ask("search_entities", query="submarine", entity_types=kinds)["note"]
    assert "Only names and descriptions were searched" in note and "device" not in note
    assert f"To see them all: {listed}." in note
    note = h.ask("search_entities", query="4711", entity_types=kinds)["note"]
    assert note.endswith(f"An id is not searched for: use {by_id}.")


@pytest.mark.parametrize("query, how", [("Hall Lamp", None), ("illuminated", "description"),
                                        ("conservatory", "folder")])
def test_a_row_says_when_something_but_its_name_was_matched(house, query, how):
    h = house(devices=[DimmerDevice(1, "Hall Lamp", description="illuminated porthole",
                                    folderId=7)], folders=[(7, "Conservatory")])
    row = h.ask("search_entities", query=query)["results"]["devices"][0]
    assert row.get("matched_as") == how if how is None else how in row["matched_as"]


def test_a_filter_does_not_make_a_near_miss_an_answer(house):
    h = house(devices=[RelayDevice(1, "Porch Plug", onState=True)])
    reply = h.ask("search_entities", query="porch gate", state_filter={"onState": True})
    assert names_in(reply) == ["Porch Plug"] and reply["no_match"] is True
    assert reply["results"]["devices"][0]["partial_match"] is True
