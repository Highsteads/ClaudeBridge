#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_what_a_delete_takes.py
# Description: Every deleting tool, through the dispatcher, on a house that
#              deletes the way real Indigo was measured to: a device's group
#              stays, the refusal says what will go, and the reply says what
#              went. A copy of a grouped device is taken out of the group.
# Author:      CliveS & Claude Opus 5.6
# Date:        22-12-2026
# Version:     1.0

import pytest

from conftest import dispatch_tool
from mcp_server import registry, runtime_config
from mcp_server.common import delete_effects

from measured_indigo import MeasuredHouse
from test_delete_dependants import _ctx

MOTION, LUX, LONE = 200000001, 200000002, 200000003
AWAY, SPARE = 300000001, 300000002
ON_MOTION, ON_LUX, ON_AWAY, RUNS_SCENE = 400000001, 400000002, 400000003, 400000004
DUSK, SCENE, WALL_PAGE = 500000001, 600000001, 700000001
PORCH, FLAGS, EMPTY = 7001, 7002, 7003


@pytest.fixture
def house(monkeypatch):
    before = runtime_config.get("allow_destructive_delete")
    runtime_config.configure(allow_destructive_delete=True)
    monkeypatch.setattr(delete_effects, "_SETTLE", 0, raising=False)
    monkeypatch.setattr(delete_effects, "_GONE_WAIT", 0, raising=False)
    h = MeasuredHouse({"device": [(PORCH, "Porch"), (EMPTY, "Empty")],
                       "variable": [(FLAGS, "Flags")]})
    h.add("device", MOTION, "Sensor Motion", folderId=PORCH)
    h.add("device", LUX, "Sensor Lux")
    h.add("device", LONE, "Desk Plug")
    h.groups.append({MOTION, LUX})
    h.add("variable", AWAY, "house_away", folderId=FLAGS)
    h.add("variable", SPARE, "spare_flag", folderId=FLAGS)
    h.add("trigger", ON_MOTION, "Motion Seen", deviceId=MOTION)
    h.add("trigger", ON_LUX, "Lux Low", deviceId=LUX)
    h.add("trigger", ON_AWAY, "Away Changed", variableId=AWAY)
    h.add("trigger", RUNS_SCENE, "Button Pressed")
    h.add("schedule", DUSK, "Dusk Check")
    h.add("action_group", SCENE, "Evening Scene")
    h.add("control_page", WALL_PAGE, "Wall Tablet")
    h.uses += [(("schedule", DUSK), ("device", MOTION)),
               (("action_group", SCENE), ("device", MOTION)),
               (("control_page", WALL_PAGE), ("device", MOTION)),
               (("trigger", RUNS_SCENE), ("action_group", SCENE))]
    yield h.install(monkeypatch)
    runtime_config.configure(allow_destructive_delete=before)


def call(tmp_path, tool, **args):
    return dispatch_tool(tmp_path, tool, args, **_ctx())


def refusal(tmp_path, tool, **args):
    err = call(tmp_path, tool, **args)
    assert err["code"] == -32099, err
    return err["message"]


def gone(reply):
    return {(row["kind"], row["id"]) for row in reply["also_deleted"]}


# ── One device of a group ────────────────────────────────────────────────────

def test_deleting_one_device_of_a_group_leaves_the_others(house, tmp_path):
    reply = call(tmp_path, "delete_device", device_id=MOTION, confirm=True)
    assert reply["success"] is True
    assert house.names("device") == ["Desk Plug", "Sensor Lux"]
    assert "Lux Low" in house.names("trigger")
    assert reply["group_kept"] == [{"id": LUX, "name": "Sensor Lux"}]


def test_the_refusal_names_all_that_will_go_and_the_group_that_stays(house, tmp_path):
    text = refusal(tmp_path, "delete_device", device_id=MOTION)
    # Button Pressed uses only the scene, which goes, so it goes in its turn.
    for name in ("Motion Seen", "Dusk Check", "Evening Scene", "Button Pressed"):
        assert name in text.split("will go, or lose a step")[1].split("refer to it")[0]
    assert "refer to it: 1 control page: 'Wall Tablet'" in text
    assert "1 other device in its group stays: 'Sensor Lux'" in text
    assert "Lux Low" not in text              # watches a device that stays
    assert house.calls == []


def test_a_group_partner_that_refers_to_the_device_is_named_once(house, tmp_path):
    house.uses.append((("device", LUX), ("device", MOTION)))
    assert refusal(tmp_path, "delete_device", device_id=MOTION).count("Sensor Lux") == 1


def test_the_reply_lists_what_went_what_stayed_and_what_refers_to_it(house, tmp_path):
    house.other_steps.add(("schedule", DUSK))
    reply = call(tmp_path, "delete_device", device_id=MOTION, confirm=True)
    assert gone(reply) == {("trigger", ON_MOTION), ("action_group", SCENE),
                           ("trigger", RUNS_SCENE)}
    assert [row["id"] for row in reply["still_there"]] == [DUSK]
    assert "lost a step" in reply["still_there_note"]
    assert [row["id"] for row in reply["refers_to_it"]] == [WALL_PAGE]


def test_a_device_that_used_it_and_went_is_not_said_to_refer_to_it(house, tmp_path):
    house.uses.append((("device", LONE), ("device", MOTION)))
    reply = call(tmp_path, "delete_device", device_id=MOTION, confirm=True)
    assert ("device", LONE) in gone(reply)
    assert [row["id"] for row in reply["refers_to_it"]] == [WALL_PAGE]


def test_a_device_that_goes_unasked_is_reported(house, tmp_path, monkeypatch):
    real = house.device.delete
    monkeypatch.setattr(house.device, "delete",
                        lambda elem, autoDeleteSiblingDevices=True: real(elem))
    reply = call(tmp_path, "delete_device", device_id=MOTION, confirm=True)
    assert ("device", LUX) in gone(reply)
    assert reply["group_kept"] == []


def test_an_indigo_that_ignores_the_argument_still_works(house, tmp_path, monkeypatch):
    real = house.device.delete
    monkeypatch.setattr(house.device, "delete",
                        lambda elem, autoDeleteSiblingDevices=True: real(elem, False))
    reply = call(tmp_path, "delete_device", device_id=MOTION, confirm=True)
    assert reply["success"] is True and "Sensor Lux" in house.names("device")


def test_an_older_indigo_refuses_a_grouped_device_and_deletes_a_lone_one(house, tmp_path,
                                                                        monkeypatch):
    house.install(monkeypatch, old_indigo=True)
    reply = call(tmp_path, "delete_device", device_id=MOTION, confirm=True)
    assert reply["success"] is False
    assert "Sensor Lux" in reply["error"] and "ungroupDevice" in reply["error"]
    assert len(house.names("device")) == 3
    assert call(tmp_path, "delete_device", device_id=LONE, confirm=True)["success"] is True
    assert house.names("device") == ["Sensor Lux", "Sensor Motion"]


def test_an_older_indigo_and_an_unreadable_group_deletes_nothing(house, tmp_path, monkeypatch):
    house.install(monkeypatch, old_indigo=True)
    house.groups_broken = True
    reply = call(tmp_path, "delete_device", device_id=LONE, confirm=True)
    assert reply["success"] is False and "could not tell" in reply["error"]
    assert len(house.names("device")) == 3


def test_a_type_error_after_the_device_went_is_not_tried_again(house, tmp_path, monkeypatch):
    real, seen = house.device.delete, []

    def delete(elem, autoDeleteSiblingDevices=True):
        seen.append(elem)
        real(elem, autoDeleteSiblingDevices)
        raise TypeError("raised by something that ran after the delete")
    monkeypatch.setattr(house.device, "delete", delete)
    reply = call(tmp_path, "delete_device", device_id=LONE, confirm=True)
    assert reply["success"] is False and seen == [LONE]


def test_a_delete_not_seen_to_happen_is_not_confirmed(house, tmp_path, monkeypatch, caplog):
    monkeypatch.setattr(house.device, "delete",
                        lambda elem, autoDeleteSiblingDevices=True: None)
    reply = call(tmp_path, "delete_device", device_id=LONE, confirm=True)
    assert reply["success"] is True and reply["confirmed"] is False and "error" not in reply
    assert reply["message"].startswith("Not confirmed") and "still lists it." in reply["message"]
    assert "Deleted" not in reply["message"] and "It may only be slow" in reply["message"]
    said = [r for r in caplog.records if "still lists" in r.getMessage()]
    assert [r.levelname for r in said] == ["WARNING"] and "failed" not in said[0].getMessage()


def test_a_delete_that_could_not_be_looked_at_is_not_confirmed(house, tmp_path, monkeypatch):
    looks, look = [], delete_effects.snapshot

    def busy_afterwards(effects):
        looks.append(look(effects))
        if len(looks) > 1:
            looks[-1].names.clear()
            looks[-1].unread.add("device")
        return looks[-1]
    monkeypatch.setattr(delete_effects, "snapshot", busy_afterwards)
    reply = call(tmp_path, "delete_device", device_id=LONE, confirm=True)
    assert reply["success"] is True and reply["confirmed"] is False
    assert reply["message"].startswith("Not confirmed") and "could not read" in reply["message"]


def test_a_folder_that_could_not_be_looked_for_is_not_confirmed(house, tmp_path, monkeypatch):
    seen, note = [], delete_effects.note_folder

    class Busy:
        @property
        def folders(self):
            raise RuntimeError("busy")
    monkeypatch.setattr(delete_effects, "note_folder", lambda reply, collection, folder: (
        seen.append(folder), note(reply, Busy(), folder))[1])
    reply = call(tmp_path, "delete_folder", kind="device", folder="Empty", confirm=True)
    assert seen and reply["success"] is True and reply["confirmed"] is False
    assert "could not read" in reply["message"]


class _Clock:
    """Stands in for the time module: nothing waits, and something can happen
    during one of the sleeps."""

    def __init__(self, during_sleep, on_sleep=2):
        self.now, self.slept, self._then, self._on_sleep = 0.0, 0, during_sleep, on_sleep

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds
        self.slept += 1
        if self.slept == self._on_sleep:
            self._then()


def test_the_reply_waits_a_moment_for_indigo_to_finish(house, tmp_path, monkeypatch):
    monkeypatch.setattr(delete_effects, "_GONE_WAIT", 1.0)
    monkeypatch.setattr(delete_effects, "_SETTLE", 0.5)
    clock = _Clock(lambda: house.remove("device", MOTION))
    monkeypatch.setattr(delete_effects, "time", clock)
    monkeypatch.setattr(house.device, "delete",
                        lambda elem, autoDeleteSiblingDevices=True: None)
    reply = call(tmp_path, "delete_device", device_id=MOTION, confirm=True)
    assert reply["confirmed"] is True and ("trigger", ON_MOTION) in gone(reply)
    assert clock.slept == 2


def test_a_trigger_that_goes_a_moment_later_is_reported(house, tmp_path, monkeypatch):
    monkeypatch.setattr(delete_effects, "_SETTLE", 0.5)
    monkeypatch.setattr(delete_effects, "time",
                        _Clock(lambda: house.remove("trigger", ON_AWAY)))
    house.other_steps.add(("trigger", ON_AWAY))
    reply = call(tmp_path, "variable_delete", variable_id=AWAY, confirm=True)
    assert gone(reply) == {("trigger", ON_AWAY)} and "still_there" not in reply


def test_indigos_own_delay_schedule_is_not_a_loss(house, tmp_path, monkeypatch):
    house.add("schedule", 500000077, "_delayed_action_3")
    real = house.device.delete

    def delete(elem, autoDeleteSiblingDevices=True):
        real(elem, autoDeleteSiblingDevices)
        house.remove("schedule", 500000077)
    monkeypatch.setattr(house.device, "delete", delete)
    reply = call(tmp_path, "delete_device", device_id=LONE, confirm=True)
    assert reply["also_deleted"] == [] and "also_deleted_note" not in reply


# ── A lookup that fails is not an answer ─────────────────────────────────────

def test_a_failed_lookup_is_said_before_and_after(house, tmp_path):
    house.dependencies_broken = house.groups_broken = True
    text = refusal(tmp_path, "delete_device", device_id=MOTION)
    assert "could not ask Indigo what uses it" in text
    assert "could not tell whether it is grouped" in text
    assert "Motion Seen" in text              # our own look at the triggers still counts
    reply = call(tmp_path, "delete_device", device_id=MOTION, confirm=True)
    assert "could not ask Indigo" in reply["could_not_check"]


def test_action_groups_that_run_each_other_are_followed_once(house, tmp_path):
    house.add("action_group", 600000002, "Night Scene")
    house.uses += [(("action_group", 600000002), ("action_group", SCENE)),
                   (("action_group", SCENE), ("action_group", 600000002))]
    asked, real = [], house.dependencies
    house.dependencies = lambda kind, ids: asked.extend(ids) or real(kind, ids)
    text = refusal(tmp_path, "delete_automation", kind="action_group", id=SCENE)
    assert "1 action group: 'Night Scene'" in text and "could not" not in text
    assert asked == [SCENE, 600000002]


def test_an_action_group_that_cannot_be_followed_is_said(house, tmp_path):
    real = house.dependencies

    def dependencies(kind, ids):
        if kind == "action_group":
            raise RuntimeError("the server did not answer")
        return real(kind, ids)
    house.dependencies = dependencies
    text = refusal(tmp_path, "delete_device", device_id=MOTION)
    assert "could not find out what runs" in text and "Evening Scene" in text


def test_unreadable_triggers_are_said_before_and_after(house, tmp_path):
    house.triggers.broken = True
    house.schedules.broken = True
    assert "could not read the triggers" in refusal(tmp_path, "delete_device", device_id=LONE)
    reply = call(tmp_path, "delete_device", device_id=LONE, confirm=True)
    assert reply["success"] is True and reply["also_deleted"] is None
    assert "triggers, schedules" in reply["also_deleted_note"]


def test_a_reply_without_the_usual_lists_is_a_failed_lookup(house, tmp_path, monkeypatch):
    monkeypatch.setattr(house, "dependencies", lambda kind, ids: {"raw": "?"})
    assert "could not ask Indigo" in refusal(tmp_path, "delete_device", device_id=LONE)
    monkeypatch.setattr(house, "dependencies", lambda kind, ids: {})
    assert "could not" not in refusal(tmp_path, "delete_device", device_id=LONE)


def test_a_target_that_cannot_be_read_is_said(house, tmp_path):
    house.variables.broken = True
    assert "could not work out" in refusal(tmp_path, "variable_delete", variable_id="house_away")


def test_a_long_list_is_cut_to_ten_names_with_the_count(house, tmp_path):
    for n in range(14):
        house.add("trigger", 410000000 + n, f"Watcher {n:02d}", deviceId=LONE)
    text = refusal(tmp_path, "delete_device", device_id=LONE)
    assert "14 triggers:" in text and "Watcher 09" in text
    assert "Watcher 10" not in text and "and 4 more" in text


# ── Triggers, schedules and action groups ────────────────────────────────────

def test_deleting_an_action_group_names_what_runs_it(house, tmp_path):
    text = refusal(tmp_path, "delete_automation", kind="action_group", id=SCENE)
    assert "1 trigger: 'Button Pressed'" in text
    reply = call(tmp_path, "delete_automation", kind="action_group", id=SCENE, confirm=True)
    assert reply["success"] is True and gone(reply) == {("trigger", RUNS_SCENE)}


@pytest.mark.parametrize("kind,oid", [("trigger", RUNS_SCENE), ("schedule", DUSK)])
def test_deleting_a_trigger_or_schedule_says_what_went_too(house, tmp_path, kind, oid):
    house.add("action_group", 600000009, "Switch It Off")
    house.uses.append((("action_group", 600000009), (kind, oid)))
    assert "Switch It Off" in refusal(tmp_path, "delete_automation", kind=kind, id=oid)
    reply = call(tmp_path, "delete_automation", kind=kind, id=oid, confirm=True)
    assert gone(reply) == {("action_group", 600000009)}


# ── Folders ──────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("yes", [True, "true", "Yes", " on ", 1, "1", 1.0])
def test_a_variable_folder_names_what_goes_with_its_variables(house, tmp_path, yes):
    text = refusal(tmp_path, "delete_folder", kind="variable", folder="flags",
                   delete_children=yes)
    assert "2 variables" in text and "Away Changed" in text
    reply = call(tmp_path, "delete_folder", kind="variable", folder="flags",
                 delete_children=yes, confirm=True)
    assert reply["success"] is True and reply["deleted_children"] == 2
    assert gone(reply) == {("trigger", ON_AWAY)}


@pytest.mark.parametrize("no", [None, False, "false", "no", 0])
@pytest.mark.parametrize("kind,folder", [("device", "Porch"), ("variable", "Flags")])
def test_a_folder_that_would_not_be_emptied_warns_of_no_loss(house, tmp_path, kind, folder, no):
    args = {} if no is None else {"delete_children": no}
    text = refusal(tmp_path, "delete_folder", kind=kind, folder=folder, **args)
    assert "Motion Seen" not in text and "Away Changed" not in text


def test_a_folder_whose_device_is_grouped_outside_it_is_refused(house, tmp_path):
    args = {"kind": "device", "folder": "Porch", "delete_children": True}
    text = refusal(tmp_path, "delete_folder", **args)
    assert "still be refused" in text and "Sensor Lux" in text
    reply = call(tmp_path, "delete_folder", confirm=True, **args)
    assert reply["success"] is False
    assert "Sensor Lux" in reply["error"] and "delete_device" in reply["error"]
    assert len(house.names("device")) == 3 and house.calls == []


def test_a_folder_that_holds_the_whole_group_is_deleted(house, tmp_path):
    house.devices[LUX].folderId = PORCH
    args = {"kind": "device", "folder": PORCH, "delete_children": True}
    text = refusal(tmp_path, "delete_folder", **args)
    assert "2 devices" in text and "Lux Low" in text and "refused. " not in text
    reply = call(tmp_path, "delete_folder", confirm=True, **args)
    assert reply["success"] is True and house.names("device") == ["Desk Plug"]
    assert ("trigger", ON_LUX) in gone(reply) and ("device", LUX) not in gone(reply)


def test_a_group_is_read_once_for_all_its_devices(house, tmp_path, monkeypatch):
    house.devices[LUX].folderId = PORCH
    asked, real = [], house.device.getGroupList
    monkeypatch.setattr(house.device, "getGroupList", lambda elem: asked.append(elem) or real(elem))
    refusal(tmp_path, "delete_folder", kind="device", folder="Porch", delete_children=True)
    assert asked == [MOTION]


def test_a_folder_whose_groups_cannot_be_read_is_refused(house, tmp_path):
    house.groups_broken = True
    reply = call(tmp_path, "delete_folder", kind="device", folder="Porch",
                 delete_children=True, confirm=True)
    assert reply["success"] is False and "could not tell" in reply["error"]
    assert len(house.names("device")) == 3


def test_an_empty_folder_is_deleted(house, tmp_path):
    reply = call(tmp_path, "delete_folder", kind="device", folder="Empty", confirm=True)
    assert reply["success"] is True and reply["deleted_children"] == 0


def test_a_big_folder_asks_indigo_about_the_first_few_and_says_so(house, tmp_path):
    for n in range(40):
        house.add("variable", 310000000 + n, f"flag_{n}", folderId=FLAGS)
    house.add("trigger", 410000099, "Last Flag Changed", variableId=310000039)
    asked = []
    real = house.dependencies
    house.dependencies = lambda kind, ids: asked.append(ids) or real(kind, ids)
    text = refusal(tmp_path, "delete_folder", kind="variable", folder="Flags",
                   delete_children=True)
    assert len(asked) == 25 and "the first 25 of 42 variables" in text
    assert "Last Flag Changed" in text        # the triggers are all looked at


# ── Copies ───────────────────────────────────────────────────────────────────

def test_a_copy_of_a_grouped_device_is_taken_out_of_the_group(house, tmp_path):
    reply = call(tmp_path, "duplicate", kind="device", id=MOTION, new_name="Test Copy")
    new_id = reply["new_device_id"]
    assert reply["success"] is True and reply["shares_group"] is False
    assert "leaves the original alone" in reply["group_note"]
    assert "no longer grouped" not in reply["group_note"]
    assert house.group(new_id) == [new_id] and house.group(MOTION) == [MOTION, LUX]
    house.device.delete(new_id)               # as the Indigo client would
    assert len(house.names("device")) == 3


def test_a_copy_that_leaves_the_group_a_moment_later_counts_as_out(house, tmp_path, monkeypatch):
    house.ungroup_fails = True
    monkeypatch.setattr(delete_effects, "_GONE_WAIT", 1.0)
    monkeypatch.setattr(delete_effects, "time",
                        _Clock(lambda: house.groups[0].intersection_update({MOTION, LUX})))
    reply = call(tmp_path, "duplicate", kind="device", id=MOTION)
    assert reply["shares_group"] is False


def test_a_copy_that_never_joined_the_group_is_not_said_to_have(house, tmp_path, monkeypatch):
    monkeypatch.setattr(house.device, "duplicate",
                        lambda elem, duplicateName=None: house.add("device", 200000009, "Copy"))
    reply = call(tmp_path, "duplicate", kind="device", id=MOTION)
    assert reply["shares_group"] is False and "is not in" in reply["group_note"]


def test_a_copy_that_cannot_be_taken_out_says_so(house, tmp_path):
    house.ungroup_fails = True
    reply = call(tmp_path, "duplicate", kind="device", id=MOTION)
    assert reply["success"] is True and reply["shares_group"] is True
    assert "Sensor Motion" in reply["group_note"] and "Sensor Lux" in reply["group_note"]
    assert "Indigo client could delete" in reply["group_note"]


def test_a_copy_whose_group_cannot_be_read_says_so(house, tmp_path):
    house.groups_broken = True
    reply = call(tmp_path, "duplicate", kind="device", id=MOTION)
    assert reply["shares_group"] is None and "could not tell" in reply["group_note"]


def test_a_copy_of_a_lone_device_mentions_no_group(house, tmp_path):
    reply = call(tmp_path, "duplicate", kind="device", id=LONE)
    assert reply["success"] is True and "shares_group" not in reply
    assert ("device.ungroupDevice", reply["new_device_id"]) not in house.calls


# ── What the tools say about themselves ──────────────────────────────────────

@pytest.mark.parametrize("tool", ["delete_device", "variable_delete", "delete_automation",
                                  "delete_folder"])
def test_each_deleting_tool_says_what_goes_and_clears_every_list_it_changes(tool):
    spec = registry.spec_for(tool)
    assert "lose a step" in spec.description and "also_deleted" in spec.description
    assert {"trigger", "schedule", "action_group"} <= set(spec.invalidates)


# ── A device Indigo leaves out of its own list ───────────────────────────────
# Going through indigo.devices skips a device that is not configured, though it
# is there by id: such a device is often one part of a group.

def test_a_grouped_device_missing_from_the_list_is_still_reported_as_staying(house, tmp_path):
    house.devices.hidden = {LUX}
    reply = call(tmp_path, "delete_device", device_id=MOTION, confirm=True)
    assert reply["group_kept"] == [{"id": LUX, "name": "Sensor Lux"}]
    assert reply["group_kept_count"] == 1 and ("device", LUX) not in gone(reply)


def test_a_grouped_device_missing_from_the_list_that_goes_is_reported(house, tmp_path,
                                                                      monkeypatch):
    house.devices.hidden = {LUX}
    real = house.device.delete
    monkeypatch.setattr(house.device, "delete",
                        lambda elem, autoDeleteSiblingDevices=True: real(elem))
    reply = call(tmp_path, "delete_device", device_id=MOTION, confirm=True)
    assert {"kind": "device", "id": LUX, "name": "Sensor Lux"} in reply["also_deleted"]
    assert reply["group_kept"] == []


def test_a_device_missing_from_the_list_that_stayed_is_not_confirmed(house, tmp_path, monkeypatch):
    house.devices.hidden = {LONE}
    monkeypatch.setattr(house.device, "delete",
                        lambda elem, autoDeleteSiblingDevices=True: None)
    reply = call(tmp_path, "delete_device", device_id=LONE, confirm=True)
    assert reply["confirmed"] is False and "still lists it" in reply["message"]


def test_a_folder_knows_its_own_device_that_is_missing_from_the_list(house, tmp_path):
    house.devices[LUX].folderId = PORCH
    house.devices.hidden = {LUX}
    args = {"kind": "device", "folder": "Porch", "delete_children": True}
    text = refusal(tmp_path, "delete_folder", **args)
    assert "holds 2 devices" in text and "Lux Low" in text and "refused. " not in text
    reply = call(tmp_path, "delete_folder", confirm=True, **args)
    assert reply["success"] is True and reply["deleted_children"] == 2
    assert "2 device(s)" in reply["message"]
    assert house.names("device") == ["Desk Plug"] and ("device", LUX) not in gone(reply)


def test_a_device_missing_from_the_list_and_outside_the_folder_still_stops_it(house, tmp_path):
    house.devices.hidden = {LUX}
    reply = call(tmp_path, "delete_folder", kind="device", folder="Porch",
                 delete_children=True, confirm=True)
    assert reply["success"] is False and "'Sensor Lux'" in reply["error"]
    assert len(house.names("device")) == 3


def test_a_group_member_indigo_cannot_name_is_given_by_id(house, tmp_path):
    house.groups[0].add(200000044)
    assert "'device 200000044' (200000044)" in refusal(tmp_path, "delete_device",
                                                       device_id=MOTION)


def test_a_device_that_cannot_be_looked_up_afterwards_is_said(house, tmp_path, monkeypatch):
    real = house.device.delete

    def delete(elem, autoDeleteSiblingDevices=True):
        real(elem, autoDeleteSiblingDevices)
        house.devices.broken_by_id = True
    monkeypatch.setattr(house.device, "delete", delete)
    reply = call(tmp_path, "delete_device", device_id=LONE, confirm=True)
    assert reply["also_deleted"] is None
    assert "could not list the devices" in reply["also_deleted_note"]


# ── A delete Indigo did not carry out ────────────────────────────────────────

def test_nothing_is_said_to_have_lost_a_step_when_nothing_was_deleted(house, tmp_path,
                                                                      monkeypatch):
    monkeypatch.setattr(house.device, "delete",
                        lambda elem, autoDeleteSiblingDevices=True: None)
    reply = call(tmp_path, "delete_device", device_id=MOTION, confirm=True)
    assert reply["confirmed"] is False
    assert not [key for key in reply if key.startswith("still_there")]


def test_what_went_without_the_device_itself_is_not_said_to_go_with_it(house, tmp_path,
                                                                       monkeypatch):
    monkeypatch.setattr(house.device, "delete", lambda elem, autoDeleteSiblingDevices=True:
                        house.remove("trigger", ON_MOTION))
    reply = call(tmp_path, "delete_device", device_id=MOTION, confirm=True)
    assert reply["confirmed"] is False and gone(reply) == {("trigger", ON_MOTION)}
    assert "along with it" not in reply["also_deleted_note"]
    assert "cannot be undone" in reply["also_deleted_note"]


@pytest.mark.parametrize("kind,folder,ids", [("variable", "Flags", (AWAY, SPARE)),
                                             ("device", "Porch", (LONE, MOTION))])
@pytest.mark.parametrize("removed", [0, 1])
def test_a_folder_delete_that_fell_short_counts_what_really_went(
        house, tmp_path, monkeypatch, caplog, kind, folder, ids, removed):
    house.groups.clear()
    house.devices[LONE].folderId = PORCH
    house.other_steps.add(("trigger", ON_AWAY))
    collection = getattr(house, f"{kind}s")
    monkeypatch.setattr(collection.folder, "delete", lambda elem, deleteAllChildren=False:
                        [house.remove(kind, oid) for oid in ids[:removed]])
    with caplog.at_level("INFO"):
        reply = call(tmp_path, "delete_folder", kind=kind, folder=folder,
                     delete_children=True, confirm=True)
    assert reply["confirmed"] is False and reply["deleted_children"] == removed
    assert ("still lists them." if removed == 0 else "still lists it.") in reply["message"]
    if kind == "variable":
        assert ("still_there" in reply) is (removed == 1)
    said = [r for r in caplog.records if "still lists" in r.getMessage()]
    assert said and all(r.levelname == "WARNING" for r in said)


@pytest.mark.parametrize("kind,folder,left", [("variable", "Flags", 0), ("device", "Porch", 0),
                                              ("device", "Empty", 0), ("variable", "Flags", 1)])
def test_the_folder_itself_must_be_seen_to_go(house, tmp_path, monkeypatch, caplog, kind, folder,
                                              left):
    house.groups.clear()
    collection = getattr(house, f"{kind}s")
    inside = [o.id for o in collection if o.folderId == next(
        f.id for f in collection.folders if f.name == folder)]
    monkeypatch.setattr(collection.folder, "delete", lambda elem, deleteAllChildren=False:
                        [house.remove(kind, oid) for oid in inside[left:]])
    reply = call(tmp_path, "delete_folder", kind=kind, folder=folder, delete_children=True,
                 confirm=True)
    assert reply["confirmed"] is False and reply["message"].count("Not confirmed") == 1
    # What was inside it is the news when some of that is still there as well.
    assert ("the folder 'F" in reply["message"]) is (kind == "variable" and not left)
    assert ("the folder" in reply["message"]) is (not left)
    assert [r.levelname for r in caplog.records if "still lists" in r.getMessage()] == ["WARNING"]


def test_a_folder_that_went_without_what_was_in_it_is_not_confirmed(house, tmp_path, monkeypatch):
    real = house.variables.folder.delete
    monkeypatch.setattr(house.variables.folder, "delete",
                        lambda elem, deleteAllChildren=False: real(elem))     # moved to the root
    reply = call(tmp_path, "delete_folder", kind="variable", folder="Flags",
                 delete_children=True, confirm=True)
    assert reply["confirmed"] is False and "still lists them." in reply["message"]
    assert [f.name for f in house.variables.folders if f.name == "Flags"] == []


@pytest.mark.parametrize("kind,folder", [("device", "Porch"), ("device", "Empty"),
                                         ("variable", "Flags")])
def test_a_folder_that_went_is_confirmed(house, tmp_path, kind, folder):
    house.groups.clear()
    reply = call(tmp_path, "delete_folder", kind=kind, folder=folder, delete_children=True,
                 confirm=True)
    assert reply["confirmed"] is True and reply["message"].startswith("Deleted")


def test_the_device_itself_gets_a_whole_second_to_go(house, tmp_path, monkeypatch):
    monkeypatch.setattr(delete_effects, "_GONE_WAIT", 1.0)
    monkeypatch.setattr(delete_effects, "_SETTLE", 0.5)
    monkeypatch.setattr(delete_effects, "time",
                        _Clock(lambda: house.remove("device", LONE), on_sleep=8))
    monkeypatch.setattr(house.device, "delete",
                        lambda elem, autoDeleteSiblingDevices=True: None)
    assert call(tmp_path, "delete_device", device_id=LONE, confirm=True)["success"] is True


# ── A list that can be read only before, or only after ───────────────────────

@pytest.mark.parametrize("broken_after", [True, False])
def test_a_list_read_only_once_is_not_compared(house, tmp_path, monkeypatch, broken_after):
    house.triggers.broken = house.devices.broken = not broken_after
    real = house.device.delete

    def delete(elem, autoDeleteSiblingDevices=True):
        real(elem, autoDeleteSiblingDevices)
        house.triggers.broken = house.devices.broken = broken_after
    monkeypatch.setattr(house.device, "delete", delete)
    reply = call(tmp_path, "delete_device", device_id=MOTION, confirm=True)
    assert reply["success"] is True
    # The schedule and the action group could be compared; the rest could not.
    assert gone(reply) == {("schedule", DUSK), ("action_group", SCENE)}
    assert "could not list the devices, triggers" in reply["also_deleted_note"]
    assert "group_kept" not in reply
    assert "still_there" not in reply         # nobody saw whether they are


# ── Counts and cut lists in the reply ────────────────────────────────────────

def test_every_list_in_the_reply_is_cut_and_counted(house, tmp_path):
    for n in range(13):
        house.add("trigger", 410000000 + n, f"Stays {n:02d}", deviceId=MOTION)
        house.other_steps.add(("trigger", 410000000 + n))
        house.add("device", 210000000 + n, f"Part {n:02d}")
        house.groups[0].add(210000000 + n)
    for n in range(12):
        house.add("control_page", 710000000 + n, f"Page {n:02d}")
        house.uses.append((("control_page", 710000000 + n), ("device", MOTION)))
    for n in range(57):
        house.add("trigger", 420000000 + n, f"Goes {n:02d}", deviceId=MOTION)
    reply = call(tmp_path, "delete_device", device_id=MOTION, confirm=True)
    assert (len(reply["still_there"]), reply["still_there_count"]) == (10, 13)
    assert (len(reply["group_kept"]), reply["group_kept_count"]) == (10, 14)
    assert (len(reply["refers_to_it"]), reply["refers_to_it_count"]) == (10, 13)
    # 57, with the trigger, the schedule, the scene and what ran it.
    assert (len(reply["also_deleted"]), reply["also_deleted_count"]) == (50, 61)
    assert "deleted 61 other objects" in reply["also_deleted_note"]


def test_indigos_own_enable_again_schedule_is_not_a_loss(house, tmp_path, monkeypatch):
    house.add("schedule", 500000078, "_auto_enable_7")
    house.uses.append((("schedule", 500000078), ("device", LONE)))
    reply = call(tmp_path, "delete_device", device_id=LONE, confirm=True)
    assert reply["also_deleted"] == []


# ── Asking Indigo what uses a device ─────────────────────────────────────────

class _BoostArgumentError(Exception):
    """Boost's own refusal, on an Indigo where it is not a TypeError."""


_BoostArgumentError.__name__ = "ArgumentError"


@pytest.mark.parametrize("refusal_type", [TypeError, _BoostArgumentError])
def test_an_older_indigo_is_asked_again_without_the_group_argument(house, tmp_path, monkeypatch,
                                                                   refusal_type):
    def lookup(elem, **kwargs):
        if kwargs:
            raise refusal_type("did not match C++ signature")
        return house.dependencies("device", [elem])
    monkeypatch.setattr(house.device, "getDependencies", lookup)
    text = refusal(tmp_path, "delete_device", device_id=MOTION)
    assert "Dusk Check" in text and "could not" not in text


def test_a_lookup_that_fails_for_another_reason_is_not_asked_again(house, tmp_path, monkeypatch):
    asked = []

    def lookup(elem, **kwargs):
        asked.append(kwargs)
        raise RuntimeError("the server did not answer")
    monkeypatch.setattr(house.device, "getDependencies", lookup)
    assert "could not ask Indigo" in refusal(tmp_path, "delete_device", device_id=LONE)
    assert asked == [{"includeGroupedElems": False}]


def test_an_older_indigo_that_is_not_a_type_error_refuses_a_grouped_device(house, tmp_path,
                                                                          monkeypatch):
    def delete(elem, **kwargs):
        if kwargs:
            raise _BoostArgumentError("did not match C++ signature")
        house.remove("device", elem, whole_group=True)
    monkeypatch.setattr(house.device, "delete", delete)
    reply = call(tmp_path, "delete_device", device_id=MOTION, confirm=True)
    assert reply["success"] is False and "Sensor Lux" in reply["error"]
    assert len(house.names("device")) == 3


def test_get_dependencies_answers_for_the_one_device_asked_about(house, tmp_path):
    reply = call(tmp_path, "get_dependencies", kind="device", id=MOTION)
    assert reply["success"] is True
    assert [t["ID"] for t in reply["dependencies"]["triggers"]] == [ON_MOTION]


def test_the_reference_search_adds_nothing_that_uses_only_the_rest_of_a_group(house):
    from mcp_server.tools.automation_detail.automation_detail_handler import \
        AutomationDetailHandler
    handler, found, notes = AutomationDetailHandler.__new__(AutomationDetailHandler), [], []
    handler._merge_server_dependencies("device", MOTION, found, notes)
    assert ("trigger", ON_MOTION) in {(r["entity_type"], r["id"]) for r in found}
    assert ("trigger", ON_LUX) not in {(r["entity_type"], r["id"]) for r in found}
    assert notes == []


def test_a_group_that_cannot_be_read_is_not_shown_as_no_group(house):
    from mcp_server.toolsets.devices import present_device
    assert [m["id"] for m in present_device({"id": MOTION}, None)["group"]] == [MOTION, LUX]
    alone = present_device({"id": LONE}, None)
    assert "group" not in alone and "group_note" not in alone
    house.groups_broken = True
    unread = present_device({"id": LONE}, None)
    assert "group" not in unread and "could not read" in unread["group_note"]


# ── What an action group's own delete reaches ────────────────────────────────

def _scene_chain(house, length):
    """SCENE is run by the first of these action groups, that by the next..."""
    before = SCENE
    for n in range(length):
        house.add("action_group", 610000000 + n, f"Chain {n:02d}")
        house.uses.append((("action_group", 610000000 + n), ("action_group", before)))
        before = 610000000 + n
    house.add("trigger", 430000000, "End Of Chain")
    house.uses.append((("trigger", 430000000), ("action_group", before)))


def test_a_chain_of_action_groups_is_followed_to_its_end(house, tmp_path):
    _scene_chain(house, 4)
    text = refusal(tmp_path, "delete_automation", kind="action_group", id=SCENE)
    assert "4 action groups" in text and "End Of Chain" in text and "could not" not in text


def test_a_chain_too_long_to_follow_is_said(house, tmp_path):
    _scene_chain(house, 30)
    text = refusal(tmp_path, "delete_automation", kind="action_group", id=SCENE)
    assert "End Of Chain" not in text and "could not find out what runs every" in text


def test_a_page_that_shows_a_followed_action_group_is_left_out(house, tmp_path):
    house.add("control_page", 700000002, "Scene Buttons")
    house.uses.append((("control_page", 700000002), ("action_group", SCENE)))
    assert "Scene Buttons" not in refusal(tmp_path, "delete_device", device_id=MOTION)


# ── Which object the refusal is about ────────────────────────────────────────

def test_a_name_two_objects_share_names_nothing(house, tmp_path):
    house.add("device", 200000005, "sensor motion")
    # The shared finder's rule: the exact name first, and otherwise only one match.
    assert "Motion Seen" in refusal(tmp_path, "delete_device", device_id="Sensor Motion")
    assert "Motion Seen" not in refusal(tmp_path, "delete_device", device_id="SENSOR Motion")
    assert "Lux Low" in refusal(tmp_path, "delete_device", device_id="sensor lux")


def test_true_is_not_the_name_of_a_variable(house, tmp_path):
    house.add("variable", 300000009, "True")
    house.add("trigger", 400000009, "True Changed", variableId=300000009)
    assert "True Changed" in refusal(tmp_path, "variable_delete", variable_id="True")
    assert "True Changed" not in refusal(tmp_path, "variable_delete", variable_id=True)


@pytest.mark.parametrize("kind,oid", [("device", MOTION), ("variable", AWAY)])
def test_delete_automation_says_nothing_about_a_kind_it_does_not_delete(house, tmp_path, kind,
                                                                        oid):
    text = refusal(tmp_path, "delete_automation", kind=kind, id=oid)
    assert "will go" not in text and "Motion Seen" not in text and "Away Changed" not in text


# ── Reading the groups of a big folder ───────────────────────────────────────

def test_a_folder_whose_groups_take_too_long_to_read_is_refused(house, tmp_path, monkeypatch):
    house.devices[LUX].folderId = PORCH
    for n in range(20):
        house.add("device", 220000000 + n, f"Bulb {n:02d}", folderId=PORCH)
    clock, asked, real = _Clock(lambda: None), [], house.device.getGroupList

    def slow(elem):
        asked.append(elem)
        clock.now += 1.0
        return real(elem)
    monkeypatch.setattr(delete_effects, "time", clock)
    monkeypatch.setattr(house.device, "getGroupList", slow)
    reply = call(tmp_path, "delete_folder", kind="device", folder="Porch",
                 delete_children=True, confirm=True)
    assert reply["success"] is False and "could not tell whether" in reply["error"]
    assert len(asked) < 8 and len(house.names("device")) == 23


def test_a_folder_that_will_be_refused_is_not_looked_into_further(house, tmp_path):
    """Everything else waits while Indigo is asked, and the answer is settled."""
    asked = []
    real = house.dependencies
    house.dependencies = lambda kind, ids: asked.append(ids) or real(kind, ids)
    text = refusal(tmp_path, "delete_folder", kind="device", folder="Porch", delete_children=True)
    assert "With confirm it would still be refused" in text and "Sensor Lux" in text
    assert asked == []


@pytest.mark.parametrize("each, most", [(1.0, 9), (30.0, 1)])
def test_looking_up_what_uses_them_has_a_time_limit(house, tmp_path, monkeypatch, each, most):
    for n in range(24):
        house.add("variable", 310000000 + n, f"flag_{n}", folderId=FLAGS)
    clock, asked, real = _Clock(lambda: None), [], house.dependencies

    def slow(kind, ids):
        asked.append(ids)
        clock.now += each
        return real(kind, ids)
    monkeypatch.setattr(delete_effects, "time", clock)
    house.dependencies = slow
    text = refusal(tmp_path, "delete_folder", kind="variable", folder="Flags",
                   delete_children=True)
    assert len(asked) == most and f"the first {most} of 26 variables only" in text


def test_what_uses_the_device_is_looked_up_even_after_a_slow_group(house, tmp_path, monkeypatch):
    clock, real = _Clock(lambda: None), house.device.getGroupList

    def slow(elem):
        clock.now += 60.0
        return real(elem)
    monkeypatch.setattr(delete_effects, "time", clock)
    monkeypatch.setattr(house.device, "getGroupList", slow)
    text = refusal(tmp_path, "delete_device", device_id=MOTION)
    assert "Dusk Check" in text and "Evening Scene" in text


def test_a_slow_lookup_leaves_a_chain_unfollowed_and_says_so(house, tmp_path, monkeypatch):
    _scene_chain(house, 12)
    clock, real = _Clock(lambda: None), house.dependencies

    def slow(kind, ids):
        clock.now += 2.0
        return real(kind, ids)
    monkeypatch.setattr(delete_effects, "time", clock)
    house.dependencies = slow
    text = refusal(tmp_path, "delete_automation", kind="action_group", id=SCENE)
    assert "Chain 02" in text and "Chain 08" not in text
    assert "could not find out what runs every" in text


# ── A device by its name ─────────────────────────────────────────────────────

def test_a_device_can_be_deleted_by_its_name(house, tmp_path):
    """The refusal finds it by name, so the delete must too."""
    assert "Motion Seen" in refusal(tmp_path, "delete_device", device_id="Sensor Motion")
    reply = call(tmp_path, "delete_device", device_id="Sensor Motion", confirm=True)
    assert reply["success"] is True and reply["device_id"] == MOTION
    assert house.names("device") == ["Desk Plug", "Sensor Lux"]


@pytest.mark.parametrize("asked, why", [("SENSOR Motion", "2 devices are called"),
                                        ("Sensor", "No device is called 'Sensor'"),
                                        ("299999999", "No device has id 299999999")])
def test_a_name_that_is_not_one_device_deletes_nothing(house, tmp_path, asked, why):
    house.add("device", 200000005, "sensor motion")
    reply = call(tmp_path, "delete_device", device_id=asked, confirm=True)
    assert reply["success"] is False and why in reply["error"]
    assert len(house.names("device")) == 4


# ── Copies, again ────────────────────────────────────────────────────────────

def _groups_as(house, monkeypatch, answers):
    """getGroupList that answers from a function of (id, asked after the copy
    was taken out)."""
    taken_out = []
    monkeypatch.setattr(house.device, "ungroupDevice", lambda elem: taken_out.append(elem))
    monkeypatch.setattr(house.device, "getGroupList", lambda elem: answers(elem, bool(taken_out)))
    return taken_out


def test_a_copy_grouped_with_other_devices_only_is_taken_out(house, tmp_path, monkeypatch):
    def duplicate(elem, duplicateName=None):
        copy = house.add("device", 200000009, "Copy")
        house.groups[0].add(copy.id)
        return copy
    monkeypatch.setattr(house.device, "duplicate", duplicate)
    reply = call(tmp_path, "duplicate", kind="device", id=LONE)
    assert reply["shares_group"] is False and house.group(200000009) == [200000009]


def test_a_copy_the_original_still_lists_is_not_out(house, tmp_path, monkeypatch):
    copy_id = LONE + 1
    _groups_as(house, monkeypatch, lambda elem, out: [copy_id] if out and elem == copy_id
               else [MOTION, LUX, copy_id])
    reply = call(tmp_path, "duplicate", kind="device", id=MOTION)
    assert reply["shares_group"] is True and "'the original'" in reply["group_note"]


def test_taking_the_copy_out_must_leave_the_originals_together(house, tmp_path, monkeypatch):
    copy_id = LONE + 1
    _groups_as(house, monkeypatch,
               lambda elem, out: [elem] if out else [MOTION, LUX, copy_id])
    reply = call(tmp_path, "duplicate", kind="device", id=MOTION)
    assert reply["shares_group"] is False
    assert "no longer grouped with 'Sensor Lux'" in reply["group_note"]


def test_an_original_whose_group_cannot_be_read_afterwards_is_said(house, tmp_path, monkeypatch):
    copy_id = LONE + 1

    def answers(elem, out):
        if out and elem == MOTION:
            raise RuntimeError("the server did not answer")
        return [copy_id] if out else [MOTION, LUX, copy_id]
    _groups_as(house, monkeypatch, answers)
    reply = call(tmp_path, "duplicate", kind="device", id=MOTION)
    assert reply["shares_group"] is False and "could not check" in reply["group_note"]
