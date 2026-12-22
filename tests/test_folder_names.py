#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_folder_names.py
# Description: A folder is taken by id or by name wherever one is asked for, only
#              from the folders of that kind; a refusal lists those with their
#              ids, and nothing is moved, created or deleted before the check.
# Author:      CliveS & Claude Opus 5.6
# Date:        22-12-2026
# Version:     1.0

import sys
from types import SimpleNamespace

import pytest

from conftest import call_tool, dispatch_tool
from list_house import LOG, Broken, Collection, House, RelayDevice, Thing
from mcp_server.common import folders
from mcp_server.tools.extended_tools import extended_tools_handler as ext_mod
from mcp_server.tools.system_tools import system_tools_handler as sys_mod
from mcp_server.tools.variable_control import variable_control_handler as var_mod

KINDS = {"device": ("devices", "device", [(7, "Hall"), (8, "Loft"), (9, "Attic"), (10, "attic")]),
         "variable": ("variables", "variable", [(21, "Energy"), (22, "Hall")]),
         "trigger": ("triggers", "trigger", [(31, "Lights")]),
         "schedule": ("schedules", "schedule", [(41, "Nightly")]),
         "action_group": ("actionGroups", "actionGroup", [(51, "Scenes")])}


class Commands:
    """indigo.device, indigo.trigger and so on: moves, creates, and notes it."""

    def __init__(self, collection, calls, kind):
        self.collection, self.calls, self.kind = collection, calls, kind

    def moveToFolder(self, elem, value):
        self.calls.append((self.kind, elem, value))
        self.collection.items[elem].folderId = value

    def create(self, name, value=None, folder=0):
        self.calls.append((self.kind, name, folder))
        thing = Thing(900, name, value=value, readOnly=False, folderId=folder)
        self.collection.items[900] = thing
        return thing


@pytest.fixture
def house(monkeypatch, tmp_path):
    h = House(monkeypatch, tmp_path)
    h.calls, indigo = [], sys.modules["indigo"]
    for number, (kind, (plural, single, known)) in enumerate(KINDS.items(), 100):
        thing = (RelayDevice if kind == "device" else Thing)(number, f"A {kind}")
        collection = Collection([thing], known)
        collection.folder = SimpleNamespace(
            delete=lambda f, deleteAllChildren=False, k=kind: h.calls.append((k, "gone", f.id)))
        monkeypatch.setattr(indigo, plural, collection, raising=False)
        monkeypatch.setattr(indigo, single, Commands(collection, h.calls, kind), raising=False)
    for module in (ext_mod, sys_mod, var_mod):
        monkeypatch.setattr(module, "indigo", indigo, raising=False)
    ctx = {"extended_tools_handler": ext_mod.ExtendedToolsHandler(h.provider, LOG),
           "system_tools_handler": sys_mod.SystemToolsHandler(h.provider, LOG),
           "variable_control_handler": var_mod.VariableControlHandler(h.provider, LOG)}
    h.run = lambda tool, **args: dispatch_tool(tmp_path, tool, args, **ctx)
    h.indigo, h.ctx = indigo, SimpleNamespace(logger=LOG, **ctx)
    return h


ONE_EACH = [("device", 100, "Loft", 8), ("variable", 101, "Energy", 21),
            ("trigger", 102, "Lights", 31), ("schedule", 103, "Nightly", 41),
            ("action_group", 104, "Scenes", 51)]


@pytest.mark.parametrize("kind, oid, name, fid", ONE_EACH)
def test_a_thing_is_moved_by_its_folders_name_its_id_and_to_the_top(house, kind, oid, name, fid):
    for asked, landed in ((name, fid), (fid, fid), (str(fid), fid), (0, 0), ("0", 0)):
        reply = house.run("move_to_folder", kind=kind, id=oid, folder_id=asked)
        assert reply["success"] is True, reply
        assert house.calls[-1] == (kind, oid, landed)


@pytest.mark.parametrize("kind, oid, name, fid", ONE_EACH)
@pytest.mark.parametrize("wrong", ["Cellar", 777, "Lof", True, "", None, 1.5])
def test_a_folder_that_is_not_one_of_that_kind_is_refused_with_those_that_are(
        house, kind, oid, name, fid, wrong):
    reply = house.run("move_to_folder", kind=kind, id=oid, folder_id=wrong)
    assert house.calls == [] and reply.get("success") is not True
    if wrong in ("Cellar", 777, "Lof") and wrong is not True:
        assert f"{name} ({fid})" in reply["error"] and "nothing was moved" in reply["error"]


def test_the_same_name_in_two_kinds_means_the_folder_of_the_kind_asked_for(house):
    house.run("move_to_folder", kind="device", id=100, folder_id="Hall")
    house.run("move_to_folder", kind="variable", id=101, folder_id="Hall")
    assert house.calls == [("device", 100, 7), ("variable", 101, 22)]


def test_the_exact_name_wins_and_two_alike_are_refused_with_ids(house):
    house.run("move_to_folder", kind="device", id=100, folder_id="attic")
    assert house.calls == [("device", 100, 10)]
    error = house.run("move_to_folder", kind="device", id=100, folder_id="ATTIC")["error"]
    assert "9" in error and "10" in error and len(house.calls) == 1
    assert "is not a device folder" not in error and "nothing was moved" in error


@pytest.mark.parametrize("asked, landed", [("Energy", 21), (21, 21), ("21", 21), (0, 0)])
def test_a_variable_is_created_in_the_folder_named(house, asked, landed):
    reply = house.run("variable_create", name="Level", value="1", folder_id=asked)
    assert reply["folder_id"] == landed and "note" not in reply
    assert house.calls == [("variable", "Level", landed)]


@pytest.mark.parametrize("wrong, said", [
    *((w, "nothing was created") for w in ("Loft", 7, 12345, "")),
    (True, "'folder_id' must be a number or text, got true")])       # said before the tool runs
def test_a_wrong_folder_creates_nothing(house, wrong, said):
    reply = house.run("variable_create", name="Level", folder_id=wrong)
    assert reply["success"] is False and said in reply["error"]
    assert house.calls == []


def test_a_variable_that_landed_elsewhere_is_said_to_have(house, monkeypatch):
    monkeypatch.setattr(house.indigo.variable, "create", lambda name, value=None, folder=0:
                        Thing(900, name, value=value, folderId=0))
    reply = house.run("variable_create", name="Level", folder_id="Energy")
    assert "folder 0, not 21" in reply["note"]
    # ...beside the note that a list is stored as JSON text, not in its place
    reply = house.run("variable_create", name="Level", value=[1, 2], folder_id="Energy")
    assert reply["value"] == "[1, 2]" and "folder 0, not 21" in reply["note"]
    assert "JSON text" in reply["note"]


@pytest.mark.parametrize("asked", ["Energy", 21])
def test_folders_that_cannot_be_read_stop_the_call(house, asked):
    del house.indigo.variables.folders
    for args in (("variable_create", {"name": "Level"}),
                 ("move_to_folder", {"kind": "variable", "id": 101})):
        reply = house.run(args[0], folder_id=asked, **args[1])
        assert reply["success"] is False and "could not be read" in reply["error"]
    assert house.calls == []


@pytest.mark.parametrize("kind, there", [("device", "Loft (8)"), ("variable", "Energy (21)")])
def test_deleting_a_folder_that_is_not_there_lists_the_ones_that_are(house, kind, there):
    reply = call_tool(house.ctx, "delete_folder", kind=kind, folder="Cellar")
    assert reply["success"] is False and house.calls == []
    assert there in reply["error"] and "Nothing was deleted" in reply["error"]


def test_a_long_list_of_folders_is_cut_and_says_so():
    said = folders.listing([SimpleNamespace(id=i, name=f"F{i:03}") for i in range(1, 71)],
                           "device")
    assert "F060 (60)" in said and "F061" not in said and said.endswith("and 10 more.")
    assert folders.listing([], "variable") == "Variable folders: none."


def test_the_walk_is_unhurt_by_a_broken_thing(house):
    house.indigo.devices.items[5] = Broken(5, "gone")
    assert house.run("move_to_folder", kind="device", id=100, folder_id="Loft")["success"] is True
