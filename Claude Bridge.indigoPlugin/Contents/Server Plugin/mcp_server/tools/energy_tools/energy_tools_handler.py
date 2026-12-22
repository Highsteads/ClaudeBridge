"""
Energy intelligence handler for ClaudeBridge MCP server.

Reads SigenEnergyManager's own files to provide historical energy analysis
without requiring InfluxDB.

Both are reached through the energy_history tool:
  - energy_daily_summary(days=14) : per-day kWh totals from daily_history.json
  - energy_compare(days_a, days_b): compare two N-day windows (e.g. this week vs last)
"""

import json
import logging
import math
import os
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

try:
    import indigo
except ImportError:
    pass

from ..base_handler import BaseToolHandler
from typing import TYPE_CHECKING

if TYPE_CHECKING:   # type hint only — importing it here would be circular
    from ...adapters.indigo_data_provider import IndigoDataProvider

SIGEN_PLUGIN_ID = "com.clives.indigoplugin.sigenergy-energy-manager"

def _clamp(value: Any, default: int, lo: int, hi: int) -> int:
    try:
        return max(lo, min(int(value), hi))
    except (ValueError, TypeError):
        return default


def _differs(asked: Any, used: int) -> bool:
    """Whether a number the caller gave is not the one that was used."""
    try:
        return float(asked) != used
    except (TypeError, ValueError):
        return True


def _figure(value: Any) -> Optional[float]:
    """A stored figure as a float; None for anything that is not one, so a gap
    is never counted and a reply never carries a number JSON cannot hold."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if math.isfinite(value) else None


def _no_record() -> Dict[str, Any]:
    """The refusal both tools give when there is no daily record to read. That
    the house does not have the plugin, and that the plugin has not written its
    first day yet, are different answers."""
    try:
        installed = bool(indigo.server.getPlugin(SIGEN_PLUGIN_ID).isInstalled())
    except Exception:
        installed = None
    if installed:
        why = ("SigenEnergyManager is installed but has not recorded a day yet: it writes its "
               "first daily record (daily_history.json) at midnight.")
    else:
        why = ("SigenEnergyManager is not installed here, so there is no daily record to read. "
               if installed is False else
               "There is no daily record to read (daily_history.json), and whether "
               "SigenEnergyManager is installed could not be checked. ")
        why += ("energy_history works only with that plugin, which manages a Sigenergy solar "
                "and battery system.")
    return {"success": False,
            "error": (f"{why} For a meter or smart plug's own readings use device_history on "
                      f"that device, with its energy column and bucket_minutes=1440.")}


def _daily_history_path() -> Optional[str]:
    base = indigo.server.getInstallFolderPath()
    path = os.path.join(base, "Preferences", "Plugins", SIGEN_PLUGIN_ID,
                        "daily_history.json")
    return path if os.path.isfile(path) else None


# daily_history.json field -> the name these tools have always reported.
_FIELDS = {
    "pv_kwh":          "pv_kwh",
    "grid_import_kwh": "import_kwh",
    "grid_export_kwh": "export_kwh",
    "home_kwh":        "home_kwh",
    "peak_soc":        "max_soc_pct",
    "min_soc":         "min_soc_pct",
}


# The figures that add up over days.
_KWH = ("pv_kwh", "import_kwh", "export_kwh", "home_kwh")


def load_daily_history(path: str) -> Dict[str, Dict[str, Any]]:
    """Map date -> {pv_kwh, import_kwh, export_kwh, home_kwh, max/min_soc_pct,
    partial}. A later record for the same date replaces an earlier one."""
    with open(path, encoding="utf-8") as fh:
        raw = json.load(fh)
    out: Dict[str, Dict[str, Any]] = {}
    for rec in raw if isinstance(raw, list) else []:
        if not isinstance(rec, dict) or not rec.get("date"):
            continue
        row: Dict[str, Any] = {"date": str(rec["date"])}
        for src, dst in _FIELDS.items():
            row[dst] = _figure(rec.get(src))
        row["partial"] = bool(rec.get("energy_partial", False))
        out[row["date"]] = row
    return out


def summarise(rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Sum the kWh fields that are present; never turn a missing value into 0.
    Self-sufficiency uses only days carrying both home and import figures."""
    totals: Dict[str, Any] = {}
    for key in _KWH:
        vals = [r[key] for r in rows if r.get(key) is not None]
        totals[key] = round(sum(vals), 2) if vals else None
    both = [r for r in rows if r.get("home_kwh") is not None and r.get("import_kwh") is not None]
    home = sum(r["home_kwh"] for r in both)
    imp  = sum(r["import_kwh"] for r in both)
    totals["self_sufficiency_pct"] = (
        round(max(0.0, min(100.0, (1 - imp / home) * 100)), 1) if home > 0 else None)
    totals["partial_days"] = sum(1 for r in rows if r.get("partial"))
    return totals


def _today_so_far() -> Optional[Dict[str, Any]]:
    """Today's running totals from the inverter device, which daily_history.json
    does not hold until midnight.

    SigenEnergyManager writes dailyFiguresDate in the same update as the daily
    kWh states, and only when all of them were written. The figures are today's
    only when that date is today: after midnight, before its first daily write,
    or through a Modbus outage they are an earlier day's. Those come back under
    their own date with stale true, never labelled as today."""
    states = {"pvDailyKwh": "pv_kwh", "gridDailyImportKwh": "import_kwh",
              "gridDailyExportKwh": "export_kwh", "homeDailyKwh": "home_kwh"}
    try:
        for dev in indigo.devices.iter(SIGEN_PLUGIN_ID):
            if dev.deviceTypeId == "sigenergyInverter":
                today = datetime.now().date().isoformat()
                figures_date = str(dev.states.get("dailyFiguresDate") or "").strip() or None
                out: Dict[str, Any] = {"date": figures_date}
                for state, key in states.items():
                    out[key] = _figure(dev.states.get(state))
                if figures_date == today:
                    return out
                if figures_date is None:
                    # No date to give them (audit D12): left out, and the
                    # reply says why, rather than a block whose date is null.
                    return {"_omitted": ("Today's running totals are left out: "
                                         "SigenEnergyManager does not say which day its daily "
                                         "figures belong to (no dailyFiguresDate state), so "
                                         "they may not be today's.")}
                out["stale"] = True
                out["note"] = (f"These daily figures are for {figures_date}, not today "
                               f"({today}). Today's have not been written yet.")
                return out
    except Exception:
        return None
    return None


class EnergyToolsHandler(BaseToolHandler):
    """Handler for SigenEnergyManager historical energy data."""

    def __init__(
        self,
        data_provider: "IndigoDataProvider",
        logger: Optional[logging.Logger] = None,
    ):
        super().__init__(tool_name="energy_tools", logger=logger)
        self.data_provider = data_provider

    # ────────────────────────────────────────────────────────────────────────
    # energy_daily_summary / energy_compare
    #
    # Both read SigenEnergyManager's own per-day record, daily_history.json,
    # written at midnight. Until 2.27.3 they parsed "[Daily]" lines out of the
    # plugin's log files — lines it has never written — so every total came
    # back null.
    # ────────────────────────────────────────────────────────────────────────

    def _history(self) -> Optional[Dict[str, Dict[str, Any]]]:
        path = _daily_history_path()
        if not path:
            return None
        return load_daily_history(path)

    def energy_daily_summary(self, days: int = 14) -> Dict[str, Any]:
        """Per-day kWh totals for the last N complete days, plus today so far."""
        self.log_incoming_request("energy_daily_summary", {"days": days})
        try:
            history = self._history()
            if history is None:
                return _no_record()
            asked = days
            days = _clamp(days, 14, 1, 90)
            today = datetime.now().date()
            dates = [(today - timedelta(days=i)).isoformat() for i in range(days, 0, -1)]
            daily = [history[d] for d in dates if d in history]
            result = {
                "success":        True,
                "source":         "SigenEnergyManager daily_history.json",
                "days_requested": asked,
                "days_found":     len(daily),
                "missing_dates":  [d for d in dates if d not in history],
                "period_totals":  summarise(daily),
                "daily":          daily,
            }
            if _differs(asked, days):
                result["days_used"] = days
                result["days_note"] = (f"days {asked!r} was out of range or not a whole number; "
                                       f"used {days} (1 to 90).")
            live = _today_so_far()
            if live and "_omitted" in live:
                result["today_so_far_note"] = live["_omitted"]
            elif live:
                result["today_so_far"] = live
            self.log_tool_outcome("energy_daily_summary", True, f"{len(daily)} days")
            return result
        except Exception as exc:
            return self.handle_exception(exc, "energy_daily_summary")

    def energy_compare(
        self,
        period_a_days: int = 7,
        period_b_days: int = 7,
        period_b_offset: Optional[int] = None,
    ) -> Dict[str, Any]:
        """
        Compare two periods of COMPLETE days.
        period_a = the last period_a_days days, ending yesterday
        period_b = period_b_days days, ending period_b_offset days before period_a ends

        Example: this week against last week — energy_compare(7, 7, 7)

        period_b_offset defaults to the CLAMPED length of period a, so the two
        periods sit side by side. It used to default from the unclamped value,
        and an offset shorter than period a makes the windows share days; the
        reply now says when either happens.
        """
        self.log_incoming_request("energy_compare",
                                  {"period_a_days": period_a_days,
                                   "period_b_days": period_b_days,
                                   "period_b_offset": period_b_offset})
        try:
            history = self._history()
            if history is None:
                return _no_record()
            asked = {"period_a_days": period_a_days, "period_b_days": period_b_days,
                     "period_b_offset": period_b_offset}
            period_a_days   = _clamp(period_a_days, 7, 1, 90)
            period_b_days   = _clamp(period_b_days, 7, 1, 90)
            period_b_offset = (period_a_days if period_b_offset is None
                               else _clamp(period_b_offset, period_a_days, 0, 365))
            used = {"period_a_days": period_a_days, "period_b_days": period_b_days,
                    "period_b_offset": period_b_offset}
            notes: List[str] = []
            for key, value in asked.items():
                if value is None:
                    continue
                if _differs(value, used[key]):
                    notes.append(f"{key} {value!r} was out of range or not a whole number; "
                                 f"used {used[key]}")
            if period_b_offset < period_a_days:
                shared = period_a_days - period_b_offset
                notes.append(f"The periods overlap: the earlier one ends only "
                             f"{period_b_offset} day(s) before the recent one, so they share "
                             f"{min(shared, period_b_days)} day(s). Use an offset of "
                             f"{period_a_days} or more for separate periods.")
            yesterday = datetime.now().date() - timedelta(days=1)

            def _window(end_offset: int, n_days: int) -> Dict[str, Any]:
                end = yesterday - timedelta(days=end_offset)
                dates = [(end - timedelta(days=i)).isoformat() for i in range(n_days - 1, -1, -1)]
                rows = [history[d] for d in dates if d in history]
                held = {k: sum(1 for r in rows if r.get(k) is not None) for k in _KWH}
                return {"from": dates[0], "to": dates[-1], "days_found": len(rows),
                        "missing_dates": [d for d in dates if d not in history],
                        **summarise(rows)}, held

            a, held_a = _window(0, period_a_days)
            b, held_b = _window(period_b_offset, period_b_days)
            uneven: List[str] = []

            def _diff(key):
                va, vb = a.get(key), b.get(key)
                if va is None or vb is None:
                    return {"a": va, "b": vb, "delta": None, "pct_change": None}
                if key in _KWH and held_a[key] != held_b[key]:
                    # Totals over unequal numbers of days are not a change in
                    # use, so the days that hold this figure are averaged.
                    uneven.append(key)
                    day_a, day_b = va / held_a[key], vb / held_b[key]
                    return {"a": va, "b": vb, "delta": None,
                            "a_per_day": round(day_a, 2), "b_per_day": round(day_b, 2),
                            "delta_per_day": round(day_a - day_b, 2),
                            "pct_change": (round((day_a - day_b) / day_b * 100, 1)
                                           if day_b else None)}
                delta = round(va - vb, 2)
                return {"a": va, "b": vb, "delta": delta,
                        "pct_change": round(delta / vb * 100, 1) if vb else None}

            result = {
                "success":    True,
                "source":     "SigenEnergyManager daily_history.json",
                "period_a":   {"label": f"last {period_a_days} complete days", **a},
                "period_b":   {"label": f"{period_b_days} days ending "
                                        f"{period_b_offset} days before period a", **b},
                "comparison": {k: _diff(k) for k in
                               ("pv_kwh", "import_kwh", "export_kwh", "home_kwh",
                                "self_sufficiency_pct")},
            }
            for label, period, length in (("recent", a, period_a_days),
                                          ("earlier", b, period_b_days)):
                if period["missing_dates"]:
                    notes.append(f"The {label} period has {period['days_found']} of its {length} "
                                 f"days on record (missing_dates lists the rest).")
            if uneven:
                notes.append(f"The two periods hold different numbers of days for "
                             f"{', '.join(uneven)}, so those are compared by the average day: "
                             f"pct_change and delta_per_day use the averages, and no total "
                             f"delta is given.")
            if notes:
                result["notes"] = notes
            self.log_tool_outcome("energy_compare", True, "Energy period comparison complete")
            return result
        except Exception as exc:
            return self.handle_exception(exc, "energy_compare")
