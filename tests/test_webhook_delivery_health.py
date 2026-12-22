#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_webhook_delivery_health.py
# Description: What the webhook subsystem says and does when things go wrong:
#              a failed event is logged and a quarantine is an ERROR naming
#              the menu item; dropped events are reported once a minute, not
#              once each; the body is checked for credentials; a broken
#              allow-list costs a recorded failure, not a traceback; a header
#              http.client refuses is not retried; conditions on top-level
#              fields fire; a dwell checks the entity again when it runs out;
#              a deleted device's subscriptions are switched off; a store that
#              is not an object, or has a bad record, loses nothing; fec0::/10
#              is refused.
# Author:      CliveS & Claude Opus 5.5
# Date:        07-12-2026
# Version:     1.0

import ipaddress
import json
import logging
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from mcp_server.security import egress_guard
from mcp_server.security.egress_guard import Allowlist
from mcp_server.webhooks.allowlist_loader import load_allowlist
from mcp_server.webhooks.event_model import Event
from mcp_server.webhooks.subscription_manager import SubscriptionManager
from mcp_server.webhooks.subscription_model import QUARANTINE_AFTER, Subscription
from mcp_server.webhooks.subscription_store import SubscriptionStore
from mcp_server.webhooks.webhook_dispatcher import WebhookDispatcher
from webhook_rig import deliver_now

_DEVICE = 503918274                       # made up


class _Records(logging.Handler):
    def __init__(self):
        super().__init__(level=logging.DEBUG)
        self.records = []

    def emit(self, record):
        self.records.append((record.levelname, record.getMessage()))

    def at(self, level):
        return [m for lv, m in self.records if lv == level]


@pytest.fixture
def log():
    logger = logging.getLogger(f"test-webhook-health-{time.monotonic_ns()}")
    logger.setLevel(logging.DEBUG)
    rec = _Records()
    logger.addHandler(rec)
    logger.rec = rec
    return logger


@pytest.fixture
def receiver():
    state = {"bodies": [], "status": 500}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            state["bodies"].append(self.rfile.read(int(self.headers.get("Content-Length", 0))))
            self.send_response(state["status"])
            self.end_headers()

    srv = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    state["port"] = srv.server_address[1]
    yield state
    srv.shutdown()


def _allow():
    return Allowlist.from_entries(["127.0.0.1/32"], http_entries=["127.0.0.1"])


def _sub(port, path="/services/T00/B00/secretpart", **kw):
    return Subscription(webhook_url=f"http://127.0.0.1:{port}{path}", entity_type="device",
                        entity_id=_DEVICE, **kw)


def _event(state=None):
    return Event(event_type="device.state_changed", entity={"id": _DEVICE, "name": "Hall"},
                 state=state or {"changed": ["onState"], "old": {"onState": False},
                                 "new": {"onState": True}})


# ── 23: failures and the quarantine reach the event log ─────────────────────

def test_each_failed_event_is_logged_and_the_quarantine_is_an_error(receiver, log):
    quarantined = []
    d = WebhookDispatcher(allowlist_provider=_allow, logger=log, max_retries=0,
                          on_quarantined=quarantined.append)
    sub = _sub(receiver["port"])
    for _ in range(QUARANTINE_AFTER):
        deliver_now(d, sub, _event())
    warnings = [m for m in log.rec.at("WARNING") if "delivery failed" in m]
    assert len(warnings) == QUARANTINE_AFTER
    assert "receiver 500" in warnings[0]
    assert "secretpart" not in " ".join(m for _, m in log.rec.records)   # host only
    errors = log.rec.at("ERROR")
    assert len(errors) == 1 and "Re-enable Quarantined Event Webhooks" in errors[0]
    assert quarantined == [sub] and sub.enabled is False


def test_an_oversized_body_is_logged_too(receiver, log):
    d = WebhookDispatcher(allowlist_provider=_allow, logger=log)
    sub = _sub(receiver["port"], max_body_bytes=10)
    deliver_now(d, sub, _event())
    assert any("exceeds cap" in m for m in log.rec.at("WARNING"))


# ── 107: dropped events are counted, not logged one by one ──────────────────

def test_rate_cap_drops_are_reported_once_a_minute(receiver, log):
    receiver["status"] = 200
    d = WebhookDispatcher(allowlist_provider=_allow, logger=log, per_minute=1)
    sub = _sub(receiver["port"])
    for _ in range(50):
        deliver_now(d, sub, _event())
    drops = [m for m in log.rec.at("WARNING") if "rate cap" in m]
    assert len(drops) == 1 and "1 dropped" in drops[0]


def test_queue_full_drops_are_reported_once_a_minute(log):
    d = WebhookDispatcher(allowlist_provider=_allow, logger=log, max_queue=1)
    sub = _sub(1)
    for _ in range(40):
        d.dispatch(sub, _event())
    assert len([m for m in log.rec.at("WARNING") if "queue is full" in m]) == 1


# ── 106: the body is checked for credentials ────────────────────────────────

def test_the_body_has_secrets_and_credential_keys_blanked(receiver, log):
    receiver["status"] = 200
    secret = "tok-0123456789abcdef"

    def redact(payload):
        return json.loads(json.dumps(payload).replace(secret, "[redacted]"))

    d = WebhookDispatcher(allowlist_provider=_allow, logger=log, redact=redact)
    event = _event({"changed": ["states.userPin", "states.note"],
                    "old": {"states.userPin": "1234", "states.note": "x"},
                    "new": {"states.userPin": "9876", "states.note": f"key {secret}"}})
    deliver_now(d, _sub(receiver["port"]), event)
    body = receiver["bodies"][0].decode()
    assert secret not in body and "9876" not in body and "1234" not in body
    assert json.loads(body)["state"]["new"]["states.note"] == "key [redacted]"


def test_an_event_that_cannot_be_checked_is_not_sent(receiver, log):
    def broken(payload):
        raise RuntimeError("no values")
    d = WebhookDispatcher(allowlist_provider=_allow, logger=log, redact=broken)
    sub = _sub(receiver["port"])
    deliver_now(d, sub, _event())
    assert receiver["bodies"] == []
    assert sub.stats["consecutive_failures"] == 0          # not the receiver's fault
    assert "credentials" in sub.stats["last_error"]


# ── 110: a broken allow-list source ─────────────────────────────────────────

def test_a_raising_allowlist_provider_is_a_recorded_failure(receiver, log):
    def broken():
        raise AttributeError("'int' object has no attribute 'strip'")
    d = WebhookDispatcher(allowlist_provider=broken, logger=log)
    sub = _sub(receiver["port"])
    deliver_now(d, sub, _event())
    assert sub.stats["consecutive_failures"] == 1
    assert "allow-list could not be read" in sub.stats["last_error"]


@pytest.mark.parametrize("data", [
    {"allow_hosts": [5, "hooks.example.com"]},
    {"allow_hosts": "hooks.example.com"},
    {"allow_extra_cidrs": [None]},
    ["hooks.example.com"],
])
def test_a_wrongly_typed_allowlist_file_falls_back_not_over(tmp_path, data):
    path = tmp_path / "webhook_allowlist.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    allow = load_allowlist(["static.example.com"], [], str(path))
    assert "static.example.com" in allow.hosts
    assert not any(len(h) == 1 for h in allow.hosts)      # no single letters from a string


# ── 108: a header http.client refuses is not retried ────────────────────────

def test_a_header_that_cannot_be_sent_is_one_quick_failure(receiver, log):
    d = WebhookDispatcher(allowlist_provider=_allow, logger=log, retry_base_delay=5.0)
    sub = _sub(receiver["port"], auth_token="bad\r\nX-Evil: 1")
    started = time.monotonic()
    deliver_now(d, sub, _event())
    assert time.monotonic() - started < 2               # no 1+2+4 s back-off
    assert receiver["bodies"] == []
    assert sub.stats["consecutive_failures"] == 0       # and not the receiver's fault
    assert "after" not in sub.stats["last_error"]


# ── 24: conditions on top-level fields ──────────────────────────────────────

def _device(**fields):
    base = {"id": _DEVICE, "name": "Hall", "onState": True, "errorState": "",
            "enabled": True, "states": {"onOffState": True}}
    base.update(fields)
    return base


def test_an_error_state_condition_fires_on_its_own_change():
    m = SubscriptionManager()
    sub = m.add(Subscription(webhook_url="https://8.8.8.8/h", entity_type="device",
                             entity_id=_DEVICE, conditions={"errorState": {"ne": ""}}))
    fired = m.evaluate_device_change(_device(), _device(errorState="timeout"))
    assert [s for s, _ in fired] == [sub]
    assert "errorState" in fired[0][1].state["changed"]
    assert m.evaluate_device_change(_device(), _device()) == []


def test_an_enabled_condition_fires_on_its_own_change():
    m = SubscriptionManager()
    m.add(Subscription(webhook_url="https://8.8.8.8/h", entity_type="device",
                       conditions={"enabled": False}))
    assert len(m.evaluate_device_change(_device(), _device(enabled=False))) == 1


# ── 104: a dwell checks the entity again when it runs out ───────────────────

def _dwell_manager(current):
    sent = []
    m = SubscriptionManager(entity_reader=lambda kind, eid: current.get(eid))
    m.set_dispatch_callback(lambda sub, event: sent.append((sub, event)))
    sub = m.add(Subscription(webhook_url="https://8.8.8.8/h", entity_type="device",
                             conditions={"onState": True}, duration_seconds=1))
    return m, sub, sent


def _run_dwell(m, sub, orig, new):
    m.evaluate_device_change(orig, new)
    key = f"{sub.subscription_id}:{_DEVICE}"
    timer = m._dwell._timers[key]
    timer.cancel()
    timer.function()                       # run it now rather than wait a second


def test_a_dwell_that_reverted_unseen_sends_nothing():
    current = {_DEVICE: _device(onState=False)}            # closed again by now
    m, sub, sent = _dwell_manager(current)
    _run_dwell(m, sub, _device(onState=False), _device(onState=True))
    assert sent == []


def test_a_dwell_for_a_deleted_device_sends_nothing():
    m, sub, sent = _dwell_manager({})
    _run_dwell(m, sub, _device(onState=False), _device(onState=True))
    assert sent == []


def test_a_dwell_that_still_holds_sends_the_state_now():
    current = {_DEVICE: _device(onState=True, states={"onOffState": True, "lux": 7})}
    m, sub, sent = _dwell_manager(current)
    _run_dwell(m, sub, _device(onState=False), _device(onState=True))
    assert len(sent) == 1
    event = sent[0][1]
    assert event.state["dwell_seconds"] == 1
    assert event.state["new"]["states.lux"] == 7


def test_a_quarantine_cancels_the_pending_dwell():
    m, sub, sent = _dwell_manager({_DEVICE: _device(onState=True)})
    m.evaluate_device_change(_device(onState=False), _device(onState=True))
    assert m._dwell.pending() == 1
    m.note_quarantined(sub)
    assert m._dwell.pending() == 0


# ── 170: a deleted device or variable ───────────────────────────────────────

def test_a_deleted_device_switches_its_subscriptions_off(log):
    m = SubscriptionManager(logger=log)
    scoped = m.add(Subscription(webhook_url="https://8.8.8.8/h", entity_type="device",
                                entity_id=_DEVICE, conditions={"onState": True},
                                duration_seconds=60))
    wildcard = m.add(Subscription(webhook_url="https://8.8.8.8/h", entity_type="device",
                                  conditions={"onState": True}, duration_seconds=60))
    m.set_dispatch_callback(lambda *a: None)
    m.evaluate_device_change(_device(onState=False), _device(onState=True))
    assert m._dwell.pending() == 2
    assert m.entity_deleted("device", _DEVICE) == [scoped.subscription_id]
    assert m._dwell.pending() == 0
    assert scoped.enabled is False and "entity deleted" in scoped.stats["last_error"]
    assert wildcard.enabled is True
    assert any("was deleted" in w for w in log.rec.at("WARNING"))


def test_the_plugin_tells_the_manager_about_a_delete():
    from unittest.mock import MagicMock
    from conftest import load_plugin_module
    mod = load_plugin_module()
    p = object.__new__(mod.Plugin)
    p.webhook_manager = MagicMock()
    p._mark_index_dirty = lambda: None
    p._note_cache_change = lambda kind: None
    p.deviceDeleted(type("D", (), {"id": _DEVICE})())
    p.variableDeleted(type("V", (), {"id": 61047219})())
    calls = [c.args for c in p.webhook_manager.entity_deleted.call_args_list]
    assert calls == [("device", _DEVICE), ("variable", 61047219)]


# ── 111: the store loses nothing ────────────────────────────────────────────

def test_a_store_that_is_not_an_object_is_backed_up(tmp_path, log):
    path = tmp_path / "webhooks.json"
    path.write_text("[1, 2, 3]", encoding="utf-8")
    assert SubscriptionStore(str(path), logger=log).load() == []
    assert (tmp_path / "webhooks.json.corrupt").exists()


def test_a_skipped_record_is_kept_before_the_next_save(tmp_path, log):
    path = tmp_path / "webhooks.json"
    store = SubscriptionStore(str(path), logger=log)
    good = Subscription(webhook_url="https://8.8.8.8/h", entity_type="device")
    store.save([good])
    payload = json.loads(path.read_text(encoding="utf-8"))
    bad = dict(payload["subscriptions"][0], subscription_id="BAD", max_body_bytes="64k")
    payload["subscriptions"].append(bad)
    path.write_text(json.dumps(payload), encoding="utf-8")
    loaded = store.load()
    store.save(loaded)                              # the next save drops it from the file
    kept = json.loads((tmp_path / "webhooks.json.skipped").read_text(encoding="utf-8"))
    assert [s["subscription_id"] for s in kept["subscriptions"]][-1] == "BAD"
    assert oct(os.stat(tmp_path / "webhooks.json.skipped").st_mode & 0o777) == "0o600"


# ── 171: deprecated IPv6 site-local ─────────────────────────────────────────

def test_ipv6_site_local_is_refused():
    assert egress_guard._ip_is_denied(ipaddress.ip_address("fec0::1"))
    assert not egress_guard._ip_is_denied(ipaddress.ip_address("2001:4860:4860::8888"))
