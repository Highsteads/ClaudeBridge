#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_move_to_folder.py
# Description: Deep review U5. move_to_folder refuses a folder that is not one
#              of the right collection's folders before moving, and reads the
#              object's folder back after the move, so a move the server did
#              not carry out is not reported as done.
# Author:      CliveS & Claude Opus 5.5
# Date:        07-12-2026
# Version:     1.0

import logging
import sys
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from conftest import dispatch_tool

LAMP, COUNTER = 52731904, 61120937
DEV_FOLDER, VAR_FOLDER = 7001, 7002


class _Coll(dict):
    pass


@pytest.fixture
def house(monkeypatch):
    mod = sys.modules["indigo"]
    devices = _Coll({LAMP: SimpleNamespace(id=LAMP, name="Porch Lamp", folderId=0)})
    devices.folders = [SimpleNamespace(id=DEV_FOLDER, name="Porch")]
    variables = _Coll({COUNTER: SimpleNamespace(id=COUNTER, name="counter", folderId=0)})
    variables.folders = [SimpleNamespace(id=VAR_FOLDER, name="Counters")]
    device_ns, variable_ns = MagicMock(), MagicMock()
    state = {"obeys": True}

    def _move(coll):
        def _do(oid, value):
            if state["obeys"]:
                coll[oid].folderId = value
        return _do
    device_ns.moveToFolder.side_effect = _move(devices)
    variable_ns.moveToFolder.side_effect = _move(variables)
    for name, value in (("devices", devices), ("variables", variables),
                        ("device", device_ns), ("variable", variable_ns)):
        monkeypatch.setattr(mod, name, value, raising=False)
    return SimpleNamespace(device=device_ns, variable=variable_ns, state=state)


def _ext():
    from mcp_server.tools.extended_tools.extended_tools_handler import ExtendedToolsHandler
    return ExtendedToolsHandler(MagicMock(), logging.getLogger("test-move"))


def test_a_move_into_a_device_folder_is_read_back(house, tmp_path):
    reply = dispatch_tool(tmp_path, "move_to_folder",
                          {"kind": "device", "id": LAMP, "folder_id": DEV_FOLDER},
                          extended_tools_handler=_ext())
    assert reply["success"] is True and reply["confirmed"] is True
    assert reply["folder_id"] == DEV_FOLDER


def test_a_variable_folder_id_is_refused_for_a_device(house, tmp_path):
    reply = dispatch_tool(tmp_path, "move_to_folder",
                          {"kind": "device", "id": LAMP, "folder_id": VAR_FOLDER},
                          extended_tools_handler=_ext())
    assert reply["success"] is False
    assert "not a device folder" in reply["error"]
    house.device.moveToFolder.assert_not_called()


def test_the_top_level_is_always_allowed(house, tmp_path):
    reply = dispatch_tool(tmp_path, "move_to_folder",
                          {"kind": "variable", "id": COUNTER, "folder_id": 0},
                          extended_tools_handler=_ext())
    assert reply["success"] is True


def test_a_move_the_server_did_not_make_is_not_success(house, tmp_path):
    house.state["obeys"] = False
    reply = dispatch_tool(tmp_path, "move_to_folder",
                          {"kind": "variable", "id": COUNTER, "folder_id": VAR_FOLDER},
                          extended_tools_handler=_ext())
    assert reply["success"] is False
    assert "still in folder 0" in reply["error"]
