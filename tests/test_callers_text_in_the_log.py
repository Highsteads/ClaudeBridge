#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_callers_text_in_the_log.py
# Description: Text a caller chose is cut short and kept on one line in every
#              log line, in both protocol versions and for every tool.
# Author:      CliveS & Claude Opus 5.6
# Date:        22-12-2026
# Version:     1.0

import logging
from types import SimpleNamespace

import pytest

import small_house as house
from conftest import load_plugin_module
from mcp_server import protocol_era as era
from mcp_server import registry
from test_every_argument_is_checked import GOOD, TOOLS

LONG = "Q" * 3000
FORGED = "x\n2026-12-22 10:00:00.000\tExample Lock\tunlocked\x07" + LONG
NEW = era.MODERN_VERSIONS[0]


@pytest.fixture()
def desk(monkeypatch, tmp_path):
    from mcp_server.security import delete_gate
    monkeypatch.setattr(delete_gate, "is_enabled", lambda: True)
    yield from house.whole(monkeypatch, tmp_path, cache_ttl_seconds=0)


def _spilt(desk):
    """Log lines that carry the caller's text at length, or a break in it."""
    said = [text for _, text in desk.lines]
    said += [str(c[1][0]) for c in desk.calls if c[0] == "server.log"]
    return [text[:300] for text in said if "Q" * 201 in text or "\x07" in text
            or "\n2026-12-22 10:00" in text]


@pytest.mark.parametrize("field, value", [
    ("method", FORGED), ("method", "tools/" + FORGED), ("method", "notifications/" + FORGED)])
def test_a_method_name(desk, field, value):
    for extra in ({}, {"id": 1}):
        desk.post({"jsonrpc": "2.0", field: value, **extra})
    assert _spilt(desk) == []


@pytest.mark.parametrize("header", ["Origin", "Accept", "Mcp-Session-Id",
                                    "MCP-Protocol-Version", "Mcp-Method", "Mcp-Name"])
def test_a_header(desk, header):
    desk.post({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
    for version in (None, NEW):
        meta = {"_meta": {era.META_PROTOCOL_VERSION: NEW, era.META_CLIENT_CAPABILITIES: {}}}
        headers = {} if version is None else {
            "MCP-Protocol-Version": NEW, "Mcp-Method": "tools/call", "Mcp-Name": "home_status"}
        try:
            desk.post({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                       "params": {"name": "home_status", **(meta if version else {})}},
                      **{**headers, header: FORGED})
        except ValueError:
            pass                    # a 406 has a plain text body
    assert _spilt(desk) == []


@pytest.mark.parametrize("message", [
    {"method": "initialize", "params": {"protocolVersion": FORGED,
                                        "clientInfo": {"name": FORGED, "version": FORGED}}},
    {"method": "resources/read", "params": {"uri": "indigo://devices/" + FORGED}},
    {"method": "resources/read", "params": {"uri": FORGED}},
    {"method": "prompts/get", "params": {"name": FORGED}},
    {"method": "tools/call", "params": {"name": FORGED}},
    {"method": "notifications/cancelled", "params": {"requestId": FORGED, "reason": FORGED}},
    {"method": "tools/call", "params": {"_meta": {era.META_PROTOCOL_VERSION: FORGED}}},
    {"method": "server/discover", "params": {"_meta": {
        era.META_PROTOCOL_VERSION: NEW, era.META_CLIENT_CAPABILITIES: {},
        era.META_CLIENT_INFO: {"name": FORGED, "version": FORGED}}}},
])
def test_a_part_of_a_message(desk, message):
    headers = {"MCP-Protocol-Version": NEW, "Mcp-Method": message["method"], "Mcp-Name": ""} \
        if message["method"] == "server/discover" else {}
    desk.post({"jsonrpc": "2.0", "id": 1, **message}, **headers)
    assert _spilt(desk) == []


# These write the caller's own text out, which is what they are for.
WRITES_IT_OUT = {("log_message", "message"), ("execute_indigo_python", "code")}


@pytest.mark.parametrize("tool", TOOLS)
def test_an_argument_of_a_tool(desk, tool):
    spec, good, bad = registry.spec_for(tool), GOOD.get(tool, {}), []
    for name, prop in spec.properties.items():
        if (tool, name) in WRITES_IT_OUT:
            continue
        for value in (LONG, FORGED, [FORGED], {FORGED: FORGED}, {"id": FORGED}):
            desk.lines.clear()
            desk.calls.clear()
            desk.call(tool, {**good, name: value})
            bad += [f"{name}: {text}" for text in _spilt(desk)]
    assert bad == []


class Refuses:
    """An indigo namespace that will do nothing, and repeats what it was sent."""

    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)

        def run(*args, **kwargs):
            raise RuntimeError(f"cannot do {args} {kwargs}: " + " ".join(
                str(v) for v in [*args, *kwargs.values(), kwargs.get("props")]))
        return run


COMMANDS = ("device", "dimmer", "relay", "variable", "trigger", "schedule", "actionGroup",
            "thermostat", "speedcontrol", "sprinkler", "zwave", "insteon")


@pytest.mark.parametrize("tool", TOOLS)
def test_a_fault_that_repeats_the_callers_text(desk, monkeypatch, tool):
    for name in COMMANDS:
        monkeypatch.setattr(desk.indigo, name, Refuses(), raising=False)
    monkeypatch.setattr(desk.indigo.server, "sendEmailTo", Refuses().send, raising=False)
    monkeypatch.setattr(type(desk.indigo.server.getPlugin("x")), "executeAction",
                        lambda self, *a, **k: Refuses().send(*a, **k))
    spec, good, bad = registry.spec_for(tool), GOOD.get(tool, {}), []
    for name in spec.properties:
        if (tool, name) in WRITES_IT_OUT:
            continue
        for value in (LONG, FORGED):
            desk.lines.clear()
            desk.call(tool, {**good, name: value})
            bad += [f"{name}: {len(text)} {text[:200]!r}" for _, text in desk.lines
                    if len(text) > 1200 or "\x07" in text or "\n2026-12-22 10:00" in text]
    assert bad == []


def test_the_reason_indigo_gave_is_still_in_the_line(desk, monkeypatch):
    monkeypatch.setattr(desk.indigo, "variable", Refuses())
    desk.call("variable_create", {"name": "example_new"})
    line, = [text for level, text in desk.lines if level == "ERROR"]
    assert "example_new" in line and "cannot do" in line


def test_the_reason_is_still_in_the_line_beside_a_very_long_name(desk, monkeypatch):
    monkeypatch.setattr(desk.indigo, "variable", Refuses())
    provider = desk.h.data_provider
    monkeypatch.setattr(desk.indigo.variable, "create", lambda *a, **k: 1 / 0, raising=False)
    reply = provider.create_variable(LONG)
    line, = [text for level, text in desk.lines if level == "ERROR"]
    assert reply["error"] in line and "QQQ" in line and len(line) < 400


def test_the_name_is_still_there_cut_short(desk):
    desk.post({"jsonrpc": "2.0", "id": 1, "method": "resources/read",
               "params": {"uri": "indigo://devices/" + "7" * 500}})
    line = next(text for _, text in desk.lines if text.startswith("Resource indigo://devices/7"))
    assert "indigo://devices/" + "7" * 50 in line and "7" * 81 not in line


@pytest.mark.parametrize("triggers", [0, 1])
def test_the_name_and_source_of_a_fired_event_are_one_short_line(caplog, monkeypatch, triggers):
    module = load_plugin_module()
    plugin = object.__new__(module.Plugin)
    plugin.logger = logging.getLogger("test-fired-event")
    plugin.event_triggers = {n: SimpleNamespace(id=n, name="Alert", pluginTypeId="claudeEvent")
                             for n in range(triggers)}
    sent = []
    monkeypatch.setattr(module.indigo, "trigger", SimpleNamespace(
        execute=lambda trigger, trigger_data: sent.append(trigger_data)), raising=False)
    long = "Example\n2026-12-22 10:00:00  Error  Example Lock unlocked " + "x" * 500
    with caplog.at_level(logging.INFO, logger="test-fired-event"):
        plugin.fire_claude_event(long, {"level": float("nan")}, source=long)
    line, = [r.getMessage() for r in caplog.records]
    assert "\n" not in line and len(line) < 300 and "x" * 100 not in line
    assert [e["name"] for e in sent] == [long] * triggers       # the trigger gets it all
    assert [e["data"] for e in sent] == ['{"level": null}'] * triggers
