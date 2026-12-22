#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_webhook_create_checks.py
# Description: webhook_create refuses, in words the caller sees through the
#              real dispatcher, a subscription that could never fire or never
#              deliver: an unknown operator, any_change other than true, a
#              device that does not exist, an auth_token no HTTP header can
#              carry, a URL port out of range or a path outside ASCII, and a
#              dwell past seven days. Lists and logs show the URL's host only.
# Author:      CliveS & Claude Opus 5.5
# Date:        07-12-2026
# Version:     1.0

import json
import logging
from types import SimpleNamespace

import pytest

from conftest import dispatch_tool
from mcp_server.security.egress_guard import Allowlist, display_url
from mcp_server.security.secret_redactor import SecretRedactor
from mcp_server.tools.webhooks.webhook_handler import WebhookHandler
from mcp_server.webhooks.subscription_manager import SubscriptionManager
from mcp_server.webhooks.subscription_model import MAX_DWELL_SECONDS, Subscription

_LOG = logging.getLogger("test-webhook-create-checks")
_DEVICE = 418730592                       # made up


def _plugin(existing=(_DEVICE,)):
    manager = SubscriptionManager(logger=_LOG)
    allow = Allowlist.from_entries(["8.8.8.8"])
    handler = WebhookHandler(manager, allowlist_provider=lambda: allow,
                             enabled_provider=lambda: True, logger=_LOG,
                             entity_reader=lambda kind, eid: (
                                 {"id": eid, "name": "Porch", "onState": False, "states": {}}
                                 if eid in existing else None))
    return SimpleNamespace(webhook_handler=handler), manager


def _create(tmp_path, plugin, secrets_py=None, **args):
    base = {"webhook_url": "https://8.8.8.8/hooks/T000/B000/abcdef",
            "entity_type": "device", "conditions": {"onState": True}}
    base.update(args)
    py = tmp_path / "IndigoSecrets.py"
    if secrets_py:
        py.write_text(secrets_py, encoding="utf-8")
    redactor = SecretRedactor(str(py), str(tmp_path / "absent.json"))
    return dispatch_tool(tmp_path, "webhook_create", base, plugin=plugin,
                         _secret_redactor=redactor)


# ── X1: a deliberate refusal reaches the caller in words ────────────────────

def test_a_refused_regex_is_explained_through_the_dispatcher(tmp_path):
    plugin, _ = _plugin()
    reply = _create(tmp_path, plugin, conditions={"name": {"regex": "(a+)+"}})
    assert reply["success"] is False
    assert "repeat inside a repeat" in reply["error"]
    assert "event log" not in reply["error"]


@pytest.mark.parametrize("bent", [f"{_DEVICE:_}", f"+{_DEVICE}", _DEVICE + 0.5, True])
def test_a_mangled_id_makes_no_webhook(tmp_path, bent):
    plugin, manager = _plugin()
    reply = _create(tmp_path, plugin, entity_id=bent)
    assert reply["success"] is False
    assert "entity_id" in reply["error"] and "must be" in reply["error"]
    assert manager.list_all() == []


def test_a_refusal_never_carries_a_known_secret(tmp_path):
    plugin, _ = _plugin()
    secret = "sk-test-0123456789abcdef"
    reply = _create(tmp_path, plugin, secrets_py=f'OCTOPUS_API_KEY = "{secret}"\n',
                    conditions={secret: {"wobble": 1}})
    assert reply["success"] is False
    assert "is not an operator" in reply["error"]
    assert secret not in json.dumps(reply)


def test_an_unexpected_fault_still_gets_the_generic_reply(tmp_path):
    plugin, manager = _plugin()

    def broken(sub):
        raise RuntimeError("internal detail that stays in the log")
    manager.add = broken
    reply = _create(tmp_path, plugin)
    assert reply["success"] is False
    assert "internal detail" not in json.dumps(reply)
    assert "event log" in reply["error"]


# ── 108: conditions that could never match ──────────────────────────────────

@pytest.mark.parametrize("conditions,words", [
    ({"battery": {"below": 20}}, "is not an operator"),
    ({"any_change": False}, "any_change only accepts true"),
    ({"any_change": "yes"}, "any_change only accepts true"),
])
def test_conditions_that_never_fire_are_refused(tmp_path, conditions, words):
    plugin, manager = _plugin()
    reply = _create(tmp_path, plugin, conditions=conditions)
    assert reply["success"] is False and words in reply["error"]
    assert manager.count() == 0


def test_known_operators_are_still_accepted(tmp_path):
    plugin, manager = _plugin()
    reply = _create(tmp_path, plugin, conditions={"battery": {"lt": 20, "gte": 1}})
    assert reply["success"] is True
    assert manager.count() == 1


def test_a_device_that_does_not_exist_is_refused(tmp_path):
    plugin, manager = _plugin()
    reply = _create(tmp_path, plugin, entity_id=927104411)
    assert reply["success"] is False and "no device with id 927104411" in reply["error"]
    assert _create(tmp_path, plugin, entity_id=_DEVICE)["success"] is True


@pytest.mark.parametrize("token", ["abc\r\nX-Evil: 1", "line\nbreak", "café-€"])
def test_a_token_no_header_can_carry_is_refused(tmp_path, token):
    plugin, manager = _plugin()
    reply = _create(tmp_path, plugin, auth_token=token)
    assert reply["success"] is False and "auth_token" in reply["error"]
    assert manager.count() == 0


@pytest.mark.parametrize("url,words", [
    ("https://8.8.8.8:99999/hook", "port"),
    ("https://8.8.8.8/höök", "outside ASCII"),
])
def test_a_url_that_can_never_be_sent_is_refused(tmp_path, url, words):
    plugin, manager = _plugin()
    reply = _create(tmp_path, plugin, webhook_url=url)
    assert reply["success"] is False and words in reply["error"]


# ── 109: a dwell past seven days ────────────────────────────────────────────

def test_a_dwell_past_seven_days_is_refused(tmp_path):
    plugin, _ = _plugin()
    reply = _create(tmp_path, plugin, duration_seconds=MAX_DWELL_SECONDS + 1)
    assert reply["success"] is False and "at most" in reply["error"]
    assert _create(tmp_path, plugin, duration_seconds=MAX_DWELL_SECONDS)["success"] is True


@pytest.mark.parametrize("stored,expected", [("600", 600), (600.0, 600), (None, None)])
def test_a_stored_dwell_is_read_as_a_number(stored, expected):
    sub = Subscription.from_dict({"webhook_url": "https://8.8.8.8/h", "entity_type": "device",
                                  "duration_seconds": stored, "max_fires": "3"})
    assert sub.duration_seconds == expected and sub.max_fires == 3


@pytest.mark.parametrize("stored", [10 ** 12, "ten minutes", True])
def test_a_stored_dwell_out_of_range_is_refused(stored):
    with pytest.raises(ValueError):
        Subscription.from_dict({"webhook_url": "https://8.8.8.8/h", "entity_type": "device",
                                "duration_seconds": stored})


# ── 105: the URL is shown in full once, then host only ──────────────────────

def test_the_full_url_is_shown_once_then_masked(tmp_path, caplog):
    plugin, manager = _plugin()
    url = "https://8.8.8.8/hooks/T000/B000/abcdef?token=xyz"
    with caplog.at_level(logging.INFO):
        reply = _create(tmp_path, plugin, webhook_url=url)
    assert reply["webhook_url"] == url
    assert reply["subscription"]["webhook_url"] == "https://8.8.8.8/***"
    listed = dispatch_tool(tmp_path, "webhook_list", {}, plugin=plugin)
    assert "abcdef" not in json.dumps(listed) and "xyz" not in json.dumps(listed)
    assert "abcdef" not in caplog.text
    # The stored form keeps it, or nothing could be delivered.
    assert manager.list_all()[0].to_dict(include_secrets=True)["webhook_url"] == url


@pytest.mark.parametrize("url,shown", [
    ("https://hooks.example.com/services/T/B/x", "https://hooks.example.com/***"),
    ("https://hooks.example.com", "https://hooks.example.com"),
    ("https://hooks.example.com:8443/", "https://hooks.example.com:8443"),
    ("http://[2001:db8::5]:81/x?y=1", "http://[2001:db8::5]:81/***"),
])
def test_display_url(url, shown):
    assert display_url(url) == shown


def test_the_change_log_keeps_only_the_host_of_a_webhook_url():
    from mcp_server.security.change_log import redact_args
    kept = redact_args({"webhook_url": "https://hooks.example.com/services/T/B/x"}, {})
    assert kept == {"webhook_url": "https://hooks.example.com/***"}
