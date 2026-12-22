#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_state_filter_says.py
# Description: A state_filter that could not be judged is never "none": the reply
#              says how many devices have the state, what it might be called, and
#              which values could not be compared. gt and lt compare times too. A
#              stored webhook keeps working and says once what it cannot judge.
# Author:      CliveS & Claude Opus 5.6
# Date:        22-12-2026
# Version:     1.0

import logging
from datetime import datetime, timedelta, timezone

import pytest

from list_house import NOW, DimmerDevice, House, SensorDevice, names_in
from mcp_server.common import state_filter as state_filter_mod
from mcp_server.common.state_filter import StateFilter, filter_problem, filter_report
from mcp_server.webhooks.subscription_model import Subscription
from mcp_server.webhooks.subscription_manager import SubscriptionManager


def _devices():
    return [
        DimmerDevice(1, "Hall Lamp", onState=True, brightness=40, lastChanged=NOW,
                     states={"brightnessLevel": 40, "lastSeen": (NOW - timedelta(minutes=5))
                             .isoformat(), "note": None}),
        DimmerDevice(2, "Loft Lamp", onState=False, brightness=0,
                     lastChanged=NOW - timedelta(days=5),
                     states={"brightnessLevel": 0, "lastSeen": "never seen"}),
        SensorDevice(3, "Loft Door", onState=False, lastChanged=NOW - timedelta(hours=3),
                     states={"contact": False}),
    ]


@pytest.fixture
def house(monkeypatch, tmp_path):
    return House(monkeypatch, tmp_path, devices=_devices())


def _filter(house, **conditions):
    return house.ask("list_devices", state_filter=conditions)


# ── What was judged ─────────────────────────────────────────────────────────

def test_the_reply_says_how_many_devices_have_the_state(house):
    note = _filter(house, brightnessLevel={"gt": 10})["state_filter_note"]
    assert "2 of 3 devices have 'brightnessLevel'; the others were not judged" in note


@pytest.mark.parametrize("asked, meant", [("brightnesslevel", "brightnessLevel"),
                                          ("brightness_level", "brightnessLevel"),
                                          ("seen", "lastSeen"), ("contactState", "contact")])
def test_a_state_nobody_has_is_named_with_ones_like_it(house, asked, meant):
    reply = _filter(house, **{asked: 1})
    assert reply["total"] == 0 and reply["state_not_found"] == [asked]
    assert "0 of 3 devices have" in reply["state_filter_note"]
    assert "nothing was judged" in reply["state_filter_note"]
    assert meant in reply["state_filter_note"]


def test_a_name_with_nothing_in_it_is_not_counted_as_had(house):
    devices = [DimmerDevice(1, "Remote", batteryLevel=12, states={"mode": "home"}),
               *(DimmerDevice(i, f"Plug {i}", states={"mode": None}) for i in range(2, 12))]
    house.devices.items = {d.id: d for d in devices}
    reply = _filter(house, batteryLevel={"lt": 20})
    assert names_in(reply) == ["Remote"]
    assert "1 of 11 devices have 'batteryLevel'; the others were not judged" in \
        reply["state_filter_note"]
    assert "1 of 11 devices have 'mode'" in _filter(house, mode="home")["state_filter_note"]


def test_a_name_that_is_empty_everywhere_is_there_and_not_judged():
    devices = [{"id": i, "batteryLevel": None, "states": {"battery": 50}} for i in (1, 2)]
    reply = filter_report(devices, {"batteryLevel": {"lt": 20}})
    note = reply["state_filter_note"]
    assert "0 of 2 devices have 'batteryLevel'" in note and "nothing was judged" in note
    assert "it is there with no value on 2" in note and "names like it there: battery)" in note
    assert "state_not_found" not in reply
    # ...and the name asked for is not offered as one like it
    reply = filter_report([{"id": 1, "states": {"note": None}}], {"note": "x"})
    assert "names like it" not in reply["state_filter_note"]


@pytest.mark.parametrize("condition", [None, {"eq": None}, {"ne": None}])
def test_a_test_for_nothing_judges_the_empty_ones(condition):
    devices = [{"id": 1, "states": {"note": None}}, {"id": 2, "states": {"note": "x"}},
               {"id": 3, "states": {}}]
    assert "2 of 3 devices have 'note'" in filter_report(devices, {"note": condition})[
        "state_filter_note"]


def test_a_name_spelt_wrongly_brings_the_right_one():
    note = filter_report([{"id": 1, "states": {"humidity": 50, "onOffState": True}}],
                         {"humidty": 50})["state_filter_note"]
    assert "(names like it there: humidity)" in note


def test_at_most_five_likely_names_are_given():
    devices = [{"id": 1, "states": {f"meterReading{i}": i for i in range(9)}}]
    assert filter_report(devices, {"meterReading": 1})["state_filter_note"].count(
        "meterReading") == 6                                    # the one asked for and five


def test_likely_names_are_looked_up_for_the_first_five_names_only(monkeypatch):
    """Each look-up goes through every state name there is, and a filter can
    hold hundreds of names."""
    asked, look_up = [], state_filter_mod._likely_names

    def counted(key, devices):
        asked.append(key)
        return look_up(key, devices)
    monkeypatch.setattr(state_filter_mod, "_likely_names", counted)
    devices = [{"id": 1, "states": {"humidity": 50}}]
    names = [f"humidity{i}" for i in range(8)]
    reply = filter_report(devices, dict.fromkeys(names, 1))
    assert asked == names[:5] and reply["state_not_found"] == names
    assert "only for the first 5" in reply["state_filter_note"]
    five = filter_report(devices, dict.fromkeys(names[:5], 1))["state_filter_note"]
    assert five.count("names like it there: humidity") == 5 and "only for the first" not in five


def test_it_is_said_however_the_devices_were_chosen(house):
    reply = house.ask("list_devices", name_contains="loft", state_filter={"brightnessLevel": 0})
    assert names_in(reply) == ["Loft Lamp"]
    assert "1 of 2 devices have 'brightnessLevel'" in reply["state_filter_note"]


def test_every_named_state_is_answered_for_with_the_type_filter_too(house):
    reply = house.ask("list_devices", device_type="dimmer",
                      state_filter={"brightnessLevel": 40, "contact": False})
    assert "2 of 2 devices have 'brightnessLevel'" in reply["state_filter_note"]
    assert reply["state_not_found"] == ["contact"]


def test_a_search_with_a_filter_says_the_same(house):
    reply = house.ask("search_entities", query="loft", state_filter={"brightnessLevel": 0})
    assert names_in(reply) == ["Loft Lamp"]
    assert reply["results"]["devices"][0]["states"] == {"brightnessLevel": 0}
    assert "1 of 2 devices" in reply["state_filter_note"]
    none = house.ask("search_entities", query="loft", state_filter={"nobodyHasIt": 1})
    assert none["state_not_found"] == ["nobodyHasIt"]


def test_last_changed_comes_with_what_it_means(house):
    assert "any state write" in _filter(house, lastChanged={"gt": "-1h"})["state_filter_note"]


# ── Times ───────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("condition, found", [
    ({"gt": "-1h"}, ["Hall Lamp"]), ({"lt": "-2d"}, ["Loft Lamp"]),
    ({"gt": "-240m"}, ["Hall Lamp", "Loft Door"]), ({"lte": "-1w"}, []),
    ({"gte": (NOW - timedelta(hours=3)).isoformat()}, ["Hall Lamp", "Loft Door"]),
    ({"lt": (NOW - timedelta(days=1)).strftime("%Y-%m-%d")}, ["Loft Lamp"]),
    ({"gt": "-4h", "lt": "-1h"}, ["Loft Door"])])
def test_gt_and_lt_compare_times(house, condition, found):
    assert names_in(_filter(house, lastChanged=condition)) == found


@pytest.mark.parametrize("hours", [-7, 0, 5])
def test_a_time_with_a_zone_is_compared_as_the_moment_it_is(hours):
    there = timezone(timedelta(hours=hours))
    row = {"at": (datetime.now(there) - timedelta(minutes=30)).isoformat()}
    assert StateFilter.matches_state(row, {"at": {"gt": "-1h"}})
    assert not StateFilter.matches_state(row, {"at": {"gt": "-10m"}})


@pytest.mark.parametrize("limit", ["-999999w", "0001-01-01T00:00:00+14:00"])
def test_a_time_too_far_off_to_work_out_is_refused_and_does_not_raise(house, limit):
    reply = _filter(house, lastChanged={"gt": limit})
    assert reply["success"] is False and "gt needs a number or a time" in reply["error"]
    assert not StateFilter.matches_state({"at": NOW}, {"at": {"gt": limit}})


def test_numbers_held_as_text_are_still_numbers():
    row = {"states": {"watts": "72.5"}}
    assert StateFilter.matches_state(row, {"watts": {"gt": 9}})
    assert not StateFilter.matches_state(row, {"watts": {"gt": "100"}})


def test_a_value_that_cannot_be_compared_is_said_to_be_so(house):
    reply = _filter(house, lastSeen={"gt": "-1h"})
    assert names_in(reply) == ["Hall Lamp"]
    assert "On 1 of them it is neither a number nor a time" in reply["state_filter_note"]


@pytest.mark.parametrize("bad", ["yesterday", "-1 fortnight", "1h", None, [], True and "x"])
@pytest.mark.parametrize("tool, more", [("list_devices", {}), ("search_entities",
                                                               {"query": "lamp"})])
def test_a_limit_that_is_no_number_or_time_is_refused_by_name(house, tool, more, bad):
    reply = house.ask(tool, state_filter={"watts": {"lt": bad}}, **more)
    assert reply["success"] is False
    assert "'watts'" in reply["error"] and "lt needs a number or a time" in reply["error"]


def test_an_operator_there_is_not_is_refused_with_the_ones_there_are():
    said = filter_problem({"watts": {"more": 1}})
    assert "'more' is not an operator" in said and "contains" in said
    assert "must be an object" in filter_problem([1])
    assert filter_problem({"watts": {"gte": 1, "lt": "-2D"}, "on": True}) is None


# ── A value that is not there ───────────────────────────────────────────────

@pytest.mark.parametrize("condition", [{"ne": "x"}, {"contains": "o"}, {"eq": "None"}, "None",
                                       {"gt": -1}, {"regex": "N"}, False, 0, ""])
def test_nothing_matches_only_an_explicit_null(condition):
    for row in ({"states": {"note": None}}, {"states": {}}):
        assert not StateFilter.matches_state(row, {"note": condition})


def test_an_explicit_null_finds_the_empty_ones():
    row = {"states": {"note": None}}
    assert StateFilter.matches_state(row, {"note": None})
    assert StateFilter.matches_state(row, {"note": {"eq": None}})
    assert not StateFilter.matches_state({"states": {"note": "x"}}, {"note": None})
    assert StateFilter.matches_state({"states": {"note": "x"}}, {"note": {"ne": None}})


# ── Webhooks ────────────────────────────────────────────────────────────────

def test_a_webhook_that_cannot_be_judged_stays_on_and_says_so_once(caplog):
    manager = SubscriptionManager(logger=logging.getLogger("list-house"))
    sub = manager.add(Subscription(webhook_url="https://8.8.8.8/h", entity_type="device",
                                   entity_id=5, conditions={"watts": {"gt": 100}}))
    def row(watts):
        return {"id": 5, "name": "Plug", "states": {"watts": watts}}
    with caplog.at_level(logging.WARNING):
        for before, after in (("0", "n/a"), ("n/a", "unknown"), ("unknown", "n/a")):
            assert manager.evaluate_device_change(row(before), row(after)) == []
    said = [r.getMessage() for r in caplog.records if "could not be compared" in r.getMessage()]
    assert len(said) == 1 and "'watts'" in said[0] and "stays on" in said[0]
    assert sub.listening
    assert len(manager.evaluate_device_change(row("n/a"), row("250"))) == 1
