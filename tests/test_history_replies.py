#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_history_replies.py
# Description: What device_history and variable_history say: the window asked
#              for, rows as a table, what each state held before the window,
#              buckets as tables, figures that are figures, and a reply that is
#              never too long to read. Each is asked of both databases, and the
#              two must answer alike.
# Author:      CliveS & Claude Opus 5.6
# Date:        22-12-2026
# Version:     1.0

import json
import os
import re
import sqlite3
import time
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from conftest import dispatch_tool
from pg_over_sqlite import PgOverSqlite, copy_in_zone

NOW = datetime(2026, 12, 10, 12, 0, 0)      # naive UTC; London is on GMT in December
LONDON = "Europe/London"
BOTH = pytest.mark.parametrize("database", ["sqlite", "postgresql"])


@pytest.fixture(autouse=True)
def london(monkeypatch):
    monkeypatch.setenv("TZ", LONDON)
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


@pytest.fixture()
def world(tmp_path, monkeypatch):
    from mcp_server.tools.plugin_dev_tools import plugin_dev_tools_handler as mod

    path = str(tmp_path / "history.sqlite")
    w = SimpleNamespace(mod=mod, path=path, handler=mod.PluginDevToolsHandler(data_provider=None),
                        tmp=tmp_path)
    monkeypatch.setattr(mod, "_sql_logger_db", lambda: path)
    monkeypatch.setattr(mod, "_now_utc", lambda: NOW)

    def table(name, columns, rows):
        """rows are (hours ago, *values) oldest first; ids start at 1."""
        conn = sqlite3.connect(path)
        conn.execute(f"CREATE TABLE {name} (id INTEGER PRIMARY KEY, ts TIMESTAMP, {columns})")
        marks = ",".join("?" * (columns.count(",") + 3))
        conn.executemany(f"INSERT INTO {name} VALUES ({marks})", [
            (i, (NOW - timedelta(hours=r[0]) if isinstance(r[0], (int, float)) else r[0])
             .isoformat(sep=" "), *r[1:]) for i, r in enumerate(rows, start=1)])
        conn.commit()
        conn.close()

    def use(database):
        monkeypatch.setattr(mod, "_sql_logger_type", lambda: database)
        if database == "postgresql":
            there = copy_in_zone(path, str(tmp_path / "pg.sqlite"), LONDON)
            monkeypatch.setattr(mod, "_pg_connect", lambda: mod._pgh.PostgresHistory(
                PgOverSqlite(there, LONDON), "test"))

    def ask(database, tool, **args):
        use(database)
        provider = SimpleNamespace(get_all_variables=lambda: [])
        return dispatch_tool(tmp_path, tool, args, plugin_dev_tools_handler=w.handler,
                             data_provider=provider)

    w.table, w.use, w.ask = table, use, ask
    return w


@pytest.fixture()
def meter(world):
    world.table("device_history_7", "watts REAL, mode TEXT, onoffstate BOOL, never REAL", [
        (50, 5.0, "auto", 1, None),
        (30, None, "boost", None, None),
        (10, 20.0, None, 0, None),
        (6, None, "auto", None, None),
        (3, 40.0, None, None, None),
    ])
    return world


# ── The window ──────────────────────────────────────────────────────────────

@BOTH
@pytest.mark.parametrize("args,starts,ends,watts", [
    ({"hours": 12}, "2026-12-10 00:00:00", "2026-12-10 12:00:00", [40.0, 20.0]),
    ({"hours": 5, "before": "2026-12-10 05:00"}, "2026-12-10 00:00:00", "2026-12-10 05:00:00",
     [20.0]),
    ({"after": "2026-12-08T00:00"}, "2026-12-08 00:00:00", "2026-12-10 12:00:00",
     [40.0, 20.0, 5.0]),
    ({"after": "03:00"}, "2026-12-10 03:00:00", "2026-12-10 12:00:00", [40.0]),
    ({"after": "2026-12-08 09:00", "before": "2026-12-09 09:00", "hours": 1},
     "2026-12-08 09:00:00", "2026-12-09 09:00:00", [5.0]),
    # A row written at the very start is in; one at the very end is not.
    ({"after": "2026-12-10 02:00", "before": "2026-12-10 09:00"}, "2026-12-10 02:00:00",
     "2026-12-10 09:00:00", [20.0]),
    # A window that opens at the very moment of the table's first row holds it.
    ({"after": "2026-12-08 10:00", "before": "2026-12-08 11:00"}, "2026-12-08 10:00:00",
     "2026-12-08 11:00:00", [5.0]),
    ({"hours": 3.5}, "2026-12-10 08:30:00", "2026-12-10 12:00:00", [40.0]),
])
def test_the_window_is_the_one_asked_for(meter, database, args, starts, ends, watts):
    out = meter.ask(database, "device_history", device_id=7, columns=["watts"], **args)
    assert out["success"] is True, out
    assert (out["window_from"], out["window_to"]) == (starts, ends)
    assert [row[1] for row in out["rows"]] == watts


@pytest.mark.parametrize("tool,which", [("device_history", {"device_id": 7}),
                                        ("variable_history", {"variable": 7})])
@pytest.mark.parametrize("args,words", [
    ({"after": "13:00"}, "in the future"),
    ({"before": "2027-01-01 00:00"}, "in the future"),
    ({"after": "09:00", "before": "08:00"}, "not earlier"),
    ({"after": "09:00", "before": "09:00"}, "not earlier"),
    ({"after": "yesterday"}, "not understood"),
    ({"before": 1234567}, "before"),
])
def test_a_window_that_makes_no_sense_is_refused_in_plain_words(meter, tool, which, args, words):
    out = meter.ask("sqlite", tool, **which, **args)
    assert out["success"] is False and words in out["error"], out


def test_a_part_of_an_hour_is_not_read_as_none(meter):
    out = meter.ask("sqlite", "device_history", device_id=7, hours=0.5)
    assert out["hours"] == 0.5 and out["window_from"] == "2026-12-10 11:30:00"
    assert "window_note" not in out


@BOTH
def test_a_window_past_the_limit_keeps_its_newest_part_and_says_so(meter, database):
    out = meter.ask(database, "device_history", device_id=7, columns=["watts"],
                    after="2026-01-01 00:00", before="2026-12-10 05:00")
    assert out["hours"] == 744 and out["hours_capped"] is True
    assert out["window_from"] == "2026-11-09 05:00:00"
    assert "before='2026-11-09 05:00:01'" in out["hours_note"]


def test_a_summary_and_buckets_take_the_same_window(meter):
    args = {"device_id": 7, "after": "2026-12-08 00:00", "before": "2026-12-10 03:00"}
    out = meter.ask("sqlite", "device_history", summary=True, **args)
    assert out["row_count"] == 3 and out["columns"]["watts"]["max"] == 20.0
    out = meter.ask("sqlite", "device_history", bucket_minutes=1440, columns=["watts"], **args)
    # 5 W until 02:00, then 20 W for the last hour of the three.
    assert out["columns"]["watts"]["rows"][-1][:6] == [
        "2026-12-10 00:00:00", 10.0, 5.0, 20.0, 20.0, 1]


@BOTH
def test_a_variables_window_can_be_chosen_too(world, database):
    world.table("variable_history_5", "value TEXT", [(40, "a"), (20, "b"), (2, "c")])
    out = world.ask(database, "variable_history", variable=5, after="2026-12-09 10:00",
                    before="2026-12-10 09:00")
    assert [r["value"] for r in out["rows"]] == ["b"] and out["value_before"]["value"] == "a"
    out = world.ask(database, "variable_history", variable=5, after="2026-12-09 12:00",
                    before="2026-12-10 12:00", summary=True)
    held = {v["value"]: v["seconds_held"] for v in out["values"]}
    assert held == {"a": 4 * 3600, "b": 18 * 3600, "c": 2 * 3600}


# ── Rows as a table, and the value before ───────────────────────────────────

@BOTH
def test_named_columns_come_as_a_table_without_empty_rows(meter, database):
    out = meter.ask(database, "device_history", device_id=7, hours=24,
                    columns=["watts", "onoffstate"])
    assert out["columns"] == ["ts", "watts", "onoffstate"]
    assert out["rows"] == [["2026-12-10 09:00:00", 40.0, None],
                           ["2026-12-10 02:00:00", 20.0, False]]
    assert out["row_count"] == 2
    assert out["value_before"] == {
        "watts": {"value": 5.0, "ts": "2026-12-08 10:00:00"},
        "onoffstate": {"value": True, "ts": "2026-12-08 10:00:00"}}


@BOTH
def test_limit_counts_only_rows_that_carry_a_named_value(meter, database):
    out = meter.ask(database, "device_history", device_id=7, hours=72, columns=["mode"], limit=2)
    assert [r[1] for r in out["rows"]] == ["auto", "boost"]
    assert out["truncated"] is True and out["ts_oldest"] == "2026-12-09 06:00:00"
    # The note's own suggestion picks up exactly where this reply stopped.
    again = re.search(r"before='([^']+)'", out["note"]).group(1)
    out = meter.ask(database, "device_history", device_id=7, hours=72, columns=["mode"],
                    before=again)
    assert [r[1] for r in out["rows"]] == ["auto"]


@BOTH
def test_without_named_columns_each_row_holds_what_it_wrote(meter, database):
    out = meter.ask(database, "device_history", device_id=7, hours=7)
    assert out["rows"] == [{"ts": "2026-12-10 09:00:00", "watts": 40.0},
                           {"ts": "2026-12-10 06:00:00", "mode": "auto"}]


@BOTH
@pytest.mark.parametrize("mode", [{}, {"summary": True}])
def test_a_quiet_window_gives_the_value_that_probably_held(meter, database, mode):
    out = meter.ask(database, "device_history", device_id=7, hours=1,
                    columns=["watts", "never"], **mode)
    assert out["success"] is True and out["row_count"] == 0
    assert out["value_before"]["watts"] == {"value": 40.0, "ts": "2026-12-10 09:00:00"}
    assert out["value_before"]["never"] is None
    said = out.get("note", "") + out.get("held_note", "")
    assert "Nothing was written" in said and "probably held" in said and "watts 40.0" in said
    assert "Nothing is on record before the window for never" in out["value_before_note"]
    assert "no data" not in repr(out).lower()


@BOTH
def test_a_quiet_window_without_named_columns_gives_the_last_row(meter, database):
    out = meter.ask(database, "device_history", device_id=7, hours=1)
    assert out["rows"] == []
    assert out["last_row_before"] == {"ts": "2026-12-10 09:00:00", "watts": 40.0}
    assert "probably held" in out["note"]


def test_the_value_before_is_found_far_back_in_steps_on_the_key(world, monkeypatch):
    rows = [(700 - i * 0.1, 1.0 if i == 0 else None, "x") for i in range(2000)]
    world.table("device_history_8", "watts REAL, mode TEXT", rows)
    monkeypatch.setattr(world.mod._hb, "LOOKBACK_STEP", 100)
    statements = []
    real = sqlite3.connect

    def traced(*a, **k):
        conn = real(*a, **k)
        conn.set_trace_callback(statements.append)
        return conn
    monkeypatch.setattr(sqlite3, "connect", traced)
    out = world.ask("sqlite", "device_history", device_id=8, hours=1, columns=["watts"])
    assert out["value_before"]["watts"]["value"] == 1.0
    looks = [s for s in statements if '"watts" IS NOT NULL' in s]
    assert len(looks) > 10
    conn = real(world.path)
    for sql in looks:
        plan = " ".join(r[-1] for r in conn.execute("EXPLAIN QUERY PLAN " + sql))
        assert "SEARCH device_history_8 USING INTEGER PRIMARY KEY" in plan, (sql, plan)
    conn.close()


@BOTH
def test_a_look_back_that_runs_out_of_time_says_so_and_keeps_the_rows(meter, database,
                                                                      monkeypatch):
    hb = meter.mod._hb
    monkeypatch.setattr(hb, "walk_back", lambda find, names, below, lowest: ({}, list(names)))
    out = meter.ask(database, "device_history", device_id=7, hours=4, columns=["watts"])
    assert out["row_count"] == 1 and out["value_before"] == {"watts": None}
    assert "ran out of time" in out["value_before_note"]
    out = meter.ask(database, "device_history", device_id=7, hours=4, columns=["watts", "mode"],
                    bucket_minutes=60)
    assert "ran out of time" in out["columns"]["mode"]["note"]
    assert "ran out of time" in out["columns"]["watts"]["value_at_start_note"]


def test_walking_back_stops_at_the_budget_and_names_what_is_left():
    from mcp_server.tools.plugin_dev_tools import history_buckets as hb
    asked = []

    def find(wanted, low, high):
        asked.append((list(wanted), low, high))
        if len(asked) == 2:
            raise hb.BudgetExceeded()
        return (60_000, "then", 1.5, None)
    found, left = hb.walk_back(find, ["a", "b"], 100_000, 1)
    assert found == {"a": ("then", 1.5)} and left == ["b"]
    assert asked == [(["a", "b"], 50_000, 100_000), (["b"], 10_000, 60_000)]


# ── Columns kept from before a type change ──────────────────────────────────

@BOTH
def test_an_old_copy_of_a_column_is_not_offered_as_a_state(world, database):
    old = "level_1765000000000"
    world.table("device_history_9", f"level REAL, {old} TEXT, serial_1234567890123 TEXT",
                [(100, None, "low", None), (2, 5.0, None, "s")])
    out = world.ask(database, "device_history", device_id=9, list_columns=True)
    assert [c["name"] for c in out["columns"]] == ["level", "serial_1234567890123"]
    assert out["column_count"] == 2 and out["old_copies"] == [old]
    out = world.ask(database, "device_history", device_id=9, summary=True)
    assert out["never_written"] == []
    out = world.ask(database, "device_history", device_id=9, columns=["nope"])
    assert old not in out["error"] and "level" in out["error"]
    # Named, it can still be read.
    out = world.ask(database, "device_history", device_id=9, hours=120, columns=[old])
    assert out["rows"] == [["2026-12-06 08:00:00", "low"]]


# ── Buckets ─────────────────────────────────────────────────────────────────

@BOTH
def test_a_column_that_never_held_a_value_is_one_line(meter, database):
    out = meter.ask(database, "device_history", device_id=7, hours=6, bucket_minutes=60,
                    columns=["watts", "never"])
    never = out["columns"]["never"]
    assert set(never) == {"kind", "note"} and "none on record before it" in never["note"]
    assert len(out["columns"]["watts"]["rows"]) == 6


@BOTH
def test_a_text_column_of_numbers_with_blanks_is_still_numbers(world, database):
    world.table("device_history_9", "power TEXT, mode TEXT",
                [(5, "", "on"), (4, "8", "1"), (3, " ", None), (2, "12", None)])
    out = world.ask(database, "device_history", device_id=9, hours=6, bucket_minutes=360,
                    columns=["power", "mode"])
    power = out["columns"]["power"]
    assert power["kind"] == "number" and power["not_counted"] == 2
    row = dict(zip(power["header"], power["rows"][0]))
    # 8 for one hour and 12 for two; the blank hours are not counted as nothing.
    assert row["mean"] == pytest.approx(32 / 3, abs=1e-3) and (row["min"], row["max"]) == (8, 12)
    assert row["known_share"] == 0.5
    assert out["columns"]["mode"]["kind"] == "text"


@BOTH
def test_a_small_mean_is_not_rounded_to_nothing(world, database):
    world.table("device_history_9", "flow REAL", [(5, 0.00001234), (1, 0.00001234)])
    out = world.ask(database, "device_history", device_id=9, hours=4, bucket_minutes=240,
                    columns=["flow"])
    assert out["columns"]["flow"]["rows"][0][1] == pytest.approx(0.00001234)
    world.table("variable_history_5", "value TEXT", [(30, "0.000012"), (1, "0.000012")])
    out = world.ask(database, "variable_history", variable=5, summary=True)
    assert out["numeric"]["time_weighted_mean"] == pytest.approx(0.000012)


@BOTH
def test_rows_written_after_the_clock_went_back_keep_their_order(world, database):
    # The clock was two hours fast, then put right: ids are the true order.
    world.table("device_history_9", "watts REAL", [(5, 10.0), (1, 20.0), (3, 30.0), (2, 40.0)])
    out = world.ask(database, "device_history", device_id=9, hours=6, bucket_minutes=360,
                    columns=["watts"])
    watts = out["columns"]["watts"]
    row = dict(zip(watts["header"], watts["rows"][0]))
    assert row["last"] == 40.0, "the last row written is the value now"
    assert row["mean"] == pytest.approx((10 * 2 + 30 * 1 + 40 * 2) / 5)
    assert "put back" in out["clock_note"]
    world.table("variable_history_5", "value TEXT", [(30, "z"), (1, "a"), (3, "b"), (2, "c")])
    out = world.ask(database, "variable_history", variable=5, summary=True)
    held = {v["value"]: v["seconds_held"] for v in out["values"]}
    assert held == {"z": 21 * 3600, "a": 0, "b": 3600, "c": 2 * 3600}
    assert "put back" in out["clock_note"]


@BOTH
def test_a_last_row_stamped_in_the_future_is_the_value_now(world, database):
    # The clock was an hour fast when it was written and has been put right.
    world.table("device_history_9", "watts REAL", [(5, 10.0), (-1, 20.0)])
    out = world.ask(database, "device_history", device_id=9, hours=4, bucket_minutes=240,
                    columns=["watts"])
    watts = out["columns"]["watts"]
    assert dict(zip(watts["header"], watts["rows"][0])) == {
        "from": "2026-12-10 08:00:00", "mean": 10.0, "min": 10.0, "max": 20.0, "last": 20.0,
        "writes": 1}
    assert "put back" in out["clock_note"]


# ── The hour the clocks repeat, in a database that keeps local time ─────────

def test_postgresql_puts_the_repeated_hour_in_the_order_it_happened(world, monkeypatch):
    # The clocks went back at 01:00 UTC on 25-10-2026. A row every 20 minutes.
    first = datetime(2026, 10, 24, 23, 10)
    rows = [(first + timedelta(minutes=20 * i), float(i)) for i in range(12)]
    world.table("device_history_9", "watts REAL", rows)
    monkeypatch.setattr(world.mod, "_now_utc", lambda: datetime(2026, 10, 25, 4, 0))
    replies = {}
    for database in ("sqlite", "postgresql"):
        replies[database] = [
            world.ask(database, "device_history", device_id=9, hours=6, columns=["watts"]),
            world.ask(database, "device_history", device_id=9, hours=6, columns=["watts"],
                      bucket_minutes=30),
            # Windows that open inside the first and the second pass of the hour.
            world.ask(database, "device_history", device_id=9, hours=3.7, columns=["watts"]),
            world.ask(database, "device_history", device_id=9, hours=2.5, columns=["watts"])]
    for lite, pg in zip(replies["sqlite"], replies["postgresql"]):
        assert "went back" in pg["clock_note"]
        assert pg.get("rows") == lite.get("rows") and pg["columns"] == lite["columns"]
        assert pg["value_before"] == lite["value_before"] if "value_before" in lite else True
    assert [r[1] for r in replies["postgresql"][3]["rows"]] == [11.0, 10.0, 9.0, 8.0, 7.0]


def test_only_times_inside_the_repeated_hour_are_moved():
    from mcp_server.tools.plugin_dev_tools.history_postgres import PostgresHistory
    pg = PostgresHistory(None, "test")
    change, hour = datetime(2026, 10, 25, 1, 0), timedelta(hours=1)
    pg._repeats = [(change, hour)]
    newest_first = [change + timedelta(minutes=5), change + timedelta(minutes=50),
                    None, change - timedelta(minutes=30)]
    assert pg._first_pass(newest_first, change + hour) == [
        newest_first[0], change - timedelta(minutes=10), None, newest_first[3]]
    # Out of order for another reason (the clock was put right): left alone.
    odd = [datetime(2026, 10, 24, 20, 0), datetime(2026, 10, 24, 22, 0)]
    assert pg._first_pass(odd, change + hour) == odd


def test_postgresql_says_nothing_of_the_clocks_on_an_ordinary_day(meter):
    out = meter.ask("postgresql", "device_history", device_id=7, columns=["watts"])
    assert "clock_note" not in out


# ── Summary figures ─────────────────────────────────────────────────────────

@BOTH
def test_numbers_held_as_text_are_compared_by_size(world, database):
    world.table("device_history_9", "power TEXT, blanky TEXT, mode TEXT, mixed TEXT",
                [(5, "9.5", "", "auto", "7"), (4, "100", "-3", "boost", "high"),
                 (3, "20", "11", " ", "10")])
    out = world.ask(database, "device_history", device_id=9, summary=True)
    cols = out["columns"]
    assert cols["power"] == {"rows_with_value": 3, "min": 9.5, "max": 100.0}
    assert cols["blanky"] == {"rows_with_value": 3, "min": -3.0, "max": 11.0, "not_counted": 1}
    assert cols["mode"] == {"rows_with_value": 3, "min": "auto", "max": "boost", "order": "text"}
    assert cols["mixed"]["order"] == "text"
    assert "alphabetical" in out["note"] and "not_counted" in out["note"]


@BOTH
def test_text_between_two_numbers_is_not_missed(world, database):
    # By alphabet the ends are "1" and "9", so only reading each value finds "5a".
    world.table("device_history_9", "x TEXT", [(3, "1"), (2, "5a"), (1, "9")])
    out = world.ask(database, "device_history", device_id=9, summary=True)
    assert out["columns"]["x"] == {"rows_with_value": 3, "min": "1", "max": "9", "order": "text"}


def test_a_number_column_with_a_word_in_it_keeps_its_figures(world):
    # SQLite lets a REAL column hold text, and sorts text above every number.
    world.table("device_history_9", "watts REAL", [(3, 5.0), (2, "unavailable"), (1, 7.0)])
    out = world.ask("sqlite", "device_history", device_id=9, summary=True)
    assert out["columns"]["watts"] == {"rows_with_value": 3, "min": 5.0, "max": 7.0,
                                       "not_counted": 1}


@BOTH
def test_a_variable_with_blanks_and_nan_still_gives_its_figures(world, database):
    world.table("variable_history_5", "value TEXT",
                [(30, "10"), (18, "nan"), (12, ""), (6, "20")])
    out = world.ask(database, "variable_history", variable=5, summary=True)
    numbers = out["numeric"]
    # 10 for six hours, nothing for twelve, 20 for six.
    assert (numbers["min"], numbers["max"], numbers["time_weighted_mean"]) == (10.0, 20.0, 15.0)
    assert numbers["not_counted"] == 2 and numbers["not_counted_seconds"] == 12 * 3600
    world.table("variable_history_6", "value TEXT", [(30, "true"), (6, "false")])
    assert "numeric" not in world.ask(database, "variable_history", variable=6, summary=True)
    world.table("variable_history_7", "value TEXT", [(30, "10"), (6, "high")])
    out = world.ask(database, "variable_history", variable=7, summary=True, limit=99_999)
    assert "numeric" not in out
    assert "window_note" not in out, "limit is not used with summary, so it is not remarked on"


@BOTH
@pytest.mark.parametrize("summary", [False, True])
def test_a_variable_with_no_record_gives_its_value_now(world, database, summary, monkeypatch):
    world.table("variable_history_5", "value TEXT", [])
    monkeypatch.setattr(world.mod.indigo, "variables", {5: SimpleNamespace(value="on")},
                        raising=False)
    out = world.ask(database, "variable_history", variable=5, summary=summary)
    assert out["current_value"] == "on" and out["value_before"] is None
    assert "no change on record" in out["note"] and "probably" in out["note"]
    monkeypatch.setattr(world.mod.indigo, "variables", {}, raising=False)
    out = world.ask(database, "variable_history", variable=5, summary=summary)
    assert out["success"] is True and "current_value" not in out


@BOTH
def test_a_variable_first_recorded_after_the_window_says_so(world, database):
    world.table("variable_history_5", "value TEXT", [(2, "on")])
    out = world.ask(database, "variable_history", variable=5, before="2026-12-10 08:00")
    assert out["rows"] == [] and "2026-12-10 10:00:00, after this window" in out["note"]
    assert "current_value" not in out


# ── Never too long to read ──────────────────────────────────────────────────

def _size(reply):
    from mcp_server.common.json_encoder import IndigoJSONEncoder
    return len(json.dumps(reply, cls=IndigoJSONEncoder, separators=(",", ":")))


@pytest.fixture()
def long(world):
    world.table("device_history_9", "a TEXT, b REAL, big TEXT",
                [((6000 - i) / 60, f"value number {i}", i * 1.5, None) for i in range(6000)])
    world.table("variable_history_5", "value TEXT",
                [((6000 - i) / 60, f"some text {i}") for i in range(6000)])
    return world


@BOTH
@pytest.mark.parametrize("tool,args", [
    ("device_history", {"device_id": 9, "columns": ["a", "b"]}),
    ("device_history", {"device_id": 9}),
    ("variable_history", {"variable": 5}),
])
def test_a_long_reply_keeps_its_newest_rows_and_says_what_to_ask(long, database, tool, args):
    out = long.ask(database, tool, hours=200, limit=5000, **args)
    assert _size(out) <= 40_000 and _size(out) > 30_000
    assert list(out)[0] == "cut" and out["truncated"] is True
    assert out["row_count"] == len(out["rows"]) < 5000
    newest, oldest = out["rows"][0], out["rows"][-1]
    ts = (lambda r: r["ts"]) if isinstance(newest, dict) else (lambda r: r[0])
    assert ts(newest) == "2026-12-10 11:59:00" and ts(oldest) == out["ts_oldest"]
    again = re.search(r"before='([^']+)'", out["cut"]).group(1)
    more = long.ask(database, tool, hours=200, limit=5000, before=again, **args)
    after = datetime.fromisoformat(ts(oldest)) - timedelta(minutes=1)
    assert ts(more["rows"][0]) == str(after), "nothing is missed between the two"


@BOTH
def test_long_buckets_lose_the_oldest_from_every_column(long, database):
    out = long.ask(database, "device_history", device_id=9, hours=100, bucket_minutes=15,
                   columns=["a", "b"])
    assert _size(out) <= 40_000 and list(out)[0] == "cut"
    a, b = out["columns"]["a"]["rows"], out["columns"]["b"]["rows"]
    assert len(a) == len(b) < 400 and a[0][0] == b[0][0] and a[-1][0] == "2026-12-10 11:45:00"
    assert "larger bucket_minutes" in out["cut"] and f"before='{a[0][0]}'" in out["cut"]


@BOTH
@pytest.mark.parametrize("args", [{"columns": ["page"]}, {}, {"summary": True},
                                  {"bucket_minutes": 1440, "columns": ["page"]}])
def test_one_huge_value_is_cut_short_not_sent(world, database, args):
    world.table("device_history_9", "page TEXT", [(30, "y" * 90_000), (2, "x" * 90_000)])
    out = world.ask(database, "device_history", device_id=9, **args)
    assert out["success"] is True and _size(out) <= 40_000
    assert "90,000 characters in all" in repr(out) and list(out)[0] == "cut"


def test_a_summary_of_very_many_columns_fits(world):
    names = [f"state_with_a_name_that_is_rather_longer_than_most_{i}" for i in range(600)]
    world.table("device_history_9", ", ".join(f"{n} TEXT" for n in names),
                [(2, *["some value or other"] * 600)])
    # The last is a quiet hour, whose reply gives the whole row before it.
    for args in ({"summary": True}, {"list_columns": True}, {}, {"hours": 1},
                 {"hours": 1, "columns": names}, {"columns": names}):
        out = world.ask("sqlite", "device_history", device_id=9, **args)
        assert _size(out) <= 40_000, args
        assert list(out)[0] == "cut" and re.search(r"\d+ of \d+", out["cut"]), args
        for row in out.get("rows") or []:
            assert len(row) == len(out["columns"]) > 100


def test_a_short_reply_is_not_touched(meter):
    out = meter.ask("sqlite", "device_history", device_id=7, columns=["watts"])
    assert "cut" not in out and list(out)[0] == "success"


def test_the_plugins_own_reader_gets_every_row_as_objects(long):
    long.use("sqlite")
    out = long.handler.history_rows(9, 200, ["a", "b"])
    assert len(out["rows"]) == 5000 and out["truncated"] is True and "cut" not in out
    newest = dict(out["rows"][0])
    assert newest.pop("id") == max(row["id"] for row in out["rows"])
    assert newest == {"ts": "2026-12-10 11:59:00", "a": "value number 5999", "b": 8998.5}


# ── Opening the file ────────────────────────────────────────────────────────

@pytest.mark.parametrize("name", ["hist #2.sqlite", "what?.sqlite", "100%25 mine.sqlite"])
def test_a_history_file_with_a_mark_in_its_name_is_the_one_read(world, monkeypatch, name):
    world.table("device_history_9", "watts REAL", [(1, 5.0)])
    folder = world.tmp / "odd"
    folder.mkdir()
    os.rename(world.path, folder / name)
    monkeypatch.setattr(world.mod, "_sql_logger_db", lambda: str(folder / name))
    out = world.ask("sqlite", "device_history", device_id=9)
    assert out["success"] is True and out["rows"][0]["watts"] == 5.0
    assert os.listdir(folder) == [name], "no other file was made"


def test_the_history_file_cannot_be_written(world):
    from mcp_server.tools.plugin_dev_tools.history_sqlite import open_read_only
    world.table("device_history_9", "watts REAL", [(1, 5.0)])
    conn = open_read_only(world.path)
    with pytest.raises(sqlite3.OperationalError):
        conn.execute("DELETE FROM device_history_9")
    assert conn.execute("PRAGMA query_only").fetchone() == (1,)
    conn.close()


# ── The two databases agree ─────────────────────────────────────────────────

@pytest.mark.parametrize("args", [
    {"hours": 744}, {"hours": 1}, {"hours": 20, "columns": ["onoffstate"]}, {"hours": 60, "columns": ["mode", "watts", "onoffstate"]},
    {"hours": 60, "summary": True}, {"hours": 1, "summary": True, "columns": ["mode"]},
    {"hours": 60, "columns": ["mode", "onoffstate", "never"], "bucket_minutes": 180},
    {"before": "2026-12-10 03:00", "columns": ["id", "ts", "watts"]},
])
def test_both_databases_give_the_same_reply(meter, args):
    replies = [meter.ask(d, "device_history", device_id=7, **args)
               for d in ("sqlite", "postgresql")]
    for reply in replies:
        assert reply["success"] is True, reply
        for key in ("source", "credentials_from", "db_last_written", "db_stale", "warning"):
            reply.pop(key, None)
    # As sent, because to Python true and 1 are the same.
    assert json.dumps(replies[0]) == json.dumps(replies[1])
