#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    history_buckets.py
# Description: device_history in time buckets: for each bucket of the local
#              clock (an hour, a day...), each chosen column's time-weighted
#              mean, min, max, last value and number of writes. Pure functions
#              over rows already read, so the SQLite and PostgreSQL paths give
#              the same reply from the same rows.
# Author:      CliveS & Claude Opus 5.5
# Date:        10-12-2026
# Version:     1.0
#
# Why time-weighted. The SQL Logger writes a row when a device's states change,
# and a column is null in a row where that state did not change. So a value is
# held until the next row that carries one. The mean of the written values
# alone would give a reading that changes often more weight than one that held
# steady for hours; the mean here weights each value by how long it was held.
#
# What is not known is not guessed. A column's value at the start of the
# window comes from the newest row before it that carries one, looked for in a
# bounded number of rows; if none is found, the time before the column's first
# write in the window is unknown, and each bucket says how much of it is known
# (`known_share` when less than all of it).

import math
import re
from datetime import date, datetime, time, timedelta, timezone
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

# Bucket lengths, in minutes. Each divides a day, so a bucket always starts at
# the same local times every day ("each night" lines up with the clock).
BUCKET_MINUTES = (5, 10, 15, 20, 30, 60, 120, 180, 240, 360, 480, 720, 1440)
MAX_BUCKETS = 500        # buckets in one reply
MAX_COLUMNS = 6          # columns bucketed in one call
MAX_CELLS = 1500         # buckets x columns in one reply (about 100 KB)
ROW_CAP = 250_000        # rows read for one call, newest first
LOOKBACK_ROWS = 50_000   # rows searched before the window for a starting value


def bucket_minutes_refusal(bucket_minutes: Any, hours: int) -> Tuple[Optional[int], Optional[str]]:
    """(minutes, None) or (None, why). hours is the window already coerced."""
    if isinstance(bucket_minutes, bool):
        return None, _choices(bucket_minutes)
    try:
        number = float(bucket_minutes)
    except (TypeError, ValueError):
        return None, _choices(bucket_minutes)
    if not math.isfinite(number) or number != int(number) or int(number) not in BUCKET_MINUTES:
        return None, _choices(bucket_minutes)
    minutes = int(number)
    count = bucket_count_at_most(hours, minutes)
    if count > MAX_BUCKETS:
        return None, (f"{hours} hours in {minutes}-minute buckets is up to {count} buckets, "
                      f"more than the {MAX_BUCKETS} one reply carries. Use a longer bucket "
                      f"or fewer hours.")
    return minutes, None


def bucket_count_at_most(hours: int, minutes: int) -> int:
    """The most buckets a window can cut into: one more than whole buckets,
    because a window that starts between two clock edges is cut at both ends,
    and one more again for a bucket longer than an hour, which the spring
    clock change can shorten by an hour."""
    return math.ceil(hours * 60 / minutes) + (2 if minutes > 60 else 1)


def cells_refusal(hours: int, minutes: int, columns: int) -> Optional[str]:
    """Buckets times columns is what makes a reply large."""
    cells = bucket_count_at_most(hours, minutes) * columns
    if cells > MAX_CELLS:
        return (f"{columns} columns in up to {bucket_count_at_most(hours, minutes)} buckets is "
                f"{cells} figures, more than the {MAX_CELLS} one reply carries. Use fewer "
                f"columns, a longer bucket or fewer hours.")
    return None


def _choices(given: Any) -> str:
    return (f"bucket_minutes must be one of {', '.join(str(m) for m in BUCKET_MINUTES)} "
            f"(each divides a day), got {given!r}")


def is_on_off_type(declared: Any) -> bool:
    """A column the database declares as a boolean (SQLite 'BOOL'/'BOOLEAN',
    PostgreSQL 'boolean')."""
    return "bool" in str(declared or "").lower()


def as_number(value: Any) -> Optional[float]:
    """A finite number from a stored value, or None. True/False and the words
    true/false count as 1 and 0, so an on/off column has a mean (the share of
    the time it was on)."""
    if isinstance(value, bool):
        return 1.0 if value else 0.0
    if isinstance(value, (int, float)):
        number = float(value)
        return number if math.isfinite(number) else None
    if isinstance(value, str):
        text = value.strip().lower()
        if text in ("true", "false"):
            return 1.0 if text == "true" else 0.0
        if not text or "_" in text:
            return None
        try:
            number = float(text)
        except ValueError:
            return None
        return number if math.isfinite(number) else None
    return None


def _utc(naive_local: datetime) -> datetime:
    """A naive LOCAL wall-clock time as naive UTC (Python's rule for a naive
    time: a time the clocks skip in spring is read with the winter offset, so
    it lands after the skip; a time they repeat in autumn is its first
    occurrence)."""
    return datetime.fromtimestamp(naive_local.timestamp(), tz=timezone.utc).replace(tzinfo=None)


def _local_text(utc_naive: datetime) -> str:
    return utc_naive.replace(tzinfo=timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M:%S")


def bucket_edges(start_utc: datetime, now_utc: datetime, minutes: int) -> List[datetime]:
    """Edges (naive UTC) of the buckets between start_utc and now_utc. Inner
    edges fall at whole multiples of `minutes` after local midnight, so on the
    day the clocks change one bucket is an hour shorter or longer, and never
    shifted for the rest of the window. The first and last buckets are cut by
    the window itself."""
    edges = {start_utc, now_utc}
    first_day: date = start_utc.replace(tzinfo=timezone.utc).astimezone().date()
    last_day: date = now_utc.replace(tzinfo=timezone.utc).astimezone().date()
    day = first_day
    per_day = 1440 // minutes
    while day <= last_day:
        midnight = datetime.combine(day, time())
        for idx in range(per_day):
            edge = _utc(midnight + timedelta(minutes=idx * minutes))
            if start_utc < edge < now_utc:
                edges.add(edge)
        day += timedelta(days=1)
    return sorted(edges)


class _Acc:
    """What one column held during one bucket."""
    __slots__ = ("writes", "weighted", "known", "low", "high", "last", "seen")

    def __init__(self):
        self.writes = 0
        self.weighted = 0.0
        self.known = 0.0
        self.low: Optional[float] = None
        self.high: Optional[float] = None
        self.last: Any = None
        self.seen = False

    def note_value(self, value: Any, numeric: bool) -> None:
        self.seen = True
        self.last = value
        if numeric:
            n = as_number(value)
            if n is not None:
                self.low = n if self.low is None else min(self.low, n)
                self.high = n if self.high is None else max(self.high, n)

    def hold(self, value: Any, seconds: float, numeric: bool) -> None:
        if value is None or seconds <= 0:
            return
        self.note_value(value, numeric)
        if not numeric:
            self.known += seconds
            return
        n = as_number(value)
        if n is not None:            # time under an unreadable value is unknown
            self.known += seconds
            self.weighted += n * seconds


def _column_buckets(events: Sequence[Tuple[datetime, Any]], carried: Any,
                    known_from: datetime, edges: Sequence[datetime],
                    numeric: bool) -> List[_Acc]:
    """One _Acc per bucket for one column. `events` are (utc, value) oldest
    first, values not None. `carried` is the value held at known_from, or None
    when unknown; before known_from nothing is known."""
    out: List[_Acc] = []
    i = 0
    current = carried
    for k in range(len(edges) - 1):
        a, b = edges[k], edges[k + 1]
        acc = _Acc()
        since = a
        while i < len(events) and events[i][0] < b:
            ts, value = events[i]
            if ts >= a:
                acc.hold(current, (ts - max(since, known_from)).total_seconds(), numeric)
                since = ts
                acc.writes += 1
                acc.note_value(value, numeric)
            current = value
            i += 1
        acc.hold(current, (b - max(since, known_from)).total_seconds(), numeric)
        out.append(acc)
    return out


def _cell(acc: _Acc, length: float, kind: str) -> Optional[Dict[str, Any]]:
    if not acc.seen:
        return None
    cell: Dict[str, Any] = {"last": acc.last, "writes": acc.writes}
    if kind in ("number", "on_off"):
        mean = acc.weighted / acc.known if acc.known > 0 else None
        cell["mean"] = None if mean is None else round(mean, 4)
        cell["min"], cell["max"] = acc.low, acc.high
        if kind == "on_off":
            cell["last"] = None if as_number(acc.last) is None else as_number(acc.last) == 1.0
        elif isinstance(acc.last, float) and not math.isfinite(acc.last):
            cell["last"] = None      # NaN and infinity are not JSON
    if length > 0 and acc.known < length - 0.5:
        cell["known_share"] = round(acc.known / length, 3)
    return cell


_NUMBER_TYPE = re.compile(r"\b(int\d?|integer|smallint|bigint|real|double|float\d?|"
                          r"numeric|decimal)\b")


def declared_kind(declared: Any) -> str:
    """on_off, number, time or text, from the type either database declares
    (SQLite: BOOL, INTEGER, REAL; PostgreSQL: boolean, integer, double
    precision...); 'unknown' when none is declared."""
    text = str(declared or "").lower()
    if not text:
        return "unknown"
    if "bool" in text:
        return "on_off"
    if _NUMBER_TYPE.search(text):
        return "number"
    if "time" in text or "date" in text:
        return "time"
    return "text"


def column_kind(declared: Any, values: Iterable[Any]) -> str:
    """'on_off' for a declared boolean; 'number' for a declared number, and
    for a text or undeclared column whose every value is a number (the SQL
    Logger stores a plugin's String state as text, and many hold numbers);
    else 'text' (last value and writes only)."""
    kind = declared_kind(declared)
    if kind == "on_off":
        return "on_off"
    if kind == "time":
        return "text"
    if kind == "number":
        return "number"          # a NaN in it is left out of the figures
    for value in values:
        if isinstance(value, float) and not math.isfinite(value):
            continue
        if value is not None and as_number(value) is None:
            return "text"
        if isinstance(value, str) and value.strip().lower() in ("true", "false"):
            return "text"
    return "number"


def build_reply(table: str, did: int, hours: int, hours_capped: bool, minutes: int,
                columns: List[str], declared: Dict[str, Any],
                rows: List[Tuple[datetime, Dict[str, Any]]], carried: Dict[str, Any],
                start_utc: datetime, now_utc: datetime, truncated: bool) -> Dict[str, Any]:
    """The bucketed reply. `rows` are (utc, {column: value}) oldest first and
    all inside the window. When `truncated`, they are the newest ROW_CAP rows
    with a value, and nothing is known before the first of them."""
    known_from = rows[0][0] if (truncated and rows) else start_utc
    edges = bucket_edges(start_utc, now_utc, minutes)
    kinds: Dict[str, str] = {}
    per_column: Dict[str, List[_Acc]] = {}
    for col in columns:
        events = [(ts, vals[col]) for ts, vals in rows if vals.get(col) is not None]
        kinds[col] = column_kind(declared.get(col), [carried.get(col)] + [v for _, v in events])
        per_column[col] = _column_buckets(events, carried.get(col), known_from, edges,
                                          kinds[col] != "text")
    buckets = []
    for k in range(len(edges) - 1):
        length = (edges[k + 1] - edges[k]).total_seconds()
        buckets.append({"start": _local_text(edges[k]), "end": _local_text(edges[k + 1]),
                        "values": {col: _cell(per_column[col][k], length, kinds[col])
                                   for col in columns}})
    reply: Dict[str, Any] = {
        "success": True,
        "table": table,
        "device_id": did,
        "hours": hours,
        "hours_capped": hours_capped,
        "bucket_minutes": minutes,
        "ts_timezone": "local",
        # When the read was cut short, what is carried in is the value at the
        # oldest row kept, not at the window's start.
        "columns": {col: {"kind": kinds[col],
                          "writes": sum(a.writes for a in per_column[col]),
                          "value_at_start_known": (carried.get(col) is not None
                                                   and not truncated)}
                    for col in columns},
        "bucket_count": len(buckets),
        "buckets": buckets,
        "note": ("mean is weighted by how long each value was held (the SQL Logger writes a "
                 "value only when it changes); for an on/off column it is the share of the "
                 "time it was on. writes counts rows that carried a value. A column is null in "
                 "a bucket when nothing about it is known there; known_share shows a bucket "
                 "only partly known."),
    }
    if truncated:
        reply["truncated"] = True
        reply["truncated_note"] = (
            f"The window holds more than {ROW_CAP:,} rows with a value in these columns; the "
            f"newest {ROW_CAP:,} were read, from {_local_text(known_from)}, and nothing before "
            f"that is counted. Ask for fewer hours for the whole window.")
    return reply
