#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_confirm_is_not_read_only.py
# Description: `confirm` carries out the call it confirms (a lock, a garage
#              door), so tools/list must never mark it readOnlyHint, and the
#              stdio proxy, which sends a read-only call a second time after a
#              dropped connection, must never send it twice. Across the whole
#              registry a tool is advertised read-only only if its scope is
#              read and it does not carry out another call.
# Author:      CliveS & Claude Opus 5.5
# Date:        07-12-2026
# Version:     1.0

import importlib.util
import os
from collections import Counter

from conftest import SERVER_PLUGIN
from mcp_server import registry
from test_mcp_conformance import _handler, _tool


def _listed(tmp_path):
    reg = registry.load()
    h = _handler(tmp_path, {name: _tool(lambda **kw: "x") for name in reg})
    return reg, {t["name"]: t for t in h._handle_tools_list(1, {})["result"]["tools"]}


def test_confirm_is_advertised_as_changing_something(tmp_path):
    _, listed = _listed(tmp_path)
    assert listed["confirm"]["annotations"] == {"readOnlyHint": False, "destructiveHint": True}


def test_only_read_scope_tools_that_carry_out_nothing_are_read_only(tmp_path):
    reg, listed = _listed(tmp_path)
    assert registry.CARRIES_OUT_OTHER_CALLS == frozenset({"confirm"})
    for name, spec in reg.items():
        expected = spec.scope == "read" and name != "confirm"
        assert listed[name]["annotations"]["readOnlyHint"] is expected, name


def test_the_tool_counts_are_unchanged():
    reg = registry.load()
    assert len(reg) == 75
    assert Counter(s.scope for s in reg.values()) == {"read": 34, "write": 20, "admin": 21}
    read_only = [n for n, s in reg.items()
                 if s.scope == "read" and n not in registry.CARRIES_OUT_OTHER_CALLS]
    assert len(read_only) == 33


def _proxy():
    spec = importlib.util.spec_from_file_location(
        "cb_proxy_confirm", os.path.join(SERVER_PLUGIN, "indigo_mcp_proxy.py"))
    proxy = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(proxy)
    return proxy


def _call(name):
    return {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
            "params": {"name": name, "arguments": {"token": "t"}}}


def test_the_proxy_never_resends_confirm_after_the_real_tools_list(tmp_path):
    _, listed = _listed(tmp_path)
    proxy = _proxy()
    reply = {"jsonrpc": "2.0", "id": 1, "result": {"tools": list(listed.values())}}
    proxy._note_tool_list({"method": "tools/list"}, [reply])
    assert proxy._repeatable("tools/call", _call("home_status"), False) is True
    assert proxy._repeatable("tools/call", _call("confirm"), False) is False


def test_the_proxy_never_resends_confirm_even_if_an_older_server_says_read_only():
    proxy = _proxy()
    reply = {"jsonrpc": "2.0", "id": 1, "result": {"tools": [
        {"name": "confirm", "annotations": {"readOnlyHint": True}}]}}
    proxy._note_tool_list({"method": "tools/list"}, [reply])
    assert proxy._repeatable("tools/call", _call("confirm"), False) is False
