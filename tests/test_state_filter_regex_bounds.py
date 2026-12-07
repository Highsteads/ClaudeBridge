#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_state_filter_regex_bounds.py
# Description: A `regex` state filter runs a client's pattern on the web server
#              thread, so a pattern that can backtrack for minutes is refused
#              before it runs, and an ordinary one still works.
# Author:      CliveS & Claude Opus 5.5
# Date:        07-12-2026
# Version:     1.0

import time

import pytest

from mcp_server.common import state_filter as sf
from mcp_server.common.state_filter import StateFilter

LONG = {"name": "a" * 60, "states": {}}


@pytest.mark.parametrize("pattern", [
    "(.+)+x", "(a*)*x", "(a|ab)*x", "(a|aa)+$", r"(a)\1", "a" * 101,
    ".*.*.*x", "((a+))+",
])
def test_a_pattern_that_could_stall_the_server_is_refused(pattern):
    assert sf.regex_problem(pattern)
    with pytest.raises(ValueError):
        StateFilter.filter_by_state([LONG], {"name": {"regex": pattern}})
    started = time.perf_counter()
    assert StateFilter.matches_state(LONG, {"name": {"regex": pattern}}) is False
    assert time.perf_counter() - started < 0.5


@pytest.mark.parametrize("pattern,name,hit", [
    ("^Kitchen", "Kitchen Lamp", True),
    ("Lamp$", "Kitchen Lamp", True),
    ("Kitchen.*Lamp", "Kitchen Spot Lamp", True),
    (r"\d{2}:\d{2}", "Timer 10:30", True),
    ("(Hall|Landing) Light", "Landing Light", True),
    ("^Garage", "Kitchen Lamp", False),
])
def test_ordinary_patterns_still_match(pattern, name, hit):
    assert sf.regex_problem(pattern) is None
    got = StateFilter.filter_by_state([{"name": name, "states": {}}],
                                      {"name": {"regex": pattern}})
    assert bool(got) is hit


def test_only_the_start_of_a_long_value_is_searched():
    entity = {"name": "x" * (sf.REGEX_MAX_VALUE + 10) + "TAIL", "states": {}}
    assert StateFilter.filter_by_state([entity], {"name": {"regex": "TAIL"}}) == []


def test_the_tools_refuse_the_pattern_by_name(monkeypatch):
    from types import SimpleNamespace
    from mcp_server.toolsets import devices
    ctx = SimpleNamespace(logger=SimpleNamespace(info=lambda *_: None))
    out = devices.list_devices(ctx, state_filter={"name": {"regex": "(.+)+x"}})
    assert out["success"] is False and "repeat inside a repeat" in out["error"]
    out = devices.search_entities(ctx, "lamp", state_filter={"name": {"regex": "(.+)+x"}})
    assert out["success"] is False and "state_filter 'name'" in out["error"]
