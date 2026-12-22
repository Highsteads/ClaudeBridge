#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_replies_are_json.py
# Description: No reply, resource or web page carries NaN or Infinity, which
#              are not JSON, and a history says in words that one was stored.
# Author:      CliveS & Claude Opus 5.6
# Date:        22-12-2026
# Version:     1.0

import json
import math
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

import small_house as house
from conftest import dispatch_tool
from mcp_server import protocol_era as era
from mcp_server.security import confirm_gate
from mcp_server.common.json_encoder import IndigoJSONEncoder, finite_only, safe_json_dumps

NAN, INF = float("nan"), float("inf")


def strict(text):
    """Read `text` as a parser that is not Python does."""
    def _refuse(word):
        raise AssertionError(f"{word} is not JSON")
    return json.loads(text, parse_constant=_refuse)


class Container:
    """Like indigo.Dict: it has keys() and is not a dict."""
    def __init__(self, inside):
        self._inside = inside

    def keys(self):
        return self._inside.keys()

    def __iter__(self):
        return iter(self._inside)

    def __getitem__(self, key):
        return self._inside[key]


class Thing:
    def __init__(self):
        self.reading = NAN
        self._hidden = "x"


def test_every_number_json_has_no_word_for_becomes_null():
    data = {"a": NAN, "b": [INF, -INF, 1.5], "c": {"d": (NAN,)}, "e": "nan", "f": 3}
    assert strict(safe_json_dumps(data)) == {"a": None, "b": [None, None, 1.5],
                                             "c": {"d": [None]}, "e": "nan", "f": 3}
    assert math.isnan(data["a"]) and data["b"][0] == INF       # the caller's own copy


def test_one_inside_an_indigo_container_or_an_object_becomes_null_too():
    assert strict(safe_json_dumps({"x": Container({"t": NAN, "u": 2})})) \
        == {"x": {"t": None, "u": 2}}
    assert strict(safe_json_dumps([Thing()])) == [{"reading": None}]


def test_a_reply_without_one_is_written_once(monkeypatch):
    from mcp_server.common import json_encoder
    seen = []
    monkeypatch.setattr(json_encoder, "finite_only", lambda v: seen.append(v) or v)
    assert strict(json_encoder.safe_json_dumps({"a": [1, 2.5, "x"]})) == {"a": [1, 2.5, "x"]}
    assert seen == []


def test_a_fault_that_is_not_about_numbers_still_shows():
    loop = {}
    loop["me"] = loop
    with pytest.raises(ValueError, match="Circular"):
        safe_json_dumps(loop)
    assert finite_only({1: NAN}) == {1: None}
    assert IndigoJSONEncoder().encode({"a": 1}) == '{"a": 1}'


@pytest.fixture()
def desk(monkeypatch, tmp_path):
    yield from house.whole(monkeypatch, tmp_path)


@pytest.mark.parametrize("tool, args", [
    ("get_device_by_id", {"device_id": house.RELAY}),
    ("list_devices", {"fields": ["id", "states"], "limit": 500})])
def test_a_state_that_is_not_a_number_is_null_in_a_tool_reply(desk, tool, args):
    desk.indigo.devices.items[house.RELAY].states["temperature"] = NAN
    reply = desk.call(tool, args)
    text = reply["result"]["content"][0]["text"]
    strict(text)
    assert '"temperature":null' in text


def test_a_state_that_is_not_a_number_is_null_in_a_resource(desk):
    desk.indigo.devices.items[house.RELAY].states["temperature"] = INF
    reply = desk.h._handle_resources_read(1, {"uri": f"indigo://devices/{house.RELAY}"},
                                          headers=house.AUTH)
    text = reply["result"]["contents"][0]["text"]
    strict(text)
    assert '"temperature":null' in text


# ── the histories say so in words ────────────────────────────────────────────

DID, VID = house.RELAY, house.VARIABLE


@pytest.fixture()
def history(tmp_path, monkeypatch):
    from mcp_server.tools.plugin_dev_tools import plugin_dev_tools_handler as mod
    path = str(tmp_path / "history.sqlite")
    now = datetime.now(timezone.utc).replace(tzinfo=None)

    def at(hours):
        return (now - timedelta(hours=hours)).isoformat(sep=" ", timespec="seconds")

    conn = sqlite3.connect(path)
    conn.execute(f"CREATE TABLE device_history_{DID} "
                 "(id INTEGER PRIMARY KEY, ts TIMESTAMP, watts REAL, amps REAL)")
    conn.executemany(f"INSERT INTO device_history_{DID} VALUES (?,?,?,?)",
                     [(1, at(4), 10.0, 1.0), (2, at(3), INF, 2.0), (3, at(1), 30.0, 3.0)])
    conn.execute(f"CREATE TABLE variable_history_{VID} "
                 "(id INTEGER PRIMARY KEY, ts TIMESTAMP, value TEXT)")
    conn.executemany(f"INSERT INTO variable_history_{VID} VALUES (?,?,?)",
                     [(1, at(4), "10"), (2, at(3), "nan"), (3, at(1), "40")])
    conn.commit()
    conn.close()
    monkeypatch.setattr(mod, "_sql_logger_db", lambda: path)
    monkeypatch.setattr(mod, "_sql_logger_type", lambda: "sqlite")
    handler = mod.PluginDevToolsHandler(data_provider=None)

    class _NoVariables:
        def get_all_variables(self):
            return []

    def ask(tool, **args):
        return dispatch_tool(tmp_path, tool, args, plugin_dev_tools_handler=handler,
                             data_provider=_NoVariables())
    return ask


@pytest.mark.parametrize("extra", [{}, {"summary": True}, {"bucket_minutes": 60,
                                                          "columns": ["watts", "amps"]}])
def test_a_device_history_names_the_column_that_held_no_number(history, extra):
    out = history("device_history", device_id=DID, hours=6, **extra)
    assert out["success"] is True
    strict(json.dumps(out))
    assert "watts" in out["not_a_number_note"] and "amps" not in out["not_a_number_note"]
    assert "null" in out["not_a_number_note"]


@pytest.mark.parametrize("extra", [
    {"columns": ["watts", "amps"]}, {"columns": ["watts", "amps"], "summary": True},
    {"columns": ["watts", "amps"], "bucket_minutes": 60}, {}])
def test_one_stored_before_the_window_is_named_too(history, extra):
    """The last value written before the window was the infinity: it is what
    the state held as the window began, or the last row there is."""
    two_hours_ago = (datetime.now(timezone.utc) - timedelta(hours=2)).astimezone()
    out = history("device_history", device_id=DID, hours=0.5,
                  before=two_hours_ago.replace(tzinfo=None).isoformat(timespec="seconds"), **extra)
    assert out["success"] is True
    strict(json.dumps(out))
    assert "watts" in out["not_a_number_note"] and "amps" not in out["not_a_number_note"]


def test_a_device_history_of_numbers_has_no_such_note(history):
    for extra in ({}, {"summary": True}, {"bucket_minutes": 60}):
        out = history("device_history", device_id=DID, hours=6, columns=["amps"], **extra)
        assert out["success"] is True and "not_a_number_note" not in out


def test_a_variable_summary_leaves_the_time_without_a_number_out_and_says_so(history):
    out = history("variable_history", variable=VID, hours=6, summary=True)
    numeric = out["numeric"]
    assert (numeric["min"], numeric["max"]) == (10.0, 40.0)
    assert numeric["time_weighted_mean"] == pytest.approx(25.0, abs=0.1)
    assert numeric["not_counted_seconds"] == pytest.approx(7200, abs=5)
    assert "not a finite number" in numeric["not_counted_note"]


def test_a_variable_that_holds_words_still_has_no_numeric_part():
    from mcp_server.tools.plugin_dev_tools import plugin_dev_tools_handler as mod
    now = datetime(2026, 6, 1, 12)
    at = now - timedelta(hours=1)
    for value in ("on", "1_000", "", "nan"):
        out = mod._variable_summary([(at, value)], None, now - timedelta(hours=2), now)
        assert "numeric" not in out, value


@pytest.mark.parametrize("version, says", [
    (NAN, "not text"), (-INF, "not text"), ([NAN], "not text"), (True, "not text"),
    ("2031-01-01", "2031-01-01"), ("V" * 3000 + "\nnext", "V" * 80 + "...")])
def test_an_unsupported_version_is_named_in_a_few_words(desk, version, says):
    message = {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {
        "_meta": {era.META_PROTOCOL_VERSION: version, era.META_CLIENT_CAPABILITIES: {}}}}
    raw = desk.h.handle_request("POST", {**house.AUTH, "Accept": "application/json",
                                         "MCP-Protocol-Version": era.MODERN_VERSIONS[0]},
                                json.dumps(message))
    assert raw["status"] == 400 and len(raw["content"]) < 500
    error = strict(raw["content"])["error"]
    assert error["code"] == era.UNSUPPORTED_PROTOCOL_VERSION
    assert error["data"] == {"supported": list(era.SUPPORTED_VERSIONS), "requested": says}


@pytest.mark.parametrize("field", ["result", "error"])
def test_the_envelope_of_a_reply_is_json_whatever_is_in_it(desk, monkeypatch, field):
    monkeypatch.setattr(desk.h, "_dispatch_message",
                        lambda msg, headers: {"jsonrpc": "2.0", "id": 1, field: {"n": [NAN]}})
    raw = desk.h.handle_request("POST", {**house.AUTH, "Accept": "application/json"},
                                '{"jsonrpc": "2.0", "id": 1, "method": "ping"}')
    assert strict(raw["content"])[field] == {"n": [None]} and "\n" not in raw["content"]
    assert strict(desk.h._json_response({"n": NAN})["content"]) == {"n": None}


def test_the_change_log_a_caller_without_admin_reads_is_json():
    from mcp_server.security.change_log import withhold_admin_args
    entry = {"time": "t", "tool": "variable_update", "args": {"value": NAN}}
    shown = strict(withhold_admin_args({"success": True, "entries": [entry]}))
    assert shown["entries"][0]["args"] == {"value": None}


def test_a_held_call_with_a_number_json_has_no_word_for(desk, monkeypatch):
    monkeypatch.setattr(confirm_gate, "check",
                        lambda *a, **k: {"action": "Run it", "object": "Example", "reason": "r"})
    reply = desk.call("execute_device_action", {
        "action_type_id": "example", "plugin_id": house.PLUGIN, "props": {"level": NAN}})
    held = strict(reply["result"]["content"][0]["text"])
    assert held["confirmationRequired"] is True
    assert held["arguments"]["props"] == {"level": None}
