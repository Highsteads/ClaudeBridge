#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_regex_bound.py
# Description: The regex check on state_filter is sound by construction: it
#              walks Python's own parse tree, allows only the node types its
#              cost model handles, refuses every other node by default, and
#              bounds the engine's work for one start position. This file
#              proves it three ways: every bypass the audits found is refused,
#              each refused node type has a test (an unknown one included),
#              and a property test generates patterns over the whole allowed
#              grammar, hill-climbs towards slower ones, and times each
#              against adversarial 200-character values. None may take 50 ms.
#              The grammar includes classes of characters above U+FFFF, which
#              the engine tests one by one, and each pattern is also timed on
#              runs of the last thing each of its classes lists (audit G1).
#              Each branch of the charge, and which refusal is worded how, has a
#              test that fails when that branch is broken (audit H).
#              Set CLAUDEBRIDGE_REGEX_SOAK=1 for a run five times bigger.
# Author:      CliveS & Claude Opus 5.5
# Date:        07-12-2026
# Version:     2.2

import os
import random
import re
import signal
import threading
import time
import warnings

import pytest

from mcp_server.common import state_filter as sf
from mcp_server.common.state_filter import StateFilter, regex_problem

LIMIT_MS = 50.0
SOAK = os.environ.get("CLAUDEBRIDGE_REGEX_SOAK") == "1"

# Filters people write. Every one must be allowed.
ORDINARY = ["^Kitchen", "(on|off)", r"\d+", "temp.*", "(?i)motion", "[A-Z][a-z]+ Light",
            ".*door.*", "colou?r", r"(\d+\.){3}\d+", r"(\d{1,2}:){2}\d{2}",
            r"^.*(open|closed)$", r"Bed(room)? \d", "(?i)^kitchen .* light$",
            "(?i)(on|off)", "^(Kitchen|Hall|Landing) .*Light$", r"^\w+ \w+ \w+$",
            "^([0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}$", "Kitchen.*Lamp", "(Hall|Landing) Light",
            r"\d{2}:\d{2}", "Lamp$", r"^\d{1,3}(\.\d{1,3}){3}$", r"\bdoor\b"]

ENGLISH = ("Heavy rain is expected across the region later this evening, easing by "
           "midnight, with wind from the east and gusts near the coast, so leave the "
           "garage shut, the bins in and the porch light on until everyone is home.")[:200]
# Repeats of one character, ordinary English, accented and non-Latin text,
# mixed case, digits and dots, and near-miss endings.
VALUES = ["a" * 200, "e" * 200, "E" * 200, "1" * 200, " " * 200, "\n" * 200, "\u0100" * 200,
          "\u00e9" * 200, "\u4e2d" * 200, "eE" * 100, "ab" * 100, "1." * 100, ENGLISH,
          ("Caf\u00e9 cr\u00e8me br\u00fbl\u00e9e \u0100\u0101 " * 10)[:200],
          ("\u4e2d\u6587 " * 70)[:200], ("Kitchen Light " * 15)[:200],
          ("192.168.1.1 " * 20)[:200], ("12:30:45 " * 25)[:200], "a" * 199 + "c",
          "e" * 199 + "!", "a," * 100, "aab" * 66 + "aa"]
assert all(len(v) == 200 for v in VALUES)

# Every pattern the audits measured as slow, or that broke the checker,
# verbatim. Each must be refused.
BYPASSES = {
    # Finding 17 and audit C (C3: the atomic group raised inside the checker).
    "C": ["(.+)+x", "(?>Kitchen)", "(?>(a+)+)"],
    # Audit D: repeats in a row, and the nesting it checked.
    "D": ["a{0,10}a{0,10}a{0,10}a{0,10}a{0,10}a{0,10}a{0,10}b", "a?" * 20 + "a" * 20,
          ".?" * 13 + "b", ".{0,10}" * 4 + "b", "(a+){16}b", "((a{1,16}){1,16}){1,16}",
          "(a|aa){16}b"],
    # Audit E: scoped flags and text above code point 255.
    "E": ["(?i:[a-z ,]+E[a-z ,]+E[a-z ,]+E[a-z ,]+E[a-z ,]+E!)",
          "(?i:[a-z ,]+E[a-z ,]+E[a-z ,]+E[a-z ,]+E[a-z ,]+E[a-z ,]+E!)",
          "(?i:[a-z]+E[a-z]+E[a-z]+E[a-z]+E!)", "(?i:e+E)" * 7 + "!",
          "(?s:.+\n.+\n.+\n.+\n.+\n!)", "\\w+\u0100" * 5 + "!"],
    # Audit F: alternations in a row (F1), counted empty repeats (F2), and the
    # scoped flag lost inside a repeat's body (F6).
    "F": ["(.|.|.)" * 14 + "!", "(.|.|.|.)" * 11 + "!", "(a|a|a|a)" * 11 + "!",
          "(.|a|a)" * 13 + "!", "(.|.)" * 19 + "!", "(|||)" * 19 + "!",
          "(|)(.|a)" * 12 + "!", "(?:){100000000}x", "(?:){4000000000}!",
          "(?:\\b){10000000}!", "a+(?:){3131}(?<=e)$", "(?:a{0}){5000}x",
          "(?:(?=a)){5000}x", "(?i:(?:[a-z]+E){6})!"],
}


def _cased_astral(count):
    """The first `count` characters above U+FFFF that have a lower case whose
    upper case is the character again, as audit G built its class."""
    found = []
    for code in range(0x10000, 0x110000):
        c = chr(code)
        if c.lower() != c and c.lower().upper() == c:
            found.append(c)
            if len(found) == count:
                return "".join(found)
    raise AssertionError("not enough cased astral characters")


# Audit G (G1): a class of 75 astral capitals is tested member by member,
# twice under (?i), and a scan of 66 characters was counted as one test.
AUDIT_G_ASTRAL = "(?i).{0,74}.{0,65}[" + _cased_astral(75) + "]{66}$"
BYPASSES["G"] = [AUDIT_G_ASTRAL, "(?i).{0,74}.{0,65}[a-z]{66}$",
                 ".{0,74}.{0,65}[" + _cased_astral(9) + "]{66}$",
                 "(?i).{0,69}.{0,69}[a-z]{200}$"]
ALL_BYPASSES = [p for group in BYPASSES.values() for p in group]
ASTRAL_8 = _cased_astral(8)
LONG_BMP = "".join(chr(0x100 + 7 * i) for i in range(30))   # up to U+FFFF: one table


def _search_ms(compiled, value, cap_s=2.0):
    """One search, timed. On the main thread an alarm stops a runaway search
    (the engine checks for signals), so a slow pattern fails the test rather
    than hanging it."""
    on_main = threading.current_thread() is threading.main_thread()
    if on_main:
        signal.setitimer(signal.ITIMER_REAL, cap_s)
    started = time.perf_counter()
    try:
        compiled.search(value)
        return (time.perf_counter() - started) * 1000
    except _Stop:
        return cap_s * 1000
    finally:
        if on_main:
            signal.setitimer(signal.ITIMER_REAL, 0)


class _Stop(Exception):
    pass


def _alarm(*_):
    raise _Stop()


@pytest.fixture(autouse=True)
def _alarm_handler():
    if threading.current_thread() is not threading.main_thread():
        yield
        return
    old = signal.signal(signal.SIGALRM, _alarm)
    try:
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, old)


def _own_values(pattern):
    """Values that make a class slow: for each of the last few characters and
    classes in the pattern, the last thing it lists, repeated 199 times as it
    is, in lower case, upper case and the other case, then a character that
    ends the run (audit G1). A linear class walks all its members for these."""
    chars = []

    def walk(items):
        for op, arg in items:
            name = str(op)
            if name == "LITERAL":
                chars.append(arg)
            elif name == "IN":
                listed = [m for o, m in arg if str(o) in ("LITERAL", "RANGE")]
                if listed:
                    chars.append(listed[-1] if isinstance(listed[-1], int) else listed[-1][1])
            elif name == "SUBPATTERN":
                walk(arg[3])
            elif name == "BRANCH":
                for alt in arg[1]:
                    walk(alt)
            elif name in ("MAX_REPEAT", "MIN_REPEAT"):
                walk(arg[2])
    walk(sf._re_parser.parse(pattern))
    out = []
    for code in list(dict.fromkeys(reversed(chars)))[:3]:
        c = chr(code)
        for run in dict.fromkeys((c, c.lower(), c.upper(), c.swapcase())):
            if len(run) == 1:
                out.append(run * 199 + "!")
    return out


def _slowest_ms(pattern, values=None):
    """The slowest value for this pattern, each slow one the best of three so
    a scheduling hiccup is not read as the pattern. By default the shared
    values and the pattern's own runs (_own_values)."""
    compiled = re.compile(pattern)
    if values is None:
        values = VALUES + _own_values(pattern)
    worst = 0.0
    for value in values:
        best = _search_ms(compiled, value)
        for _ in range(2):
            if best < LIMIT_MS / 10:
                break
            best = min(best, _search_ms(compiled, value))
        worst = max(worst, best)
    return worst


def _allowed(pattern):
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        return len(pattern) <= sf.REGEX_MAX_PATTERN and regex_problem(pattern) is None


# ── Ordinary filters ────────────────────────────────────────────────────────

@pytest.mark.parametrize("pattern", ORDINARY)
def test_ordinary_filters_are_accepted(pattern):
    assert regex_problem(pattern) is None


# ── (a) every bypass the audits found is refused ────────────────────────────

@pytest.mark.parametrize("pattern", ALL_BYPASSES)
def test_every_audit_bypass_is_refused(pattern):
    assert len(pattern) <= sf.REGEX_MAX_PATTERN
    assert regex_problem(pattern) is not None
    started = time.perf_counter()
    assert StateFilter.matches_state({"name": "e" * 200, "states": {}},
                                     {"name": {"regex": pattern}}) is False
    assert time.perf_counter() - started < 0.5


@pytest.mark.parametrize("pattern", [
    "a{0,10}" * 7 + "b", "a?" * 20 + "a" * 20, ".?" * 13 + "b", ".{0,10}" * 4 + "b",
    ".*a.*a.*b", ".*.*x",
])
def test_repeats_in_a_row_are_refused_in_words(pattern):
    why = regex_problem(pattern)
    assert why and "one after another" in why


def test_the_refusal_reaches_a_tool_caller_in_words():
    from types import SimpleNamespace
    from mcp_server.toolsets import devices
    ctx = SimpleNamespace(logger=SimpleNamespace(info=lambda *_: None))
    out = devices.list_devices(ctx, state_filter={"name": {"regex": "a{0,10}" * 7 + "b"}})
    assert out["success"] is False and "one after another" in out["error"]


# ── (b) each refused node type ──────────────────────────────────────────────

@pytest.mark.parametrize("pattern,words", [
    (r"(a)\1", "back-reference"),
    (r"(?P<x>a)(?P=x)", "back-reference"),
    (r"(a)?(?(1)b|c)", "conditional"),
    (r"(?=x)a", "lookahead"),
    (r"(?<=x)a", "lookahead or lookbehind"),
    (r"(?!x)a", "negative lookahead"),
    (r"(?<!x)a", "negative lookahead"),
    (r"(?>abc)", "atomic group"),
    (r"a++", "possessive repeat"),
    (r"a*+b", "possessive repeat"),
    (r"(?:ab)?+", "possessive repeat"),
])
def test_each_refused_construct_is_named(pattern, words):
    why = regex_problem(pattern)
    assert why and words in why and "not allowed" in why


@pytest.mark.parametrize("pattern", ["(?:)*", "(a?)+x", r"(?:\b){2}", "(?:a{0}){3}", "(|a)*x",
                                     "(?:$)+"])
def test_a_repeat_of_something_that_can_match_nothing_is_refused(pattern):
    assert "can match nothing" in regex_problem(pattern)


@pytest.mark.parametrize("pattern", ["a{1001}", "a{0,1001}", "a{1001,}", "(?:ab){99999}",
                                     "(?:){100000000}x"])
def test_a_count_over_the_limit_is_refused(pattern):
    assert "at most 1000" in regex_problem(pattern)


def test_a_huge_count_never_reaches_the_compiler(monkeypatch):
    calls = []
    real = re.compile
    monkeypatch.setattr(sf.re, "compile", lambda *a, **k: calls.append(a) or real(*a, **k))
    sf._cached_problem.cache_clear()
    assert regex_problem("(?:ab){4000000000}x") is not None
    assert regex_problem("(.|.|.)" * 14 + "!") is not None
    assert calls == []


# ── (d) an unknown node type is refused, never passed ───────────────────────

def test_a_node_type_the_table_does_not_list_is_refused(monkeypatch):
    sf._cached_problem.cache_clear()
    monkeypatch.setattr(sf, "_ALLOWED", sf._ALLOWED - {"BRANCH"})
    why = regex_problem("(on|off)")
    assert why and "branch" in why and "not allowed" in why
    sf._cached_problem.cache_clear()


def test_a_node_a_future_python_adds_is_refused(monkeypatch):
    class _NewOp:
        def __str__(self):
            return "FUTURE_NODE"
    real = sf._re_parser.parse

    def parse(pattern, *a, **k):
        tree = real(pattern, *a, **k)
        tree.data.append((_NewOp(), None))
        return tree
    sf._cached_problem.cache_clear()
    monkeypatch.setattr(sf._re_parser, "parse", parse)
    why = regex_problem("Kitchen")
    assert why and "future_node" in why and "not allowed" in why
    sf._cached_problem.cache_clear()


def test_an_anchor_the_table_does_not_list_is_refused(monkeypatch):
    sf._cached_problem.cache_clear()
    monkeypatch.setattr(sf, "_ANCHORS", ("AT_BEGINNING",))
    assert "anchor" in regex_problem(r"Lamp$")
    sf._cached_problem.cache_clear()


# ── The cost model's parts ──────────────────────────────────────────────────

def test_alternatives_count_for_their_sum():
    assert regex_problem("(?:a?|b?)" * 2 + "c") is None
    assert regex_problem("(.|.|.)" * 9 + "!") is not None     # 3**9 ways
    assert regex_problem("(.|.|.)" * 4 + "!") is None


def test_a_group_repeated_n_times_costs_its_body_to_the_power_n():
    assert regex_problem("(.|.){10}x") is None                # 2**10 ways
    assert regex_problem("(.|.){14}x") is not None            # 2**14 ways


def test_a_scoped_flag_reaches_a_repeats_body():
    # Under (?i) [a-z]+ and E overlap; if the flag were lost inside the
    # repeat's body each round would count as delimited.
    assert regex_problem("(?i:(?:[a-z]+E){6})!") is not None
    assert regex_problem("(?:[a-z]+E){6}!") is None


def test_a_scoped_flag_reaches_each_alternative():
    pattern = "(?i:" + "(?:[a-z]+E|q)" * 4 + "!)"
    assert regex_problem(pattern) is not None
    assert regex_problem("(?:[a-z]+E|q)" * 4 + "!") is None


def test_alternatives_add_their_work_not_only_their_ways():
    # Each branch alone is allowed; four of them are not. Taking the work of
    # the slowest branch alone would allow the four (audit G, G5).
    branch = ".{0,49}.{0,49}%s"
    assert regex_problem(branch % "a") is None
    assert regex_problem("(?:" + "|".join(branch % c for c in "abcd") + ")") is not None


def test_an_open_ended_repeat_counts_for_every_character_searched():
    # .* may take all 200 characters; counted as 100 it would pass (G5).
    assert regex_problem(".{0,100}.{0,49}x") is None
    assert regex_problem(".*.{0,49}x") is not None
    assert regex_problem(".{0,200}.{0,49}x") is not None


# ── G1: what one character test costs ───────────────────────────────────────

def test_the_audit_g_pattern_is_refused_for_its_class():
    assert len(AUDIT_G_ASTRAL) == sf.REGEX_MAX_PATTERN
    why = regex_problem(AUDIT_G_ASTRAL)
    assert why and "at most 8" in why and "beyond U+FFFF" in why


def test_a_class_may_list_eight_characters_or_ranges_beyond_u_ffff():
    assert regex_problem("[" + _cased_astral(8) + "]+!") is None
    assert "at most 8" in regex_problem("[" + _cased_astral(9) + "]+!")
    assert "at most 8" in regex_problem("[^" + _cased_astral(9) + "]")
    nine = "".join(chr(0x10400 + 16 * i) + "-" + chr(0x10405 + 16 * i) for i in range(9))
    assert "at most 8" in regex_problem("[" + nine + "]")
    # Characters up to U+FFFF share one table, so a long class of them is fine.
    assert regex_problem("[" + LONG_BMP + "]+!") is None


def test_each_member_beyond_u_ffff_is_charged_and_twice_under_ignorecase():
    item = list(sf._re_parser.parse("[" + _cased_astral(8) + "]"))[0]
    assert sf._char_cost(item, False) == 9 and sf._char_cost(item, True) == 17
    for plain in ("a", "[a-z\\d]", "[" + LONG_BMP + "]", ".", "[^a]", "\\w"):
        assert sf._char_cost(list(sf._re_parser.parse(plain))[0], True) == 1
    # The case flag counts whether it is global or set by a group.
    cls = "[" + _cased_astral(8) + "]{5}$"
    assert regex_problem(".{0,99}" + cls) is None
    assert regex_problem("(?i).{0,99}" + cls) is not None
    assert regex_problem("(?i:.{0,99}" + cls + ")") is not None
    assert regex_problem("(?i)(?-i:.{0,99}" + cls + ")") is None


def test_a_scan_is_charged_for_the_characters_it_must_take():
    # [a-z]{66} tests 66 characters before it can leave; counted as one test
    # this took 83 ms under (?i) (G1).
    assert regex_problem("(?i).{0,74}.{0,65}[a-z]{66}$") is not None
    assert regex_problem("(?i).{0,74}.{0,65}[a-z]$") is None
    assert _slowest_ms("(?i).{0,74}.{0,65}[a-z]$") < LIMIT_MS


@pytest.mark.parametrize("pattern", [
    "(?i).{0,10}.{0,20}[\U00010400\U00010401]{6}$", ".{0,99}[" + _cased_astral(8) + "]{5}$",
    "(?i).{0,99}[" + _cased_astral(8) + "]{2}$", "(?i).{0,20}.{0,20}[" + LONG_BMP + "]{5}$",
    "(?i)[" + _cased_astral(8) + "]{0,200}!",
])
def test_allowed_patterns_with_slow_classes_stay_fast(pattern):
    assert regex_problem(pattern) is None, pattern
    assert _slowest_ms(pattern) < LIMIT_MS


# ── G4: a refusal says what to change ───────────────────────────────────────

@pytest.mark.parametrize("pattern", [r"^\d+(\.\d+)?$", r"^-?\d+(\.\d+)?$", r"^\d+(,\d+)*$",
                                     r"^[A-Z][a-z]+( [A-Z][a-z]+)*$"])
def test_a_repeat_inside_an_optional_group_is_named_with_a_way_round(pattern):
    why = regex_problem(pattern)
    assert why and "inside a group that is optional or repeated" in why
    assert "^-?[\\d.]+$" in why and "gt, gte, lt, lte or eq" in why


@pytest.mark.parametrize("pattern", [r"^-?[\d.]+$", r"^[\d,]+$", r"^[A-Za-z ]+$"])
def test_the_ways_round_the_refusal_suggests_are_allowed(pattern):
    assert regex_problem(pattern) is None


@pytest.mark.parametrize("pattern", [r"^(\d+\.){3}\d+ .*kitchen.*light",
                                     r"(\d{1,2}:){2}\d{2}.*on.*off",
                                     r"(\d{1,3}\.){3}\d{1,3}.*x.*y"])
def test_a_group_that_leaves_one_way_is_not_blamed_for_a_row_of_repeats(pattern):
    # The group is an accepted filter by itself; the two .* are the cost (H1).
    why = regex_problem(pattern)
    assert why and "one after another" in why
    assert "inside a group" not in why


@pytest.mark.parametrize("pattern", ["(a|a|a)" * 11 + "!", "(|||)" * 19 + "!",
                                     "(.|.|.)" * 9 + "!"])
def test_a_row_of_alternatives_is_refused_for_its_alternatives(pattern):
    why = regex_problem(pattern)
    assert why and "alternatives one after another" in why and "|" in why
    assert "repeats whose length can vary" not in why


def test_nine_astral_alternatives_are_not_called_a_class():
    # The parser folds single-character alternatives into a class; the reply
    # names what was written.
    nine = _cased_astral(9)
    why = regex_problem("(?:" + "|".join(nine) + ")x")
    assert why and "at most 8" in why and "a class" not in why and "|" in why
    assert "a class may list" in regex_problem("[" + nine + "]x")


def test_a_row_of_two_way_alternatives_is_refused_for_its_alternatives():
    # Two ways is already more than one (audit I, M8).
    why = regex_problem("(ab|cd)" * 14 + "!")
    assert why and "alternatives one after another" in why


def test_alternatives_beside_a_row_of_varying_repeats_blame_the_repeats():
    # One choice of two is not the cost here; the four .* are (audit I, M6).
    why = regex_problem("(ab|cd)" + ".*" * 4 + "!")
    assert why and "repeats whose length can vary" in why
    assert "alternatives one after another" not in why


@pytest.mark.parametrize("prefix", ["\\[", "[a]"])
def test_a_bracket_beside_nine_astral_alternatives_names_both_forms(prefix):
    # The parser leaves no trace of which was written, so with a [ and a | in
    # the text the reply names both rather than guess (audit I, defect 2).
    why = regex_problem(prefix + "(?:" + "|".join(_cased_astral(9)) + ")x")
    assert why and "a class, or a choice of single characters" in why and "at most 8" in why


# ── Branches of the charge each pinned by a test (audit H, H2) ──────────────

def test_a_range_straddling_u_ffff_is_charged_as_beyond_it():
    ranges = "".join(chr(0xFF00 + i) + "-" + chr(0x10010 + i) for i in range(9))
    assert "at most 8" in regex_problem("[" + ranges + "]x")
    item = list(sf._re_parser.parse("[" + ranges[:-3] + "]"))[0]
    assert sf._char_cost(item, False) == 9


def test_a_delimited_scan_is_charged_per_character_test():
    # [8 astral]{0,200}! is proved delimited; each of its 201 tests costs 9.
    cls = "[" + ASTRAL_8 + "]{0,200}!"
    assert regex_problem(".{0,4}" + cls) is None
    assert regex_problem(".{0,5}" + cls) is not None


def test_a_scoped_case_flag_reaches_an_alternation_and_a_repeated_body():
    cls = "[" + ASTRAL_8 + "]{5}"
    for shape in (".{0,99}(?:x|%s)$", ".{0,99}(?:%sx){1}$"):
        plain = shape % cls
        assert regex_problem(plain) is None, plain
        assert regex_problem("(?i:" + plain + ")") is not None, plain
        assert regex_problem("(?i)" + plain) is not None, plain


def test_what_a_repeated_group_finds_inside_it_reaches_the_refusal():
    why = regex_problem("(?:x(?:a|ab){16}b){1}!")
    assert why == sf._TOO_SLOW_NESTED


def test_only_the_first_200_characters_of_a_long_value_are_searched():
    def hit(value):
        return StateFilter.matches_state({"name": value, "states": {}},
                                         {"name": {"regex": "Z"}})
    assert hit("a" * 150 + "Z" + "a" * 9_849) is True
    assert hit("a" * 300 + "Z" + "a" * 9_699) is False


@pytest.mark.parametrize("pattern", [
    "(?i:[a-z]+E)", "(?i)[a-z]+E", "(?s:.+\n)", "\\w+\u0100", "[a-z\u0100]+\u0100",
    "[\u0100-\u017f]+\u0101", "\\w+\\d", "\\S+\\w", "[^a]+b", "[^ab]+c", "[\\s1]+\\d",
    ".+x", "[\\x00-\\U0010ffff]+a",
])
def test_a_repeat_that_cannot_be_proved_delimited_gets_no_discount(pattern):
    tree = sf._re_parser.parse(pattern)
    items = list(tree)
    if str(items[0][0]) == "SUBPATTERN":
        assert sf._delimited(items[0][1][-1], 0, tree.state, scoped=True) is False
    else:
        assert sf._delimited(items, 0, tree.state) is False


@pytest.mark.parametrize("pattern", ["[a-z]+ ", "colou?r", "\\d+\\.", "\\w+\\s",
                                     "\\d+\\W", "a+[^a]", "[\u0100-\u017f]+!",
                                     "\\s+\\d", "(?a)\\w+\u00e9", "[ab]+c"])
def test_a_repeat_proved_delimited_is_allowed_its_discount(pattern):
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


# ── F4: the cache holds only short patterns, and only so many ───────────────

def test_a_long_pattern_is_refused_before_it_is_cached_or_parsed(monkeypatch):
    sf._cached_problem.cache_clear()
    monkeypatch.setattr(sf._re_parser, "parse",
                        lambda *a, **k: pytest.fail("a long pattern was parsed"))
    for size in (101, 10_000, 1_000_000):
        assert "at most 100" in regex_problem("a" * size)
    assert sf._cached_problem.cache_info().currsize == 0


def test_the_cache_is_bounded_by_entries_and_size():
    sf._cached_problem.cache_clear()
    for n in range(sf._CACHE_ENTRIES + 100):
        regex_problem(f"x{n}y" + "z" * 90)
    info = sf._cached_problem.cache_info()
    assert info.maxsize == sf._CACHE_ENTRIES and info.currsize == sf._CACHE_ENTRIES
    sf._cached_problem.cache_clear()


def test_the_checker_is_fast_on_hostile_patterns():
    hostile = ["[\u0001-\u1000]+!" * 14, "(" * 49 + "a" + ")" * 49,
               "(?:(?:a{1000}){1000}){1000}", "|".join(["a"] * 50),
               "(" + "|".join(["ab"] * 30) + ")*", "[\\x00-\\u07ff]+[\\u0800-\\u0fff]" * 3,
               "(.|.|.)" * 14 + "!"]
    for pattern in hostile:
        sf._cached_problem.cache_clear()
        started = time.perf_counter()
        regex_problem(pattern[:sf.REGEX_MAX_PATTERN])
        assert (time.perf_counter() - started) * 1000 < 50, pattern


def test_an_allowed_pattern_with_large_counts_compiles_fast():
    for pattern in ("(?:(?:a{1000}){1000}){1000}", "(?:ab){1000}", "a{1000}"):
        sf._cached_problem.cache_clear()
        started = time.perf_counter()
        assert regex_problem(pattern) is None
        assert (time.perf_counter() - started) * 1000 < 50
        assert _slowest_ms(pattern) < LIMIT_MS


# ── (c) the property test over the whole allowed grammar ────────────────────

LITERALS = ["a", "b", "e", "E", "x", "!", ",", "\\.", "1", " ", "\n", "-", "_", ":", "\u0100",
            "\u00e9", "\u0130", "\u017f", "\u212a", "K", "k", "\u4e2d", "\U00010400",
            "\U00010428", "\U0001f600"]
CLASSES = ["[a-z]", "[A-Z]", "[a-z ,]", "[^a]", "[^ab]", "[^\n]", "\\w", "\\W", "\\s", "\\S",
           "\\d", "\\D", "[\\w.-]", "[\\d.]", "[0-9a-f]", "[\u0100-\u017f]", "[\u00c0-\u024f]",
           "[^\\W\\d]", "[a-zA-Z]", "[\\s1]", "[ae]", ".",
           # Classes the engine cannot keep in one table, and long ones (G1).
           "[\U00010400\U00010401]", "[" + ASTRAL_8 + "]", "[^" + ASTRAL_8 + "]",
           "[a\U00010400-\U00010410\U0001f600]", "[" + LONG_BMP + "]", "[^" + LONG_BMP + "]",
           "[" + "".join(chr(0x100 + 20 * i) + "-" + chr(0x105 + 20 * i) for i in range(10)) + "]",
           "[\\d\\s\\w\\D\\S\\W\\d\\w]"]
ANCHORS = ["^", "$", "\\A", "\\Z", "\\b", "\\B"]
GROUPS = ["(", "(?:", "(?i:", "(?s:", "(?m:", "(?x:", "(?a:", "(?-i:", "(?s-i:", "(?ai:"]
GLOBALS = ["", "", "", "(?i)", "(?s)", "(?m)", "(?a)", "(?is)", "(?ai)", "(?x)"]
SEEDS = [".*", ".+", "(.|.)", "(?:.|.)", "(|)", "(a|a)", "a*", "\\w+", ".?", "(?:a|ab)",
         "\\s*", "(.|a|.)", "[a-z]+", "e+", "(?i:e+)", ".{0,74}", ".{0,40}", "[a-z]{66}",
         "[" + ASTRAL_8 + "]{20}", "[" + LONG_BMP + "]{30}"]


def _quantifier(rng):
    form = rng.choice(["*", "+", "?", "{%d}", "{%d,%d}", "{%d,}", "{,%d}"])
    if "%" in form:
        big = rng.random() < 0.1
        low = rng.randint(0, 1000 if big else 6)
        high = low + rng.randint(0, 1000 if big else 12)
        args = (low, high) if form.count("%") == 2 else (high,) if form.startswith("{,") else (low,)
        form = form % args
    return form + ("?" if rng.random() < 0.3 else "")


def _node(rng, depth):
    roll = rng.random()
    if depth > 3 or roll < 0.35:
        text = rng.choice(LITERALS)
    elif roll < 0.55:
        text = rng.choice(CLASSES)
    elif roll < 0.62:
        return rng.choice(ANCHORS)
    elif roll < 0.82:
        text = rng.choice(GROUPS) + _sequence(rng, depth + 1) + ")"
    else:                               # an alternation row, empty branches included
        branches = [_sequence(rng, depth + 1) if rng.random() < 0.85 else ""
                    for _ in range(rng.randint(2, 4))]
        text = rng.choice(GROUPS) + "|".join(branches) + ")"
    if rng.random() < 0.45:
        text += _quantifier(rng)
    return text


def _sequence(rng, depth=0):
    return "".join(_node(rng, depth) for _ in range(rng.randint(1, 6 if depth == 0 else 3)))


def _random_pattern(rng):
    pattern = rng.choice(GLOBALS) + ("^" if rng.random() < 0.3 else "") + _sequence(rng)
    if rng.random() < 0.5:
        pattern += rng.choice(LITERALS + ["$"])
    return pattern


def _mutate(rng, tokens):
    """One step of the hill-climb: insert, duplicate, delete, wrap a run in a
    repeated group, make a run an alternation, or add a quantifier. Tokens are
    whole nodes, so every step stays a well-formed pattern."""
    tokens, roll, n = list(tokens), rng.random(), len(tokens)
    if roll < 0.25 or not n:
        new = rng.choice(SEEDS) if rng.random() < 0.5 else _node(rng, rng.randint(1, 3))
        tokens.insert(rng.randint(0, n), new)
    elif roll < 0.45:
        i = rng.randrange(n)
        tokens.insert(i, tokens[i])
    elif roll < 0.55 and n > 1:
        del tokens[rng.randrange(n)]
    elif roll < 0.75:
        i = rng.randrange(n)
        j = rng.randint(i + 1, n)
        tail = _quantifier(rng) if rng.random() < 0.7 else ""
        tokens[i:j] = [rng.choice(GROUPS) + "".join(tokens[i:j]) + ")" + tail]
    elif roll < 0.85:
        i = rng.randrange(n)
        j = rng.randint(i + 1, n)
        run = "".join(tokens[i:j])
        tokens[i:j] = [rng.choice(GROUPS) + run + "|" + run + ")"]
    else:
        i = rng.randrange(n)
        tokens[i] += _quantifier(rng)
    return tokens


def _random_run(seed, wanted):
    rng = random.Random(seed)
    tried, slow, worst = 0, [], (0.0, "")
    while tried < wanted:
        pattern = _random_pattern(rng)
        if not _allowed(pattern):
            continue
        tried += 1
        took = _slowest_ms(pattern)
        worst = max(worst, (took, pattern))
        if took >= LIMIT_MS:
            slow.append((round(took, 1), pattern))
    return tried, slow, worst


def _climb_run(seed, restarts, steps):
    rng = random.Random(seed)
    tried, slow, worst = 0, [], (0.0, "")
    for _ in range(restarts):
        tokens = [rng.choice(SEEDS) for _ in range(rng.randint(1, 3))] + [rng.choice(LITERALS)]
        if not _allowed("".join(tokens)):
            continue
        cost = _slowest_ms("".join(tokens))
        for _ in range(steps):
            candidate = _mutate(rng, tokens)
            text = "".join(candidate)
            if not _allowed(text):
                continue
            tried += 1
            took = _slowest_ms(text)
            worst = max(worst, (took, text))
            if took >= LIMIT_MS:
                slow.append((round(took, 1), text))
            if took >= cost:
                tokens, cost = candidate, took
    return tried, slow, worst


def test_patterns_over_the_whole_allowed_grammar_are_fast():
    wanted = 100_000 if SOAK else 20_000
    tried, slow, worst = _random_run(20261207, wanted)
    assert tried >= 20_000
    assert slow == [], slow[:10]
    assert worst[0] < LIMIT_MS, worst


def test_a_hill_climb_towards_slower_patterns_stays_fast():
    restarts, steps = (200, 200) if SOAK else (30, 150)
    tried, slow, worst = _climb_run(20261208, restarts, steps)
    assert tried >= 500, "the climb must reach patterns the rule allows"
    assert slow == [], slow[:10]
