#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_webhook_wiring.py
# Description: The webhook checks as plugin.py puts them together: made through
#              _init_webhooks, against devices and variables that behave as
#              Indigo's do. A check nobody is given is a check nobody makes.
# Author:      CliveS & Claude Opus 5.6
# Date:        22-12-2026
# Version:     1.0

import json
import logging
from types import SimpleNamespace

import pytest

from conftest import load_plugin_module
from mcp_server.webhooks.event_model import PLUGIN_ID
from mcp_server.webhooks.subscription_model import QUARANTINE_AFTER

_LOG = logging.getLogger("test-webhook-wiring")


class Device:
    """As Indigo hands one over: attributes, and dict() of it copies it all."""

    def __init__(self, dev_id, name, states, plugin="x.y", readable=True):
        self.id, self.name, self.pluginId, self.readable = dev_id, name, plugin, readable
        self._all = {"id": dev_id, "name": name, "pluginId": plugin, "states": states}

    def keys(self):
        if not self.readable:
            raise RuntimeError("busy")
        return self._all.keys()

    def __getitem__(self, key):
        return self._all[key]


class Collection:
    """indigo.devices and indigo.variables: found by id, walked by value."""

    def __init__(self, *items):
        self._items = {item.id: item for item in items}

    def __contains__(self, item_id):
        return item_id in self._items

    def __getitem__(self, item_id):
        return self._items[item_id]

    def __len__(self):
        return len(self._items)

    def __iter__(self):
        return iter(self._items.values())

    def iter(self, which=""):
        return [d for d in self if d.pluginId == PLUGIN_ID]

    def subscribeToChanges(self):
        pass


@pytest.fixture
def house(monkeypatch, tmp_path):
    module = load_plugin_module()
    indigo = module.indigo
    ours = Device(13, "Bridge", {"serverStatus": "Running"}, PLUGIN_ID)
    monkeypatch.setattr(indigo, "devices", Collection(Device(11, "Porch", {"battery": 80}), ours))
    monkeypatch.setattr(indigo, "variables", Collection(Device(21, "House_Mode", {})))
    monkeypatch.setattr(indigo, "server",
                        SimpleNamespace(getInstallFolderPath=lambda: str(tmp_path)))
    monkeypatch.setattr(module, "WEBHOOK_ALLOWLIST", [])
    plugin = object.__new__(module.Plugin)
    plugin.pluginId, plugin.logger, plugin.mcp_handler = PLUGIN_ID, _LOG, None
    plugin.webhook_dispatcher = None
    plugin.pluginPrefs = {"webhooks_enabled": True, "webhook_allowlist": "8.8.8.8"}

    def create(conditions, **more):
        return plugin.webhook_handler.create_subscription(
            webhook_url="https://8.8.8.8/h", entity_type=more.pop("entity_type", "device"),
            conditions=conditions, **more)
    yield SimpleNamespace(plugin=plugin, module=module, indigo=indigo, create=create,
                          store=tmp_path / "Preferences/Plugins" / PLUGIN_ID / "webhooks.json")
    if plugin.webhook_dispatcher is not None:
        plugin.webhook_dispatcher.stop()


def _saved(house, **more):
    """One webhook on disk before the plugin starts."""
    house.store.parent.mkdir(parents=True, exist_ok=True)
    house.store.write_text(json.dumps({"version": 1, "subscriptions": [{
        "subscription_id": "01OLD", "webhook_url": "https://8.8.8.8/h", "entity_type": "device",
        "entity_id": 11, "conditions": {"battery": 5}, "signing_key": "k" * 43, **more}]}))


def test_a_new_webhook_is_checked_against_the_devices(house):
    house.plugin._init_webhooks()
    reply = house.create({"batery": 5}, entity_id=11)
    assert "Names like it there: battery" in reply["error"]
    assert "no device with id 12" in house.create({"battery": 5}, entity_id=12)["error"]
    assert "no variable with id 11" in house.create({"value": "x"}, entity_id=11,
                                                    entity_type="variable")["error"]
    assert "its own device" in house.create({"any_change": True}, entity_id=13)["error"]
    assert house.create({"battery": 5}, entity_id=11)["success"] is True


def test_a_new_webhook_on_every_device_is_checked_against_them_all(house, monkeypatch):
    house.plugin._init_webhooks()
    assert "no device has" in house.create({"batery": 5})["error"]
    assert "no device has" in house.create({"serverStatus": "Stopped"})["error"]    # ours alone
    assert house.create({"battery": 5})["success"] is True
    monkeypatch.setattr(house.indigo, "devices", Collection(
        Device(11, "Porch", {"battery": 80}), Device(12, "Loft", {}, readable=False)))
    assert "1 device(s) could not be read" in house.create({"humidity": 5})["error"]


@pytest.mark.parametrize("saved", [{"entity_id": 11}, {"entity_id": None}])
def test_a_saved_webhook_is_checked_against_the_devices(house, monkeypatch, caplog, saved):
    _saved(house, conditions={"batery": 5}, **saved)
    house.plugin._init_webhooks()
    assert "Names like it" in caplog.text
    (row,) = house.plugin.webhook_handler.list_subscriptions()["subscriptions"]
    assert "battery" in row["conditions_problem"]
    printed = []
    monkeypatch.setattr(house.module, "server_log", printed.append)
    house.plugin.list_webhooks_menu()
    assert any("Names like it" in line for line in printed)


def test_a_quarantine_is_not_lifted_for_a_device_that_is_gone(house):
    _saved(house, entity_id=12, enabled=False, stats={"consecutive_failures": QUARANTINE_AFTER})
    house.plugin._init_webhooks()
    assert house.plugin.webhook_manager.reenable_quarantined() == []
    assert house.plugin.webhook_manager.get("01OLD").deleted


# ── the allow-list ───────────────────────────────────────────────────────────

def test_an_allow_list_given_as_one_text_is_read(house, monkeypatch):
    monkeypatch.setattr(house.module, "WEBHOOK_ALLOWLIST", "9.9.9.9, hooks.example.com")
    house.plugin._init_webhooks()
    allow = house.plugin._webhook_allowlist_provider()
    assert allow.ip_literals == {"8.8.8.8", "9.9.9.9"} and allow.hosts == {"hooks.example.com"}


def test_an_entry_that_cannot_be_used_is_named_at_start_while_webhooks_are_on(house, caplog):
    house.plugin.pluginPrefs["webhook_allowlist"] = "8.8.8.8, https://a.example/KEY"
    house.plugin._init_webhooks()
    assert "write a.example" in caplog.text and "KEY" not in caplog.text


def test_and_not_before_webhooks_are_switched_on(house, caplog):
    house.plugin.pluginPrefs.update(webhooks_enabled=False,
                                    webhook_allowlist="8.8.8.8, https://a.example/b")
    house.plugin._init_webhooks()
    assert "is not used" not in caplog.text
    house.plugin.pluginPrefs["webhooks_enabled"] = True
    house.plugin._reconfigure_webhooks()
    assert "write a.example" in caplog.text


# ── start-up ─────────────────────────────────────────────────────────────────

def test_starting_switches_off_a_webhook_whose_device_has_gone(house, monkeypatch, caplog):
    _saved(house, entity_id=12)
    plugin, module = house.plugin, house.module
    plugin.rate_limit_per_minute, plugin.rate_limit_per_day, plugin.cache_ttl_seconds = 120, 5000, 60
    plugin.allow_destructive_delete, plugin.pluginVersion = False, "test"
    quiet = SimpleNamespace(find_own_names=lambda: None, _tools={}, stop=lambda: None)
    monkeypatch.setattr(module, "IndigoDataProvider", lambda **kw: None)
    monkeypatch.setattr(module, "MCPHandler", lambda **kw: quiet)
    monkeypatch.setattr(plugin, "_configure_claude_code", lambda: None, raising=False)
    monkeypatch.setattr(plugin, "_get_mcp_client_urls", lambda: [{"label": "x", "url": "y"}],
                        raising=False)
    for device in house.indigo.devices:
        device.deviceTypeId = "mcpServer"
    monkeypatch.setattr(house.indigo, "actionGroups", Collection())
    plugin.startup()
    assert plugin.mcp_handler is quiet, caplog.text
    assert plugin.webhook_manager.get("01OLD").deleted and "it watched (12) was deleted" in caplog.text
