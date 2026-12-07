#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_webhook_stored_dwell.py
# Description: A webhook saved before the 7-day limit on duration_seconds keeps
#              working after the upgrade with the dwell it was stored with: it
#              loads, arms its timer for that long, is saved back unchanged,
#              and its webhook_list row says why its dwell is over the limit
#              (audit E5). A new webhook is still held to 7 days, and a value
#              no timer can hold is still refused, loudly, not dropped quietly.
# Author:      CliveS & Claude Opus 5.5
# Date:        07-12-2026
# Version:     1.0

import json
import logging
from types import SimpleNamespace

from conftest import dispatch_tool
from mcp_server.security.egress_guard import Allowlist
from mcp_server.tools.webhooks.webhook_handler import WebhookHandler
from mcp_server.webhooks import dwell_timer
from mcp_server.webhooks.subscription_manager import SubscriptionManager
from mcp_server.webhooks.subscription_model import MAX_DWELL_SECONDS, Subscription
from mcp_server.webhooks.subscription_store import SubscriptionStore

_LOG = logging.getLogger("test-webhook-stored-dwell")
_DEVICE = 731850264                       # made up
THIRTY_DAYS = 30 * 24 * 3600


def _store_file(tmp_path, dwell):
    path = tmp_path / "webhooks.json"
    record = Subscription(webhook_url="https://8.8.8.8/hooks/x", entity_type="device",
                          entity_id=_DEVICE, conditions={"onState": True},
                          description="porch").to_dict(include_secrets=True)
    record["duration_seconds"] = dwell
    path.write_text(json.dumps({"version": 1, "subscriptions": [record]}), encoding="utf-8")
    return path


def test_a_stored_dwell_over_the_limit_keeps_working(tmp_path, monkeypatch):
    armed = []

    class _Timer:
        def __init__(self, seconds, fn):
            armed.append(seconds)
            self.daemon = True

        def start(self):
            pass

        def cancel(self):
            pass
    monkeypatch.setattr(dwell_timer.threading, "Timer", _Timer)
    path = _store_file(tmp_path, THIRTY_DAYS)
    store = SubscriptionStore(str(path), logger=_LOG)
    manager = SubscriptionManager(logger=_LOG, store=store, dispatch_callback=lambda s, e: None)
    assert manager.load_from_store() == 1
    sub = manager.list_all()[0]
    assert sub.duration_seconds == THIRTY_DAYS and sub.enabled
    assert not (tmp_path / "webhooks.json.skipped").exists()

    manager.evaluate_device_change({"id": _DEVICE, "name": "P", "onState": False, "states": {}},
                                   {"id": _DEVICE, "name": "P", "onState": True, "states": {}})
    assert armed == [THIRTY_DAYS]

    manager.save()
    saved = json.loads(path.read_text(encoding="utf-8"))["subscriptions"][0]
    assert saved["duration_seconds"] == THIRTY_DAYS
    manager.shutdown()


def test_its_list_row_says_why(tmp_path):
    store = SubscriptionStore(str(_store_file(tmp_path, THIRTY_DAYS)), logger=_LOG)
    manager = SubscriptionManager(logger=_LOG, store=store)
    manager.load_from_store()
    allow = Allowlist.from_entries(["8.8.8.8"])
    handler = WebhookHandler(manager, allowlist_provider=lambda: allow,
                             enabled_provider=lambda: True, logger=_LOG,
                             entity_exists=lambda kind, eid: True)
    listed = dispatch_tool(tmp_path, "webhook_list", {},
                           plugin=SimpleNamespace(webhook_handler=handler))
    row = json.dumps(listed)
    assert "dwell_note" in row and "7 days at most" in row
    manager.shutdown()


def test_a_dwell_inside_the_limit_carries_no_note():
    sub = Subscription(webhook_url="https://8.8.8.8/h", entity_type="device",
                       duration_seconds=MAX_DWELL_SECONDS)
    assert "dwell_note" not in sub.to_dict()


def test_a_dwell_no_timer_can_hold_is_still_skipped_with_a_copy_kept(tmp_path):
    path = _store_file(tmp_path, 10 ** 12)
    assert SubscriptionStore(str(path), logger=_LOG).load() == []
    assert (tmp_path / "webhooks.json.skipped").exists()
