#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_webhook_url_never_logged.py
# Description: A webhook URL's path and query (often the receiver's key) never
#              reach the event log or a subscription's last_error, whatever
#              made the delivery fail. A URL with a space or a control
#              character is refused when it is vetted, at create and at send,
#              because http.client's refusal quotes the path (audit E4).
#              display_url masks a query even when the path is "/" (audit E10,
#              mutant 51).
# Author:      CliveS & Claude Opus 5.5
# Date:        07-12-2026
# Version:     1.0

import logging
import time

import pytest

from mcp_server.security import egress_guard
from mcp_server.security.egress_guard import (Allowlist, EgressDenied, display_url,
                                              scrub_url, vet_url)
from mcp_server.webhooks.event_model import Event
from mcp_server.webhooks.subscription_model import Subscription
from mcp_server.webhooks.webhook_dispatcher import WebhookDispatcher
from webhook_rig import deliver_now

_DEVICE = 627401958                       # made up
SECRET = "SECRETKEY42"


class _Records(logging.Handler):
    def __init__(self):
        super().__init__(level=logging.DEBUG)
        self.lines = []

    def emit(self, record):
        self.lines.append(record.getMessage())


@pytest.fixture
def log():
    logger = logging.getLogger(f"test-webhook-url-{time.monotonic_ns()}")
    logger.setLevel(logging.DEBUG)
    logger.rec = _Records()
    logger.addHandler(logger.rec)
    return logger


def _allow():
    return Allowlist.from_entries(["127.0.0.1/32"], http_entries=["127.0.0.1"])


def _event():
    return Event(event_type="device.state_changed", entity={"id": _DEVICE, "name": "Hall"},
                 state={"changed": ["onState"], "old": {"onState": False},
                        "new": {"onState": True}})


@pytest.mark.parametrize("url", [
    f"https://8.8.8.8/hooks/abc {SECRET}",
    f"https://8.8.8.8/hooks/abc\x07{SECRET}",
    f"https://8.8.8.8/hooks?token=abc\t{SECRET}",
    f"https://8.8.8.8/hooks/{SECRET}\x7f",
    f"https://8.8.8.8/hooks/{SECRET}\n",
])
def test_a_url_with_a_space_or_control_character_is_refused(url):
    with pytest.raises(EgressDenied) as caught:
        vet_url(url, Allowlist.from_entries(["8.8.8.8"]), resolve=False)
    assert SECRET not in str(caught.value)
    assert "space or a control character" in str(caught.value)


@pytest.mark.parametrize("path", [f"/abc {SECRET}", f"/abc\x07{SECRET}"])
def test_a_stored_url_http_client_would_refuse_is_never_logged(log, path):
    # Stored before the check existed: refused at send time, path unquoted.
    d = WebhookDispatcher(allowlist_provider=_allow, logger=log, max_retries=0)
    sub = Subscription(webhook_url=f"http://127.0.0.1:9{path}", entity_type="device",
                       entity_id=_DEVICE)
    deliver_now(d, sub, _event())
    assert sub.stats["consecutive_failures"] == 1
    assert SECRET not in sub.stats["last_error"]
    assert not [line for line in log.rec.lines if SECRET in line]


@pytest.mark.parametrize("quote", [
    lambda url: f"URL can't contain control characters. {url!r}",
    lambda url: f"failed for {url}",
    lambda url: f"bad request line {url.split('/', 3)[3]!r}",
])
def test_any_delivery_error_quoting_the_url_is_masked(log, monkeypatch, quote):
    url = f"http://127.0.0.1:9/hooks/T0/{SECRET}?sig=x\x01y"

    def _raise(self, url_, *a, **k):
        raise RuntimeError(quote(url_))
    monkeypatch.setattr(WebhookDispatcher, "_post_pinned", _raise)
    monkeypatch.setattr(egress_guard, "vet_url", lambda *a, **k: ["127.0.0.1"])
    import mcp_server.webhooks.webhook_dispatcher as wd
    monkeypatch.setattr(wd, "vet_url", lambda *a, **k: ["127.0.0.1"])
    d = WebhookDispatcher(allowlist_provider=_allow, logger=log, max_retries=0)
    sub = Subscription(webhook_url=url, entity_type="device", entity_id=_DEVICE)
    deliver_now(d, sub, _event())
    assert sub.stats["consecutive_failures"] == 1
    assert SECRET not in sub.stats["last_error"]
    assert not [line for line in log.rec.lines if SECRET in line]
    assert "delivery failed" in " ".join(log.rec.lines)


def test_scrub_url_leaves_text_without_the_url_alone():
    assert scrub_url("receiver 500", "https://h.example/x/y") == "receiver 500"
    assert scrub_url("at https://h.example/a/b now", "https://h.example/a/b") == \
        "at https://h.example/*** now"


@pytest.mark.parametrize("url,shown", [
    ("https://hooks.example.com/?token=x", "https://hooks.example.com/***"),
    ("https://hooks.example.com/#frag", "https://hooks.example.com/***"),
    ("https://hooks.example.com/", "https://hooks.example.com"),
])
def test_display_url_masks_a_query_on_the_root_path(url, shown):
    assert display_url(url) == shown
