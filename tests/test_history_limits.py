#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_history_limits.py
# Description: What the history tools do at their edges: a caller who follows
#              the paging advice gets every row once and always moves on, a read
#              that runs out of time keeps what it found and says so, and the
#              hour the clocks repeat in autumn is told apart on both databases.
# Author:      CliveS & Claude Opus 5.6
# Date:        22-12-2026
# Version:     1.0

import json
import re
import sqlite3
import time
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from pg_over_sqlite import PgOverSqlite, copy_in_zone
from test_device_control_map import DEV_LAMP, _line, _write, rig  # noqa: F401
from test_history_replies import BOTH, LONDON, NOW, _size, london, world  # noqa: F401

SECOND = timedelta(seconds=1)


@pytest.fixture()
def clock(world, monkeypatch):  # noqa: F811
    """Set the time now, for the handler and for the PostgreSQL reader."""
    def set_to(moment):
        monkeypatch.setattr(world.mod, "_now_utc", lambda: moment)
        monkeypatch.setattr(world.mod._pgh, "_now_utc", lambda: moment)
    set_to(NOW)
    return set_to


def advice(reply):
    """The `before` a reply says to ask with next, or None."""
    said = " ".join(str(reply.get(k, "")) for k in ("cut", "note"))
    found = re.search(r"before='([^']+)'", said)
    return found.group(1) if found else None


def follow(world, database, tool, most=60, **args):  # noqa: F811
    """Every reply a caller gets by following the advice until none is given."""
    replies, asked = [], []
    while len(replies) < most:
        out = world.ask(database, tool, **args)
        assert out["success"] is True, out
        replies.append(out)
        before = advice(out) if out["truncated"] else None
        if before is None:
            return replies
        assert before not in asked, f"sent round in a circle: {before}"
        asked.append(before)
        args["before"] = before
    raise AssertionError(f"still going after {most} calls")


# ── Following the advice reaches every row ──────────────────────────────────

@BOTH
@pytest.mark.parametrize("limit", [1, 5000])
def test_rows_with_long_values_are_all_reached(world, clock, database, limit):  # noqa: F811
    world.table("device_history_9", "page TEXT",
                [(6 - i, f"{i}:" + "y" * 25_000) for i in range(6)])
    replies = follow(world, database, "device_history", device_id=9, columns=["page"],
                     limit=limit)
    seen = [row[1].split(":")[0] for out in replies for row in out["rows"]]
    assert seen == ["5", "4", "3", "2", "1", "0"]
    assert all(_size(out) <= 40_000 for out in replies)


@BOTH
def test_long_values_are_cut_before_any_row_is_dropped(world, clock, database):  # noqa: F811
    world.table("variable_history_5", "value TEXT", [(20 - i, "z" * 30_000) for i in range(20)])
    out = world.ask(database, "variable_history", variable=5)
    assert out["row_count"] == len(out["rows"]) == 20
    assert "cut short" in out["cut"] and "newest" not in out["cut"]
    assert all("30,000 characters in all" in row["value"] for row in out["rows"])


@BOTH
def test_paging_moves_on_when_rows_share_a_second(world, clock, database):  # noqa: F811
    at = NOW - timedelta(hours=1)
    rows = [(at + timedelta(seconds=s, milliseconds=10 * i), s * 10 + i)
            for s in range(3) for i in range(4)]
    world.table("device_history_9", "n REAL", rows)
    # Six at a time: a page ends inside a second, and the next takes it whole.
    replies = follow(world, database, "device_history", device_id=9, columns=["n"], limit=6)
    seen = [row[1] for out in replies for row in out["rows"]]
    assert sorted(set(seen)) == sorted(n for _, n in rows)
    # Three at a time a second does not fit, and no `before` can fetch the rest.
    out = world.ask(database, "device_history", device_id=9, columns=["n"], limit=3)
    assert "share the second 2026-12-10 11:00:02" in out["note"] and "raise limit" in out["note"]
    assert advice(out) == "2026-12-10 11:00:02"
    follow(world, database, "device_history", device_id=9, columns=["n"], limit=3)


@BOTH
def test_paging_one_row_at_a_time_gives_each_once(world, clock, database):  # noqa: F811
    world.table("variable_history_5", "value TEXT", [(9 - i, str(i)) for i in range(8)])
    replies = follow(world, database, "variable_history", variable=5, limit=1)
    assert [out["rows"][0]["value"] for out in replies] == list("76543210")
    assert ", use summary" not in replies[0]["note"] and "or use summary" in replies[0]["note"]


@BOTH
def test_paging_across_the_autumn_change_gives_each_row_once(world, clock, database):  # noqa: F811
    clock(datetime(2026, 10, 25, 3, 0))
    start = datetime(2026, 10, 24, 23, 0)
    world.table("device_history_9", "n REAL",
                [(start + timedelta(minutes=5 * i), float(i)) for i in range(48)])
    replies = follow(world, database, "device_history", device_id=9, columns=["n"], limit=5)
    assert [row[1] for out in replies for row in out["rows"]] == [float(i) for i in
                                                                  range(47, -1, -1)]
    times = [row[0] for out in replies for row in out["rows"]]
    assert len(set(times)) == 48, "no two rows read as the same moment"
    assert "2026-10-25 01:30:00+01:00" in times and "2026-10-25 01:30:00+00:00" in times
    assert "2026-10-25 02:00:00" in times and "2026-10-25 00:55:00" in times


@BOTH
def test_the_part_of_a_second_a_31_day_cut_leaves_is_not_lost(world, clock, database):  # noqa: F811
    clock(NOW + timedelta(milliseconds=1500))
    first = NOW + SECOND - timedelta(hours=744)      # the window opens half a second later
    world.table("device_history_9", "n REAL", [(first, 1.0), (NOW - timedelta(hours=1), 2.0)])
    out = world.ask(database, "device_history", device_id=9, columns=["n"], hours=2000)
    assert out["hours_capped"] is True and [r[1] for r in out["rows"]] == [2.0]
    before = re.search(r"before='([^']+)'", out["hours_note"]).group(1)
    out = world.ask(database, "device_history", device_id=9, columns=["n"], hours=2000,
                    before=before)
    assert [r[1] for r in out["rows"]] == [1.0]


def test_a_reply_cut_to_length_has_one_note_about_its_rows(world, clock):  # noqa: F811
    world.table("device_history_9", "a TEXT",
                [((3000 - i) / 60, f"value {i} " + "w" * 40) for i in range(3000)])
    out = world.ask("sqlite", "device_history", device_id=9, columns=["a"], hours=100, limit=2000)
    assert out["row_count"] < 2000 and "note" not in out, "it described the rows before the cut"
    assert advice(out)


def test_the_newest_row_is_kept_however_long(world, clock):  # noqa: F811
    names = [f"c{i}" for i in range(60)]
    world.table("device_history_9", ", ".join(f"{n} TEXT" for n in names),
                [(2, *["old"] * 60), (1, *["w" * 2000] * 60)])
    out = world.ask("sqlite", "device_history", device_id=9, columns=names)
    assert out["row_count"] == len(out["rows"]) == 1 and out["rows"][0][1].startswith("www")
    assert _size(out) <= 40_000 and advice(out) == "2026-12-10 10:00:01"


# ── The clocks ──────────────────────────────────────────────────────────────

@BOTH
@pytest.mark.parametrize("before,first,count", [
    ("2026-10-25 01:05", 24, 13), ("2026-10-25 01:25", 28, 13),       # the first pass
    ("2026-10-25 01:25+01:00", 28, 13), ("2026-10-25T00:25Z", 28, 13),
    ("2026-10-25 01:25+00:00", 40, 13), ("2026-10-25 02:10", 49, 13)])
def test_a_window_may_end_in_either_pass_of_the_repeated_hour(world, clock, database,  # noqa: F811
                                                              before, first, count):
    clock(datetime(2026, 10, 25, 6, 0))
    start = datetime(2026, 10, 24, 22, 0)            # 23:00 in London; row 24 is midnight UTC
    world.table("device_history_9", "n REAL",
                [(start + timedelta(minutes=5 * i, seconds=1), float(i)) for i in range(80)])
    out = world.ask(database, "device_history", device_id=9, columns=["n"], before=before,
                    hours=13 / 12)
    assert [r[1] for r in out["rows"]] == [float(first - i) for i in range(count)]
    assert (database == "postgresql") is ("clock_note" in out)


@BOTH
def test_a_value_from_before_the_window_is_put_in_the_right_pass(world, clock, database):  # noqa: F811
    clock(datetime(2026, 10, 25, 9, 0))
    world.table("device_history_9", "a REAL, b REAL",
                [(datetime(2026, 10, 25, 0, 30), 1.0, None),
                 (datetime(2026, 10, 25, 1, 10), None, 2.0)])
    for hours in (0.5, 7.5, 7.75):
        out = world.ask(database, "device_history", device_id=9, columns=["a"], hours=hours)
        assert out["value_before"]["a"]["ts"] == "2026-10-25 01:30:00+01:00", hours
    out = world.ask(database, "device_history", device_id=9, hours=1)
    assert out["last_row_before"]["ts"] == "2026-10-25 01:10:00+00:00"
    out = world.ask(database, "device_history", device_id=9, hours=12, summary=True)
    assert out["ts_oldest"] == "2026-10-25 01:30:00+01:00"
    assert out["ts_newest"] == "2026-10-25 01:10:00+00:00"


def _pg(world, moment):  # noqa: F811
    there = copy_in_zone(world.path, str(world.tmp / "pg2.sqlite"), LONDON)
    return world.mod._pgh.PostgresHistory(PgOverSqlite(there, LONDON), "test")


def test_postgresql_finds_a_start_in_the_second_pass_while_it_is_under_way(world, clock):  # noqa: F811
    # It is 01:20 for the second time. The rows stamped 01:30 to 01:50 are from
    # the first pass, because the second has not reached them yet.
    clock(datetime(2026, 10, 25, 1, 20))
    world.table("device_history_9", "n REAL",
                [(datetime(2026, 10, 25, 0, 30) + timedelta(minutes=10 * i), float(i))
                 for i in range(3)])
    out = world.ask("postgresql", "device_history", device_id=9, columns=["n"], hours=0.25)
    assert out["rows"] == [] and out["value_before"]["n"]["ts"] == "2026-10-25 01:50:00+01:00"
    out = world.ask("postgresql", "device_history", device_id=9, columns=["n"], hours=0.75)
    assert [r[1] for r in out["rows"]] == [2.0, 1.0]


def test_a_start_in_the_first_pass_is_found_among_the_rows_of_both(world, clock):  # noqa: F811
    clock(datetime(2026, 10, 25, 3, 0))
    world.table("device_history_9", "n REAL",
                [(datetime(2026, 10, 25, 0, 10) + timedelta(minutes=20 * i), float(i))
                 for i in range(6)])
    pg = _pg(world, None)
    assert pg.open_window("device_history_9", datetime(2026, 10, 25, 0, 40), None)
    assert pg.low_id == 3
    assert pg.open_window("device_history_9", datetime(2026, 10, 25, 1, 40), None)
    assert pg.low_id == 6


def test_a_few_seconds_out_of_order_are_not_a_clock_change(world, clock):  # noqa: F811
    at = datetime(2026, 10, 25, 1, 30)
    pg = world.mod._pgh.PostgresHistory(None, "test")
    pg._repeats = [(datetime(2026, 10, 25, 1, 0), timedelta(hours=1))]
    # Newest first: the second row is stamped three seconds after the first.
    assert pg._first_pass([at, at + 3 * SECOND], at + timedelta(minutes=5)) == [at, at + 3 * SECOND]
    assert pg._first_pass([at, at + 9 * SECOND], at + timedelta(minutes=5))[1] == (
        at + 9 * SECOND - timedelta(hours=1))
    hb = world.mod._hb
    assert hb.in_time_order([at + 3 * SECOND, at], at + timedelta(hours=1)) == ([at, at], False)
    assert hb.in_time_order([at + 9 * SECOND, at], at + timedelta(hours=1)) == ([at, at], True)


@BOTH
def test_rows_of_every_column_are_put_in_the_right_pass_too(world, clock, database):  # noqa: F811
    clock(datetime(2026, 10, 25, 9, 0))
    world.table("device_history_9", "n REAL", [(datetime(2026, 10, 25, 0, 30), 1.0),
                                               (datetime(2026, 10, 25, 1, 10), 2.0)])
    out = world.ask(database, "device_history", device_id=9, hours=12)
    assert [r["ts"] for r in out["rows"]] == ["2026-10-25 01:10:00+00:00",
                                              "2026-10-25 01:30:00+01:00"]


@BOTH
def test_the_first_record_of_a_variable_is_put_in_the_right_pass(world, clock, database):  # noqa: F811
    clock(datetime(2026, 10, 25, 9, 0))
    world.table("variable_history_5", "value TEXT", [(datetime(2026, 10, 25, 0, 30), "a"),
                                                     (datetime(2026, 10, 25, 1, 10), "b")])
    out = world.ask(database, "variable_history", variable=5, before="2026-10-24 12:00")
    assert "2026-10-25 01:30:00+01:00, after this window" in json.dumps(out)


def test_a_window_that_ends_before_the_clocks_change_has_no_clock_note(world, clock):  # noqa: F811
    clock(datetime(2026, 10, 25, 9, 0))
    world.table("device_history_9", "n REAL", [(datetime(2026, 10, 24, 12, 0), 1.0)])
    for before, noted in (("2026-10-25 00:30", False), ("2026-10-25 01:10", True)):
        out = world.ask("postgresql", "device_history", device_id=9, columns=["n"], before=before)
        assert ("clock_note" in out) is noted, before


@BOTH
def test_a_summary_ends_at_the_last_row_written(world, clock, database):  # noqa: F811
    # The computer's clock was put back 20 minutes between the two rows.
    world.table("device_history_9", "n REAL", [(NOW - timedelta(minutes=30), 1.0),
                                               (NOW - timedelta(minutes=50), 2.0)])
    out = world.ask(database, "device_history", device_id=9, summary=True)
    assert out["ts_newest"] == "2026-12-10 11:10:00"
    assert out["ts_oldest"] == "2026-12-10 11:30:00"


def test_advice_never_goes_forward_when_the_clock_was_put_back():
    from mcp_server.tools.plugin_dev_tools.history_window import older_rows_advice
    said = older_rows_advice("2026-12-10 11:20:00", "2026-12-10 11:10:00", "2026-12-10 11:15:00",
                             "use summary")
    assert "before='2026-12-10 11:10:01'" in said


def test_a_search_for_rows_takes_growing_steps_and_stops_at_the_limit(monkeypatch):
    from mcp_server.tools.plugin_dev_tools import history_buckets as hb
    monkeypatch.setattr(hb, "FIRST_STEP", 10)
    monkeypatch.setattr(hb, "LOOKBACK_STEP", 40)
    spans = []

    def read(low, high, most):
        spans.append(high - low)
        return [(i,) for i in range(high - 1, low - 1, -1) if i % 5 == 0][:most]
    rows, cut_at = hb.gather_rows(read, 0, 200, 9)
    assert [r[0] for r in rows] == list(range(195, 150, -5)) and cut_at is None
    assert spans == [10, 20, 40]
    spans.clear()
    assert hb.gather_rows(lambda *a: spans.append(a[1] - a[0]) or [], 0, 200, 9) == ([], None)
    assert spans == [10, 20, 40, 40, 40, 40, 10]


# ── Running out of time ─────────────────────────────────────────────────────

def test_a_statement_is_stopped_part_way_and_other_errors_are_not_hidden(world):  # noqa: F811
    from mcp_server.tools.plugin_dev_tools.history_sqlite import SqliteHistory
    world.table("device_history_9", "n REAL", [(1, 1.0)])
    reader = SqliteHistory(world.path, 100)
    try:
        with pytest.raises(world.mod._hb.BudgetExceeded):
            with reader._within(time.monotonic() + 0.05):
                reader._run("WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i + 1 FROM n "
                            "WHERE i < 2000000000) SELECT COUNT(*) FROM n")
        with pytest.raises(sqlite3.OperationalError, match="no such table"):
            with reader._within(time.monotonic() + 5):
                reader._run("SELECT 1 FROM nowhere")
        assert reader._run("SELECT COUNT(*) FROM device_history_9") == [(1,)]
    finally:
        reader.close()


@pytest.fixture()
def slow(world, clock, monkeypatch):  # noqa: F811
    """A table of 40 rows searched ten at a time, and a way to let the time run
    out after so many looks at it."""
    hb = world.mod._hb
    world.table("device_history_9", "n REAL, quiet REAL",
                [((40 - i) / 4, float(i) if i % 4 == 0 else None, None) for i in range(40)])
    monkeypatch.setattr(hb, "FIRST_STEP", 10)
    monkeypatch.setattr(hb, "LOOKBACK_STEP", 10)

    left = [0]

    def after(looks):
        left[0] = looks
    for reader in (world.mod.SqliteHistory, world.mod._pgh.PostgresHistory):
        def counted(self, table, names, needed, *rest, _real=reader._newest):
            if needed:
                left[0] -= 1
                if left[0] < 0:
                    raise hb.BudgetExceeded()
            return _real(self, table, names, needed, *rest)
        monkeypatch.setattr(reader, "_newest", counted)
    world.after = after
    return world


@BOTH
def test_rows_found_before_the_time_ran_out_are_given(slow, database):
    slow.after(2)
    out = slow.ask(database, "device_history", device_id=9, columns=["n", "quiet"])
    assert [r[1] for r in out["rows"]] == [36.0, 32.0, 28.0, 24.0, 20.0]
    assert out["truncated"] is True and out["ran_out_of_time"] is True
    # Rows 0 to 19 were not looked at; the newest of them is from 06:45.
    assert out["searched_to"] == "2026-12-10 06:45:00" and "Time ran out" in out["note"]
    assert "Nothing was written" not in json.dumps(out), "half a search cannot say that"
    assert advice(out) == "2026-12-10 06:45:01"
    slow.after(10_000)
    more = slow.ask(database, "device_history", device_id=9, columns=["n"], before=advice(out))
    assert [r[1] for r in more["rows"]] == [16.0, 12.0, 8.0, 4.0, 0.0]


@BOTH
def test_a_read_that_never_got_going_is_refused(slow, database):
    slow.after(0)
    out = slow.ask(database, "device_history", device_id=9, columns=["n"])
    assert out["success"] is False and "took longer" in out["error"]
    slow.after(2)
    out = slow.ask(database, "device_history", device_id=9, columns=["n"], bucket_minutes=60)
    assert out["success"] is False, "averages of half a window would mislead"


@BOTH
def test_the_plugins_own_reader_says_when_it_was_cut_short(slow, database):
    slow.use(database)
    slow.after(2)
    out = slow.handler.history_rows(9, 24, ["quiet"])
    assert out["success"] is True and out["rows"] == [] and out["truncated"] is True
    assert out["ran_out_of_time"] is True and out["searched_to"] == "2026-12-10 06:45:00"
    assert "Nothing was written" not in out["note"]
    slow.after(0)
    out = slow.handler.history_rows(9, 24, ["quiet"])
    assert out["success"] is False and out["ran_out_of_time"] is True


@BOTH
@pytest.mark.parametrize("args,where", [({"limit": 1}, "note"),
                                        ({"summary": True}, "held_note")])
def test_a_cut_reply_never_says_nothing_was_written(world, clock, database, args,  # noqa: F811
                                                    where, monkeypatch):
    monkeypatch.setattr(world.mod, "_SUMMARY_ROW_CAP", 1)
    world.table("device_history_9", "a REAL, b REAL", [(3, 1.0, 2.0), (2, 1.0, None),
                                                       (1, 3.0, None)])
    out = world.ask(database, "device_history", device_id=9, columns=["a", "b"], **args)
    assert out["truncated"] is True
    assert "Nothing was written" not in out.get(where, "")


# ── The summary's second read ───────────────────────────────────────────────

NAMES = [f"c{i}" for i in range(10)]


@pytest.fixture()
def numbers(world, clock):  # noqa: F811
    world.table("device_history_9", ", ".join(f"{n} TEXT" for n in NAMES),
                [(30, *["1000"] * 10)] + [(5 - i, *[v] * 10)
                                          for i, v in enumerate(["9.5", "100", "-3"])])
    return world


@BOTH
def test_figures_done_before_the_time_ran_out_are_kept(numbers, database, monkeypatch):
    mod, looked = numbers.mod, []
    for reader in (mod.SqliteHistory, mod._pgh.PostgresHistory):
        real = reader.figures

        def twice(self, table, names, *rest, _real=real):
            looked.append(list(names))
            if len(looked) > 2:
                raise mod._hb.BudgetExceeded()
            return _real(self, table, names, *rest)
        monkeypatch.setattr(reader, "figures", twice)
    out = numbers.ask(database, "device_history", device_id=9, summary=True, columns=NAMES)
    assert out["success"] is True and looked[0] == NAMES[:4]
    for name in NAMES[:8]:                       # and 1000, before the window, is not counted
        assert out["columns"][name] == {"rows_with_value": 3, "min": -3.0, "max": 100.0}, name
    for name in NAMES[8:]:
        assert out["columns"][name]["order"] == "text", name
    assert "before c8 and c9 could be checked" in out["note"]
    assert all(v["value"] == "1000" for v in out["value_before"].values())


@BOTH
def test_the_value_before_does_not_wait_for_the_figures(numbers, database, monkeypatch):
    mod, order = numbers.mod, []
    for reader in (mod.SqliteHistory, mod._pgh.PostgresHistory):
        for step in ("figures", "look_back"):
            real = getattr(reader, step)

            def noted(self, *a, _real=real, _step=step, **k):
                order.append((_step, [x for x in a if isinstance(x, float)][-1] - time.monotonic()))
                return _real(self, *a, **k)
            monkeypatch.setattr(reader, step, noted)
    numbers.ask(database, "device_history", device_id=9, summary=True, columns=NAMES)
    assert [step for step, _ in order] == ["look_back", "figures", "figures", "figures"]
    assert all(0 < left <= 2.0 for _, left in order), "each has its own share, not the lot"


def test_plain_numbers_are_read_by_the_database_itself(world, clock, monkeypatch):  # noqa: F811
    from mcp_server.tools.plugin_dev_tools import history_sqlite
    asked = []
    for name in ("_number", "_is_empty"):
        real = getattr(history_sqlite, name)
        monkeypatch.setattr(history_sqlite, name,
                            lambda v, _real=real, _name=name: asked.append((_name, v)) or _real(v))
    rows = [(9 - i / 100, str(i / 10), None) for i in range(300)]
    rows += [(2, "-7.25", " 4 "), (1.5, "1e3", ""), (1, "+5", "nan")]
    world.table("device_history_9", "a TEXT, b TEXT", rows)
    out = world.ask("sqlite", "device_history", device_id=9, summary=True)
    assert out["columns"]["a"] == {"rows_with_value": 303, "min": -7.25, "max": 1000.0}
    assert out["columns"]["b"] == {"rows_with_value": 3, "min": 4.0, "max": 4.0, "not_counted": 2}
    # Once for each odd value and never for an empty cell or a plain figure.
    assert sorted(asked, key=str) == sorted(
        [("_number", v) for v in ("1e3", "+5", " 4 ", "", "nan")]
        + [("_is_empty", v) for v in ("", "nan")], key=str)


ODD = ["5", "05", "5.", ".5", "-5", "-.5", "+5", "--5", "5-", "1.2.3", "1e3", "1e", "e1", ".", "-",
       "", " ", " 7 ", "nan", "inf", "-inf", "infinity", "1_000", "0x10", "5a", "-5a", "a5", "12:30",
       "123456789012345", "1234567890123456789", "9" * 41, "0.1", "3.14159265358979", "1,5"]


@BOTH
@pytest.mark.parametrize("text", ODD)
def test_every_way_of_writing_a_value_is_judged_by_one_rule(world, clock, database,  # noqa: F811
                                                            text):
    hb = world.mod._hb
    world.table("device_history_9", "x TEXT", [(1, text)])
    world.use(database)
    reader, _ = world.handler._open_history()
    try:
        assert reader.open_window("device_history_9", NOW - timedelta(hours=2), None)
        got = reader.figures("device_history_9", ["x"], reader.low_id, time.monotonic() + 5)["x"]
    finally:
        reader.close()
    kind = hb.value_kind(text)
    number = hb.as_number(text) if kind == "number" else None
    assert got == (int(kind == "number"), int(kind == "empty"), number, number)


def test_a_column_of_real_numbers_with_a_word_keeps_its_huge_ones_out(world, clock):  # noqa: F811
    world.table("device_history_9", "w REAL", [(4, 5.0), (3, float("inf")), (2, "off"), (1, 7)])
    out = world.ask("sqlite", "device_history", device_id=9, summary=True)
    assert out["columns"]["w"] == {"rows_with_value": 4, "min": 5.0, "max": 7.0, "not_counted": 2}


@pytest.mark.parametrize("stored, end, other", [(float("-inf"), "min", ("max", 7.0)),
                                                (float("inf"), "max", ("min", 5.0))])
def test_a_lowest_or_highest_that_is_no_number_is_shown_as_null(
        world, clock, stored, end, other):  # noqa: F811
    world.table("device_history_9", "w REAL", [(3, 5.0), (2, stored), (1, 7.0)])
    world.use("sqlite")
    # Asked directly: the way out of the server drops such a number as well.
    out = world.handler.device_history(9, summary=True)
    figures = out["columns"]["w"]
    assert figures[end] is None and figures[other[0]] == other[1]
    assert "w was not a number" in out["not_a_number_note"]


# ── What switched a device: many reads, one budget ──────────────────────────

def test_reads_share_one_budget_and_are_made_once(monkeypatch):
    from mcp_server.tools.automation_detail import history_reads as hr
    now, given = [100.0], []
    monkeypatch.setattr(hr, "time", SimpleNamespace(monotonic=lambda: now[0]))

    def reader(did, hours, columns, seconds):
        given.append(seconds)
        now[0] += seconds                        # each uses all it was given
        return {"success": True, "rows": [did]}
    reads = hr.HistoryReads(reader, 6.0)
    replies = [reads.read(n, 24, ["onoffstate"]) for n in range(20)]
    assert sum(given) < 6.0 and given[0] == 3.0
    assert replies[0]["rows"] == [0] and replies[-1]["ran_out_of_time"] is True
    count = len(given)
    assert count < 20 and reads.read(0, 24, ["onoffstate"]) is replies[0] and len(given) == count


def test_a_reader_that_fails_is_a_refusal():
    from mcp_server.tools.automation_detail.history_reads import HistoryReads

    def broken(*a):
        raise OSError("disk")
    assert HistoryReads(broken).read(1, 24, ["x"]) == {"success": False, "error": "disk"}
    assert HistoryReads(lambda *a: None).read(1, 24, ["x"]) == {"success": False}


def test_changes_found_before_the_time_ran_out_are_given_with_the_reason(slow, clock, rig):  # noqa: F811
    cmap, logs = rig
    # The tool goes by the computer's own clock, so here the history does too.
    now = datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0)
    clock(now)
    at = [now - timedelta(minutes=15 * (40 - i)) for i in range(40)]
    slow.table(f"device_history_{DEV_LAMP}", "onoffstate BOOL",
               [(at[i], (i // 4) % 2 if i % 4 == 0 else None) for i in range(40)])
    slow.use("sqlite")
    here = datetime.now()
    _write(logs, [(here, _line(here, "Z-Wave", 'sent "Other Lamp" on'))])
    asked = []

    def reader(did, hours, columns, seconds):
        if did == DEV_LAMP:
            asked.append(columns)
        return slow.handler.history_rows(did, hours, columns, seconds)
    cmap.history_reader = reader
    slow.after(2)
    out = cmap.explain_device_changes(DEV_LAMP, days=1)
    # No brightness column here, so the second set of columns is the one read.
    assert asked == [["onoffstate", "brightnesslevel"], ["onoffstate"]]
    # The oldest of them was a change too, but from what was not looked at.
    assert [e["what"] for e in reversed(out["events"])] == [
        "turned on, from an earlier value that is not known",
        "turned off", "turned on", "turned off", "turned on"]
    notes = " ".join(out["notes"])
    assert f"Time ran out while reading the SQL Logger history, so changes up to " \
           f"{slow.mod._local(at[19])} were not looked for" in notes
    slow.after(0)
    asked.clear()
    out = cmap.explain_device_changes(DEV_LAMP, days=1)
    notes = " ".join(out["notes"])
    assert out["events"] == [] and out["change_source"] == "not checked"
    assert "in the time allowed" in notes and "Column" not in notes
    assert "No change to" not in notes
    assert len(asked) == 2, "no third set of columns is tried after the time ran out"


def test_a_watched_device_not_read_to_the_end_is_marked(slow, rig):  # noqa: F811
    from mcp_server.tools.automation_detail.change_engine import DeviceInquiry
    cmap, _logs = rig
    slow.use("sqlite")
    cmap.history_reader = slow.handler.history_rows
    for looks, found in ((2, 5), (0, 0)):
        inquiry = DeviceInquiry(cmap, DEV_LAMP, "Test Lamp", datetime.now() - timedelta(days=1))
        slow.after(looks)
        times = inquiry._watched_times({"kind": "device", "id": 9, "device": "Device 9",
                                        "column": "n", "crossing": False,
                                        "accept": lambda value: True})
        assert len(times) == found and inquiry._unread_histories == {"Device 9"}
        assert not inquiry._short_histories


def test_the_reply_names_devices_whose_history_was_not_read(rig):  # noqa: F811
    cmap, logs = rig
    at = datetime.now().replace(microsecond=0) - timedelta(hours=2)
    cmap.history_reader = lambda *a: {"success": False, "ran_out_of_time": True, "error": "slow"}
    _write(logs, [(at, _line(at, "Z-Wave", 'sent "Test Lamp" on'))])
    out = cmap.explain_device_changes(DEV_LAMP, days=1)
    assert "Test Motion Sensor was read only in part" in " ".join(out["notes"])


@BOTH
def test_the_plugins_own_rows_come_with_what_held_before_them(slow, database, monkeypatch):
    slow.use(database)
    slow.after(10_000)
    out = slow.handler.history_rows(9, 5, ["n", "quiet"])       # the rows since 07:00
    assert [r["n"] for r in out["rows"]] == [36.0, 32.0, 28.0, 24.0, 20.0]
    assert out["value_before"] == {"n": 16.0}, "and nothing for a column never written"
    # Past the most rows one read takes: what held before the oldest it gives.
    monkeypatch.setattr(slow.mod._hw, "MAX_LIMIT", 2)
    out = slow.handler.history_rows(9, 5, ["n"])
    assert [r["n"] for r in out["rows"]] == [36.0, 32.0] and out["truncated"] is True
    assert out["value_before"] == {"n": 28.0}
    # Stopped part way, what lies just before the rows was not looked at, so a
    # value from further back would be taken for the one they changed from.
    monkeypatch.setattr(slow.mod._hw, "MAX_LIMIT", 5000)
    for reader in (slow.mod.SqliteHistory, slow.mod._pgh.PostgresHistory):
        monkeypatch.setattr(reader, "look_back", lambda *a: ({"n": (NOW, 4.0)}, []))
    slow.after(2)
    out = slow.handler.history_rows(9, 24, ["n"])
    assert out["searched_to"] and out["value_before"] == {}


def test_looking_back_leaves_time_for_the_other_devices(slow, monkeypatch):
    slow.use("sqlite")
    slow.after(10_000)
    given, real = [], slow.mod.SqliteHistory.look_back

    def look_back(self, table, names, deadline, below=None):
        given.append(deadline - time.monotonic())
        return real(self, table, names, deadline, below)
    monkeypatch.setattr(slow.mod.SqliteHistory, "look_back", look_back)
    monkeypatch.setattr(time, "monotonic", lambda: 100.0)       # so a busy Mac changes nothing
    slow.handler.history_rows(9, 24, ["n"], 2.0)
    slow.handler.device_history(9, columns=["n"])
    assert given == [0.5, slow.mod._LOOK_BACK_SECONDS]


def test_the_real_server_gives_that_engine_rows_it_can_read(slow, tmp_path):
    # device_history's own rows are lists when columns are named; the engine
    # needs each row as an object.
    from mcp_server.mcp_handler import MCPHandler
    slow.use("sqlite")
    slow.after(10_000)
    h = MCPHandler(data_provider=MagicMock(), scopes_file=str(tmp_path / "scopes.json"))
    try:
        out = h.device_control_map.history_reader(9, 24, ["n"], 2.0)
        newest = out["rows"][0]
        assert out["success"] is True and (newest["ts"], newest["n"]) == ("2026-12-10 11:00:00", 36.0)
        # Two rows can share a second: the id says which came first.
        assert newest["id"] == max(row["id"] for row in out["rows"])
        assert h.device_control_map.history_reader(9, 24, ["n"], -1.0)["ran_out_of_time"] is True
    finally:
        h.stop()


# ── The window's own limits ─────────────────────────────────────────────────

@pytest.mark.parametrize("hours,starts,said", [
    (0.001, "2026-12-10 11:59:00", "one minute"),
    (float("inf"), "2026-12-09 12:00:00", "not a number"),
    (float("nan"), "2026-12-09 12:00:00", "not a number"),
])
def test_an_odd_number_of_hours_is_put_right_and_said(world, clock, hours, starts,  # noqa: F811
                                                      said):
    world.table("device_history_9", "n REAL", [(1, 1.0)])
    world.use("sqlite")
    out = world.handler.device_history(9, hours=hours)
    assert out["window_from"] == starts and said in out["window_note"]


def test_a_shorter_bucket_than_an_hour_allows_for_one_extra():
    from mcp_server.tools.plugin_dev_tools import history_buckets as hb
    assert hb.bucket_minutes_refusal(30, 249.5) == (30, None)        # 499 and one cut in two
    assert "up to 501" in hb.bucket_minutes_refusal(30, 250)[1]


def test_the_file_is_asked_for_read_only(world, monkeypatch):  # noqa: F811
    from mcp_server.tools.plugin_dev_tools.history_sqlite import open_read_only
    world.table("device_history_9", "n REAL", [(1, 1.0)])
    real, asked = sqlite3.connect, []

    def connect(address, *a, **k):
        asked.append(address)
        return real(address, *a, **k)
    monkeypatch.setattr(sqlite3, "connect", connect)
    open_read_only(world.path).close()
    assert len(asked) == 1 and asked[0].endswith("?mode=ro")


# ── Wording ─────────────────────────────────────────────────────────────────

@BOTH
def test_notes_read_as_a_person_writes(world, clock, database):  # noqa: F811
    old = "level_1765000000000"
    world.table("device_history_9", f"level REAL, {old} TEXT, onoffstate BOOL",
                [(100, None, "low", 1), (2, 5.0, None, None)])
    out = world.ask(database, "device_history", device_id=9, columns=["nope"])
    assert "(and 1 old copy, which list_columns names)" in out["error"]
    out = world.ask(database, "device_history", device_id=9, columns=["onoffstate"], hours=1)
    assert "onoffstate true (since" in out["note"]
