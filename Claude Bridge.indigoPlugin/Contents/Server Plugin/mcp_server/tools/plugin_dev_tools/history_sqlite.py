#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    history_sqlite.py
# Description: Read the SQL Logger's history from its SQLite file, for
#              device_history and variable_history. It answers the same calls
#              as PostgresHistory in history_postgres.py and gives the same
#              kinds of value back (times as naive UTC), so the handler has one
#              path for both databases.
# Author:      CliveS & Claude Opus 5.6
# Date:        22-12-2026
# Version:     1.0
#
# Every read is by primary key. The ts column has no index, so a query that
# filters on it reads the whole table, which on a busy device is millions of
# rows and seconds of work on the one thread the web server waits for. Rows are
# added in time order, so the window's ends are found by binary search on id.

import os
import pathlib
import sqlite3
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Sequence, Tuple

from . import history_buckets as _hb
from .history_buckets import BudgetExceeded


def parse_utc(text: Any) -> Optional[datetime]:
    """A stored UTC time as a naive datetime, or None."""
    try:
        moment = datetime.fromisoformat(str(text).strip())
    except (TypeError, ValueError):
        return None
    return moment.replace(tzinfo=None) if moment.tzinfo is None else \
        moment.astimezone(timezone.utc).replace(tzinfo=None)


def quote_ident(name: str) -> str:
    return '"' + str(name).replace('"', '""') + '"'


def open_read_only(db_path: str) -> sqlite3.Connection:
    """The history file, opened so that nothing can be written. The path is
    turned into a proper file address first: as it stands, a # or ? in it would
    end the path early, and SQLite would then make a new empty file there."""
    address = pathlib.Path(os.path.abspath(db_path)).as_uri() + "?mode=ro"
    conn = sqlite3.connect(address, uri=True, timeout=5)
    conn.execute("PRAGMA query_only = ON")     # a second lock beside mode=ro
    return conn


def _number(value: Any) -> Optional[float]:
    return _hb.as_number(value) if _hb.value_kind(value) == "number" else None


def _is_empty(value: Any) -> int:
    return 1 if _hb.value_kind(value) == "empty" else 0


def _number_sql(col: str) -> str:
    """The number a column's value stands for, or NULL, in SQL. Plain figures
    are read by SQLite itself; only what is written some other way (spaces, an
    exponent, words) goes to Python, which takes about ten times as long. At
    most 15 characters, so that both give exactly the same number."""
    return (f"CASE WHEN {col} IS NULL THEN NULL "
            f"WHEN typeof({col}) <> 'text' THEN "
            f"CASE WHEN {col} BETWEEN -1e300 AND 1e300 THEN {col} * 1.0 END "
            f"WHEN length({col}) <= 15 AND {col} NOT GLOB '*.*.*' AND "
            f"(({col} GLOB '[0-9]*' AND {col} NOT GLOB '*[^0-9.]*') OR "
            f"({col} GLOB '-[0-9]*' AND substr({col}, 2) NOT GLOB '*[^0-9.]*')) "
            f"THEN CAST({col} AS REAL) ELSE history_number({col}) END")


class SqliteHistory:
    """One read-only connection to the SQLite history file."""

    def __init__(self, db_path: str, progress_steps: int = 10_000):
        self._conn = open_read_only(db_path)
        self._steps = progress_steps
        self.low_id = self.high_id = 0

    def close(self) -> None:
        self._conn.close()

    @contextmanager
    def _within(self, deadline: Optional[float]):
        """Stop a statement still running at `deadline` (time.monotonic)."""
        if deadline is None:
            yield
            return
        if time.monotonic() > deadline:
            raise BudgetExceeded()
        self._conn.set_progress_handler(lambda: 1 if time.monotonic() > deadline else 0,
                                        self._steps)
        try:
            yield
        except sqlite3.OperationalError as exc:
            if "interrupt" not in str(exc).lower():
                raise
            raise BudgetExceeded() from exc
        finally:
            self._conn.set_progress_handler(None, 0)

    def _run(self, sql: str, *params: Any) -> List[Tuple[Any, ...]]:
        cur = self._conn.cursor()
        cur.execute(sql, params)
        return cur.fetchall()

    # -- the table -----------------------------------------------------------

    def has_table(self, table: str) -> bool:
        return bool(self._run("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", table))

    def columns(self, table: str) -> List[Tuple[str, str]]:
        """(name, declared type) of each column, in table order."""
        return [(r[1], r[2]) for r in self._run(f"PRAGMA table_info({quote_ident(table)})")]

    def _ends(self, table: str) -> Tuple[Optional[int], Optional[int]]:
        # Two scalar subqueries, never "SELECT MIN(id), MAX(id)": SQLite
        # answers a lone MIN or MAX from the key at once, but asked for both in
        # one select it reads the whole table (7.6 s on 4.1 million rows,
        # measured 24-09-2026).
        q = quote_ident(table)
        return self._run(f"SELECT (SELECT MIN(id) FROM {q}), (SELECT MAX(id) FROM {q})")[0]

    # -- the window ----------------------------------------------------------

    def open_window(self, table: str, start: datetime, end: Optional[datetime]) -> bool:
        """Find the ids the window covers; `end` None means up to the newest
        row. False when they could not be found (a locked file, say): the reads
        below go by id alone, so a guess would return rows of any age."""
        q = quote_ident(table)

        def probe(row_id):
            got = self._run(f"SELECT id, ts FROM {q} WHERE id <= ? ORDER BY id DESC LIMIT 1",
                            row_id)
            return (got[0][0], parse_utc(got[0][1])) if got else None

        try:
            low, high = self._ends(table)
            self.low_id = _hb.first_id_at(start, low, high, probe)
            self.high_id = ((high + 1 if high is not None else 0) if end is None
                            else _hb.first_id_at(end, low, high, probe))
        except sqlite3.OperationalError:
            return False
        return True

    def clock_note(self) -> Optional[str]:
        return None                  # SQLite's times are UTC, which never repeats an hour

    # -- rows ----------------------------------------------------------------

    @staticmethod
    def _typed(names: Sequence[str], row: Sequence[Any]) -> Tuple[Any, ...]:
        return tuple(parse_utc(v) if n == "ts" else v for n, v in zip(names, row))

    def _newest(self, table: str, names: Sequence[str], needed: Sequence[str], low: Optional[int],
                high: int, limit: int) -> List[Tuple[Any, ...]]:
        wanted = "".join([" AND id >= ?" if low is not None else "",
                          (" AND (" + " OR ".join(f"{quote_ident(n)} IS NOT NULL"
                                                  for n in needed) + ")") if needed else ""])
        params = [high] + ([low] if low is not None else []) + [limit]
        got = self._run(f"SELECT {', '.join(quote_ident(n) for n in names)} "
                        f"FROM {quote_ident(table)} WHERE id < ?{wanted} "
                        f"ORDER BY id DESC LIMIT ?", *params)
        return [self._typed(names, r) for r in got]

    def rows(self, table: str, names: Sequence[str], limit: int,
             deadline: Optional[float] = None) -> List[Tuple[Any, ...]]:
        """The window's newest `limit` rows, newest first, each a value for
        every one of `names`."""
        with self._within(deadline):
            return self._newest(table, names, (), self.low_id, self.high_id, limit)

    def rows_with(self, table: str, names: Sequence[str], needed: Sequence[str], limit: int,
                  deadline: float) -> Tuple[List[Tuple[Any, ...]], Optional[int]]:
        """Only rows that carry a value in one of the `needed` columns, and the
        id the search stopped at if time ran out: see
        history_buckets.gather_rows."""
        def read(low, high, most):
            with self._within(deadline):
                return self._newest(table, names, needed, low, high, most)
        return _hb.gather_rows(read, self.low_id, self.high_id, limit)

    def last_row(self, table: str, names: Sequence[str],
                 below: Optional[int] = None) -> Optional[Tuple[Any, ...]]:
        """The newest row before the window (or before id `below`)."""
        got = self._newest(table, names, (), None, self.low_id if below is None else below, 1)
        return got[0] if got else None

    def first_time(self, table: str) -> Optional[datetime]:
        """When the table's oldest row was written; None for an empty table."""
        got = self._run(f"SELECT ts FROM {quote_ident(table)} ORDER BY id LIMIT 1")
        return parse_utc(got[0][0]) if got else None

    def look_back(self, table: str, names: Sequence[str], deadline: float,
                  below: Optional[int] = None):
        """Each column's last value before the window (or before id `below`):
        see history_buckets.walk_back."""
        def find(wanted, low, high):
            with self._within(deadline):
                got = self._newest(table, ["id", "ts"] + list(wanted), wanted, low, high, 1)
            return got[0] if got else None
        return _hb.walk_back(find, names, self.low_id if below is None else below,
                             self._ends(table)[0])

    # -- counts --------------------------------------------------------------

    def summary(self, table: str, states: Sequence[Tuple[str, str]], row_cap: int,
                deadline: float) -> Dict[str, Any]:
        """Counts instead of rows. `states` is (name, kind) for each column.
        Reads at most about the newest row_cap rows of the window. The rows are
        counted per hour because hours become local days in Python: asking
        SQLite for local time converts every row, and cost more than the rest."""
        q = quote_ident(table)
        low = max(self.low_id, self.high_id - row_cap)
        # The first and last rows written, not the lowest and highest times:
        # those differ when the clock was put back.
        ends = [f"(SELECT ts FROM {q} WHERE id >= ?1 AND id < ?2 ORDER BY id {way} LIMIT 1)"
                for way in ("ASC", "DESC")]
        parts = ["COUNT(*)"] + ends
        for name, kind in states:
            col = quote_ident(name)
            value = f"NULLIF(TRIM({col}), '')" if kind in ("text", "unknown") else col
            parts += [f"COUNT({col})", f"MIN({value})", f"MAX({value})"]
        with self._within(deadline):
            agg = self._run(f"SELECT {', '.join(parts)} FROM {q} WHERE id >= ?1 AND id < ?2",
                            low, self.high_id)[0]
            hours = self._run(f"SELECT substr(replace(ts, 'T', ' '), 1, 13) AS hour, COUNT(*) "
                              f"FROM {q} WHERE id >= ? AND id < ? GROUP BY hour",
                              low, self.high_id)
        return {"low_id": low, "truncated": low > self.low_id, "total": agg[0],
                "oldest": parse_utc(agg[1]), "newest": parse_utc(agg[2]),
                "per_hour": [(parse_utc(f"{hour}:00:00"), n) for hour, n in hours],
                "columns": {name: tuple(agg[3 + 3 * i: 6 + 3 * i])
                            for i, (name, _) in enumerate(states)}}

    def figures(self, table: str, names: Sequence[str], low_id: int, deadline: float
                ) -> Dict[str, Tuple[int, int, Optional[float], Optional[float]]]:
        """For columns that hold numbers as text: (how many are numbers, how
        many are empty, lowest, highest), by value rather than by alphabet."""
        self._conn.create_function("history_number", 1, _number, deterministic=True)
        self._conn.create_function("history_empty", 1, _is_empty, deterministic=True)
        parts, wanted = [], []
        for i, name in enumerate(names):
            col = quote_ident(name)
            wanted += [f"{col} AS v{i}", f"{_number_sql(col)} AS n{i}"]
            parts += [f"COUNT(n{i})",
                      f"SUM(CASE WHEN n{i} IS NULL AND v{i} IS NOT NULL "
                      f"THEN history_empty(v{i}) END)", f"MIN(n{i})", f"MAX(n{i})"]
        # The LIMIT keeps the inner select apart from the counting, so each
        # value is turned into a number once and not three times.
        with self._within(deadline):
            agg = self._run(f"SELECT {', '.join(parts)} FROM (SELECT {', '.join(wanted)} "
                            f"FROM {quote_ident(table)} WHERE id >= ? AND id < ? LIMIT -1)",
                            low_id, self.high_id)[0]
        return {name: (agg[4 * i], agg[4 * i + 1] or 0, agg[4 * i + 2], agg[4 * i + 3])
                for i, name in enumerate(names)}
