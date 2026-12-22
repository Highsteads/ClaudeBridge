#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_provider_tool_rules.py
# Description: Tools other plugins provide: a schema that could never be called
#              is refused when it is read, an allowed null and an untyped value
#              arrive as sent, a write clears the cached answers, both gates
#              together run a call once, and a plugin still busy with one call
#              is sent no other, whichever way it is asked.
# Author:      CliveS & Claude Opus 5.6
# Date:        22-12-2026
# Version:     1.0

import json
import logging
import threading
import time

import pytest

from conftest import refusal_of
from mcp_server import runtime_config
from mcp_server.common import stuck_actions
from mcp_server.common.tool_cache import ToolCache
from mcp_server.external_tools import (WRITE_GATE_MESSAGE, ManifestError, discover_manifests,
                                       parse_manifest)
from mcp_server.external_tools import dispatch
from mcp_server.external_tools.dispatch import invoke_provider_tool
from mcp_server.security import confirm_gate, delete_gate
from mcp_server.tools.plugin_control import plugin_control_handler as pch
from test_external_tools import MANIFEST, PID, FakePlugin, _bundle, _handler

_LOG = logging.getLogger("test-provider-tool-rules")


def _manifest(schema=None, **tool):
    m = json.loads(json.dumps(MANIFEST))
    m["tools"] = [{"name": "act", "description": "Act.", "write": True,
                   "inputSchema": schema or {"type": "object", "properties": {}}, **tool}]
    return json.dumps(m)


def _schema(properties, required=()):
    return {"type": "object", "properties": properties, "required": list(required)}


# ── the manifest ─────────────────────────────────────────────────────────────

@pytest.mark.parametrize("schema, more, words", [
    (_schema({"a": {"type": "string"}}, ["b"]), {}, "could never be called"),
    (_schema({}, ["b"]), {"destructive": True}, "could never be called"),
    (_schema({}, ["confirm"]), {"destructive": True}, "could never be called"),
    (_schema({"a": {"type": "text"}}), {}, "properties.a has the type 'text'"),
    (_schema({"a": {"type": []}}), {}, "has the type"),
    (_schema({"a": {"type": None}}), {}, "has the type"),
    (_schema({"a": {"type": ["string", "any"]}}), {}, "has the type"),
    (_schema({"a": {"enum": []}}), {}, "enum"),
    (_schema({"a": {"enum": "on"}}), {}, "enum"),
    (_schema({"a": {"anyOf": {"type": "string"}}}), {}, "anyOf"),
    (_schema({"a": {"oneOf": ["string"]}}), {}, "inside oneOf"),
    (_schema({"a": {"type": "array", "items": {"type": "str"}}}), {}, "inside items"),
])
def test_a_schema_no_call_could_meet_is_refused_when_it_is_read(schema, more, words):
    with pytest.raises(ManifestError, match=words):
        parse_manifest(_manifest(schema, **more), PID)


@pytest.mark.parametrize("schema", [
    _schema({"a": {}, "b": {"type": ["integer", "null"]}, "c": {"enum": ["x", None]},
             "d": {"anyOf": [{"type": "string"}, {"type": "null"}]},
             "e": {"type": "array", "items": {"type": "object"}}, "f": {"const": 3}}, ["a", "b"]),
    _schema({}, ["b"]),                  # declares nothing, so it gets whatever is sent
    {"type": "object"},
])
def test_a_usable_schema_is_taken(schema):
    assert parse_manifest(_manifest(schema), PID).tools[0].input_schema == schema


@pytest.mark.parametrize("change", [{"name": "act\n"}, {}])
def test_a_name_with_a_line_break_at_its_end_is_refused(change):
    text = json.loads(_manifest(**change))
    if not change:
        text["tool_prefix"] = "widgets\n"
    with pytest.raises(ManifestError, match="invalid"):
        parse_manifest(json.dumps(text), PID)


def test_one_tool_that_cannot_be_used_does_not_take_the_others_with_it(tmp_path, caplog):
    both = json.loads(_manifest(_schema({"level": {"type": "bool"}})))
    both["tools"].append({**both["tools"][0], "name": "look", "inputSchema": _schema({})})
    with caplog.at_level(logging.WARNING):
        (found,) = discover_manifests(plugin_list=[_bundle(tmp_path, PID, json.dumps(both))],
                                      self_plugin_id="x", logger=_LOG)
    assert [t.name for t in found.tools] == ["look"]
    (said,) = [r.getMessage() for r in caplog.records]
    assert "act: its inputSchema.properties.level has the type 'bool'" in said
    assert "mcp" in said.lower() and "Ignoring" not in said


def test_the_reason_is_in_the_log(tmp_path, caplog):
    bad = _bundle(tmp_path, PID, _manifest(_schema({"a": {"type": "string"}}, ["b"])))
    with caplog.at_level(logging.WARNING):
        assert discover_manifests(plugin_list=[bad], self_plugin_id="x", logger=_LOG) == []
    assert any("could never be called" in r.getMessage() for r in caplog.records)


# ── through the dispatcher ───────────────────────────────────────────────────

class Rig:
    def __init__(self, tmp_path, schema=None, reply=None, **tool):
        self.plugin = FakePlugin(reply=json.dumps(reply or {"status": "ok", "result": 1}))
        self.h = _handler(tmp_path, get_plugin=lambda pid: self.plugin)
        self.h.tool_cache = ToolCache(default_ttl=600, logger=_LOG)
        self.writes = True
        self.h._external_writes_allowed = lambda: self.writes
        self.h.external_tools.write_gate_supplier = lambda: self.writes
        self.h._tools["confirm"] = {"inputSchema": {"type": "object"}, "function": None}
        self.h.refresh_external_tools(
            plugin_list=[_bundle(tmp_path, PID, _manifest(schema, **tool))])

    def call(self, tool="widgets_act", /, **args):
        return self.h._handle_tools_call(1, {"name": tool, "arguments": args},
                                         headers={"authorization": "Bearer t"})

    def got(self):
        return [json.loads(props["arguments"]) for _, props in self.plugin.calls]


@pytest.fixture
def rig(tmp_path):
    made = []
    before = runtime_config.get(delete_gate.PREFERENCE_KEY)

    def make(*args, **kw):
        made.append(Rig(tmp_path, *args, **kw))
        return made[-1]
    yield make
    runtime_config.configure(**{delete_gate.PREFERENCE_KEY: before})
    for r in made:
        r.h.refresh_external_tools(plugin_list=[])


def _payload(reply):
    return json.loads(reply["result"]["content"][0]["text"])


def test_an_allowed_null_is_passed_on_and_any_other_is_not_given(rig):
    r = rig(_schema({"limit": {"type": ["integer", "null"]}, "name": {"type": "string"},
                     "mode": {"anyOf": [{"type": "string"}, {"type": "null"}]},
                     "level": {"enum": [1, None]}, "free": {}}, ["limit"]))
    r.call(limit=None, name=None, mode=None, level=None, free=None)
    assert r.got() == [{"limit": None, "mode": None, "level": None}]
    r2 = r.call(name="x")
    assert "limit" in refusal_of(r2) and len(r.plugin.calls) == 1


def test_a_null_for_a_needed_argument_that_does_not_take_one_is_still_refused(rig):
    r = rig(_schema({"name": {"type": "string"}}, ["name"]))
    assert "cannot be null" in refusal_of(r.call(name=None)) and r.plugin.calls == []


@pytest.mark.parametrize("text", ["42", "21.50", '{"a": 1}', "[1]", "true"])
def test_text_stays_text_where_the_schema_names_no_type(rig, text):
    r = rig(_schema({"code": {"description": "a code"}, "count": {"type": "number"}}))
    r.call(code=text, count="21.50")
    assert r.got() == [{"code": text, "count": 21.5}]


@pytest.mark.parametrize("reply", [{"status": "ok"}, {"status": "error", "error": {}}])
def test_a_write_clears_the_cached_answers_however_it_ended(rig, reply):
    r = rig(reply=reply)
    r.h.tool_cache.get_or_compute("list_devices", {}, lambda: "old")
    assert r.h.tool_cache.stats()["entries"] == 1
    r.call()
    assert r.h.tool_cache.stats()["entries"] == 0


def test_a_read_leaves_the_cached_answers(rig):
    r = rig(write=False)
    r.h.tool_cache.get_or_compute("list_devices", {}, lambda: "old")
    r.call()
    assert r.plugin.calls and r.h.tool_cache.stats()["entries"] == 1


def test_destructive_and_confirm_together_run_once_after_both(rig):
    r = rig(_schema({"a": {"type": "string"}}), destructive=True, confirm=True)
    runtime_config.configure(**{delete_gate.PREFERENCE_KEY: True})
    assert confirm_gate.is_enabled()
    assert "confirm=true" in r.call(a="x")["error"]["message"]            # the first gate
    held = _payload(r.call(a="x", confirm=True))                          # the second
    assert r.plugin.calls == []
    done = r.call("confirm", token=held["token"])
    assert _payload(done)["success"] is True and r.got() == [{"a": "x"}]
    assert _payload(r.call("confirm", token=held["token"]))["success"] is False
    assert len(r.plugin.calls) == 1
    # The first gate still judges the call when it is confirmed.
    held = _payload(r.call(a="x", confirm=True))
    runtime_config.configure(**{delete_gate.PREFERENCE_KEY: False})
    assert "deletion is disabled" in r.call("confirm", token=held["token"])["error"]["message"]
    assert len(r.plugin.calls) == 1


@pytest.mark.parametrize("tool", [{"confirm": True}, {"destructive": True}, {}])
def test_a_write_that_is_switched_off_asks_nobody_first(rig, tool):
    r = rig(**tool)
    r.writes = False
    reply = r.call()
    assert reply["result"]["isError"] is True
    assert _payload(reply)["error"] == WRITE_GATE_MESSAGE and "token" not in _payload(reply)
    assert r.plugin.calls == []


# ── a plugin that does not answer ────────────────────────────────────────────

class Hung:
    pluginFolderPath, pluginDisplayName = "/x/Widgets.indigoPlugin", "Widgets"

    def __init__(self):
        self.release, self.calls = threading.Event(), 0

    def isInstalled(self):
        return True

    isEnabled = isRunning = isInstalled

    def executeAction(self, *args, **kw):
        self.calls += 1
        self.release.wait(10)
        raise RuntimeError("valve jammed")


def _wait_for(done):
    deadline = time.monotonic() + 5
    while not done() and time.monotonic() < deadline:
        time.sleep(0.01)
    assert done()


@pytest.fixture
def hung(monkeypatch):
    plugin, logged = Hung(), []
    monkeypatch.setattr(stuck_actions, "GRACE_SECONDS", 0.05)
    monkeypatch.setattr(pch.indigo.server, "getPlugin", lambda pid: plugin, raising=False)
    monkeypatch.setattr(pch.indigo.server, "log",
                        lambda text, **kw: logged.append((text, kw.get("level"))), raising=False)
    handler = pch.PluginControlHandler(data_provider=None, logger=_LOG)
    handler.ACTION_DEADLINE_SECONDS, handler.STUCK_GRACE_SECONDS = 0.05, 0.05
    ways = {
        "tool": lambda: invoke_provider_tool(PID, "mcp_tool_invoke", "act", "Widgets", {}, 60,
                                             logger=_LOG, get_plugin=lambda pid: plugin,
                                             max_wait_seconds=0.05),
        "action": lambda: handler.execute_device_action("open_valve", plugin_id=PID)}
    yield plugin, ways, logged
    plugin.release.set()


@pytest.mark.parametrize("first", ["tool", "action"])
@pytest.mark.parametrize("second", ["tool", "action"])
def test_a_plugin_busy_with_one_call_is_sent_no_other(hung, first, second):
    plugin, ways, logged = hung
    began = ways[first]()
    assert began["status"] == "running" and "change_log" in (began.get("note") or began["error"])
    before = threading.active_count()
    for _ in range(3):
        refused = ways[second]()
        assert refused["success"] is False and "still busy" in refused["error"]
        assert began["call_id"] in refused["error"]
    assert plugin.calls == 1 and threading.active_count() == before
    plugin.release.set()
    _wait_for(lambda: any("FAILED: valve jammed" in text and level == logging.WARNING
                          for text, level in logged))
    assert stuck_actions.current(PID, _LOG) is None
    ways[second]()
    assert plugin.calls == 2


def test_the_end_is_logged_even_outside_indigo(monkeypatch, caplog):
    def none(*args, **kw):
        raise ImportError("indigo")
    monkeypatch.setattr(stuck_actions, "server_log", none)
    with caplog.at_level(logging.INFO):
        dispatch._log_late_outcome({"value": '{"status": "ok"}'}, PID, "Widgets: act", 30, _LOG)
    assert any("succeeded" in r.getMessage() for r in caplog.records)


def test_a_later_call_s_record_is_not_cleared_by_an_earlier_one(monkeypatch):
    stuck_actions.mark(PID, "one", "act-1", time.monotonic() - 700)
    assert stuck_actions.current(PID, _LOG) is None                       # ten minutes are up
    stuck_actions.mark(PID, "two", "act-2", time.monotonic())
    stuck_actions.ended(PID, "act-1")
    assert stuck_actions.current(PID, _LOG)["label"] == "two"
