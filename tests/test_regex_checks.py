#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_regex_checks.py
# Description: The regex check never raises, allows a small bounded repeat
#              around a delimited one, and a saved webhook whose pattern is
#              now refused is reported rather than left silently dead.
# Author:      CliveS & Claude Opus 5.5
# Date:        07-12-2026
# Version:     1.1
#
# Audit C of 3.12.4, items C3 and C4.

import json
import logging
import time

import pytest

from conftest import call_tool
from mcp_server.common import state_filter
from mcp_server.common.state_filter import StateFilter, regex_problem
from mcp_server.webhooks.subscription_manager import SubscriptionManager
from mcp_server.webhooks.subscription_model import Subscription
from mcp_server.webhooks.subscription_store import SubscriptionStore

_LOG = logging.getLogger("test-regex-checks")


# ── C3: nothing the checker meets can raise ─────────────────────────────────

def test_an_atomic_group_is_refused_in_words_not_raised():
    # 1.1: the checker allows only node types its cost model handles, so an
    # atomic group is now refused by name rather than judged.
    assert "atomic group" in regex_problem(r"(?>Kitchen)")
    assert "atomic group" in regex_problem(r"(?>(a+)+)")


def test_a_checker_fault_is_refused_in_words(monkeypatch):
    def broken(pattern, *a, **k):
        raise RuntimeError("parser fault")
    monkeypatch.setattr(state_filter._re_parser, "parse", broken)
    assert regex_problem("Kitchen") == state_filter._UNCHECKABLE


def test_webhook_create_refuses_an_unusable_pattern_plainly(tmp_path, monkeypatch):
    # A fault inside the bounds checker itself (the atomic-group TypeError
    # was one) must come back as a refusal, never an internal error.
    def broken(pattern):
        raise TypeError("cannot unpack non-iterable _NamedIntConstant object")
    if hasattr(state_filter, "_regex_problem"):
        monkeypatch.setattr(state_filter, "_regex_problem", broken)
    else:
        monkeypatch.setattr(state_filter, "regex_problem", broken)
    # Through the tool wrapper rather than the dispatcher: the dispatcher
    # replaces every failure text of this sensitive tool with a pointer to
    # the event log, which would hide what the tool said.
    from types import SimpleNamespace
    from mcp_server.security.egress_guard import Allowlist
    from mcp_server.tools.webhooks.webhook_handler import WebhookHandler
    handler = WebhookHandler(None, allowlist_provider=lambda: Allowlist.from_entries(["8.8.8.8"]),
                             enabled_provider=lambda: True, logger=_LOG)
    reply = call_tool(SimpleNamespace(logger=_LOG, plugin=SimpleNamespace(
        webhook_handler=handler)), "webhook_create",
                      webhook_url="https://192.168.1.20/hook", entity_type="device",
                      conditions={"name": {"regex": "Kitchen"}})
    assert reply["success"] is False
    assert "could not be checked" in json.dumps(reply)


# ── C4: a small bounded repeat around a delimited repeat is allowed ─────────

@pytest.mark.parametrize("pattern", [r"(\d+\.){3}\d+", r"(\d{1,2}:){2}\d{2}",
                                     r"(\w+\s){3}", r"(\d+\.\d+,){3}",
                                     r"(\d+a){20}", r"((\d+\.){3}x){4}"])
def test_bounded_delimited_nesting_is_allowed(pattern):
    assert regex_problem(pattern) is None


@pytest.mark.parametrize("pattern", [r"(a+){3}$", r"(\d+\d){3}", r"(\S+\.){2}",
                                     r"(a+)+", r"((\d+\.?){3}x){4}"])
def test_ambiguous_or_large_nesting_is_still_refused(pattern):
    assert "repeat inside a repeat" in regex_problem(pattern)


def test_allowed_bounded_patterns_stay_fast():
    import re
    for pattern in (r"(\d+\.){3}\d+", r"(\d{1,2}:){2}\d{2}", r"(\w+\s){3}",
                    r"(\d+a){20}", r"((\d+\.){3}x){4}"):
        for text in ("1" * 200, "1." * 100, "a " * 100, "12:" * 66):
            start = time.thread_time()
            re.search(pattern, text[:state_filter.REGEX_MAX_VALUE])
            assert time.thread_time() - start < 0.05, (pattern, text[:8])


# ── C4: a saved webhook refused now is reported, never silently dead ────────

def _saved(tmp_path, conditions, description="Hall motion"):
    path = tmp_path / "subs.json"
    store = SubscriptionStore(str(path), logger=_LOG)
    sub = Subscription(webhook_url="https://192.168.1.20/hook", entity_type="device",
                       conditions=conditions, description=description)
    store.save([sub])
    return store, sub


def test_a_saved_refused_pattern_is_warned_and_listed(tmp_path, caplog):
    store, sub = _saved(tmp_path, {"name": {"regex": "(a+)+"}})
    manager = SubscriptionManager(logger=_LOG, store=store)
    with caplog.at_level(logging.WARNING, logger=_LOG.name):
        manager.load_from_store()
    assert any("Hall motion" in r.getMessage() and r.levelno == logging.WARNING
               for r in caplog.records)
    row = manager.get(sub.subscription_id).to_dict()
    assert "repeat inside a repeat" in row["conditions_problem"]


def test_an_allowed_saved_pattern_has_no_problem_field(tmp_path):
    store, sub = _saved(tmp_path, {"name": {"regex": r"(\d+\.){3}\d+"}})
    manager = SubscriptionManager(logger=_LOG, store=store)
    manager.load_from_store()
    assert "conditions_problem" not in manager.get(sub.subscription_id).to_dict()


def test_one_webhook_that_raises_does_not_stop_the_others(monkeypatch):
    manager = SubscriptionManager(logger=_LOG)
    bad = manager.add(Subscription(webhook_url="https://192.168.1.20/a", entity_type="device",
                                   conditions={"boom": True}))
    good = manager.add(Subscription(webhook_url="https://192.168.1.20/b", entity_type="device",
                                    conditions={"onState": True}))
    real = StateFilter.matches_state

    def flaky(entity, conditions):
        if "boom" in conditions:
            raise TypeError("unexpected")
        return real(entity, conditions)
    monkeypatch.setattr(StateFilter, "matches_state", staticmethod(flaky))
    fired = manager.evaluate_device_change({"id": 1, "onState": False},
                                           {"id": 1, "onState": True})
    assert [s.subscription_id for s, _ in fired] == [good.subscription_id]
    assert bad.subscription_id != good.subscription_id
