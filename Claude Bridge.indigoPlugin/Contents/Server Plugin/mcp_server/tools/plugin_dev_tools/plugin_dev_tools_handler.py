#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    plugin_dev_tools_handler.py
# Description: Plugin-development helper tools — diff source vs installed,
#              refresh pip deps, show installed package versions, validate
#              plugin XML, lint JS in bundled HTML, lint plugin.py against
#              the CliveS CLAUDE.md rules, and focused SQL Logger device
#              history queries. These are NOT IOM wrappers — they operate on
#              the plugin bundle and Indigo SQL Logger sqlite database.
# Author:      CliveS & Claude Opus 4.7
# Date:        25-09-2026
# Version:     1.3 (3.9.0: read a PostgreSQL SQL Logger; 3.8.2: db_last_written)
#
# All filesystem paths are derived at call time:
#   - installed plugin:  indigo.server.getInstallFolderPath() / Plugins / <name>.indigoPlugin
#   - source repo:       ~/GitHub/<RepoName> (falls back to ~/Documents/GitHub)
#   - SQL Logger DB:     indigo.server.getInstallFolderPath() / Logs / indigo_history.sqlite
#
# Returns are all dicts wrapped at the mcp_handler dispatch layer.

import glob
import hashlib
import logging
import os
import re
import shutil
import sqlite3
import subprocess
import tempfile
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

try:
    import indigo
except ImportError:
    pass

from ..base_handler import BaseToolHandler, CallerError
from . import history_buckets as _hb
from . import history_masking as _hm
from . import history_postgres as _pgh
from typing import TYPE_CHECKING

if TYPE_CHECKING:   # type hint only — importing it here would be circular
    from ...adapters.indigo_data_provider import IndigoDataProvider


# ── Bounds ──────────────────────────────────────────────────────────────────
# plugin_node_check_html spawns one `node --check` subprocess per inline
# <script> block, each with its own 10s timeout, all on the single dispatch
# thread — so an unbounded sweep of a script-heavy bundle froze the whole plugin
# for minutes. Cap the sweep and label a partial result rather than implying a
# clean bill of health.
_NODE_CHECK_MAX_BLOCKS      = 40
_NODE_CHECK_BUDGET_SECONDS  = 20   # the web server waits too; was 60 until 3.0.2

# device_history: the biggest window a single call will scan. The SQL Logger DB
# has no index on ts, so an over-wide window turns the per-column non-null probe
# into a full table scan while holding a read lock the logger's writes queue on.
_HISTORY_MAX_HOURS = 24 * 31

# Most rows a device_history summary reads, newest first. A summary reads
# every row in its window on the plugin's one dispatch thread, and a chatty
# device writes over a million rows a month; past the cap it reports the
# newest rows only and says so.
_SUMMARY_ROW_CAP = 250_000
# And the longest it may take. Warm, 250,000 rows of a 49-column table
# summarise in about a second; the first read of a range from disk took 14 s
# (measured 24-09-2026, Utility Room Fridge Freezer). The web server waits
# for the whole of it, so past this the query is stopped and the caller told
# to narrow the window.
_SUMMARY_TIME_BUDGET = 5.0
# SQLite virtual-machine steps between checks of that budget.
_SUMMARY_PROGRESS_STEPS = 10_000


# ── Path helpers ────────────────────────────────────────────────────────────

def _indigo_base() -> str:
    return indigo.server.getInstallFolderPath()

def _plugins_dir() -> str:
    return os.path.join(_indigo_base(), "Plugins")

def _utc_text_to_local(text: Any) -> Optional[str]:
    """A SQL Logger UTC timestamp as local 'YYYY-MM-DD HH:MM:SS'."""
    dt = _parse_utc_text(text)
    if dt is None:
        return None
    return dt.replace(tzinfo=timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M:%S")


def _parse_utc_text(text: Any) -> Optional[datetime]:
    try:
        dt = datetime.fromisoformat(str(text).strip())
    except (TypeError, ValueError):
        return None
    return dt.replace(tzinfo=None) if dt.tzinfo is None else \
        dt.astimezone(timezone.utc).replace(tzinfo=None)


_VALUES_SHOWN = 20


def _variable_summary(rows, before, start_utc: datetime, now_utc: datetime) -> Dict[str, Any]:
    """Changes, and each distinct value with how often it was set and how long
    it held inside [start_utc, now_utc]. `rows` are (ts, value) oldest first;
    `before` is the (ts, value) in force when the window opened, or None."""
    held: Dict[Any, float] = {}
    count: Dict[Any, int] = {}
    points: List[Tuple[datetime, Any]] = []
    if before is not None:
        points.append((start_utc, before[1]))
    for ts, value in rows:
        dt = _parse_utc_text(ts)
        if dt is None:
            continue
        points.append((dt, value))     # the query returns only rows inside the window
        count[value] = count.get(value, 0) + 1
    for i, (dt, value) in enumerate(points):
        end = points[i + 1][0] if i + 1 < len(points) else now_utc
        held[value] = held.get(value, 0.0) + max(0.0, (end - dt).total_seconds())
    window = max(1.0, (now_utc - start_utc).total_seconds())
    covered = sum(held.values())
    ranked = sorted(set(held) | set(count), key=lambda v: (-held.get(v, 0.0), str(v)))
    out: Dict[str, Any] = {
        "changes": len(rows),
        "distinct_values": len(ranked),
        "first_change": _utc_text_to_local(rows[0][0]) if rows else None,
        "last_change": _utc_text_to_local(rows[-1][0]) if rows else None,
        "values": [{"value": v, "times_set": count.get(v, 0),
                    "seconds_held": int(held.get(v, 0.0)),
                    "share_of_window": round(held.get(v, 0.0) / window, 3)}
                   for v in ranked[:_VALUES_SHOWN]],
    }
    if len(ranked) > _VALUES_SHOWN:
        out["values_not_shown"] = len(ranked) - _VALUES_SHOWN
    if covered < window - 1:
        out["unknown_seconds"] = int(window - covered)
        out["unknown_note"] = ("The SQL Logger holds nothing for this variable before the first "
                               "change shown, so its value at the start of the window is unknown.")
    numbers = []
    for dt, value in points:
        try:
            numbers.append(float(str(value).strip()))
        except (TypeError, ValueError):
            numbers = None
            break
    if numbers:
        weighted = sum(float(str(v).strip()) * secs for v, secs in held.items())
        out["numeric"] = {"min": min(numbers), "max": max(numbers),
                          "time_weighted_mean": round(weighted / covered, 4) if covered else None}
    return out


def _summarise_variable(result: Dict[str, Any], rows, before, start_utc: datetime,
                        now_utc: datetime) -> None:
    """Fill a variable summary into `result`. `rows` are (ts, value) oldest
    first, read newest first with one more than _SUMMARY_ROW_CAP. Past the cap
    the newest _SUMMARY_ROW_CAP changes are counted, and what the variable held
    between the window's start and the oldest of them is unknown, so it is not
    credited to any value."""
    capped = len(rows) > _SUMMARY_ROW_CAP
    if not capped:
        result.update(_variable_summary(rows, before, start_utc, now_utc))
        return
    rows = rows[-_SUMMARY_ROW_CAP:]
    result.update(_variable_summary(rows, None, start_utc, now_utc))
    result["changes_capped"] = True
    result["note"] = (f"More than {_SUMMARY_ROW_CAP:,} changes in the window; the newest "
                      f"{_SUMMARY_ROW_CAP:,} were counted, from {result['first_change']} on.")
    result["unknown_note"] = (f"The window holds more changes than this summary reads, so "
                              f"what the variable held before {result['first_change']} is "
                              f"not counted, and unknown_seconds covers that part.")


_DEFAULT_SQLITE_FILE = "indigo_history.sqlite"


def _sql_logger_pref(key: str) -> Optional[str]:
    """One value from the SQL Logger's preferences file, or None when the file
    or the key is missing. Only the key asked for is returned."""
    try:
        path = os.path.join(_indigo_base(), "Preferences", "Plugins", _SQL_LOGGER_PREFS)
        for el in ET.parse(path).getroot().iter():
            if el.tag == key:
                return (el.text or "").strip()
    except Exception:
        pass
    return None


def _sql_logger_db() -> str:
    """The SQLite file the SQL Logger writes to, resolved as the logger does:
    its SQLite file setting is used as given when it starts with '/', and is
    otherwise a name inside the Logs folder. The old absolute-path setting from
    Indigo 7.1 and earlier is the fallback, and the standard file name the last."""
    logs = os.path.join(_indigo_base(), "Logs")
    try:
        from_indigo = indigo.server.getLogsFolderPath()
        if isinstance(from_indigo, str) and from_indigo:
            logs = from_indigo
    except Exception:
        pass
    chosen = _sql_logger_pref("sqliteFilePath2") or _sql_logger_pref("sqliteFilePath") \
        or _DEFAULT_SQLITE_FILE
    return chosen if chosen.startswith("/") else os.path.join(logs, chosen)


# The SQL Logger's own preferences. Only the databaseType key is read from this
# file: it also holds the PostgreSQL password, which must never reach a reply.
_SQL_LOGGER_PREFS = "com.perceptiveautomation.indigoplugin.sql-logger.indiPref"

# A busy house writes to the history database every few seconds. One that has
# not been written for this long is not the database the logger is using.
_DB_STALE_SECONDS = 3600


def _sql_logger_type() -> Optional[str]:
    """The SQL Logger's database type, lower-case ('sqlite', 'postgresql'),
    or None when it cannot be read. Unknown is not a refusal: the caller only
    refuses on a type it can positively see is not SQLite."""
    value = (_sql_logger_pref("databaseType") or "").lower()
    return value or None


def _db_last_written(db_path: str) -> Optional[datetime]:
    """When the history database was last written (UTC): the newer of the file
    and its write-ahead log, which takes the writes first."""
    newest = None
    for candidate in (db_path, db_path + "-wal"):
        try:
            mtime = os.path.getmtime(candidate)
        except OSError:
            continue
        newest = mtime if newest is None else max(newest, mtime)
    if newest is None:
        return None
    return datetime.fromtimestamp(newest, tz=timezone.utc).replace(tzinfo=None)


def _history_source_refusal(db_type: Optional[str]) -> Optional[Dict[str, Any]]:
    """An error reply when the SQL Logger uses a database this tool cannot read."""
    if db_type is None or db_type == "sqlite" or db_type.startswith("postgres"):
        return None
    return {"success": False,
            "sql_logger_type": db_type,
            "error": (f"The SQL Logger is set to '{db_type}', and this tool reads only the "
                      f"SQLite and PostgreSQL databases. Any indigo_history.sqlite left in "
                      f"the Logs folder is old and no longer written to, so reading it would "
                      f"give wrong answers.")}


def _coerce_window(hours: Any, limit: Any) -> Tuple[int, int, bool]:
    """(hours, limit, hours_capped) from what the caller asked for. Only a
    missing value takes the default: 0 used to read as 'not given' and became
    24 hours (or 500 rows); anything below 1 is now 1, and the public tools say
    so in `window_note`."""
    try:
        limit = 500 if limit is None else max(1, min(int(float(limit)), 5000))
    except (TypeError, ValueError, OverflowError):
        limit = 500
    try:
        hours = 24 if hours is None else max(1, int(float(hours)))
    except (TypeError, ValueError, OverflowError):
        hours = 24
    capped = hours > _HISTORY_MAX_HOURS
    return min(hours, _HISTORY_MAX_HOURS), limit, capped


def _note_window_floor(result: Dict[str, Any], hours: Any, limit: Any) -> Dict[str, Any]:
    """Say so when hours or limit was below 1 and was read as 1."""
    if not isinstance(result, dict) or not result.get("success"):
        return result
    raised = []
    for label, value in (("hours", hours), ("limit", limit)):
        try:
            if value is not None and float(value) < 1:
                raised.append(label)
        except (TypeError, ValueError):
            pass
    if raised:
        result["window_note"] = (f"{' and '.join(raised)} below 1 was read as 1, the "
                                 f"smallest this tool reads.")
    return result


def _normalise_columns(columns: Any) -> Optional[List[str]]:
    if isinstance(columns, str):
        return [columns]   # one name, not a list of letters
    return columns


def _choose_columns(table: str, columns: Optional[List[str]],
                    all_cols: List[str]) -> Tuple[Optional[List[str]], Optional[Dict[str, Any]]]:
    """(columns to return, None), or (None, an error reply). Unknown names are a
    hard error naming the valid set: silently dropping them used to return walls
    of bare `ts` rows when a caller passed a state's camelCase name against the
    lowercase columns."""
    if not columns:
        return None, None
    unknown = [c for c in columns if c not in all_cols]
    if unknown:
        return None, {"success": False,
                      "error": f"Column(s) not in {table}: {', '.join(unknown)}. Valid columns "
                               f"(note: stored lowercase): "
                               f"{', '.join(c for c in all_cols if c != 'id')}"}
    cols = list(columns)
    if "ts" not in cols:
        cols = ["ts"] + cols
    return cols, None


def _now_utc() -> datetime:
    """Now, as naive UTC (one place, so a test can hold the clock still)."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _history_mode_refusal(summary: bool, bucket_minutes: Any,
                          list_columns: bool) -> Optional[Dict[str, Any]]:
    """summary, bucket_minutes and list_columns each give a different reply,
    so asking for two is refused rather than one silently winning."""
    chosen = [name for name, on in (("summary", summary),
                                    ("bucket_minutes", bucket_minutes is not None),
                                    ("list_columns", list_columns)) if on]
    if len(chosen) > 1:
        return {"success": False,
                "error": (f"{' and '.join(chosen)} each give a different reply; ask for one "
                          f"at a time.")}
    return None


def _columns_listing(table: str, did: int, typed: List[Tuple[str, str]]) -> Dict[str, Any]:
    """The logged columns of a device's table, each with its kind. Reads the
    table's definition only, no rows."""
    cols = [{"name": name, "kind": _hb.declared_kind(kind)}
            for name, kind in typed if name not in ("id", "ts")]
    return {"success": True, "table": table, "device_id": did, "column_count": len(cols),
            "columns": cols,
            "note": ("Each column is one device state, named in lower case (batterysoc, not "
                     "batterySoc). Pass names from here as columns.")}


def _bucket_columns_refusal(table: str, columns: Optional[List[str]], all_cols: List[str],
                            hours: int, minutes: int) -> Optional[Dict[str, Any]]:
    """Buckets need the columns named: a whole wide table would be a large
    read and a larger reply. Unknown names are refused by _choose_columns."""
    states = [c for c in all_cols if c not in ("id", "ts")]
    if not columns:
        return {"success": False,
                "error": (f"bucket_minutes needs columns: name up to {_hb.MAX_COLUMNS} of "
                          f"{table}'s columns (stored lower case): {', '.join(states)}")}
    wanted = [c for c in columns if c not in ("id", "ts")]
    if not wanted:
        return {"success": False,
                "error": f"columns names no state column of {table}; choose from: "
                         f"{', '.join(states)}"}
    if len(set(wanted)) > _hb.MAX_COLUMNS:
        return {"success": False,
                "error": (f"bucket_minutes takes at most {_hb.MAX_COLUMNS} columns at a time, "
                          f"got {len(set(wanted))}.")}
    too_big = _hb.cells_refusal(hours, minutes, len(set(wanted)))
    if too_big:
        return {"success": False, "error": too_big}
    return None


def _bucket_states(columns: List[str]) -> List[str]:
    """The state columns asked for, in order, once each."""
    out: List[str] = []
    for c in columns:
        if c not in ("id", "ts") and c not in out:
            out.append(c)
    return out


def _bucket_reply(table: str, did: int, hours: int, hours_capped: bool, minutes: int,
                  states: List[str], declared: Dict[str, Any], got: List[Tuple[Any, ...]],
                  carried: Dict[str, Any], start_utc: datetime,
                  now_utc: datetime) -> Dict[str, Any]:
    """The bucketed reply from rows read newest first as (id, ts, *values),
    ts as UTC text (SQLite) or a naive UTC datetime (PostgreSQL)."""
    truncated = len(got) > _hb.ROW_CAP
    rows = []
    for record in reversed(got[:_hb.ROW_CAP]):
        ts = record[1] if isinstance(record[1], datetime) else _parse_utc_text(record[1])
        if ts is None:
            continue
        rows.append((ts, dict(zip(states, record[2:]))))
    reply = _hb.build_reply(table, did, hours, hours_capped, minutes, states, declared,
                            rows, carried, start_utc, now_utc, truncated)
    if hours_capped:
        reply["hours_note"] = (f"hours was capped to {_HISTORY_MAX_HOURS} "
                               f"({_HISTORY_MAX_HOURS // 24} days).")
    return reply


def _device_rows_reply(table: str, did: int, hours: int, hours_capped: bool, limit: int,
                       cols: List[str], rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    # `hours` describes the window ASKED FOR; `limit` caps rows from the newest
    # end. On a chatty device those disagree wildly: hours=24, limit=500 can
    # return the last ten minutes. Report the span actually covered and flag it.
    # The callers read limit + 1 rows, so a window holding exactly `limit` rows
    # is not called truncated.
    truncated = len(rows) > limit
    rows = rows[:limit]
    ts_values = [r.get("ts") for r in rows if r.get("ts")]
    result = {
        "success":       True,
        "table":         table,
        "device_id":     did,
        "hours":         hours,
        "hours_capped":  hours_capped,
        "row_count":     len(rows),
        "truncated":     truncated,
        "columns":       cols,
        "ts_timezone":   "local",
        "ts_newest":     ts_values[0]  if ts_values else None,
        "ts_oldest":     ts_values[-1] if ts_values else None,
        "rows":          rows,
    }
    if truncated:
        result["note"] = (
            f"Hit the {limit}-row limit, so these are the NEWEST {limit} rows "
            f"only \u2014 they cover {result['ts_oldest']} to {result['ts_newest']}, "
            f"not the full {hours}h asked for. Raise limit or narrow hours to "
            f"see earlier data."
        )
    if hours_capped:
        result["hours_note"] = (
            f"hours was capped to {_HISTORY_MAX_HOURS} "
            f"({_HISTORY_MAX_HOURS // 24} days)."
        )
    return result


def _device_summary_reply(table: str, did: int, hours: int, hours_capped: bool,
                          truncated: bool, total: int, ts_oldest: Optional[str],
                          ts_newest: Optional[str], per_day: Dict[str, int],
                          per_column: Dict[str, Dict[str, Any]],
                          states: List[str]) -> Dict[str, Any]:
    busiest = sorted(per_column.items(), key=lambda kv: -kv[1]["rows_with_value"])
    result = {
        "success":       True,
        "summary":       True,
        "table":         table,
        "device_id":     did,
        "hours":         hours,
        "hours_capped":  hours_capped,
        "row_count":     total,
        "truncated":     truncated,
        "ts_timezone":   "local",
        "ts_oldest":     ts_oldest,
        "ts_newest":     ts_newest,
        "rows_per_day":  dict(sorted(per_day.items())),
        "columns":       dict(busiest),
        "never_written": [c for c in states if c not in per_column],
        "note":          ("Each SQL Logger row is one state update, so rows_with_value "
                          "counts how often a state was written in the window. "
                          "Columns are ordered busiest first."),
    }
    if truncated:
        result["truncated_note"] = (
            f"Summarised about the newest {_SUMMARY_ROW_CAP} rows only, covering "
            f"{result['ts_oldest']} to {result['ts_newest']}. Narrow hours for an "
            f"exact count of the whole window.")
    if hours_capped:
        result["hours_note"] = (f"hours was capped to {_HISTORY_MAX_HOURS} "
                                f"({_HISTORY_MAX_HOURS // 24} days).")
    return result


def _variable_rows_reply(result: Dict[str, Any], rows: List[Dict[str, Any]], limit: int,
                         hours: int, before: Any) -> Dict[str, Any]:
    # The callers read limit + 1 rows: truncated means an older one exists.
    truncated = len(rows) > limit
    rows = rows[:limit]
    result.update({
        "row_count": len(rows), "truncated": truncated,
        "ts_newest": rows[0]["ts"] if rows else None,
        "ts_oldest": rows[-1]["ts"] if rows else None,
        "rows": rows,
    })
    if truncated:
        result["note"] = (
            f"Hit the {limit}-row limit, so these are the NEWEST {limit} "
            f"changes only, from {result['ts_oldest']}; raise limit or "
            f"narrow hours for earlier ones.")
    elif not rows:
        result["note"] = (f"No change in the last {hours} hours"
                          + (f"; the value has been {before[1]!r} since "
                             f"{result['value_before']['ts']}"
                             if before else "") + ".")
    return result


def _window_start_unknown(table: str) -> Dict[str, Any]:
    return {"success": False,
            "error": (f"Could not find where the window starts in {table} (the database "
                      f"was busy). Nothing was read, because without that start the rows "
                      f"could be older than the window asked for. Try again in a moment.")}


def _utc_dt_to_local(value: Any) -> Optional[str]:
    return _utc_text_to_local(value.isoformat(sep=" ")) if isinstance(value, datetime) else None


def _pg_candidates() -> List[Tuple[str, Dict[str, Any]]]:
    """Where to find the PostgreSQL login, best first: the SQL Logger's own
    settings, then Claude Bridge's (IndigoSecrets.py, then Configure)."""
    base = _indigo_base()
    found = []
    own = _pgh.logger_settings(os.path.join(base, "Preferences", "Plugins", _SQL_LOGGER_PREFS))
    if own:
        found.append(("SQL Logger settings", own))
    secrets = _pgh.read_secrets(os.path.join(os.path.dirname(base), "IndigoSecrets.py"))
    prefs = getattr(getattr(globals().get("indigo"), "activePlugin", None), "pluginPrefs", None)
    found.extend(_pgh.claude_bridge_settings(secrets, prefs))
    return found


def _pg_connect() -> "_pgh.PostgresHistory":
    return _pgh.PostgresHistory.connect(_pg_candidates(), _indigo_base())


def _note_pg_source(result: Dict[str, Any], pg: "_pgh.PostgresHistory") -> Dict[str, Any]:
    if isinstance(result, dict) and result.get("success"):
        result["source"] = "postgresql"
        result["credentials_from"] = pg.source
    return result


def _note_db_freshness(result: Dict[str, Any], db_path: str) -> Dict[str, Any]:
    """Say when the database was last written, and warn when it looks abandoned,
    so an empty window can never pass for 'nothing changed'."""
    if not isinstance(result, dict) or not result.get("success"):
        return result
    written = _db_last_written(db_path)
    if written is None:
        return result
    result["db_last_written"] = _utc_text_to_local(written.isoformat(sep=" "))
    age = (datetime.now(timezone.utc).replace(tzinfo=None) - written).total_seconds()
    if age > _DB_STALE_SECONDS:
        result["db_stale"] = True
        result["warning"] = (
            f"The history database was last written {result['db_last_written']} "
            f"(local), about {int(age // 3600)} hours ago. If the SQL Logger has been "
            f"switched to another database, this file is out of date and an empty "
            f"result does not mean nothing changed.")
    return result

def _github_root() -> str:
    """Best-effort: the user's GitHub clone root.

    ~/GitHub first — the clones moved there on 17-Aug-2026, out of iCloud
    Drive, which had been evicting .git files and resurrecting overwritten
    files as numbered copies. ~/Documents/GitHub stays as the fallback for an
    install that still keeps them there. Until 02-Sep-2026 this returned the
    old path only, so plugin_diff_source_vs_installed answered "no source
    repo" for every plugin on this machine for two weeks."""
    for cand in ("~/GitHub", "~/Documents/GitHub"):
        path = os.path.expanduser(cand)
        if os.path.isdir(path):
            return path
    return os.path.expanduser("~/GitHub")

def _resolve_node() -> Optional[str]:
    """Locate the node binary. Indigo's plugin host runs with a minimal PATH
    that omits Homebrew dirs, so a bare 'node' lookup fails on Apple Silicon
    even when node is installed. Try PATH first, then the common Homebrew /
    system install locations."""
    found = shutil.which("node")
    if found:
        return found
    for candidate in ("/opt/homebrew/bin/node", "/usr/local/bin/node", "/usr/bin/node"):
        if os.path.exists(candidate):
            return candidate
    return None


_TYPE_RE = re.compile(r'type\s*=\s*["\']([^"\']*)["\']', re.IGNORECASE)


def _script_type(attrs: str) -> str:
    """The lower-cased type= of a <script> tag, "" when absent."""
    m = _TYPE_RE.search(attrs or "")
    return m.group(1).strip().lower() if m else ""


def _single_match(plugin_name: str, names, parent: str) -> Optional[str]:
    """The one partial match, None for none, CallerError for several."""
    if not names:
        return None
    if len(names) > 1:
        raise CallerError(
            f"'{plugin_name}' matches {len(names)}: {', '.join(names)}. "
            f"Use the full name.")
    return os.path.join(parent, names[0])


def _resolve_installed_bundle(plugin_name: str) -> Optional[str]:
    """
    Find the installed .indigoPlugin directory matching a name. Accepts:
      - exact directory name ('Claude Bridge.indigoPlugin')
      - bare plugin name ('Claude Bridge')
      - case-insensitive partial match
    """
    pd = _plugins_dir()
    if not os.path.isdir(pd):
        return None
    # Force a flat name — a client value with path separators or '..' must not
    # escape the Plugins folder (these tools read files / restart by bundle id).
    pn = os.path.basename((plugin_name or "").strip())
    if not pn or pn in (".", ".."):
        return None
    pd_real = os.path.realpath(pd)

    def _contained(p: str) -> bool:
        rp = os.path.realpath(p)
        return rp == pd_real or rp.startswith(pd_real + os.sep)

    # Exact dir
    direct = os.path.join(pd, pn if pn.endswith(".indigoPlugin") else pn + ".indigoPlugin")
    if os.path.isdir(direct) and _contained(direct):
        return direct
    # Case-insensitive scan. An exact name wins; a partial one must be the
    # ONLY partial match. Taking the first listdir hit let "Bridge" resolve to
    # whichever of three *Bridge bundles came first, so plugin_refresh_deps
    # could reset and restart the wrong plugin (3.0.2).
    pn_low = pn.lower().replace(".indigoplugin", "")
    partial = []
    for entry in sorted(os.listdir(pd)):
        if entry.endswith(".indigoPlugin"):
            stem = entry[:-len(".indigoPlugin")].lower()
            cand = os.path.join(pd, entry)
            if not _contained(cand):
                continue
            if stem == pn_low or stem.lstrip(".") == pn_low:
                return cand
            if pn_low in stem:
                partial.append(entry)
    return _single_match(plugin_name, partial, pd)


def _resolve_source_repo(plugin_name: str) -> Optional[str]:
    """
    Find the source repo for a plugin under the GitHub clone root. Tries:
      - exact match
      - case-insensitive
      - stripped-spaces variant ('Claude Bridge' → 'ClaudeBridge')
    """
    root = _github_root()
    if not os.path.isdir(root):
        return None
    # Force a flat name so a separator/'..' can't escape the GitHub root.
    pn = os.path.basename((plugin_name or "").strip())
    if not pn or pn in (".", ".."):
        return None
    root_real = os.path.realpath(root)

    def _contained(p: str) -> Optional[str]:
        rp = os.path.realpath(p)
        return p if (rp == root_real or rp.startswith(root_real + os.sep)) else None

    candidates = [
        pn,
        pn.replace(" ", ""),
        pn.replace(".indigoPlugin", ""),
        pn.replace(" ", "").replace(".indigoPlugin", ""),
    ]
    entries = os.listdir(root)
    low_map = {e.lower(): e for e in entries}
    for cand in candidates:
        if cand in entries:
            return _contained(os.path.join(root, cand))
        if cand.lower() in low_map:
            return _contained(os.path.join(root, low_map[cand.lower()]))
    # Partial fallback — only when exactly one repo matches (see above).
    stem = pn.replace(" ", "").replace(".indigoPlugin", "").lower()
    partial = sorted(e for e in entries if stem and stem in e.lower())
    hit = _single_match(plugin_name, partial, root)
    return _contained(hit) if hit else None


def _node_check_dir() -> str:
    """Where plugin_node_check_html writes each script block for node to read:
    the plugin's cache folder under the user's Library, created on first use."""
    path = os.path.join(os.path.expanduser("~"), "Library", "Caches", "ClaudeBridge",
                        "node-check")
    os.makedirs(path, exist_ok=True)
    return path


def _file_hash(path: str) -> str:
    """SHA-256 of a file's contents, truncated to 12 hex chars for compact diffs."""
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()[:12]


# ════════════════════════════════════════════════════════════════════════════


def _quote_ident(name: str) -> str:
    """Quote an SQLite identifier (names come from PRAGMA table_info)."""
    return '"' + str(name).replace('"', '""') + '"'


class PluginDevToolsHandler(BaseToolHandler):
    """v2.6.0 plugin-development helpers."""

    def __init__(
        self,
        data_provider: "IndigoDataProvider",
        logger: Optional[logging.Logger] = None,
    ):
        super().__init__(tool_name="plugin_dev_tools", logger=logger)
        self.data_provider = data_provider

    # ════════════════════════════════════════════════════════════════════════
    # plugin_diff_source_vs_installed
    # ════════════════════════════════════════════════════════════════════════

    def plugin_diff_source_vs_installed(self, plugin_name: str) -> Dict[str, Any]:
        """
        Compare a plugin's source repo bundle against the installed bundle.
        Surfaces drift that breaks stuff silently (e.g. static-asset rewrites
        that didn't sync, version-bump mismatches). Contents/Packages is
        skipped, so this cannot see a gutted Packages dir: the packages check
        lists what is there.
        """
        self.log_incoming_request("plugin_diff_source_vs_installed",
                                  {"plugin_name": plugin_name})
        try:
            installed = _resolve_installed_bundle(plugin_name)
            if not installed:
                return {"success": False,
                        "error": f"No installed bundle matches '{plugin_name}'"}
            repo = _resolve_source_repo(plugin_name)
            if not repo:
                return {"success": False,
                        "error": f"No source repo matches '{plugin_name}' under {_github_root()}"}

            # Source bundle lives at <repo>/<X>.indigoPlugin
            bundle_name = os.path.basename(installed)
            src_bundle = os.path.join(repo, bundle_name)
            if not os.path.isdir(src_bundle):
                # Try first .indigoPlugin under repo
                hits = sorted(d for d in os.listdir(repo) if d.endswith(".indigoPlugin"))
                if not hits:
                    return {"success": False,
                            "error": f"No .indigoPlugin found at repo root {repo}"}
                if len(hits) > 1:
                    return {"success": False,
                            "error": (f"{repo} holds {len(hits)} bundles "
                                      f"({', '.join(hits)}); none is named "
                                      f"{bundle_name}")}
                src_bundle = os.path.join(repo, hits[0])

            # Walk both bundles. Skip caches/packages — Indigo manages those.
            SKIP_DIRS = {"__pycache__", "Packages", ".git"}

            def _walk(root: str) -> Dict[str, Tuple[int, str]]:
                """Return {rel_path: (size, hash12)}."""
                out: Dict[str, Tuple[int, str]] = {}
                for dp, dirs, files in os.walk(root):
                    dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
                    for f in files:
                        if f in (".DS_Store",) or f.endswith((".pyc", ".pyo")):
                            continue
                        full = os.path.join(dp, f)
                        rel = os.path.relpath(full, root)
                        try:
                            size = os.path.getsize(full)
                            h = _file_hash(full)
                        except OSError:
                            continue
                        out[rel] = (size, h)
                return out

            src_files = _walk(src_bundle)
            inst_files = _walk(installed)

            only_in_src = sorted(set(src_files) - set(inst_files))
            only_in_inst = sorted(set(inst_files) - set(src_files))
            common = sorted(set(src_files) & set(inst_files))
            changed = []
            for rel in common:
                if src_files[rel] != inst_files[rel]:
                    changed.append({
                        "file":            rel,
                        "src_size":        src_files[rel][0],
                        "installed_size":  inst_files[rel][0],
                        "src_hash":        src_files[rel][1],
                        "installed_hash":  inst_files[rel][1],
                    })

            in_sync = not (only_in_src or only_in_inst or changed)
            return {
                "success":           True,
                "in_sync":           in_sync,
                "source_bundle":     src_bundle,
                "installed_bundle":  installed,
                "src_file_count":    len(src_files),
                "inst_file_count":   len(inst_files),
                "only_in_source":    only_in_src,
                "only_in_installed": only_in_inst,
                "changed_files":     changed,
                "summary":           (f"in sync — {len(common)} files match"
                                      if in_sync else
                                      f"{len(changed)} changed, "
                                      f"{len(only_in_src)} source-only, "
                                      f"{len(only_in_inst)} installed-only"),
            }
        except Exception as exc:
            return self.handle_exception(exc, "plugin_diff_source_vs_installed")

    # ════════════════════════════════════════════════════════════════════════
    # plugin_refresh_deps
    # ════════════════════════════════════════════════════════════════════════

    def plugin_refresh_deps(self, plugin_name: str,
                            restart: bool = False) -> Dict[str, Any]:
        """
        Delete the 3.13-pip-install-log-success.txt marker so Indigo re-runs
        requirements.txt on next plugin start, and optionally restart the
        plugin, only when it is enabled. The Packages dir itself is left alone.
        """
        self.log_incoming_request("plugin_refresh_deps",
                                  {"plugin_name": plugin_name, "restart": restart})
        # The word "no", "off" or "0" is a non-empty string, so `if restart:`
        # restarted the plugin when asked not to (finding 64).
        from ...toolsets._schema import coerce_bool
        restart = coerce_bool(restart)
        try:
            installed = _resolve_installed_bundle(plugin_name)
            if not installed:
                return {"success": False,
                        "error": f"No installed bundle matches '{plugin_name}'"}

            packages_dir = os.path.join(installed, "Contents", "Packages")
            if not os.path.isdir(packages_dir):
                return {"success": False,
                        "error": f"No Packages/ dir at {packages_dir} — "
                                 f"plugin may be stdlib-only"}

            # Find all success markers (Indigo names them per Python version)
            removed = []
            for marker in glob.glob(os.path.join(packages_dir, "*-pip-install-log-success.txt")):
                try:
                    os.remove(marker)
                    removed.append(os.path.basename(marker))
                except OSError as e:
                    return {"success": False, "error": f"Could not remove {marker}: {e}"}

            result = {
                "success":          True,
                "installed_bundle": installed,
                "markers_removed":  removed,
                "restart_requested": bool(restart),
            }

            if restart:
                # Read bundle ID from Info.plist
                import plistlib
                with open(os.path.join(installed, "Contents", "Info.plist"), "rb") as f:
                    plist = plistlib.load(f)
                bundle_id = plist.get("CFBundleIdentifier", "")
                if not bundle_id:
                    return {**result, "restart_error":
                            "Could not read CFBundleIdentifier from Info.plist"}
                # Never self-restart ClaudeBridge from inside its own MCP session:
                # it kills the in-flight response and blacks out IWS for minutes
                # (the same reason restart_plugin refuses). Markers are already
                # removed; tell the caller to reload via the Plugins menu instead.
                if bundle_id == "com.clives.indigoplugin.claudebridge":
                    return {**result, "restarted": False, "restart_skipped": True,
                            "message": (f"Removed {len(removed)} success marker(s). "
                                        "Refusing to self-restart Claude Bridge (would kill this "
                                        "MCP session and black out IWS) — reload it from "
                                        "Plugins → Claude Bridge → Reload to rebuild dependencies.")}
                try:
                    plugin = indigo.server.getPlugin(bundle_id)
                    # getPlugin answers for any id; an empty pluginFolderPath
                    # means no such plugin is installed.
                    if plugin is None or not getattr(plugin, "pluginFolderPath", ""):
                        return {**result, "restarted": False,
                                "restart_error": f"No plugin registered with id {bundle_id}"}
                    if not plugin.isEnabled():
                        result.update({"restarted": False, "bundle_id": bundle_id,
                                       "message": (f"Removed {len(removed)} success marker(s). "
                                                   f"Did not restart: the plugin is not "
                                                   f"enabled. It re-installs its requirements "
                                                   f"when it is next enabled.")})
                        self.log_tool_outcome("plugin_refresh_deps", True, result["message"])
                        return result
                    plugin.restart(waitUntilDone=False)
                    result["restarted"] = True
                    result["bundle_id"] = bundle_id
                except Exception as e:
                    return {**result, "restarted": False, "restart_error": str(e)}

            result["message"] = (f"Removed {len(removed)} success marker(s)"
                                 + (" and asked the plugin to restart" if restart else
                                    " — plugin will re-install requirements on next restart"))
            self.log_tool_outcome("plugin_refresh_deps", True, result["message"])
            return result
        except Exception as exc:
            return self.handle_exception(exc, "plugin_refresh_deps")

    # ════════════════════════════════════════════════════════════════════════
    # plugin_show_packages_versions
    # ════════════════════════════════════════════════════════════════════════

    def plugin_show_packages_versions(self, plugin_name: str) -> Dict[str, Any]:
        """
        Walk Contents/Packages/*.dist-info/METADATA for an installed plugin
        and return the {name: version} map. Useful for confirming the right
        version of a third-party lib is actually bundled.
        """
        self.log_incoming_request("plugin_show_packages_versions",
                                  {"plugin_name": plugin_name})
        try:
            installed = _resolve_installed_bundle(plugin_name)
            if not installed:
                return {"success": False,
                        "error": f"No installed bundle matches '{plugin_name}'"}
            packages_dir = os.path.join(installed, "Contents", "Packages")
            if not os.path.isdir(packages_dir):
                return {"success": True,
                        "installed_bundle": installed,
                        "packages_dir_exists": False,
                        "packages": [],
                        "message": "No Packages/ dir — stdlib-only plugin"}

            packages: List[Dict[str, str]] = []
            for entry in sorted(os.listdir(packages_dir)):
                if entry.endswith(".dist-info"):
                    meta_path = os.path.join(packages_dir, entry, "METADATA")
                    if not os.path.isfile(meta_path):
                        continue
                    name = ""
                    version = ""
                    try:
                        with open(meta_path, "r", encoding="utf-8", errors="ignore") as f:
                            for line in f:
                                if line.startswith("Name:"):
                                    name = line.split(":", 1)[1].strip()
                                elif line.startswith("Version:"):
                                    version = line.split(":", 1)[1].strip()
                                if name and version:
                                    break
                    except OSError:
                        continue
                    packages.append({
                        "name":      name or entry.split("-")[0],
                        "version":   version or "?",
                        "dist_info": entry,
                    })

            # Detect success marker too
            markers = glob.glob(os.path.join(packages_dir, "*-pip-install-log-success.txt"))

            return {
                "success":             True,
                "installed_bundle":    installed,
                "packages_dir":        packages_dir,
                "packages_count":      len(packages),
                "packages":            packages,
                "install_markers":     [os.path.basename(m) for m in markers],
            }
        except Exception as exc:
            return self.handle_exception(exc, "plugin_show_packages_versions")

    # ════════════════════════════════════════════════════════════════════════
    # plugin_validate_xml
    # ════════════════════════════════════════════════════════════════════════

    def plugin_validate_xml(self, plugin_name: str) -> Dict[str, Any]:
        """
        Parse Devices.xml / Actions.xml / Events.xml / MenuItems.xml /
        PluginConfig.xml and check the established naming rules:
          - state IDs must be camelCase ASCII (no underscores)
          - pluginProps keys cannot start with underscore
          - Actions.xml uiPath values must have no spaces
        Returns a list of findings.
        """
        self.log_incoming_request("plugin_validate_xml", {"plugin_name": plugin_name})
        try:
            installed = _resolve_installed_bundle(plugin_name)
            if not installed:
                return {"success": False,
                        "error": f"No installed bundle matches '{plugin_name}'"}
            sp = os.path.join(installed, "Contents", "Server Plugin")

            findings: List[Dict[str, Any]] = []
            files_checked: List[str] = []

            def _add(fname: str, severity: str, rule: str, msg: str):
                findings.append({"file": fname, "severity": severity,
                                 "rule": rule, "message": msg})

            # Devices.xml — state ID rules
            devices_xml = os.path.join(sp, "Devices.xml")
            if os.path.isfile(devices_xml):
                files_checked.append("Devices.xml")
                try:
                    tree = ET.parse(devices_xml)
                    for state in tree.iter("State"):
                        sid = state.get("id", "")
                        if not sid:
                            _add("Devices.xml", "error", "state_id_empty",
                                 "<State> with no id attribute")
                            continue
                        if not sid[0].isalpha() or not sid[0].isascii():
                            _add("Devices.xml", "error", "state_id_invalid_first",
                                 f"State id '{sid}' must start with an ASCII letter")
                        if not all(c.isalnum() and c.isascii() for c in sid):
                            _add("Devices.xml", "error", "state_id_non_alnum",
                                 f"State id '{sid}' contains non-alphanumeric chars (no underscores allowed)")
                    # Check for reserved batteryLevel use
                    for state in tree.iter("State"):
                        if state.get("id") == "batteryLevel":
                            _add("Devices.xml", "error", "reserved_state_id",
                                 "State id 'batteryLevel' is reserved — use 'battery' instead")
                except ET.ParseError as e:
                    _add("Devices.xml", "error", "xml_parse_error", str(e))

            # Actions.xml — uiPath no spaces
            actions_xml = os.path.join(sp, "Actions.xml")
            if os.path.isfile(actions_xml):
                files_checked.append("Actions.xml")
                try:
                    tree = ET.parse(actions_xml)
                    for action in tree.iter("Action"):
                        uipath = action.get("uiPath", "")
                        if uipath and " " in uipath:
                            _add("Actions.xml", "error", "uipath_has_spaces",
                                 f"Action {action.get('id','?')} uiPath='{uipath}' "
                                 f"— spaces cause client crash, use PascalCase")
                except ET.ParseError as e:
                    _add("Actions.xml", "error", "xml_parse_error", str(e))

            # Events.xml + MenuItems.xml — syntax only
            for fname in ("Events.xml", "MenuItems.xml", "PluginConfig.xml"):
                path = os.path.join(sp, fname)
                if os.path.isfile(path):
                    files_checked.append(fname)
                    try:
                        ET.parse(path)
                    except ET.ParseError as e:
                        _add(fname, "error", "xml_parse_error", str(e))

            errors   = sum(1 for f in findings if f["severity"] == "error")
            warnings = sum(1 for f in findings if f["severity"] == "warning")

            return {
                "success":           True,
                "installed_bundle":  installed,
                "files_checked":     files_checked,
                "findings_count":    len(findings),
                "errors":            errors,
                "warnings":          warnings,
                "findings":          findings,
            }
        except Exception as exc:
            return self.handle_exception(exc, "plugin_validate_xml")

    # ════════════════════════════════════════════════════════════════════════
    # plugin_node_check_html
    # ════════════════════════════════════════════════════════════════════════

    def plugin_node_check_html(self, plugin_name: str) -> Dict[str, Any]:
        """
        Find <script> blocks in any HTML file under the bundle's Resources/
        directory and run `node --check` on each. Catches the Dashboards-style
        'stale JS paste hangs the page' class of bugs in 50ms per block.
        """
        self.log_incoming_request("plugin_node_check_html", {"plugin_name": plugin_name})
        try:
            # Confirm node is available (resolve absolute path — Indigo's
            # plugin host PATH omits Homebrew dirs on Apple Silicon)
            node_bin = _resolve_node()
            if not node_bin:
                return {"success": False,
                        "error": "node not found (looked on PATH and in "
                                 "/opt/homebrew/bin, /usr/local/bin, /usr/bin)"}
            try:
                v = subprocess.run([node_bin, "--version"], capture_output=True,
                                   text=True, encoding="utf-8", errors="replace",
                                   timeout=5)
                node_version = v.stdout.strip()
            except (FileNotFoundError, subprocess.TimeoutExpired):
                return {"success": False, "error": f"node at {node_bin} failed to run"}

            installed = _resolve_installed_bundle(plugin_name)
            if not installed:
                return {"success": False,
                        "error": f"No installed bundle matches '{plugin_name}'"}
            resources = os.path.join(installed, "Contents", "Resources")
            if not os.path.isdir(resources):
                return {"success": True,
                        "installed_bundle": installed,
                        "node_version": node_version,
                        "html_files": [],
                        "message": "No Resources/ dir — nothing to check"}

            # Walk all HTML
            html_files = []
            for dp, _, files in os.walk(resources):
                for f in files:
                    if f.endswith((".html", ".htm")):
                        html_files.append(os.path.join(dp, f))

            script_re = re.compile(
                r"<script(?P<attrs>[^>]*)>(?P<body>.*?)</script>",
                re.DOTALL | re.IGNORECASE,
            )
            src_re = re.compile(r'src\s*=\s*["\'][^"\']+["\']', re.IGNORECASE)

            findings = []
            total_blocks = 0
            # Each block is a separate node subprocess at up to 10s, run on the
            # single dispatch thread — a plugin with 30 inline blocks was a
            # 5-minute freeze of everything. Budget the whole sweep.
            deadline     = time.time() + _NODE_CHECK_BUDGET_SECONDS
            check_capped = False
            for path in html_files:
                if check_capped:
                    break
                rel = os.path.relpath(path, installed)
                try:
                    # errors="replace": one stray byte must not abort the sweep
                    # and throw away every finding already collected.
                    with open(path, encoding="utf-8", errors="replace") as f:
                        content = f.read()
                except OSError as e:
                    findings.append({"file": rel, "error": f"read failed: {e}"})
                    continue
                blocks = list(script_re.finditer(content))
                for idx, m in enumerate(blocks):
                    # Each run is given only what is left of the budget, so a
                    # slow node cannot carry the sweep past it.
                    remaining = deadline - time.time()
                    if total_blocks >= _NODE_CHECK_MAX_BLOCKS or remaining < 1:
                        check_capped = True
                        break
                    attrs = m.group("attrs") or ""
                    if src_re.search(attrs):
                        continue  # external script ref — nothing to lint inline
                    # Only JavaScript is JavaScript. A JSON, importmap or
                    # template block used to be node-checked and "failed".
                    stype = _script_type(attrs)
                    if stype not in ("", "text/javascript", "application/javascript", "module"):
                        continue
                    body = (m.group("body") or "").strip()
                    if not body:
                        continue
                    total_blocks += 1
                    run_timeout = max(1.0, min(10.0, remaining))
                    # Compute line number of <script> open
                    line_no = content.count("\n", 0, m.start()) + 1
                    # node rejects --check and -e together ("either --check or
                    # --eval can be used, not both"), so write the block to a
                    # temp .js file and --check that.
                    # A module block uses import/export, which node only accepts
                    # in an .mjs file.
                    # In the plugin's own cache folder, never the default temp
                    # folder: that is /tmp in a host with no TMPDIR.
                    with tempfile.NamedTemporaryFile(
                        "w", suffix=".mjs" if stype == "module" else ".js",
                        delete=False, encoding="utf-8", dir=_node_check_dir()
                    ) as _tf:
                        _tf.write(body)
                        _tmp = _tf.name
                    try:
                        proc = subprocess.run(
                            [node_bin, "--check", _tmp],
                            capture_output=True, text=True, timeout=run_timeout,
                            # node's error quotes the page's own (UTF-8) source;
                            # the plugin host would decode it as ASCII (2.27.1).
                            encoding="utf-8", errors="replace",
                        )
                    except subprocess.TimeoutExpired:
                        # Record it and carry on; an uncaught timeout used to
                        # discard every finding already collected.
                        findings.append({"file": rel, "block_num": idx + 1,
                                         "html_line": line_no,
                                         "error": f"node --check timed out after "
                                                  f"{run_timeout:.0f} s"})
                        continue
                    finally:
                        try:
                            os.unlink(_tmp)
                        except OSError:
                            pass
                    if proc.returncode != 0:
                        # Trim noisy node output to first 3 lines
                        err = "\n".join((proc.stderr or "").splitlines()[:3])
                        findings.append({
                            "file":      rel,
                            "block_num": idx + 1,
                            "html_line": line_no,
                            "body_len":  len(body),
                            "error":     err,
                        })

            result = {
                "success":          True,
                "installed_bundle": installed,
                "node_version":     node_version,
                "html_file_count":  len(html_files),
                "scripts_checked":  total_blocks,
                "issues_count":     len(findings),
                "findings":         findings,
                "capped":           check_capped,
            }
            if check_capped:
                # A partial sweep that reports "0 issues" would be read as a pass.
                result["note"] = (
                    f"Stopped after {total_blocks} blocks / "
                    f"{_NODE_CHECK_BUDGET_SECONDS}s — NOT every inline script was "
                    f"checked, so a clean result here does not mean the bundle is clean."
                )
            return result
        except Exception as exc:
            return self.handle_exception(exc, "plugin_node_check_html")

    # ════════════════════════════════════════════════════════════════════════
    # plugin_lint — CLAUDE.md rules sweep
    # ════════════════════════════════════════════════════════════════════════

    def plugin_lint(self, plugin_name: str) -> Dict[str, Any]:
        """
        Lint plugin.py against established CliveS-plugin conventions:
          - Filename/Author/Version header present
          - log() helper or millisecond-prefix logger present
          - No bare print()
          - open() of .py files uses encoding="utf-8"
          - No hardcoded "Indigo 2025.x" version paths
          - subscribeToChanges has the loop-guard if used
        Returns findings as (file, line, severity, rule, message).
        """
        self.log_incoming_request("plugin_lint", {"plugin_name": plugin_name})
        try:
            installed = _resolve_installed_bundle(plugin_name)
            if not installed:
                return {"success": False,
                        "error": f"No installed bundle matches '{plugin_name}'"}
            sp = os.path.join(installed, "Contents", "Server Plugin")
            pyfile = os.path.join(sp, "plugin.py")
            if not os.path.isfile(pyfile):
                return {"success": False, "error": f"No plugin.py at {pyfile}"}

            with open(pyfile, encoding="utf-8") as f:
                lines = f.readlines()
            content = "".join(lines)

            findings: List[Dict[str, Any]] = []

            def _add(line: int, severity: str, rule: str, msg: str):
                findings.append({"file": "plugin.py", "line": line,
                                 "severity": severity, "rule": rule, "message": msg})

            # Header: first 15 lines should contain Filename/Description/Author/Version
            head = "\n".join(lines[:15])
            for tag in ("Filename:", "Description:", "Author:", "Version:"):
                if tag not in head:
                    _add(1, "warning", "header_missing",
                         f"Header missing '{tag}' tag in first 15 lines")

            # subscribeToChanges loop guard
            # The original rule was too literal — it required the variable name
            # `new_dev` exactly. In practice plugins use newDev, n, dev, etc.
            # Refined logic:
            #   1. Extract the body of every def deviceUpdated(self, X, Y):
            #   2. If the body contains write-back calls (replaceOnServer,
            #      updateStateOnServer, updateStateImageOnServer,
            #      replacePluginPropsOnServer, setErrorStateOnServer)
            #      AND no guard idiom is present, flag as ERROR.
            #   3. If write-backs present and ANY guard idiom is present,
            #      no finding.
            #   4. If no write-backs in deviceUpdated, no finding (read-only
            #      mirrors can't cause the loop).
            if "subscribeToChanges" in content and "def deviceUpdated" in content:
                # Find each deviceUpdated body (greedy until next def or class)
                # Match `def deviceUpdated(self, ..., ...) [-> ...]:` with or
                # without parameter type annotations and return type.
                method_re = re.compile(
                    r"def\s+deviceUpdated\s*\([^)]*\)\s*(?:->[^:]+)?:\s*\n"
                    r"(?P<body>.*?)(?=\n\s{0,4}(?:def |class )|\Z)",
                    re.DOTALL,
                )
                writeback_re = re.compile(
                    r"\.(replaceOnServer|updateStateOnServer|"
                    r"updateStateImageOnServer|replacePluginPropsOnServer|"
                    r"setErrorStateOnServer|updateStatesOnServer)\b"
                )
                # Guard idioms — match any of these inside deviceUpdated body:
                #   <var>.pluginId == self.pluginId   (any var name)
                #   <var>.pluginId != self.pluginId
                #   <var>.id == <something>           (per-device filter)
                #   <var>.id in self.<set/dict>       (subscribed-list filter)
                #   <var>.id not in self.<set/dict>
                guard_patterns = [
                    re.compile(r"\b\w+\.pluginId\s*[=!]=\s*self\.pluginId"),
                    re.compile(r"\b\w+\.id\s+(not\s+)?in\s+self\.\w+"),
                    re.compile(r"\bif\s+\w+\.id\s*[=!]=\s*\w+"),
                ]
                for m in method_re.finditer(content):
                    body = m.group("body")
                    has_writeback = bool(writeback_re.search(body))
                    has_guard = any(p.search(body) for p in guard_patterns)
                    line_no = content.count("\n", 0, m.start()) + 1
                    if has_writeback and not has_guard:
                        _add(line_no, "error", "missing_loop_guard",
                             "deviceUpdated writes back to device state "
                             "(replaceOnServer/updateStateOnServer/etc) but no "
                             "pluginId or id-set guard — risk of A→B→A loop")
                    elif has_writeback and has_guard:
                        pass  # all good
                    # else: no writeback, nothing to flag

            # Bare print() (allow #print or print as fragment in strings)
            for i, line in enumerate(lines, 1):
                stripped = line.split("#", 1)[0]
                if re.search(r"\bprint\s*\(", stripped):
                    _add(i, "warning", "bare_print",
                         "Bare print() — use self.logger.info() or log() helper instead")

            # open(...) of .py files with no encoding
            open_re = re.compile(r"open\s*\(([^)]+)\)")
            for i, line in enumerate(lines, 1):
                m = open_re.search(line)
                if not m:
                    continue
                inside = m.group(1)
                if ".py" in inside and "encoding" not in inside:
                    _add(i, "warning", "open_no_encoding",
                         "open() of .py file without encoding='utf-8' — "
                         "Indigo's locale defaults to ASCII and crashes on em-dashes")

            # Hardcoded Indigo version path
            hard_re = re.compile(r"Indigo\s+\d{4}\.\d")
            for i, line in enumerate(lines, 1):
                if hard_re.search(line) and not line.strip().startswith("#"):
                    _add(i, "error", "hardcoded_indigo_version",
                         "Hardcoded 'Indigo YYYY.x' path — use "
                         "indigo.server.getInstallFolderPath() instead")

            # No globals in plugin callbacks (very loose check)
            if re.search(r"^global\s+\w+", content, re.MULTILINE):
                _add(1, "warning", "global_used",
                     "'global' keyword used — globals do not work reliably in "
                     "Indigo plugin callbacks; use a self.* container dict instead")

            errors   = sum(1 for f in findings if f["severity"] == "error")
            warnings = sum(1 for f in findings if f["severity"] == "warning")

            return {
                "success":           True,
                "installed_bundle":  installed,
                "file":              "plugin.py",
                "line_count":        len(lines),
                "findings_count":    len(findings),
                "errors":            errors,
                "warnings":          warnings,
                "findings":          findings,
            }
        except Exception as exc:
            return self.handle_exception(exc, "plugin_lint")

    # ════════════════════════════════════════════════════════════════════════
    # device_history — focused SQL Logger query
    # ════════════════════════════════════════════════════════════════════════

    @staticmethod
    def _rowid_floor_for_ts(cur, table: str, cutoff: str) -> Optional[int]:
        """Smallest `id` whose `ts` >= cutoff, by binary search on the PK.

        The SQL Logger appends chronologically so ts is monotone in the
        INTEGER PRIMARY KEY; each probe is a PK point-lookup (instant,
        microscopic lock) instead of the ts full-scan this replaces. Rowid
        gaps are fine — the returned bound is valid for `id >= ?` range use
        even when it is not a real row id. An empty table gives 0. A probe
        that fails (a locked database, say) gives None: the row queries filter
        on id alone, so reading from 0 would return rows of any age labelled
        as the window asked for. The callers turn None into an error reply.
        """
        try:
            # Two scalar subqueries, never "SELECT MIN(id), MAX(id)": SQLite
            # answers a lone MIN or MAX from the PK index at once, but asked
            # for both in one select it reads the whole table — 7.6 s on a
            # 4.1M-row freezer table (measured 24-09-2026), on every call, on
            # the web server's thread.
            cur.execute(f"SELECT (SELECT MIN(id) FROM {table}), "
                        f"(SELECT MAX(id) FROM {table})")
            row = cur.fetchone()
            if not row or row[0] is None:
                return 0
            lo, hi = row[0], row[1]
            cur.execute(f"SELECT ts FROM {table} WHERE id = ?", (lo,))
            first = cur.fetchone()
            if first and first[0] is not None and str(first[0]) >= cutoff:
                return lo  # whole table is inside the window
            cur.execute(f"SELECT ts FROM {table} WHERE id = ?", (hi,))
            newest = cur.fetchone()
            if not newest or newest[0] is None or str(newest[0]) < cutoff:
                return hi + 1  # even the newest row predates the window: empty
            # Invariants: every real row ≤ lo is older than cutoff; hi is a
            # real row with ts >= cutoff. Narrow to the boundary.
            while lo + 1 < hi:
                mid = (lo + hi) // 2
                # Nearest real row at-or-below mid (rowid gaps possible).
                cur.execute(
                    f"SELECT id, ts FROM {table} WHERE id <= ? "
                    f"ORDER BY id DESC LIMIT 1", (mid,))
                row = cur.fetchone()
                if row[1] is not None and str(row[1]) >= cutoff:
                    hi = row[0]
                else:
                    lo = mid
            return hi
        except sqlite3.OperationalError:
            return None

    def _history_summary(self, cur, table: str, did: int, floor_id: int,
                         cols: List[str], hours: int, hours_capped: bool) -> Dict[str, Any]:
        """Counts instead of rows, read over a PK range only.

        Two scans of the same id range: the per-column aggregates, and row
        counts per UTC hour, which become local days here in Python — asking
        SQLite for local time converts every row, and cost more than the
        aggregates themselves. The range starts _SUMMARY_ROW_CAP ids below the
        newest (ids are near-contiguous, so this is "about" that many rows),
        and a query still running after _SUMMARY_TIME_BUDGET is stopped.
        """
        cur.execute(f"SELECT MAX(id) FROM {table}")
        newest_id = (cur.fetchone() or (None,))[0]
        if newest_id is None:
            newest_id = floor_id
        low_id = max(floor_id, newest_id - _SUMMARY_ROW_CAP + 1)
        truncated = low_id > floor_id
        states = [c for c in cols if c != "ts"]
        parts = ["COUNT(*)", "MIN(ts)", "MAX(ts)"]
        for c in states:
            q = _quote_ident(c)
            parts += [f"COUNT({q})", f"MIN({q})", f"MAX({q})"]

        deadline = time.monotonic() + _SUMMARY_TIME_BUDGET
        conn = cur.connection
        conn.set_progress_handler(lambda: 1 if time.monotonic() > deadline else 0,
                                 _SUMMARY_PROGRESS_STEPS)
        try:
            cur.execute(f"SELECT {', '.join(parts)} FROM {table} WHERE id >= ?", (low_id,))
            agg = cur.fetchone() or ()
            cur.execute(f"SELECT substr(replace(ts, 'T', ' '), 1, 13) AS hour, COUNT(*) "
                        f"FROM {table} WHERE id >= ? GROUP BY hour", (low_id,))
            per_hour = cur.fetchall()
        except sqlite3.OperationalError as exc:
            if "interrupt" not in str(exc).lower():
                raise
            return {"success": False,
                    "error": (f"The summary of {table} took longer than "
                              f"{_SUMMARY_TIME_BUDGET:.0f} s and was stopped, because the web "
                              f"server waits for it. Ask for fewer hours; a second try is "
                              f"often faster, once the rows are in the disk cache.")}
        finally:
            conn.set_progress_handler(None, 0)

        per_day: Dict[str, int] = {}
        for hour, n in per_hour:
            try:
                utc = datetime.strptime(str(hour), "%Y-%m-%d %H").replace(tzinfo=timezone.utc)
            except ValueError:
                continue
            day = utc.astimezone().date().isoformat()
            per_day[day] = per_day.get(day, 0) + n
        per_column = {}
        for i, c in enumerate(states):
            written, low, high = agg[3 + 3 * i: 6 + 3 * i]
            if written:
                per_column[c] = {"rows_with_value": written, "min": low, "max": high}

        def _local(ts):
            if not ts:
                return None
            cur.execute("SELECT datetime(?, 'localtime')", (ts,))
            return cur.fetchone()[0]

        return _device_summary_reply(
            table, did, hours, hours_capped, truncated, agg[0] if agg else 0,
            _local(agg[1] if agg else None), _local(agg[2] if agg else None),
            per_day, per_column, states)

    def _history_buckets_sqlite(self, cur, table: str, did: int, floor_id: int,
                                states: List[str], declared: Dict[str, Any], hours: int,
                                hours_capped: bool, minutes: int, start_utc: datetime,
                                now_utc: datetime) -> Dict[str, Any]:
        """Buckets from SQLite, read over primary-key ranges only: the rows in
        the window that carry a value in one of the columns, newest first and
        at most ROW_CAP + 1 of them, then each column's value at the start
        from a bounded look back. The same budget as a summary stops a slow
        read."""
        quoted = [_quote_ident(c) for c in states]
        any_value = " OR ".join(f"{q} IS NOT NULL" for q in quoted)
        deadline = time.monotonic() + _SUMMARY_TIME_BUDGET
        conn = cur.connection
        conn.set_progress_handler(lambda: 1 if time.monotonic() > deadline else 0,
                                 _SUMMARY_PROGRESS_STEPS)
        try:
            cur.execute(f"SELECT id, ts, {', '.join(quoted)} FROM {table} "
                        f"WHERE id >= ? AND ({any_value}) ORDER BY id DESC LIMIT ?",
                        (floor_id, _hb.ROW_CAP + 1))
            got = cur.fetchall()
            # Truncated: the value held just before the oldest row kept.
            below = got[_hb.ROW_CAP - 1][0] if len(got) > _hb.ROW_CAP else floor_id
            carried: Dict[str, Any] = {}
            for name, q in zip(states, quoted):
                cur.execute(f"SELECT {q} FROM {table} WHERE id < ? AND id >= ? "
                            f"AND {q} IS NOT NULL ORDER BY id DESC LIMIT 1",
                            (below, below - _hb.LOOKBACK_ROWS))
                row = cur.fetchone()
                if row is not None:
                    carried[name] = row[0]
        except sqlite3.OperationalError as exc:
            if "interrupt" not in str(exc).lower():
                raise
            return {"success": False,
                    "error": (f"The read of {table} in buckets took longer than "
                              f"{_SUMMARY_TIME_BUDGET:.0f} s and was stopped, because the web "
                              f"server waits for it. Ask for fewer hours; a second try is "
                              f"often faster.")}
        finally:
            conn.set_progress_handler(None, 0)
        return _bucket_reply(table, did, hours, hours_capped, minutes, states, declared,
                             got, carried, start_utc, now_utc)

    def device_history(self, device_id, hours: int = 24,
                       limit: int = 500,
                       columns: Optional[List[str]] = None,
                       summary: bool = False,
                       bucket_minutes: Any = None,
                       list_columns: bool = False) -> Dict[str, Any]:
        """Device history from the SQL Logger: PostgreSQL when that is what the
        logger uses, else SQLite (with the date the file was last written).
        bucket_minutes gives time buckets instead of rows; list_columns gives
        the table's columns and nothing else."""
        refusal = _history_mode_refusal(summary, bucket_minutes, list_columns)
        if refusal:
            return refusal
        minutes = None
        if bucket_minutes is not None:
            window_hours = _coerce_window(hours, limit)[0]
            minutes, why = _hb.bucket_minutes_refusal(bucket_minutes, window_hours)
            if why:
                return {"success": False, "error": why}
        mode = {"summary": summary, "bucket_minutes": minutes, "list_columns": list_columns}
        db_type = _sql_logger_type()
        if db_type and db_type.startswith("postgres"):
            return _note_window_floor(_hm.mask_device_history(
                self._device_history_pg(device_id, hours, limit, columns, **mode)), hours, limit)
        refusal = _history_source_refusal(db_type)
        if refusal:
            return refusal
        result = _hm.mask_device_history(
            self._device_history_impl(device_id, hours, limit, columns, **mode))
        return _note_window_floor(_note_db_freshness(result, _sql_logger_db()), hours, limit)

    def _device_history_impl(self, device_id, hours: int = 24,
                       limit: int = 500,
                       columns: Optional[List[str]] = None,
                       summary: bool = False,
                       bucket_minutes: Optional[int] = None,
                       list_columns: bool = False) -> Dict[str, Any]:
        """
        Read recent history rows for a single device from the SQL Logger
        sqlite database. Returns timestamp + non-null state columns.

        Timestamps (`ts`) are returned in LOCAL time (DST-aware), matching
        device.lastChanged / indigo.server.getTime() — the SQL Logger stores
        them in UTC, but this tool converts on output (see "ts_timezone":
        "local" in the result).

        Args:
            device_id: numeric device ID
            hours:     how far back to read (default 24)
            limit:     max rows to return (default 500, capped at 5000)
            columns:   optional list of column names — when omitted, returns
                       all non-null columns from the most recent rows.
            summary:   instead of rows, count them: rows per day, and per
                       column how many rows carry a value plus its min and
                       max. limit does not apply; _SUMMARY_ROW_CAP does.
        """
        self.log_incoming_request("device_history",
                                  {"device_id": device_id, "hours": hours, "limit": limit})
        try:
            try:
                did = int(device_id) if not isinstance(device_id, int) else device_id
            except (TypeError, ValueError):
                return {"success": False, "error": f"Bad device_id {device_id!r}"}

            hours, limit, hours_capped = _coerce_window(hours, limit)

            # Compute the window cutoff once (used by both column branches below).
            now_utc = _now_utc()
            start_utc = now_utc - timedelta(hours=hours)
            cutoff = start_utc.isoformat(sep=" ")

            db_path = _sql_logger_db()
            if not os.path.isfile(db_path):
                return {"success": False,
                        "error": f"SQL Logger sqlite DB not found at {db_path}"}

            table = f"device_history_{did}"
            conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=5)
            try:
                cur = conn.cursor()
                # Second read-only layer under the ro-URI: the connection
                # itself refuses any write statement.
                cur.execute("PRAGMA query_only = ON")

                # Confirm table exists
                cur.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name=?",
                    (table,),
                )
                if not cur.fetchone():
                    return {"success": False,
                            "error": f"No SQL Logger table '{table}' — device may "
                                     f"not be logged, or wrong device_id"}

                # Get all columns
                cur.execute(f"PRAGMA table_info({table})")
                typed = [(r[1], r[2]) for r in cur.fetchall()]
                all_cols = [name for name, _ in typed]
                if not all_cols:
                    return {"success": False, "error": f"Could not read columns of {table}"}
                if list_columns:
                    return _columns_listing(table, did, typed)

                # Pick columns to return. Unknown names are a hard error
                # naming the valid set — silently dropping them used to
                # return walls of bare `ts` rows when a caller passed the
                # state's camelCase name against the lowercase columns.
                columns = _normalise_columns(columns)
                cols, bad = _choose_columns(table, columns, all_cols)
                if bad:
                    return bad

                # The ts column has NO index, so any ts-filtered query
                # full-scans the table (the DB is WAL since 09-Sep-2026; before
                # that it held the read lock throughout and could stall the SQL
                # Logger's writes (live-confirmed
                # 15-Jul-2026). The logger appends chronologically, so ts is
                # monotone in the INTEGER PRIMARY KEY — binary-search the
                # boundary rowid for the cutoff (~30 instant point-probes),
                # then range on `id`, which uses the PK index.
                floor_id = self._rowid_floor_for_ts(cur, table, cutoff)
                if floor_id is None:
                    return _window_start_unknown(table)

                if summary:
                    return self._history_summary(
                        cur, table, did, floor_id,
                        cols if columns else [c for c in all_cols if c != "id"],
                        hours, hours_capped)

                if bucket_minutes is not None:
                    bad = _bucket_columns_refusal(table, columns, all_cols, hours,
                                                  bucket_minutes)
                    if bad:
                        return bad
                    return self._history_buckets_sqlite(
                        cur, table, did, floor_id, _bucket_states(cols), dict(typed),
                        hours, hours_capped, bucket_minutes, start_utc, now_utc)

                # SQL Logger stores ts in UTC. Convert it to LOCAL time on the
                # way out so returned timestamps match device.lastChanged /
                # indigo.server.getTime() (DST-aware via the OS timezone). The
                # WHERE/ORDER BY operate on the PK range, so the time-window
                # filter and ordering are unaffected. Names are quoted: they
                # come from PRAGMA table_info, and one that is an SQL keyword
                # would otherwise break the SELECT.
                def _select_list(names):
                    return ", ".join(
                        "datetime(ts, 'localtime') AS ts" if c == "ts" else _quote_ident(c)
                        for c in names)

                if not columns:
                    # Read the newest `limit` rows once and keep the columns
                    # that carry a value IN THOSE ROWS. Until 2.27.3 this ran
                    # one "IS NOT NULL" probe per column across the whole
                    # window, and a column null throughout scanned every row
                    # in range — up to 31 days of a busy table, on the plugin's
                    # single dispatch thread. It also kept columns that were
                    # null in every row actually returned.
                    wide = [c for c in all_cols if c != "id"]
                    cur.execute(
                        f"SELECT {_select_list(wide)} FROM {table} "
                        f"WHERE id >= ? ORDER BY id DESC LIMIT ?",
                        (floor_id, limit + 1),
                    )
                    wide_rows = [dict(zip(wide, r)) for r in cur.fetchall()]
                    shown = wide_rows[:limit]
                    cols = [c for c in wide
                            if c == "ts" or any(r.get(c) is not None for r in shown)]
                    if "ts" in cols:
                        cols = ["ts"] + [c for c in cols if c != "ts"]
                    rows = [{c: r.get(c) for c in cols} for r in wide_rows]
                else:
                    cur.execute(
                        f"SELECT {_select_list(cols)} FROM {table} "
                        f"WHERE id >= ? ORDER BY id DESC LIMIT ?",
                        (floor_id, limit + 1),
                    )
                    rows = [dict(zip(cols, r)) for r in cur.fetchall()]

                return _device_rows_reply(table, did, hours, hours_capped, limit, cols, rows)
            finally:
                conn.close()
        except Exception as exc:
            return self.handle_exception(exc, "device_history")

    # ════════════════════════════════════════════════════════════════════════
    # The same two tools against PostgreSQL (3.9.0)
    # ════════════════════════════════════════════════════════════════════════

    @staticmethod
    def _pg_down(exc: Exception) -> Dict[str, Any]:
        return {"success": False, "sql_logger_type": "postgresql", "error": str(exc)}

    @staticmethod
    def _pg_over_budget(what: str = "summary") -> Dict[str, Any]:
        return {"success": False,
                "error": (f"The {what} took longer than {_SUMMARY_TIME_BUDGET:.0f} s and was "
                          f"stopped, because the web server waits for it. Ask for fewer hours; "
                          f"a second try is often faster.")}

    def _device_history_pg(self, device_id, hours, limit, columns, summary,
                           bucket_minutes=None, list_columns=False) -> Dict[str, Any]:
        self.log_incoming_request("device_history",
                                  {"device_id": device_id, "hours": hours, "limit": limit})
        try:
            try:
                did = int(device_id)
            except (TypeError, ValueError):
                return {"success": False, "error": f"Bad device_id {device_id!r}"}
            hours, limit, hours_capped = _coerce_window(hours, limit)
            try:
                pg = _pg_connect()
            except _pgh.HistoryDbUnavailable as exc:
                return self._pg_down(exc)
            try:
                table = f"device_history_{did}"
                if not pg.has_table(table):
                    return {"success": False,
                            "error": f"No SQL Logger table '{table}' \u2014 device may "
                                     f"not be logged, or wrong device_id"}
                typed = pg.columns(table)
                all_cols = [name for name, _ in typed]
                if not all_cols:
                    return {"success": False, "error": f"Could not read columns of {table}"}
                if list_columns:
                    return _note_pg_source(_columns_listing(table, did, typed), pg)
                columns = _normalise_columns(columns)
                cols, bad = _choose_columns(table, columns, all_cols)
                if bad:
                    return bad
                if bucket_minutes is not None:
                    bad = _bucket_columns_refusal(table, columns, all_cols, hours,
                                                  bucket_minutes)
                    if bad:
                        return bad
                now_utc = _now_utc()
                floor_id = pg.floor_id(table, hours)

                if bucket_minutes is not None:
                    states = _bucket_states(cols)
                    try:
                        got, carried = pg.bucket_read(table, states, floor_id, _hb.ROW_CAP,
                                                      _hb.LOOKBACK_ROWS, _SUMMARY_TIME_BUDGET)
                    except _pgh.BudgetExceeded:
                        return self._pg_over_budget(f"read of {table} in buckets")
                    return _note_pg_source(_bucket_reply(
                        table, did, hours, hours_capped, bucket_minutes, states, dict(typed),
                        got, carried, now_utc - timedelta(hours=hours), now_utc), pg)

                if summary:
                    return _note_pg_source(self._pg_device_summary(
                        pg, table, did, typed, cols if columns else None, floor_id,
                        hours, hours_capped), pg)

                wide = [c for c in all_cols if c != "id"]
                names = cols if columns else wide
                got = pg.rows(table, names, floor_id, limit + 1)
                dicts = [{n: (_utc_dt_to_local(v) if n == "ts" else v)
                          for n, v in zip(names, r)} for r in got]
                if not columns:
                    cols = [c for c in wide
                            if c == "ts" or any(d.get(c) is not None for d in dicts[:limit])]
                    cols = ["ts"] + [c for c in cols if c != "ts"]
                    dicts = [{c: d.get(c) for c in cols} for d in dicts]
                return _note_pg_source(
                    _device_rows_reply(table, did, hours, hours_capped, limit, cols, dicts), pg)
            except _pgh.BudgetExceeded:
                return self._pg_over_budget()
            finally:
                pg.close()
        except Exception as exc:
            return self.handle_exception(exc, "device_history")

    def _pg_device_summary(self, pg, table, did, typed, cols, floor_id, hours, hours_capped):
        kinds = dict(typed)
        states = [c for c in (cols or [n for n, _ in typed if n != "id"]) if c != "ts"]
        data = pg.summary(table, [(c, kinds.get(c, "text")) for c in states], floor_id,
                          _SUMMARY_ROW_CAP, _SUMMARY_TIME_BUDGET)
        agg = data["agg"] or ()
        per_day: Dict[str, int] = {}
        for hour, n in data["per_hour"]:
            day = hour.replace(tzinfo=timezone.utc).astimezone().date().isoformat()
            per_day[day] = per_day.get(day, 0) + n
        per_column = {}
        for i, c in enumerate(states):
            written, low, high = agg[3 + 3 * i: 6 + 3 * i]
            if written:
                per_column[c] = {"rows_with_value": written, "min": low, "max": high}
        return _device_summary_reply(
            table, did, hours, hours_capped, data["truncated"], agg[0] if agg else 0,
            _utc_dt_to_local(agg[1]) if agg else None, _utc_dt_to_local(agg[2]) if agg else None,
            per_day, per_column, states)

    def _variable_history_pg(self, variable_id, hours, limit, summary, name) -> Dict[str, Any]:
        self.log_incoming_request("variable_history",
                                  {"variable_id": variable_id, "hours": hours, "limit": limit})
        try:
            try:
                vid = int(variable_id)
            except (TypeError, ValueError):
                return {"success": False, "error": f"Bad variable_id {variable_id!r}"}
            hours, limit, hours_capped = _coerce_window(hours, limit)
            now_utc = datetime.now(timezone.utc).replace(tzinfo=None)
            start_utc = now_utc - timedelta(hours=hours)
            try:
                pg = _pg_connect()
            except _pgh.HistoryDbUnavailable as exc:
                return self._pg_down(exc)
            try:
                table = f"variable_history_{vid}"
                if not pg.has_table(table):
                    return {"success": False,
                            "error": f"No SQL Logger table '{table}': the SQL Logger has "
                                     f"never logged this variable, or the id is wrong"}
                floor_id = pg.floor_id(table, hours)
                found = pg.variable_before(table, floor_id)
                before = (found[0].isoformat(sep=" "), found[1]) if found else None
                result: Dict[str, Any] = {
                    "success": True, "table": table, "variable_id": vid,
                    "hours": hours, "hours_capped": hours_capped, "ts_timezone": "local",
                    "value_before": ({"ts": _utc_text_to_local(before[0]), "value": before[1]}
                                     if before else None),
                }
                if name:
                    result["name"] = name
                if summary:
                    try:
                        got = pg.variable_rows(table, floor_id, _SUMMARY_ROW_CAP + 1,
                                               newest_first=True,
                                               budget_seconds=_SUMMARY_TIME_BUDGET)
                    except _pgh.BudgetExceeded:
                        return self._pg_over_budget()
                    rows = [(ts.isoformat(sep=" "), value) for ts, value in reversed(got)]
                    _summarise_variable(result, rows, before, start_utc, now_utc)
                else:
                    got = pg.variable_rows(table, floor_id, limit + 1, newest_first=True)
                    rows = [{"ts": _utc_dt_to_local(ts), "value": value} for ts, value in got]
                    _variable_rows_reply(result, rows, limit, hours, before)
                if hours_capped:
                    result["hours_note"] = (f"hours was capped to {_HISTORY_MAX_HOURS} "
                                            f"({_HISTORY_MAX_HOURS // 24} days).")
                return _note_pg_source(result, pg)
            finally:
                pg.close()
        except Exception as exc:
            return self.handle_exception(exc, "variable_history")

    # ════════════════════════════════════════════════════════════════════════
    # variable_history — the SQL Logger's record of one variable (3.5.0)
    # ════════════════════════════════════════════════════════════════════════

    def variable_history(self, variable_id, hours: int = 24, limit: int = 500,
                         summary: bool = False, name: Optional[str] = None) -> Dict[str, Any]:
        """Variable history from the SQL Logger: PostgreSQL when that is what the
        logger uses, else SQLite (with the date the file was last written)."""
        db_type = _sql_logger_type()
        if db_type and db_type.startswith("postgres"):
            return _note_window_floor(_hm.mask_variable_history(
                self._variable_history_pg(variable_id, hours, limit, summary, name), name),
                hours, limit)
        refusal = _history_source_refusal(db_type)
        if refusal:
            return refusal
        result = _hm.mask_variable_history(
            self._variable_history_impl(variable_id, hours, limit, summary, name), name)
        return _note_window_floor(_note_db_freshness(result, _sql_logger_db()), hours, limit)

    def _variable_history_impl(self, variable_id, hours: int = 24, limit: int = 500,
                         summary: bool = False, name: Optional[str] = None) -> Dict[str, Any]:
        """
        Read one variable's history from the SQL Logger sqlite database.

        The logger keeps each variable in its own table, variable_history_<id>,
        with an id that only grows, the time (UTC) and the value as text. A row
        is written only when the value changes, so the reply also gives
        `value_before`: the value in force when the window opened, which the
        rows alone cannot say. The table outlives the variable, so a deleted
        variable's history can still be read by its old id.

        Rows (newest first) carry `ts` in LOCAL time. With summary=True it
        reports instead how many changes there were, each distinct value with
        how often it was set and for how long it held within the window, and
        min, max and time-weighted mean when every value is a number.
        """
        self.log_incoming_request("variable_history",
                                  {"variable_id": variable_id, "hours": hours, "limit": limit})
        try:
            try:
                vid = int(variable_id)
            except (TypeError, ValueError):
                return {"success": False, "error": f"Bad variable_id {variable_id!r}"}
            hours, limit, hours_capped = _coerce_window(hours, limit)
            now_utc = datetime.now(timezone.utc).replace(tzinfo=None)
            start_utc = now_utc - timedelta(hours=hours)
            cutoff = start_utc.isoformat(sep=" ")

            db_path = _sql_logger_db()
            if not os.path.isfile(db_path):
                return {"success": False,
                        "error": f"SQL Logger sqlite DB not found at {db_path}"}
            table = f"variable_history_{vid}"
            conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=5)
            try:
                cur = conn.cursor()
                cur.execute("PRAGMA query_only = ON")
                cur.execute("SELECT name FROM sqlite_master WHERE type='table' AND name=?",
                            (table,))
                if not cur.fetchone():
                    return {"success": False,
                            "error": f"No SQL Logger table '{table}': the SQL Logger has "
                                     f"never logged this variable, or the id is wrong"}
                floor_id = self._rowid_floor_for_ts(cur, table, cutoff)
                if floor_id is None:
                    return _window_start_unknown(table)

                # The value in force when the window opened: the newest row
                # before it, found on the primary key.
                cur.execute(f"SELECT ts, value FROM {table} WHERE id < ? "
                            f"ORDER BY id DESC LIMIT 1", (floor_id,))
                before = cur.fetchone()

                result: Dict[str, Any] = {
                    "success": True, "table": table, "variable_id": vid,
                    "hours": hours, "hours_capped": hours_capped, "ts_timezone": "local",
                    "value_before": ({"ts": _utc_text_to_local(before[0]), "value": before[1]}
                                     if before else None),
                }
                if name:
                    result["name"] = name

                if summary:
                    deadline = time.monotonic() + _SUMMARY_TIME_BUDGET
                    conn.set_progress_handler(
                        lambda: 1 if time.monotonic() > deadline else 0,
                        _SUMMARY_PROGRESS_STEPS)
                    try:
                        cur.execute(f"SELECT ts, value FROM {table} WHERE id >= ? "
                                    f"ORDER BY id DESC LIMIT ?", (floor_id, _SUMMARY_ROW_CAP + 1))
                        rows = cur.fetchall()
                    except sqlite3.OperationalError as exc:
                        if "interrupt" not in str(exc).lower():
                            raise
                        return {"success": False,
                                "error": (f"The summary of {table} took longer than "
                                          f"{_SUMMARY_TIME_BUDGET:.0f} s and was stopped, because "
                                          f"the web server waits for it. Ask for fewer hours.")}
                    finally:
                        conn.set_progress_handler(None, 0)
                    rows.reverse()
                    _summarise_variable(result, rows, before, start_utc, now_utc)
                else:
                    cur.execute(
                        f"SELECT datetime(ts, 'localtime'), value FROM {table} "
                        f"WHERE id >= ? ORDER BY id DESC LIMIT ?", (floor_id, limit + 1))
                    rows = [{"ts": r[0], "value": r[1]} for r in cur.fetchall()]
                    _variable_rows_reply(result, rows, limit, hours, before)
                if hours_capped:
                    result["hours_note"] = (f"hours was capped to {_HISTORY_MAX_HOURS} "
                                            f"({_HISTORY_MAX_HOURS // 24} days).")
                return result
            finally:
                conn.close()
        except Exception as exc:
            return self.handle_exception(exc, "variable_history")
