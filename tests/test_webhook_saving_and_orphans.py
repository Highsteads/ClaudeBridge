#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_webhook_saving_and_orphans.py
# Description: A webhook change that could not be saved says so; a webhook whose
#              device went while the plugin was stopped is switched off; files
#              written by earlier versions still load and deliver; and each
#              any_change webhook is judged by itself.
# Author:      CliveS & Claude Opus 5.6
# Date:        22-12-2026
# Version:     1.0

import json
import logging
import threading

import pytest

from mcp_server.security.egress_guard import Allowlist
from mcp_server.tools.webhooks.webhook_handler import WebhookHandler
from mcp_server.webhooks.subscription_manager import SubscriptionManager
from mcp_server.webhooks.subscription_model import QUARANTINE_AFTER, Subscription
from mcp_server.webhooks.subscription_store import SubscriptionStore
from webhook_rig import Rig

_LOG = logging.getLogger("test-webhook-saving")


class Store(SubscriptionStore):
    full = False

    def save(self, subscriptions):
        if self.full:
            raise OSError("No space left on device")
        super().save(subscriptions)


@pytest.fixture
def house(tmp_path):
    store = Store(str(tmp_path / "webhooks.json"), logger=_LOG)
    manager = SubscriptionManager(logger=_LOG, store=store)
    allow = Allowlist.from_entries(["8.8.8.8"])
    handler = WebhookHandler(manager, allowlist_provider=lambda: allow,
                             enabled_provider=lambda: True, logger=_LOG)
    return store, manager, handler


def _create(handler):
    return handler.create_subscription(webhook_url="https://8.8.8.8/h", entity_type="device",
                                       conditions={"onState": True}, entity_id=5)


# ── saving ───────────────────────────────────────────────────────────────────

def test_a_webhook_that_cannot_be_saved_is_not_made(house):
    store, manager, handler = house
    store.full = True
    made, add = [], manager.add
    manager.add = lambda sub: (made.append(sub), add(sub))[1]
    reply = _create(handler)
    assert reply["success"] is False and "could not be saved" in reply["error"]
    assert "signing_key" not in reply and reply["argument_refused"] is True
    assert not made[0].listening          # nor does a message already on its way go out
    assert manager.count() == 0 and not manager.watches("device", 5)


def test_a_delete_that_cannot_be_saved_says_so_and_can_be_asked_again(house):
    store, manager, handler = house
    sid = _create(handler)["subscription_id"]
    sub = manager.get(sid)
    store.full = True
    reply = handler.delete_subscription(sid)
    assert reply["persisted"] is False and "may come back after a restart" in reply["warning"]
    assert not sub.listening and not manager.watches("device", 5)
    assert len(store.load()) == 1
    assert handler.delete_subscription(sid)["persisted"] is False        # still no room
    store.full = False
    assert handler.delete_subscription(sid) == {"success": True, "deleted": sid,
                                                "persisted": True}
    assert store.load() == []
    assert handler.delete_subscription(sid)["success"] is False          # now there is none


def test_any_later_save_finishes_the_delete(house):
    store, manager, handler = house
    sid = _create(handler)["subscription_id"]
    store.full = True
    handler.delete_subscription(sid)
    store.full = False
    manager.save()
    assert store.load() == [] and handler.delete_subscription(sid)["success"] is False


def test_a_delete_made_during_a_save_is_not_taken_as_saved(house):
    store, manager, handler = house
    sid = _create(handler)["subscription_id"]
    real, others = store.save, []

    def save(subscriptions):
        store.save = real
        others.append(threading.Thread(target=manager.remove, args=(sid,)))
        others[0].start()
        while manager.get(sid) is not None:        # deleted, and waiting to save
            threading.Event().wait(0.002)
        real(subscriptions)                        # still holds the one deleted
        store.full = True
    store.save = save
    manager.save()
    others[0].join(5)
    assert len(store.load()) == 1
    assert handler.delete_subscription(sid)["persisted"] is False
    store.full = False
    assert handler.delete_subscription(sid)["persisted"] is True and store.load() == []


# ── deleted while nobody was listening ───────────────────────────────────────

def _with_gone(gone):
    manager = SubscriptionManager(logger=_LOG, entity_gone=gone)
    subs = [manager.add(Subscription(webhook_url="https://8.8.8.8/h", entity_type=kind,
                                     entity_id=eid, conditions={"any_change": True}))
            for kind, eid in (("device", 1), ("device", 2), ("variable", 1), ("device", None))]
    return manager, subs


def test_a_webhook_for_something_deleted_meanwhile_is_switched_off():
    manager, subs = _with_gone(lambda kind, eid: (kind, eid) == ("device", 1))
    assert manager.switch_off_orphans() == [subs[0].subscription_id]
    assert [s.enabled for s in subs] == [False, True, True, True]
    assert "no longer exists" in subs[0].to_dict()["state"]
    assert manager.switch_off_orphans() == []                            # said once


def test_not_being_able_to_tell_switches_nothing_off():
    def broken(kind, eid):
        raise RuntimeError("not ready")
    manager, subs = _with_gone(broken)
    assert manager.switch_off_orphans() == [] and all(s.enabled for s in subs)


def _quarantine(sub):
    for _ in range(QUARANTINE_AFTER):
        sub.record_failure("receiver 404", http_status=404)
    assert sub.quarantined


def test_lifting_a_quarantine_does_not_bring_back_a_webhook_for_a_deleted_device():
    # Deleted while the plugin ran, and deleted while it did not.
    manager, subs = _with_gone(lambda kind, eid: (kind, eid) == ("device", 2))
    for sub in subs[:3]:
        _quarantine(sub)
    manager.entity_deleted("device", 1)
    assert manager.reenable_quarantined() == [subs[2].subscription_id]
    assert not subs[0].enabled and not subs[1].enabled


def test_the_plugin_says_gone_only_of_a_collection_that_answers(monkeypatch):
    from conftest import load_plugin_module
    module = load_plugin_module()
    gone = module.Plugin._webhook_entity_gone
    monkeypatch.setattr(module.indigo, "devices", {7: object()})
    monkeypatch.setattr(module.indigo, "variables", {})
    assert gone("device", 8) is True and gone("device", 7) is False
    assert gone("variable", 8) is False                                  # empty: cannot tell


# ── files written by earlier versions ────────────────────────────────────────

def _old_record(**more):
    """One subscription as 3.14.0 wrote it."""
    return {"subscription_id": "01OLD", "webhook_url": "https://leak.example/hook",
            "entity_type": "device", "entity_id": 5, "conditions": {"onState": True},
            "verify_ssl": True, "duration_seconds": None, "max_fires": None,
            "max_body_bytes": 65536, "description": "porch", "enabled": True,
            "created_at": "2026-12-01T10:00:00+00:00",
            "stats": {"fires": 3, "successful_fires": 3, "last_fired_at": None,
                      "last_success_at": None, "last_failure_at": None,
                      "last_http_status": 200, "consecutive_failures": 0, "errors": 0,
                      "last_error": None, **more.pop("stats", {})},
            "auth_token": "", "signing_key": "k" * 43, **more}


@pytest.mark.parametrize("stats", [{}, {"switched_off": None}])       # 3.14.0, then 3.14.1
def test_a_file_from_an_earlier_version_loads_and_delivers(tmp_path, monkeypatch, stats):
    path = tmp_path / "webhooks.json"
    path.write_text(json.dumps({"version": 1, "subscriptions": [_old_record(stats=stats)]}))
    rig = Rig(monkeypatch)
    rig.manager._store = SubscriptionStore(str(path), logger=_LOG)
    assert rig.manager.load_from_store() == 1
    off, on = ({"id": 5, "name": "Porch", "onState": v, "states": {}} for v in (False, True))
    for sub, event in rig.manager.evaluate_device_change(off, on):
        rig.dispatcher.dispatch(sub, event)
    rig.run(0)
    assert len(rig.taken) == 1
    sub = rig.manager.get("01OLD")
    assert sub.signing_key == "k" * 43 and sub.stats["fires"] == 4
    assert sub.to_dict()["state"] == "working"


def test_a_webhook_an_earlier_version_switched_off_can_be_put_back_on(tmp_path):
    path = tmp_path / "webhooks.json"
    path.write_text(json.dumps({"version": 1, "subscriptions": [_old_record(
        enabled=False, stats={"consecutive_failures": 5, "last_error": "receiver 500"})]}))
    manager = SubscriptionManager(logger=_LOG, store=SubscriptionStore(str(path), logger=_LOG))
    manager.load_from_store()
    assert manager.reenable_quarantined() == ["01OLD"]


@pytest.mark.parametrize("bad", ["onState", [], "", 3])
def test_a_stored_webhook_with_odd_conditions_does_not_stop_the_others(tmp_path, bad):
    path = tmp_path / "webhooks.json"
    path.write_text(json.dumps({"version": 1, "subscriptions": [
        _old_record(subscription_id="01BAD", conditions=bad), _old_record()]}))
    manager = SubscriptionManager(logger=_LOG, store=SubscriptionStore(str(path), logger=_LOG))
    assert manager.load_from_store() == 1 and (tmp_path / "webhooks.json.skipped").exists()
    off, on = ({"id": 5, "name": "Porch", "onState": v, "states": {}} for v in (False, True))
    assert len(manager.evaluate_device_change(off, on)) == 1


# ── any_change ───────────────────────────────────────────────────────────────

def _device(**more):
    return {"id": 5, "name": "Porch", "onState": False, "errorState": "", "enabled": True,
            "description": "", "states": {"battery": 80}, **more}


def _any(manager):
    return manager.add(Subscription(webhook_url="https://8.8.8.8/h", entity_type="device",
                                    conditions={"any_change": True}))


def test_any_change_does_not_depend_on_what_others_watch():
    alone, beside = SubscriptionManager(logger=_LOG), SubscriptionManager(logger=_LOG)
    _any(alone)
    _any(beside)
    beside.add(Subscription(webhook_url="https://8.8.8.8/h", entity_type="device",
                            conditions={"description": "x"}))
    for change in ({"description": "y"}, {"errorState": "timeout"}, {"enabled": False},
                   {"name": "Hall"}, {"states": {"battery": 80, "new": None}}):
        a, b = (m.evaluate_device_change(_device(), _device(**change)) for m in (alone, beside))
        assert [e.state["changed"] for _, e in a] == [e.state["changed"] for _, e in b], change
        assert all(e.state["changed"] for _, e in a + b)
    assert alone.evaluate_device_change(_device(), _device(description="y")) == []
    (_, event), = alone.evaluate_device_change(_device(), _device(errorState="timeout"))
    assert event.state["new"] == {"errorState": "timeout"}


def test_a_wait_lost_in_a_restart_starts_again_only_at_the_next_opening():
    """As docs/security.md says: a door that was already open when the plugin
    started, or when its webhook was switched back on, sends nothing until it
    has been shut and opened again."""
    from mcp_server.webhooks.dwell_timer import DwellTimerQueue
    from webhook_rig import Clock
    dwell = DwellTimerQueue(lambda sub, event: None, clock=Clock())
    dwell._thread = threading.current_thread()                  # no thread: the test is it
    manager = SubscriptionManager(logger=_LOG)
    manager._dwell = dwell
    manager.add(Subscription(webhook_url="https://8.8.8.8/h", entity_type="device",
                             conditions={"onState": True}, duration_seconds=600))
    manager.evaluate_device_change(_device(onState=True), _device(onState=True, states={"battery": 50}))
    assert dwell.pending() == 0
    manager.evaluate_device_change(_device(onState=True), _device(onState=False))
    manager.evaluate_device_change(_device(onState=False), _device(onState=True))
    assert dwell.pending() == 1


def test_nothing_but_the_same_reading_again_sends_nothing():
    manager = SubscriptionManager(logger=_LOG)
    _any(manager)
    nan = float("nan")
    assert manager.evaluate_device_change(_device(sensorValue=nan),
                                          _device(sensorValue=nan)) == []
