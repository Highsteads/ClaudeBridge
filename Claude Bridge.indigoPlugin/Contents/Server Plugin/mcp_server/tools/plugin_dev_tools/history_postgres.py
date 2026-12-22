#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    history_postgres.py
# Description: Read the SQL Logger's history from PostgreSQL, for device_history
#              and variable_history. Credentials come from the SQL Logger's own
#              settings first, then from Claude Bridge's own (IndigoSecrets.py,
#              then the plugin's Configure dialog). The connection uses the
#              PostgreSQL driver the SQL Logger bundles, so it adds no package
#              and speaks to the server exactly as the logger does.
#              Everything here returns plain data with times as naive UTC, and
#              answers the same calls as SqliteHistory in history_sqlite.py, so
#              the handler has one path for both databases.
# Author:      CliveS & Claude Sonnet 5.5
# Date:        19-10-2026
# Version:     1.0
#
# Times. The logger declares ts as `TIMESTAMP DEFAULT CURRENT_TIMESTAMP`. In
# SQLite that default is UTC; in PostgreSQL it is the connection's time zone,
# with no zone stored. So every ts is converted here, in SQL, from the
# session's time zone to UTC, and the handler converts that to local as it does
# for SQLite. Nothing here assumes the server runs in any particular zone.
#
# The hour the clocks repeat in autumn is written twice with the same times, and
# PostgreSQL reads both as the second. Rows are in the order they were written,
# so one that seems later than the row after it belongs to the first pass, and
# an hour is taken off it (_first_pass). The server is asked where its zone's
# clocks go back, because its zone need not be this computer's.

import os
import sys
import time
import xml.etree.ElementTree as ET
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from . import history_buckets as _hb
from .history_buckets import BudgetExceeded

# Folders searched for the SQL Logger bundle, under the Indigo install folder.
_PLUGIN_FOLDERS = ("Plugins", "Plugins (Disabled)")
_SQL_LOGGER_BUNDLE = "SQL Logger.indigoPlugin"

# Keys of the SQL Logger's own settings, and the values it uses when a key was
# never saved (its plugin.py defaults).
_LOGGER_KEYS = {"postgresqlHost": "127.0.0.1", "postgresqlUser": "postgres",
                "postgresqlPassword": "", "postgresqlDatabase": "indigo_history"}

# Claude Bridge's own fallback: IndigoSecrets.py names, and the Configure fields.
SECRET_NAMES = {"host": "CLAUDEBRIDGE_PG_HOST", "database": "CLAUDEBRIDGE_PG_DATABASE",
                "user": "CLAUDEBRIDGE_PG_USER", "password": "CLAUDEBRIDGE_PG_PASSWORD"}
PREF_NAMES = {"host": "history_pg_host", "database": "history_pg_database",
              "user": "history_pg_user", "password": "history_pg_password"}

CONNECT_TIMEOUT = 5          # seconds; the web server waits for this call
CONNECT_BUDGET = 6           # seconds across every candidate: a down server is one wait, not three
QUERY_TIMEOUT_MS = 15_000    # no single statement may hold the dispatch thread longer

# The session time zone, as SQL: turns the logger's naive ts into naive UTC.
_TZ = "current_setting('TimeZone')"


def _to_utc(expr: str) -> str:
    return f"(({expr}) AT TIME ZONE {_TZ}) AT TIME ZONE 'UTC'"


def _to_session(expr: str) -> str:
    return f"(({expr}) AT TIME ZONE 'UTC') AT TIME ZONE {_TZ}"


# A text value that is a number, and the words float() reads as no number. The
# same rule as history_buckets.value_kind; the length is bounded because a cast
# of a number too large for the type stops the whole query.
_NUMBER_TEXT = r"^[+-]?([0-9]+[.]?[0-9]*|[.][0-9]+)([eE][+-]?[0-9]{1,2})?$"
_EMPTY_WORDS = tuple(sign + word for word in ("nan", "inf", "infinity") for sign in ("", "+", "-"))


class HistoryDbUnavailable(Exception):
    """The PostgreSQL history cannot be reached. The message is safe to show."""


def _now_utc() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _qi(name: str) -> str:
    return '"' + str(name).replace('"', '""') + '"'


# ── Credentials ─────────────────────────────────────────────────────────────

def split_host(raw: str) -> Tuple[str, int]:
    """'host' or 'host:port' as the SQL Logger reads it; the port defaults to 5432."""
    parts = str(raw or "").strip().split(":")
    host = parts[0].strip()
    try:
        port = int(parts[1].strip()) if len(parts) > 1 else 5432
    except ValueError:
        port = 5432
    return host, port


def _settings(host, database, user, password) -> Optional[Dict[str, Any]]:
    # A setting that is not text (a stub, a stray number) is not a setting.
    if not all(isinstance(v, str) for v in (host, database, user)):
        return None
    host, port = split_host(host)
    database = str(database or "").strip()
    user = str(user or "").strip()
    if not host or not database or not user:
        return None
    return {"host": host, "port": port, "database": database, "user": user,
            "password": "" if password is None else str(password)}


def logger_settings(prefs_path: str) -> Optional[Dict[str, Any]]:
    """The SQL Logger's own PostgreSQL settings, or None when its preferences
    cannot be read or leave out the host, database or user. Only the four
    PostgreSQL keys are taken from the file."""
    try:
        root = ET.parse(prefs_path).getroot()
    except Exception:
        return None
    found: Dict[str, str] = {}
    for el in root.iter():
        if el.tag in _LOGGER_KEYS:
            found[el.tag] = (el.text or "")
    merged = {k: found.get(k, default) for k, default in _LOGGER_KEYS.items()}
    return _settings(merged["postgresqlHost"], merged["postgresqlDatabase"],
                     merged["postgresqlUser"], merged["postgresqlPassword"])


def read_secrets(path: str) -> Dict[str, Any]:
    """IndigoSecrets.py read fresh from disk. A running host caches the module
    it imported at start, so a changed key would otherwise go unseen."""
    try:
        with open(path, encoding="utf-8") as fh:
            namespace: Dict[str, Any] = {}
            exec(compile(fh.read(), path, "exec"), namespace)
        return namespace
    except Exception:
        return {}


def claude_bridge_settings(secrets: Dict[str, Any], prefs: Any) -> List[Tuple[str, Dict[str, Any]]]:
    """Claude Bridge's own settings: IndigoSecrets.py first, then the Configure
    dialog, as every Claude Bridge credential is resolved."""
    out = []
    got = _settings(secrets.get(SECRET_NAMES["host"]), secrets.get(SECRET_NAMES["database"]),
                    secrets.get(SECRET_NAMES["user"]), secrets.get(SECRET_NAMES["password"]))
    if got:
        out.append(("Claude Bridge (IndigoSecrets.py)", got))
    try:
        values = {k: prefs.get(v) for k, v in PREF_NAMES.items()} if prefs is not None else {}
    except Exception:
        values = {}
    got = _settings(values.get("host"), values.get("database"),
                    values.get("user"), values.get("password"))
    if got:
        out.append(("Claude Bridge (Configure)", got))
    return out


# ── Driver ──────────────────────────────────────────────────────────────────

def load_driver(indigo_base: str) -> Callable[..., Any]:
    """The SQL Logger's bundled PostgreSQL `open`. Its code is imported from
    the installed bundle, so Claude Bridge ships no database package of its own."""
    for folder in _PLUGIN_FOLDERS:
        server_plugin = os.path.join(indigo_base, folder, _SQL_LOGGER_BUNDLE,
                                     "Contents", "Server Plugin")
        if os.path.isdir(os.path.join(server_plugin, "indigologger")):
            if server_plugin not in sys.path:
                sys.path.append(server_plugin)
            try:
                from indigologger.postgresql import open as pg_open   # type: ignore
            except Exception as exc:
                raise HistoryDbUnavailable(
                    f"The SQL Logger's PostgreSQL driver would not load ({type(exc).__name__}).")
            return pg_open
    raise HistoryDbUnavailable(
        "The SQL Logger plugin is not installed, and its bundled PostgreSQL driver is what "
        "Claude Bridge uses to read the history.")


def _scrub(text: str, secret: str) -> str:
    return text.replace(secret, "***") if secret else text


# ── The reader ──────────────────────────────────────────────────────────────

def _plain(value: Any) -> Any:
    """A value the reply can carry as JSON."""
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, datetime):
        return value.isoformat(sep=" ")
    if isinstance(value, (bytes, bytearray, memoryview)):
        return bytes(value).hex()
    return value


class PostgresHistory:
    """One read-only connection to the PostgreSQL history database."""

    def __init__(self, conn: Any, source: str):
        self._conn = conn
        self.source = source
        self.low_id = self.high_id = 0
        self._latest: Optional[datetime] = None
        self._repeats: List[Tuple[datetime, timedelta]] = []
        self._span: Tuple[Optional[int], Optional[int]] = (None, None)
        self._repeats_on: Dict[Any, List[Tuple[datetime, timedelta]]] = {}   # by day
        self._second_pass_at: Dict[datetime, int] = {}   # first id of each second pass

    # -- connecting --------------------------------------------------------

    @classmethod
    def connect(cls, candidates: List[Tuple[str, Dict[str, Any]]], indigo_base: str,
                opener: Optional[Callable[..., Any]] = None) -> "PostgresHistory":
        """Try each candidate in order and keep the first that connects."""
        if not candidates:
            raise HistoryDbUnavailable(
                "The SQL Logger is set to PostgreSQL, but no PostgreSQL settings could be "
                "read. Fill in the History database fields in Claude Bridge's Configure "
                "dialog, or the CLAUDEBRIDGE_PG_ keys in IndigoSecrets.py.")
        pg_open = opener or load_driver(indigo_base)
        failures = []
        deadline = time.monotonic() + CONNECT_BUDGET
        for label, s in candidates:
            remaining = deadline - time.monotonic()
            if remaining < 1:
                failures.append(f"{label}: not tried, the {CONNECT_BUDGET} s allowed for "
                                f"connecting had run out")
                continue
            try:
                conn = pg_open(host=s["host"], port=s["port"], user=s["user"],
                               password=s["password"], database=s["database"],
                               connect_timeout=max(1, min(CONNECT_TIMEOUT, int(remaining))))
            except Exception as exc:
                reason = _scrub(f"{type(exc).__name__}: {str(exc).splitlines()[0] if str(exc) else ''}",
                                s["password"])
                failures.append(f"{label}: {reason}")
                continue
            try:
                conn.execute("SET default_transaction_read_only = on")
                conn.execute(f"SET statement_timeout = {QUERY_TIMEOUT_MS}")
            except Exception:
                try:
                    conn.close()
                except Exception:
                    pass
                raise
            return cls(conn, label)
        raise HistoryDbUnavailable(
            "Could not connect to the PostgreSQL history database. " + "; ".join(failures))

    def close(self) -> None:
        try:
            self._conn.close()
        except Exception:
            pass

    # -- helpers -----------------------------------------------------------

    def _run(self, sql: str, *params: Any) -> List[Any]:
        return list(self._conn.prepare(sql)(*params))

    def has_table(self, table: str) -> bool:
        return bool(self._run(
            "SELECT 1 FROM information_schema.tables WHERE table_name = $1 "
            "AND table_schema = ANY (current_schemas(false))", table))

    def columns(self, table: str) -> List[Tuple[str, str]]:
        """(name, type) of each column, in table order."""
        rows = self._run(
            "SELECT column_name, data_type FROM information_schema.columns "
            "WHERE table_name = $1 AND table_schema = ANY (current_schemas(false)) "
            "ORDER BY ordinal_position", table)
        return [(str(r[0]), str(r[1]).lower()) for r in rows]

    @contextmanager
    def _within(self, deadline: Optional[float]):
        """Give each statement run inside what is left of the time budget, and
        put the usual limit back afterwards."""
        if deadline is None:
            yield
            return
        left = deadline - time.monotonic()
        if left <= 0:
            raise BudgetExceeded()
        self._conn.execute(f"SET statement_timeout = {max(1, int(left * 1000))}")
        try:
            yield
        except Exception as exc:
            if getattr(exc, "code", None) == "57014" or "statement timeout" in str(exc).lower():
                raise BudgetExceeded() from exc
            raise
        finally:
            try:
                self._conn.execute(f"SET statement_timeout = {QUERY_TIMEOUT_MS}")
            except Exception:
                pass

    # -- the hour the clocks repeat ----------------------------------------

    def _clocks_back(self, start: datetime, end: datetime) -> List[Tuple[datetime, timedelta]]:
        """(when, by how much) the session zone's clocks went back between two
        times (naive UTC). Times written in [when, when + by how much) are the
        ones the clock showed twice."""
        # Looked for on both sides of the window: one that ends in the first
        # pass of the hour ends before the clocks go back.
        near = timedelta(hours=3)
        first = (start - near).replace(minute=0, second=0, microsecond=0)
        rows = self._run(
            f"SELECT g, {_to_session('g')} FROM generate_series("
            f"CAST($1 AS text)::timestamp, CAST($2 AS text)::timestamp, "
            f"interval '30 minutes') AS g ORDER BY 1",
            first.isoformat(sep=" "), (end + near).isoformat(sep=" "))
        found = []
        for (utc0, local0), (utc1, local1) in zip(rows, rows[1:]):
            back = (local0 - utc0) - (local1 - utc1)
            if back > timedelta(0) and utc1 - back <= end:
                found.append((utc1, back))
        return found

    def _repeats_near(self, moment: datetime) -> List[Tuple[datetime, timedelta]]:
        """The clocks going back within a few hours of a time, asked once a day."""
        day = moment.date()
        if day not in self._repeats_on:
            midnight = datetime.combine(day, datetime.min.time())
            self._repeats_on[day] = self._clocks_back(midnight, midnight + timedelta(days=1))
        return self._repeats_on[day]

    def _settled(self, table: str, row_id: Any, moment: Any) -> Any:
        """The time of a single row read from before the window. One in a
        repeated hour is from its first pass when the row was written before
        the second pass began."""
        if not isinstance(moment, datetime):
            return moment
        for when, back in self._repeats_near(moment):
            if when <= moment < when + back:
                if when not in self._second_pass_at:
                    self._second_pass_at[when] = self._first_id(table, when, *self._span,
                                                                [(when, back)])
                if int(row_id) < self._second_pass_at[when]:
                    return moment - back
        return moment

    def _first_pass(self, times: Sequence[Optional[datetime]], latest: datetime,
                    repeats: Optional[List[Tuple[datetime, timedelta]]] = None
                    ) -> List[Optional[datetime]]:
        """Times of rows newest first, with those from the first pass through a
        repeated hour moved back to it. `latest` is the time none can be past."""
        repeats = self._repeats if repeats is None else repeats
        if not repeats:
            return list(times)
        out: List[Optional[datetime]] = []
        jitter = timedelta(seconds=_hb.STEP_BACK_SECONDS)
        for moment in times:
            if moment is not None:
                if moment > latest + jitter:
                    for when, back in repeats:
                        if when <= moment < when + back:
                            moment -= back
                            break
                latest = min(latest, moment)
            out.append(moment)
        return out

    # -- the window --------------------------------------------------------

    def open_window(self, table: str, start: datetime, end: Optional[datetime]) -> bool:
        """Find the ids the window covers, by binary search on the primary key
        (the same reason as for SQLite: ts has no index). `end` None means up
        to the newest row."""
        q = _qi(table)
        self._latest = _now_utc() if end is None else end
        self._repeats = self._clocks_back(start, self._latest)
        ends = self._run(f"SELECT (SELECT min(id) FROM {q}), (SELECT max(id) FROM {q})")[0]
        low, high = (None, None) if ends[0] is None else (int(ends[0]), int(ends[1]))
        self._span = (low, high)
        self.low_id = self._first_id(table, start, low, high)
        self.high_id = ((high + 1 if high is not None else 0) if end is None
                        else self._first_id(table, end, low, high))
        return True

    def _first_id(self, table: str, moment: datetime, low: Optional[int],
                  high: Optional[int],
                  repeats: Optional[List[Tuple[datetime, timedelta]]] = None) -> int:
        """Smallest id written at or after `moment` (naive UTC). The search is
        on the logger's own local times, which only rise except where the
        clocks go back; a moment in a repeated hour is found among the rows of
        both passes."""
        q = _qi(table)

        def probe(row_id):
            got = self._run(f"SELECT id, ts FROM {q} WHERE id <= $1 ORDER BY id DESC LIMIT 1",
                            int(row_id))
            return (int(got[0][0]), got[0][1]) if got else None

        def session(utc):
            return self._run(f"SELECT {_to_session('CAST($1 AS text)::timestamp')}",
                             utc.isoformat(sep=" "))[0][0]

        repeats = self._repeats if repeats is None else repeats
        for when, back in repeats:
            if when - back <= moment < when + back:
                shown = session(when)
                first = _hb.first_id_at(shown, low, high, probe)
                last = _hb.first_id_at(shown + back, low, high, probe)
                got = self._run(f"SELECT id, {_to_utc('ts')} FROM {q} "
                                f"WHERE id >= $1 AND id < $2 ORDER BY id DESC LIMIT $3",
                                first, last, _hb.ROW_CAP)
                times = self._first_pass([r[1] for r in got], min(when + back, _now_utc()),
                                         repeats)
                inside = [int(r[0]) for r, t in zip(got, times) if t is not None and t >= moment]
                return min(inside) if inside else last
        return _hb.first_id_at(session(moment), low, high, probe)

    def clock_note(self) -> Optional[str]:
        if not self._repeats:
            return None
        return ("The clocks went back near this window. The database keeps local time, so "
                "that hour is in it twice; rows were put in the first or the second by the "
                "order they were written, and a few may be an hour out.")

    # -- rows --------------------------------------------------------------

    def _select_list(self, names: Sequence[str]) -> str:
        return ", ".join(f"{_to_utc('ts')} AS ts" if n == "ts" else _qi(n) for n in names)

    def _newest(self, table: str, names: Sequence[str], needed: Sequence[str],
                low: Optional[int], high: int, limit: int) -> List[Tuple[Any, ...]]:
        """Newest-first rows; ts is naive UTC, other values are JSON-safe."""
        params = [int(high), int(limit)] + ([int(low)] if low is not None else [])
        wanted = " AND id >= $3" if low is not None else ""
        if needed:
            wanted += " AND (" + " OR ".join(f"{_qi(n)} IS NOT NULL" for n in needed) + ")"
        got = self._run(f"SELECT {self._select_list(names)} FROM {_qi(table)} "
                        f"WHERE id < $1{wanted} ORDER BY id DESC LIMIT $2", *params)
        return [tuple(v if (n == "ts" and isinstance(v, datetime)) else _plain(v)
                      for n, v in zip(names, r)) for r in got]

    def rows(self, table: str, names: Sequence[str], limit: int,
             deadline: Optional[float] = None) -> List[Tuple[Any, ...]]:
        """The window's newest `limit` rows, newest first, each a value for
        every one of `names`."""
        with self._within(deadline):
            got = self._newest(table, names, (), self.low_id, self.high_id, limit)
        return self._in_right_pass(names, got)

    def rows_with(self, table: str, names: Sequence[str], needed: Sequence[str], limit: int,
                  deadline: float) -> Tuple[List[Tuple[Any, ...]], Optional[int]]:
        """Only rows that carry a value in one of the `needed` columns, and the
        id the search stopped at if time ran out: see
        history_buckets.gather_rows."""
        def read(low, high, most):
            with self._within(deadline):
                return self._newest(table, names, needed, low, high, most)
        got, cut_at = _hb.gather_rows(read, self.low_id, self.high_id, limit)
        return self._in_right_pass(names, got), cut_at

    def _in_right_pass(self, names: Sequence[str],
                       got: List[Tuple[Any, ...]]) -> List[Tuple[Any, ...]]:
        """Rows newest first, with their times put in the right pass through a
        repeated hour."""
        if "ts" not in names or not self._repeats or self._latest is None:
            return got
        at = list(names).index("ts")
        times = self._first_pass([r[at] for r in got], self._latest)
        return [r[:at] + (t,) + r[at + 1:] for r, t in zip(got, times)]

    def last_row(self, table: str, names: Sequence[str],
                 below: Optional[int] = None) -> Optional[Tuple[Any, ...]]:
        """The newest row before the window (or before id `below`)."""
        got = self._newest(table, ["id"] + list(names), (), None,
                           self.low_id if below is None else below, 1)
        if not got:
            return None
        return tuple(self._settled(table, got[0][0], v) if n == "ts" else v
                     for n, v in zip(names, got[0][1:]))

    def first_time(self, table: str) -> Optional[datetime]:
        """When the table's oldest row was written; None for an empty table."""
        got = self._run(f"SELECT id, {_to_utc('ts')} FROM {_qi(table)} ORDER BY id LIMIT 1")
        return self._settled(table, *got[0]) if got else None

    def look_back(self, table: str, names: Sequence[str], deadline: float,
                  below: Optional[int] = None):
        """Each column's last value before the window (or before id `below`):
        see history_buckets.walk_back."""
        def find(wanted, low, high):
            with self._within(deadline):
                got = self._newest(table, ["id", "ts"] + list(wanted), wanted, low, high, 1)
            if not got:
                return None
            return (got[0][0], self._settled(table, got[0][0], got[0][1])) + got[0][2:]
        lowest = self._run(f"SELECT min(id) FROM {_qi(table)}")[0][0]
        return _hb.walk_back(find, names, self.low_id if below is None else below, lowest)

    # -- counts ------------------------------------------------------------

    def summary(self, table: str, states: Sequence[Tuple[str, str]], row_cap: int,
                deadline: float) -> Dict[str, Any]:
        """Counts instead of rows. `states` is (name, kind) for each column.
        Reads at most about the newest row_cap rows of the window."""
        q = _qi(table)
        low = max(self.low_id, self.high_id - row_cap)
        parts = ["count(*)", "min(id)", "max(id)"]
        for name, kind in states:
            col = _qi(name)
            value = col
            if kind == "on_off":
                value = f"{col}::int"
            elif kind in ("text", "unknown"):
                # By the plain order of the characters, as SQLite does.
                value = f"NULLIF(btrim({col}::text), '') COLLATE \"C\""
            parts += [f"count({col})", f"min({value})", f"max({value})"]
        hour_start = "date_trunc('hour', ts)"
        with self._within(deadline):
            agg = self._run(f"SELECT {', '.join(parts)} FROM {q} WHERE id >= $1 AND id < $2",
                            low, self.high_id)[0]
        with self._within(deadline):
            hours = self._run(f"SELECT {_to_utc(hour_start)} AS h, count(*) FROM {q} "
                              f"WHERE id >= $1 AND id < $2 GROUP BY 1", low, self.high_id)
        # The first and last rows written, not the lowest and highest times:
        # those differ when the clocks go back.
        oldest, newest = (None if row_id is None else self.last_row(table, ["ts"], row_id + 1)[0]
                          for row_id in agg[1:3])
        return {"low_id": low, "truncated": low > self.low_id, "total": int(agg[0]),
                "oldest": oldest, "newest": newest,
                "per_hour": [(hour, int(n)) for hour, n in hours],
                "columns": {name: tuple(_plain(v) for v in agg[3 + 3 * i: 6 + 3 * i])
                            for i, (name, _) in enumerate(states)}}

    def figures(self, table: str, names: Sequence[str], low_id: int, deadline: float
                ) -> Dict[str, Tuple[int, int, Optional[float], Optional[float]]]:
        """For columns that hold numbers as text: (how many are numbers, how
        many are empty, lowest, highest), by value rather than by alphabet."""
        words = ", ".join(f"'{word}'" for word in ("",) + _EMPTY_WORDS)
        parts = []
        for name in names:
            text = f"btrim({_qi(name)}::text, ' ' || chr(9) || chr(10) || chr(13))"
            number = (f"CASE WHEN length({text}) <= {_hb.LONGEST_NUMBER} AND {text} ~ "
                      f"'{_NUMBER_TEXT}' THEN CAST({text} AS double precision) END")
            parts += [f"count({number})",
                      f"sum(CASE WHEN lower({text}) IN ({words}) THEN 1 ELSE 0 END)",
                      f"min({number})", f"max({number})"]
        with self._within(deadline):
            agg = self._run(f"SELECT {', '.join(parts)} FROM {_qi(table)} "
                            f"WHERE id >= $1 AND id < $2", int(low_id), self.high_id)[0]
        return {name: (int(agg[4 * i]), int(agg[4 * i + 1] or 0),
                       _plain(agg[4 * i + 2]), _plain(agg[4 * i + 3]))
                for i, name in enumerate(names)}
