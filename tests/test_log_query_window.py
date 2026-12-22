#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_log_query_window.py
# Description: query_event_log says what it could and could not read, refuses a
#              start in the future, takes "-10m", pages back without losing an
#              entry, reads no more than it needs, sends each entry once, and
#              does not let a text search give a hidden value away.
# Author:      CliveS & Claude Opus 5.6
# Date:        22-12-2026
# Version:     1.0

import logging
from datetime import datetime

import pytest

from mcp_server.common import text_filter
from mcp_server.tools.log_query import log_query_handler as lq

LOG = logging.getLogger("t")
NOW = datetime(2026, 9, 20, 14, 10, 5)


class _Provider:
    entries = []

    def get_event_log_list(self, line_count=None, show_timestamp=True):
        return self.entries


@pytest.fixture()
def clock(monkeypatch):
    held = {"now": NOW}
    monkeypatch.setattr(lq, "_now", lambda: held["now"])
    return held


@pytest.fixture()
def folder(tmp_path, monkeypatch, clock):
    monkeypatch.setattr(lq, "_LOG_ROOT", str(tmp_path))
    return tmp_path


@pytest.fixture()
def handler():
    return lq.LogQueryHandler(_Provider(), logger=LOG)


def _write(folder, day, lines):
    path = folder / f"{day} Events.txt"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def _texts(out):
    return [e.split("\t", 2)[2] for e in out["entries"]]


# ── what was and was not read ───────────────────────────────────────────────

def test_a_window_with_no_log_file_is_a_failure_not_an_empty_answer(folder, handler):
    out = handler.query(after="2026-09-18T00:00:00", before="2026-09-18T12:00:00")
    assert out["success"] is False and "count" not in out
    assert "2026-09-18" in out["error"]
    assert out["range"]["files_missing"] == ["2026-09-18 Events.txt"]
    assert out["range"]["files_read"] == []


def test_a_logs_folder_that_is_not_there_is_a_failure(folder, handler, monkeypatch):
    monkeypatch.setattr(lq, "_LOG_ROOT", str(folder / "gone"))
    out = handler.query(level="errors")
    assert out["success"] is False and "Logs folder" in out["error"]


def test_a_file_that_cannot_be_opened_is_named(folder, handler):
    _write(folder, "2026-09-19", ["2026-09-19 10:00:00.000\tApp\tyesterday"])
    # A folder in the file's place cannot be read as a file, whoever runs this.
    (folder / "2026-09-20 Events.txt").mkdir()
    out = handler.query(after="2026-09-19T00:00:00")
    assert out["success"] is True and _texts(out) == ["yesterday"]
    assert out["range"]["files_unreadable"] == ["2026-09-20 Events.txt"]
    assert "2026-09-20" in out["range"]["files_note"]
    only = handler.query(after="2026-09-20T00:00:00")
    assert only["success"] is False and "could not be read" in only["error"]


def test_files_read_and_missing_are_both_named(folder, handler):
    _write(folder, "2026-09-20", ["2026-09-20 10:00:00.000\tApp\ttoday"])
    out = handler.query(after="2026-09-19T00:00:00")
    assert out["range"]["files_read"] == ["2026-09-20 Events.txt"]
    assert out["range"]["files_missing"] == ["2026-09-19 Events.txt"]


def test_just_after_midnight_a_missing_file_for_today_is_not_a_fault(folder, handler, clock):
    _write(folder, "2026-09-19", ["2026-09-19 10:00:00.000\tApp\tyesterday"])
    clock["now"] = datetime(2026, 9, 20, 0, 20, 0)
    out = handler.query(after="-10m")
    assert out["success"] is True and out["count"] == 0
    assert "2026-09-20" in out["range"]["files_note"]
    clock["now"] = datetime(2026, 9, 20, 9, 0, 0)
    assert handler.query(after="-10m")["success"] is False


def test_just_after_midnight_a_file_that_could_not_be_read_is_still_a_failure(
        folder, handler, clock):
    (folder / "2026-09-19 Events.txt").mkdir()
    clock["now"] = datetime(2026, 9, 20, 0, 20, 0)
    out = handler.query(after="2026-09-19 23:00")
    assert out["success"] is False and "2026-09-19 could not be read" in out["error"]


# ── times ───────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("after", ["15:00", "18:00", "23:59", "14:10:06", "2026-09-20T15:00:00", "2026-09-21",
                                   "2027-01-01 00:00"])
def test_a_start_in_the_future_is_refused_with_the_time_now(folder, handler, after):
    _write(folder, "2026-09-20", ["2026-09-20 10:00:00.000\tApp\ttoday"])
    out = handler.query(after=after)
    assert out["success"] is False
    assert "2026-09-20 14:10:05" in out["error"] and "-10m" in out["error"]


@pytest.mark.parametrize("after,expect", [
    ("-30s", ["b"]), ("-10m", ["a", "b"]), ("-2h", ["c", "a", "b"]), ("-1d", ["d", "c", "a", "b"]),
    ("- 10 m", None), ("10m", None), ("-10x", None)])
def test_relative_times(folder, handler, after, expect):
    _write(folder, "2026-09-19", ["2026-09-19 14:09:00.000\tApp\ttoo old",
                                  "2026-09-19 15:00:00.000\tApp\td"])
    _write(folder, "2026-09-20", ["2026-09-20 12:30:00.000\tApp\tc",
                                  "2026-09-20 14:05:00.000\tApp\ta",
                                  "2026-09-20 14:10:00.000\tApp\tb"])
    out = handler.query(after=after)
    if expect is None:
        assert out["success"] is False and "-10m" in out["error"]
    else:
        assert _texts(out) == expect


def test_a_clock_time_from_before_midnight_is_yesterday_and_said_so(folder, handler, clock):
    clock["now"] = datetime(2026, 9, 20, 0, 10, 0)
    _write(folder, "2026-09-19", ["2026-09-19 23:20:00.000\tApp\tearly",
                                  "2026-09-19 23:40:00.000\tApp\tin",
                                  "2026-09-19 23:55:00.000\tApp\tlate"])
    _write(folder, "2026-09-20", ["2026-09-20 00:05:00.000\tApp\tafter midnight"])
    out = handler.query(after="23:30")
    assert _texts(out) == ["in", "late", "after midnight"]
    assert any("yesterday" in n and "2026-09-19" in n for n in out["range"]["time_notes"])
    out = handler.query(after="23:30", before="23:50")
    assert _texts(out) == ["in"]
    # A start today keeps the end today, or the range would run backwards.
    out = handler.query(after="00:01", before="23:50")
    assert out["success"] is True and _texts(out) == ["after midnight"]


def test_a_window_at_the_start_of_the_calendar(folder, handler):
    _write(folder, "2026-09-20", ["2026-09-20 08:00:00.000\tApp\ttoday"])
    out = handler.query(after="0001-01-01T00:00:00", before="2026-09-20T09:00:00")
    assert out["success"] is True and _texts(out) == ["today"]
    for window in ({"before": "0001-01-02"}, {"after": "0001-01-01", "before": "0001-01-02"}):
        out = handler.query(**window)
        assert out["success"] is False and "no log file" in out["error"]


def test_a_before_later_than_now_reads_up_to_now_and_says_so(folder, handler):
    _write(folder, "2026-09-20", ["2026-09-20 10:00:00.000\tApp\ttoday"])
    out = handler.query(after="09:00", before="18:00")
    assert _texts(out) == ["today"]
    assert any("later than the time now" in n for n in out["range"]["time_notes"])
    assert out["range"]["files_missing"] == []


def test_a_before_on_a_later_day_does_not_look_for_files_not_made_yet(folder, handler):
    _write(folder, "2026-09-20", ["2026-09-20 10:00:00.000\tApp\ttoday"])
    out = handler.query(after="2026-09-20", before="2026-09-23")
    assert _texts(out) == ["today"] and out["range"]["files_missing"] == []


def test_the_hour_the_clocks_go_back_is_read_through(folder, handler):
    """01:50 is followed by 01:10 that night, so an entry too early for the
    window can have wanted ones before it in the file."""
    _write(folder, "2026-09-20", ["2026-09-20 01:50:00.000\tApp\tfirst time round",
                                  "2026-09-20 01:10:00.000\tApp\tsecond time round",
                                  "2026-09-20 02:00:00.000\tApp\tafter"])
    assert _texts(handler.query(after="01:30")) == ["first time round", "after"]


def test_a_time_with_a_zone_is_turned_into_local_time():
    parsed = lq._parse_time_param("2026-07-01T12:00:00Z", NOW.date())
    want = datetime.fromisoformat("2026-07-01T12:00:00+00:00").astimezone().replace(tzinfo=None)
    assert parsed == want


@pytest.mark.parametrize("value,want", [
    ("2026-09-20 07:45:00.312", datetime(2026, 9, 20, 7, 45, 0, 312000)),
    ("2026-09-20T07:45:00.312", datetime(2026, 9, 20, 7, 45, 0, 312000)),
    ("07:45:00.312", datetime(2026, 9, 20, 7, 45, 0, 312000)),
    ("2026-09-20", datetime(2026, 9, 20)),
    ("7:45", datetime(2026, 9, 20, 7, 45)),
    ("2026-09-20 7:45:00", datetime(2026, 9, 20, 7, 45)),
    ("2026-09-20T7:45", datetime(2026, 9, 20, 7, 45)),
    ("2026-9-5 07:45:00", datetime(2026, 9, 5, 7, 45)),
    ("2026-9-5 7:45:00.312", datetime(2026, 9, 5, 7, 45, 0, 312000)),
    ("2026-9-5", datetime(2026, 9, 5)),
    ("0001-01-01T00:00:00+14:00", None), ("2026-9-31", None), ("20260920", None),
    ("nonsense", None), ("25:00", None), ("2026-13-01", None), ("", None)])
def test_accepted_forms(value, want):
    assert lq._parse_time_param(value, NOW.date()) == want


def test_a_time_it_cannot_read_names_the_forms_it_can(folder, handler):
    out = handler.query(after="teatime")
    assert out["success"] is False
    assert "HH:MM" in out["error"] and "-10m" in out["error"]


# ── paging back ─────────────────────────────────────────────────────────────

def test_paging_back_reaches_every_entry_once(folder, handler):
    rows = []
    for i in range(60):                      # three entries share each time
        rows.append(f"2026-09-20 10:00:{i // 3:02d}.312\tApp\tentry {i}")
    _write(folder, "2026-09-20", rows)
    seen, before = [], "2026-09-20 14:00:00"
    for _ in range(40):
        out = handler.query(line_count=7, after="2026-09-20", before=before)
        seen = _texts(out) + seen
        if not out["range"].get("truncated"):
            break
        before = out["range"]["oldest_entry"]
    assert seen == [f"entry {i}" for i in range(60)]


# ── bounded work ────────────────────────────────────────────────────────────

def test_older_files_are_left_alone_once_enough_is_found(folder, handler):
    for d in range(8, 21):
        _write(folder, f"2026-09-{d:02d}",
               [f"2026-09-{d:02d} 10:00:{s:02d}.000\tApp\tday {d} {s}" for s in range(5)])
    out = handler.query(line_count=2, before="2026-09-20T12:00:00")
    assert _texts(out) == ["day 20 3", "day 20 4"]
    assert out["range"]["files_read"] == ["2026-09-20 Events.txt"]
    assert "2026-09-19 Events.txt" in out["range"]["files_not_reached"]
    assert out["range"]["truncated"] is True and "at least" in out["range"]["truncated_note"]


def test_a_read_that_runs_out_of_time_keeps_the_newest_and_says_so(folder, handler, monkeypatch):
    lines = [f"2026-09-20 10:{i // 60:02d}:{i % 60:02d}.000\tApp\tentry {i}" for i in range(3000)]
    _write(folder, "2026-09-20", lines)
    _write(folder, "2026-09-19", ["2026-09-19 10:00:00.000\tApp\told"])
    ticks = iter(range(0, 100000, 3))
    monkeypatch.setattr(lq, "_monotonic", lambda: next(ticks))
    out = handler.query(line_count=2000, after="2026-09-19", contains="entry")
    assert out["success"] is True and _texts(out)[-1] == "entry 2999"
    assert 0 < out["count"] < 3000
    assert out["range"]["stopped_early"] is True
    assert "Stopped after" in out["range"]["truncated_note"]
    assert out["range"]["files_not_reached"] == ["2026-09-19 Events.txt"]


def test_a_read_that_runs_out_of_time_with_nothing_found_says_so(folder, handler, monkeypatch):
    _write(folder, "2026-09-20", [f"2026-09-20 10:{i // 60:02d}:{i % 60:02d}.000\tApp\tentry {i}"
                                  for i in range(3000)])
    ticks = iter(range(0, 100000, 3))
    monkeypatch.setattr(lq, "_monotonic", lambda: next(ticks))
    out = handler.query(after="2026-09-20", contains="not there")
    assert out["count"] == 0
    assert out["range"]["truncated"] is True and out["range"]["stopped_early"] is True
    assert "were not searched" in out["range"]["truncated_note"]


def test_long_lines_and_blocks_come_back_whole(folder, handler, monkeypatch):
    monkeypatch.setattr(lq, "_READ_BLOCK", 7)
    _write(folder, "2026-09-20", ["2026-09-20 10:00:00.000\tApp\tcaf\u00e9 " + "x" * 50,
                                  "  second line", "", "  fourth line",
                                  "2026-09-20 10:00:01.000\tApp\tnext"])
    assert _texts(handler.query(after="10:00")) == [
        "caf\u00e9 " + "x" * 50 + "\n  second line\n\n  fourth line", "next"]


# ── the reply ───────────────────────────────────────────────────────────────

def test_each_entry_is_one_line_of_text_as_in_the_log_file(folder, handler):
    line = "2026-09-20 10:00:00.123\tSome Plugin Error\tit broke"
    _write(folder, "2026-09-20", [line])
    out = handler.query(after="09:00")
    assert out["entries"] == [line]
    assert "source" in out["entry_format"]
    short = handler.query(after="09:00", show_timestamp=False)
    assert short["entries"] == ["Some Plugin Error\tit broke"]
    assert "time" not in short["entry_format"]


def test_the_recent_entries_have_the_same_shape(folder, handler):
    _Provider.entries = [{"TimeStamp": datetime(2026, 9, 20, 10, 0, 0, 123000),
                          "TypeStr": "App", "TypeVal": 8, "Message": "hello"},
                         {"TimeStamp": "2026-09-20 10:00:01.000", "TypeStr": "App",
                          "TypeVal": 8, "Message": "again"}]
    out = handler.query(line_count=5)
    assert out["entries"] == ["2026-09-20 10:00:00.123\tApp\thello",
                              "2026-09-20 10:00:01.000\tApp\tagain"]


def test_failure_sources_count_as_errors(folder, handler):
    _write(folder, "2026-09-20", ["2026-09-20 10:00:00.000\tInterface Failure\tport lost",
                                  "2026-09-20 10:00:01.000\tApp\tfine"])
    assert _texts(handler.query(level="errors")) == ["port lost"]
    assert _texts(handler.query(level="warnings")) == ["port lost"]


# ── a search must not give a hidden value away ──────────────────────────────

SECRET = "zq7-hidden-value"


def _search(handler, load, **kw):
    token = text_filter.set_secrets(load)
    try:
        return handler.query(after="09:00", **kw)
    finally:
        text_filter.reset_secrets(token)


@pytest.mark.parametrize("guess", ["zq", "token zq7", "hidden-value"])
def test_a_guess_at_a_hidden_value_finds_nothing(folder, handler, guess):
    _write(folder, "2026-09-20", [f"2026-09-20 10:00:00.000\tApp\ttoken {SECRET} sent"])
    hide = lambda: {SECRET: "A_KEY"}
    assert _search(handler, hide, contains=guess)["count"] == 0
    assert _search(handler, hide, contains="token")["count"] == 1
    assert _search(handler, None, contains=guess)["count"] == 1     # admin


def test_the_search_is_refused_when_the_hidden_values_cannot_be_read(folder, handler):
    _write(folder, "2026-09-20", ["2026-09-20 10:00:00.000\tApp\thello"])

    def broken():
        raise OSError("no")
    out = _search(handler, broken, contains="hello")
    assert out["success"] is False and "admin" in out["error"]
    assert _search(handler, broken)["count"] == 1      # no text to search for


def test_a_guess_at_a_hidden_value_in_the_source_finds_nothing(folder, handler):
    _write(folder, "2026-09-20", [f"2026-09-20 10:00:00.000\tPlugin {SECRET}\thello"])

    def hide():
        return {SECRET: "A_KEY"}
    assert _search(handler, hide, source="zq7")["count"] == 0
    assert _search(handler, hide, source="plugin")["count"] == 1
    assert _search(handler, None, source="zq7")["count"] == 1


@pytest.mark.parametrize("wanted", ["token", "a_key", "redacted a", "[redacted a_key] sent",
                                    "token [red", "a_key] sent", "sent"])
def test_the_search_finds_what_the_caller_sees(folder, handler, wanted):
    _write(folder, "2026-09-20", [f"2026-09-20 10:00:00.000\tApp\ttoken {SECRET} sent"])
    assert _search(handler, lambda: {SECRET: "A_KEY"}, contains=wanted)["count"] == 1


def test_lines_that_cannot_match_are_not_blanked(folder, handler, monkeypatch):
    """Blanking every line made a long search take twice the time."""
    _write(folder, "2026-09-20", [f"2026-09-20 10:00:{i:02d}.000\tApp\tentry {i}"
                                  for i in range(60)])
    blanked = []
    real = text_filter.Hider.__call__
    monkeypatch.setattr(text_filter.Hider, "__call__",
                        lambda self, text: blanked.append(text) or real(self, text))
    assert _search(handler, lambda: {SECRET: "A_KEY"}, contains="entry 7")["count"] == 1
    assert blanked == ["entry 7"]


# ── Levels, limits and damaged files ────────────────────────────────────────

def test_asking_for_warnings_gives_the_errors_too(folder, handler):
    _write(folder, "2026-09-20", ["2026-09-20 10:00:00.000\tApp\tfine",
                                  "2026-09-20 10:00:01.000\tPlug Warning\tlow",
                                  "2026-09-20 10:00:02.000\tPlug Error\tbroke"])
    out = handler.query(level="warnings", after="2026-09-20T00:00:00")
    assert _texts(out) == ["low", "broke"]


def test_a_window_is_never_wider_than_the_scan_limit(folder, handler):
    for day in ("2026-09-01", "2026-09-07", "2026-09-20"):
        _write(folder, day, [f"{day} 10:00:00.000\tApp\ton {day}"])
    out = handler.query(after="2026-09-01T00:00:00")
    assert _texts(out) == ["on 2026-09-07", "on 2026-09-20"]       # fourteen days
    assert out["range"]["span_days"] == 14 and out["range"]["span_clamped"] is True
    assert out["range"]["scanned_from"] == "2026-09-07"
    exact = handler.query(after="2026-09-07T00:00:00")
    assert exact["range"]["span_clamped"] is False


def test_a_before_alone_reads_the_days_leading_up_to_it(folder, handler):
    for day in ("2026-09-05", "2026-09-10"):
        _write(folder, day, [f"{day} 10:00:00.000\tApp\ton {day}"])
    out = handler.query(before="2026-09-10T12:00:00")
    assert _texts(out) == ["on 2026-09-05", "on 2026-09-10"]


def test_a_window_that_starts_where_it_ends_is_refused(folder, handler):
    _write(folder, "2026-09-20", ["2026-09-20 10:00:00.000\tApp\tnow"])
    out = handler.query(after="2026-09-20T10:00:00", before="2026-09-20T10:00:00")
    assert out["success"] is False and "inverted or empty" in out["error"]


@pytest.mark.parametrize("given", [True, False])
def test_a_yes_or_no_is_not_a_number_of_lines(folder, handler, given):
    _write(folder, "2026-09-20", ["2026-09-20 10:00:00.000\tApp\tnow"])
    out = handler.query(line_count=given, after="2026-09-20T00:00:00")
    assert out == {"error": "line_count must be a positive integer", "success": False}


def test_a_file_that_cannot_be_read_is_warned_about_in_the_log(folder, handler, caplog):
    _write(folder, "2026-09-19", ["2026-09-19 10:00:00.000\tApp\tyesterday"])
    (folder / "2026-09-20 Events.txt").mkdir()
    with caplog.at_level(logging.DEBUG):
        handler.query(after="2026-09-19T00:00:00")
    assert any(r.levelno == logging.WARNING and "2026-09-20 Events.txt" in r.getMessage()
               for r in caplog.records), caplog.text


def test_a_line_that_is_not_utf8_is_still_read(folder, handler):
    (folder / "2026-09-20 Events.txt").write_bytes(
        b"2026-09-20 10:00:00.000\tApp\ttemperature 21\xb0\n"
        b"2026-09-20 10:00:01.000\tApp\tfine\n")
    out = handler.query(after="2026-09-20T00:00:00")
    assert _texts(out) == ["temperature 21\ufffd", "fine"]


def test_an_entrys_further_lines_are_not_given_to_another_entry(folder, handler):
    _write(folder, "2026-09-20", ["2026-09-20 09:00:00.000\tApp\tfirst",
                                  "2026-09-20 10:00:00.000\tApp\tsecond",
                                  "  a line of the second",
                                  "2026-09-20 11:00:00.000\tApp\tthird",
                                  "  a line of the third"])
    out = handler.query(after="2026-09-20T00:00:00", before="2026-09-20T10:30:00")
    assert _texts(out) == ["first", "second\n  a line of the second"]
