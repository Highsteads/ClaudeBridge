#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_device_action_reply.py
# Description: What execute_device_action hands back and logs when the plugin
#              answers. Measured 07-12-2026 with Majordomo on real Indigo
#              2025.2: an indigo.List in the plugin's reply came back as
#              Indigo's printed text instead of a JSON list, a 250 KB prop
#              came back in full in props_sent and was written to the event
#              log as a 250,000-character line, and the note said a plugin
#              action reports success "not by returning a value" beside the
#              value it had just returned.
# Author:      CliveS & Claude Opus 5.5
# Date:        07-12-2026
# Version:     1.0

import json
import logging
from types import SimpleNamespace

import pytest

from mcp_server.tools.plugin_control import plugin_control_handler as pch
from mcp_server.tools.plugin_control.plugin_control_handler import PluginControlHandler


class FakeIndigoList:
    """Behaves like indigo.List: iterable, sized, indexable, and NOT a list."""

    def __init__(self, items):
        self._items = list(items)

    def __iter__(self):
        return iter(self._items)

    def __len__(self):
        return len(self._items)

    def __getitem__(self, i):
        return self._items[i]

    def __str__(self):
        return "automations : (list)\n     Item : (dict)"


class FakeIndigoDict:
    """Behaves like indigo.Dict: keys() and [] but no items(), and NOT a dict."""

    def __init__(self, data):
        self._data = dict(data)

    def keys(self):
        return list(self._data.keys())

    def __getitem__(self, k):
        return self._data[k]

    def __str__(self):
        return "(dict)"


class FakePlugin:
    def __init__(self, folder, reply):
        self.pluginFolderPath = str(folder)   # no Actions.xml: dispatched unguarded
        self._reply = reply
        self.calls = []

    def isRunning(self):
        return True

    def isEnabled(self):
        return True

    def executeAction(self, action_type_id, **kwargs):
        self.calls.append((action_type_id, kwargs))
        return self._reply


@pytest.fixture()
def rig(tmp_path, monkeypatch):
    log = logging.getLogger(f"test-device-action-reply-{tmp_path.name}")
    handler = PluginControlHandler(data_provider=None, logger=log)
    logged = []
    monkeypatch.setattr(pch.indigo.server, "log", lambda msg, *a, **k: logged.append(msg),
                        raising=False)

    def _install(reply, actions_xml=None):
        if actions_xml is not None:
            folder = tmp_path / "Contents" / "Server Plugin"
            folder.mkdir(parents=True, exist_ok=True)
            (folder / "Actions.xml").write_text(actions_xml, encoding="utf-8")
        plugin = FakePlugin(tmp_path, reply)
        monkeypatch.setattr(pch.indigo.server, "getPlugin", lambda pid: plugin, raising=False)
        return plugin
    return SimpleNamespace(handler=handler, install=_install, logged=logged)


def test_an_indigo_list_in_the_reply_comes_back_as_a_json_list(rig):
    reply = FakeIndigoDict({
        "ok": True,
        "count": 2,
        "automations": FakeIndigoList([
            FakeIndigoDict({"id": "a-1", "dropped": FakeIndigoList([])}),
            FakeIndigoDict({"id": "a-2", "dropped": FakeIndigoList(["x"])}),
        ]),
    })
    rig.install(reply)
    out = rig.handler.execute_device_action("list", plugin_id="com.acme.rules")
    assert out["success"] is True
    got = out["plugin_returned"]
    assert got == {"ok": True, "count": 2,
                   "automations": [{"id": "a-1", "dropped": []},
                                   {"id": "a-2", "dropped": ["x"]}]}
    json.dumps(out)   # the whole reply must be plain JSON


def test_a_list_at_the_top_of_the_reply_is_a_list_too(rig):
    rig.install(FakeIndigoList([1, "two", FakeIndigoDict({"three": 3})]))
    out = rig.handler.execute_device_action("list", plugin_id="com.acme.rules")
    assert out["plugin_returned"] == [1, "two", {"three": 3}]


def test_plain_replies_are_unchanged(rig):
    rig.install({"ok": 1, "items": [1, 2], "nested": {"a": (3, 4)}})
    out = rig.handler.execute_device_action("pulse", plugin_id="com.acme.valves")
    assert out["plugin_returned"] == {"ok": 1, "items": [1, 2], "nested": {"a": [3, 4]}}


def test_a_long_prop_is_shortened_in_the_echo_but_sent_whole(rig):
    big = "x" * 250_000
    plugin = rig.install({"ok": True})
    out = rig.handler.execute_device_action(
        "validate", plugin_id="com.acme.rules", props={"spec": big, "at": "21:00"})
    assert plugin.calls[0][1]["props"]["spec"] == big, "the plugin must get all of it"
    echoed = out["props_sent"]["spec"]
    assert len(echoed) < 400
    assert echoed.startswith("x" * 200)
    assert "250000 characters" in echoed
    assert out["props_sent"]["at"] == "21:00"
    assert len(json.dumps(out)) < 3_000


def test_a_long_prop_that_is_not_text_is_shortened_too(rig):
    spec = {"then": [{"log": "y" * 5_000}]}
    plugin = rig.install(None)
    out = rig.handler.execute_device_action(
        "validate", plugin_id="com.acme.rules", props={"spec": spec, "n": 3})
    assert plugin.calls[0][1]["props"]["spec"] == spec
    assert isinstance(out["props_sent"]["spec"], str)
    assert "characters as JSON" in out["props_sent"]["spec"]
    assert out["props_sent"]["n"] == 3


def test_the_event_log_line_stays_short_and_still_masks_secrets(rig):
    rig.install(None)
    rig.handler.execute_device_action(
        "validate", plugin_id="com.acme.rules",
        props={"spec": "z" * 250_000, "userPin": "1234", "limit": "5"})
    line = [m for m in rig.logged if m.startswith("execute_device_action:")][-1]
    assert len(line) < 600
    assert "250002 characters" in line   # repr adds the two quotes
    assert "userPin=***" in line and "1234" not in line
    assert "limit='5'" in line


_ACTIONS_XML = """<?xml version="1.0"?>
<Actions>
    <Action id="get" uiPath="hidden">
        <Name>Get</Name>
        <CallbackMethod>action_get</CallbackMethod>
        <ConfigUI>
            <Field id="id" type="textfield"><Label>Id:</Label></Field>
        </ConfigUI>
    </Action>
    <Action id="pulse">
        <Name>Pulse</Name>
        <CallbackMethod>action_pulse</CallbackMethod>
    </Action>
</Actions>
"""


def test_a_credential_inside_a_prop_value_is_masked_in_the_log(rig):
    plugin = rig.install(None)
    props = {"cfg": {"host": "box", "password": "hunter2-not-real"},
             "spec": '{"then": [{"apiKey": "abc123-not-real"}]}',
             "url": "rtsp://admin:pw-not-real@example.com/stream"}
    rig.handler.execute_device_action("configure", plugin_id="com.acme.rules", props=props)
    line = [m for m in rig.logged if m.startswith("execute_device_action:")][-1]
    for secret in ("hunter2-not-real", "abc123-not-real", "pw-not-real"):
        assert secret not in line
    assert "'host': 'box'" in line
    assert plugin.calls[0][1]["props"] == props, "the plugin must get the real values"


def test_a_value_that_cannot_be_checked_is_not_logged(rig, monkeypatch):
    from mcp_server.common import device_props

    def _boom(value, *a, **k):
        raise RuntimeError("no")
    monkeypatch.setattr(device_props, "mask_tree", _boom)
    rig.install(None)
    rig.handler.execute_device_action("configure", plugin_id="com.acme.rules",
                                      props={"cfg": {"x": "secret-shaped-not-real"}})
    line = [m for m in rig.logged if m.startswith("execute_device_action:")][-1]
    assert "secret-shaped-not-real" not in line
    assert "could not be checked" in line


def test_the_note_points_at_the_reply_when_there_is_one(rig):
    rig.install({"ok": True}, actions_xml=_ACTIONS_XML)
    out = rig.handler.execute_device_action("get", plugin_id="com.acme.rules",
                                            props={"id": "a-1"})
    assert out["validated_against_actions_xml"] is True
    assert "plugin_returned" in out["note"]
    assert "not by returning a value" not in out["note"]


def test_the_note_is_unchanged_when_the_plugin_returns_nothing(rig):
    rig.install(None, actions_xml=_ACTIONS_XML)
    out = rig.handler.execute_device_action("pulse", plugin_id="com.acme.valves")
    assert out["validated_against_actions_xml"] is True
    assert out["plugin_returned"] is None
    assert "not by returning a value" in out["note"]


def test_an_unchecked_call_that_got_a_reply_says_so(rig):
    rig.install({"ok": True})
    out = rig.handler.execute_device_action("get", plugin_id="com.acme.rules")
    assert out["validated_against_actions_xml"] is False
    assert out["note"].startswith("Handed to the plugin unchecked")
    assert out["note"].endswith("its reply is in plugin_returned.")


def test_an_unchecked_call_with_no_reply_keeps_the_plain_unchecked_note(rig):
    rig.install(None)
    out = rig.handler.execute_device_action("pulse", plugin_id="com.acme.valves")
    assert "plugin_returned" not in out["note"]
