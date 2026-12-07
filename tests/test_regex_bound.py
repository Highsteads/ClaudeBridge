#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_regex_bound.py
# Description: Audit D4 of 3.12.5. The regex check counted only wide or
#              open-ended repeats, so repeats in a row beat it: a{0,10} seven
#              times then b took 3 s on one value. Now every repeat whose
#              length can vary counts. This file proves the rule by timing:
#              it generates patterns inside what the check allows (rows of
#              repeats over one character, optional chains, short
#              alternations, lazy repeats, bounded delimited nesting) and
#              times each through StateFilter.matches_state against
#              adversarial 200-character values. None may take 50 ms.
#              Ordinary filters must still be accepted.
#              1.1: the generator also covers global and scoped flags, text
#              above code point 255, negated classes, \w \W \s \S \d \D and
#              the dot against each other, lazy repeats, lookarounds and
#              alternation, and every bypass of audit E1 is refused.
# Author:      CliveS & Claude Opus 5.5
# Date:        07-12-2026
# Version:     1.1

import random
import re
import time

import pytest

from mcp_server.common import state_filter as sf
from mcp_server.common.state_filter import StateFilter, regex_problem

LIMIT_MS = 50.0

ORDINARY = ["^Kitchen", "(on|off)", r"\d+", "temp.*", "(?i)motion", "[A-Z][a-z]+ Light",
            ".*door.*", "colou?r", r"(\d+\.){3}\d+", r"(\d{1,2}:){2}\d{2}",
            r"^.*(open|closed)$", r"Bed(room)? \d",
            "Kitchen.*Lamp", "(Hall|Landing) Light", r"\d{2}:\d{2}", "Lamp$"]

ATOMS = ["a*", "a+", "a?", "a{0,10}", "a{1,5}", "a{0,3}", ".*", ".+", ".?", ".{0,10}",
         "[ab]*", "[ab]?", r"\w*", r"\w?", r"\s*", "(a?)", "(?:a{0,4})", "(a{1,3}b)?",
         r"(\d+\.){1,4}", "(a+b){2,5}", "a*?", ".*?", "a+?", "(?=a*b)", "(?:a|ab)",
         "(?:a|aa|aaa)", "(?:aa|a)", "(a?b?)", "a", "b", "(?:a|b)"]
TAILS = ["b", "c", "$", "!", "a{2}c", ""]
VALUES = ["a" * 200, "ab" * 100, "a" * 199 + "c", "1." * 100, "aab" * 66 + "aa"]

# Audit E1: the bound must hold under flags, past code point 255 and between
# every pair of character kinds, so the second generator draws from these.
WIDE_ATOMS = ["e+", "E", "[a-z]+", "[a-z ,]+", "[A-Z]+", "e*", "[^a]+", "[^\n]*", r"\w+",
              r"\W+", r"\s+", r"\S+", r"\d+", r"\D+", ".+", ".*", ".+?", r"\w*?", "a",
              "\n", " ", ",", "E", "\u0100", "\u00e9", "\u0100+", "[\u0100-\u017f]+",
              "[\u00c0-\u024f]*", "(?=e)", "(?!x)", "(?<=e)", "(?<!x)", "(?:e|E)",
              "(?:ab|a)", "(?:e+,)", "(?:[a-z]+ )", r"(?:\d+\.)", "(?:\u0100+E)",
              r"\d{1,3}", "e{0,5}", "[a-z]{2,9}"]
SCOPES = ["(?i:", "(?s:", "(?m:", "(?x:", "(?a:", "(?u:", "(?-i:", "(?:"]
GLOBAL_FLAGS = ["", "", "(?i)", "(?s)", "(?m)", "(?x)", "(?a)", "(?u)", "(?is)", "(?ai)"]
WIDE_TAILS = ["!", "E", "$", "\u0101", "x", ""]
ENGLISH = ("Heavy rain is expected across the region later this evening, easing by "
           "midnight, with wind from the east and gusts near the coast, so leave the "
           "garage shut, the bins in and the porch light on until everyone is home.")
WIDE_VALUES = ["e" * 200, "E" * 200, "eE" * 100, "\n" * 200, ".\n" * 100, "\u0100" * 200,
               "\u00e9" * 200, "\u0100\u0101" * 100, " " * 200, "1" * 200, "a," * 100,
               ENGLISH[:200], ("Caf\u00e9 cr\u00e8me br\u00fbl\u00e9e \u0100\u0101 " * 10)[:200],
               "\u4e2d\u6587" * 100, "e" * 199 + "!"]
assert all(len(v) == 200 for v in WIDE_VALUES)

# Every pattern audit E1 measured at 0.7 s to over 10 s, verbatim.
AUDIT_E1_BYPASSES = [
    "(?i:[a-z ,]+E[a-z ,]+E[a-z ,]+E[a-z ,]+E[a-z ,]+E!)",
    "(?i:[a-z ,]+E[a-z ,]+E[a-z ,]+E[a-z ,]+E[a-z ,]+E[a-z ,]+E!)",
    "(?i:[a-z]+E[a-z]+E[a-z]+E[a-z]+E!)",
    "(?i:e+E)" * 7 + "!",
    "(?s:.+\n.+\n.+\n.+\n.+\n!)",
    "\\w+\u0100" * 5 + "!",
]


def _slowest_ms(pattern, values=VALUES):
    """The slowest of the adversarial values, each the best of three runs, so
    one scheduling hiccup on a busy machine is not read as the pattern."""
    worst = 0.0
    for value in values:
        entity = {"name": value, "states": {}}
        best = None
        for _ in range(3):
            started = time.perf_counter()
            StateFilter.matches_state(entity, {"name": {"regex": pattern}})
            took = (time.perf_counter() - started) * 1000
            best = took if best is None else min(best, took)
            if best < LIMIT_MS / 5:
                break
        worst = max(worst, best)
    return worst


def _generated(seed, count):
    rng = random.Random(seed)
    for _ in range(count):
        pattern = "".join(rng.choice(ATOMS) for _ in range(rng.randint(1, 16)))
        pattern = ("^" if rng.random() < 0.2 else "") + pattern + rng.choice(TAILS)
        if len(pattern) <= sf.REGEX_MAX_PATTERN and regex_problem(pattern) is None:
            yield pattern


@pytest.mark.parametrize("pattern", ORDINARY)
def test_ordinary_filters_are_still_accepted(pattern):
    assert regex_problem(pattern) is None


@pytest.mark.parametrize("pattern", [
    "a{0,10}" * 7 + "b",
    "a?" * 20 + "a" * 20,
    ".?" * 13 + "b",
    ".{0,10}" * 4 + "b",
    ".*a.*a.*b",
])
def test_repeats_in_a_row_are_refused(pattern):
    why = regex_problem(pattern)
    assert why and "one after another" in why
    assert StateFilter.matches_state({"name": "a" * 200, "states": {}},
                                     {"name": {"regex": pattern}}) is False


def test_the_two_audit_inputs_no_longer_run():
    for pattern in ("a{0,10}" * 7 + "b", "a?" * 20 + "a" * 20):
        assert regex_problem(pattern) is not None


@pytest.mark.parametrize("atom", [a for a in ATOMS if a not in ("a", "b")])
def test_the_longest_accepted_row_of_each_repeat_is_fast(atom):
    row = ""
    while len(row + atom) + 1 <= sf.REGEX_MAX_PATTERN and regex_problem(row + atom + "b") is None:
        row += atom
    if row:
        assert _slowest_ms(row + "b") < LIMIT_MS, row + "b"


@pytest.mark.parametrize("seed", [1, 2, 3])
def test_generated_patterns_inside_the_rule_are_fast(seed):
    slow = []
    for pattern in _generated(seed, 1500):
        took = _slowest_ms(pattern)
        if took >= LIMIT_MS:
            slow.append((round(took, 1), pattern))
    assert slow == []


def test_the_refusal_reaches_a_tool_caller_in_words(monkeypatch):
    from types import SimpleNamespace
    from mcp_server.toolsets import devices
    ctx = SimpleNamespace(logger=SimpleNamespace(info=lambda *_: None))
    out = devices.list_devices(ctx, state_filter={"name": {"regex": "a{0,10}" * 7 + "b"}})
    assert out["success"] is False and "one after another" in out["error"]


def _wide_generated(seed, count):
    rng = random.Random(seed)
    for _ in range(count):
        body = "".join(rng.choice(WIDE_ATOMS) for _ in range(rng.randint(1, 10)))
        if rng.random() < 0.5:
            body = rng.choice(SCOPES) + body + ")"
            body += "".join(rng.choice(WIDE_ATOMS) for _ in range(rng.randint(0, 4)))
        pattern = rng.choice(GLOBAL_FLAGS) + body + rng.choice(WIDE_TAILS)
        if len(pattern) <= sf.REGEX_MAX_PATTERN and regex_problem(pattern) is None:
            yield pattern


@pytest.mark.parametrize("seed", [11, 12, 13, 14])
def test_generated_patterns_with_flags_and_wide_text_are_fast(seed):
    slow, allowed = [], 0
    for pattern in _wide_generated(seed, 1500):
        allowed += 1
        took = _slowest_ms(pattern, WIDE_VALUES)
        if took >= LIMIT_MS:
            slow.append((round(took, 1), pattern))
    assert allowed > 100, "the generator must reach patterns the rule allows"
    assert slow == []


@pytest.mark.parametrize("pattern", AUDIT_E1_BYPASSES)
def test_every_audit_bypass_is_refused(pattern):
    assert len(pattern) <= sf.REGEX_MAX_PATTERN
    assert regex_problem(pattern) is not None
    assert StateFilter.matches_state({"name": "e" * 200, "states": {}},
                                     {"name": {"regex": pattern}}) is False


@pytest.mark.parametrize("pattern", [
    "(?i:[a-z]+E)",                     # case folding joins the class and E
    "(?i)[a-z]+E",                      # the same as a global flag
    "(?s:.+\n)",                       # the dot takes a newline under s
    "\\w+\u0100",                    # \w matches a letter above 255
    "[a-z\u0100]+\u0100",             # a class member above 255
    "[\u0100-\u017f]+\u0101",        # a range above 255
    "\\w+\\d",                      # digits are word characters
    "\\S+\\w",
    "[^a]+b",                           # a negated class holds b
    ".+x",
    "[\\x00-\\U0010ffff]+a",          # too wide to test one by one
])
def test_a_repeat_that_cannot_be_proved_delimited_counts_in_full(pattern):
    tree = sf._re_parser.parse(pattern)
    items = list(tree)
    if str(items[0][0]) == "SUBPATTERN":
        assert sf._delimited(items[0][1][-1], 0, tree.state, scoped=True) is False
    else:
        assert sf._delimited(items, 0, tree.state) is False


@pytest.mark.parametrize("pattern", ["[a-z]+ ", "colou?r", "\\d+\\.", "\\w+\\s",
                                     "\\d+\\W", "a+[^a]", "[\u0100-\u017f]+!",
                                     "\\s+\\d", "(?a)\\w+\u00e9"])
def test_a_repeat_proved_delimited_is_still_allowed_its_discount(pattern):
    tree = sf._re_parser.parse(pattern)
    items = list(tree)
    index = 4 if pattern.startswith("colou") else 0
    assert sf._delimited(items, index, tree.state) is True


def test_the_category_table_holds_for_every_code_point():
    every = "".join(chr(c) for c in range(0x110000) if not 0xD800 <= c <= 0xDFFF)
    spell = {"CATEGORY_DIGIT": r"\d", "CATEGORY_SPACE": r"\s", "CATEGORY_WORD": r"\w",
             "CATEGORY_NOT_DIGIT": r"\D", "CATEGORY_NOT_SPACE": r"\S",
             "CATEGORY_NOT_WORD": r"\W"}
    for flags in ("", "(?a)"):
        for pair in sf._DISJOINT_CATEGORIES:
            first, second = sorted(pair)
            both = re.search(f"{flags}(?={spell[first]}){spell[second]}", every)
            assert both is None, (flags, pair, both)


def test_alternatives_count_for_their_sum_not_the_largest():
    # Mutant 12 of audit E: with max, five of these in a row count 2**5 and
    # pass; with the sum they count 4**5 and are refused.
    pattern = "(?:a?|b?)" * 5 + "c"
    assert regex_problem(pattern) is not None
    assert regex_problem("(?:a?|b?)" * 2 + "c") is None
