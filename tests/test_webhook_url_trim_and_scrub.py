#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_webhook_url_trim_and_scrub.py
# Description: A pasted webhook URL with a space or newline at either end is
#              trimmed before it is vetted (a space inside is still refused),
#              and scrub_url masks the URL's path in every form an error may
#              quote it (as written, as repr() quotes it, one segment alone)
#              without garbling the host name in the log line (audit F6, F8).
# Author:      CliveS & Claude Opus 5.5
# Date:        07-12-2026
# Version:     1.0

import pytest

from mcp_server.security.egress_guard import Allowlist, scrub_url
from mcp_server.tools.webhooks.webhook_handler import WebhookHandler
from mcp_server.webhooks.subscription_manager import SubscriptionManager

SECRET = "SECRETKEY42"


def _handler():
    mgr = SubscriptionManager()
    allow = Allowlist.from_entries(["8.8.8.8"])
    return WebhookHandler(mgr, allowlist_provider=lambda: allow,
                          enabled_provider=lambda: True), mgr


@pytest.mark.parametrize("pasted", [f"  https://8.8.8.8/hooks/{SECRET}",
                                    f"https://8.8.8.8/hooks/{SECRET}\n",
                                    f"\t https://8.8.8.8/hooks/{SECRET} \r\n"])
def test_a_url_with_space_at_either_end_is_trimmed(pasted):
    h, mgr = _handler()
    reply = h.create_subscription(webhook_url=pasted, entity_type="device",
                                  conditions={"any_change": True})
    assert reply["success"] is True, reply
    assert mgr.list_all()[0].webhook_url == f"https://8.8.8.8/hooks/{SECRET}"


def test_a_space_inside_the_url_is_still_refused():
    h, mgr = _handler()
    reply = h.create_subscription(webhook_url=f" https://8.8.8.8/hooks/abc {SECRET} ",
                                  entity_type="device", conditions={"any_change": True})
    assert reply["success"] is False and "space" in reply["error"]
    assert mgr.list_all() == []


def test_a_url_that_is_only_space_is_refused():
    h, _ = _handler()
    reply = h.create_subscription(webhook_url="   \n", entity_type="device",
                                  conditions={"any_change": True})
    assert reply["success"] is False and "required" in reply["error"]


def test_a_segment_that_matches_part_of_the_host_does_not_garble_it():
    url = f"https://hooks.example.com/hooks/{SECRET}"
    out = scrub_url(f"POST {url} failed: 500", url)
    assert SECRET not in out
    assert "https://hooks.example.com/***" in out
    out = scrub_url("could not reach hooks.example.com", url)
    assert out == "could not reach hooks.example.com"


def test_one_segment_quoted_alone_is_masked():
    url = f"https://8.8.8.8/hooks/{SECRET}"
    out = scrub_url(f"the receiver said: unknown key {SECRET}", url)
    assert SECRET not in out


def test_the_repr_form_is_masked():
    # With both kinds of quote in it, repr() escapes the single quote, a form
    # neither the URL as written nor unicode_escape gives.
    url = f"https://8.8.8.8/k'\"{SECRET}"
    out = scrub_url(f"failed for {url!r}", url)
    assert SECRET not in out


def test_a_path_holding_the_host_shows_none_of_the_path():
    url = f"https://8.8.8.8/8.8.8.8{SECRET}"
    out = scrub_url(f"POST /8.8.8.8{SECRET} refused", url)
    assert SECRET not in out
