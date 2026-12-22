#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_energy_tools.py
# Description: energy_daily_summary / energy_compare read SigenEnergyManager's
#              daily_history.json. Until 2.27.3 they parsed "[Daily]" log lines
#              the plugin never writes, so every total came back null.
# Author:      CliveS & Claude Opus 5.5
# Date:        23-09-2026
# Version:     1.0

import json
import logging
from datetime import date, timedelta

import pytest

from mcp_server.tools.energy_tools import energy_tools_handler as eth


def _rec(day, pv, imp, exp, home, partial=False):
    # Shape copied from a real record (field names only; values invented).
    return {"date": day.isoformat(), "month": day.strftime("%Y-%m"),
            "pv_kwh": pv, "grid_import_kwh": imp, "grid_export_kwh": exp,
            "home_kwh": home, "peak_soc": 100.0, "min_soc": 40.0,
            "energy_partial": partial, "tariff": "flux", "vpp_event": False}


@pytest.fixture
def history(tmp_path, monkeypatch):
    today = date.today()
    recs = [_rec(today - timedelta(days=i), 30.0 + i, 2.0, 10.0, 20.0)
            for i in range(1, 15)]
    recs[0]["energy_partial"] = True
    path = tmp_path / "daily_history.json"
    path.write_text(json.dumps(recs), encoding="utf-8")
    monkeypatch.setattr(eth, "_daily_history_path", lambda: str(path))
    monkeypatch.setattr(eth, "_today_so_far", lambda: {"pv_kwh": 5.0})
    return recs


def _handler():
    h = object.__new__(eth.EnergyToolsHandler)
    h.logger = logging.getLogger("t")
    h.tool_name = "energy_tools"
    return h


def test_summary_returns_real_totals(history):
    out = _handler().energy_daily_summary(days=7)
    assert out["success"] is True
    assert out["days_found"] == 7
    totals = out["period_totals"]
    assert totals["import_kwh"] == 14.0
    assert totals["home_kwh"] == 140.0
    assert totals["self_sufficiency_pct"] == 90.0
    assert totals["partial_days"] == 1
    assert out["daily"][-1]["date"] == (date.today() - timedelta(days=1)).isoformat()
    assert out["today_so_far"] == {"pv_kwh": 5.0}


def test_missing_days_are_named_not_zero_filled(history, tmp_path, monkeypatch):
    gappy = [r for r in history if r["date"] != (date.today() - timedelta(days=2)).isoformat()]
    path = tmp_path / "gappy.json"
    path.write_text(json.dumps(gappy), encoding="utf-8")
    monkeypatch.setattr(eth, "_daily_history_path", lambda: str(path))
    out = _handler().energy_daily_summary(days=3)
    assert out["days_found"] == 2
    assert out["missing_dates"] == [(date.today() - timedelta(days=2)).isoformat()]


def test_compare_this_week_against_last(history):
    out = _handler().energy_compare(7, 7, 7)
    a, b = out["period_a"], out["period_b"]
    assert a["to"] == (date.today() - timedelta(days=1)).isoformat()
    assert b["to"] == (date.today() - timedelta(days=8)).isoformat()
    assert a["days_found"] == 7 and b["days_found"] == 7
    # pv is 30+i per day, so last week's days carry 7 more each
    assert out["comparison"]["pv_kwh"]["delta"] == -49.0


def test_a_missing_field_is_never_counted_as_zero():
    rows = [{"date": "2026-01-01", "pv_kwh": None, "import_kwh": 1.0, "home_kwh": None}]
    totals = eth.summarise(rows)
    assert totals["pv_kwh"] is None
    assert totals["self_sufficiency_pct"] is None


def test_no_history_file_is_an_error(monkeypatch):
    monkeypatch.setattr(eth, "_daily_history_path", lambda: None)
    out = _handler().energy_daily_summary()
    assert out["success"] is False and "daily_history.json" in out["error"]


@pytest.mark.parametrize("installed,words,not_words", [
    (True, "installed but has not recorded a day yet", "not installed"),
    (False, "is not installed here", "has not recorded"),
    (None, "could not be checked", "not installed here"),
])
def test_no_record_says_which_plugin_it_needs_and_where_else_to_look(monkeypatch, installed,
                                                                     words, not_words):
    class Plugin:
        def isInstalled(self):
            if installed is None:
                raise RuntimeError("no answer")
            return installed
    monkeypatch.setattr(eth, "_daily_history_path", lambda: None)
    monkeypatch.setattr(eth.indigo.server, "getPlugin", lambda pid: Plugin(), raising=False)
    replies = [_handler().energy_daily_summary(), _handler().energy_compare(7, 7)]
    assert replies[0] == replies[1]
    error = replies[0]["error"]
    assert words in error and not_words not in error
    assert "SigenEnergyManager" in error and "device_history" in error


def _record(tmp_path, monkeypatch, recs):
    path = tmp_path / "record.json"
    path.write_text(json.dumps(recs), encoding="utf-8")
    monkeypatch.setattr(eth, "_daily_history_path", lambda: str(path))
    monkeypatch.setattr(eth, "_today_so_far", lambda: None)


def test_days_missing_from_one_period_are_not_a_change_in_use(tmp_path, monkeypatch):
    today = date.today()
    # Every day alike, but the earlier week has only two of its seven days.
    recs = [_rec(today - timedelta(days=i), 10.0, 5.0, 1.0, 20.0)
            for i in (1, 2, 3, 4, 5, 6, 7, 8, 9)]
    recs[0]["grid_import_kwh"] = None            # one day has no import figure
    _record(tmp_path, monkeypatch, recs)
    out = _handler().energy_compare(7, 7)
    assert out["comparison"]["pv_kwh"] == {
        "a": 70.0, "b": 20.0, "delta": None, "a_per_day": 10.0, "b_per_day": 10.0,
        "delta_per_day": 0.0, "pct_change": 0.0}
    assert out["comparison"]["import_kwh"]["a_per_day"] == 5.0
    assert len(out["period_b"]["missing_dates"]) == 5 and out["period_a"]["missing_dates"] == []
    assert "per_day" not in repr(out["comparison"]["self_sufficiency_pct"])
    notes = " ".join(out["notes"])
    assert "earlier period has 2 of its 7 days" in notes and "average day" in notes
    assert "pv_kwh, import_kwh" in notes


def test_a_figure_missing_from_a_day_on_record_is_not_a_change_in_use(tmp_path, monkeypatch):
    # Both weeks have all seven days, but one day of the recent week has no
    # import figure, so six days would be set against seven.
    recs = [_rec(date.today() - timedelta(days=i), 10.0, 5.0, 0.0, 20.0) for i in range(1, 15)]
    recs[0]["grid_import_kwh"] = None
    _record(tmp_path, monkeypatch, recs)
    out = _handler().energy_compare(7, 7)
    assert out["comparison"]["import_kwh"] == {
        "a": 30.0, "b": 35.0, "delta": None, "a_per_day": 5.0, "b_per_day": 5.0,
        "delta_per_day": 0.0, "pct_change": 0.0}
    assert out["comparison"]["pv_kwh"]["delta"] == 0.0


def test_a_change_from_nothing_has_no_percentage(tmp_path, monkeypatch):
    recs = [_rec(date.today() - timedelta(days=i), 10.0, 5.0 if i < 8 else 0.0, 0.0, 20.0)
            for i in range(1, 13)]
    _record(tmp_path, monkeypatch, recs)
    out = _handler().energy_compare(7, 7)["comparison"]["import_kwh"]
    assert out["b_per_day"] == 0.0 and out["delta_per_day"] == 5.0 and out["pct_change"] is None


def test_periods_with_every_day_present_are_compared_as_totals(history):
    out = _handler().energy_compare(7, 7)
    assert out["comparison"]["pv_kwh"] == {"a": 238.0, "b": 287.0, "delta": -49.0,
                                           "pct_change": -17.1}
    assert "notes" not in out


def test_days_past_the_limit_are_owned_up_to(history):
    out = _handler().energy_daily_summary(days=200)
    assert out["days_requested"] == 200 and out["days_used"] == 90 and "200" in out["days_note"]
    out = _handler().energy_daily_summary(days=7.0)
    assert out["days_requested"] == 7 and "days_used" not in out


def test_a_figure_json_cannot_hold_is_a_gap(tmp_path, monkeypatch):
    rec = _rec(date.today() - timedelta(days=1), float("nan"), 2.0, 1.0, 9.0)
    _record(tmp_path, monkeypatch, [rec])
    out = _handler().energy_daily_summary(days=1)
    assert out["daily"][0]["pv_kwh"] is None and out["period_totals"]["pv_kwh"] is None
    json.dumps(out, allow_nan=False)
