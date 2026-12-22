#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_home_status.py
# Description: home_status keeps a legitimate zero reading, does not call a
#              garage door's relay a light or a switch, and names the plugins
#              that are switched on and not running.
# Author:      CliveS & Claude Opus 5.5
# Date:        24-09-2026
# Version:     1.0
#
# Moved unchanged from the release-named files in the 3.0 spring clean:
#   test_v2201_medium_fixes.py (09-Aug-2026 review)

import sys

import pytest

from list_house import LOG, DimmerDevice, House, RelayDevice
from mcp_server.tools.home_status import home_status_handler
from mcp_server.tools.home_status.home_status_handler import HomeStatusHandler


# ── Zero is a reading ────────────────────────────────────────────────────────

def test_first_present_helper_keeps_a_legitimate_zero():
    """`or` chains reported a flat battery or no sun as 'unavailable'."""
    from mcp_server.tools.home_status.home_status_handler import _first

    assert _first({"batterySOC": 0}, "batterySOC", "soc") == 0
    assert _first({"batterySOC": None, "soc": 0.0}, "batterySOC", "soc") == 0.0
    assert _first({}, "batterySOC", "soc") is None
    assert _first({"soc": 55}, "batterySOC", "soc") == 55


@pytest.fixture
def home(monkeypatch, tmp_path):
    def build(*devices, plugins=None):
        House(monkeypatch, tmp_path, devices=devices)
        monkeypatch.setattr(home_status_handler, "indigo", sys.modules["indigo"], raising=False)
        return HomeStatusHandler(None, LOG, plugins)
    return build


# ── A door is not a light ────────────────────────────────────────────────────

@pytest.mark.parametrize("sub_type", ["GarageController", "DoorController"])
def test_a_garage_door_is_neither_a_light_nor_a_switch(home, sub_type):
    reply = home(RelayDevice(1, "Up And Over", subType=sub_type, onState=True),
                 DimmerDevice(2, "Side Gate", subType=sub_type, onState=True),
                 RelayDevice(3, "Kettle", onState=True),
                 DimmerDevice(4, "Lamp", onState=True)).home_status(include_devices=True)
    counts = reply["device_counts"]
    assert (counts["door_openers"], counts["lights"], counts["switches"]) == (2, 1, 1)
    assert [d["name"] for d in reply["lights_on"]] == ["Lamp"]
    assert [d["name"] for d in reply["devices"]["door_openers"]] == ["Up And Over", "Side Gate"]


# ── Plugins that are switched on and not running ─────────────────────────────

class _Plugins:
    def __init__(self, **reply):
        self.calls, self.reply = 0, {"success": True, "not_running": [], **reply}

    def __call__(self):
        self.calls += 1
        if self.reply is None:
            raise RuntimeError("the folders could not be read")
        return self.reply


def test_plugins_that_should_run_and_do_not_are_named_from_one_look(home):
    plugins = _Plugins(not_running=["Weather"], running_not_known=["Odd One"])
    handler = home(plugins=plugins)
    alerts = handler.home_status()["alerts"]
    assert alerts["plugins_not_running"] == ["Weather"]
    assert alerts["plugins_not_judged"] == ["Odd One"] and plugins.calls == 1
    report = handler.home_status_report(["alerts"])["report"]
    assert "1 plugin is switched on but not running" in report and "Weather" in report
    assert "Odd One" in report and "No alerts" not in report and plugins.calls == 2
    handler.home_status_report(["devices"])
    assert plugins.calls == 2                       # not looked at when it is not wanted


def test_a_house_where_every_plugin_runs_says_so_with_an_empty_list(home):
    handler = home(plugins=_Plugins())
    assert handler.home_status()["alerts"]["plugins_not_running"] == []
    assert "plugin" not in handler.home_status_report(["alerts"])["report"]


@pytest.mark.parametrize("reply", [None, {"success": False, "error": "x"}])
def test_a_look_that_failed_is_not_an_all_clear(home, reply):
    plugins = _Plugins()
    plugins.reply = reply
    handler = home(plugins=plugins)
    result = handler.home_status()
    assert result["success"] is True and "plugins_not_running" not in result["alerts"]
    assert "could not be read" in result["alerts"]["plugins_note"]
    assert "Whether every plugin is running could not be read" in \
        handler.home_status_report(["alerts"])["report"]
