#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_dispatch_edges.py
# Description: The edges of the dispatch pipeline: a request sent without an
#              id is never run, every early HTTP reply carries content, wrongly
#              typed arguments are invalid params rather than a traceback, a
#              failed resource read is an error reply, rate limits cover
#              resources/read and prompts/get and cannot be escaped by a
#              made-up session id, initialize cannot push out another key's
#              session, and a key with no scopes is shown nothing.
# Author:      CliveS & Claude Opus 5.5
# Date:        07-12-2026
# Version:     1.0

import json
import logging

import pytest

from mcp_server import registry
from mcp_server.mcp_handler import MCPHandler, NO_SCOPES_MESSAGE, ResourceNotFound
from mcp_server.security import ScopeManager
from test_mcp_conformance import _tool
from test_protocol_2026 import _meta
from test_protocol_handle_request import ACCEPT, _make_handler, _post

ADMIN = "aD7fG2hJ9kL4zX1cV6bN3mQ8"
READ = "rT5yU0iO3pA8sD2fG7hJ1kL6"
EMPTY = "eW4qR9tY2uI7oP1aS6dF3gH8"
SCOPES = {"tokens": {ADMIN: {"name": "desk", "scopes": ["read", "write", "admin"]},
                     READ: {"name": "phone", "scopes": ["read"]},
                     EMPTY: {"name": "quarantined", "scopes": []}}}


def _handler(tmp_path, tools=None, scopes=SCOPES, per_minute=120):
    h = _make_handler(tmp_path)
    if scopes is not None:
        (tmp_path / "scopes.json").write_text(json.dumps(scopes), encoding="utf-8")
        h.scope_manager = ScopeManager(scopes_file=str(tmp_path / "scopes.json"),
                                       logger=h.logger)
    h.rate_limiter.per_minute = per_minute
    h.rate_limiter.admin_multiplier = 1.0
    h._tools = tools or {}
    h.entity_index_manager = None
    h.external_tools = None
    return h


def _body(resp):
    return json.loads(resp["content"])


def _auth(key):
    return {"authorization": f"Bearer {key}"}


# ── a request with no id ─────────────────────────────────────────────────────

def test_a_tools_call_without_an_id_is_not_run(tmp_path):
    ran = []
    h = _handler(tmp_path, tools={"device_control": _tool(lambda **kw: ran.append(kw) or "ok")})
    resp = _post(h, {"jsonrpc": "2.0", "method": "tools/call",
                     "params": {"name": "device_control", "arguments": {}}}, _auth(ADMIN))
    assert resp["status"] == 400
    assert _body(resp)["error"]["code"] == -32600
    assert "nothing was run" in _body(resp)["error"]["message"]
    assert ran == []


def test_a_notification_sent_with_an_id_gets_an_empty_result(tmp_path):
    h = _handler(tmp_path)
    resp = _post(h, {"jsonrpc": "2.0", "id": 5, "method": "notifications/initialized"})
    assert resp["status"] == 200
    assert _body(resp) == {"jsonrpc": "2.0", "id": 5, "result": {}}


def test_a_real_notification_is_still_accepted(tmp_path):
    h = _handler(tmp_path)
    resp = _post(h, {"jsonrpc": "2.0", "method": "notifications/initialized"})
    assert resp["status"] == 202 and resp["content"].strip() == ""


# ── every early reply carries content (IWS makes empty content a 500) ────────

@pytest.mark.parametrize("method, headers, body", [
    ("GET", ACCEPT, ""),
    ("DELETE", ACCEPT, ""),
    ("POST", {"accept": "text/html"}, "{}"),
    ("POST", ACCEPT, "{not json"),
    ("POST", ACCEPT, ""),
    ("POST", ACCEPT, "[]"),
    ("POST", dict(ACCEPT, origin="https://evil.example"), "{}"),
    ("POST", ACCEPT, json.dumps({"jsonrpc": "2.0", "id": 1, "result": {}})),
    ("POST", ACCEPT, json.dumps({"jsonrpc": "2.0", "method": "tools/call"})),
])
def test_every_early_reply_has_content(tmp_path, method, headers, body):
    h = _handler(tmp_path)
    resp = h.handle_request(method, dict(headers), body)
    assert isinstance(resp["content"], str) and resp["content"] != ""


def test_the_405_is_a_json_rpc_error(tmp_path):
    resp = _handler(tmp_path).handle_request("GET", dict(ACCEPT), "")
    assert resp["status"] == 405 and resp["headers"]["Allow"] == "POST"
    assert _body(resp)["error"]["code"] == -32600


# ── wrongly typed arguments ──────────────────────────────────────────────────

@pytest.mark.parametrize("uri", [["indigo://devices"], {"a": 1}, 42])
def test_a_uri_that_is_not_a_string_is_invalid_params(tmp_path, caplog, uri):
    h = _handler(tmp_path, scopes=None)
    h._register_resources()
    with caplog.at_level(logging.ERROR):
        body = _body(_post(h, {"jsonrpc": "2.0", "id": 3, "method": "resources/read",
                               "params": {"uri": uri}}))
    assert body["error"]["code"] == -32602 and "uri" in body["error"]["message"]
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR]


def test_a_zwave_action_that_is_not_a_string_is_invalid_params(tmp_path, caplog):
    spec = registry.spec_for("zwave")
    ran = []
    h = _handler(tmp_path, tools={"zwave": {"description": "z", "inputSchema": spec.input_schema,
                                            "function": lambda **kw: ran.append(kw) or "ok"}})
    with caplog.at_level(logging.ERROR):
        body = _body(_post(h, {"jsonrpc": "2.0", "id": 4, "method": "tools/call",
                               "params": {"name": "zwave",
                                          "arguments": {"action": ["enter_exclusion"]}}},
                           _auth(ADMIN)))
    assert body["error"]["code"] == -32602
    assert "'action' must be a string" in body["error"]["message"]
    assert ran == [] and not [r for r in caplog.records if r.levelno >= logging.ERROR]


# ── a failed resource read is an error reply ─────────────────────────────────

class _Provider:
    def get_device(self, device_id):
        return {"id": device_id, "name": "Hall Lamp"} if device_id == 123456789 else None


def _resource_handler(tmp_path):
    h = _handler(tmp_path, scopes=None)
    h.data_provider = _Provider()
    h._register_resources()
    return h


def _read(h, uri):
    return _body(_post(h, {"jsonrpc": "2.0", "id": 9, "method": "resources/read",
                           "params": {"uri": uri}}))


def test_a_missing_device_is_resource_not_found(tmp_path):
    body = _read(_resource_handler(tmp_path), "indigo://devices/987654321")
    assert body["error"]["code"] == -32002 and "result" not in body


def test_a_device_id_that_is_not_a_number_is_invalid_params(tmp_path, caplog):
    with caplog.at_level(logging.ERROR):
        body = _read(_resource_handler(tmp_path), "indigo://devices/abc")
    assert body["error"]["code"] == -32602
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR]


def test_a_device_that_exists_is_read(tmp_path):
    body = _read(_resource_handler(tmp_path), "indigo://devices/123456789")
    assert json.loads(body["result"]["contents"][0]["text"])["name"] == "Hall Lamp"


def test_a_list_resource_that_fails_is_an_internal_error_without_the_detail(tmp_path):
    h = _resource_handler(tmp_path)
    h.list_handlers = None                       # list_all_devices raises AttributeError
    body = _read(h, "indigo://devices")
    assert body["error"]["code"] == -32603 and "AttributeError" not in body["error"]["message"]


def test_resource_not_found_is_an_exception_type():
    assert issubclass(ResourceNotFound, Exception)


# ── rate limits ──────────────────────────────────────────────────────────────

def test_a_made_up_session_id_does_not_get_a_bucket_of_its_own(tmp_path):
    h = _handler(tmp_path, scopes=None, per_minute=3,
                 tools={"list_devices": _tool(lambda **kw: "[]")})
    codes = []
    for i in range(5):
        body = _body(_post(h, {"jsonrpc": "2.0", "id": i, "method": "tools/call",
                               "params": {"name": "list_devices", "arguments": {}}},
                           {"mcp-session-id": f"made-up-{i}"} if not h._sessions else {}))
        codes.append(body.get("error", {}).get("code"))
    assert codes[:3] == [None, None, None] and codes[3:] == [-32099, -32099]


@pytest.mark.parametrize("method, params", [
    ("resources/read", {"uri": "indigo://devices/123456789"}),
    ("prompts/get", {"name": "no-such-prompt"}),
])
def test_resources_read_and_prompts_get_are_rate_limited(tmp_path, method, params):
    h = _resource_handler(tmp_path)
    h.rate_limiter.per_minute = 2
    codes = [_body(_post(h, {"jsonrpc": "2.0", "id": i, "method": method, "params": params},
                         _auth("any-key"))).get("error", {}).get("code") for i in range(3)]
    assert codes[2] == -32099 and -32099 not in codes[:2]


def test_initialize_never_pushes_out_another_keys_session(tmp_path):
    h = _handler(tmp_path, scopes=None)
    h._session_max_per_key = 3

    def init(key):
        resp = _post(h, {"jsonrpc": "2.0", "id": 1, "method": "initialize",
                         "params": {"protocolVersion": MCPHandler.PROTOCOL_VERSION}}, _auth(key))
        return resp["headers"]["Mcp-Session-Id"]

    mine = init(ADMIN)
    flood = [init(READ) for _ in range(10)]
    assert mine in h._sessions
    assert sum(1 for s in h._sessions.values() if s["owner"] == READ) == 3
    assert flood[-1] in h._sessions and flood[0] not in h._sessions


def test_initialize_is_logged_at_info_once_an_hour_per_key(tmp_path, caplog):
    h = _handler(tmp_path, scopes=None)
    with caplog.at_level(logging.DEBUG, logger=h.logger.name):
        for _ in range(3):
            _post(h, {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
                  _auth(READ))
    info = [r for r in caplog.records
            if r.levelno == logging.INFO and "Client initialized" in r.getMessage()]
    assert len(info) == 1


# ── a key with no scopes is shown nothing ────────────────────────────────────

@pytest.mark.parametrize("method, params", [
    ("tools/list", {}), ("prompts/list", {}), ("prompts/get", {"name": "x"}),
    ("resources/list", {}), ("resources/read", {"uri": "indigo://devices"}),
])
@pytest.mark.parametrize("era_name", ["legacy", "modern"])
def test_a_key_with_no_scopes_is_refused(tmp_path, method, params, era_name):
    h = _handler(tmp_path, tools={"list_devices": _tool(lambda **kw: "[]")})
    headers = _auth(EMPTY)
    params = dict(params)
    if era_name == "modern":
        params["_meta"] = _meta("2026-07-28")
        headers.update({"mcp-protocol-version": "2026-07-28", "mcp-method": method})
        if "name" in params:
            headers["mcp-name"] = params["name"]
        if "uri" in params:
            headers["mcp-name"] = params["uri"]
    body = _body(_post(h, {"jsonrpc": "2.0", "id": 2, "method": method, "params": params},
                       headers))
    assert "error" in body and "result" not in body
    message = body["error"]["message"]
    assert message == NO_SCOPES_MESSAGE or "requires 'read' scope" in message, message


def test_a_key_with_scopes_still_lists_the_tools(tmp_path):
    h = _handler(tmp_path, tools={"list_devices": _tool(lambda **kw: "[]")})
    body = _body(_post(h, {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}, _auth(READ)))
    assert [t["name"] for t in body["result"]["tools"]] == ["list_devices"]
    body = _body(_post(h, {"jsonrpc": "2.0", "id": 3, "method": "tools/list"}, _auth(EMPTY)))
    assert body["error"]["message"] == NO_SCOPES_MESSAGE
