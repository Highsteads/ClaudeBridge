#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_automation_names_and_conditions.py
# Description: Deep review batch D, findings 119, 120 and 126. A name shared by
#              two triggers, schedules or action groups is refused rather than
#              acted on for whichever came first; execute_schedule_now takes a
#              name; and a fired trigger or a run schedule says when it has a
#              condition, since Indigo runs its actions only if that passes.
# Author:      CliveS & Claude Opus 5.5
# Date:        07-12-2026
# Version:     1.0

import logging
import sys
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from conftest import call_tool


class _Coll(dict):
    """indigo.triggers and friends: keyed by id, iterates ids."""


def _obj(oid, name, enabled=True):
    return SimpleNamespace(id=oid, name=name, enabled=enabled)


@pytest.fixture
def ind(monkeypatch):
    mod = sys.modules["indigo"]
    trig = _Coll({48213371: _obj(48213371, "Porch Motion"),
                  59102284: _obj(59102284, "porch motion"),
                  73310452: _obj(73310452, "Hall Motion"),
                  73310453: _obj(73310453, "Hall Motion")})
    sched = _Coll({61120937: _obj(61120937, "Night Check"),
                   61120938: _obj(61120938, "Night Check"),
                   61120939: _obj(61120939, "Morning")})
    groups = _Coll({81234567: _obj(81234567, "All Off"),
                    81234568: _obj(81234568, "All Off")})
    monkeypatch.setattr(mod, "triggers", trig, raising=False)
    monkeypatch.setattr(mod, "schedules", sched, raising=False)
    monkeypatch.setattr(mod, "actionGroups", groups, raising=False)
    trigger_ns, schedule_ns = MagicMock(), MagicMock()
    monkeypatch.setattr(mod, "trigger", trigger_ns, raising=False)
    monkeypatch.setattr(mod, "schedule", schedule_ns, raising=False)
    return SimpleNamespace(trigger=trigger_ns, schedule=schedule_ns)


class _Store:
    def __init__(self, records):
        self.records = records

    def get_structure(self, kind, oid):
        return self.records.get((kind, oid))


def _ctx(store=None):
    from mcp_server.tools.extended_tools.extended_tools_handler import ExtendedToolsHandler
    from mcp_server.tools.schedule_control.schedule_control_handler import (
        ScheduleControlHandler)
    log = logging.getLogger("test-automation-names")
    ctx = SimpleNamespace(logger=log,
                          schedule_control_handler=ScheduleControlHandler(MagicMock(), log),
                          extended_tools_handler=ExtendedToolsHandler(MagicMock(), log),
                          action_control_handler=MagicMock())
    if store is not None:
        ctx.indidb_store = store
    return ctx


# ── 120: a shared name is refused ─────────────────────────────────────────────

def test_fire_trigger_refuses_a_name_two_triggers_share(ind):
    reply = call_tool(_ctx(), "fire_trigger", trigger_id="Hall Motion")
    assert reply["success"] is False
    assert "73310452" in reply["error"] and "73310453" in reply["error"]
    ind.trigger.execute.assert_not_called()


def test_a_name_differing_only_in_case_picks_the_exact_one(ind):
    reply = call_tool(_ctx(_Store({})), "fire_trigger", trigger_id="porch motion")
    assert reply["success"] is True
    assert reply["trigger_id"] == 59102284


def test_disable_trigger_refuses_a_shared_name(ind):
    reply = call_tool(_ctx(), "set_enabled", kind="trigger", id="Hall Motion", enabled=False)
    assert reply["success"] is False
    ind.trigger.enable.assert_not_called()


def test_action_execute_group_refuses_a_shared_name(ind):
    from mcp_server.tools.action_control import ActionControlHandler
    ctx = _ctx()
    ctx.action_control_handler = ActionControlHandler(MagicMock(), logging.getLogger("t"))
    reply = call_tool(ctx, "action_execute_group", action_group_id="All Off")
    assert reply["success"] is False
    assert "81234567" in reply["error"]
    ctx.action_control_handler.data_provider.execute_action_group.assert_not_called()


def test_remove_delayed_actions_refuses_a_shared_schedule_name(ind):
    reply = call_tool(_ctx(), "remove_delayed_actions", kind="schedule", id="Night Check")
    assert reply["success"] is False
    assert "61120937" in reply["error"]
    ind.schedule.removeDelayedActions.assert_not_called()


# ── 126: execute_schedule_now takes a name ────────────────────────────────────

def test_execute_schedule_now_runs_a_schedule_named(ind):
    reply = call_tool(_ctx(_Store({})), "execute_schedule_now", schedule_id="Morning")
    assert reply["success"] is True
    assert reply["schedule_id"] == 61120939
    assert reply["enabled"] is True
    ind.schedule.execute.assert_called_once()


def test_execute_schedule_now_refuses_a_shared_name(ind):
    reply = call_tool(_ctx(), "execute_schedule_now", schedule_id="Night Check")
    assert reply["success"] is False
    ind.schedule.execute.assert_not_called()


# ── 119: a condition is named in the reply ────────────────────────────────────

def test_fire_trigger_says_when_the_trigger_has_a_condition(ind):
    store = _Store({("trigger", 48213371): {"Condition": {"Type": 1}}})
    reply = call_tool(_ctx(store), "fire_trigger", trigger_id=48213371)
    assert reply["success"] is True
    assert reply["conditions"] == "only if dark (night)"
    assert "only if the condition passes" in reply["note"]


def test_fire_trigger_with_no_condition_says_always(ind):
    store = _Store({("trigger", 48213371): {"Condition": {"Type": 0}}})
    reply = call_tool(_ctx(store), "fire_trigger", trigger_id=48213371)
    assert reply["conditions"] == "always"
    assert "note" not in reply


def test_an_unreadable_structure_is_said_not_hidden(ind):
    reply = call_tool(_ctx(_Store({})), "fire_trigger", trigger_id=48213371)
    assert reply["success"] is True
    assert reply["conditions"] == "unknown"
    assert "could not read" in reply["note"]


def test_execute_schedule_now_names_the_condition_unless_bypassed(ind):
    store = _Store({("schedule", 61120939): {"Condition": {"Type": 3}}})
    reply = call_tool(_ctx(store), "execute_schedule_now", schedule_id=61120939)
    assert reply["conditions"] == "variable comparison"
    bypass = call_tool(_ctx(store), "execute_schedule_now", schedule_id=61120939,
                       ignore_conditions=True)
    assert "conditions" not in bypass
