#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_argument_types.py
# Description: One rule for a boolean given as a word, and arguments a type
#              cannot hold are refused by name: infinity, NaN, "1_000.5", and
#              a fraction for a whole-number argument. Through the real
#              dispatcher with the tools' real schemas.
# Author:      CliveS & Claude Opus 5.5
# Date:        07-12-2026
# Version:     1.0

import json

import pytest

from mcp_server import registry
from mcp_server.common import paging
from mcp_server.common.arg_coercion import ArgumentRefused, coerce_to_schema
from test_dispatch import _make_handler

ADMIN = {"tokens": {"desk-admin-key-4821": {"name": "desk", "scopes": ["read", "write", "admin"]}}}
AUTH = {"authorization": "Bearer desk-admin-key-4821"}


def _handler_for(tmp_path, name):
    seen = []
    spec = registry.spec_for(name)
    tool = {"description": "t", "inputSchema": spec.input_schema,
            "function": lambda **kw: seen.append(kw) or json.dumps({"success": True})}
    h = _make_handler(tmp_path, scopes_data=ADMIN, tools={name: tool})
    return h, seen


def _call(h, name, args):
    return h._handle_tools_call(1, {"name": name, "arguments": args}, headers=AUTH)


# ── booleans (finding 64) ───────────────────────────────────────────────────

@pytest.mark.parametrize("word, expected", [
    ("no", False), ("off", False), ("0", False), ("false", False), ("False", False),
    ("yes", True), ("on", True), ("1", True), ("true", True), (False, False), (0, False),
    # audit C5: as before 3.12.4
    ("", False), (1.0, True), (0.0, False),
])
def test_a_boolean_word_is_read_by_the_one_rule(tmp_path, word, expected):
    h, seen = _handler_for(tmp_path, "plugin_refresh_deps")
    reply = _call(h, "plugin_refresh_deps", {"plugin_name": "Example", "restart": word})
    assert "error" not in reply
    assert seen[0]["restart"] is expected


@pytest.mark.parametrize("word", ["nope", "maybe", 2, 0.5, 2.0])
def test_an_unknown_boolean_word_is_refused_by_name(tmp_path, word):
    h, seen = _handler_for(tmp_path, "plugin_refresh_deps")
    reply = _call(h, "plugin_refresh_deps", {"plugin_name": "Example", "restart": word})
    assert reply["error"]["code"] == -32602 and "'restart'" in reply["error"]["message"]
    assert seen == []


# The handler's own reading of restart='no' is tested through the handler in
# test_plugin_dev_checks.py (audit C14).


# ── numbers (findings 67 and 131) ───────────────────────────────────────────

@pytest.mark.parametrize("value", ["1e999", "-1e999", "inf", "Infinity", "NaN", "1_000.5",
                                   float("inf"), float("nan")])
def test_a_number_that_is_not_finite_or_plain_is_refused(value):
    props = {"x": {"type": "number"}}
    with pytest.raises(ArgumentRefused, match="'x'"):
        coerce_to_schema({"x": value}, props)


@pytest.mark.parametrize("value", [2.7, "2.7", 0.5])
def test_a_fraction_for_a_whole_number_is_refused_by_name(tmp_path, value):
    h, seen = _handler_for(tmp_path, "zwave")
    reply = _call(h, "zwave", {"action": "set_config_parameter", "device_id": 123456789,
                               "param_index": 3, "param_size": 1, "param_value": value})
    assert reply["error"]["code"] == -32602 and "'param_value'" in reply["error"]["message"]
    assert seen == []


def test_a_whole_float_for_a_whole_number_arrives_as_an_int(tmp_path):
    h, seen = _handler_for(tmp_path, "zwave")
    _call(h, "zwave", {"action": "set_config_parameter", "device_id": 123456789,
                       "param_index": 3.0, "param_size": 1, "param_value": 20})
    assert seen[0]["param_index"] == 3 and type(seen[0]["param_index"]) is int


def test_a_string_property_is_still_left_exactly_as_sent():
    out = coerce_to_schema({"value": "1e999", "name": "no"},
                           {"value": {"type": "string"}, "name": {"type": "string"}})
    assert out == {"value": "1e999", "name": "no"}


@pytest.mark.parametrize("value", [float("inf"), 1e400, "1e400"])
def test_paging_refuses_infinity_in_its_own_words(value):
    with pytest.raises(ValueError, match="whole number"):
        paging._whole(value, "limit")


# ── the handlers refuse fractions too (in-process callers) ──────────────────

@pytest.mark.parametrize("value", [2.7, "2.7", True, float("inf"), "1_0"])
def test_whole_number_refuses_what_int_would_cut(value):
    from mcp_server.tools.extended_tools.extended_tools_handler import _whole_number
    with pytest.raises(ValueError, match="index"):
        _whole_number(value, "index")


@pytest.mark.parametrize("value, expected", [(2, 2), (2.0, 2), ("3", 3), (" 4 ", 4)])
def test_whole_number_keeps_a_whole_value(value, expected):
    from mcp_server.tools.extended_tools.extended_tools_handler import _whole_number
    assert _whole_number(value, "index") == expected


# ── finding 179: a name or a fraction is refused plainly, not raised or truncated ──

@pytest.mark.parametrize("tool,arg,reader", [
    ("get_device_by_id", "device_id", "get_device"),
    ("get_variable_by_id", "variable_id", "get_variable"),
])
@pytest.mark.parametrize("value", ["Porch Lamp", 52731904.5, True])
def test_a_by_id_read_refuses_a_name_or_fraction_plainly(tmp_path, tool, arg, reader, value):
    from unittest.mock import MagicMock
    from conftest import dispatch_tool
    provider = MagicMock()
    reply = dispatch_tool(tmp_path, tool, {arg: value}, data_provider=provider)
    assert reply.get("success") is False
    assert "numeric id" in reply.get("error", "")
    getattr(provider, reader).assert_not_called()
