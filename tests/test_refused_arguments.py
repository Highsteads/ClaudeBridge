#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_refused_arguments.py
# Description: A known tool whose arguments cannot be used answers with a tool
#              result marked as an error, whose text says what to put right, in
#              both versions of the protocol: MCP has said since 2025-11-25
#              that clients should show the model such a result and need not
#              show it a protocol error. A malformed request and an unknown
#              tool are still protocol errors. A refusal runs nothing, is
#              never kept in the read cache, and is in the change log when the
#              tool is a write or admin one.
# Author:      CliveS & Claude Opus 5.6
# Date:        22-12-2026
# Version:     1.0

import json

import pytest

import small_house as house
from conftest import refusal_of
from test_protocol_2026 import _meta

# Every way arguments can be refused, with words the refusal must have.
REFUSED = {
    "missing": ("device_control", {"action": "on"},
                "Missing required argument(s) for device_control: device"),
    "null": ("device_control", {"device": None, "action": "on"}, "cannot be null: device"),
    "unknown": ("device_control", {"device": house.RELAY, "action": "on", "colour": 1},
                "Unknown argument(s) for device_control: colour"),
    "wrong type": ("list_devices", {"limit": "abc"}, "'limit' must be a whole number, got 'abc'"),
    "wrong value": ("device_control", {"device": house.RELAY, "action": "explode"},
                    "'action' must be one of on, off"),
    "no longer taken": ("action_execute_group", {"action_group_id": house.ACTION, "delay": 30},
                        "cannot execute an action group after a delay"),
    "read by the delete gate": ("zwave", {"action": ["enter_exclusion"]},
                                "'action' must be a string"),
    "a confirm token": ("confirm", {"token": 5}, "'token' must be text"),
}

# What stays a protocol error: a request MCP has no name for, or a tool nobody has.
MALFORMED = {
    "unknown tool": {"name": "no_such_tool", "arguments": {}},
    "unknown tool, arguments not an object": {"name": "no_such_tool", "arguments": [1]},
    "arguments not an object": {"name": "device_control", "arguments": ["on"]},
    "a name that is not text": {"name": 7, "arguments": {}},
}


@pytest.fixture
def desk(monkeypatch, tmp_path):
    yield from house.whole(monkeypatch, tmp_path, cache_ttl_seconds=60,
                           change_log_dir=str(tmp_path / "changes"))


def _ask(desk, version, params):
    """One tools/call through the plugin's own HTTP door."""
    message = {"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": dict(params)}
    headers = {}
    if version == "2026-07-28":
        message["params"]["_meta"] = _meta()
        headers = {"mcp-protocol-version": version, "mcp-method": "tools/call",
                   "mcp-name": str(params["name"])}
    return desk.post(message, **headers)


BOTH = pytest.mark.parametrize("version", ["2025-06-18", "2026-07-28"])


@BOTH
@pytest.mark.parametrize("way", REFUSED)
def test_arguments_that_cannot_be_used_come_back_for_the_model_to_read(desk, version, way):
    tool, args, words = REFUSED[way]
    desk.calls.clear()
    status, reply = _ask(desk, version, {"name": tool, "arguments": args})
    assert status == 200 and reply["id"] == 5
    assert words in refusal_of(reply)
    result = reply["result"]
    assert result["_meta"]["tool"] == tool and result["_meta"]["cache_hit"] is False
    assert result.get("resultType") == ("complete" if version == "2026-07-28" else None)
    assert desk.calls == []


@BOTH
@pytest.mark.parametrize("way", MALFORMED)
def test_a_malformed_request_and_an_unknown_tool_stay_protocol_errors(desk, version, way):
    _, reply = _ask(desk, version, MALFORMED[way])
    assert reply["error"]["code"] == -32602 and "result" not in reply


def test_the_right_call_works_after_a_refusal_and_the_refusal_is_not_kept(desk):
    good, bad = {"limit": 2}, {"limit": "two"}
    for _ in range(2):
        assert "'limit' must be a whole number" in refusal_of(desk.call("list_devices", bad))
        assert desk.h.tool_cache.stats()["entries"] == 0
    first = desk.call("list_devices", good)["result"]
    assert first["isError"] is False and first["_meta"]["cache_hit"] is False
    assert desk.call("list_devices", good)["result"]["_meta"]["cache_hit"] is True
    again = desk.call("list_devices", bad)
    assert "'limit' must be a whole number" in refusal_of(again)
    assert again["result"]["_meta"]["cache_hit"] is False


def _kept(desk, tmp_path):
    assert desk.h.change_log.flush()
    return [json.loads(line) for f in sorted((tmp_path / "changes").glob("*.jsonl"))
            for line in f.read_text(encoding="utf-8").splitlines()]


@pytest.mark.parametrize("way", [w for w in REFUSED if w not in ("wrong type", "a confirm token")])
def test_a_refused_write_is_in_the_change_log_as_refused(desk, tmp_path, way):
    tool, args, words = REFUSED[way]
    desk.call(tool, args)
    (entry,) = _kept(desk, tmp_path)
    assert (entry["tool"], entry["outcome"]) == (tool, "refused") and words in entry["error"]


def test_a_refused_read_is_not_in_the_change_log(desk, tmp_path):
    refusal_of(desk.call(*REFUSED["wrong type"][:2]))
    assert _kept(desk, tmp_path) == []
