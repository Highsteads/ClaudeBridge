#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    plugin_dev_tools_handler.py
# Description: Plugin-development helper tools — diff source vs installed,
#              refresh pip deps, show installed package versions, validate
#              plugin XML, lint JS in bundled HTML and lint plugin.py (their
#              rules are in bundle_checks.py), and focused SQL Logger device
#              history queries. These are NOT IOM wrappers — they operate on
#              the plugin bundle and Indigo SQL Logger sqlite database.
# Author:      CliveS & Claude Opus 4.7
# Date:        25-09-2026
# Version:     1.3 (3.9.0: read a PostgreSQL SQL Logger; 3.8.2: db_last_written)
#
# All filesystem paths are derived at call time:
#   - installed plugin:  indigo.server.getInstallFolderPath() / Plugins / <name>.indigoPlugin
#   - source repo:       the clone in ~/GitHub (or ~/Documents/GitHub) whose
#                        bundle carries the installed plugin's id
#   - SQL Logger DB:     indigo.server.getInstallFolderPath() / Logs / indigo_history.sqlite
#
# Returns are all dicts wrapped at the mcp_handler dispatch layer.

import hashlib
import logging
import os
import re
import shutil
import subprocess
import tempfile
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional, Tuple

try:
    import indigo
except ImportError:
    pass

from ..base_handler import BaseToolHandler, CallerError
from ...common.names import whole_id
from . import bundle_checks as _bc
from . import history_buckets as _hb
from . import history_masking as _hm
from . import history_postgres as _pgh
from . import history_window as _hw
from . import packages_check as _pkg
from .history_fit import fit as _fit
from .history_sqlite import SqliteHistory
from ..plugin_control.plugin_scanner import (bundle_paths, bundles_on_disk, find_plugin,
                                             folder_stem, read_bundle)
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

# device_history and variable_history: the longest window a single call reads.
# The SQL Logger's table has no index on ts, and a long read holds a lock that
# the logger's own writes wait for.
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
# Shares of that budget for the extra reads beside the rows or the counts: the
# search for the value before the window, and the second read that compares
# numbers held as text by size, a few columns at a time so that those done
# before the time ran out are kept.
_LOOK_BACK_SECONDS = 2.0
_FIGURES_SECONDS = 2.0
_FIGURES_COLUMNS = 4
# SQLite virtual-machine steps between checks of that budget.
_SUMMARY_PROGRESS_STEPS = 10_000


# ── Path helpers ────────────────────────────────────────────────────────────

def _indigo_base() -> str:
    return indigo.server.getInstallFolderPath()

def _plugins_dir() -> str:
    return os.path.join(_indigo_base(), "Plugins")

_VALUES_SHOWN = 20


def _local(moment: Any) -> Optional[str]:
    """A reader's naive UTC time as local text."""
    return _hb.local_text(moment) if isinstance(moment, datetime) else None


def _variable_numbers(points, held: Dict[Any, float]) -> Dict[str, Any]:
    """min, max and time-weighted mean, when every value that is not empty is a
    number. Blank values, and the words nan and inf, are left out and counted."""
    kinds = {value: _hb.value_kind(value) for _, value in points}
    if "text" in kinds.values() or "number" not in kinds.values():
        return {}
    figures = {value: _hb.as_number(value) for value, kind in kinds.items() if kind == "number"}
    seconds = sum(held.get(value, 0.0) for value in figures)
    weighted = sum(number * held.get(value, 0.0) for value, number in figures.items())
    out: Dict[str, Any] = {"min": min(figures.values()), "max": max(figures.values()),
                           "time_weighted_mean": _hb.round_mean(weighted / seconds
                                                                if seconds else None)}
    left_out = sum(1 for _, value in points if kinds[value] == "empty")
    if left_out:
        out["not_counted"] = left_out
        out["not_counted_seconds"] = int(sum(held.get(value, 0.0) for value, kind
                                             in kinds.items() if kind == "empty"))
        out["not_counted_note"] = ("Values that were blank or not a finite number, and the "
                                   "time they held, are left out of these figures.")
    return {"numeric": out}


def _variable_summary(rows, before, start_utc: datetime, now_utc: datetime) -> Dict[str, Any]:
    """Changes, and each distinct value with how often it was set and how long
    it held inside [start_utc, now_utc]. `rows` are (naive UTC, value) in the
    order they were written; `before` is the (time, value) in force when the
    window opened, or None."""
    held: Dict[Any, float] = {}
    count: Dict[Any, int] = {}
    rows = [(ts, value) for ts, value in rows if ts is not None]
    times, stepped = _hb.in_time_order([ts for ts, _ in rows], now_utc)
    points: List[Tuple[datetime, Any]] = []
    if before is not None:
        points.append((start_utc, before[1]))
    for ts, (_, value) in zip(times, rows):
        points.append((max(ts, start_utc), value))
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
        "first_change": _local(rows[0][0]) if rows else None,
        "last_change": _local(rows[-1][0]) if rows else None,
        "values": [{"value": v, "times_set": count.get(v, 0),
                    "seconds_held": int(held.get(v, 0.0)),
                    "share_of_window": round(held.get(v, 0.0) / window, 3)}
                   for v in ranked[:_VALUES_SHOWN]],
    }
    if len(ranked) > _VALUES_SHOWN:
        out["values_not_shown"] = len(ranked) - _VALUES_SHOWN
    if covered < window - 1:
        out["unknown_seconds"] = int(window - covered)
        if rows:
            out["unknown_note"] = ("The SQL Logger holds nothing for this variable before the "
                                   "first change shown, so its value at the start of the window "
                                   "is unknown.")
    if stepped:
        out["clock_note"] = _hb.STEPPED_NOTE
    out.update(_variable_numbers(points, held))
    return out


def _summarise_variable(result: Dict[str, Any], rows, before, start_utc: datetime,
                        now_utc: datetime) -> None:
    """Fill a variable summary into `result`. `rows` are (naive UTC, value)
    oldest first, with one more than _SUMMARY_ROW_CAP when there are too many. Past
    the cap the newest _SUMMARY_ROW_CAP changes are counted, and what the variable
    held between the window's start and the oldest of them is unknown, so it is
    not credited to any value."""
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


def _current_variable_value(variable_id: int) -> Optional[str]:
    """What the variable holds now, or None when it has gone or cannot be read."""
    try:
        value = indigo.variables[variable_id].value
    except Exception:
        return None
    return value if isinstance(value, str) else None


def _note_no_record(result: Dict[str, Any], variable_id: int,
                    first_time: Optional[datetime]) -> None:
    """For a variable with no change in the window and none before it: say what
    that does and does not tell, in place of 'unknown' alone."""
    if first_time is not None:
        result["note"] = (f"The SQL Logger's first record of this variable is from "
                          f"{_local(first_time)}, after this window, so what it held in the "
                          f"window is unknown.")
        return
    result["note"] = ("The SQL Logger has no change on record for this variable, in this window "
                      "or at any other time (it deletes old rows).")
    value = _current_variable_value(variable_id)
    if value is not None:
        result["current_value"] = value
        result["note"] += (" It has probably held its current_value for the whole window, but "
                           "that is not measured.")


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


def _hours_fields(hours: float, hours_capped: bool,
                  window: Optional["_hw.Window"]) -> Dict[str, Any]:
    """The window as every reply states it."""
    out: Dict[str, Any] = {"hours": hours, "hours_capped": hours_capped}
    if window is not None:
        out.update(_hw.describe(window))
    if hours_capped:
        out["hours_note"] = _hw.cap_note(_HISTORY_MAX_HOURS, window.start)
    return out


def _older_rows_note(rows: List[Dict[str, Any]], limit: int, others: str) -> str:
    """What a reply cut at `limit` rows says: how to reach the older ones.
    `rows` holds one row more than were sent."""
    more = f"raise limit (at most {_hw.MAX_LIMIT}), or " if limit < _hw.MAX_LIMIT else ""
    oldest = rows[limit - 1].get("ts")
    return (f"These are the NEWEST {limit} rows of the window, back to {oldest}. "
            + _hw.older_rows_advice(rows[0].get("ts"), oldest, rows[limit].get("ts"),
                                    f"{more}{others}"))


def _own_state_names(did: int) -> Dict[str, str]:
    """{column: the state's own name} for a device Indigo still has."""
    try:
        return _hm.state_names(indigo.devices[did])
    except Exception:
        return {}


def _normalise_columns(columns: Any, all_cols: List[str]) -> Optional[List[str]]:
    """The columns asked for, each as the table names it: a state's own name
    ("onOffState", "doorState.open") is taken for its column."""
    if isinstance(columns, str):
        columns = [columns]   # one name, not a list of letters
    if not isinstance(columns, (list, tuple)):
        return columns

    def stored(name):
        as_stored = str(name).lower().replace(".", "_")
        return as_stored if name not in all_cols and as_stored in all_cols else name
    return [stored(name) for name in columns]


def _column_names(names: List[str]) -> str:
    """The state columns to choose from, as an error lists them."""
    live, old = _hb.split_old_copies(c for c in names if c not in ("id", "ts"))
    copies = "1 old copy" if len(old) == 1 else f"{len(old)} old copies"
    return ", ".join(live) + (f" (and {copies}, which list_columns names)" if old else "")


def _choose_columns(table: str, columns: Optional[List[str]],
                    all_cols: List[str]) -> Tuple[Optional[List[str]], Optional[Dict[str, Any]]]:
    """(columns to return, None), or (None, an error reply). Unknown names are a
    hard error naming the valid set: silently dropping them used to return walls
    of bare `ts` rows when a caller passed a state's camelCase name against the
    lowercase columns. ts comes first, and each name once."""
    if not columns:
        return None, None
    unknown = [c for c in columns if c not in all_cols]
    if unknown:
        return None, {"success": False,
                      "error": f"Column(s) not in {table}: {', '.join(unknown)}. Valid columns "
                               f"(note: stored lowercase): ts, {_column_names(all_cols)}"}
    return ["ts"] + [c for c in dict.fromkeys(columns) if c != "ts"], None


def _now_utc() -> datetime:
    """Now, as naive UTC (one place, so a test can hold the clock still)."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _share(deadline: float, seconds: float) -> float:
    """The deadline for one part of a read: `seconds` from now, and never past
    the whole read's own."""
    return min(deadline, time.monotonic() + seconds)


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
    live, old = _hb.split_old_copies(name for name, _ in typed if name not in ("id", "ts"))
    kinds = {name: _hb.declared_kind(kind) for name, kind in typed}
    reply = {"success": True, "table": table, "device_id": did, "column_count": len(live),
             "columns": [{"name": name, "kind": kinds[name]} for name in live],
             "note": ("Each column is one device state, named in lower case (batterysoc, not "
                      "batterySoc). Pass names from here as columns.")}
    if old:
        reply["old_copies"] = old
        reply["old_copies_note"] = ("The SQL Logger keeps a column under a name like these when "
                                    "a state's type changes. They hold only values from before "
                                    "the change; name one to read it.")
    return _hm.note_columns_to_be_hidden(
        reply, [(name, kinds[name]) for name in [*live, *old]], _own_state_names(did))


def _bucket_columns_refusal(table: str, columns: Optional[List[str]], all_cols: List[str],
                            hours: float, minutes: int) -> Optional[Dict[str, Any]]:
    """Buckets need the columns named: a whole wide table would be a large
    read and a larger reply. Unknown names are refused by _choose_columns."""
    if not columns:
        return {"success": False,
                "error": (f"bucket_minutes needs columns: name up to {_hb.MAX_COLUMNS} of "
                          f"{table}'s columns (stored lower case): {_column_names(all_cols)}")}
    wanted = [c for c in columns if c not in ("id", "ts")]
    if not wanted:
        return {"success": False,
                "error": f"columns names no state column of {table}; choose from: "
                         f"{_column_names(all_cols)}"}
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


def _value_before(states: List[str], kinds: Dict[str, str],
                  carried: Dict[str, Tuple[Any, Any]]) -> Dict[str, Any]:
    """Each named column's last value from before the window and when it was
    written, or null."""
    return {c: ({"value": _hb.shown(carried[c][1], kinds.get(c, "")), "ts": _local(carried[c][0])}
                if c in carried else None) for c in states}


def _and(names: List[str]) -> str:
    return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}"


_NAMED_IN_NOTE = 6


def _some(names: List[str]) -> str:
    if len(names) > _NAMED_IN_NOTE:
        return f"{', '.join(names[:_NAMED_IN_NOTE])} and {len(names) - _NAMED_IN_NOTE} more"
    return _and(names)


def _none_before_note(value_before: Dict[str, Any], not_reached: List[str]) -> Optional[str]:
    """Why a value_before is null: not on record, or not found in time."""
    said = []
    missing = [c for c, v in value_before.items() if v is None and c not in not_reached]
    if missing:
        said.append(f"Nothing is on record before the window for {_some(missing)} (the SQL "
                    f"Logger deletes old rows).")
    if not_reached:
        said.append(f"The search for a value before the window ran out of time for "
                    f"{_some(list(not_reached))}, so it is not known here.")
    return " ".join(said) or None


def _held_note(quiet: List[str], value_before: Dict[str, Any]) -> str:
    """For columns with nothing written in the window: that is not 'no data'."""
    held = []
    for c in quiet:
        before = value_before.get(c)
        if before is not None:
            value = before["value"]
            text = str(value).lower() if isinstance(value, bool) else str(value)
            text = text if len(text) <= 60 else text[:60] + "..."
            held.append(f"{c} {text} (since {before['ts']})")
    if not held:
        return (f"Nothing was written to {_some(quiet)} in this window. The device's present "
                f"state is in get_device_by_id.")
    return (f"Nothing was written to {_some(quiet)} in this window, so the value before it has "
            f"probably held throughout: {_some(held)}.")


def _bucket_reply(table: str, did: int, hours: float, hours_capped: bool, minutes: int,
                  states: List[str], declared: Dict[str, Any], got: List[Tuple[Any, ...]],
                  carried: Dict[str, Any], start_utc: datetime,
                  now_utc: datetime, window: Optional["_hw.Window"] = None,
                  not_reached: Tuple[str, ...] = ()) -> Dict[str, Any]:
    """The bucketed reply from rows read newest first as (id, ts, *values), ts
    as naive UTC. `carried` is each column's last (time, value) before them."""
    truncated = len(got) > _hb.ROW_CAP
    kept = [record for record in reversed(got[:_hb.ROW_CAP]) if record[1] is not None]
    values, carried, _, hidden = _hm.mask_read(
        states, [dict(zip(states, record[2:])) for record in kept], carried,
        own_names=_own_state_names(did))
    # A hidden number is only text from here on: no figure is made from it.
    declared = {**declared, **{name: "text" for name in hidden}}
    rows = [(record[1], held) for record, held in zip(kept, values)]
    reply = _hb.build_reply(table, did, hours, hours_capped, minutes, states, declared,
                            rows, carried, start_utc, now_utc, truncated, not_reached)
    reply.update(_hours_fields(hours, hours_capped, window))
    return _hm.note_hidden(reply, hidden)


def _device_rows_reply(table: str, did: int, hours: float, hours_capped: bool, limit: int,
                       cols: List[str], rows: List[Dict[str, Any]],
                       window: Optional["_hw.Window"] = None,
                       declared: Optional[Dict[str, Any]] = None,
                       states: Optional[List[str]] = None,
                       carried: Optional[Dict[str, Any]] = None,
                       not_reached: Tuple[str, ...] = (),
                       last_row: Optional[Dict[str, Any]] = None,
                       searched_to: Optional[str] = None,
                       as_table: bool = True) -> Dict[str, Any]:
    """Rows, newest first. With columns named (`states` is not None) they are a
    table: a list per row, in the order of `columns`, beside each column's value
    from before the window. Without, one object per row holding what that row
    wrote, because most columns of a wide table are empty in any one row.
    `as_table` False is for the plugin's own use of named columns: objects, and
    value_before as each column's plain value.
    `searched_to` is given when time ran out: the time of the next row back,
    which was not looked at."""
    rows, carried, last_row, hidden = _hm.mask_read(
        dict.fromkeys([*cols, *(last_row or {})]), rows, carried, last_row,
        _own_state_names(did))
    # `hours` describes the window ASKED FOR; `limit` caps rows from the newest
    # end. On a chatty device those disagree wildly: hours=24, limit=500 can
    # return the last ten minutes. Report the span actually covered and flag it.
    # The callers read limit + 1 rows, so a window holding exactly `limit` rows
    # is not called truncated.
    over = len(rows) > limit
    truncated = over or searched_to is not None
    read = rows
    kinds = {c: _hb.declared_kind(kind) for c, kind in (declared or {}).items()}

    def written(row, names=cols):
        return {c: _hb.shown(row[c], kinds.get(c, "")) for c in names
                if row.get(c) is not None}

    rows = rows[:limit]
    ts_values = [r.get("ts") for r in rows if r.get("ts")]
    result = {
        "success":       True,
        "table":         table,
        "device_id":     did,
        **_hours_fields(hours, hours_capped, window),
        "row_count":     len(rows),
        "truncated":     truncated,
        "columns":       cols,
        "ts_timezone":   "local",
        "ts_newest":     ts_values[0]  if ts_values else None,
        "ts_oldest":     ts_values[-1] if ts_values else None,
    }
    shown = [written(r) for r in rows]
    if states is None:
        result["rows"] = shown
        if not rows and not truncated:
            result["note"] = "Nothing was written for this device in this window"
            if last_row:
                result["last_row_before"] = written(last_row, list(last_row))
                result["note"] += (f". Its last row before the window is from "
                                   f"{last_row.get('ts')} (last_row_before), so its states have "
                                   f"probably held since then. Name columns to get the value "
                                   f"each one held.")
            else:
                result["note"] += (", and nothing is on record before it (the SQL Logger deletes "
                                   "old rows). The device's present state is in "
                                   "get_device_by_id.")
    elif not as_table:
        # With the row id, since two rows can share a second.
        result["rows"] = [{"id": read_row.get("id"), **row} for read_row, row in zip(rows, shown)]
        result["value_before"] = {
            c: held["value"] for c, held in _value_before(states, kinds, carried or {}).items()
            if held}
    else:
        result["rows"] = [[row.get(c) for c in cols] for row in shown]
        if states:
            before = _value_before(states, kinds, carried or {})
            result["value_before"] = before
            why = _none_before_note(before, list(not_reached))
            if why:
                result["value_before_note"] = why
            quiet = [c for c in states if all(c not in row for row in shown)]
            if quiet and not truncated:
                result["note"] = _held_note(quiet, before)
    if over:
        result["note"] = _older_rows_note(
            read, limit, "use summary or bucket_minutes" if states is not None
            else "name columns, or use summary or bucket_minutes")
    elif truncated:
        result["ran_out_of_time"] = True
        result["searched_to"] = searched_to
        result["note"] = (f"Time ran out before the whole window was searched: rows up to and "
                          f"including {searched_to} were not looked at. For those ask again with "
                          f"before='{_hw.just_after(searched_to)}'.")
    _hb.note_not_numbers(result, *rows, last_row or {}, _hb.held_values(carried))
    return _hm.note_hidden(result, hidden)


def _summary_columns(kinds: Dict[str, str], counted: Dict[str, Tuple[Any, ...]],
                     figures: Dict[str, Tuple[Any, ...]]) -> Dict[str, Dict[str, Any]]:
    """Per column: how many rows carry a value, and its lowest and highest. A
    text column that holds only numbers is compared by value; any other text
    column is marked, because by alphabet 9.5 comes after 100."""
    out: Dict[str, Dict[str, Any]] = {}
    for name, (written, low, high) in counted.items():
        if not written:
            continue
        kind = kinds.get(name, "text")
        entry = {"rows_with_value": written, "min": low, "max": high}
        got = figures.get(name)
        if got:
            numbers, empty, least, most = got
            other = written - numbers - empty
            if numbers and (kind == "number" or not other):
                entry["min"], entry["max"] = least, most
                if other + empty:
                    entry["not_counted"] = other + empty
                out[name] = entry
                continue
        if isinstance(low, str) or isinstance(high, str):
            entry["order"] = "text"
        out[name] = entry
    return out


def _worth_reading_as_numbers(kind: str, low: Any, high: Any) -> bool:
    """Whether a column's lowest and highest leave room for it to be numbers
    held as text. Both ends of the alphabet must be, so few columns need the
    second read. A number column in SQLite can hold the odd piece of text too."""
    if kind == "number":
        return isinstance(low, str) or isinstance(high, str)
    return (kind in ("text", "unknown") and isinstance(low, str)
            and _hb.value_kind(low) != "text" and _hb.value_kind(high) != "text")


def _device_summary_reply(table: str, did: int, hours: float, hours_capped: bool,
                          truncated: bool, total: int, ts_oldest: Optional[str],
                          ts_newest: Optional[str], per_day: Dict[str, int],
                          per_column: Dict[str, Dict[str, Any]],
                          states: List[str], window: Optional["_hw.Window"] = None,
                          kinds: Optional[Dict[str, str]] = None,
                          carried: Optional[Dict[str, Any]] = None,
                          not_reached: Tuple[str, ...] = (),
                          not_compared: Tuple[str, ...] = ()) -> Dict[str, Any]:
    """Counts instead of rows. `carried` is given when columns were named.
    `not_compared` names columns whose text the time did not run to checking
    for numbers."""
    ends = [{c: entry[end] for c, entry in per_column.items()} for end in ("min", "max")]
    (low, high), carried, _, hidden = _hm.mask_read(
        dict.fromkeys([*per_column, *(carried or {})]), ends, carried,
        own_names=_own_state_names(did))
    per_column = {c: {**entry, "min": _hb.shown(low[c]), "max": _hb.shown(high[c])}
                  for c, entry in per_column.items()}
    busiest = sorted(per_column.items(), key=lambda kv: -kv[1]["rows_with_value"])
    # Old copies of a column are not states; they are listed only when named.
    never = [c for c in (states if carried is not None else _hb.split_old_copies(states)[0])
             if c not in per_column]
    result = {
        "success":       True,
        "summary":       True,
        "table":         table,
        "device_id":     did,
        **_hours_fields(hours, hours_capped, window),
        "row_count":     total,
        "truncated":     truncated,
        "ts_timezone":   "local",
        "ts_oldest":     ts_oldest,
        "ts_newest":     ts_newest,
        "rows_per_day":  dict(sorted(per_day.items())),
        "columns":       dict(busiest),
        "never_written": never,
        "note":          ("Each SQL Logger row is one state update, so rows_with_value "
                          "counts how often a state was written in the window. "
                          "Columns are ordered busiest first."),
    }
    if any("order" in entry for entry in per_column.values()):
        result["note"] += (" order text marks a column whose min and max are in alphabetical "
                           "order, not by size; blank values are left out of them.")
    if not_compared:
        result["note"] += (f" Time ran out before {_some(list(not_compared))} could be checked "
                           f"for numbers held as text: name fewer columns to have their min "
                           f"and max by size.")
    if any("not_counted" in entry for entry in per_column.values()):
        result["note"] += (" not_counted is how many of a number column's values were blank or "
                           "not a number.")
    if carried is not None:
        before = _value_before(states, kinds or {}, carried)
        result["value_before"] = before
        why = _none_before_note(before, list(not_reached))
        if why:
            result["value_before_note"] = why
        if never and not truncated:
            result["held_note"] = _held_note(never, before)
    elif not total:
        result["held_note"] = ("Nothing was written for this device in this window, so its "
                               "states have probably held. Name columns to get the value each "
                               "one held.")
    if truncated:
        result["truncated_note"] = (
            f"Summarised about the newest {_SUMMARY_ROW_CAP} rows only, covering "
            f"{result['ts_oldest']} to {result['ts_newest']}. For the rest ask again with "
            f"before='{_hw.just_after(ts_oldest)}', or for a shorter window.")
    _hb.note_not_numbers(result, low, high, _hb.held_values(carried))
    return _hm.note_hidden(result, hidden)


def _variable_rows_reply(result: Dict[str, Any], rows: List[Dict[str, Any]], limit: int,
                         hours: float, before: Any) -> Dict[str, Any]:
    # The callers read limit + 1 rows: truncated means an older one exists.
    truncated = len(rows) > limit
    read, rows = rows, rows[:limit]
    result.update({
        "row_count": len(rows), "truncated": truncated,
        "ts_newest": rows[0]["ts"] if rows else None,
        "ts_oldest": rows[-1]["ts"] if rows else None,
        "rows": rows,
    })
    if truncated:
        result["note"] = _older_rows_note(read, limit, "use summary")
    elif not rows and before:
        result["note"] = (f"No change in this window; the value has been {before[1]!r} since "
                          f"{result['value_before']['ts']}.")
    return result


def _window_start_unknown(table: str) -> Dict[str, Any]:
    return {"success": False,
            "error": (f"Could not find where the window starts in {table} (the database "
                      f"was busy). Nothing was read, because without that start the rows "
                      f"could be older than the window asked for. Try again in a moment.")}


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
    result["db_last_written"] = _local(written)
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


# The value may stand without quotes: <script type=module>.
_TYPE_RE = re.compile(r'(?<![\w-])type\s*=\s*(?:["\']([^"\']*)["\']|([^\s"\'>]+))', re.IGNORECASE)


def _script_type(attrs: str) -> str:
    """The lower-cased type= of a <script> tag, "" when absent."""
    m = _TYPE_RE.search(attrs or "")
    return (m.group(1) or m.group(2) or "").strip().lower() if m else ""


def _resolve_installed_bundle(plugin_name: str) -> str:
    """The installed bundle a caller means by a bundle id, a display name or a
    folder name, enabled or disabled (find_plugin has the rules). Raises
    CallerError when nothing fits, or when several do: taking the first hit let
    "Bridge" resolve to whichever of three *Bridge bundles came first, so
    plugin_refresh_deps could reset and restart the wrong plugin (3.0.2)."""
    entry, error = find_plugin(bundles_on_disk(_plugins_dir()), plugin_name)
    if entry is None:
        raise CallerError(error)
    return entry["path"]


def _resolve_source_bundle(installed: str) -> str:
    """The source bundle of an installed plugin: the one at the root of a clone
    under the GitHub folder that carries the same bundle id. The names of the
    clone and of the folder need not match. Two clones can hold the same id (a
    fork, an archive): the one named like the plugin's folder is used, and
    otherwise the call is refused rather than guessed. Raises CallerError."""
    root = _github_root()
    try:
        plugin_id = read_bundle(installed)["id"]
    except Exception as exc:                                       # noqa: BLE001
        raise CallerError(f"The Info.plist of {installed} could not be read, so its source "
                          f"cannot be looked for: {exc}") from exc
    if not plugin_id:
        raise CallerError(f"The Info.plist of {installed} gives no bundle id, so its source "
                          f"cannot be looked for.")
    found = []
    for repo in sorted(os.listdir(root)) if os.path.isdir(root) else []:
        for path in bundle_paths(os.path.join(root, repo)):
            try:
                if read_bundle(path)["id"] == plugin_id:
                    found.append({"id": path, "name": repo, "path": path})
            except Exception:                                      # noqa: BLE001
                continue                # an unreadable bundle is not this plugin's
    if not found:
        raise CallerError(f"No clone under {root} holds a bundle with the id {plugin_id}.")
    if len(found) > 1:
        want = re.sub(r"[^a-z0-9]", "", folder_stem(installed).lower())
        named = [f for f in found if re.sub(r"[^a-z0-9]", "", f["name"].lower()) == want]
        if len(named) != 1:
            raise CallerError(f"{len(found)} bundles under {root} carry the id {plugin_id}, and "
                              f"none can be told to be the source: "
                              f"{', '.join(f['path'] for f in found)}.")
        found = named
    return found[0]["path"]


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


class PluginDevToolsHandler(BaseToolHandler):
    """v2.6.0 plugin-development helpers."""

    def __init__(
        self,
        data_provider: "IndigoDataProvider",
        logger: Optional[logging.Logger] = None,
        restarter: Optional[Callable[[str], Dict[str, Any]]] = None,
    ):
        """`restarter` restarts a plugin by its id and says how that went:
        restart_plugin's own method, so there is one way to restart."""
        super().__init__(tool_name="plugin_dev_tools", logger=logger)
        self.data_provider = data_provider
        self.restarter = restarter

    # ════════════════════════════════════════════════════════════════════════
    # plugin_diff_source_vs_installed
    # ════════════════════════════════════════════════════════════════════════

    def plugin_diff_source_vs_installed(self, plugin_name: str) -> Dict[str, Any]:
        """
        Compare a plugin's source repo bundle against the installed bundle.
        Surfaces drift that breaks stuff silently (e.g. static-asset rewrites
        that didn't sync, version-bump mismatches). Contents/Packages is
        skipped, so this cannot see a gutted Packages dir: the packages check
        does that.
        """
        self.log_incoming_request("plugin_diff_source_vs_installed",
                                  {"plugin_name": plugin_name})
        try:
            installed = _resolve_installed_bundle(plugin_name)
            src_bundle = _resolve_source_bundle(installed)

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
        Delete the pip-install success marker so Indigo re-runs
        requirements.txt on next plugin start, and optionally restart the
        plugin and say how that went. Only an enabled plugin is restarted, and
        none while a library in it has to be deleted first. The Packages dir
        itself is left alone; when it has gone altogether, the next start puts
        it back by itself.
        """
        self.log_incoming_request("plugin_refresh_deps",
                                  {"plugin_name": plugin_name, "restart": restart})
        # The word "no", "off" or "0" is a non-empty string, so `if restart:`
        # restarted the plugin when asked not to (finding 64).
        from ...toolsets._schema import coerce_bool
        restart = coerce_bool(restart)
        try:
            installed = _resolve_installed_bundle(plugin_name)

            found = _pkg.inspect(installed)
            if not found["packages_dir_exists"] and not found["required"]:
                return {"success": False,
                        "error": ("This plugin has no Packages folder and asks for no libraries, "
                                  "so there is nothing to refresh.")}

            removed = []
            for marker in found["markers"]:
                try:
                    os.remove(marker)
                    removed.append(os.path.basename(marker))
                except OSError as e:
                    return {"success": False, "error": f"Could not remove {marker}: {e}"}
            did = (f"Removed {len(removed)} success marker(s)." if found["packages_dir_exists"]
                   else "There is no Packages folder, so there was no marker to remove.")

            result = {
                "success":          True,
                "installed_bundle": installed,
                "markers_removed":  removed,
                "restart_requested": bool(restart),
            }
            if not found["required"]:
                result["warning"] = ("This plugin has no requirements.txt that asks for anything, "
                                     "so Indigo has nothing to install when it next starts.")
            elif found["incomplete"] or found["wrong_version"]:
                # pip leaves a package folder that is already there as it is.
                spoilt = {i["name"]: "files are missing from it" for i in found["incomplete"]}
                for i in found["wrong_version"]:
                    spoilt.setdefault(i["name"], f"version {i['found']} is there and "
                                                 f"{i['wanted']} is asked for")
                result["warning"] = (
                    "; ".join(f"{name}: {why}" for name, why in spoilt.items())
                    + f". An install does not replace a package folder that is still there. "
                      f"Delete {found['packages_dir']} before the plugin next starts, and "
                      f"Indigo installs everything afresh.")
                if restart:
                    # A restart now would run an install that mends nothing.
                    result["restarted"] = False
                    result["message"] = (f"{did} Did not restart the plugin: that would not mend "
                                         f"{_pkg.name_list(list(spoilt))}. Delete "
                                         f"{found['packages_dir']}, then use restart_plugin.")
                    self.log_tool_outcome("plugin_refresh_deps", True, result["message"])
                    return result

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
                            "message": (f"{did} "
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
                                       "message": (f"{did} "
                                                   f"Did not restart: the plugin is not "
                                                   f"enabled. It re-installs its requirements "
                                                   f"when it is next enabled.")})
                        self.log_tool_outcome("plugin_refresh_deps", True, result["message"])
                        return result
                    if self.restarter is None:
                        raise RuntimeError("nothing here can restart a plugin; use restart_plugin")
                    went = self.restarter(bundle_id)
                except Exception as e:
                    return {**result, "restarted": False, "restart_error": str(e)}
                # restarted is null while it is still on its way.
                result.update(bundle_id=bundle_id,
                              restart={k: v for k, v in went.items()
                                       if k not in ("success", "message", "error", "plugin_id")},
                              restarted=False if not went.get("success") else
                              True if went.get("started") else None)
                if not went.get("success"):
                    result.update(success=False, error=f"{did} {went.get('error')}")
                    self.log_tool_outcome("plugin_refresh_deps", False, result["error"])
                    return result
                result["message"] = f"{did} {went.get('message')}"
            else:
                result["message"] = (f"{did} Indigo installs the requirements when the plugin "
                                     f"next starts.")
            self.log_tool_outcome("plugin_refresh_deps", True, result["message"])
            return result
        except Exception as exc:
            return self.handle_exception(exc, "plugin_refresh_deps")

    # ════════════════════════════════════════════════════════════════════════
    # plugin_show_packages_versions
    # ════════════════════════════════════════════════════════════════════════

    def plugin_show_packages_versions(self, plugin_name: str) -> Dict[str, Any]:
        """
        The {name: version} of every library in an installed plugin's Packages
        folder, compared with its requirements.txt and with the files each
        library's own install record lists (packages_check.py).
        """
        self.log_incoming_request("plugin_show_packages_versions",
                                  {"plugin_name": plugin_name})
        try:
            installed = _resolve_installed_bundle(plugin_name)
            found = _pkg.inspect(installed)
            reply: Dict[str, Any] = {
                "success":             True,
                "installed_bundle":    installed,
                "packages_dir_exists": found["packages_dir_exists"],
                "message":             _pkg.summary(found),
                "packages_count":      len(found["packages"]),
                "packages":            found["packages"],
                "install_markers":     [os.path.basename(m) for m in found["markers"]],
            }
            for key in ("missing", "incomplete", "wrong_version", "not_checked"):
                if found[key]:
                    reply[key] = found[key]
            return reply
        except Exception as exc:
            return self.handle_exception(exc, "plugin_show_packages_versions")

    # ════════════════════════════════════════════════════════════════════════
    # plugin_validate_xml
    # ════════════════════════════════════════════════════════════════════════

    def plugin_validate_xml(self, plugin_name: str) -> Dict[str, Any]:
        """
        Check Devices.xml, Actions.xml, Events.xml, MenuItems.xml and
        PluginConfig.xml for what the Indigo client refuses or drops without
        saying why: ids used twice, a state id Indigo cannot use, a field shown
        or hidden by a field that is not there, a space in a uiPath, and a named
        method the plugin's own files do not define. The rules are in
        bundle_checks.check_xml. Returns a list of findings.
        """
        self.log_incoming_request("plugin_validate_xml", {"plugin_name": plugin_name})
        try:
            installed = _resolve_installed_bundle(plugin_name)
            sp = os.path.join(installed, "Contents", "Server Plugin")

            findings, files_checked = _bc.check_xml(sp)
            errors   = sum(1 for f in findings if f["severity"] == "error")
            warnings = sum(1 for f in findings if f["severity"] == "warning")

            result = {
                "success":           True,
                "installed_bundle":  installed,
                "files_checked":     files_checked,
                "findings_count":    len(findings),
                "errors":            errors,
                "warnings":          warnings,
                "findings":          findings,
            }
            if not files_checked:
                # No findings in no files would be read as a pass.
                result["note"] = ("None of the five XML files is in this plugin, so nothing "
                                  "was checked.")
            return result
        except Exception as exc:
            return self.handle_exception(exc, "plugin_validate_xml")

    # ════════════════════════════════════════════════════════════════════════
    # plugin_node_check_html
    # ════════════════════════════════════════════════════════════════════════

    def plugin_node_check_html(self, plugin_name: str) -> Dict[str, Any]:
        """
        Find <script> blocks in any HTML file under the bundle's Resources/
        directory and run `node --check` on each. Each finding gives node's
        error, the line of the page it is on and that line's text.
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
                    # Whole, blank lines and all, so node's line numbers count
                    # from the line the script text starts on.
                    body = m.group("body") or ""
                    if not body.strip():
                        continue
                    total_blocks += 1
                    run_timeout = max(1.0, min(10.0, remaining))
                    # Compute line number of <script> open
                    line_no = content.count("\n", 0, m.start()) + 1
                    # node rejects --check and -e together ("either --check or
                    # --eval can be used, not both"), so write the block to a
                    # temp file and --check that.
                    # A module block uses import/export, which node only accepts
                    # in an .mjs file. The rest go in a .cjs file: node passes a
                    # .js file that holds an import whatever else is wrong in it.
                    # In the plugin's own cache folder, never the default temp
                    # folder: that is /tmp in a host with no TMPDIR.
                    with tempfile.NamedTemporaryFile(
                        "w", suffix=".mjs" if stype == "module" else ".cjs",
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
                        findings.append({
                            "file":      rel,
                            "block_num": idx + 1,
                            "html_line": line_no,
                            "body_len":  len(body),
                            **_bc.read_node_error(
                                proc.stderr, _tmp,
                                content.count("\n", 0, m.start("body")) + 1),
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
    # plugin_lint
    # ════════════════════════════════════════════════════════════════════════

    def plugin_lint(self, plugin_name: str) -> Dict[str, Any]:
        """
        Look in plugin.py for code that goes wrong inside Indigo: text files
        opened without an encoding, print(), time.sleep() or an except that hides
        StopThread in runConcurrentThread, a global in a method Indigo calls, a
        path that names one Indigo version, and a deviceUpdated that can call
        itself without end. Also says what the header comment leaves out. The
        rules are in bundle_checks.lint_plugin and work on the parsed code.
        Returns findings as (file, line, severity, rule, message).
        """
        self.log_incoming_request("plugin_lint", {"plugin_name": plugin_name})
        try:
            installed = _resolve_installed_bundle(plugin_name)
            sp = os.path.join(installed, "Contents", "Server Plugin")
            pyfile = os.path.join(sp, "plugin.py")
            if not os.path.isfile(pyfile):
                return {"success": False, "error": f"No plugin.py at {pyfile}"}

            findings, line_count = _bc.lint_plugin(sp)
            errors   = sum(1 for f in findings if f["severity"] == "error")
            warnings = sum(1 for f in findings if f["severity"] == "warning")

            return {
                "success":           True,
                "installed_bundle":  installed,
                "file":              "plugin.py",
                "line_count":        line_count,
                "findings_count":    len(findings),
                "errors":            errors,
                "warnings":          warnings,
                "findings":          findings,
            }
        except Exception as exc:
            return self.handle_exception(exc, "plugin_lint")

    # ════════════════════════════════════════════════════════════════════════
    # device_history and variable_history: the SQL Logger's record
    # ════════════════════════════════════════════════════════════════════════
    # One path for both databases: SqliteHistory and PostgresHistory answer the
    # same calls with the same kinds of value, and the reply functions above
    # build what is sent. Every read goes by id inside one time budget, because
    # the web server waits for it.

    def _open_history(self) -> Tuple[Any, Optional[Dict[str, Any]]]:
        """(reader, None), or (None, why the history cannot be read)."""
        db_type = _sql_logger_type()
        if db_type and db_type.startswith("postgres"):
            try:
                return _pg_connect(), None
            except _pgh.HistoryDbUnavailable as exc:
                return None, {"success": False, "sql_logger_type": "postgresql",
                              "error": str(exc)}
        refusal = _history_source_refusal(db_type)
        if refusal:
            return None, refusal
        db_path = _sql_logger_db()
        if not os.path.isfile(db_path):
            return None, {"success": False,
                          "error": f"SQL Logger sqlite DB not found at {db_path}"}
        return SqliteHistory(db_path, _SUMMARY_PROGRESS_STEPS), None

    @staticmethod
    def _over_budget() -> Dict[str, Any]:
        return {"success": False, "ran_out_of_time": True,
                "error": (f"The read took longer than {_SUMMARY_TIME_BUDGET:.0f} s and was "
                          f"stopped, because the web server waits for it. Ask for fewer hours, "
                          f"or a shorter window with after and before; a second try is often "
                          f"faster.")}

    @staticmethod
    def _finish(result: Dict[str, Any], reader: Any, notes: List[str]) -> Dict[str, Any]:
        """What every reply says about its window, its clock and its source."""
        if not result.get("success"):
            return result
        if notes:
            result["window_note"] = " ".join(notes)
        clock = reader.clock_note()
        if clock:
            result["clock_note"] = " ".join(filter(None, [clock, result.get("clock_note")]))
        if isinstance(reader, SqliteHistory):
            return _note_db_freshness(result, _sql_logger_db())
        return _note_pg_source(result, reader)

    def device_history(self, device_id, hours: float = 24, limit: int = 500,
                       columns: Optional[List[str]] = None, summary: bool = False,
                       bucket_minutes: Any = None, list_columns: bool = False,
                       after: Optional[str] = None,
                       before: Optional[str] = None) -> Dict[str, Any]:
        """A device's history from the SQL Logger, whichever database it uses.

        The window is the last `hours`, or is chosen with after and before (see
        history_window). Rows come newest first with local times; summary gives
        counts, bucket_minutes gives time buckets, and list_columns gives the
        table's columns and nothing else. Naming columns also gives the value
        each one held before the window. A reply too long to send is cut to its
        newest part and says so (see history_fit)."""
        return _fit(self._read_device(device_id, hours, limit, columns, summary,
                                      bucket_minutes, list_columns, after, before))

    def history_rows(self, device_id, hours: float, columns: List[str],
                     seconds: Optional[float] = None) -> Dict[str, Any]:
        """The rows of the named columns for the plugin's own use, not for a
        reply: one object per row, and never cut to a length. value_before
        gives what each column held just before the oldest of them, so that
        the first change is seen as one. `seconds` is a smaller time budget,
        for a caller that reads several devices. When time runs out
        ran_out_of_time is True: with what was found, truncated True and
        searched_to, or with success False when that is nothing."""
        return self._read_device(device_id, hours, _hw.MAX_LIMIT, columns, as_table=False,
                                 seconds=seconds)

    def _read_device(self, device_id, hours=24, limit=500, columns=None, summary=False,
                     bucket_minutes=None, list_columns=False, after=None, before=None,
                     as_table: bool = True, seconds: Optional[float] = None
                     ) -> Dict[str, Any]:
        self.log_incoming_request("device_history",
                                  {"device_id": device_id, "hours": hours, "limit": limit})
        try:
            refusal = _history_mode_refusal(summary, bucket_minutes, list_columns)
            if refusal:
                return refusal
            did = whole_id(device_id)
            if did is None:
                return {"success": False, "error": f"Bad device_id {device_id!r}"}
            window, why = _hw.read_window(hours, after, before, _now_utc(), _HISTORY_MAX_HOURS)
            if why:
                return {"success": False, "error": why}
            limit, limit_note = _hw.read_limit(limit)
            minutes = None
            if bucket_minutes is not None:
                minutes, why = _hb.bucket_minutes_refusal(bucket_minutes, window.hours)
                if why:
                    return {"success": False, "error": why}
            reader, refusal = self._open_history()
            if refusal:
                return refusal
            try:
                table = f"device_history_{did}"
                if not reader.has_table(table):
                    return {"success": False,
                            "error": f"No SQL Logger table '{table}' — device may "
                                     f"not be logged, or wrong device_id"}
                typed = reader.columns(table)
                all_cols = [name for name, _ in typed]
                if not all_cols:
                    return {"success": False, "error": f"Could not read columns of {table}"}
                if list_columns:
                    return self._finish(_columns_listing(table, did, typed), reader, [])
                columns = _normalise_columns(columns, all_cols)
                cols, bad = _choose_columns(table, columns, all_cols)
                if not bad and minutes is not None:
                    bad = _bucket_columns_refusal(table, columns, all_cols, window.hours, minutes)
                if bad:
                    return bad
                if not reader.open_window(table, window.start,
                                          None if window.to_now else window.end):
                    return _window_start_unknown(table)
                deadline = time.monotonic() + min(
                    _SUMMARY_TIME_BUDGET, _SUMMARY_TIME_BUDGET if seconds is None else seconds)
                if minutes is not None:
                    result = self._device_buckets(reader, table, did, _bucket_states(cols),
                                                  dict(typed), window, minutes, deadline)
                elif summary:
                    result = self._device_summary(reader, table, did, typed,
                                                  cols if columns else None, window, deadline)
                else:
                    result = self._device_rows(reader, table, did, typed,
                                               cols if columns else None, window, limit,
                                               deadline, as_table)
                notes = list(window.notes) + ([limit_note] if limit_note else [])
                return self._finish(result, reader, notes)
            except _hb.BudgetExceeded:
                return self._over_budget()
            finally:
                reader.close()
        except Exception as exc:
            return self.handle_exception(exc, "device_history")

    def _device_buckets(self, reader, table, did, states, declared, window, minutes, deadline):
        got, cut_at = reader.rows_with(table, ["id", "ts"] + states, states, _hb.ROW_CAP + 1,
                                       deadline)
        if cut_at is not None:
            raise _hb.BudgetExceeded()   # figures from half a window would mislead
        # Past the cap, what was in force before the oldest row kept.
        below = got[_hb.ROW_CAP - 1][0] if len(got) > _hb.ROW_CAP else None
        carried, not_reached = reader.look_back(table, states, deadline, below)
        return _bucket_reply(table, did, window.hours, window.capped, minutes, states, declared,
                             got, carried, window.start, window.end, window, tuple(not_reached))

    def _device_summary(self, reader, table, did, typed, cols, window, deadline):
        kinds = {name: _hb.declared_kind(kind) for name, kind in typed}
        states = [c for c in (cols or [n for n, _ in typed]) if c not in ("id", "ts")]
        data = reader.summary(table, [(c, kinds[c]) for c in states], _SUMMARY_ROW_CAP, deadline)
        maybe = [c for c, (_, low, high) in data["columns"].items()
                 if _worth_reading_as_numbers(kinds[c], low, high)]
        carried, not_reached = (
            reader.look_back(table, states, _share(deadline, _LOOK_BACK_SECONDS)) if cols
            else (None, []))
        figures: Dict[str, Tuple[Any, ...]] = {}
        share = _share(deadline, _FIGURES_SECONDS)
        try:
            for i in range(0, len(maybe), _FIGURES_COLUMNS):
                figures.update(reader.figures(table, maybe[i:i + _FIGURES_COLUMNS],
                                              data["low_id"], share))
        except _hb.BudgetExceeded:
            pass                     # the rest keep their order-by-text mark
        per_day: Dict[str, int] = {}
        for hour, count in data["per_hour"]:
            if hour is not None:
                day = _local(hour)[:10]
                per_day[day] = per_day.get(day, 0) + count
        return _device_summary_reply(
            table, did, window.hours, window.capped, data["truncated"], data["total"],
            _local(data["oldest"]), _local(data["newest"]), per_day,
            _summary_columns(kinds, data["columns"], figures), states, window, kinds,
            carried, tuple(not_reached), tuple(c for c in maybe if c not in figures))

    def _device_rows(self, reader, table, did, typed, cols, window, limit, deadline, as_table):
        named = cols is not None
        names = ["id"] + cols if named else ["ts"] + [n for n, _ in typed
                                                      if n not in ("id", "ts")]
        states = [c for c in names if c not in ("id", "ts")]

        def as_dict(row):
            return {n: (_local(v) if n == "ts" else v) for n, v in zip(names, row)}

        searched_to = None
        if named and states:
            got, cut_at = reader.rows_with(table, names, states, limit + 1, deadline)
            if cut_at is not None:
                if cut_at >= reader.high_id:
                    raise _hb.BudgetExceeded()       # not even the newest rows were read
                following = reader.last_row(table, ["ts"], cut_at)
                searched_to = _local(following[0]) if following else None
        else:
            got = reader.rows(table, names, limit + 1, deadline)
        rows = [as_dict(row) for row in got]
        carried, not_reached, last_row = {}, [], None
        if named and (as_table or searched_to is None):
            # A reply gives what held before the window. The plugin's own use
            # reads the rows as changes, so it needs what held before the
            # oldest row it gets, and nothing at all when what lies just
            # before that row was not looked at. It reads several devices for
            # one answer, so there the search has a quarter of the time left.
            below, seconds = None, _LOOK_BACK_SECONDS
            if not as_table:
                below = rows[limit - 1]["id"] if len(rows) > limit else None
                seconds = (deadline - time.monotonic()) / 4
            carried, not_reached = reader.look_back(table, states, _share(deadline, seconds),
                                                    below)
        elif not named:
            # Only the columns that carry a value in the rows sent: a wide table
            # is mostly empty, and one probe per column would read every row.
            shown = rows[:limit]
            cols = [c for c in names if c == "ts" or any(r.get(c) is not None for r in shown)]
            if not rows:
                found = reader.last_row(table, names)
                last_row = as_dict(found) if found else None
        return _device_rows_reply(table, did, window.hours, window.capped, limit, cols, rows,
                                  window, dict(typed), states if named else None,
                                  carried, tuple(not_reached), last_row, searched_to, as_table)

    def variable_history(self, variable_id, hours: float = 24, limit: int = 500,
                         summary: bool = False, name: Optional[str] = None,
                         after: Optional[str] = None,
                         before: Optional[str] = None) -> Dict[str, Any]:
        """One variable's history from the SQL Logger, whichever database it uses.

        The logger keeps each variable in its own table, variable_history_<id>,
        and writes a row only when the value changes, so the reply also gives
        `value_before`: the value in force when the window opened. The table
        outlives the variable, so a deleted one can still be read by its old id.
        The window is chosen as for device_history. With summary=True: how many
        changes, each distinct value with how often it was set and how long it
        held, and min, max and time-weighted mean when the values are numbers."""
        # Masked before it is cut to a length: a long value cut short in the
        # rows would no longer match the same value in a note.
        return _fit(_hm.mask_variable_history(
            self._read_variable(variable_id, hours, limit, summary, name, after, before), name))

    def variable_rows(self, variable_id, hours: float, seconds: Optional[float] = None
                      ) -> Dict[str, Any]:
        """A variable's rows for the plugin's own use, as history_rows gives a
        device's: never cut to a length, and within `seconds`."""
        return self._read_variable(variable_id, hours, _hw.MAX_LIMIT, False, None, None, None,
                                   seconds)

    def _read_variable(self, variable_id, hours, limit, summary, name, after, before,
                       seconds: Optional[float] = None) -> Dict[str, Any]:
        self.log_incoming_request("variable_history",
                                  {"variable_id": variable_id, "hours": hours, "limit": limit})
        try:
            vid = whole_id(variable_id)
            if vid is None:
                return {"success": False, "error": f"Bad variable_id {variable_id!r}"}
            window, why = _hw.read_window(hours, after, before, _now_utc(), _HISTORY_MAX_HOURS)
            if why:
                return {"success": False, "error": why}
            limit, limit_note = _hw.read_limit(limit)
            reader, refusal = self._open_history()
            if refusal:
                return refusal
            try:
                table = f"variable_history_{vid}"
                if not reader.has_table(table):
                    return {"success": False,
                            "error": f"No SQL Logger table '{table}': the SQL Logger has "
                                     f"never logged this variable, or the id is wrong"}
                if not reader.open_window(table, window.start,
                                          None if window.to_now else window.end):
                    return _window_start_unknown(table)
                deadline = time.monotonic() + min(
                    _SUMMARY_TIME_BUDGET, _SUMMARY_TIME_BUDGET if seconds is None else seconds)
                held = reader.last_row(table, ["ts", "value"])
                result: Dict[str, Any] = {
                    "success": True, "table": table, "variable_id": vid,
                    **_hours_fields(window.hours, window.capped, window),
                    "ts_timezone": "local",
                    "value_before": ({"ts": _local(held[0]), "value": held[1]}
                                     if held else None),
                }
                if name:
                    result["name"] = name
                got = reader.rows(table, ["ts", "value"],
                                  (_SUMMARY_ROW_CAP if summary else limit) + 1, deadline)
                if summary:
                    _summarise_variable(result, got[::-1], held, window.start, window.end)
                else:
                    _variable_rows_reply(result, [{"ts": _local(ts), "value": value}
                                                  for ts, value in got],
                                         limit, window.hours, held)
                if not got and held is None:
                    _note_no_record(result, vid, reader.first_time(table))
                notes = list(window.notes)
                if limit_note and not summary:
                    notes.append(limit_note)
                return self._finish(result, reader, notes)
            except _hb.BudgetExceeded:
                return self._over_budget()
            finally:
                reader.close()
        except Exception as exc:
            return self.handle_exception(exc, "variable_history")
