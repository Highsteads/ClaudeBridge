#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_known_secrets_in_replies.py
# Description: A read-only key never sees a known secret that an error quotes:
#              one a plugin raised as it started, a device's own error text, or
#              the line of a page that will not parse.
# Author:      CliveS & Claude Opus 5.6
# Date:        22-12-2026
# Version:     1.0

import json
import logging
import sys
from types import SimpleNamespace

import pytest

from conftest import DISPATCH_KEY, dispatch_tool
from mcp_server.security import ScopeManager
from mcp_server.security.secret_redactor import SecretRedactor
from mcp_server.tools.home_status import home_status_handler as hs
from test_plugin_restarts import (PID, STARTED, STARTING, STOPPED,  # noqa: F401 (house)
                                  STOPPING, house)

KEY = "zq7-made-up-value-19"


@pytest.fixture
def reader(tmp_path):
    """reader(tool, args, **handlers) -> (what a read-only key gets, what an
    admin key gets), as text. The key is the only known secret."""
    keys = tmp_path / "read-only-scopes.json"
    keys.write_text(json.dumps({"tokens": {DISPATCH_KEY: {"name": "phone", "scopes": ["read"]}}}),
                    encoding="utf-8")
    keys.chmod(0o600)
    known = SimpleNamespace(load=lambda: {KEY: "WIDGET_API_KEY"})

    def ask(tool, args, **handlers):
        return tuple(json.dumps(dispatch_tool(tmp_path, tool, args, _secret_redactor=known,
                                              **handlers, **more))
                     for more in ({"scope_manager": ScopeManager(
                         scopes_file=str(keys), logger=logging.getLogger("t"))}, {}))
    return ask


def test_an_error_a_plugin_raised_as_it_started(house, reader):  # noqa: F811
    house.bundle("Widget", PID, "Widget", "1.1")
    house.restart(STOPPING + STOPPED + STARTING + STARTED + [
        "Widget Error\tError in plugin execution startup:\n\nTraceback (most recent call last):\n"
        f"  File \"plugin.py\", line 9, in startup\ntype: 401 for https://x.example/?api_key={KEY}"])
    phone, desk = reader("get_plugin_status", {"plugin_id": PID},
                         plugin_control_handler=house.handler)
    assert "401 for https://x.example/" in phone and KEY not in phone
    assert KEY in desk


def test_a_devices_own_error_text(reader, monkeypatch):
    class SensorDevice(SimpleNamespace):
        pass
    hub = SensorDevice(id=5, name="Hub", enabled=True, pluginId="com.example.hub", states={},
                       deviceTypeId="hub", subType="", globalProps={}, pluginProps={},
                       ownerProps={}, batteryLevel=None, folderId=0, onState=False,
                       errorState=f"no reply from https://hub.example/{KEY}/1")
    monkeypatch.setattr(hs, "indigo", SimpleNamespace(
        devices={5: hub}, variables={}, triggers={}, schedules={}, actionGroups={},
        server=SimpleNamespace(version="2025.2", apiVersion="3.8")), raising=False)
    handler = hs.HomeStatusHandler(None, logger=logging.getLogger("t"))
    phone, desk = reader("home_status", {"include_devices": True}, home_status_handler=handler)
    assert "no reply from" in phone and KEY not in phone
    assert KEY in desk


def test_a_line_of_a_page_that_will_not_parse(reader):
    line = {"success": True, "html": {"problems": [f'fetch("/x?key={KEY}" is not closed']}}
    checks = SimpleNamespace(plugin_node_check_html=lambda name: line)
    phone, desk = reader("plugin_check", {"plugin_name": "Widget", "checks": ["html"]},
                         plugin_dev_tools_handler=checks)
    assert "is not closed" in phone and KEY not in phone
    assert KEY in desk


def test_a_password_kept_only_in_the_plugins_own_settings(tmp_path, monkeypatch):
    monkeypatch.setattr(sys.modules["indigo"], "server", SimpleNamespace(
        getInstallFolderPath=lambda: str(tmp_path / "Indigo 2025.2")))
    keys = tmp_path / "read-only-scopes.json"
    keys.write_text(json.dumps({"tokens": {DISPATCH_KEY: {"name": "phone",
                                                          "scopes": ["read"]}}}),
                    encoding="utf-8")
    keys.chmod(0o600)
    line = {"success": True, "html": {"problems": [f"sent {KEY} and was refused"]}}
    said = json.dumps(dispatch_tool(
        tmp_path, "plugin_check", {"plugin_name": "Widget", "checks": ["html"]},
        plugin_dev_tools_handler=SimpleNamespace(plugin_node_check_html=lambda name: line),
        plugin=SimpleNamespace(pluginPrefs={"widget_password": KEY}), _secret_redactor=None,
        scope_manager=ScopeManager(scopes_file=str(keys), logger=logging.getLogger("t"))))
    assert "and was refused" in said and KEY not in said


def test_a_password_held_inside_a_setting_of_the_plugins_own():
    held = {"widget_password": {"front": [KEY]}}
    redactor = SecretRedactor(secrets_py_path=None, iws_secrets_path=None,
                              extra_values=lambda: held)
    assert redactor.load() == {KEY: "widget_password"}
