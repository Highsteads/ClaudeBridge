#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_history_windows.py
# Description: The edges of a history window, through the real dispatcher:
#              a variable summary past its row cap counts the NEWEST changes;
#              a failed probe for the window's start is an error, never a read
#              from row 0; hours or limit of 0 is 1 with a note, not 24 or 500;
#              a window holding exactly `limit` rows is not called truncated;
#              and the PostgreSQL login gives up after one budget, not three.
# Author:      CliveS & Claude Opus 5.5
# Date:        07-12-2026
# Version:     1.0

import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

from conftest import dispatch_tool

VID = 760364117
DID = 431890562


def _utc(dt):
    return dt.isoformat(sep=" ", timespec="seconds")


@pytest.fixture()
def hist(tmp_path, monkeypatch):
    from mcp_server.tools.plugin_dev_tools import plugin_dev_tools_handler as mod

    path = str(tmp_path / "indigo_history.sqlite")
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    conn = sqlite3.connect(path)
    conn.execute(f"CREATE TABLE variable_history_{VID} (id INTEGER PRIMARY KEY, "
                 f"ts TIMESTAMP, value TEXT)")
    # One before the window, then six changes inside it, the newest "late".
    rows = [(1, _utc(now - timedelta(hours=30)), "old")]
    for i, hrs in enumerate((20, 16, 12, 8, 4, 1), start=2):
        rows.append((i, _utc(now - timedelta(hours=hrs)), "late" if hrs == 1 else f"v{i}"))
    conn.executemany(f"INSERT INTO variable_history_{VID} VALUES (?,?,?)", rows)
    conn.execute(f"CREATE TABLE device_history_{DID} (id INTEGER PRIMARY KEY, "
                 f"ts TIMESTAMP, onoffstate INTEGER)")
    conn.executemany(f"INSERT INTO device_history_{DID} VALUES (?,?,?)", [
        (1, _utc(now - timedelta(days=20)), 1),            # weeks outside any 1 h window
        (2, _utc(now - timedelta(minutes=30)), 0),
        (3, _utc(now - timedelta(minutes=10)), 1),
    ])
    conn.commit()
    conn.close()
    monkeypatch.setattr(mod, "_sql_logger_db", lambda: path)
    monkeypatch.setattr(mod, "_sql_logger_type", lambda: "sqlite")
    handler = mod.PluginDevToolsHandler(data_provider=None)
    return mod, handler, now


class _NoVariables:
    def get_all_variables(self):
        return []


def _call(tmp_path, handler, tool, args):
    return dispatch_tool(tmp_path, tool, args, plugin_dev_tools_handler=handler,
                         data_provider=_NoVariables())


def test_a_capped_variable_summary_counts_the_newest_changes(tmp_path, hist, monkeypatch):
    mod, handler, now = hist
    monkeypatch.setattr(mod, "_SUMMARY_ROW_CAP", 3)
    out = _call(tmp_path, handler, "variable_history",
                {"variable": VID, "hours": 24, "summary": True})
    assert out["success"] is True
    assert out["last_change"] == mod._local(now - timedelta(hours=1))
    assert out["changes"] == 3 and out["changes_capped"] is True
    assert out["first_change"] == mod._local(now - timedelta(hours=8))
    values = {v["value"] for v in out["values"]}
    assert "late" in values and "old" not in values and "v3" not in values
    # Nothing is credited before the oldest change counted: 16 of the 24 hours.
    assert out["unknown_seconds"] >= 16 * 3600 - 5


def test_a_failed_probe_for_the_window_start_is_an_error_not_old_rows(tmp_path, hist,
                                                                      monkeypatch):
    mod, handler, _ = hist
    real_connect = sqlite3.connect

    class Cursor:
        def __init__(self, cur):
            self._cur = cur

        def execute(self, sql, *a):
            if "MIN(id)" in sql:
                raise sqlite3.OperationalError("database is locked")
            return self._cur.execute(sql, *a)

        def __getattr__(self, name):
            return getattr(self._cur, name)

    class Conn:
        def __init__(self, conn):
            self._conn = conn

        def cursor(self):
            return Cursor(self._conn.cursor())

        def __getattr__(self, name):
            return getattr(self._conn, name)

    monkeypatch.setattr(sqlite3, "connect", lambda *a, **k: Conn(real_connect(*a, **k)))
    out = _call(tmp_path, handler, "device_history", {"device_id": DID, "hours": 1})
    assert out["success"] is False and "window starts" in out["error"]
    out = _call(tmp_path, handler, "variable_history", {"variable": VID, "hours": 1})
    assert out["success"] is False and "window starts" in out["error"]


def test_hours_zero_is_one_hour_with_a_note_not_a_day(tmp_path, hist):
    _, handler, _ = hist
    out = _call(tmp_path, handler, "device_history", {"device_id": DID, "hours": 0})
    assert out["success"] is True and out["hours"] == 1
    assert out["row_count"] == 2
    assert "hours" in out["window_note"]


def test_a_window_holding_exactly_limit_rows_is_not_truncated(tmp_path, hist):
    _, handler, _ = hist
    out = _call(tmp_path, handler, "device_history", {"device_id": DID, "hours": 1, "limit": 2})
    assert out["row_count"] == 2 and out["truncated"] is False and "note" not in out
    out = _call(tmp_path, handler, "device_history", {"device_id": DID, "hours": 1, "limit": 1})
    assert out["row_count"] == 1 and out["truncated"] is True
    out = _call(tmp_path, handler, "variable_history",
                {"variable": VID, "hours": 24, "limit": 6})
    assert out["row_count"] == 6 and out["truncated"] is False
    out = _call(tmp_path, handler, "variable_history",
                {"variable": VID, "hours": 24, "limit": 5})
    assert out["row_count"] == 5 and out["truncated"] is True


def test_the_postgresql_login_spends_one_budget_across_every_candidate(monkeypatch):
    from mcp_server.tools.plugin_dev_tools import history_postgres as pgh

    clock = [1000.0]
    monkeypatch.setattr(pgh.time, "monotonic", lambda: clock[0])
    waits = []

    def opener(connect_timeout, **_):
        waits.append(connect_timeout)
        clock[0] += connect_timeout          # a server that is down: the whole wait
        raise OSError("timed out")

    login = {"host": "192.168.1.20", "port": 5432, "user": "u", "password": "p",
             "database": "indigo_history"}
    with pytest.raises(pgh.HistoryDbUnavailable) as err:
        pgh.PostgresHistory.connect([("a", login), ("b", login), ("c", login)], "/x",
                                    opener=opener)
    assert sum(waits) <= pgh.CONNECT_BUDGET
    assert "not tried" in str(err.value)


def test_part_of_an_hour_is_kept_not_cut_away(tmp_path, hist):
    _, handler, _ = hist
    out = _call(tmp_path, handler, "device_history", {"device_id": DID, "hours": 0.4})
    assert out["success"] is True and out["hours"] == 0.4
    assert out["row_count"] == 1 and "window_note" not in out
    out = _call(tmp_path, handler, "variable_history", {"variable": VID, "hours": "4.5"})
    assert out["hours"] == 4.5 and out["row_count"] == 2


def test_the_window_both_databases_are_given_keeps_part_of_an_hour():
    from mcp_server.tools.plugin_dev_tools import history_window
    now = datetime(2026, 6, 1, 12)
    window, why = history_window.read_window(1.5, None, None, now, 744)
    assert why is None and window.hours == 1.5
    assert now - window.start == timedelta(minutes=90)
