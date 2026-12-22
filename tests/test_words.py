#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_words.py
# Description: Names and queries as whole words (mcp_server/common/words.py):
#              where a text is split, which words match, and that a number
#              belongs to the word it follows.
# Author:      CliveS & Claude Opus 5.6
# Date:        22-12-2026
# Version:     1.0

import pytest

from mcp_server.common.words import (fold_plural, holds, marks_in, names_holding,
                                     split_words, without_filler)


def _held(name, query, whole_codes=True):
    return holds(split_words(name), split_words(query), whole_codes)


@pytest.mark.parametrize("text, atoms", [
    ("Lamp2",             ("lamp", "2")),
    ("RX-06P1 Repeater",  ("rx", "06", "p", "1", "repeater")),
    ("livingRoomLamp",    ("living", "room", "lamp")),
    ("PorchTVPlug",       ("porch", "tv", "plug")),
    ("Spare TVs",         ("spare", "tvs")),
    ("It\u2019s a Lamp",  ("its", "a", "lamp")),
    ("spare_light_01",    ("spare", "light", "1")),
    ("Zone 1.05 Pump",    ("zone", "1.05", "pump")),
    ("Unit 2-1/4",        ("unit", "2-1/4")),
    ("Store -18",         ("store", "-18")),
    ("Bed-1 Lamp - 2",    ("bed", "1", "lamp", "2")),
    ("Supply 1.2V",       ("supply", "1.2", "v")),
    ("Cafe\u0301 Lamp",   ("caf\u00e9", "lamp")),
    ("  ",                ()),
])
def test_where_a_text_is_split(text, atoms):
    assert split_words(text).atoms == atoms


@pytest.mark.parametrize("name, query, held", [
    # the phrase, and all the words in another order or spread about
    ("Garage Door Relay", "garage door",  True),
    ("Garage Door Relay", "relay garage", False),
    ("Garage Door Relay", "garage relay", False),
    # letters inside a longer word are not the word
    ("Theater Plug",      "heater",       None),
    ("Garden Pump Heater", "den heater",  None),
    # a number belongs to the word it follows
    ("Bedroom 1 Lamp 2",  "bedroom 2 lamp", None),
    ("Bedroom 2 Lamp 1",  "bedroom 2 lamp", True),
    ("Socket 12 Pump",    "socket 1 pump",  None),
    ("Socket 1 Spare Pump", "socket 1 pump", False),
    ("Bedroom 2 Lamp",    "2 bedroom lamp", None),
    ("Bedroom 2 Lamp",    "2 lamp",       True),
    # joined and split forms of one name
    ("Lamp2",             "lamp 2",       True),
    ("Lamp 2",            "lamp2",        True),
    ("En Suite Lamp",     "ensuite lamp", True),
    ("Ensuite Lamp",      "en suite lamp", True),
    ("livingRoomLamp",    "living room lamp", True),
    ("RX-06P1 Repeater",  "rx06p1",       True),
    ("Vent400S",          "vent 400s",    True),
    # but two numbers never join into another
    ("Zone 12",           "zone 1 2",     None),
    ("Zone 1 2",          "zone 12",      None),
    ("RX-06P10",          "rx-06p1",      None),
    ("Light 01",          "light 1",      True),
    ("Light 1",           "light 01",     True),
    ("Light 01",          "light01",      True),
    ("Light01",           "light 01",     True),
    # a number written with marks in it is one number, zeros and all
    ("Zone 1.05 Pump",    "zone 1.5 pump", None),
    ("Zone 1.05 Pump",    "zone 1.05",    True),
    ("Zone 1.2 Valve",    "zone 1",       None),
    ("Zone 1.2 Valve",    "zone 1 2",     None),
    ("Zone 1 2 Valve",    "zone 1.2",     None),
    ("Valve 1.2",         "valve 1/2",    None),
    ("Valve 1,05",        "valve 1,5",    None),
    ("Valve 1:2",         "valve 1-2",    None),
    ("Dose .05",          "dose .5",      None),
    ("Store -18",         "store 18",     None),
    # and in a code or beside another number a zero is not idle
    ("Socket A01B2",      "socket a1b02", None),
    ("Socket A01B2",      "socket a01b2", True),
    ("Socket A01",        "socket a1",    None),
    ("Socket A01",        "socket a 1",   None),
    ("Socket A1",         "socket a 01",  None),
    ("Zone 1 05",         "zone 1 5",     None),
    ("Dose.05",           "dose.5",       None),
    ("Unit 0A:05",        "unit 0a:5",    None),
    ("Unit 05:AB",        "unit 5:ab",    None),
    ("Light 01: Hall",    "light 1 hall", True),
    ("Zone 05 3",         "zone 05",      True),
    ("Zone 05 3",         "zone 5",       None),
    ("Zone 05 -3",        "zone 5",       None),
    # up to six pieces of one word may be joined
    ("aBcDeF Lamp",       "abcdef lamp",  True),
    # two words may be joined, not three
    ("Ab Cd Ef Lamp",     "abcd ef lamp", True),
    ("Ab Cd Ef Lamp",     "abcdef lamp",  None),
    # nor two shifted into two others
    ("Porch An Ode",      "porch a node", None),
    # the 2 of "lamp2" stays with its lamp
    ("Lamp Hall 2",       "lamp2",        None),
    ("Vent 400 Big S",    "vent 400s",    None),
])
def test_what_a_name_holds(name, query, held):
    assert _held(name, query) is held


@pytest.mark.parametrize("name, query", [
    ("Vent400S", "vent"), ("Zone 1A", "zone 1"), ("Lamp2", "lamp"), ("RX-06P1", "06p"),
    ("Vent400S", "400s")])
def test_part_of_a_code_is_not_the_whole_of_it(name, query):
    assert _held(name, query) is None
    assert _held(name, query, whole_codes=False) is not None


@pytest.mark.parametrize("plural, single", [
    ("windows", "window"), ("locks", "lock"), ("switches", "switch"),
    ("batteries", "battery"), ("boxes", "box"), ("houses", "house"),
    ("movies", "movie"), ("addresses", "address")])
def test_a_simple_plural_folds_onto_its_singular(plural, single):
    assert fold_plural(plural) == fold_plural(single)


@pytest.mark.parametrize("word", ["glass", "address", "gas", "bus", "status", "tvs"])
def test_words_that_only_look_plural_are_left_alone(word):
    assert fold_plural(word) == word


def test_a_fraction_is_a_number_like_any_other():
    assert _held("Dose 1\u00bd", "dose 1") is None
    assert _held("Dose 2 Lamp \u00bd", "dose \u00bd lamp") is None


def test_filler_goes_only_when_something_is_left():
    assert without_filler("which lights are on in the kitchen") == "lights kitchen"
    assert without_filler("all on") == "all on"
    assert without_filler("are any lamps that are still on now") == "lamps"


def test_marks_that_tell_two_names_apart():
    names = ["Volume +", "Volume -"]
    assert names_holding(names, "volume +") == [0]
    assert names_holding(names, "volume -") == [1]
    assert names_holding(names, "volume") == [0, 1]
    assert not marks_in("is the front door open ?")
