#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_status_honesty.py
# Description: home_status, energy_history and audit tell the truth: SEM's real
#              state names and units, the day the daily figures belong to,
#              locks that could not be read, the cache, one low-battery rule,
#              and devices that iteration cannot see.
# Author:      CliveS & Claude Opus 5.5
# Date:        07-12-2026
# Version:     1.0
#
# Deep review 07-12-2026, findings 33, 34, 129, 130, 178 and 180. Each runs
# through MCPHandler's dispatcher (conftest.dispatch_tool) where a tool exists.

import logging
from datetime import date, timedelta
from types import SimpleNamespace

from conftest import dispatch_tool
from mcp_server.tools.audit import audit_handler as ah
from mcp_server.tools.energy_tools import energy_tools_handler as eth
from mcp_server.tools.home_status import home_status_handler as hs

_LOG = logging.getLogger("test-status-honesty")


class _Coll:
    """indigo.devices / indigo.variables: iterating yields the objects, and
    indexing takes an id or an object. `hidden` ids answer `in` and [] but
    are not iterated (an unconfigured device)."""

    def __init__(self, items, hidden=()):
        self._items = {i.id: i for i in items}
        self._hidden = set(hidden)

    def __iter__(self):
        return iter(list(self._items.values()))

    def __len__(self):
        return len(self._items) + len(self._hidden)

    def __contains__(self, key):
        key = getattr(key, "id", key)
        return key in self._items or key in self._hidden

    def __getitem__(self, key):
        return self._items[getattr(key, "id", key)]

    def iter(self, plugin_id=None):
        return iter([d for d in self._items.values()
                     if plugin_id is None or getattr(d, "pluginId", "") == plugin_id])


class SensorDevice:
    def __init__(self, i, name, on, subType="Door/Window", enabled=True, states=None):
        self.id, self.name, self.onState, self.subType = i, name, on, subType
        self.enabled, self.ownerProps, self.states = enabled, {}, states or {}
        self.pluginId, self.deviceTypeId, self.errorState = "", "", ""


class RelayDevice(SensorDevice):
    def __init__(self, i, name, on, enabled=True):
        super().__init__(i, name, on, subType="", enabled=enabled)
        self.ownerProps = {"IsLockSubType": True}


def _fake_indigo(devices=(), variables=(), hidden=()):
    return SimpleNamespace(devices=_Coll(devices, hidden), variables=_Coll(variables),
                           triggers=_Coll([]), schedules=_Coll([]),
                           actionGroups=_Coll([]))


def _home(tmp_path, monkeypatch, fake, **args):
    monkeypatch.setattr(hs, "indigo", fake)
    handler = hs.HomeStatusHandler(data_provider=None, logger=_LOG)
    return dispatch_tool(tmp_path, "home_status", args, home_status_handler=handler)


def _inverter(states):
    dev = SensorDevice(731500201, "Sigen Inverter", None, subType="", states=states)
    dev.deviceTypeId = hs.SIGEN_INVERTER_TYPE
    dev.pluginId = eth.SIGEN_PLUGIN_ID
    return dev


# ── 33: SEM's state names, watts always, never a kWh total ──────────────────

def test_report_reads_sem_watts_states(tmp_path, monkeypatch):
    fake = _fake_indigo([_inverter({"batterySoc": 64, "pvPowerWatts": 80,
                                    "gridPowerWatts": -1200})],
                        [SimpleNamespace(id=5, name="solar_today_kwh", value="31.4")])
    text = _home(tmp_path, monkeypatch, fake, section="report",
                 report_sections=["energy"])["report"]
    assert "0.08 kW" in text
    assert "exporting **1200 W" in text
    assert "31.4" not in text


def test_report_shows_zero_solar_as_zero(tmp_path, monkeypatch):
    fake = _fake_indigo([_inverter({"pvPowerWatts": 0, "gridPowerWatts": 0})])
    text = _home(tmp_path, monkeypatch, fake, section="report",
                 report_sections=["energy"])["report"]
    assert "solar is generating **0.00 kW**" in text


def test_no_energy_figure_is_guessed_from_a_variable_name(tmp_path, monkeypatch):
    fake = _fake_indigo([], [SimpleNamespace(id=5, name="pv_forecast_kwh", value="40"),
                             SimpleNamespace(id=6, name="grid_import_kwh", value="12")])
    text = _home(tmp_path, monkeypatch, fake, section="report",
                 report_sections=["energy"])["report"]
    assert "No energy device was recognised." in text
    assert "40" not in text.split("## Energy")[1] and "12" not in text.split("## Energy")[1]


# ── 34: the daily figures carry their own date ──────────────────────────────

def _energy(tmp_path, monkeypatch, states, whole=False):
    monkeypatch.setattr(eth, "indigo", _fake_indigo([_inverter(states)]))
    path = tmp_path / "daily_history.json"
    path.write_text("[]", encoding="utf-8")
    monkeypatch.setattr(eth, "_daily_history_path", lambda: str(path))
    handler = object.__new__(eth.EnergyToolsHandler)
    handler.logger, handler.tool_name = _LOG, "energy_tools"
    reply = dispatch_tool(tmp_path, "energy_history", {"days": 2},
                          energy_tools_handler=handler)
    return reply if whole else reply["today_so_far"]


def test_yesterdays_daily_figures_are_not_labelled_today(tmp_path, monkeypatch):
    yesterday = (date.today() - timedelta(days=1)).isoformat()
    live = _energy(tmp_path, monkeypatch, {"pvDailyKwh": 12.5, "dailyFiguresDate": yesterday})
    assert live["date"] == yesterday
    assert live["stale"] is True and live["pv_kwh"] == 12.5


def test_todays_daily_figures_are_today(tmp_path, monkeypatch):
    today = date.today().isoformat()
    live = _energy(tmp_path, monkeypatch, {"pvDailyKwh": 3.0, "dailyFiguresDate": today})
    assert live["date"] == today and "stale" not in live


def test_figures_with_no_date_are_left_out_with_the_reason(tmp_path, monkeypatch):
    # Audit D12: today_so_far.date is never null; undated figures are left
    # out and the reply says why.
    reply = _energy(tmp_path, monkeypatch, {"pvDailyKwh": 3.0}, whole=True)
    assert "today_so_far" not in reply
    assert "dailyFiguresDate" in reply["today_so_far_note"]


# ── 129: no all-clear over a lock nobody could read ─────────────────────────

def test_security_report_names_unread_locks(tmp_path, monkeypatch):
    fake = _fake_indigo([RelayDevice(731500211, "Back Door Lock", None),
                         SensorDevice(731500212, "Patio Door", False, enabled=False),
                         SensorDevice(731500213, "Hall Window", False)])
    reply = _home(tmp_path, monkeypatch, fake, section="report",
                  report_sections=["security"])
    text = reply["report"]
    assert "every lock is locked" not in text
    assert "2 could not be read" in text
    assert "Back Door Lock" in text and "Patio Door" in text


def test_security_section_lists_unread(tmp_path, monkeypatch):
    fake = _fake_indigo([RelayDevice(731500211, "Back Door Lock", None)])
    reply = _home(tmp_path, monkeypatch, fake, section="security")
    assert [e["name"] for e in reply["unread"]] == ["Back Door Lock"]


# ── 130: a trigger or schedule change is seen by the next home_status ───────

def test_home_status_is_read_afresh_each_time():
    """It counts triggers and schedules, and Indigo does not say when one
    changes, so a kept answer could be wrong for as long as it was kept."""
    from mcp_server import registry
    registry.load()
    assert "home_status" not in registry.cacheable_names()


# ── 180: one low-battery rule, named in each reply ──────────────────────────

def _flat(i, name, enabled):
    return SensorDevice(i, name, False, subType="", enabled=enabled,
                        states={"batteryLevel": 5})


def test_audit_and_home_status_name_their_battery_rule(tmp_path, monkeypatch):
    fake = _fake_indigo([_flat(731500221, "Shed Sensor", False),
                         _flat(731500222, "Loft Sensor", True)])
    monkeypatch.setattr(ah, "indigo", fake)
    audit = ah.AuditHandler(data_provider=None, logger=_LOG)
    low = audit.find_low_battery(20)
    assert {d["name"]: d["enabled"] for d in low["devices"]} == \
        {"Shed Sensor": False, "Loft Sensor": True}
    assert "disabled" in low["rule"]
    home = _home(tmp_path, monkeypatch, fake)
    assert [d["name"] for d in home["alerts"]["low_battery"]] == ["Loft Sensor"]
    assert home["alerts"]["low_battery_rule"].startswith("enabled devices only")


# ── 178: a device iteration cannot see is not an orphaned reference ─────────

def test_unconfigured_device_is_not_an_orphan(monkeypatch):
    fake = _fake_indigo([], hidden={731500231})
    monkeypatch.setattr(ah, "indigo", fake)
    monkeypatch.setattr(ah, "_scripts_dirs", lambda: ["x"])
    monkeypatch.setattr(ah, "_iter_script_files", lambda dirs, *a: iter(
        [("lamp.py", "indigo.device.turnOn(731500231)\nindigo.devices[731500232]\n")]))
    out = ah.AuditHandler(data_provider=None, logger=_LOG).find_conflicts()
    found = [v for v in out.values() if isinstance(v, dict) and "orphaned_script_refs" in v]
    orphans = {o["id"] for o in found[-1]["orphaned_script_refs"]}
    assert 731500231 not in orphans
    assert 731500232 in orphans


# ── 132: a failed event-log read is an error, not an empty success ────────────

def test_a_failed_event_log_read_is_reported_not_an_empty_list(tmp_path, monkeypatch):
    import logging
    import sys
    from unittest.mock import MagicMock

    from conftest import dispatch_tool
    from mcp_server.adapters.indigo_data_provider import IndigoDataProvider
    from mcp_server.tools.log_query.log_query_handler import LogQueryHandler

    server = MagicMock()
    server.getEventLogList.side_effect = RuntimeError("event log unavailable")
    monkeypatch.setattr(sys.modules["indigo"], "server", server, raising=False)
    provider = object.__new__(IndigoDataProvider)
    provider.logger = logging.getLogger("test-event-log")
    handler = LogQueryHandler(provider, provider.logger)
    reply = dispatch_tool(tmp_path, "query_event_log", {"line_count": 5},
                          log_query_handler=handler)
    assert reply.get("success") is not True
    assert "entries" not in reply or reply.get("error")
