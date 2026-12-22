#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_history_buckets.py
# Description: device_history in time buckets (bucket_minutes) and the column
#              list (list_columns, columns='?'). Every expected figure below
#              was worked out by hand from the rows in the fixture, so a test
#              passing means the arithmetic is right, not only that the two
#              database paths agree (test_history_postgres proves that).
# Author:      CliveS & Claude Opus 5.5
# Date:        10-12-2026
# Version:     1.0

import re
import sqlite3
import time as _time
from datetime import datetime, timedelta, timezone

import pytest

NOW = datetime(2026, 12, 10, 12, 0, 0)   # naive UTC; London is on GMT in December


@pytest.fixture()
def london(monkeypatch):
    monkeypatch.setenv("TZ", "Europe/London")
    _time.tzset()
    yield
    monkeypatch.undo()
    _time.tzset()


@pytest.fixture()
def hist(tmp_path, monkeypatch, london):
    from mcp_server.tools.plugin_dev_tools import plugin_dev_tools_handler as mod

    path = str(tmp_path / "indigo_history.sqlite")
    conn = sqlite3.connect(path)
    # A switch with a power meter and a mode. The SQL Logger writes a row when
    # a state changes; the other columns of that row are null.
    conn.execute("CREATE TABLE device_history_10 (id INTEGER PRIMARY KEY, ts TIMESTAMP, "
                 "onoffstate BOOL, watts REAL, mode TEXT)")
    rows = [
        (1, NOW - timedelta(hours=30), 1, 40.0, "auto"),             # before the window
        (2, NOW - timedelta(hours=5, minutes=30), 0, None, None),    # 06:30
        (3, NOW - timedelta(hours=4, minutes=15), None, 12.5, None),  # 07:45
        (4, NOW - timedelta(hours=3), 1, 100.0, "boost"),            # 09:00
        (5, NOW - timedelta(hours=2, minutes=40), None, 80.0, None),  # 09:20
        (6, NOW - timedelta(minutes=50), 0, 0.0, "auto"),            # 11:10
    ]
    conn.executemany("INSERT INTO device_history_10 VALUES (?,?,?,?,?)",
                     [(i, t.isoformat(sep=" "), a, b, m) for i, t, a, b, m in rows])
    # A device first heard inside the window: nothing is known before 10:00.
    conn.execute("CREATE TABLE device_history_11 (id INTEGER PRIMARY KEY, ts TIMESTAMP, "
                 "temperature REAL)")
    conn.executemany("INSERT INTO device_history_11 VALUES (?,?,?)",
                     [(1, (NOW - timedelta(hours=2)).isoformat(sep=" "), 20.0),
                      (2, (NOW - timedelta(minutes=30)).isoformat(sep=" "), 22.0)])
    conn.commit()
    conn.close()
    monkeypatch.setattr(mod, "_sql_logger_db", lambda: path)
    monkeypatch.setattr(mod, "_sql_logger_type", lambda: "sqlite")
    monkeypatch.setattr(mod, "_now_utc", lambda: NOW)
    handler = mod.PluginDevToolsHandler(data_provider=None)
    handler.mod = mod
    handler.path = path
    return handler


def _buckets(reply, col):
    """(start, {figure: value}) of each bucket given for a column."""
    entry = reply["columns"][col]
    assert entry["header"][0] == "from"
    return [(row[0][11:16], dict(zip(entry["header"][1:], row[1:]))) for row in entry["rows"]]


def test_hourly_buckets_weight_each_value_by_how_long_it_was_held(hist):
    r = hist.device_history(10, hours=6, bucket_minutes=60,
                            columns=["onoffstate", "watts", "mode"])
    assert r["success"] is True and r["bucket_count"] == 6
    watts = dict(_buckets(r, "watts"))
    assert list(watts) == ["06:00", "07:00", "08:00", "09:00", "10:00", "11:00"]
    # 40 W held from before the window until 07:45, then 12.5 W.
    assert watts["06:00"] == {"mean": 40.0, "min": 40.0, "max": 40.0, "last": 40.0, "writes": 0}
    assert watts["07:00"] == {"mean": 33.125, "min": 12.5, "max": 40.0, "last": 12.5,
                              "writes": 1}
    assert watts["09:00"] == {"mean": 86.6667, "min": 80.0, "max": 100.0, "last": 80.0,
                              "writes": 2}
    assert watts["11:00"] == {"mean": 13.3333, "min": 0.0, "max": 80.0, "last": 0.0,
                              "writes": 1}
    entry = r["columns"]["watts"]
    assert entry["header"] == ["from", "mean", "min", "max", "last", "writes"]
    assert (entry["kind"], entry["writes"]) == ("number", 4)
    # What was held when the window opened, and since when: 06:00 the day before.
    assert (entry["value_at_start"], entry["value_at_start_since"]) == (
        40.0, "2026-12-09 06:00:00")


def test_an_on_off_column_gives_the_share_of_time_on(hist):
    r = hist.device_history(10, hours=6, bucket_minutes=60, columns=["onoffstate"])
    on = dict(_buckets(r, "onoffstate"))
    assert on["06:00"] == {"mean": 0.5, "min": 0.0, "max": 1.0, "last": False, "writes": 1}
    assert on["08:00"] == {"mean": 0.0, "min": 0.0, "max": 0.0, "last": False, "writes": 0}
    assert on["10:00"] == {"mean": 1.0, "min": 1.0, "max": 1.0, "last": True, "writes": 0}
    assert on["11:00"]["mean"] == pytest.approx(10 / 60, abs=1e-4)
    assert r["columns"]["onoffstate"]["kind"] == "on_off"


def test_a_text_column_gives_its_last_value_and_writes_only(hist):
    r = hist.device_history(10, hours=6, bucket_minutes=60, columns=["mode"])
    mode = dict(_buckets(r, "mode"))
    assert r["columns"]["mode"]["header"] == ["from", "last", "writes"]
    assert mode["06:00"] == {"last": "auto", "writes": 0}
    assert mode["09:00"] == {"last": "boost", "writes": 1}
    assert mode["11:00"] == {"last": "auto", "writes": 1}


def test_time_before_a_columns_first_value_is_unknown_not_guessed(hist):
    r = hist.device_history(11, hours=6, bucket_minutes=60, columns=["temperature"])
    t = dict(_buckets(r, "temperature"))
    assert list(t) == ["10:00", "11:00"]          # buckets nothing is known about are left out
    # 20 degrees from 10:00, 22 from 11:30: the 11:00 bucket is fully known.
    assert t["10:00"] == {"mean": 20.0, "min": 20.0, "max": 20.0, "last": 20.0, "writes": 1}
    assert t["11:00"] == {"mean": 21.0, "min": 20.0, "max": 22.0, "last": 22.0, "writes": 1}
    entry = r["columns"]["temperature"]
    assert entry["value_at_start"] is None and entry["known_from"] == "2026-12-10 10:00:00"
    assert "known_share" not in entry["header"]


def test_a_partly_known_bucket_says_how_much_is_known(hist):
    r = hist.device_history(11, hours=6, bucket_minutes=180, columns=["temperature"])
    # Buckets 06:00-09:00 (nothing) and 09:00-12:00 (known from 10:00 only).
    t = dict(_buckets(r, "temperature"))
    assert "06:00" not in t
    assert t["09:00"]["known_share"] == pytest.approx(2 / 3, abs=1e-3)
    assert t["09:00"]["mean"] == pytest.approx((20 * 90 + 22 * 30) / 120, abs=1e-4)


def test_a_part_hour_window_is_cut_at_both_ends(hist, monkeypatch):
    monkeypatch.setattr(hist.mod, "_now_utc", lambda: NOW + timedelta(minutes=20))
    r = hist.device_history(10, hours=2, bucket_minutes=60, columns=["watts"])
    assert [start for start, _ in _buckets(r, "watts")] == ["10:20", "11:00", "12:00"]
    assert r["window_from"] == "2026-12-10 10:20:00" and r["window_to"] == "2026-12-10 12:20:00"


def test_daily_buckets_start_at_local_midnight(hist):
    r = hist.device_history(10, hours=48, bucket_minutes=1440, columns=["watts"])
    assert r["bucket_count"] == 3
    # The first row is from 06:00 on the 9th, so the 8th has nothing known.
    starts = [row[0] for row in r["columns"]["watts"]["rows"]]
    assert ["2026-12-08 12:00:00"] + starts == ["2026-12-08 12:00:00", "2026-12-09 00:00:00", "2026-12-10 00:00:00"]


def test_the_clock_change_makes_one_bucket_shorter_and_moves_none(london):
    from mcp_server.tools.plugin_dev_tools import history_buckets as hb
    # Clocks went forward at 01:00 GMT on 29-03-2026.
    edges = hb.bucket_edges(datetime(2026, 3, 28, 23, 0), datetime(2026, 3, 29, 4, 0), 60)
    local = [e.replace(tzinfo=timezone.utc).astimezone().strftime("%H:%M") for e in edges]
    # Local 01:00 to 02:00 never happens, so the bucket from midnight ends at
    # 02:00 BST, one hour later; every other edge stays on the hour.
    assert local == ["23:00", "00:00", "02:00", "03:00", "04:00", "05:00"]
    assert (edges[2] - edges[1]) == timedelta(hours=1)
    # Back at 02:00 BST on 25-10-2026: local 01:00 to 02:00 is two hours long.
    edges = hb.bucket_edges(datetime(2026, 10, 24, 22, 0), datetime(2026, 10, 25, 3, 0), 60)
    assert [e.strftime("%H:%M") for e in edges] == ["22:00", "23:00", "00:00", "02:00", "03:00"]


def test_only_primary_key_ranges_are_read(hist, monkeypatch):
    statements = []
    real = sqlite3.connect

    def traced(*a, **k):
        conn = real(*a, **k)
        conn.set_trace_callback(statements.append)
        return conn
    monkeypatch.setattr(sqlite3, "connect", traced)
    r = hist.device_history(10, hours=6, bucket_minutes=60, columns=["watts", "onoffstate"])
    assert r["success"] is True
    reads = [s for s in statements if s.lstrip().upper().startswith("SELECT")]
    assert reads
    for sql in reads:
        assert not re.search(r"\bts\s*(<|>|=|BETWEEN)", sql, re.I), sql


def test_a_cap_on_rows_read_is_reported_and_nothing_older_is_counted(hist, monkeypatch):
    from mcp_server.tools.plugin_dev_tools import history_buckets as hb
    monkeypatch.setattr(hb, "ROW_CAP", 2)
    r = hist.device_history(10, hours=6, bucket_minutes=60, columns=["watts"])
    assert r["truncated"] is True
    assert "newest 2 were read" in r["truncated_note"]
    w = dict(_buckets(r, "watts"))
    # Rows kept: 09:20 and 11:10. Before 09:20 nothing is counted; from it,
    # the 100 W written at 09:00 is the value carried in.
    assert list(w) == ["09:00", "10:00", "11:00"]
    assert w["09:00"]["known_share"] == pytest.approx(40 / 60, abs=1e-3)
    assert w["09:00"]["mean"] == 80.0


def test_a_slow_read_is_stopped_and_says_so(hist, monkeypatch):
    monkeypatch.setattr(hist.mod, "_SUMMARY_TIME_BUDGET", -1.0)
    monkeypatch.setattr(hist.mod, "_SUMMARY_PROGRESS_STEPS", 1)
    r = hist.device_history(10, hours=6, bucket_minutes=60, columns=["watts"])
    assert r["success"] is False and "took longer" in r["error"]


@pytest.mark.parametrize("given,why", [
    (7, "must be one of"), (0, "must be one of"), (-60, "must be one of"),
    (True, "must be one of"), ("hour", "must be one of"), (float("nan"), "must be one of"),
    (60.5, "must be one of"),
])
def test_a_bucket_length_that_does_not_divide_a_day_is_refused(hist, given, why):
    r = hist.device_history(10, bucket_minutes=given, columns=["watts"])
    assert r["success"] is False and why in r["error"]


def test_too_many_buckets_are_refused_before_any_read(hist, monkeypatch):
    monkeypatch.setattr(sqlite3, "connect",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("read")))
    r = hist.device_history(10, hours=744, bucket_minutes=5, columns=["watts"])
    assert r["success"] is False and "up to 8929 buckets" in r["error"]


@pytest.mark.parametrize("hours,minutes,ok", [(498, 60, True), (499, 60, False),
                                              (41, 5, True), (42, 5, False)])
def test_the_bucket_cap_counts_the_extra_bucket_an_unaligned_start_makes(hist, monkeypatch,
                                                                         hours, minutes, ok):
    monkeypatch.setattr(hist.mod, "_now_utc", lambda: NOW + timedelta(minutes=20))
    r = hist.device_history(10, hours=hours, bucket_minutes=minutes, columns=["watts"])
    assert r["success"] is ok, r.get("error")
    if ok:
        assert r["bucket_count"] <= 500


def test_too_many_figures_are_refused(hist):
    r = hist.device_history(10, hours=100, bucket_minutes=20, columns=["watts", "onoffstate",
                                                                       "mode"])
    # 301 buckets times three columns is 903 figures: allowed.
    assert r["success"] is True
    conn = sqlite3.connect(hist.path)
    conn.execute("CREATE TABLE device_history_13 (id INTEGER PRIMARY KEY, ts TIMESTAMP, "
                 + ", ".join(f"c{i} REAL" for i in range(6)) + ")")
    conn.commit()
    conn.close()
    r = hist.device_history(13, hours=100, bucket_minutes=20,
                            columns=[f"c{i}" for i in range(6)])
    assert r["success"] is False and "1806 figures" in r["error"]


def test_buckets_need_named_columns_and_at_most_six(hist):
    r = hist.device_history(10, bucket_minutes=60)
    assert r["success"] is False and "onoffstate, watts, mode" in r["error"]
    r = hist.device_history(10, bucket_minutes=60, columns=["ts"])
    assert r["success"] is False and "no state column" in r["error"]
    r = hist.device_history(10, bucket_minutes=60, columns=["nope"])
    assert r["success"] is False and "nope" in r["error"]


def test_seven_columns_are_refused(hist):
    conn = sqlite3.connect(hist.path)
    conn.execute("CREATE TABLE device_history_12 (id INTEGER PRIMARY KEY, ts TIMESTAMP, "
                 + ", ".join(f"c{i} REAL" for i in range(7)) + ")")
    conn.commit()
    conn.close()
    r = hist.device_history(12, bucket_minutes=60, columns=[f"c{i}" for i in range(7)])
    assert r["success"] is False and "at most 6 columns" in r["error"]


@pytest.mark.parametrize("kwargs", [
    {"summary": True, "bucket_minutes": 60},
    {"summary": True, "list_columns": True},
    {"bucket_minutes": 60, "list_columns": True},
])
def test_two_reply_shapes_at_once_are_refused(hist, kwargs):
    r = hist.device_history(10, columns=["watts"], **kwargs)
    assert r["success"] is False and "one at a time" in r["error"]


def test_list_columns_gives_each_column_and_its_kind_without_rows(hist, monkeypatch):
    statements = []
    real = sqlite3.connect

    def traced(*a, **k):
        conn = real(*a, **k)
        conn.set_trace_callback(statements.append)
        return conn
    monkeypatch.setattr(sqlite3, "connect", traced)
    r = hist.device_history(10, list_columns=True)
    assert r["success"] is True and r["column_count"] == 3
    assert r["columns"] == [{"name": "onoffstate", "kind": "on_off"},
                            {"name": "watts", "kind": "number"},
                            {"name": "mode", "kind": "text"}]
    assert not any("device_history_10 WHERE" in s or "FROM device_history_10" in s
                   for s in statements)


def test_columns_question_mark_lists_the_columns_through_the_tool(tmp_path):
    from unittest.mock import MagicMock
    from conftest import call_tool
    ctx = MagicMock()
    call_tool(ctx, "device_history", device_id=10, columns="?")
    args, kwargs = ctx.plugin_dev_tools_handler.device_history.call_args
    assert kwargs["list_columns"] is True and kwargs["columns"] is None
    call_tool(ctx, "device_history", device_id=10, columns=["?"])
    assert ctx.plugin_dev_tools_handler.device_history.call_args[1]["list_columns"] is True


def test_after_a_cap_each_column_carries_its_value_from_just_before_the_rows_kept(hist,
                                                                                  monkeypatch):
    from mcp_server.tools.plugin_dev_tools import history_buckets as hb
    monkeypatch.setattr(hb, "ROW_CAP", 2)
    r = hist.device_history(10, hours=6, bucket_minutes=60,
                            columns=["watts", "onoffstate", "mode"])
    # Rows kept: 09:20 and 11:10. The switch was last written at 09:00 (on),
    # the row just before them, so from 09:20 it is on, not the 06:30 'off'.
    on = dict(_buckets(r, "onoffstate"))
    assert on["09:00"]["mean"] == 1.0 and on["09:00"]["last"] is True
    # The mode was set to boost by that same row; before the window it was auto.
    assert dict(_buckets(r, "mode"))["09:00"]["last"] == "boost"
    # Carried in at 09:20, not at the window's 06:00 start.
    assert r["columns"]["onoffstate"]["value_at_start"] is None
    assert r["columns"]["onoffstate"]["known_from"] == "2026-12-10 09:20:00"



def test_text_that_reads_true_or_false_is_not_averaged(london):
    from mcp_server.tools.plugin_dev_tools import history_buckets as hb
    assert hb.column_kind(None, ["true", "false"]) == "text"
    assert hb.column_kind(None, ["1.5", 2]) == "number"
    assert hb.column_kind("TEXT", ["1.5", "2"]) == "number"   # a String state holding numbers
    assert hb.column_kind("TEXT", ["1.5", "high"]) == "text"
    assert hb.column_kind("TEXT", ["1.5", "1_000"]) == "text"      # a code, not a thousand
    assert hb.column_kind("TEXT", ["", " "]) == "text" and hb.column_kind("TEXT", []) == "text"
    assert hb.column_kind(None, [float("nan"), 3.0]) == "number"   # a NaN does not demote it
    assert hb.declared_kind("interval") == "text" and hb.declared_kind("point") == "text"
    assert hb.declared_kind("double precision") == "number"
    assert hb.declared_kind("") == "unknown"
    assert hb.column_kind("REAL", [1.5, None]) == "number"
    assert hb.column_kind("boolean", [True]) == "on_off"
    assert hb.column_kind("TIMESTAMP", ["2026-12-10"]) == "text"


def test_a_value_that_is_not_a_finite_number_is_never_a_figure(london):
    from mcp_server.tools.plugin_dev_tools import history_buckets as hb
    for value in (float("nan"), float("inf"), "nan", "-inf", "1_000", ""):
        assert hb.as_number(value) is None, value
    start, end = datetime(2026, 12, 10, 10), datetime(2026, 12, 10, 12)
    reply = hb.build_reply("t", 1, 2, False, 60, ["x"], {"x": "double precision"},
                           [(datetime(2026, 12, 10, 10, 30), {"x": float("nan")}),
                            (datetime(2026, 12, 10, 11, 0), {"x": 4.0})],
                           {"x": (datetime(2026, 12, 9), 2.0)}, start, end, False)
    first = _buckets(reply, "x")[0][1]
    assert reply["columns"]["x"]["not_counted"] == 1
    assert first["min"] == 2.0 and first["max"] == 2.0 and first["mean"] == 2.0
    assert first["known_share"] == 0.5                       # the NaN half is unknown
    import json
    json.dumps(reply, allow_nan=False)


def test_the_bucket_count_bound_holds_across_the_spring_clock_change(london):
    from mcp_server.tools.plugin_dev_tools import history_buckets as hb
    day = datetime(2026, 3, 28, 12, 0)                   # UTC
    for minutes, hours in ((120, 6), (180, 12), (240, 24), (1440, 48), (60, 30), (30, 10)):
        for step in range(0, 48 * 60, 5):
            end = day + timedelta(minutes=step)
            edges = hb.bucket_edges(end - timedelta(hours=hours), end, minutes)
            assert len(edges) - 1 <= hb.bucket_count_at_most(hours, minutes), (minutes, end)


def test_the_bucket_count_bound_holds_where_the_clocks_move_by_half_an_hour(monkeypatch):
    from mcp_server.tools.plugin_dev_tools import history_buckets as hb
    monkeypatch.setenv("TZ", "Australia/Lord_Howe")
    _time.tzset()
    try:
        day = datetime(2026, 10, 3, 6, 0)            # UTC; forward half an hour at 15:30
        most = 0
        for minutes, hours in ((60, 3), (120, 6), (30, 3)):
            for step in range(0, 24 * 60, 5):
                end = day + timedelta(minutes=step)
                count = len(hb.bucket_edges(end - timedelta(hours=hours), end, minutes)) - 1
                assert count <= hb.bucket_count_at_most(hours, minutes), (minutes, end)
                if minutes == 60:
                    most = max(most, count)
        assert most == 5, "three hours really can be cut into five one-hour buckets there"
    finally:
        monkeypatch.undo()
        _time.tzset()


def _table(hist, number, declared, rows):
    """Another device's table: one column, rows of (how long ago, value)."""
    conn = sqlite3.connect(hist.path)
    conn.execute(f"CREATE TABLE device_history_{number} (id INTEGER PRIMARY KEY, "
                 f"ts TIMESTAMP, reading {declared})")
    conn.executemany(f"INSERT INTO device_history_{number} VALUES (?,?,?)",
                     [(i, (NOW - ago).isoformat(sep=" "), value)
                      for i, (ago, value) in enumerate(rows, 1)])
    conn.commit()
    conn.close()


@pytest.mark.parametrize("word,state", [("false", False), ("0", False), ("true", True)])
def test_an_on_off_column_stored_as_words_ends_as_the_word_says(hist, word, state):
    _table(hist, 12, "BOOL", [(timedelta(hours=2), word)])
    r = hist.device_history(12, hours=6, bucket_minutes=60, columns=["reading"])
    assert dict(_buckets(r, "reading"))["11:00"]["last"] is state


def test_a_reading_not_written_in_the_window_keeps_its_kind_from_before_it(hist):
    _table(hist, 13, "TEXT", [(timedelta(hours=30), "12.5")])
    r = hist.device_history(13, hours=6, bucket_minutes=60, columns=["reading"])
    entry = r["columns"]["reading"]
    assert entry["kind"] == "number", entry
    assert dict(_buckets(r, "reading"))["11:00"]["mean"] == 12.5
