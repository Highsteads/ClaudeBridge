#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    history_window.py
# Description: The stretch of time a history call reads, worked out once for
#              device_history and variable_history and for either database:
#              the last `hours`, or a window chosen with after and before.
#              Pure functions; times inside are naive UTC, as the readers use.
# Author:      CliveS & Claude Opus 5.6
# Date:        22-12-2026
# Version:     1.0

import math
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

from ..log_query.log_query_handler import _parse_time_param
from . import history_buckets as _hb

DEFAULT_HOURS = 24
DEFAULT_LIMIT = 500
MAX_LIMIT = 5000
SHORTEST_HOURS = 1 / 60      # one minute


@dataclass(frozen=True)
class Window:
    """[start, end) in naive UTC. to_now is True when no end was asked for, so
    the read runs to the newest row there is."""
    start: datetime
    end: datetime
    to_now: bool
    hours: float
    capped: bool
    notes: Tuple[str, ...] = ()


def _whole(hours: float) -> float:
    """Hours as they are shown: 24, not 24.0, and 1.5 as it is."""
    rounded = round(hours, 2 if hours >= 1 else 4)
    return int(rounded) if rounded == int(rounded) else rounded


def _read_hours(hours: Any, notes: List[str]) -> float:
    if hours is None:
        return DEFAULT_HOURS
    try:
        number = float(hours)
    except (TypeError, ValueError, OverflowError):
        number = math.nan
    if not math.isfinite(number):
        notes.append(f"hours {hours!r} is not a number of hours, so {DEFAULT_HOURS} was used.")
        return DEFAULT_HOURS
    if number <= 0:
        notes.append(f"hours {_whole(number)} was read as 1.")
        return 1
    if number < SHORTEST_HOURS:
        notes.append("hours was read as one minute, the shortest window this tool reads.")
        return SHORTEST_HOURS
    return number


def read_limit(limit: Any) -> Tuple[int, Optional[str]]:
    """(limit, note). Only a missing value takes the default; one below 1 is 1."""
    if limit is None:
        return DEFAULT_LIMIT, None
    try:
        number = int(float(limit))
    except (TypeError, ValueError, OverflowError):
        return DEFAULT_LIMIT, f"limit {limit!r} is not a number, so {DEFAULT_LIMIT} was used."
    if number < 1:
        return 1, "limit below 1 was read as 1."
    if number > MAX_LIMIT:
        return MAX_LIMIT, f"limit was read as {MAX_LIMIT}, the most this tool gives."
    return number, None


def _with_offset(value: str) -> Optional[datetime]:
    """A time that says how far it is from UTC, as replies print the hour the
    clocks repeat, or None. Read here because turning it into local time first
    would lose which pass of that hour it is in."""
    try:
        moment = datetime.fromisoformat(value.strip())
    except ValueError:
        return None
    return moment if moment.tzinfo is not None else None


def _read_time(label: str, value: Any, now_utc: datetime) -> Tuple[Optional[datetime],
                                                                   Optional[str]]:
    """(naive UTC, None), (None, None) when not given, or (None, why not)."""
    if value is None:
        return None, None
    example = "Give a local time such as '07:30' (today) or '2026-12-21 07:30'."
    if not isinstance(value, str):
        return None, f"{label} must be a time in quotes, not {value!r}. {example}"
    today = now_utc.replace(tzinfo=timezone.utc).astimezone().date()
    parsed = _with_offset(value) or _parse_time_param(value, today)
    if parsed is None:
        return None, f"{label} {value!r} was not understood as a time. {example}"
    try:
        moment = _hb.utc_from_local(parsed)
    except (OverflowError, ValueError, OSError):
        return None, f"{label} {value!r} is outside the dates this tool can read. {example}"
    if moment > now_utc:
        return None, (f"{label} {value!r} is in the future, and history has only what has "
                      f"happened. Leave before out to read up to now.")
    return moment, None


def read_window(hours: Any, after: Any, before: Any, now_utc: datetime,
                max_hours: int) -> Tuple[Optional[Window], Optional[str]]:
    """(window, None), or (None, a refusal in plain words).

    Neither time given: the last `hours`. Only before: the `hours` up to it.
    Only after: from it until now. Both: between them. `hours` is not used
    when after is given. A window longer than max_hours keeps its newest end."""
    begins, why = _read_time("after", after, now_utc)
    if why:
        return None, why
    ends, why = _read_time("before", before, now_utc)
    if why:
        return None, why
    end = now_utc if ends is None else ends
    notes: List[str] = []
    if begins is not None:
        if begins >= end:
            other = (f"before {before!r}" if ends is not None else "the time now")
            return None, (f"after {after!r} is not earlier than {other}, so there is no time "
                          f"between them to read.")
        length = (end - begins).total_seconds() / 3600
    else:
        length = _read_hours(hours, notes)
    capped = length > max_hours
    if capped:
        length = max_hours
    start = begins if begins is not None and not capped else end - timedelta(hours=length)
    return Window(start, end, ends is None, _whole(length), capped, tuple(notes)), None


def describe(window: Window) -> Dict[str, Any]:
    """The window as each reply states it, in local time."""
    return {"window_from": _hb.local_text(window.start),
            "window_to": _hb.local_text(window.end)}


def cap_note(max_hours: int, start: datetime) -> str:
    return (f"The window was cut to its newest {max_hours} hours ({max_hours // 24} days), the "
            f"most one call reads. For earlier history ask again with "
            f"before='{just_after(_hb.local_text(start))}'.")


def _printed(local_ts: Any) -> Optional[datetime]:
    """A time a reply printed, as naive UTC, or None."""
    try:
        return _hb.utc_from_local(datetime.fromisoformat(str(local_ts)))
    except (ValueError, OverflowError, OSError):
        return None


def just_after(local_ts: Optional[str]) -> Optional[str]:
    """One second after a time a reply printed. Rows are read up to but not
    including `before`, and a printed time has lost its fraction of a second,
    so this is the `before` that takes in everything written in that second."""
    moment = _printed(local_ts)
    return None if moment is None else _hb.local_text(moment + timedelta(seconds=1))


def older_rows_advice(newest: Any, oldest: Any, older: Any, others: str) -> str:
    """How to get the rows a reply left out. `newest` and `oldest` are the
    printed times of the rows sent, and `older` that of the next one back.

    The `before` given takes in that next row's whole second, so no row is
    missed; and it always falls before the newest row sent, so asking again
    moves on. When one second holds more rows than were sent no `before` can
    do both, and that is said instead."""
    sent, last, following = _printed(newest), _printed(oldest), _printed(older)
    if sent is None or last is None or following is None:
        return f"For older ones {others}."
    following = min(following, last)
    if following < sent:
        again = just_after(_hb.local_text(following))
        return f"For older ones ask again with before='{again}', or {others}."
    return (f"More rows than were sent share the second {oldest}: to see them all, {others}. "
            f"For the rows before that second ask again with before='{oldest}'.")
