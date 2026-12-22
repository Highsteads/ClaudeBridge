#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    pg_over_sqlite.py
# Description: A stand-in for a PostgreSQL connection, over a SQLite file, so
#              the real PostgresHistory class and the SQL it writes can be
#              tested where there is no PostgreSQL server. Each statement is
#              reworded for SQLite and run; times come back as datetimes and
#              boolean columns as True or False, as the real driver gives them.
#              The file's ts column holds the session zone's local time, as the
#              SQL Logger writes it to PostgreSQL. It proves the logic and the
#              id ranges, not PostgreSQL's own grammar: that is what
#              test_history_postgres_live.py is for.
# Author:      CliveS & Claude Opus 5.6
# Date:        22-12-2026
# Version:     1.0

import re
import sqlite3
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

KINDS = {"REAL": "real", "TEXT": "text", "INTEGER": "integer", "BOOL": "boolean",
         "TIMESTAMP": "timestamp without time zone"}
_TIME = re.compile(r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d(\.\d+)?$")
_TO_UTC = re.compile(r"\(\(((?:[^()]|\([^()]*(?:\([^()]*\)[^()]*)*\))*)\) "
                     r"AT TIME ZONE current_setting\('TimeZone'\)\) AT TIME ZONE 'UTC'")
_TO_SESSION = re.compile(r"\(\(((?:[^()]|\([^()]*\))*)\) AT TIME ZONE 'UTC'\) "
                         r"AT TIME ZONE current_setting\('TimeZone'\)")


def utc_to_session(moment, zone):
    """Naive UTC to the zone's naive local time."""
    return moment.replace(tzinfo=timezone.utc).astimezone(ZoneInfo(zone)).replace(tzinfo=None)


def session_to_utc(moment, zone):
    """Naive local time to naive UTC. PostgreSQL reads a time the clock showed
    twice as the second one."""
    zone = ZoneInfo(zone)
    first, second = moment.replace(tzinfo=zone, fold=0), moment.replace(tzinfo=zone, fold=1)
    chosen = second if first.utcoffset() > second.utcoffset() else first
    return chosen.astimezone(timezone.utc).replace(tzinfo=None)


class PgOverSqlite:
    def __init__(self, path, zone="UTC"):
        self.zone = zone
        self.closed = False
        self.sql, self.params, self.timeouts = [], [], []
        self.db = sqlite3.connect(path)

        def on_time(change):
            def run(text):
                if text is None:
                    return None
                return change(datetime.fromisoformat(text), zone).isoformat(sep=" ")
            return run
        self.db.create_function("to_utc", 1, on_time(session_to_utc))
        self.db.create_function("to_session", 1, on_time(utc_to_session))
        self.db.create_function("date_trunc", 2, lambda _, text: text and text[:13] + ":00:00")
        self.db.create_function("chr", 1, chr)
        self.db.create_function("btrim", 1, lambda t: None if t is None else t.strip(" "))
        self.db.create_function("btrim", 2, lambda t, c: None if t is None else t.strip(c))
        self.db.create_function("regexp", 2, lambda pattern, text: (
            None if text is None else int(re.search(pattern, text) is not None)))

    def close(self):
        self.closed = True
        self.db.close()

    def execute(self, sql):
        self.sql.append(sql)
        if sql.startswith("SET statement_timeout"):
            self.timeouts.append(int(sql.rsplit("=", 1)[1]))

    def prepare(self, sql):
        def run(*params):
            self.sql.append(sql)
            self.params.append(params)
            return self._answer(sql, params)
        return run

    def _answer(self, sql, params):
        if "information_schema.tables" in sql:
            return self.db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
                                   params).fetchall()
        if "information_schema.columns" in sql:
            return [(r[1], KINDS[r[2].upper()])
                    for r in self.db.execute(f'PRAGMA table_info("{params[0]}")')]
        if "generate_series" in sql:
            at, end = (datetime.fromisoformat(p) for p in params)
            out = []
            while at <= end:
                out.append((at, utc_to_session(at, self.zone)))
                at += timedelta(minutes=30)
            return out
        cur = self.db.execute(self.reworded(sql), params)
        names = [d[0] for d in cur.description]
        table = re.search(r'FROM "([^"]+)"', sql)
        flags = set()
        if table:
            flags = {r[1] for r in self.db.execute(f'PRAGMA table_info("{table.group(1)}")')
                     if r[2].upper() == "BOOL"}
        return [tuple(self._typed(n in flags, v) for n, v in zip(names, row)) for row in cur]

    @staticmethod
    def _typed(flag, value):
        if flag and value is not None:
            return bool(value)
        if isinstance(value, str) and _TIME.match(value):
            return datetime.fromisoformat(value)
        return value

    @staticmethod
    def reworded(sql):
        while _TO_UTC.search(sql):
            sql = _TO_UTC.sub(r"to_utc(\1)", sql)
        sql = _TO_SESSION.sub(r"to_session(\1)", sql)
        assert "TIME ZONE" not in sql, sql
        sql = re.sub(r"::(timestamp|text|int)\b", "", sql)
        sql = sql.replace(' COLLATE "C"', "").replace(" ~ ", " REGEXP ")
        assert "::" not in sql, sql
        return re.sub(r"\$(\d+)", r"?\1", sql)


def copy_in_zone(source, target, zone):
    """A copy of a UTC history file with every ts in the zone's local time, as
    the SQL Logger would have written it to a server in that zone."""
    src, dst = sqlite3.connect(source), sqlite3.connect(target)
    src.backup(dst)
    src.close()
    tables = [r[0] for r in dst.execute("SELECT name FROM sqlite_master WHERE type='table'")]
    for table in tables:
        rows = dst.execute(f'SELECT id, ts FROM "{table}"').fetchall()
        dst.executemany(f'UPDATE "{table}" SET ts = ? WHERE id = ?',
                        [(utc_to_session(datetime.fromisoformat(ts), zone).isoformat(sep=" "), i)
                         for i, ts in rows])
    dst.commit()
    dst.close()
    return target
