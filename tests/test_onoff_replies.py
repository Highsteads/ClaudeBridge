#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_onoff_replies.py
# Description: Deep review batch D, finding 127. An on/off reply says whether
#              the device read back the state asked for, and a disabled device
#              or a device whose plugin is stopped is refused before anything
#              is sent, rather than "sent" into nothing.
# Author:      CliveS & Claude Opus 5.5
# Date:        07-12-2026
# Version:     1.0

import logging
import sys
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from mcp_server.adapters.indigo_data_provider import IndigoDataProvider


def _dev(on=False, **extra):
    base = dict(id=52731904, name="Porch Lamp", onState=on, enabled=True, pluginId="")
    base.update(extra)
    return SimpleNamespace(**base)


def _provider(monkeypatch, dev, follows=True, plugin=None):
    ind = sys.modules["indigo"]
    devices = {dev.id: dev}
    monkeypatch.setattr(ind, "devices", devices, raising=False)

    def _set(state):
        def _cmd(did, delay=0, duration=0):
            if follows:
                devices[did].onState = state
        return _cmd

    device_ns = MagicMock()
    device_ns.turnOn.side_effect = _set(True)
    device_ns.turnOff.side_effect = _set(False)
    monkeypatch.setattr(ind, "device", device_ns, raising=False)
    server = MagicMock()
    server.getPlugin.return_value = plugin
    monkeypatch.setattr(ind, "server", server, raising=False)
    p = object.__new__(IndigoDataProvider)
    p.logger = logging.getLogger("test-onoff")
    p.CONFIRM_TIMEOUT_S = 0.1
    return p, device_ns


def test_a_device_that_follows_is_confirmed(monkeypatch):
    p, _ = _provider(monkeypatch, _dev(on=False))
    reply = p.turn_on_device(52731904)
    assert reply["success"] is True
    assert reply["confirmed"] is True and reply["changed"] is True
    assert reply["current"] is True and reply["requested"] is True


def test_a_device_that_does_not_follow_says_not_yet_confirmed(monkeypatch):
    p, _ = _provider(monkeypatch, _dev(on=True), follows=False)
    reply = p.turn_off_device(52731904)
    assert reply["confirmed"] is False and reply["changed"] is False
    assert "not yet confirmed" in reply["note"]


def test_a_disabled_device_is_refused_and_nothing_is_sent(monkeypatch):
    p, device_ns = _provider(monkeypatch, _dev(enabled=False))
    reply = p.turn_on_device(52731904)
    assert reply["success"] is False
    assert "disabled" in reply["error"]
    device_ns.turnOn.assert_not_called()


@pytest.mark.parametrize("enabled,running,word", [(False, False, "not enabled"),
                                                  (True, False, "not running")])
def test_a_device_whose_plugin_is_stopped_is_refused(monkeypatch, enabled, running, word):
    plugin = SimpleNamespace(isEnabled=lambda: enabled, isRunning=lambda: running)
    p, device_ns = _provider(monkeypatch, _dev(pluginId="com.example.lamps"), plugin=plugin)
    reply = p.turn_off_device(52731904)
    assert reply["success"] is False
    assert word in reply["error"]
    device_ns.turnOff.assert_not_called()


def test_a_plugin_lookup_that_fails_lets_the_command_go(monkeypatch):
    p, device_ns = _provider(monkeypatch, _dev(pluginId="com.example.lamps"))
    sys.modules["indigo"].server.getPlugin.side_effect = RuntimeError("no such plugin")
    reply = p.turn_on_device(52731904)
    device_ns.turnOn.assert_called_once()
    assert reply["confirmed"] is True


def test_a_duration_note_keeps_the_confirmation_note(monkeypatch):
    p, _ = _provider(monkeypatch, _dev(on=False), follows=False)
    reply = p.turn_on_device(52731904, duration=60)
    assert "not yet confirmed" in reply["note"] and "Auto-off" in reply["note"]
