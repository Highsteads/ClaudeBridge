#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_webhook_conditions_can_fire.py
# Description: webhook_create refuses conditions that nothing in the house could
#              ever meet, and says which state was probably meant.
# Author:      CliveS & Claude Opus 5.6
# Date:        22-12-2026
# Version:     1.0

import logging
from types import SimpleNamespace

import pytest

from conftest import dispatch_tool
from mcp_server.security.egress_guard import Allowlist
from mcp_server.security.secret_redactor import SecretRedactor
from mcp_server.tools.webhooks.webhook_handler import WebhookHandler
from mcp_server.webhooks.event_model import PLUGIN_ID
from mcp_server.webhooks.subscription_manager import SubscriptionManager
from mcp_server.webhooks.subscription_model import Subscription

_LOG = logging.getLogger("test-webhook-conditions")

HOUSE = {
    11: {"id": 11, "name": "Porch", "pluginId": "x.y", "onState": False, "errorState": "",
         "states": {"onOffState": False, "battery": 80, "mode": "auto", "mode.auto": True}},
    12: {"id": 12, "name": "Loft", "pluginId": "x.y", "states": {"humidity": 50}},
    13: {"id": 13, "name": "Bridge", "pluginId": PLUGIN_ID, "states": {"serverStatus": "Running"}},
}
VARIABLE = {"id": 21, "name": "House_Mode", "value": "home", "folderId": 0}


class Rig:
    def __init__(self, tmp_path):
        self.tmp_path = tmp_path
        self.manager = SubscriptionManager(logger=_LOG)
        self.devices = [HOUSE[11], HOUSE[12]]
        allow = Allowlist.from_entries(["8.8.8.8"])
        self.handler = WebhookHandler(
            self.manager, allowlist_provider=lambda: allow, enabled_provider=lambda: True,
            logger=_LOG, entity_reader=self.read, every_device=lambda: iter(self.devices))

    def read(self, kind, eid):
        return HOUSE.get(eid) if kind == "device" else VARIABLE if eid == 21 else None

    def create(self, conditions, **args):
        call = {"webhook_url": "https://8.8.8.8/h", "entity_type": "device",
                "conditions": conditions, **args}
        return dispatch_tool(self.tmp_path, "webhook_create", call,
                             plugin=SimpleNamespace(webhook_handler=self.handler),
                             _secret_redactor=SecretRedactor(str(self.tmp_path / "none.py"),
                                                             str(self.tmp_path / "none.json")))


@pytest.fixture
def rig(tmp_path):
    return Rig(tmp_path)


@pytest.mark.parametrize("conditions, words", [
    ({"onstate": True}, "onState"),
    ({"batery": {"lt": 20}}, "battery"),
    ({"zebra": 1}, "onOffState, battery, mode"),
    ({"battery": {}}, "is empty"),
    ({"battery": [1, 2]}, "a list or an object"),
    ({"battery": {"eq": [80]}}, "a list or an object"),
    ({"battery": {"lt": "low"}}, "needs a number"),
    ({"battery": {"lt": None}}, "needs a number"),
    ({"battery": {"gt": "inf"}}, "finite number"),
    ({"battery": {"gt": 50, "lt": 20}}, "above one limit"),
    ({"battery": {"gte": 50, "lt": 50}}, "above one limit"),
    ({"states": {"battery": 5}}, "name the state itself"),
    ({"battery": 1, "states.battery": 2}, "named twice"),
])
def test_what_can_never_fire_is_refused_with_the_name_meant(rig, conditions, words):
    reply = rig.create(conditions, entity_id=11)
    assert reply["success"] is False and words in reply["error"], reply
    assert rig.manager.count() == 0


@pytest.mark.parametrize("conditions", [
    {"onState": True}, {"battery": {"lt": "20"}}, {"battery": {"gte": 20, "lte": 20}},
    {"mode.auto": True}, {"errorState": {"ne": ""}}, {"any_change": True}, {"battery": None},
])
def test_what_can_fire_is_taken(rig, conditions):
    assert rig.create(conditions, entity_id=11)["success"] is True


def test_a_name_copied_from_a_message_works(rig):
    assert rig.create({"states.battery": {"lt": 20}}, entity_id=11)["success"] is True
    low = {**HOUSE[11], "states": {**HOUSE[11]["states"], "battery": 10}}
    assert len(rig.manager.evaluate_device_change(HOUSE[11], low)) == 1


def test_our_own_device_is_refused(rig):
    reply = rig.create({"serverStatus": "Stopped"}, entity_id=13)
    assert reply["success"] is False and "its own device" in reply["error"]


def test_every_device_needs_one_with_the_state(rig):
    assert rig.create({"humidity": {"gt": 70}})["success"] is True
    reply = rig.create({"humidty": {"gt": 70}})
    assert reply["success"] is False and "no device has" in reply["error"]
    assert "humidity" in reply["error"]
    reply = rig.create({"humidity": {"gt": 70}, "battery": {"lt": 20}})
    assert reply["success"] is False and "no one device has all" in reply["error"]
    assert rig.create({"any_change": True})["success"] is True


def test_an_unread_device_is_not_an_answer(rig):
    rig.devices = [HOUSE[12], None]
    reply = rig.create({"battery": {"lt": 20}})
    assert reply["success"] is False and "could not be read" in reply["error"]
    assert "no device has" not in reply["error"]


@pytest.mark.parametrize("conditions", [
    {"name": "x"}, {"folderId": 3}, {"value": "home", "name": "House_Mode"}])
@pytest.mark.parametrize("eid", [21, None])
def test_a_variable_is_watched_by_its_value(rig, conditions, eid):
    args = {} if eid is None else {"entity_id": eid}
    reply = rig.create(conditions, entity_type="variable", **args)
    assert reply["success"] is False and "only be on its value" in reply["error"]
    for good in ({"value": "away"}, {"any_change": True}):
        assert rig.create(good, entity_type="variable", **args)["success"] is True


def test_a_failed_look_up_is_not_called_missing(rig):
    def broken(kind, eid):
        raise RuntimeError("busy")
    rig.handler._entity_reader = broken
    reply = rig.create({"onState": True}, entity_id=11)
    assert reply["success"] is False and "could not check device 11" in reply["error"]


def test_a_stored_one_that_can_never_fire_is_flagged_and_kept():
    def flagged(kind, conditions):
        sub = Subscription.from_dict({"webhook_url": "https://8.8.8.8/h", "entity_type": kind,
                                      "conditions": conditions})
        assert sub.enabled
        return "conditions_problem" in sub.to_dict()
    assert flagged("device", {"battery": {"lt": "low"}})
    assert flagged("device", {"states.battery": 1})
    assert flagged("variable", {"name": "x"})
    assert not flagged("variable", {"value": "a", "name": "x"})       # this one can be met
    assert not flagged("device", {"any_change": True, "states": {"a": 1}})
    assert not flagged("device", {"battery": {"lt": 20}})
    assert flagged("device", {})
    assert flagged("device", {"any_change": False, "onState": True})
    assert flagged("variable", {"any_change": "yes", "value": "a"}) is False      # taken as true


# ── saved by an earlier version, which did not look at the device ────────────

def _saved(rig, conditions, eid=11, kind="device"):
    """The list's row for a webhook that was on disk already, and what the log
    says of it when it is loaded."""
    said = []
    log = SimpleNamespace(info=lambda *a: None, debug=lambda *a: None, warning=said.append)
    sub = Subscription.from_dict({"webhook_url": "https://8.8.8.8/h", "entity_type": kind,
                                  "entity_id": eid, "conditions": conditions})
    manager = SubscriptionManager(
        logger=log, store=SimpleNamespace(load=lambda: [sub], save=lambda subs: None),
        entity_reader=rig.read, every_device=lambda: iter(rig.devices))
    manager.load_from_store()
    rig.handler._manager = manager
    row = rig.handler.list_subscriptions()["subscriptions"][0]
    assert row == rig.handler.list_subscriptions(sub.subscription_id)["subscription"]
    assert sub.enabled and len(said) == ("conditions_problem" in row)
    assert row["state"] == ("cannot fire: see conditions_problem" if said else "working")
    assert ".." not in row.get("conditions_problem", "")
    return row.get("conditions_problem", ""), said


@pytest.mark.parametrize("conditions, eid, words", [
    ({"onstate": True}, 11, "Names like it there: onState"),
    ({"humidty": {"gt": 70}}, None, "Names like it: humidity"),
    ({"humidity": {"gt": 70}, "battery": {"lt": 20}}, None, "no one device has all"),
    ({"serverStatus": "Stopped"}, 13, "its own device"),
    ({"any_change": True}, 13, "its own device"),
])
def test_a_saved_one_nothing_can_meet_now_is_flagged(rig, conditions, eid, words):
    problem, said = _saved(rig, conditions, eid)
    assert words in problem and words in said[0]
    assert "cannot fire" in problem and "create the webhook then" not in problem


@pytest.mark.parametrize("conditions, eid, kind", [
    ({"onState": True}, 11, "device"), ({"humidity": 5}, None, "device"),
    ({"any_change": True, "onstate": True}, 11, "device"),     # fires on any change
    ({"any_change": True, "onstate": True}, None, "device"),
    ({"onstate": True}, 99, "device"),                         # gone: said elsewhere
    ({"value": "a"}, 21, "variable"),
])
def test_a_saved_one_that_can_fire_is_not_flagged(rig, conditions, eid, kind):
    assert _saved(rig, conditions, eid, kind) == ("", [])


def test_a_saved_one_is_not_flagged_when_the_devices_cannot_be_read(rig):
    rig.devices = [HOUSE[12], None]
    assert _saved(rig, {"battery": 1}, None) == ("", [])

    def broken(kind, eid):
        raise RuntimeError("busy")
    rig.read = broken
    assert _saved(rig, {"onstate": True}) == ("", [])
