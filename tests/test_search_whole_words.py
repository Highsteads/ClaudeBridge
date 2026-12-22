#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_search_whole_words.py
# Description: What search_entities finds and in what order, and which device a
#              by-name tool acts on, over the real index and through the real
#              dispatcher. A by-name tool acts only when every word asked for is
#              a whole word of one device's name; search may show less, marked.
# Author:      CliveS & Claude Opus 5.6
# Date:        22-12-2026
# Version:     1.0

import logging
import time
from types import SimpleNamespace

import pytest

from conftest import dispatch_tool
from mcp_server.common.entity_index import main as index_main
from mcp_server.common.entity_index.main import EntityIndex
from mcp_server.common.entity_index.synonyms import MAX_VARIANTS, variants_for_query
from mcp_server.tools.search_entities import main as search_main
from mcp_server.tools.search_entities.main import SearchEntitiesHandler
from mcp_server.tools.search_entities.result_formatter import is_full_match
from mcp_server.toolsets.devices import resolve_device

_LOG = logging.getLogger("test-whole-words")

DIMMER = {"class": "indigo.DimmerDevice", "deviceTypeId": "z2mLight"}
RELAY  = {"class": "indigo.RelayDevice", "deviceTypeId": "shellyRelay"}
SENSOR = {"class": "indigo.SensorDevice", "deviceTypeId": "z2mSensor"}


class Provider:
    """The live reads the search makes, over the same rows as the index."""

    def __init__(self, devices, variables):
        self.devices = {d["id"]: d for d in devices}
        self.variables = {v["id"]: v for v in variables}
        self.reads = 0

    def get_device(self, device_id):
        self.reads += 1
        return self.devices.get(device_id)

    def get_variable(self, variable_id):
        return self.variables.get(variable_id)


def _rows(names, first=1000, **more):
    return [{"id": first + i, "name": n, **more} for i, n in enumerate(names)]


def _handler(devices=(), variables=(), actions=(), folders=None):
    devices = [d if isinstance(d, dict) else _rows([d], 1000 + i, **RELAY)[0]
               for i, d in enumerate(devices)]
    variables = _rows(variables, 5000, value="1")
    index = EntityIndex(_LOG)
    index.load_entities(devices, variables, _rows(actions, 7000), folders=folders)
    return SearchEntitiesHandler(Provider(devices, variables), index, logger=_LOG)


@pytest.fixture
def search(tmp_path):
    def _search(handler, query, **args):
        return dispatch_tool(tmp_path, "search_entities", {"query": query, **args},
                             search_handler=handler)
    return _search


def _names(reply, kind="devices"):
    return [r["name"] for r in reply["results"].get(kind, [])]


def _acts_on(handler, name):
    """(the device's name or None, the refusal's text) for a by-name tool."""
    device_id, match, refusal = resolve_device(SimpleNamespace(search_handler=handler), name)
    if refusal is None:
        return handler.data_provider.devices[device_id]["name"], ""
    assert device_id is None
    return None, refusal["error"]


# ── which device a name switches ─────────────────────────────────────────────

@pytest.mark.parametrize("asked, there", [
    ("Socket 1 Pump",  "Socket 12 Pump"),
    ("Socket 1",       "Socket 10"),
    ("Bedroom 2 Lamp", "Bedroom 1 Lamp 2"),
    ("heater",         "Theater Plug"),
    ("den heater",     "Garden Pump Heater"),
    ("RX-06P1",        "RX-06P10"),
    ("vent",           "Vent400S"),
    ("Hall Lamps",     "Hall Lamp"),
    ("the hall lamp",  "Hall Lamp"),
    ("battery plug",   "Socket Soc Plug"),
    ("Volume +",       "Volume -"),
    ("Bedroom 3 Lamp", "Bedroom 2 Lamp"),
    ("Zone 1.5 Pump",  "Zone 1.05 Pump"),
    ("Socket A1B02",   "Socket A01B2"),
    ("Valve 1/2",      "Valve 1.2"),
    ("Zone 1",         "Zone 1.2 Valve"),
])
def test_a_different_device_is_refused_and_named(asked, there):
    acted, why = _acts_on(_handler([there, "Attic Fan"]), asked)
    assert acted is None
    assert there in why and "1000" in why, "the nearest is listed with its id"


@pytest.mark.parametrize("asked, there", [
    ("socket 12 pump",   "Socket 12 Pump"),
    ("socket 12",        "Socket 12 Pump"),
    ("ensuite lamp",     "En Suite Lamp"),
    ("en suite lamp",    "Ensuite Lamp"),
    ("lamp 2",           "Porch Lamp2"),
    ("living room lamp", "livingRoomLamp"),
    ("rx 06p1",          "RX-06P1 Repeater"),
    ("vent 400s",        "Vent400S"),
    ("its lamp",         "It\u2019s Lamp"),
    ("relay garage",     "Garage Door Relay"),
])
def test_the_same_words_written_another_way_still_work(asked, there):
    assert _acts_on(_handler([there, "Attic Fan"]), asked)[0] == there


def test_an_exact_name_wins_over_longer_ones():
    names = ["Landing One Nightlight", "Landing One", "Landing One Lamp"]
    assert _acts_on(_handler(names), "landing one")[0] == "Landing One"
    assert _acts_on(_handler(["Pump", "pump"]), "pump")[0] == "pump"
    acted, why = _acts_on(_handler(["Pump", "pump"]), "PUMP")
    assert acted is None and "1000" in why and "1001" in why


def test_a_rival_that_holds_most_of_the_words_still_stops_a_guess():
    acted, why = _acts_on(_handler(["Kitchen Lamp Left", "Kitchen Lamp Right"]), "kitchen lamp")
    assert acted is None and "fits 2 devices" in why


@pytest.mark.parametrize("asked, meant, rival, kind", [
    ("kitchen lamp",     "Kitchen Lamp Main Ceiling Light", "Kitchen Extractor Lampshade", "inside"),
    ("bedroom 2 lamp",   "Bedroom 2 Lamp By The Far Window", "Bedroom 1 Bay Window Side Lamp 2", "partial"),
    ("tall porch light", "Tall Porch Light Over The Back Gate", "Tail Torch Fight", "fuzzy"),
])
def test_a_near_miss_that_could_be_meant_stops_a_guess(asked, meant, rival, kind):
    """0.5 is where a hit counts as a rival (toolsets/devices.py)."""
    index = EntityIndex(_LOG)
    index.load_entities(_rows([rival]), [], [])
    hit = index.search(asked, by_name=True)[0][0]
    assert hit["_match_kind"] == kind and hit["_similarity_score"] >= 0.5
    acted, why = _acts_on(_handler([meant, rival]), asked)
    assert acted is None and f"'{meant}' (ID 1000) has every word of it" in why
    assert f"but '{rival}' (ID 1001) is close" in why
    assert "Nothing was switched" in why and "repeat with its id" in why
    assert _acts_on(_handler([meant, "Attic Fan"]), asked)[0] == meant


def test_a_folder_neighbour_is_no_rival_for_a_name():
    devices = _rows(["Kitchen Fan", "Pendant", "Toaster"], folderId=9, **RELAY)
    assert _acts_on(_handler(devices, folders={9: "Kitchen"}), "kitchen")[0] == "Kitchen Fan"


@pytest.mark.parametrize("asked, meant, neighbour", [
    ("kitchen light 1", "Kitchen Light 1 Main", "Ceiling 1"),
    ("kitchen lamp",    "Kitchen Lamp Main",    "Lampshade"),
    ("kitchen plug 2",  "Kitchen Plug 2 Main",  "Toaster 2"),
    ("kitchen fan",     "Kitchen Fan Main",     "Fanlight"),
])
def test_a_folder_does_not_lift_a_near_miss_into_a_rival(asked, meant, neighbour):
    devices = _rows([meant, neighbour], folderId=9, **DIMMER)
    folders = {9: "Kitchen"}
    assert _acts_on(_handler(devices, folders=folders), asked)[0] == meant
    assert _acts_on(_handler(devices[1:], folders=folders), asked)[0] is None


@pytest.mark.parametrize("asked, there", [
    ("Socket 1 Pump", "Socket 12 Pump"), ("Zone 1.5 Pump", "Zone 1.05 Pump"),
    ("Socket A1B02", "Socket A01B2"), ("Valve 1/2", "Valve 1.2"), ("Zone 1", "Zone 1.2 Valve")])
def test_device_control_itself_refuses_the_wrong_number(tmp_path, asked, there):
    sent = []
    control = SimpleNamespace(
        turn_on=lambda *a, **k: sent.append(a) or {"success": True},
        turn_off=lambda *a, **k: sent.append(a) or {"success": True})
    reply = dispatch_tool(tmp_path, "device_control", {"device": asked, "action": "off"},
                          search_handler=_handler([there, "Attic Fan"]),
                          device_control_handler=control)
    assert reply["success"] is False and there in reply["error"]
    assert not sent


# ── plurals, filler and type words ───────────────────────────────────────────

HOUSE = (_rows(["Porch Window Contact", "Study Window Contact"], 1000, **SENSOR)
         + _rows(["Front Door Lock"], 1100, deviceTypeId="zwLockType",
                 **{"class": "indigo.RelayDevice"})
         + _rows(["Kitchen Pendant", "Hall Ceiling", "Landing Lamp", "Garden Lamp"], 1200,
                 **DIMMER)
         + _rows(["Kitchen Radiator", "Study Radiator"], 1300,
                 deviceTypeId="ramsesZoneThermostat", **{"class": "indigo.ThermostatDevice"})
         + _rows(["CT Clamp", "Bedroom 3 Temperature", "Hall Motion"], 1400, **SENSOR))


@pytest.mark.parametrize("query, first", [
    ("windows",   {"Porch Window Contact", "Study Window Contact"}),
    ("locks",     {"Front Door Lock"}),
    ("radiators", {"Kitchen Radiator", "Study Radiator"}),
    ("lights",    {"Kitchen Pendant", "Hall Ceiling", "Landing Lamp", "Garden Lamp"}),
    ("all lights", {"Kitchen Pendant", "Hall Ceiling", "Landing Lamp", "Garden Lamp"}),
    ("pendant light",                     {"Kitchen Pendant"}),
    ("temperature in bedroom 3",          {"Bedroom 3 Temperature"}),
    ("is the front door locked",          {"Front Door Lock"}),
    ("which lights are on in the kitchen", {"Kitchen Pendant"}),
    ("kitchen lights that are still on",   {"Kitchen Pendant"}),
])
def test_an_ordinary_question_finds_the_device_first(search, query, first):
    reply = search(_handler(HOUSE), query)
    devices = reply["results"]["devices"]
    assert {d["name"] for d in devices[:len(first)]} == first
    assert "no_match" not in reply
    assert not any(d.get("partial_match") for d in devices[:len(first)])


def test_off_is_no_answer_to_on(search):
    handler = _handler(actions=["Study Lights Off", "Study Lights On Or Off", "Attic Fan"])
    rows = search(handler, "the study lights on")["results"]["actions"]
    assert [r["name"] for r in rows if not r.get("partial_match")] == ["Study Lights On Or Off"]
    assert rows[1]["name"] == "Study Lights Off" and rows[1]["partial_match"] is True


def test_filler_that_is_part_of_a_name_counts():
    index = EntityIndex(_LOG)
    index.load_entities(_rows(["Lamp Stairs", "Lamp On Stairs"]), [], [])
    found, _ = index.search("lamp on stairs")
    assert [f["name"] for f in found] == ["Lamp On Stairs", "Lamp Stairs"]
    assert found[0]["_similarity_score"] == 1.0 > found[1]["_similarity_score"]


def test_the_folder_places_a_device(search):
    devices = _rows(["Pendant", "Pendant Two"], 1000, folderId=9, **DIMMER)
    devices += _rows(["Pendant Three"], 1100, folderId=8, **DIMMER)
    reply = search(_handler(devices, folders={9: "Pantry", 8: "Attic"}), "pantry pendant")
    assert [d["name"] for d in reply["results"]["devices"]
            if not d.get("partial_match")] == ["Pendant", "Pendant Two"]


def test_part_of_a_word_is_shown_but_marked(search):
    reply = search(_handler(["Conservatory Blind"]), "conserv")
    assert _names(reply) == ["Conservatory Blind"]
    assert reply["results"]["devices"][0]["partial_match"] is True and reply["no_match"] is True


def test_a_look_alike_never_ranks_above_a_full_match(search):
    reply = search(_handler(["Bedroom 2 Radiator Temperature",
                             "Bedroom 1 Tall Radiator Temperature"]),
                   "bedroom 1 radiator temperature")
    rows = reply["results"]["devices"]
    assert [r["name"] for r in rows][0] == "Bedroom 1 Tall Radiator Temperature"
    assert not rows[0].get("partial_match") and rows[1]["partial_match"] is True


def test_a_number_after_another_word_is_a_near_miss(search):
    row = search(_handler(["Bedroom 1 Lamp 2"]), "bedroom 2 lamp")["results"]["devices"][0]
    assert row["partial_match"] is True and row["relevance_score"] >= 0.5


def test_the_nearest_look_alike_scores_below_any_full_match():
    index = EntityIndex(_LOG)
    index.load_entities(_rows(["Conservatory Radiator Damp"]), [], [])
    found, _ = index.search("conservatory radiator lamp")
    assert found[0]["_match_kind"] == "fuzzy" and 0.5 <= found[0]["_similarity_score"] <= 0.65


@pytest.mark.parametrize("query, wrong", [("battery", "Socket Three"),
                                          ("lamp", "CT Clamp"), ("spots", "Hotspotsman")])
def test_a_synonym_or_word_inside_another_word_is_no_match(search, query, wrong):
    reply = search(_handler([wrong]), query)
    assert all(d.get("partial_match") for d in reply["results"]["devices"])


# ── filters, cuts and counts ─────────────────────────────────────────────────

def _lights(count, on_from):
    return [{"id": 1000 + i, "name": f"Kitchen Light {i:02d}", "onState": i >= on_from, **DIMMER}
            for i in range(1, count + 1)]


def test_a_state_filter_sees_every_match(search):
    reply = search(_handler(_lights(30, 13)), "kitchen light", state_filter={"onState": True})
    assert len(_names(reply)) == 18 == reply["total_count"]
    assert "showing top" not in reply["summary"]


def test_counts_are_made_after_the_filter(search):
    reply = search(_handler(_lights(80, 11)), "kitchen light", state_filter={"onState": True})
    assert len(_names(reply)) == 50 and "Found 70 entities (showing top 50" in reply["summary"]
    none = search(_handler(_lights(12, 99)), "kitchen light", state_filter={"onState": True})
    assert none["total_count"] == 0 and "12 device(s) matched" in none["note"]


def test_a_type_filter_sees_every_match(search):
    devices = _rows([f"Kitchen Plug {i}" for i in range(1, 71)], 1000, **RELAY)
    devices += _rows(["Kitchen Pendant"], 2000, **DIMMER)
    reply = search(_handler(devices), "kitchen", device_types=["dimmer"])
    assert _names(reply) == ["Kitchen Pendant"]


def test_a_device_type_narrows_only_the_devices(search):
    handler = _handler(HOUSE, variables=["kitchen_count"], actions=["Kitchen Off"])
    reply = search(handler, "kitchen", device_types=["dimmer"])
    assert _names(reply) == ["Kitchen Pendant"]
    assert _names(reply, "variables") == ["kitchen_count"]
    assert _names(reply, "actions") == ["Kitchen Off"]
    only = search(handler, "kitchen", device_types=["dimmer"], entity_types=["device"])
    assert set(only["results"]) - {"devices"} == {"variables", "actions"}
    assert not _names(only, "variables") and not _names(only, "actions")
    left_out = search(handler, "kitchen", device_types=["dimmer"], entity_types=["variable"])
    assert _names(left_out, "variables") == ["kitchen_count"] and not _names(left_out)
    assert "device_types" in left_out["device_types_note"]


def test_the_exact_name_survives_the_cut(search):
    devices = [f"Kitchen {n}" for n in "Fan Kettle Toaster Oven Hob Plug Lamp Blind Tap Bin".split()]
    reply = search(_handler(devices, variables=["kitchen"]), "kitchen")
    assert _names(reply, "variables") == ["kitchen"] and reply["total_count"] == 1
    assert reply["also_matching"]["count"] == 10
    assert len(reply["also_matching"]["first"]) == 5
    assert {"id": 1000, "name": "Kitchen Fan", "type": "device"} in reply["also_matching"]["first"]
    assert "10 more matched" in reply["summary"]


def test_a_number_word_in_a_name_is_not_a_count(search):
    handler = _handler(["Landing One Nightlight", "Landing One Lamp", "Single Bed Lamp",
                        "Single Bed Plug"])
    assert len(_names(search(handler, "landing one"))) == 2
    assert len(_names(search(handler, "single bed"))) == 2


def test_only_a_sole_exact_name_is_returned_alone(search):
    reply = search(_handler(["Front Door", "Attic Fan"]), "front door")
    assert _names(reply) == ["Front Door"] and "also_matching" not in reply


def test_entity_types_repeated_or_empty(search):
    handler = _handler(["Porch Lamp", "Porch Plug"])
    assert len(_names(search(handler, "porch", entity_types=["device", "devices"]))) == 2
    assert len(_names(search(handler, "porch", entity_types=[]))) == 2


def test_an_empty_state_filter_is_no_filter(search):
    reply = search(_handler(["Front Door", "Front Door Lock"]), "front door", state_filter={})
    assert _names(reply) == ["Front Door"] and reply["also_matching"]["count"] == 1


def test_near_misses_go_when_a_filtered_device_matches_in_full(search):
    devices = [{"id": 1, "name": "Kitchen Lamp", "onState": True, **DIMMER},
               {"id": 2, "name": "Kitchen Plug", "onState": True, **RELAY}]
    reply = search(_handler(devices), "kitchen lamp", state_filter={"onState": True})
    assert _names(reply) == ["Kitchen Lamp"]


def test_the_note_on_device_types_appears_only_when_devices_were_left_out(search):
    handler = _handler(["Kitchen Plug"], variables=["kitchen_count"])
    assert "device_types_note" not in search(handler, "kitchen", device_types=["relay"])
    assert "device_types_note" not in search(handler, "kitchen", device_types=["relay"],
                                             entity_types=["device", "variable"])


def test_a_near_miss_is_not_counted_as_also_matching(search):
    reply = search(_handler(["Porch Lamp", "Porch Lamp Two", "Porch Plug"]), "porch lamp")
    assert _names(reply) == ["Porch Lamp"]
    assert reply["also_matching"]["count"] == 1
    assert [r["name"] for r in reply["also_matching"]["first"]] == ["Porch Lamp Two"]


def test_near_misses_fill_a_reply_only_so_far(search):
    handler = _handler([f"Porch Plug {i}" for i in range(1, 31)])
    reply = search(handler, "all porch gates")           # "all" asks for 50 rows
    assert len(_names(reply)) == 5 and reply["no_match"] is True
    assert "Found 30 entities (showing top 5" in reply["summary"]


# ── what each kind of match is worth ─────────────────────────────────────────

def _hit(name, query, by_name=False, folders=None, **more):
    index = EntityIndex(_LOG)
    index.load_entities(_rows([name], **more), [], [], folders=folders)
    found, _ = index.search(query, similarity_threshold=0.01, by_name=by_name)
    return (found[0]["_match_kind"], round(found[0]["_similarity_score"], 3)) if found else None


def test_a_mark_that_differs_is_not_the_same_name():
    assert _hit("Volume -", "volume +")[1] < 0.8
    assert _hit("Volume +", "volume +") == ("name", 1.0)


def test_the_least_alike_that_counts_is_still_a_rival():
    kind, score = _hit("Perch Camp Two", "porch lamp", by_name=True)
    assert kind == "fuzzy" and 0.5 <= score < 0.55


def test_a_look_alike_with_another_number_is_capped():
    assert _hit("Conservatory Radiator 3", "conservatory radiator 2") == ("fuzzy", 0.55)
    # the cap is on the numbers only
    assert _hit("Conservatory Radiator 2", "conservatery radiator 2")[1] > 0.6


def test_a_look_alike_is_never_a_full_match():
    kind, score = _hit("Conservatory Radiators Upstairs", "conservatery radiators upstairs")
    assert kind == "fuzzy" and score > 0.6
    assert not is_full_match({"_match_kind": kind, "_similarity_score": score})


def test_only_the_folder_is_a_full_match_but_the_weakest():
    kind, score = _hit("Pendant", "pantry", folders={9: "Pantry"}, folderId=9)
    assert kind == "folder" and score == 0.65
    assert is_full_match({"_match_kind": kind, "_similarity_score": score})


def test_a_number_out_of_place_is_never_every_word():
    assert _hit("Porch 2 Corner Ceiling Lampshade", "porch lamp 2") == ("partial", 0.5)
    assert _hit("Porch Corner Ceiling Lampshade", "porch lamp") == ("inside", 0.55)


@pytest.mark.parametrize("word", ["type", "device", "custom", "plugin", "indigo"])
def test_words_every_device_type_has_say_nothing(word):
    kind = {"deviceTypeId": f"{word}Pantry"}
    assert _hit("Fan", "pantry", **kind)[0] == "alias"
    assert _hit("Fan", word, **kind) is None


def test_the_phrase_in_a_description_beats_its_words_spread_about():
    assert _hit("Fan", "north wall", description="on the north wall") == ("description", 0.75)
    assert _hit("Fan", "wall north", description="on the north wall") == ("alias", 0.7)


def test_two_words_that_one_joined_word_answers_are_both_used_up():
    # "en suite" is the description's "ensuite"; "suite" is not asked for again
    # (without that, only the synonym "ensuite" matches, for less)
    assert _hit("Lamp", "en suite lamp", description="ensuite") == ("together", 0.8)


def test_a_word_of_the_name_that_starts_the_word_asked_for_is_part_of_it():
    assert _hit("Porch Outside Back Wall Dish", "porch dishwasher") == ("inside", 0.55)
    assert _hit("Porch Outside Back Wall Fan", "porch fantastic") == ("partial", 0.25)


def test_part_of_a_long_number_is_a_near_miss():
    assert _hit("Meter 10.0.5.77", "0.5.77") == ("partial", 0.25)
    assert _hit("Meter 10.0.5.77", "5.7") is None
    assert _hit("Meter", "0.5.77", description="at 10.0.5.77") == ("partial", 0.25)


# ── length and speed ─────────────────────────────────────────────────────────

@pytest.mark.parametrize("query", ["", "   "])
def test_a_blank_query_is_refused(search, query):
    reply = search(_handler(["Porch Lamp"]), query)
    assert reply["success"] is False and "'query' must not be empty" in reply["error"]


def test_a_very_long_query_is_refused_without_repeating_it(search):
    handler = _handler(["Porch Lamp"])
    reply = search(handler, "porch lamp " * 30)
    assert reply["success"] is False and "200" in reply["error"]
    assert "porch lamp porch lamp" not in reply["error"]
    acted, why = _acts_on(handler, "porch lamp " * 30)
    assert acted is None and "200" in why
    assert _names(search(handler, ("porch lamp " * 30)[:200]))


def test_synonym_variants_are_capped():
    query = "lounge toilet garden hall study lamp tv plug battery alarm curtains presence"
    assert len(variants_for_query(query)) == MAX_VARIANTS
    assert "living room windows" in variants_for_query("lounge windows")


def test_variants_leave_out_punctuation_and_the_query_itself():
    assert variants_for_query("telly?") == ["television", "tv"]
    assert variants_for_query("battery") == ["soc"], "its own plural is no other word"


@pytest.mark.parametrize("query", [
    "lounge toilet garden hall study lamp tv plug battery alarm curtains presence " * 3,
    "is the lamp in the hall on and what about the one in the bathroom " * 4,
    "x" * 200, "bedroom 1 lamp 2 " * 12])
def test_the_longest_query_is_quick_on_a_big_house(query):
    rooms = ("Kitchen Hall Study Bathroom Bedroom Porch Loft Garage Garden Landing").split()
    things = ("Lamp Plug Radiator Motion Window Temperature Humidity Blind Fan Socket").split()
    devices = _rows([f"{r} {n} {t}" for r in rooms for t in things for n in range(1, 11)],
                    1000, **DIMMER)
    assert len(devices) == 1000
    index = EntityIndex(_LOG)
    index.load_entities(devices, [], [], folders={})
    # Processor time of this thread, so a busy machine does not fail it, and a
    # loose bound: it takes about 0.15 s on a fast Mac and used to take 3 s.
    took = []
    for _ in range(3):
        began = time.thread_time()
        index.search(query[:200], top_k=search_main._EVERY_MATCH, similarity_threshold=0.15)
        took.append(time.thread_time() - began)
    assert min(took) < 1.0, took


def test_names_far_too_short_are_not_compared_letter_by_letter(monkeypatch):
    compared = []

    class Counting(index_main.SequenceMatcher):
        def ratio(self):
            compared.append(self.a)
            return super().ratio()

    monkeypatch.setattr(index_main, "SequenceMatcher", Counting)
    index = EntityIndex(_LOG)
    index.load_entities(_rows(["Porch Lamp", "Hall Lamp"]), [], [])
    index.search("porch damp " * 18)
    assert not compared
    index.search("porch damp")
    assert "porch lamp" in compared


def test_an_unfiltered_search_reads_only_what_it_shows(search):
    handler = _handler(_lights(80, 1))
    search(handler, "kitchen light")
    assert handler.data_provider.reads == 10
