#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_claude_events_and_clear_all.py
# Description: Firing a Claude Event says which triggers were asked, which failed
#              and why, and passes its data only where Indigo takes it. Clearing
#              every webhook asks first and names what it deleted.
# Author:      CliveS & Claude Opus 5.6
# Date:        22-12-2026
# Version:     1.0

import logging
import xml.etree.ElementTree as ET
from types import SimpleNamespace

import pytest

from conftest import SERVER_PLUGIN, dispatch_tool, load_plugin_module
from mcp_server.webhooks.subscription_manager import SubscriptionManager
from mcp_server.webhooks.subscription_model import Subscription


class House:
    def __init__(self, monkeypatch, version="3.8", broken=(), triggers=3):
        self.module = load_plugin_module()
        self.plugin = object.__new__(self.module.Plugin)
        self.plugin.logger = logging.getLogger("test-claude-events")
        self.plugin.event_triggers = {
            n: SimpleNamespace(id=n, name=f"Alert {n}", pluginTypeId="claudeEvent")
            for n in range(1, triggers + 1)}
        self.plugin.event_triggers[99] = SimpleNamespace(id=99, name="Other", pluginTypeId="x")
        self.ran, self.broken = [], broken

        # As Indigo has it: before API 3.7 there is no trigger_data to give.
        def new(trigger, ignoreConditions=False, trigger_data=None):
            self._run(trigger, trigger_data)

        def old(trigger, ignoreConditions=False):
            self._run(trigger, None)
        monkeypatch.setattr(self.module.indigo, "trigger", SimpleNamespace(
            execute=old if version in ("3.6", "3.0", "2.5") else new), raising=False)
        if version is not None:
            monkeypatch.setattr(self.module.indigo.server, "apiVersion", version, raising=False)

    def _run(self, trigger, data):
        if trigger.id in self.broken:
            raise RuntimeError("no such action")
        self.ran.append((trigger.id, data and data["name"]))


def test_every_trigger_is_counted_and_named(monkeypatch):
    reply = House(monkeypatch).plugin.fire_claude_event("sunset", {"a": 1})
    assert reply["success"] is True
    assert (reply["triggers_matched"], reply["triggers_asked"], reply["triggers_failed"]) == (3, 3, 0)
    assert reply["triggers"][0] == {"id": 1, "name": "Alert 1", "asked": True}
    assert "asked" in reply["note"] and "warning" not in reply


def test_one_that_fails_makes_the_call_a_failure_and_the_rest_still_run(monkeypatch):
    house = House(monkeypatch, broken=(2,))
    reply = house.plugin.fire_claude_event("sunset")
    assert [i for i, _ in house.ran] == [1, 3]
    assert reply["success"] is False and reply["triggers_failed"] == 1
    assert "'Alert 2' (2): no such action" in reply["error"]
    assert "do not simply send it again" in reply["error"]


def test_a_trigger_switched_off_meanwhile_does_not_stop_the_rest(monkeypatch):
    house = House(monkeypatch)
    run = house._run

    def _run(trigger, data):
        house.plugin.event_triggers.pop(2, None)      # as triggerStopProcessing does
        run(trigger, data)
    house._run = _run
    assert house.plugin.fire_claude_event("sunset")["triggers_asked"] == 3


def test_all_failing_is_not_called_none_configured(monkeypatch, caplog):
    house = House(monkeypatch, broken=(1, 2, 3))
    with caplog.at_level(logging.INFO):
        reply = house.plugin.fire_claude_event("sunset")
    assert reply["success"] is False and reply["triggers_asked"] == 0
    assert not any("no Indigo triggers" in r.getMessage() for r in caplog.records)
    assert "No enabled trigger" in House(monkeypatch, triggers=0).plugin.fire_claude_event("x")["note"]


@pytest.mark.parametrize("version, passed", [
    ("3.7", True), ("3.8", True), ("3.10", True), ("4.0", True), ("?", True),
    ("3.6", False), ("3.0", False), ("2.5", False)])
def test_the_data_goes_only_where_indigo_takes_it(monkeypatch, version, passed):
    house = House(monkeypatch, version=version, triggers=3 if passed else 1)
    reply = house.plugin.fire_claude_event("sunset")
    assert reply["success"] is True and len(house.ran) == (3 if passed else 1)
    assert {name for _, name in house.ran} == {"sunset" if passed else None}
    assert ("older than 2025.1" in reply.get("warning", "")) is not passed


def test_several_triggers_that_cannot_be_told_the_event_are_not_all_run(monkeypatch, tmp_path):
    """Before Indigo 2025.1 the name cannot be passed, so "sunset" would set off
    the trigger meant for "alarm" as well."""
    house = House(monkeypatch, version="3.6")
    reply = house.plugin.fire_claude_event("sunset")
    assert house.ran == [] and reply["success"] is False
    assert (reply["triggers_matched"], reply["triggers_asked"]) == (3, 0)
    assert "Nothing was run" in reply["error"] and "'Alert 2' (2)" in reply["error"]
    assert "fire_trigger" in reply["error"]


def test_the_tool_says_what_decides_each_trigger(monkeypatch, tmp_path):
    house = House(monkeypatch, broken=(3,))
    records = {1: {"Condition": {"Type": 0}}, 2: {"Condition": {"Type": 3}}}
    from mcp_server.toolsets.automations import fire_indigo_event
    store = SimpleNamespace(get_structure=lambda kind, eid: records.get(eid))
    ctx = SimpleNamespace(plugin=house.plugin, indidb_store=store)
    one, two, three = fire_indigo_event(ctx, "sunset")["triggers"]
    assert one["conditions"] == "always" and two["conditions"] not in ("always", "unknown")
    assert "conditions" not in three
    ctx.indidb_store = None
    assert fire_indigo_event(ctx, "sunset")["triggers"][0]["conditions"] == "unknown"


def test_a_failed_event_reaches_the_caller_with_its_reason(monkeypatch, tmp_path):
    house = House(monkeypatch, broken=(2,))
    from mcp_server import runtime_config
    from mcp_server.security import confirm_gate
    before = runtime_config.get(confirm_gate.ENABLED_KEY)
    runtime_config.configure(**{confirm_gate.ENABLED_KEY: False})
    try:
        reply = dispatch_tool(tmp_path, "fire_indigo_event", {"name": "sunset"}, plugin=house.plugin)
    finally:
        runtime_config.configure(**{confirm_gate.ENABLED_KEY: before})
    assert reply["success"] is False and "no such action" in reply["error"]


# ── Clear All Event Webhook Subscriptions ────────────────────────────────────

class Store:
    full = False

    def save(self, subs):
        if self.full:
            raise OSError("no space")


@pytest.fixture
def webhooks(monkeypatch):
    module = load_plugin_module()
    plugin, store, logged = object.__new__(module.Plugin), Store(), []
    plugin.logger = logging.getLogger("test-clear-all")
    plugin.webhook_manager = SubscriptionManager(logger=plugin.logger, store=store)
    monkeypatch.setattr(module.indigo.server, "log", lambda text, **kw: logged.append(text),
                        raising=False)
    subs = [plugin.webhook_manager.add(Subscription(
        webhook_url="https://a.example/SECRETPATH", entity_type=kind, entity_id=eid,
        conditions={"any_change": True})) for kind, eid in (("device", 7), ("variable", None))]
    return plugin, store, subs, logged


def test_the_menu_item_opens_a_box_with_a_warning_and_a_delete_button():
    item = next(i for i in ET.parse(f"{SERVER_PLUGIN}/MenuItems.xml").getroot().iter("MenuItem")
                if i.get("id") == "clear_webhooks")
    assert item.findtext("ButtonTitle") == "Delete" and item.findtext("Name").endswith("...")
    (field,) = item.find("ConfigUI").iter("Field")
    assert field.get("type") == "label" and "cannot be undone" in field.findtext("Label")


def test_each_one_deleted_is_named_and_no_key_is_shown(webhooks):
    plugin, _, subs, logged = webhooks
    assert plugin.clear_webhooks_menu({}, "clear_webhooks") is True
    assert plugin.webhook_manager.count() == 0
    text = "\n".join(logged)
    assert f"{subs[0].subscription_id}, which watched device 7" in text
    assert f"{subs[1].subscription_id}, which watched every variable" in text
    assert "Cleared 2" in text and "SECRETPATH" not in text
    assert not any(s.signing_key in text or s.listening for s in subs)


def test_a_clear_that_could_not_be_saved_says_so(webhooks, caplog):
    plugin, store, _, _ = webhooks
    store.full = True
    with caplog.at_level(logging.ERROR):
        plugin.clear_webhooks_menu({}, "clear_webhooks")
    assert plugin.webhook_manager.count() == 0
    assert any("may come back after a restart" in r.getMessage() for r in caplog.records)
