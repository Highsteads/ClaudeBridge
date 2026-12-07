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
# Author:      CliveS & Claude Opus 5.5
# Date:        07-12-2026
# Version:     1.0

import random
import time

import pytest

from mcp_server.common import state_filter as sf
from mcp_server.common.state_filter import StateFilter, regex_problem

LIMIT_MS = 50.0

ORDINARY = ["^Kitchen", "(on|off)", r"\d+", "temp.*", "(?i)motion", "[A-Z][a-z]+ Light",
            ".*door.*", "colou?r", r"(\d+\.){3}\d+", r"(\d{1,2}:){2}\d{2}",
            "Kitchen.*Lamp", "(Hall|Landing) Light", r"\d{2}:\d{2}", "Lamp$"]

ATOMS = ["a*", "a+", "a?", "a{0,10}", "a{1,5}", "a{0,3}", ".*", ".+", ".?", ".{0,10}",
         "[ab]*", "[ab]?", r"\w*", r"\w?", r"\s*", "(a?)", "(?:a{0,4})", "(a{1,3}b)?",
         r"(\d+\.){1,4}", "(a+b){2,5}", "a*?", ".*?", "a+?", "(?=a*b)", "(?:a|ab)",
         "(?:a|aa|aaa)", "(?:aa|a)", "(a?b?)", "a", "b", "(?:a|b)"]
TAILS = ["b", "c", "$", "!", "a{2}c", ""]
VALUES = ["a" * 200, "ab" * 100, "a" * 199 + "c", "1." * 100, "aab" * 66 + "aa"]


def _slowest_ms(pattern):
    """The slowest of the adversarial values, each the best of three runs, so
    one scheduling hiccup on a busy machine is not read as the pattern."""
    worst = 0.0
    for value in VALUES:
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
