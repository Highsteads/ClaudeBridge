#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_protocol_handle_request.py
# Description: Protocol-layer tests for MCPHandler.handle_request /
#              _dispatch_message: HTTP method/Accept gating, JSON parse errors,
#              batch rejection, initialize session minting, session validation
#              (including the load-bearing empty-store reconnect grace that
#              lets the proxy survive a plugin restart), protocol-version
#              enforcement, and notification semantics.
# Author:      CliveS & Claude Fable 5
# Date:        10-06-2026
# Version:     1.0

import json
import logging
import threading
from collections import deque

from mcp_server.common.tool_cache import ToolCache
from mcp_server.mcp_handler import MCPHandler
from mcp_server.security import RateLimiter, ScopeManager

_LOGGER = logging.getLogger("test-protocol")

ACCEPT = {"accept": "application/json, text/event-stream"}


def _make_handler(tmp_path):
    """Skeletal MCPHandler with the attributes the protocol layer touches."""
    h = object.__new__(MCPHandler)
    h.logger            = _LOGGER
    h.plugin            = None
    h.scope_manager     = ScopeManager(scopes_file=str(tmp_path / "absent.json"),
                                       logger=_LOGGER)
    h.rate_limiter      = RateLimiter(logger=_LOGGER)
    h.tool_cache        = ToolCache(default_ttl=0, logger=_LOGGER)
    h._telemetry_lock   = threading.Lock()
    h._tool_call_log    = deque(maxlen=200)
    h._tool_error_count = 0
    h._tools            = {}
    h._resources        = {}
    h._sessions         = {}
    h._sessions_lock    = threading.Lock()
    h._session_idle_ttl = 24 * 3600
    h._session_max      = 500
    return h


def _post(h, payload, extra_headers=None):
    headers = dict(ACCEPT)
    if extra_headers:
        headers.update(extra_headers)
    body = payload if isinstance(payload, str) else json.dumps(payload)
    return h.handle_request("POST", headers, body)


def _initialize(h):
    """Run a real initialize and return the minted session id."""
    resp = _post(h, {"jsonrpc": "2.0", "id": 1, "method": "initialize",
                     "params": {"protocolVersion": MCPHandler.PROTOCOL_VERSION,
                                "clientInfo": {"name": "tests"}}})
    assert resp["status"] == 200
    return resp["headers"]["Mcp-Session-Id"]


# ── HTTP-level gating ─────────────────────────────────────────────────────────

def test_non_post_is_405_with_allow_header(tmp_path):
    h = _make_handler(tmp_path)
    resp = h.handle_request("GET", dict(ACCEPT), "")
    assert resp["status"] == 405
    assert resp["headers"]["Allow"] == "POST"


def test_wrong_accept_header_is_406(tmp_path):
    h = _make_handler(tmp_path)
    resp = h.handle_request("POST", {"accept": "text/html"}, "{}")
    assert resp["status"] == 406


def test_malformed_json_returns_parse_error(tmp_path):
    h = _make_handler(tmp_path)
    resp = _post(h, "{not json")
    assert resp["status"] == 200                      # JSON-RPC error, not HTTP
    assert json.loads(resp["content"])["error"]["code"] == -32700


def test_batch_requests_are_rejected(tmp_path):
    h = _make_handler(tmp_path)
    resp = _post(h, [{"jsonrpc": "2.0", "id": 1, "method": "ping"}])
    assert json.loads(resp["content"])["error"]["code"] == -32600


# ── initialize / sessions ─────────────────────────────────────────────────────

def test_initialize_mints_session_and_returns_header(tmp_path):
    h = _make_handler(tmp_path)
    sid = _initialize(h)
    assert sid and sid in h._sessions
    assert h._sessions[sid]["client_info"]["name"] == "tests"


def test_initialize_with_another_version_is_answered_with_ours(tmp_path):
    """MCP 2025-06-18 version negotiation: a version this server does not
    speak is answered with the one it does, not refused. The client decides
    whether to carry on. (Until 3.0.2 this was -32602.)"""
    h = _make_handler(tmp_path)
    resp = _post(h, {"jsonrpc": "2.0", "id": 1, "method": "initialize",
                     "params": {"protocolVersion": "1999-01-01"}})
    body = json.loads(resp["content"])
    assert "error" not in body
    assert body["id"] == 1
    assert body["result"]["protocolVersion"] == MCPHandler.PROTOCOL_VERSION
    assert resp["headers"].get("Mcp-Session-Id")


def test_unknown_session_is_404_when_sessions_exist(tmp_path):
    # MCP Streamable HTTP: a session id the server does not know is 404 Not
    # Found, and the client must initialize again. The body still says why.
    h = _make_handler(tmp_path)
    _initialize(h)                                    # store is now non-empty
    resp = _post(h, {"jsonrpc": "2.0", "id": 2, "method": "ping"},
                 {"mcp-session-id": "forged-session-id"})
    assert resp["status"] == 404
    err = json.loads(resp["content"])
    assert err["id"] == 2
    assert err["error"]["code"] == -32600
    assert "Mcp-Session-Id" in err["error"]["message"]


def test_missing_session_is_400_when_sessions_exist(tmp_path):
    h = _make_handler(tmp_path)
    _initialize(h)
    resp = _post(h, {"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
    assert resp["status"] == 400
    assert "Mcp-Session-Id" in json.loads(resp["content"])["error"]["message"]


def test_empty_store_grace_lets_stale_session_reconnect(tmp_path):
    # After a plugin restart _sessions is empty but the proxy still holds its
    # pre-restart session id. The deliberate grace clause must let the request
    # through rather than locking the client out (documented load-bearing).
    h = _make_handler(tmp_path)
    resp = _post(h, {"jsonrpc": "2.0", "id": 3, "method": "ping"},
                 {"mcp-session-id": "session-from-before-the-restart"})
    assert json.loads(resp["content"])["result"] == {}


def test_known_session_passes_and_updates_last_seen(tmp_path):
    h = _make_handler(tmp_path)
    sid = _initialize(h)
    before = h._sessions[sid]["last_seen"]
    resp = _post(h, {"jsonrpc": "2.0", "id": 4, "method": "ping"},
                 {"mcp-session-id": sid})
    assert json.loads(resp["content"])["result"] == {}
    assert h._sessions[sid]["last_seen"] >= before


def test_a_session_in_use_is_not_dropped_as_idle(tmp_path):
    h = _make_handler(tmp_path)
    sid = _initialize(h)
    h._sessions[sid]["last_seen"] -= h._session_idle_ttl * 2     # opened long ago
    ping = {"jsonrpc": "2.0", "id": 4, "method": "ping"}
    assert _post(h, ping, {"mcp-session-id": sid})["status"] == 200
    _initialize(h)                      # a new session clears out the idle ones
    assert _post(h, ping, {"mcp-session-id": sid})["status"] == 200


# ── Protocol-version header ───────────────────────────────────────────────────

def test_mismatched_protocol_version_header_is_rejected(tmp_path):
    # Enforced independently of session state (v2.8.2 fix) — a PRESENT but
    # wrong version is refused even during the empty-store reconnect window.
    h = _make_handler(tmp_path)
    resp = _post(h, {"jsonrpc": "2.0", "id": 5, "method": "ping"},
                 {"mcp-protocol-version": "2024-01-01"})
    assert resp["status"] == 400                      # as the 2025-06-18 transport requires
    err = json.loads(resp["content"])["error"]
    assert err["code"] == -32600
    assert "protocol version" in err["message"].lower()


def test_missing_protocol_version_header_is_tolerated(tmp_path):
    h = _make_handler(tmp_path)
    resp = _post(h, {"jsonrpc": "2.0", "id": 6, "method": "ping"})
    assert json.loads(resp["content"])["result"] == {}


# ── Notifications & unknown methods ───────────────────────────────────────────

def _assert_iws_safe_202(resp):
    # Indigo's web server refuses an EMPTY or missing "content" (it answers the
    # client 500 "incorrect value returned from plugin" and logs a Web Server
    # Error), so "no body" has to be a body of whitespace. 3.3.0 sent "" and
    # logged one error per new MCP session (measured live 25-09-2026).
    assert resp["status"] == 202
    assert isinstance(resp.get("content"), str) and resp["content"]
    assert resp["content"].strip() == ""


def test_notification_is_202_accepted_with_no_body(tmp_path):
    # MCP Streamable HTTP (2025-03-26, 2025-06-18): a POST holding only a
    # notification the server accepts gets 202 Accepted and no body.
    h = _make_handler(tmp_path)
    resp = _post(h, {"jsonrpc": "2.0", "method": "notifications/initialized"})
    _assert_iws_safe_202(resp)


def test_a_clients_jsonrpc_response_is_202_accepted(tmp_path):
    h = _make_handler(tmp_path)
    resp = _post(h, {"jsonrpc": "2.0", "id": 9, "result": {}})
    _assert_iws_safe_202(resp)


def test_a_notification_that_is_not_jsonrpc_is_400(tmp_path):
    h = _make_handler(tmp_path)
    resp = _post(h, {"method": "notifications/initialized"})    # no "jsonrpc"
    assert resp["status"] == 400
    assert json.loads(resp["content"])["error"]["code"] == -32600


def test_unknown_method_is_32601(tmp_path):
    h = _make_handler(tmp_path)
    resp = _post(h, {"jsonrpc": "2.0", "id": 7, "method": "no/such/method"})
    assert json.loads(resp["content"])["error"]["code"] == -32601


def test_tools_list_reflects_registry(tmp_path):
    h = _make_handler(tmp_path)
    h._tools["demo_tool"] = {"description": "demo",
                             "inputSchema": {"type": "object"},
                             "function": lambda **kw: "x"}
    resp = _post(h, {"jsonrpc": "2.0", "id": 8, "method": "tools/list"})
    tools = json.loads(resp["content"])["result"]["tools"]
    assert tools == [{"name": "demo_tool", "description": "demo",
                      "inputSchema": {"type": "object"}}]


def test_a_discover_without_modern_meta_is_method_not_found_not_400(tmp_path):
    # 3.6.1 answered Claude Code's probe this way; 3.7.0 serves the real,
    # modern server/discover (test_protocol_2026.py). One WITHOUT the modern
    # _meta is neither era's request, so it still gets a plain -32601, never a
    # session error (that 400 is what IWS logged once per new Claude session).
    h = _make_handler(tmp_path)
    _initialize(h)                                      # sessions exist, as live
    resp = _post(h, {"jsonrpc": "2.0", "id": "d1", "method": "server/discover", "params": {}})
    assert resp["status"] == 200
    body = json.loads(resp["content"])
    assert body["id"] == "d1"
    assert body["error"]["code"] == -32601
    assert body["error"]["message"] == "Method not found"
