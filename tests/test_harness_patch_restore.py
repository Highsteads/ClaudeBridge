#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_harness_patch_restore.py
# Description: The stub indigo must survive a monkeypatch undo that deletes
#              the patched name, which is what pytest 9.2 does
# Author:      CliveS & Claude Fable 5.2
# Date:        07-12-2026 06:35 GMT
# Version:     1.1
"""Guard for the test harness itself.

pytest 9.2 undoes ``monkeypatch.setattr(obj, name, value)`` with a delete when
``name`` was not in ``obj.__dict__`` before the patch. These tests do that
delete by hand, so they fail on any pytest if the stub goes back to a plain
MagicMock. The run on GitHub failed 14 tests for 3.12.9 this way while the
older pytest on the development machine passed.
"""
import sys
from unittest.mock import MagicMock

import pytest

STUB_PARTS = ("server", "devices", "variables", "actionGroups", "triggers",
              "schedules", "device", "dimmer", "thermostat")


@pytest.mark.parametrize("part", STUB_PARTS)
def test_a_deleted_patch_leaves_the_method_readable(part):
    obj = getattr(sys.modules["indigo"], part)
    before = obj.someMethodNoTestUses
    obj.someMethodNoTestUses = lambda *a, **k: "patched"
    del obj.someMethodNoTestUses          # what the 9.2 undo does
    assert obj.someMethodNoTestUses is before


def test_a_configured_child_keeps_its_configuration():
    server = sys.modules["indigo"].server
    server.anotherMethodNoTestUses.return_value = 42
    server.anotherMethodNoTestUses = lambda: 0
    del server.anotherMethodNoTestUses
    assert server.anotherMethodNoTestUses() == 42


def test_it_holds_one_level_down():
    plugin = sys.modules["indigo"].server.getPlugin("x")
    before = plugin.yetAnotherName
    plugin.yetAnotherName = 1
    del plugin.yetAnotherName
    assert plugin.yetAnotherName is before


def test_a_name_first_seen_as_a_patch_is_readable_after():
    server = sys.modules["indigo"].server
    server.nameFirstSeenAsAPatch = 5
    del server.nameFirstSeenAsAPatch
    assert server.nameFirstSeenAsAPatch is not None


def test_a_mock_given_as_the_patch_does_not_leak():
    """A mock patch is adopted as the child; the undo must not put it back."""
    server = sys.modules["indigo"].server
    before = server.methodPatchedWithAMock
    before.return_value = "REAL"
    server.methodPatchedWithAMock = MagicMock(return_value="FAKE")
    del server.methodPatchedWithAMock
    assert server.methodPatchedWithAMock is before
    assert server.methodPatchedWithAMock() == "REAL"


def test_a_mock_patch_on_a_name_never_read_leaves_no_fake_behind():
    server = sys.modules["indigo"].server
    server.neverReadThenPatchedWithAMock = MagicMock(return_value="FAKE")
    del server.neverReadThenPatchedWithAMock
    assert server.neverReadThenPatchedWithAMock() != "FAKE"


def test_two_patches_one_inside_the_other_unwind_to_the_first_child(monkeypatch):
    server = sys.modules["indigo"].server
    before = server.methodPatchedTwice
    with monkeypatch.context() as outer:
        outer.setattr(server, "methodPatchedTwice", MagicMock(return_value=1))
        with monkeypatch.context() as inner:
            inner.setattr(server, "methodPatchedTwice", MagicMock(return_value=2))
            assert server.methodPatchedTwice() == 2
        assert server.methodPatchedTwice() == 1
    assert server.methodPatchedTwice is before


def test_a_real_monkeypatch_with_a_mock_is_undone(monkeypatch):
    server = sys.modules["indigo"].server
    before = server.getReflectorURL
    with monkeypatch.context() as mp:
        mp.setattr(server, "getReflectorURL", MagicMock(return_value="FAKE"))
        assert server.getReflectorURL() == "FAKE"
    assert server.getReflectorURL is before


def test_a_plain_magicmock_does_have_the_fault():
    """The mutant: proves the checks above can fail."""
    m = MagicMock()
    _ = m.method
    m.method = 1
    del m.method
    with pytest.raises(AttributeError):
        _ = m.method


def test_a_real_monkeypatch_undo_is_survived(monkeypatch):
    server = sys.modules["indigo"].server
    before = server.getPlugin
    with monkeypatch.context() as mp:
        mp.setattr(server, "getPlugin", lambda *_a, **_k: None)
    assert server.getPlugin is before
