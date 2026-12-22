#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_proxy_seen.py
# Description: A copy of the go-between script that is out of date is named in
#              Plugin Health and server_info, with where it runs and the cure;
#              a client that has no go-between never is; no key is shown.
# Author:      CliveS & Claude Opus 5.6
# Date:        22-12-2026
# Version:     1.0

import ast
import hashlib
import json
import os
import re
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from conftest import SERVER_PLUGIN
from mcp_server.common import proxy_seen
from mcp_server.common.proxy_seen import PROXY_CHANGED_IN, ProxySeen, version_tuple
from mcp_server.mcp_handler import MCPHandler

KEY = "test-key-that-is-not-real"
TEMPLATE = os.path.join(SERVER_PLUGIN, "indigo_mcp_proxy.py")
JUST_PYTHON = {"accept-encoding": "identity"}


@pytest.fixture
def handler(tmp_path):
    h = MCPHandler(data_provider=MagicMock(), scopes_file=str(tmp_path / "scopes.json"),
                   plugin=SimpleNamespace(pluginVersion="3.16.2"))
    yield h
    h.stop()


def _ask(handler, headers, name="claude-code", method="initialize", id_=1):
    params = ({"protocolVersion": "2025-06-18", "capabilities": {},
               "clientInfo": {"name": name, "version": "1"}} if method == "initialize" else {})
    reply = handler.handle_request("POST", {
        "Accept": "application/json", "Authorization": f"Bearer {KEY}", **headers},
        json.dumps({"jsonrpc": "2.0", "id": id_, "method": method, "params": params}))
    return (reply.get("headers") or {}).get("Mcp-Session-Id")


def _seen(handler):
    return handler.get_health_data()["go_betweens"]


@pytest.mark.parametrize("version,old", [
    ("3.14.9", True), ("2.0", True), ("", True), ("not set", True), ("9" * 400, True),
    (PROXY_CHANGED_IN, False), ("3.16.1", False), ("3.16.2", False), ("4.0.0", False)])
def test_only_a_copy_older_than_the_script_is_out_of_date(handler, version, old):
    _ask(handler, {"X-Claude-Bridge-Proxy": version, "Host": "localhost:8176"})
    (one,) = _seen(handler)
    assert one["out_of_date"] is old and one["client"] == "claude-code"
    assert one["runs_on"] == "this Mac" and ("what_to_do" in one) is old


def test_a_copy_from_before_versions_is_known_by_how_it_asks(handler):
    _ask(handler, {**JUST_PYTHON, "Host": "192.0.2.7:8176"})
    (one,) = _seen(handler)
    assert one["out_of_date"] and one["version"] == "does not say"
    assert "192.0.2.7" in one["runs_on"] and "another Mac" in one["runs_on"]
    assert one["what_to_do"].startswith("Copy indigo_mcp_proxy.py to that Mac again")


@pytest.mark.parametrize("headers", [
    {}, {"User-Agent": "claude-code/2", "Accept-Encoding": "gzip"},
    {"User-Agent": "Python-urllib/3.13", "Accept-Encoding": "identity"}])
def test_a_client_straight_over_http_is_not_called_old(handler, headers):
    _ask(handler, headers)
    assert _seen(handler) == [] and handler.proxy_seen.warnings() == []


def _cross_a_restart(handler):
    """What a script running since before the plugin started sends first."""
    _ask(handler, {**JUST_PYTHON, "Host": "localhost:8176",
                   "Mcp-Session-Id": "session-from-before"}, method="tools/list")


def test_an_old_script_running_across_a_restart_is_named_before_it_signs_in_again(handler):
    _cross_a_restart(handler)
    (one,) = _seen(handler)
    assert one["client"] == "a client that gave no name" and one["out_of_date"]


def test_once_the_client_is_restarted_the_old_script_is_forgotten(handler):
    _cross_a_restart(handler)
    _ask(handler, {**JUST_PYTHON, "Host": "192.0.2.7"}, name="")       # another Mac: its own line
    session = _ask(handler, {"X-Claude-Bridge-Proxy": "3.16.2", **JUST_PYTHON,
                             "Host": "localhost:8176"})
    _ask(handler, {"X-Claude-Bridge-Proxy": "3.16.2", **JUST_PYTHON, "Host": "localhost:8176",
                   "Mcp-Session-Id": session}, method="tools/list")
    assert [(e["client"], e["out_of_date"]) for e in _seen(handler)] == [
        ("claude-code", False), ("a client that gave no name", True)]
    (said,) = handler.proxy_seen.warnings()
    assert "192.0.2.7" in said


@pytest.mark.parametrize("headers,said", [
    ({"X-Claude-Bridge-Proxy": "3.14.0"}, "is out of date (version: 3.14.0)"),
    (JUST_PYTHON, "seems to be out of date (version: does not say)")])
def test_a_copy_that_says_no_version_only_seems_old(handler, headers, said):
    """A program of somebody's own can ask in the same way."""
    _ask(handler, {**headers, "Host": "localhost"})
    assert said in handler.proxy_seen.warnings()[0]


def test_the_cure_fits_who_writes_the_script(tmp_path):
    writes = [True]
    h = MCPHandler(data_provider=MagicMock(), scopes_file=str(tmp_path / "scopes.json"),
                   plugin=SimpleNamespace(pluginVersion="3.16.2",
                                          writes_go_between=lambda: writes[0]))
    try:
        _ask(h, {**JUST_PYTHON, "Host": "localhost:8176"})
        assert _seen(h)[0]["what_to_do"].startswith("Restart the client.")
        writes[0] = False           # Auto-configure unticked while the plugin runs
        cure = _seen(h)[0]["what_to_do"]
        assert "each time it starts" not in cure
        assert "copy indigo_mcp_proxy.py out of the plugin again" in cure
    finally:
        h.stop()


def test_a_plugin_older_than_the_scripts_last_change_does_not_call_its_own_copy_old():
    seen = ProxySeen("3.14.9")
    for version in ("3.14.9", "3.14.8"):
        seen.note({"host": "localhost", proxy_seen.HEADER: version}, KEY, version)
    assert {e["version"]: e["out_of_date"] for e in seen.report()} == {
        "3.14.9": False, "3.14.8": True}


def test_later_requests_keep_the_clients_name_and_newest_version(handler):
    session = _ask(handler, {"X-Claude-Bridge-Proxy": "3.14.0", "Host": "localhost"})
    assert session
    _ask(handler, {"X-Claude-Bridge-Proxy": "3.16.2", "Host": "localhost",
                   "Mcp-Session-Id": session}, method="tools/list")
    (one,) = _seen(handler)
    assert (one["client"], one["version"], one["out_of_date"]) == ("claude-code", "3.16.2", False)


def test_server_info_names_the_old_copy_and_its_cure(handler):
    from mcp_server.toolsets.server import server_info
    good = {"success": True}
    ctx = SimpleNamespace(proxy_seen=handler.proxy_seen, system_tools_handler=MagicMock(),
                          extended_tools_handler=MagicMock())
    for part in (ctx.system_tools_handler, ctx.extended_tools_handler):
        for name in ("get_indigo_paths", "get_reflector_url", "get_reflector_status",
                     "get_web_server_url", "get_latitude_longitude", "calculate_sunrise",
                     "calculate_sunset"):
            getattr(part, name).return_value = good
    _ask(handler, {"X-Claude-Bridge-Proxy": "3.16.2", "Host": "localhost"}, name="up-to-date")
    assert "go_between_warnings" not in server_info(ctx)
    _ask(handler, {**JUST_PYTHON, "Host": "localhost:8176"}, name="old-one")
    (said,) = server_info(ctx)["go_between_warnings"]
    assert "old-one" in said and "this Mac" in said and "Restart the client." in said


def test_no_key_and_no_line_break_gets_into_the_report(handler):
    _ask(handler, {"X-Claude-Bridge-Proxy": "1\n2", "Host": "bad\nhost"}, name="two\nlines")
    text = json.dumps(_seen(handler)) + "".join(handler.proxy_seen.warnings())
    assert KEY not in text and "\\n" not in text and "\n" not in text
    assert hashlib.sha256(KEY.encode()).hexdigest()[:12] not in text


def test_the_list_of_clients_has_a_limit():
    seen = ProxySeen("3.16.0")
    for n in range(proxy_seen.MAX_CLIENTS + 20):
        seen.note({"host": f"host{n}", **JUST_PYTHON}, KEY, "c")
    names = [e["runs_on"] for e in seen.report()]
    assert len(names) == proxy_seen.MAX_CLIENTS
    assert any(f"host{proxy_seen.MAX_CLIENTS + 19}" in n for n in names)


# ── The version the script was last changed in ───────────────────────────────

# What the script does, as a fingerprint: its code with comments, docstrings and
# its own version left out. When this fails the script has changed: put the
# version it ships in into PROXY_CHANGED_IN and the script's PROXY_VERSION,
# then the new fingerprint here.
FINGERPRINT = ("3.16.0", "2b07156fd66b2c7a")


def _fingerprint():
    with open(TEMPLATE, encoding="utf-8") as f:
        tree = ast.parse(f.read())
    for node in ast.walk(tree):
        body = getattr(node, "body", None)
        if (isinstance(body, list) and body and isinstance(body[0], ast.Expr)
                and isinstance(body[0].value, ast.Constant)):
            node.body = body[1:] or [ast.Pass()]
    tree.body = [n for n in tree.body if not (
        isinstance(n, ast.Assign) and getattr(n.targets[0], "id", "") == "PROXY_VERSION")]
    # unparse, not dump: dump's text differs between Python versions.
    return hashlib.sha256(ast.unparse(tree).encode("utf-8")).hexdigest()[:16]


def test_a_changed_script_gets_a_new_version():
    assert (PROXY_CHANGED_IN, _fingerprint()) == FINGERPRINT


def test_the_script_itself_says_the_same_version():
    """A copy taken straight out of the plugin was never stamped."""
    with open(TEMPLATE, encoding="utf-8") as f:
        written = re.search(r'^PROXY_VERSION\s*= "([^"]*)"$', f.read(), re.M)[1]
    assert written == PROXY_CHANGED_IN and version_tuple(written)
