#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_provider_delete_gate.py
# Description: A tool another plugin supplies through mcp-manifest.json can say
#              "destructive": true, and then passes Claude Bridge's delete gate
#              (confirm=true AND the delete setting) exactly as a built-in
#              delete does. A provider tool that does not say so is not gated.
# Author:      CliveS & Claude Opus 5.5
# Date:        07-12-2026
# Version:     1.0

import json

import pytest

from mcp_server import runtime_config
from mcp_server.external_tools import ManifestError, parse_manifest
from mcp_server.security import delete_gate
from mcp_server.security import scope_manager as sm
from test_external_tools import PID, FakePlugin, _bundle, _handler, _text

REMOVE = {"name": "remove_widget", "description": "Remove a widget for good.", "write": True,
          "destructive": True,
          "inputSchema": {"type": "object", "properties": {"widget": {"type": "string"}},
                          "required": ["widget"]}}


@pytest.fixture(autouse=True)
def restore():
    before = runtime_config.get("allow_destructive_delete")
    yield
    runtime_config.configure(allow_destructive_delete=before)
    names = ["widgets_get_status", "widgets_set_mode", "widgets_remove_widget"]
    sm.unregister_dynamic_scopes(names)
    delete_gate.unregister_dynamic_destructive(names)


def _manifest_text(tool=REMOVE):
    m = json.loads(_text())
    m["tools"].append(dict(tool))
    return json.dumps(m)


def test_the_manifest_reads_destructive():
    m = parse_manifest(_manifest_text(), PID)
    assert [t.destructive for t in m.tools] == [False, False, True]


@pytest.mark.parametrize("change, needle", [
    ({"destructive": "yes"}, "destructive must be true or false"),
    ({"write": False}, "must also be a write tool"),
    ({"inputSchema": {"type": "object", "properties": {"confirm": {"type": "boolean"}}}},
     "must not declare one"),
])
def test_a_bad_destructive_declaration_is_refused(change, needle):
    with pytest.raises(ManifestError, match=needle):
        parse_manifest(_manifest_text(dict(REMOVE, **change)), PID)


def _wired(tmp_path):
    plugin = FakePlugin(reply=json.dumps({"status": "ok", "result": "removed"}))
    h = _handler(tmp_path, get_plugin=lambda pid: plugin)
    h.refresh_external_tools(plugin_list=[_bundle(tmp_path, PID, _manifest_text())])
    return h, plugin


def _call(h, args):
    return h._handle_tools_call(1, {"name": "widgets_remove_widget", "arguments": args},
                                headers={"authorization": "Bearer t"})


def test_a_destructive_provider_tool_is_refused_without_confirm_and_the_setting(tmp_path):
    h, plugin = _wired(tmp_path)
    runtime_config.configure(allow_destructive_delete=False)
    for args in ({"widget": "w1"}, {"widget": "w1", "confirm": True}):
        resp = _call(h, args)
        assert resp["error"]["code"] == -32099 and "deletion is disabled" in resp["error"]["message"]
    runtime_config.configure(allow_destructive_delete=True)
    resp = _call(h, {"widget": "w1"})
    assert resp["error"]["code"] == -32099 and "confirm=true" in resp["error"]["message"]
    assert plugin.calls == []


def test_with_both_it_runs_and_confirm_is_not_passed_on(tmp_path):
    h, plugin = _wired(tmp_path)
    runtime_config.configure(allow_destructive_delete=True)
    resp = _call(h, {"widget": "w1", "confirm": True})
    assert "error" not in resp and not resp["result"].get("isError")
    assert json.loads(plugin.calls[-1][1]["arguments"]) == {"widget": "w1"}


def test_the_listed_tool_carries_the_confirm_argument_and_the_wording(tmp_path):
    h, _ = _wired(tmp_path)
    listed = {t["name"]: t for t in h._handle_tools_list(1, {})["result"]["tools"]}
    tool = listed["widgets_remove_widget"]
    assert tool["inputSchema"]["properties"]["confirm"]["type"] == "boolean"
    assert delete_gate.CONFIRM_DESCRIPTION_SUFFIX.strip() in tool["description"]
    assert tool["annotations"]["destructiveHint"] is True
    assert listed["widgets_set_mode"]["annotations"]["destructiveHint"] is False


def test_a_provider_tool_that_does_not_declare_it_is_not_gated(tmp_path):
    h, plugin = _wired(tmp_path)
    runtime_config.configure(allow_destructive_delete=False)
    resp = h._handle_tools_call(2, {"name": "widgets_set_mode", "arguments": {"mode": "auto"}},
                                headers={"authorization": "Bearer t"})
    assert resp["result"]["isError"] is False
    assert not delete_gate.is_gated("widgets_set_mode")
