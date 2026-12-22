#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_history_postgres.py
# Description: device_history and variable_history against a PostgreSQL SQL
#              Logger. The handler path is proven by running the SAME data
#              through the SQLite path and through a PostgreSQL stand-in that
#              answers the history_postgres interface, and requiring identical
#              replies. Credentials (the logger's settings first, then Claude
#              Bridge's), the order connections are tried in, and the safety of
#              what is sent to the server are tested on their own.
# Author:      CliveS & Claude Sonnet 5.5
# Date:        19-10-2026
# Version:     1.0

import json
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

from pg_over_sqlite import PgOverSqlite, copy_in_zone

PASSWORD = "p&ss<word>-not-real"


# ── A PostgreSQL stand-in over a SQLite file ────────────────────────────────

def fake_pg(mod, path, zone="UTC"):
    """The real PostgresHistory over a connection that answers from a file."""
    return mod._pgh.PostgresHistory(PgOverSqlite(path, zone), "SQL Logger settings")


@pytest.fixture()
def world(tmp_path, monkeypatch):
    from mcp_server.tools.plugin_dev_tools import plugin_dev_tools_handler as mod

    path = str(tmp_path / "indigo_history.sqlite")
    conn = sqlite3.connect(path)
    conn.execute('CREATE TABLE device_history_9 (id INTEGER PRIMARY KEY, ts TIMESTAMP, '
                 'watts REAL, name TEXT, "order" TEXT, neverset REAL)')
    conn.execute("CREATE TABLE variable_history_5 (id INTEGER PRIMARY KEY, ts TIMESTAMP, value TEXT)")
    # A switch with a power reading: on/off held as 1/0, as the SQL Logger does.
    conn.execute('CREATE TABLE device_history_10 (id INTEGER PRIMARY KEY, ts TIMESTAMP, '
                 'onoffstate BOOL, watts REAL, mode TEXT)')
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    conn.executemany(
        "INSERT INTO device_history_10 VALUES (?,?,?,?,?)",
        [(1, (now - timedelta(hours=30)).isoformat(sep=" "), 1, 40.0, "auto"),
         (2, (now - timedelta(hours=5, minutes=30)).isoformat(sep=" "), 0, None, None),
         (3, (now - timedelta(hours=4, minutes=15)).isoformat(sep=" "), None, 12.5, None),
         (4, (now - timedelta(hours=3)).isoformat(sep=" "), 1, 100.0, "boost"),
         (5, (now - timedelta(hours=2, minutes=40)).isoformat(sep=" "), None, 80.0, None),
         (6, (now - timedelta(minutes=50)).isoformat(sep=" "), 0, 0.0, "auto")])
    conn.executemany(
        "INSERT INTO device_history_9 VALUES (?,?,?,?,?,?)",
        [(i + 1, (now - timedelta(minutes=300 - 3 * i)).isoformat(sep=" "),
          float(i % 7), "on" if i % 2 else None, "x", None) for i in range(100)])
    conn.executemany(
        "INSERT INTO variable_history_5 VALUES (?,?,?)",
        [(1, (now - timedelta(hours=30)).isoformat(sep=" "), "off"),
         (2, (now - timedelta(hours=5)).isoformat(sep=" "), "on"),
         (3, (now - timedelta(hours=3)).isoformat(sep=" "), "off"),
         (4, (now - timedelta(hours=1)).isoformat(sep=" "), "on")])
    conn.commit()
    conn.close()

    monkeypatch.setattr(mod, "_sql_logger_db", lambda: path)
    monkeypatch.setattr(mod, "_indigo_base", lambda: str(tmp_path))
    monkeypatch.setattr(mod, "_now_utc", lambda: now)

    class World:
        pass

    w = World()
    w.mod, w.path, w.now = mod, path, now
    w.handler = mod.PluginDevToolsHandler(data_provider=None)
    w.fakes = []

    def sqlite_mode():
        monkeypatch.setattr(mod, "_sql_logger_type", lambda: "sqlite")

    def postgres_mode(zone="UTC"):
        there = path if zone == "UTC" else copy_in_zone(
            path, str(tmp_path / f"{zone.replace('/', '-')}.sqlite"), zone)

        def connect():
            fake = fake_pg(mod, there, zone)
            w.fakes.append(fake._conn)
            return fake
        monkeypatch.setattr(mod, "_sql_logger_type", lambda: "postgresql")
        monkeypatch.setattr(mod, "_pg_connect", connect)

    w.sqlite_mode, w.postgres_mode = sqlite_mode, postgres_mode
    return w


def _both(w, call, zone="Pacific/Auckland"):
    """The reply from the SQLite path and from the PostgreSQL path, with the
    server in another time zone: the answers must not depend on it."""
    w.sqlite_mode()
    via_sqlite = call(w.handler)
    w.postgres_mode(zone)
    via_pg = call(w.handler)
    return via_sqlite, via_pg


_ADDED = ("source", "credentials_from", "db_last_written")


def _same(via_sqlite, via_pg):
    assert via_pg.get("source") == "postgresql"
    assert via_pg.get("credentials_from") == "SQL Logger settings"
    for key in _ADDED:
        via_sqlite.pop(key, None)
        via_pg.pop(key, None)
    # As a caller reads them: to Python 1 and true are equal, to a caller not.
    assert json.dumps(via_pg, sort_keys=True) == json.dumps(via_sqlite, sort_keys=True)


@pytest.mark.parametrize("bent", [9.9, True, "9_0", "+9", "9.0", float("inf"), None])
@pytest.mark.parametrize("tool, arg", [("device_history", "device_id"),
                                       ("variable_history", "variable_id")])
def test_a_mangled_id_reads_no_objects_history(world, tool, arg, bent):
    for reply in _both(world, lambda h: getattr(h, tool)(bent)):
        assert reply == {"success": False, "error": f"Bad {arg} {bent!r}"}


@pytest.mark.parametrize("form", [9, 9.0, "9", " 9 "])
def test_every_way_of_writing_an_id_reads_the_same_history(world, form):
    for reply in _both(world, lambda h: h.device_history(form)):
        assert reply["success"] is True and reply["device_id"] == 9


@pytest.mark.parametrize("call", [
    lambda h: h.device_history(9),
    lambda h: h.device_history(9, hours=1),
    lambda h: h.device_history(9, limit=5),
    lambda h: h.device_history(9, columns=["watts"]),
    lambda h: h.device_history(9, columns="watts"),
    lambda h: h.device_history(9, columns=["watts", "name"], limit=20),
    lambda h: h.device_history(9, summary=True),
    lambda h: h.device_history(9, summary=True, columns=["watts"]),
    lambda h: h.device_history(9, hours=100000),
    lambda h: h.device_history(9, columns=["nope"]),
    lambda h: h.device_history(10, hours=48),         # on/off, held as 1/0 on one side
    lambda h: h.device_history(10, hours=48, summary=True),
    lambda h: h.device_history(404),
    lambda h: h.device_history("abc"),
    lambda h: h.variable_history(5),
    lambda h: h.variable_history(5, hours=2),
    lambda h: h.variable_history(5, hours=1000),
    lambda h: h.variable_history(5, limit=1),
    lambda h: h.variable_history(5, summary=True),
    lambda h: h.variable_history(5, summary=True, hours=4),
    lambda h: h.variable_history(5, name="Heating"),
    lambda h: h.variable_history(404),
])
def test_postgresql_replies_match_the_sqlite_replies(world, call):
    via_sqlite, via_pg = _both(world, call)
    if via_sqlite.get("success"):
        _same(via_sqlite, via_pg)
    else:
        assert via_pg == via_sqlite


@pytest.mark.parametrize("call", [
    lambda h: h.device_history(10, hours=6, bucket_minutes=60,
                               columns=["onoffstate", "watts", "mode"]),
    lambda h: h.device_history(10, hours=6, bucket_minutes="30", columns=["watts"]),
    lambda h: h.device_history(10, hours=48, bucket_minutes=1440, columns=["onoffstate"]),
    lambda h: h.device_history(9, hours=6, bucket_minutes=15, columns=["watts", "name"]),
    lambda h: h.device_history(10, list_columns=True),
    lambda h: h.device_history(9, list_columns=True),
    lambda h: h.device_history(10, bucket_minutes=60),
    lambda h: h.device_history(10, bucket_minutes=7, columns=["watts"]),
    lambda h: h.device_history(10, bucket_minutes=60, columns=["nope"]),
    lambda h: h.device_history(10, bucket_minutes=60, summary=True, columns=["watts"]),
    lambda h: h.device_history(404, bucket_minutes=60, columns=["watts"]),
    lambda h: h.device_history(404, list_columns=True),
])
def test_bucket_and_column_replies_match_across_databases(world, call):
    via_sqlite, via_pg = _both(world, call)
    if via_sqlite.get("success"):
        _same(via_sqlite, via_pg)
    else:
        assert via_pg == via_sqlite


def test_a_bucket_read_cut_off_by_the_server_says_so(world, monkeypatch):
    world.postgres_mode()

    def slow(self, *a, **k):
        raise world.mod._pgh.BudgetExceeded()
    monkeypatch.setattr(world.mod._pgh.PostgresHistory, "rows_with", slow)
    reply = world.handler.device_history(10, bucket_minutes=60, columns=["watts"])
    assert reply["success"] is False and "took longer" in reply["error"]
    assert world.fakes and all(f.closed for f in world.fakes)


def test_the_postgresql_connection_is_always_closed(world):
    world.postgres_mode()
    world.handler.device_history(9)
    world.handler.device_history(404)
    world.handler.variable_history(5, summary=True)
    world.handler.device_history(9, columns=["nope"])
    assert world.fakes and all(f.closed for f in world.fakes)


def test_postgresql_does_not_touch_the_sqlite_file(world, monkeypatch):
    world.postgres_mode()

    def boom(*a, **k):
        raise AssertionError("sqlite was opened")
    monkeypatch.setattr(sqlite3, "connect", boom)
    # the stand-in itself needs sqlite, so use a connection-less fake here
    monkeypatch.setattr(world.mod, "_pg_connect", lambda: (_ for _ in ()).throw(
        world.mod._pgh.HistoryDbUnavailable("down")))
    reply = world.handler.device_history(9)
    assert reply["success"] is False and reply["sql_logger_type"] == "postgresql"
    assert reply["error"] == "down"
    reply = world.handler.variable_history(5)
    assert reply["success"] is False and reply["error"] == "down"


def test_a_summary_cut_off_by_the_server_says_so(world, monkeypatch):
    world.postgres_mode()

    def slow(self, *a, **k):
        raise world.mod._pgh.BudgetExceeded()
    monkeypatch.setattr(world.mod._pgh.PostgresHistory, "summary", slow)
    reply = world.handler.device_history(9, summary=True)
    assert reply["success"] is False and "took longer" in reply["error"]


def test_an_unreadable_database_type_is_still_refused_or_read_as_sqlite(world, monkeypatch):
    monkeypatch.setattr(world.mod, "_sql_logger_type", lambda: "mysql")
    reply = world.handler.device_history(9)
    assert reply["success"] is False and "mysql" in reply["error"]
    monkeypatch.setattr(world.mod, "_sql_logger_type", lambda: None)
    assert world.handler.device_history(9)["success"] is True


# ── Credentials ─────────────────────────────────────────────────────────────

@pytest.fixture()
def pgh():
    from mcp_server.tools.plugin_dev_tools import history_postgres
    return history_postgres


def _prefs(tmp_path, body):
    p = tmp_path / "logger.indiPref"
    p.write_text(f'<?xml version="1.0"?><Prefs>{body}</Prefs>', encoding="utf-8")
    return str(p)


def test_the_logger_settings_are_read_and_the_port_split_off(pgh, tmp_path):
    path = _prefs(tmp_path,
                  '<databaseType type="string">postgresql</databaseType>'
                  '<postgresqlHost type="string">db.example.test:6543</postgresqlHost>'
                  '<postgresqlUser type="string">indigo</postgresqlUser>'
                  f'<postgresqlPassword type="string">{PASSWORD.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")}</postgresqlPassword>'
                  '<postgresqlDatabase type="string">history</postgresqlDatabase>')
    got = pgh.logger_settings(path)
    assert got == {"host": "db.example.test", "port": 6543, "database": "history",
                   "user": "indigo", "password": PASSWORD}


def test_keys_the_logger_never_saved_take_its_own_defaults(pgh, tmp_path):
    path = _prefs(tmp_path, '<postgresqlPassword type="string">pw</postgresqlPassword>')
    got = pgh.logger_settings(path)
    assert got == {"host": "127.0.0.1", "port": 5432, "database": "indigo_history",
                   "user": "postgres", "password": "pw"}


def test_an_empty_password_is_allowed_but_an_empty_host_is_not(pgh, tmp_path):
    ok = _prefs(tmp_path, '<postgresqlPassword type="string"></postgresqlPassword>')
    assert pgh.logger_settings(ok)["password"] == ""
    bad = _prefs(tmp_path, '<postgresqlHost type="string"> </postgresqlHost>')
    assert pgh.logger_settings(bad) is None


def test_missing_or_broken_logger_preferences_give_nothing(pgh, tmp_path):
    assert pgh.logger_settings(str(tmp_path / "nope.indiPref")) is None
    broken = tmp_path / "broken.indiPref"
    broken.write_text("<Prefs><unclosed>", encoding="utf-8")
    assert pgh.logger_settings(str(broken)) is None


def test_claude_bridge_settings_come_secrets_first_then_configure(pgh):
    secrets = {"CLAUDEBRIDGE_PG_HOST": "s.example.test:7000", "CLAUDEBRIDGE_PG_DATABASE": "sdb",
               "CLAUDEBRIDGE_PG_USER": "su", "CLAUDEBRIDGE_PG_PASSWORD": "sp"}
    prefs = {"history_pg_host": "c.example.test", "history_pg_database": "cdb",
             "history_pg_user": "cu", "history_pg_password": "cp"}
    got = pgh.claude_bridge_settings(secrets, prefs)
    assert [label for label, _ in got] == ["Claude Bridge (IndigoSecrets.py)",
                                           "Claude Bridge (Configure)"]
    assert got[0][1]["port"] == 7000 and got[1][1]["port"] == 5432
    assert pgh.claude_bridge_settings({}, {}) == []
    assert pgh.claude_bridge_settings({}, None) == []


def test_candidates_are_the_logger_then_claude_bridge(world, monkeypatch, tmp_path):
    mod = world.mod
    from types import SimpleNamespace
    monkeypatch.setattr(mod, "indigo", SimpleNamespace(
        activePlugin=SimpleNamespace(pluginPrefs={})), raising=False)
    prefs_dir = tmp_path / "Preferences" / "Plugins"
    prefs_dir.mkdir(parents=True)
    (prefs_dir / mod._SQL_LOGGER_PREFS).write_text(
        '<Prefs><postgresqlHost>logger.example.test</postgresqlHost></Prefs>', encoding="utf-8")
    (tmp_path.parent / "IndigoSecrets.py").write_text(
        'CLAUDEBRIDGE_PG_HOST="own.example.test"\nCLAUDEBRIDGE_PG_DATABASE="d"\n'
        'CLAUDEBRIDGE_PG_USER="u"\nCLAUDEBRIDGE_PG_PASSWORD="p"\n', encoding="utf-8")
    try:
        got = mod._pg_candidates()
    finally:
        (tmp_path.parent / "IndigoSecrets.py").unlink()
    assert [label for label, _ in got] == ["SQL Logger settings", "Claude Bridge (IndigoSecrets.py)"]
    assert got[0][1]["host"] == "logger.example.test"
    assert got[1][1]["host"] == "own.example.test"


# ── Connecting ──────────────────────────────────────────────────────────────

class FakeConn:
    def __init__(self):
        self.executed = []
        self.closed = False

    def execute(self, sql):
        self.executed.append(sql)

    def close(self):
        self.closed = True


def _cand(label, password="pw"):
    return (label, {"host": "h", "port": 5432, "database": "d", "user": "u", "password": password})


def test_the_first_login_that_connects_is_used_and_the_connection_is_made_read_only(pgh):
    tried = []

    def opener(**kw):
        tried.append(kw)
        if kw["password"] == "bad":
            raise RuntimeError("password authentication failed")
        return FakeConn()
    pg = pgh.PostgresHistory.connect([_cand("first", "bad"), _cand("second", "good")],
                                     "/nowhere", opener=opener)
    assert pg.source == "second"
    assert [t["password"] for t in tried] == ["bad", "good"]
    assert all(t["connect_timeout"] == pgh.CONNECT_TIMEOUT for t in tried)
    assert "SET default_transaction_read_only = on" in pg._conn.executed
    assert any("statement_timeout" in s for s in pg._conn.executed)


def test_when_every_login_fails_the_error_names_each_source_and_hides_passwords(pgh):
    def opener(**kw):
        raise RuntimeError(f"bad login for {kw['user']} with {kw['password']}")
    with pytest.raises(pgh.HistoryDbUnavailable) as err:
        pgh.PostgresHistory.connect([_cand("first", "s3cret-one"), _cand("second", "s3cret-two")],
                                    "/nowhere", opener=opener)
    text = str(err.value)
    assert "first" in text and "second" in text
    assert "s3cret-one" not in text and "s3cret-two" not in text


def test_no_settings_at_all_says_where_to_put_them(pgh):
    with pytest.raises(pgh.HistoryDbUnavailable) as err:
        pgh.PostgresHistory.connect([], "/nowhere", opener=lambda **k: FakeConn())
    assert "Configure" in str(err.value) and "CLAUDEBRIDGE_PG_" in str(err.value)


def test_a_missing_sql_logger_bundle_is_a_clear_error_not_a_crash(pgh, tmp_path):
    with pytest.raises(pgh.HistoryDbUnavailable) as err:
        pgh.load_driver(str(tmp_path))
    assert "SQL Logger plugin is not installed" in str(err.value)


# ── What is sent to the server ──────────────────────────────────────────────

class RecordingConn(FakeConn):
    def __init__(self, answers=None):
        super().__init__()
        self.prepared = []
        self.answers = answers or []

    def prepare(self, sql):
        self.prepared.append(sql)
        outer = self

        def run(*params):
            outer.prepared.append(("params", params))
            return outer.answers.pop(0) if outer.answers else []
        return run


START = datetime(2026, 10, 19, 12, 0, 0)


def _soon():
    import time
    return time.monotonic() + 5.0


def test_values_are_parameters_and_names_are_quoted(pgh):
    # Two half-hours with no clock change between them, the table's ends, the
    # start in the session's time, then the newest row (which is older).
    old = START - timedelta(days=1)
    conn = RecordingConn([[(old, old), (START, START)], [(1, 10)], [(START,)],
                          [(1, old)], [(10, old)]])
    pg = pgh.PostgresHistory(conn, "test")
    evil = 'device_history_1"; DROP TABLE x; --'
    pg.open_window(evil, START, None)
    assert (pg.low_id, pg.high_id) == (11, 11)
    sql = [s for s in conn.prepared if isinstance(s, str)]
    named = [s for s in sql if "FROM" in s and "generate_series" not in s]
    assert len(named) == 3
    assert all('"device_history_1""; DROP TABLE x; --"' in s for s in named)
    assert all("DROP TABLE x; --\"" not in s.replace('""; DROP TABLE x; --"', "") for s in sql)
    assert not any("2026-10-19" in s for s in sql), "times must travel as parameters"
    assert ("params", (START.isoformat(sep=" "),)) in conn.prepared


def test_the_timestamps_are_converted_from_the_session_zone_in_sql(pgh):
    conn = RecordingConn([[]])
    pgh.PostgresHistory(conn, "t").rows("device_history_9", ["ts", "watts"], 5)
    sql = conn.prepared[0]
    assert "current_setting('TimeZone')" in sql and "AT TIME ZONE 'UTC'" in sql
    assert '"watts"' in sql and "LIMIT $2" in sql


def test_a_boolean_column_is_summarised_through_an_int_cast(pgh):
    conn = RecordingConn([[(5, None, None, 3, 0, 1)], []])
    pgh.PostgresHistory(conn, "t").summary("device_history_9", [("flag", "on_off")], 250_000,
                                           _soon())
    assert any('min("flag"::int)' in s for s in conn.prepared if isinstance(s, str))


def test_a_cancelled_statement_becomes_a_budget_error_and_the_timeout_is_restored(pgh):
    class Cancelled(Exception):
        code = "57014"

    class Conn(RecordingConn):
        def prepare(self, sql):
            if "count(*)" in sql:
                raise Cancelled("canceling statement due to statement timeout")
            return super().prepare(sql)
    conn = Conn()
    pg = pgh.PostgresHistory(conn, "t")
    with pytest.raises(pgh.BudgetExceeded):
        pg.summary("device_history_9", [("watts", "number")], 250_000, _soon())
    assert f"SET statement_timeout = {pgh.QUERY_TIMEOUT_MS}" == conn.executed[-1]


# ── The real reader's bucket SQL, against a recording connection ────────────

class _RecordingConn:
    """Answers PostgresHistory's prepare()/execute() from canned replies and
    keeps every statement, so the SQL itself can be checked."""

    def __init__(self, replies):
        self.replies = list(replies)
        self.sql = []
        self.params = []
        self.timeouts = []

    def execute(self, sql):
        self.sql.append(sql)
        if sql.startswith("SET statement_timeout"):
            self.timeouts.append(int(sql.rsplit("=", 1)[1]))

    def prepare(self, sql):
        def run(*params):
            self.sql.append(sql)
            self.params.append(params)
            reply = self.replies.pop(0)
            if isinstance(reply, Exception):
                raise reply
            return reply
        return run


def _ts(minutes):
    return datetime(2026, 12, 10, 12, 0) - timedelta(minutes=minutes)


def test_reads_use_id_ranges_and_the_look_back_goes_by_steps(pgh, monkeypatch):
    from decimal import Decimal
    from mcp_server.tools.plugin_dev_tools import history_buckets as hb
    monkeypatch.setattr(hb, "LOOKBACK_STEP", 1000)
    conn = _RecordingConn([
        [(3009, _ts(10), Decimal("1.5"), None)],           # the rows
        [(1,)],                                            # the table's first id
        [],                                                # nothing in the first step back
        [(1500, _ts(900), Decimal("4.0"), None)],          # watts in the second
        [(1200, _ts(950), True)]])                         # then onoffstate, below that row
    pg = pgh.PostgresHistory(conn, "test")
    pg.low_id, pg.high_id = 3000, 3010
    pg._clocks_back = lambda start, end: []                # no clock change here
    got, cut_at = pg.rows_with("device_history_9", ["id", "ts", "watts", "onoffstate"],
                               ["watts", "onoffstate"], 5, _soon())
    assert cut_at is None and got == [(3009, _ts(10), 1.5, None)]   # Decimal made a float
    assert conn.params[0] == (3010, 5, 3000)
    found, not_reached = pg.look_back("device_history_9", ["watts", "onoffstate"], _soon())
    assert found == {"watts": (_ts(900), 4.0), "onoffstate": (_ts(950), True)}
    assert not_reached == []
    # (below, limit, from): 3000 to 2000, 2000 to 1000, then below row 1500.
    assert conn.params[2:] == [(3000, 1, 2000), (2000, 1, 1000), (1500, 1, 500)]
    reads = [s for s in conn.sql if s.lstrip().upper().startswith("SELECT")]
    for sql in reads:
        assert ("WHERE id" in sql or "min(id)" in sql) and "ts >" not in sql and "ts <" not in sql
    # Each statement gets what is left of the one budget; the default comes back.
    assert all(0 < t <= 5000 for t in conn.timeouts if t != pgh.QUERY_TIMEOUT_MS)
    assert conn.timeouts[-1] == pgh.QUERY_TIMEOUT_MS


class _Cancelled(Exception):
    code = "57014"


def test_a_read_past_its_budget_raises_and_restores_the_timeout(pgh):
    conn = _RecordingConn([_Cancelled("canceling statement due to statement timeout")])
    pg = pgh.PostgresHistory(conn, "test")
    with pytest.raises(pgh.BudgetExceeded):
        pg.rows("device_history_9", ["id", "ts", "watts"], 10, _soon())
    assert conn.timeouts[-1] == pgh.QUERY_TIMEOUT_MS


def test_a_look_back_past_its_budget_names_the_columns_it_did_not_reach(pgh):
    conn = _RecordingConn([[(1,)], [(90, _ts(5), 7.0, None)],
                           _Cancelled("canceling statement due to statement timeout")])
    pg = pgh.PostgresHistory(conn, "test")
    pg.low_id = 100
    pg._clocks_back = lambda start, end: []                # no clock change here
    found, not_reached = pg.look_back("device_history_9", ["watts", "mode"], _soon())
    assert found == {"watts": (_ts(5), 7.0)} and not_reached == ["mode"]
    assert conn.timeouts[-1] == pgh.QUERY_TIMEOUT_MS
