#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_webhook_nan_change.py
# Description: A state that stays "not a number" is not a change.
# Author:      CliveS & Claude Sonnet 5.5
# Date:        13-12-2026
# Version:     1.0

from mcp_server.webhooks.subscription_manager import SubscriptionManager, _differs


def test_two_nan_readings_are_the_same():
    assert not _differs(float("nan"), float("nan"))
    assert _differs(float("nan"), 1.0)
    assert _differs(1.0, float("nan"))
    assert _differs(None, float("nan"))
    assert not _differs(float("inf"), float("inf"))


def test_nan_state_is_not_listed_as_changed():
    old = {"states": {"rain": float("nan"), "temp": 1.0}}
    new = {"states": {"rain": float("nan"), "temp": 2.0}}
    assert SubscriptionManager._changed_keys(old, new) == ["states.temp"]
