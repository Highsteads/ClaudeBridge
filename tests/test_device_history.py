#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_device_history.py
# Description: device_history: the column allowlist, the PK-range window and
#              query_only (v2.13.0, moved from test_v2130_borrows.py); and with
#              no `columns`, the columns that carry a value in the rows it
#              RETURNS, from one bounded read — not a full-window "IS NOT NULL"
#              scan per column. Column names are quoted, so one that is an SQL
#              keyword cannot break the query.
# Author:      CliveS & Claude Opus 5.5
# Date:        23-09-2026
# Version:     1.0

import sqlite3
from datetime import datetime, timedelta, timezone

import pytest


@pytest.fixture()
def handler(tmp_path, monkeypatch):
    from mcp_server.tools.plugin_dev_tools import plugin_dev_tools_handler as mod

    db_path = str(tmp_path / "indigo_history.sqlite")
    conn = sqlite3.connect(db_path)
    conn.execute('CREATE TABLE device_history_9 (id INTEGER PRIMARY KEY, ts TIMESTAMP, '
                 'watts REAL, oldstate REAL, "order" TEXT, neverset REAL)')
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    rows = []
    for i in range(100):
        ts = (now - timedelta(minutes=100 - i)).isoformat(sep=" ")
        # oldstate only has values in the OLDEST 50 rows
        rows.append((i + 1, ts, float(i), float(i) if i < 50 else None, "x", None))
    conn.executemany("INSERT INTO device_history_9 VALUES (?,?,?,?,?,?)", rows)
    conn.commit()
    conn.close()
    monkeypatch.setattr(mod, "_sql_logger_db", lambda: db_path)

    statements = []
    real_connect = sqlite3.connect

    def _tracing_connect(*a, **k):
        c = real_connect(*a, **k)
        c.set_trace_callback(statements.append)
        return c

    monkeypatch.setattr(sqlite3, "connect", _tracing_connect)
    h = mod.PluginDevToolsHandler(data_provider=None)
    h.statements = statements
    h._db_for_test = db_path
    return h


def test_columns_are_the_ones_non_null_in_the_returned_rows(handler):
    out = handler.device_history(9, hours=3, limit=20)
    assert out["success"] is True and out["row_count"] == 20
    assert "watts" in out["columns"] and "order" in out["columns"]
    # oldstate has values in the window, but none in the newest 20 rows
    assert "oldstate" not in out["columns"]
    assert "neverset" not in out["columns"]
    assert out["columns"][0] == "ts"


def test_no_per_column_null_probe_is_run(handler):
    handler.device_history(9, hours=3, limit=20)
    probes = [s for s in handler.statements if "IS NOT NULL" in s]
    assert probes == []


def test_a_keyword_column_can_be_asked_for_by_name(handler):
    out = handler.device_history(9, hours=3, limit=5, columns=["order"])
    assert out["success"] is True
    assert out["columns"] == ["ts", "order"] and out["rows"][0][1] == "x"


# ── device_history: allowlist, PK-range, query_only ──────────────────────────

@pytest.fixture()
def history_handler(tmp_path, monkeypatch):
    """PluginDevToolsHandler wired at a synthetic SQL Logger database."""
    from mcp_server.tools.plugin_dev_tools import plugin_dev_tools_handler as mod

    db_path = str(tmp_path / "indigo_history.sqlite")
    conn = sqlite3.connect(db_path)
    conn.execute(
        "CREATE TABLE device_history_123 ("
        "id INTEGER PRIMARY KEY, ts TIMESTAMP, batterysoc REAL, pvpower REAL)")
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    rows = []
    for i in range(200):
        ts = (now - timedelta(minutes=200 - i)).isoformat(sep=" ")
        rows.append((i + 1, ts, 50.0 + i * 0.1, None if i % 2 else i * 10.0))
    conn.executemany("INSERT INTO device_history_123 VALUES (?,?,?,?)", rows)
    conn.commit()
    conn.close()

    monkeypatch.setattr(mod, "_sql_logger_db", lambda: db_path)
    handler = mod.PluginDevToolsHandler(data_provider=None)
    return handler


@pytest.mark.parametrize("bent", [123.9, True, "12_3", "+123", "123.0", float("inf"), None])
def test_an_id_that_is_not_whole_is_never_cut_to_another_devices(history_handler, bent):
    assert history_handler.device_history(bent) == {
        "success": False, "error": f"Bad device_id {bent!r}"}


@pytest.mark.parametrize("form", [123, 123.0, "123", " 123 "])
def test_every_way_of_writing_an_id_reads_the_same_history(history_handler, form):
    out = history_handler.device_history(form, columns=["batterysoc"])
    assert out["success"] is True and out["device_id"] == 123


def test_history_unknown_column_is_hard_error(history_handler):
    result = history_handler.device_history(123, columns=["batterySok"])
    assert result["success"] is False
    assert "batterySok" in result["error"]
    assert "batterysoc" in result["error"]  # valid set named, lowercase
    # A state's own name is taken for its column.
    result = history_handler.device_history(123, columns=["batterySoc"])
    assert result["success"] is True and result["columns"] == ["ts", "batterysoc"]


def test_history_valid_columns_and_window(history_handler):
    result = history_handler.device_history(123, hours=1,
                                            columns=["batterysoc"])
    assert result["success"] is True
    assert result["columns"][0] == "ts"
    # 1-hour window over minute-spaced rows: about 60, never all 200.
    assert 50 <= result["row_count"] <= 65
    assert all(len(row) == 2 and row[1] is not None for row in result["rows"])


def test_history_probe_branch_uses_window(history_handler):
    result = history_handler.device_history(123, hours=1)
    assert result["success"] is True
    assert "batterysoc" in result["columns"]
    assert "pvpower" in result["columns"]


def test_history_empty_window(history_handler, monkeypatch):
    # All rows are older than a tiny window anchored far in the future is
    # impossible here, so instead: request rows newer than now+1h via a
    # 0-hour... hours is clamped to >=1; simulate instead a device whose
    # rows all predate the window by shrinking to 1 hour on an old-only table.
    from mcp_server.tools.plugin_dev_tools import plugin_dev_tools_handler as mod
    db_path = mod._sql_logger_db()
    conn = sqlite3.connect(db_path)
    conn.execute(
        "CREATE TABLE device_history_456 ("
        "id INTEGER PRIMARY KEY, ts TIMESTAMP, watts REAL)")
    old = (datetime.now(timezone.utc).replace(tzinfo=None)
           - timedelta(days=30)).isoformat(sep=" ")
    conn.execute("INSERT INTO device_history_456 VALUES (1, ?, 42.0)", (old,))
    conn.commit()
    conn.close()
    result = history_handler.device_history(456, hours=1, columns=["watts"])
    assert result["success"] is True
    assert result["row_count"] == 0


def test_the_window_start_is_found_by_binary_search(history_handler):
    from mcp_server.tools.plugin_dev_tools import plugin_dev_tools_handler as mod
    from mcp_server.tools.plugin_dev_tools.history_sqlite import SqliteHistory
    db_path = mod._sql_logger_db()
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    cutoff = now - timedelta(minutes=30)
    reader = SqliteHistory(db_path)
    try:
        assert reader.open_window("device_history_123", cutoff, None) is True
        # Row ids are minute-spaced ending ~now: the floor should sit ~30 rows
        # from the top (id 200), i.e. around id 171.
        assert 168 <= reader.low_id <= 174 and reader.high_id == 201
        floor_id = reader.low_id
        assert reader.open_window("device_history_123", cutoff - timedelta(minutes=30), cutoff)
        # A window that ends where the other starts shares no row and misses none.
        assert reader.high_id == floor_id
    finally:
        reader.close()
    conn = sqlite3.connect(db_path)
    first = conn.execute("SELECT MIN(ts) FROM device_history_123 WHERE id >= ?",
                         (floor_id,)).fetchone()[0]
    conn.close()
    assert first >= cutoff.isoformat(sep=" ")


@pytest.mark.parametrize("summary", [False, True])
def test_no_history_query_reads_the_whole_table(handler, summary):
    """Every statement must reach rows through the PK. A plain SCAN of the
    table is the 7.6 s full read "SELECT MIN(id), MAX(id)" caused on a
    4M-row table before 3.2.0."""
    handler.statements.clear()
    out = handler.device_history(9, hours=1, limit=5, summary=summary)
    assert out["success"] is True
    conn = sqlite3.connect(handler._db_for_test)
    try:
        for stmt in handler.statements:
            if not stmt.lstrip().upper().startswith("SELECT") or "device_history_9" not in stmt:
                continue
            plan = [row[-1] for row in conn.execute("EXPLAIN QUERY PLAN " + stmt)]
            assert not any(step.strip() == "SCAN device_history_9" for step in plan), (stmt, plan)
    finally:
        conn.close()
