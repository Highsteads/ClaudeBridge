#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_request_ids.py
# Description: A request whose id cannot be answered to is refused before
#              anything runs, in both protocol versions.
# Author:      CliveS & Claude Opus 5.6
# Date:        22-12-2026
# Version:     1.0

import json

import pytest

import small_house as house
from mcp_server import protocol_era as era

NEW, OLD = era.MODERN_VERSIONS[0], "2025-06-18"
ON = {"name": "device_control", "arguments": {"device": house.RELAY, "action": "on"}}


@pytest.fixture()
def desk(monkeypatch, tmp_path):
    yield from house.whole(monkeypatch, tmp_path)


def send(desk, version, message, id_text=None):
    """Post `message`; id_text is put in as it stands, so it can be NaN."""
    headers = {}
    message = {"jsonrpc": "2.0", **message}
    if version == NEW:
        params = dict(message.get("params") or {})
        params["_meta"] = {era.META_PROTOCOL_VERSION: NEW,
                           era.META_CLIENT_CAPABILITIES: {}}
        headers = {"MCP-Protocol-Version": NEW, "Mcp-Method": message["method"],
                   "Mcp-Name": str(params.get("name") or params.get("uri") or "")}
        message["params"] = params
    body = json.dumps(message)
    if id_text is not None:
        body = body[:-1] + f', "id": {id_text}}}'
    desk.calls.clear()
    return desk.post(body, **headers)


@pytest.mark.parametrize("version", [OLD, NEW])
@pytest.mark.parametrize("id_text", ["null", "true", "false", "1.5", "[1]", "[]", '{"a": 1}',
                                     "{}", "NaN", "Infinity", "-Infinity"])
@pytest.mark.parametrize("method, params", [
    ("tools/call", ON), ("tools/list", {}),
    ("resources/read", {"uri": "indigo://devices"}), ("ping", {})])
def test_an_id_that_is_no_id_is_refused_and_nothing_runs(desk, version, id_text, method, params):
    status, reply = send(desk, version, {"method": method, "params": params}, id_text)
    assert status == 400
    assert reply["id"] is None and reply["error"]["code"] == -32600
    assert "string or a whole number" in reply["error"]["message"]
    assert "Nothing was run" in reply["error"]["message"]
    assert desk.calls == []


@pytest.mark.parametrize("version", [OLD, NEW])
@pytest.mark.parametrize("method, params", [
    ("tools/call", ON), ("tools/list", {}), ("resources/read", {"uri": "indigo://devices"})])
def test_a_request_with_no_id_is_refused_and_not_called_accepted(desk, version, method, params):
    status, reply = send(desk, version, {"method": method, "params": params})
    assert status == 400 and reply["error"]["code"] == -32600
    assert method in reply["error"]["message"] and "needs an id" in reply["error"]["message"]
    assert desk.calls == []


@pytest.mark.parametrize("version", [OLD, NEW])
@pytest.mark.parametrize("id_text, back", [("7", 7), ("0", 0), ("-3", -3), ('"abc"', "abc"),
                                           ('""', ""), ("2.0", 2.0)])
def test_a_usable_id_runs_the_tool_once_and_comes_back(desk, version, id_text, back):
    status, reply = send(desk, version, {"method": "tools/call", "params": ON}, id_text)
    assert status == 200 and reply["id"] == back
    assert reply["result"]["isError"] is False
    assert len(desk.calls) == 1


@pytest.mark.parametrize("version", [OLD, NEW])
def test_a_notification_still_needs_no_id(desk, version):
    status, reply = send(desk, version, {"method": "notifications/cancelled",
                                         "params": {"requestId": 1}})
    assert status == 202 and reply is None


def test_half_a_character_with_a_bad_id_is_answered_without_the_id(desk):
    status, reply = desk.post('{"jsonrpc": "2.0", "id": NaN, "method": "\\ud83d"}')
    assert status == 400 and reply["id"] is None and reply["error"]["code"] == -32600


def test_an_answer_from_the_client_is_dropped_whatever_its_id(desk):
    status, _ = desk.post('{"jsonrpc": "2.0", "id": null, "error": {"code": 1, "message": "x"}}')
    assert status == 202
