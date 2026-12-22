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
# window comes from the newest row before it that carries one, looked for
# newest first in steps for as long as the call's time budget lasts; if none is
# found, the time before the column's first write in the window is unknown, and
# each bucket says how much of it is known (`known_share` when less than all).
#
# The rules both databases share live here too: what counts as a number in a
# text column, how a mean is rounded, how rows out of time order are held, and
# the walk back for a value from before the window.

import math
import re
from datetime import date, datetime, time, timedelta, timezone
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

# Bucket lengths, in minutes. Each divides a day, so a bucket always starts at
# the same local times every day ("each night" lines up with the clock).
BUCKET_MINUTES = (5, 10, 15, 20, 30, 60, 120, 180, 240, 360, 480, 720, 1440)
MAX_BUCKETS = 500        # buckets in one reply
MAX_COLUMNS = 6          # columns bucketed in one call
MAX_CELLS = 1500         # buckets x columns worked out for one reply
ROW_CAP = 250_000        # rows read for one call, newest first
LOOKBACK_STEP = 50_000   # ids searched at a time for a value before the window
FIRST_STEP = 5_000       # ids searched first for rows; each step is twice the last
LONGEST_NUMBER = 40      # characters; longer text is not read as a number
STEP_BACK_SECONDS = 5    # rows this little out of order are jitter, not a clock change


class BudgetExceeded(Exception):
    """A read ran past its time budget and was stopped."""


def bucket_minutes_refusal(bucket_minutes: Any, hours: float) -> Tuple[Optional[int], Optional[str]]:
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


def bucket_count_at_most(hours: float, minutes: int) -> int:
    """The most buckets a window can cut into: one more than whole buckets,
    because a window that starts between two clock edges is cut at both ends,
    and one more again for a bucket of an hour or longer, which the spring
    clock change can shorten: by an hour in most places, by half an hour on
    Lord Howe Island."""
    return math.ceil(hours * 60 / minutes) + (2 if minutes >= 60 else 1)


def cells_refusal(hours: float, minutes: int, columns: int) -> Optional[str]:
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


def not_a_number(value: Any) -> bool:
    """NaN or an infinity, which a history column can hold and JSON cannot."""
    return isinstance(value, float) and not math.isfinite(value)


def held_values(carried: Optional[Dict[str, Tuple[Any, Any]]]) -> Dict[str, Any]:
    """Each column's value from before the window, without its time."""
    return {name: held[1] for name, held in (carried or {}).items() if held is not None}


def note_not_numbers(reply: Dict[str, Any], *read: Dict[str, Any]) -> None:
    """Say in words which columns held a value that is no number. Each of
    `read` is a {column: value} as it came from the database."""
    named = sorted({name for values in read for name, value in values.items()
                    if not_a_number(value)})
    if named:
        reply["not_a_number_note"] = (
            f"A value stored in {', '.join(named)} was not a number (NaN or infinity). It is "
            f"shown as null and left out of the figures.")


def value_kind(value: Any) -> str:
    """What a stored value is when a text column is read for numbers: 'number';
    'empty' for one that carries no figure (blank, or the words nan and inf);
    else 'text'. The one rule for buckets, summaries and variables. The words
    true and false are text, so a mode is not averaged."""
    if value is None:
        return "empty"
    if isinstance(value, str):
        word = value.strip().lower()
        if not word:
            return "empty"
        if "_" in word or len(word) > LONGEST_NUMBER:
            return "text"            # float() would read 1_000 as a thousand
        try:
            return "number" if math.isfinite(float(word)) else "empty"
        except ValueError:
            return "text"
    if isinstance(value, float) and not math.isfinite(value):
        return "empty"
    return "number" if as_number(value) is not None else "text"


def round_mean(mean: Optional[float]) -> Optional[float]:
    """A mean fit to print: four decimal places from 1 up, six significant
    figures below that, so a column of tiny values does not read 0.0. None for
    one that is not a finite number (the sum of huge values can overflow)."""
    if mean is None or not math.isfinite(mean):
        return None
    return round(mean, 4) if abs(mean) >= 1 else float(f"{mean:.6g}")


def shown(value: Any, kind: str = "") -> Any:
    """A stored value as every reply gives it, whichever database it came
    from: on/off columns as true or false (SQLite stores 1 and 0), and null for
    a number that is not finite, which JSON cannot carry."""
    if kind == "on_off":
        number = as_number(value)
        return value if number is None else number != 0
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value


def in_time_order(times: Sequence[datetime], end: datetime) -> Tuple[List[datetime], bool]:
    """(times, stepped): the times of rows in the order they were written,
    oldest first, each held to no later than the one after it, and the last to
    `end`. Rows are written in id order, so a time later than the next row's
    means the clock was put back; sorting would make an old value the newest.
    `stepped` is True when a time had to move by more than a little jitter."""
    out = list(times)
    limit, stepped = end, False
    for i in range(len(out) - 1, -1, -1):
        if out[i] > limit:
            stepped = stepped or (out[i] - limit).total_seconds() > STEP_BACK_SECONDS
            out[i] = limit
        else:
            limit = out[i]
    return out, stepped


STEPPED_NOTE = ("The computer's clock was put back during this window, so some rows are stamped "
                "later than rows written after them. Those were counted as no later than the "
                "next row, so figures around that time are approximate.")


def first_id_at(moment: datetime, low: Optional[int], high: Optional[int],
                probe: Callable[[int], Optional[Tuple[int, Optional[datetime]]]]) -> int:
    """The smallest id whose time is at or after `moment`, by binary search on
    the primary key. `low` and `high` are the table's first and last ids (None
    for an empty table), and probe(id) gives (id, time) of the newest row at or
    below an id. Rows are appended in time order, so the answer is right for
    `id >= ?` even where ids are missing; past the end it is high + 1."""
    if low is None or high is None:
        return 0
    row = probe(low)
    if row and row[1] is not None and row[1] >= moment:
        return low
    row = probe(high)
    if not row or row[1] is None or row[1] < moment:
        return high + 1
    while low + 1 < high:
        mid = (low + high) // 2
        row = probe(mid)
        if row and row[1] is not None and row[1] >= moment:
            high = row[0]
        else:
            low = mid
    return high


def walk_back(find: Callable[[List[str], int, int], Optional[Tuple[Any, ...]]],
              names: Sequence[str], below: int, lowest: Optional[int]
              ) -> Tuple[Dict[str, Tuple[Any, Any]], List[str]]:
    """(found, not_reached): for each column the (time, value) it was last
    given before id `below`, and the columns the time budget ran out on.

    find(columns, low, high) gives the newest row in [low, high) with a value
    in any of them as (id, time, *values), or None, and raises BudgetExceeded.
    One pass over the ids, newest first and a step at a time, so no single
    statement holds the database for long and no row is read twice."""
    found: Dict[str, Tuple[Any, Any]] = {}
    wanted = list(names)
    high = int(below)
    while wanted and lowest is not None and high > lowest:
        low = max(int(lowest), high - LOOKBACK_STEP)
        try:
            row = find(wanted, low, high)
        except BudgetExceeded:
            return found, wanted
        if row is None:
            high = low
            continue
        for name, value in zip(wanted, row[2:]):
            if value is not None:
                found[name] = (row[1], value)
        wanted = [name for name in wanted if name not in found]
        high = int(row[0])
    return found, []


def gather_rows(read: Callable[[int, int, int], List[Tuple[Any, ...]]], low: int, high: int,
                limit: int) -> Tuple[List[Tuple[Any, ...]], Optional[int]]:
    """(rows, cut_at): the newest `limit` rows with ids in [low, high), newest
    first. Where few rows are wanted, finding them can mean reading the whole
    range, so it is read a step at a time and what was found is kept when
    read(low, high, limit) raises BudgetExceeded. cut_at is then the lowest id
    searched; it is None when the search was finished."""
    rows: List[Tuple[Any, ...]] = []
    step = FIRST_STEP
    while high > low and len(rows) < limit:
        start = max(low, high - step)
        try:
            rows.extend(read(start, high, limit - len(rows)))
        except BudgetExceeded:
            return rows, high
        high, step = start, min(step * 2, LOOKBACK_STEP)
    return rows, None


_OLD_COPY = re.compile(r"(.+)_\d{13}")


def split_old_copies(names: Iterable[str]) -> Tuple[List[str], List[str]]:
    """(live, old copies) of a table's columns. When a state's type changes the
    SQL Logger renames its column to name_<time in milliseconds> and adds a new
    one, so the old one is not a state of its own. Only a name whose plain form
    is also a column counts: a real state may end in 13 digits."""
    every = list(names)
    have = set(every)
    live, old = [], []
    for name in every:
        match = _OLD_COPY.fullmatch(name)
        (old if match and match.group(1) in have else live).append(name)
    return live, old


def _utc(naive_local: datetime) -> datetime:
    """A naive LOCAL wall-clock time as naive UTC (Python's rule for a naive
    time: a time the clocks skip in spring is read with the winter offset, so
    it lands after the skip; a time they repeat in autumn is its first
    occurrence)."""
    return datetime.fromtimestamp(naive_local.timestamp(), tz=timezone.utc).replace(tzinfo=None)


def utc_from_local(moment: datetime) -> datetime:
    """A caller's time as naive UTC: local when it carries no zone."""
    if moment.tzinfo is not None:
        return moment.astimezone(timezone.utc).replace(tzinfo=None)
    return _utc(moment)


def local_text(utc_naive: datetime) -> str:
    """A naive UTC time as local 'YYYY-MM-DD HH:MM:SS'. In the hour the clocks
    repeat in autumn the offset from UTC follows (+01:00), because without it
    the two passes of that hour read the same."""
    moment = utc_naive.replace(tzinfo=timezone.utc).astimezone()
    plain = moment.replace(tzinfo=None)
    twice = plain.replace(fold=0).timestamp() != plain.replace(fold=1).timestamp()
    return (moment if twice else plain).isoformat(sep=" ", timespec="seconds")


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
        final = k == len(edges) - 2      # the last bucket keeps a row held to its end
        acc = _Acc()
        since = a
        while i < len(events) and (events[i][0] < b or final):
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


def _known_share(acc: _Acc, length: float) -> float:
    return 1.0 if length <= 0 or acc.known >= length - 0.5 else round(acc.known / length, 3)


def _figures(acc: _Acc, kind: str) -> List[Any]:
    """One bucket's figures, in the order of the column's header."""
    if kind == "text":
        return [shown(acc.last), acc.writes]
    mean = acc.weighted / acc.known if acc.known > 0 else None
    if kind == "on_off":
        last = None if as_number(acc.last) is None else shown(acc.last, kind)
    else:
        last = shown(acc.last)
    return [round_mean(mean), acc.low, acc.high, last, acc.writes]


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
    for a text or undeclared column that holds numbers and nothing else but
    empty values (the SQL Logger stores a plugin's String state as text, and
    many hold numbers, blank while the figure is not known); else 'text' (last
    value and writes only)."""
    kind = declared_kind(declared)
    if kind == "on_off":
        return "on_off"
    if kind == "time":
        return "text"
    if kind == "number":
        return "number"          # a NaN in it is left out of the figures
    found = {value_kind(value) for value in values}
    return "number" if "number" in found and "text" not in found else "text"


NEVER_HELD = "No value in this window, and none on record before it."
NOT_REACHED = ("No value in this window; the search for one before it ran out of time, so what "
               "it held is not known.")


def _column_entry(events: Sequence[Tuple[datetime, Any]], carried: Optional[Tuple[Any, Any]],
                  declared: Any, known_from: datetime, edges: Sequence[datetime],
                  truncated: bool, not_reached: bool) -> Dict[str, Any]:
    """One column's table: a header and a row for each bucket something is
    known about, oldest first."""
    held = None if carried is None else carried[1]
    values = [held] + [value for _, value in events]
    kind = column_kind(declared, values)
    accs = _column_buckets(events, held, known_from, edges, kind != "text")
    if not any(acc.seen for acc in accs):
        return {"kind": kind, "note": NOT_REACHED if not_reached else NEVER_HELD}
    # When the read was cut short, what is carried in is the value at the
    # oldest row kept, not at the window's start.
    at_start = carried if not truncated else None
    entry: Dict[str, Any] = {
        "kind": kind,
        "value_at_start": None if at_start is None else shown(at_start[1], kind),
        "value_at_start_since": (local_text(at_start[0]) if at_start is not None
                                 and isinstance(at_start[0], datetime) else None),
    }
    if at_start is None:
        entry["known_from"] = local_text(known_from if held is not None else events[0][0])
        if not_reached:
            entry["value_at_start_note"] = "The search for an earlier value ran out of time."
    entry["writes"] = sum(acc.writes for acc in accs)
    if kind == "number":
        empty = sum(1 for _, value in events if as_number(value) is None)
        if empty:
            entry["not_counted"] = empty
    lengths = [(edges[k + 1] - edges[k]).total_seconds() for k in range(len(edges) - 1)]
    shares = [_known_share(acc, length) for acc, length in zip(accs, lengths)]
    partly = any(share < 1 for acc, share in zip(accs, shares) if acc.seen)
    entry["header"] = (["from"] + (["last", "writes"] if kind == "text"
                                   else ["mean", "min", "max", "last", "writes"])
                       + (["known_share"] if partly else []))
    entry["rows"] = [[local_text(edges[k])] + _figures(acc, kind)
                     + ([shares[k]] if partly else [])
                     for k, acc in enumerate(accs) if acc.seen]
    return entry


def build_reply(table: str, did: int, hours: float, hours_capped: bool, minutes: int,
                columns: List[str], declared: Dict[str, Any],
                rows: List[Tuple[datetime, Dict[str, Any]]],
                carried: Dict[str, Tuple[Any, Any]], start_utc: datetime, now_utc: datetime,
                truncated: bool, not_reached: Sequence[str] = ()) -> Dict[str, Any]:
    """The bucketed reply. `rows` are (utc, {column: value}) in the order they
    were written, all inside the window, which ends at now_utc. `carried` maps
    a column to the (time, value) it was last given before them. When
    `truncated`, the rows are the newest ROW_CAP with a value, and nothing is
    known before the first of them."""
    times, stepped = in_time_order([ts for ts, _ in rows], now_utc)
    rows = [(ts, values) for ts, (_, values) in zip(times, rows)]
    known_from = rows[0][0] if (truncated and rows) else start_utc
    edges = bucket_edges(start_utc, now_utc, minutes)
    reply: Dict[str, Any] = {
        "success": True,
        "table": table,
        "device_id": did,
        "hours": hours,
        "hours_capped": hours_capped,
        "bucket_minutes": minutes,
        "ts_timezone": "local",
        "bucket_count": len(edges) - 1,
        "columns": {col: _column_entry(
            [(ts, values[col]) for ts, values in rows if values.get(col) is not None],
            carried.get(col), declared.get(col), known_from, edges, truncated,
            col in not_reached) for col in columns},
        "note": ("mean is weighted by how long each value was held; for on_off it is the share "
                 "of the time it was on. writes counts the rows that carried a value: 0 means "
                 "the value held, or, where value_at_start_since is old, that the state may no "
                 "longer be logged."),
    }
    if any("not_counted" in entry for entry in reply["columns"].values()):
        reply["not_counted_note"] = ("not_counted is how many writes were blank or not a "
                                     "number; the time they held is left out of the figures.")
    if stepped:
        reply["clock_note"] = STEPPED_NOTE
    note_not_numbers(reply, held_values(carried), *(values for _, values in rows))
    if truncated:
        reply["truncated"] = True
        reply["truncated_note"] = (
            f"The window holds more than {ROW_CAP:,} rows with a value in these columns; the "
            f"newest {ROW_CAP:,} were read, from {local_text(known_from)}, and nothing before "
            f"that is counted. Ask for a shorter window with after and before to see the rest.")
    return reply
