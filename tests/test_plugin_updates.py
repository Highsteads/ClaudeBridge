#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_plugin_updates.py
# Description: check_plugin_updates counts what it could check, names what it
#              could not, and never says "no updates" when nothing was checked.
# Author:      CliveS & Claude Opus 5.6
# Date:        22-12-2026
# Version:     1.0

import json
import logging
from types import SimpleNamespace

import pytest

from conftest import call_tool
from mcp_server.tools.extended_tools import extended_tools_handler as eth


def _info(name, latest=None, update=False, enabled=True, **more):
    return SimpleNamespace(**{
        "pluginId": f"com.x.{name.lower()}", "pluginDisplayName": name, "pluginVersion": "1.0",
        "latestCompatibleVers": latest, "latestVers": latest,
        "compatibleUpdateAvailable": update, "incompatibleUpdateAvailable": False,
        "isEnabled": lambda: enabled, "isRunning": lambda: enabled, **more})


@pytest.fixture
def check(monkeypatch):
    def run(plugins):
        def get_list(includeDisabled=False):
            return [p for p in plugins if includeDisabled or p is None
                    or not hasattr(p, "isEnabled") or p.isEnabled()]
        monkeypatch.setattr(eth.indigo.server, "getPluginList", get_list, raising=False)
        handler = eth.ExtendedToolsHandler(data_provider=None, logger=logging.getLogger("t-up"))
        return call_tool(SimpleNamespace(logger=logging.getLogger("t"),
                                         extended_tools_handler=handler), "check_plugin_updates")
    return run


def test_nothing_checked_is_null_not_nought(check):
    out = check([_info("One"), _info("Two")])
    assert out["success"] is True and out["checked"] == 0
    assert out["updates_available"] is None and out["not_checked"] == ["One", "Two"]
    assert "not known" in out["note"]
    assert out["updates"] == [] and out["up_to_date"] == []


def test_a_mixture_is_counted_and_named(check):
    out = check([_info("New", "2.0", update=True), _info("Level", "1.0"), _info("private")])
    assert out["checked"] == 2 and out["not_checked"] == ["private"]
    assert out["updates_available"] == 1 and out["updates"][0]["display_name"] == "New"
    assert "1 of 3" in out["note"] and out["up_to_date"] == ["Level"]
    assert "incompatible_updates" not in out and "could_not_read" not in out


def test_all_checked_needs_no_note(check):
    out = check([_info("Level", "1.0")])
    assert out["updates_available"] == 0 and out["not_checked"] == [] and "note" not in out


def test_a_disabled_plugin_is_checked_too(check):
    out = check([_info("Off", "2.0", update=True, enabled=False)])
    assert out["updates_available"] == 1 and out["updates"][0]["is_enabled"] is False


def test_an_update_indigo_flags_counts_even_with_no_version_given(check):
    out = check([_info("Odd", update=True)])
    assert out["checked"] == 1 and out["updates_available"] == 1


def test_an_update_for_another_indigo_is_told_apart(check):
    out = check([_info("Later", "1.0", latestVers="9.0", incompatibleUpdateAvailable=True)])
    assert out["updates"] == [] and out["up_to_date"] == []
    assert [r["latest_any"] for r in out["incompatible_updates"]] == ["9.0"]


def test_the_reply_stays_short_when_there_is_nothing_to_say(check):
    out = check([_info(f"Plugin {n}", "1.0") for n in range(60)])
    assert out["checked"] == 60 and len(json.dumps(out)) < 1500


def test_a_plugin_that_cannot_be_read_is_not_counted_as_checked(check):
    def boom():
        raise RuntimeError("gone")

    class Worse:
        @property
        def pluginId(self):
            raise RuntimeError("no id")
    out = check([_info("Level", "1.0"), _info("Bad", "1.0", isRunning=boom), Worse(), None])
    assert out["checked"] == 1 and "Bad" in out["not_checked"] and len(out["not_checked"]) == 2
    assert out["up_to_date"] == ["Level"]
    assert [r["error"] for r in out["could_not_read"]] == ["gone", "no id"]
