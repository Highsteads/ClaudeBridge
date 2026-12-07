#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_side_endpoints.py
# Description: /health and /explorer sit behind the same Origin guard as /mcp;
#              the explorer refuses a key with no scopes; and no endpoint shows
#              a caller the text of an internal exception.
# Author:      CliveS & Claude Opus 5.5
# Date:        07-12-2026
# Version:     1.0

import json
import threading
from types import SimpleNamespace

import pytest

from conftest import load_plugin_module
from test_dispatch import _make_handler, _tool

SCOPES = {"tokens": {"desk-admin-key-4821": {"name": "desk", "scopes": ["read", "write", "admin"]},
                     "quarantined-key-7730": {"name": "q", "scopes": []}}}


def _plugin(tmp_path, scopes=SCOPES):
    module = load_plugin_module()
    plugin = object.__new__(module.Plugin)
    h = _make_handler(tmp_path, scopes_data=scopes, tools={"list_devices": _tool(lambda **kw: "[]")})
    h._sessions_lock = threading.Lock()
    h._sessions = {}
    h._resources = {}
    plugin.mcp_handler = h
    plugin._start_time = 0
    errors = []
    plugin.logger = SimpleNamespace(error=errors.append, warning=lambda *a, **k: None)
    plugin.errors = errors
    return plugin


def _action(key="desk-admin-key-4821", origin=None):
    headers = {"Authorization": f"Bearer {key}"}
    if origin:
        headers["Origin"] = origin
    return SimpleNamespace(props={"headers": headers})


@pytest.mark.parametrize("endpoint", ["handle_health_endpoint", "handle_explorer_endpoint"])
def test_a_page_from_another_site_is_refused(tmp_path, endpoint):
    plugin = _plugin(tmp_path)
    reply = getattr(plugin, endpoint)(_action(origin="https://evil.example"))
    assert reply["status"] == 403 and reply["content"]


@pytest.mark.parametrize("endpoint", ["handle_health_endpoint", "handle_explorer_endpoint"])
def test_no_origin_is_served(tmp_path, endpoint):
    plugin = _plugin(tmp_path)
    assert getattr(plugin, endpoint)(_action())["status"] == 200


def test_the_explorer_refuses_a_key_with_no_scopes(tmp_path):
    plugin = _plugin(tmp_path)
    reply = plugin.handle_explorer_endpoint(_action(key="quarantined-key-7730"))
    assert reply["status"] == 403 and "list_devices" not in reply["content"]


def test_the_explorer_serves_every_key_without_a_scopes_file(tmp_path):
    plugin = _plugin(tmp_path, scopes=None)
    assert plugin.handle_explorer_endpoint(_action(key="anything"))["status"] == 200


def test_an_explorer_fault_shows_no_exception_text(tmp_path):
    plugin = _plugin(tmp_path)

    def boom(endpoint_url=""):
        raise RuntimeError("<script>alert(1)</script> /private/path")
    plugin.mcp_handler.get_tool_explorer_html = boom
    reply = plugin.handle_explorer_endpoint(_action())
    assert reply["status"] == 500
    assert "<script>" not in reply["content"] and "/private/path" not in reply["content"]
    assert "reference" in reply["content"] and "/private/path" in plugin.errors[0]


def test_an_mcp_endpoint_fault_shows_no_exception_text(tmp_path):
    plugin = _plugin(tmp_path)

    def boom(*a, **k):
        raise RuntimeError("/private/path/secret.py line 3")
    plugin.mcp_handler.handle_request = boom
    plugin._note_activity = lambda: None
    reply = plugin.handle_mcp_endpoint(SimpleNamespace(props={
        "incoming_request_method": "POST", "headers": {},
        "request_body": json.dumps({"jsonrpc": "2.0", "id": 4, "method": "ping"})}))
    body = json.loads(reply["content"])
    assert reply["status"] == 500 and body["id"] == 4
    assert "/private/path" not in body["error"]["message"]
    assert "reference" in body["error"]["message"]


# B1: a browser never sends a Bearer header on a page load; IWS admitted it by
# user and password or the local secret. Such a request keeps the pre-3.12.3
# behaviour; only a Bearer that scopes.json gives no scopes is refused.
OWNER_SHAPE = {"default_scopes": [],
               "tokens": {"desk-admin-key-4821": {"name": "desk", "scopes": ["read", "write", "admin"]},
                          "quarantined-key-7730": {"name": "q", "scopes": []},
                          "reader-key-5512": {"name": "r", "scopes": ["read"]}}}


@pytest.mark.parametrize("auth", [None, "Basic dXNlcjpwYXNz", 'Digest username="u", nonce="n"'])
def test_the_explorer_serves_a_browser_with_no_bearer(tmp_path, auth):
    plugin = _plugin(tmp_path, scopes=OWNER_SHAPE)
    headers = {"Authorization": auth} if auth else {}
    reply = plugin.handle_explorer_endpoint(SimpleNamespace(props={"headers": headers}))
    assert reply["status"] == 200 and "list_devices" in reply["content"]


def test_the_explorer_still_refuses_a_bearer_with_no_scopes_under_an_empty_default(tmp_path):
    plugin = _plugin(tmp_path, scopes=OWNER_SHAPE)
    reply = plugin.handle_explorer_endpoint(_action(key="quarantined-key-7730"))
    assert reply["status"] == 403 and "list_devices" not in reply["content"]


def test_the_explorer_serves_a_bearer_with_read(tmp_path):
    plugin = _plugin(tmp_path, scopes=OWNER_SHAPE)
    assert plugin.handle_explorer_endpoint(_action(key="reader-key-5512"))["status"] == 200


def test_a_health_fault_shows_no_exception_text(tmp_path):
    plugin = _plugin(tmp_path)

    def boom(*a, **k):
        raise RuntimeError("/private/path/secret.py line 9")
    plugin.mcp_handler.health_for_caller = boom
    reply = plugin.handle_health_endpoint(_action())
    assert reply["status"] == 500
    assert "/private/path" not in reply["content"] and "reference" in reply["content"]
    assert "/private/path" in plugin.errors[0]
