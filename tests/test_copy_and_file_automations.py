#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_copy_and_file_automations.py
# Description: Wave 3 (3.13.0). duplicate makes a trigger or schedule copy and
#              switches it off, reading the switch back; move_to_folder files
#              schedules and action groups. Both find their object by id or
#              exact name with the confirm step's resolver. The confirm step's
#              own judgement of a copy is in test_confirm_gate.
# Author:      CliveS & Claude Opus 5.5
# Date:        10-12-2026
# Version:     1.0

import logging
import sys
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from conftest import dispatch_tool

ARRIVE, PORCH, TWIN_A, TWIN_B = 51001, 51002, 51003, 51004
MORNING = 52001
GOODNIGHT = 53001
TRIG_FOLDER, SCHED_FOLDER, GROUP_FOLDER = 7101, 7102, 7103


class Coll(dict):
    """As Indigo's collections: `in` and [] by id, iteration over objects."""

    def __iter__(self):
        return iter(list(self.values()))


@pytest.fixture
def house(monkeypatch):
    mod = sys.modules["indigo"]
    triggers = Coll({
        ARRIVE: SimpleNamespace(id=ARRIVE, name="Arrive Home", enabled=True, folderId=0),
        PORCH: SimpleNamespace(id=PORCH, name="Porch Light", enabled=False, folderId=0),
        TWIN_A: SimpleNamespace(id=TWIN_A, name="Twin", enabled=True, folderId=0),
        TWIN_B: SimpleNamespace(id=TWIN_B, name="Twin", enabled=True, folderId=0),
    })
    triggers.folders = [SimpleNamespace(id=TRIG_FOLDER, name="Doors")]
    schedules = Coll({MORNING: SimpleNamespace(id=MORNING, name="Morning", enabled=True,
                                               folderId=0)})
    schedules.folders = [SimpleNamespace(id=SCHED_FOLDER, name="Mornings")]
    groups = Coll({GOODNIGHT: SimpleNamespace(id=GOODNIGHT, name="Goodnight", folderId=0)})
    groups.folders = [SimpleNamespace(id=GROUP_FOLDER, name="Bedtime")]
    state = {"next": 60000, "obeys": True, "keeps_enabled": True}

    def namespace(coll):
        ns = MagicMock()

        def duplicate(oid, duplicateName=None):
            state["next"] += 1
            src = coll[oid]
            copy = SimpleNamespace(id=state["next"], name=duplicateName or f"{src.name} copy",
                                   enabled=getattr(src, "enabled", None), folderId=src.folderId)
            coll[copy.id] = copy
            return copy

        def enable(oid, value):
            if state["obeys"]:
                coll[oid].enabled = value

        def move(oid, value):
            if state["obeys"]:
                coll[oid].folderId = value
        ns.duplicate.side_effect = duplicate
        ns.enable.side_effect = enable
        ns.moveToFolder.side_effect = move
        return ns

    trigger_ns, schedule_ns, group_ns = namespace(triggers), namespace(schedules), namespace(groups)
    for name, value in (("triggers", triggers), ("schedules", schedules),
                        ("actionGroups", groups), ("trigger", trigger_ns),
                        ("schedule", schedule_ns), ("actionGroup", group_ns)):
        monkeypatch.setattr(mod, name, value, raising=False)
    return SimpleNamespace(triggers=triggers, schedules=schedules, groups=groups,
                           trigger=trigger_ns, schedule=schedule_ns, group=group_ns,
                           state=state)


def _ext():
    from mcp_server.tools.extended_tools.extended_tools_handler import ExtendedToolsHandler
    return ExtendedToolsHandler(MagicMock(), logging.getLogger("test-copy"))


# ── Copies ───────────────────────────────────────────────────────────────────

def test_a_trigger_copy_is_switched_off_and_read_back(house):
    reply = _ext().duplicate_trigger(ARRIVE, new_name="Arrive Home (spare)")
    assert reply["success"] is True and reply["enabled"] is False
    new_id = reply["new_trigger_id"]
    assert house.triggers[new_id].enabled is False
    assert house.triggers[new_id].name == "Arrive Home (spare)"
    assert house.triggers[ARRIVE].enabled is True               # the original is untouched
    house.trigger.duplicate.assert_called_once_with(ARRIVE, duplicateName="Arrive Home (spare)")
    house.trigger.enable.assert_called_once_with(new_id, value=False)
    assert "switched off" in reply["message"] and "set_enabled" in reply["note"]


def test_a_copy_found_by_name_copies_that_object(house):
    reply = _ext().duplicate_trigger("porch light")
    assert reply["success"] is True and reply["source_id"] == PORCH


def test_a_name_two_triggers_share_is_refused_and_nothing_is_copied(house):
    reply = _ext().duplicate_trigger("Twin")
    assert reply["success"] is False and str(TWIN_A) in reply["error"]
    house.trigger.duplicate.assert_not_called()


def test_a_copy_the_server_would_not_switch_off_is_not_success(house):
    house.state["obeys"] = False
    reply = _ext().duplicate_trigger(ARRIVE)
    assert reply["success"] is False
    new_id = reply["new_trigger_id"]
    assert reply["enabled"] is True and str(new_id) in reply["error"]
    assert "runs alongside the original" in reply["error"]


def test_a_schedule_copy_is_switched_off_too(house):
    reply = _ext().duplicate_schedule(MORNING)
    assert reply["success"] is True and reply["enabled"] is False
    assert house.schedules[reply["new_schedule_id"]].enabled is False
    assert "Indigo client" in reply["note"]


def test_a_blank_new_name_leaves_indigos_default(house):
    _ext().duplicate_trigger(ARRIVE, new_name="  ")
    house.trigger.duplicate.assert_called_once_with(ARRIVE)


def test_an_action_group_copy_can_be_found_by_name(house):
    reply = _ext().duplicate_action_group("Goodnight", new_name="Goodnight 2")
    assert reply["success"] is True and reply["source_id"] == GOODNIGHT
    house.group.duplicate.assert_called_once_with(GOODNIGHT, duplicateName="Goodnight 2")


# ── Folders ──────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("kind,oid,folder,coll", [
    ("schedule", MORNING, SCHED_FOLDER, "schedules"),
    ("action_group", GOODNIGHT, GROUP_FOLDER, "groups"),
    ("trigger", ARRIVE, TRIG_FOLDER, "triggers"),
])
def test_a_move_into_a_folder_of_its_own_kind_is_read_back(house, tmp_path, kind, oid,
                                                           folder, coll):
    reply = dispatch_tool(tmp_path, "move_to_folder",
                          {"kind": kind, "id": oid, "folder_id": folder},
                          extended_tools_handler=_ext())
    assert reply["success"] is True and reply["confirmed"] is True
    assert reply[f"{kind}_id"] == oid
    assert getattr(house, coll)[oid].folderId == folder


@pytest.mark.parametrize("kind,oid,wrong,words", [
    ("schedule", MORNING, TRIG_FOLDER, "not a schedule folder"),
    ("action_group", GOODNIGHT, SCHED_FOLDER, "not an action group folder"),
])
def test_a_folder_of_another_kind_is_refused_before_moving(house, tmp_path, kind, oid,
                                                          wrong, words):
    reply = dispatch_tool(tmp_path, "move_to_folder",
                          {"kind": kind, "id": oid, "folder_id": wrong},
                          extended_tools_handler=_ext())
    assert reply["success"] is False and words in reply["error"]
    house.schedule.moveToFolder.assert_not_called()
    house.group.moveToFolder.assert_not_called()


def test_a_schedule_can_be_moved_by_name(house, tmp_path):
    reply = dispatch_tool(tmp_path, "move_to_folder",
                          {"kind": "schedule", "id": "morning", "folder_id": SCHED_FOLDER},
                          extended_tools_handler=_ext())
    assert reply["success"] is True and reply["schedule_id"] == MORNING


def test_a_move_the_server_did_not_make_is_not_success(house, tmp_path):
    house.state["obeys"] = False
    reply = dispatch_tool(tmp_path, "move_to_folder",
                          {"kind": "action_group", "id": GOODNIGHT, "folder_id": GROUP_FOLDER},
                          extended_tools_handler=_ext())
    assert reply["success"] is False and "still in folder 0" in reply["error"]


def test_a_shared_name_is_refused_and_nothing_moves(house, tmp_path):
    reply = dispatch_tool(tmp_path, "move_to_folder",
                          {"kind": "trigger", "id": "Twin", "folder_id": TRIG_FOLDER},
                          extended_tools_handler=_ext())
    assert reply["success"] is False and "give the id" in reply["error"]
    house.trigger.moveToFolder.assert_not_called()


def test_a_switch_off_that_raises_is_reported_with_the_copys_id(house):
    house.trigger.enable.side_effect = RuntimeError("server busy")
    reply = _ext().duplicate_trigger(ARRIVE)
    assert reply["success"] is False and reply["enabled"] is True
    assert str(reply["new_trigger_id"]) in reply["error"]


def test_a_blank_action_group_copy_name_leaves_indigos_default(house):
    _ext().duplicate_action_group(GOODNIGHT, new_name="   ")
    house.group.duplicate.assert_called_once_with(GOODNIGHT)
