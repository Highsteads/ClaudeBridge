#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_delete_dependants.py
# Description: Deep review batch D, finding 35. Deleting a device or a device
#              folder takes with it the triggers that watch it (and, measured
#              under Indigo 2025.2, automations that act on it). The refusal
#              for want of confirm names the watching triggers, and the reply
#              after a delete lists every automation that is gone.
# Author:      CliveS & Claude Opus 5.5
# Date:        07-12-2026
# Version:     1.0

import logging
from unittest.mock import MagicMock

import pytest

from conftest import dispatch_tool
from mcp_server import runtime_config

from measured_indigo import MeasuredHouse

LAMP, PLUG = 52731904, 52731905
WATCH, OTHER, SCHED, GROUP = 48213371, 48213372, 61120937, 81234567


@pytest.fixture
def house(monkeypatch):
    before = runtime_config.get("allow_destructive_delete")
    h = MeasuredHouse({"device": [(7001, "Porch")]})
    h.add("device", LAMP, "Porch Lamp", folderId=7001)
    h.add("device", PLUG, "Desk Plug", folderId=7001)
    h.add("trigger", WATCH, "Porch Lamp On", deviceId=LAMP)
    h.add("trigger", OTHER, "Hall Motion", deviceId=91234560)
    h.add("schedule", SCHED, "Porch At Dusk")
    h.add("action_group", GROUP, "All Off")
    h.uses.append((("schedule", SCHED), ("device", LAMP)))
    yield h.install(monkeypatch)
    runtime_config.configure(allow_destructive_delete=before)


def _ctx():
    from mcp_server.tools.extended_tools.extended_tools_handler import ExtendedToolsHandler
    from mcp_server.tools.system_tools.system_tools_handler import SystemToolsHandler
    log = logging.getLogger("test-delete-dependants")
    return {"extended_tools_handler": ExtendedToolsHandler(MagicMock(), log),
            "system_tools_handler": SystemToolsHandler(MagicMock(), log)}


def test_the_refusal_names_the_triggers_that_would_go(house, tmp_path):
    runtime_config.configure(allow_destructive_delete=True)
    err = dispatch_tool(tmp_path, "delete_device", {"device_id": LAMP}, **_ctx())
    assert err["code"] == -32099
    assert "Porch Lamp On" in err["message"] and str(WATCH) in err["message"]
    assert "Hall Motion" not in err["message"]
    assert house.calls == []


def test_the_reply_lists_what_went_with_the_device(house, tmp_path):
    runtime_config.configure(allow_destructive_delete=True)
    reply = dispatch_tool(tmp_path, "delete_device", {"device_id": LAMP, "confirm": True},
                          **_ctx())
    assert reply["success"] is True
    gone = {(g["kind"], g["id"]) for g in reply["also_deleted"]}
    assert gone == {("trigger", WATCH), ("schedule", SCHED)}
    assert "cannot be undone" in reply["also_deleted_note"]


def test_a_device_nothing_watches_reports_an_empty_list(house, tmp_path):
    runtime_config.configure(allow_destructive_delete=True)
    reply = dispatch_tool(tmp_path, "delete_device", {"device_id": PLUG, "confirm": True},
                          **_ctx())
    assert reply["success"] is True
    assert reply["also_deleted"] == []


def test_a_device_folder_refusal_names_its_devices_triggers(house, tmp_path):
    runtime_config.configure(allow_destructive_delete=False)
    err = dispatch_tool(tmp_path, "delete_folder",
                        {"kind": "device", "folder": "Porch", "delete_children": True,
                         "confirm": True}, **_ctx())
    assert err["code"] == -32099
    assert "Porch Lamp On" in err["message"]
