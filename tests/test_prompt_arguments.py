#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_prompt_arguments.py
# Description: prompts/get as a client sends it: an optional argument left blank
#              takes its default, and a value that is no text or number is
#              refused.
# Author:      CliveS & Claude Opus 5.6
# Date:        22-12-2026
# Version:     1.0

import pytest

import small_house as house


@pytest.fixture()
def ask(monkeypatch, tmp_path):
    for desk in house.whole(monkeypatch, tmp_path):
        yield lambda name, arguments: desk.post({
            "jsonrpc": "2.0", "id": 1, "method": "prompts/get",
            "params": {"name": name, "arguments": arguments}})[1]


def _text(reply):
    return reply["result"]["messages"][0]["content"]["text"]


@pytest.mark.parametrize("blank", [None, "", "   "])
def test_a_blank_optional_argument_takes_its_default(ask, blank):
    assert _text(ask("battery_sweep", {"threshold": blank})) == _text(ask("battery_sweep", {}))
    assert "threshold=20" in _text(ask("battery_sweep", {"threshold": blank}))


@pytest.mark.parametrize("given, shown", [("35", "35"), (35, "35"), (12.5, "12.5"), (0, "0")])
def test_a_given_threshold_is_used(ask, given, shown):
    assert f"threshold={shown}" in _text(ask("battery_sweep", {"threshold": given}))


@pytest.mark.parametrize("odd", [{"a": 1}, [20], True, float("nan")])
@pytest.mark.parametrize("name, argument", [("battery_sweep", "threshold"),
                                            ("recover_wedged_plugin", "plugin")])
def test_a_value_that_is_no_text_or_number_is_refused(ask, name, argument, odd):
    error = ask(name, {argument: odd})["error"]
    assert error["code"] == -32602
    assert f"'{argument}' must be text or a number" in error["message"]


def test_an_unknown_name_is_cut_short_in_the_refusal(ask):
    error = ask("x" * 5000, {})["error"]
    assert error["code"] == -32602 and len(error["message"]) < 200
