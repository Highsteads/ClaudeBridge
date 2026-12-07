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
import sys
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from conftest import dispatch_tool
from mcp_server import runtime_config

LAMP, PLUG = 52731904, 52731905
WATCH, OTHER, SCHED, GROUP = 48213371, 48213372, 61120937, 81234567


class _Coll(dict):
    def iter(self):
        return iter(self.values())


@pytest.fixture
def house(monkeypatch):
    before = runtime_config.get("allow_destructive_delete")
    mod = sys.modules["indigo"]
    devices = _Coll({LAMP: SimpleNamespace(id=LAMP, name="Porch Lamp", folderId=7001),
                     PLUG: SimpleNamespace(id=PLUG, name="Desk Plug", folderId=7001)})
    devices.folders = [SimpleNamespace(id=7001, name="Porch")]
    devices.folder = MagicMock()
    triggers = _Coll({WATCH: SimpleNamespace(id=WATCH, name="Porch Lamp On", deviceId=LAMP),
                      OTHER: SimpleNamespace(id=OTHER, name="Hall Motion", deviceId=91234560)})
    schedules = _Coll({SCHED: SimpleNamespace(id=SCHED, name="Porch At Dusk")})
    groups = _Coll({GROUP: SimpleNamespace(id=GROUP, name="All Off")})
    device_ns = MagicMock()

    def _delete(did):
        # What Indigo 2025.2 was measured to do: the watching trigger and a
        # schedule acting on the device go inside the same call.
        devices.pop(did, None)
        if did == LAMP:
            triggers.pop(WATCH, None)
            schedules.pop(SCHED, None)
    device_ns.delete.side_effect = _delete
    for name, value in (("devices", devices), ("triggers", triggers),
                        ("schedules", schedules), ("actionGroups", groups),
                        ("device", device_ns)):
        monkeypatch.setattr(mod, name, value, raising=False)
    yield SimpleNamespace(devices=devices, device=device_ns)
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
    house.device.delete.assert_not_called()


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
