#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_live_tests_are_opt_in.py
# Description: No ordinary test run touches the house: the live tests are
#              skipped unless CLAUDEBRIDGE_LIVE_TESTS=1, read no key at import,
#              the PostgreSQL live test refuses the SQL Logger's own database
#              and a remote host, and HOME is a scratch folder for every test.
#              1.1: a test that reads any path under the Perceptive Automation
#              folder without the switch fails (conftest's audit hook), proved
#              here by a probe run in a child pytest (audit E8).
# Author:      CliveS & Claude Opus 5.5
# Date:        07-12-2026
# Version:     1.1

import importlib
import os
import subprocess
import sys
from pathlib import Path

import pytest

from conftest import REPO_ROOT

_SWITCH = "CLAUDEBRIDGE_LIVE_TESTS"


def _env_without_switch():
    env = dict(os.environ)
    env.pop(_SWITCH, None)
    return env


def test_live_module_is_skipped_without_the_switch():
    # A child pytest, the way a person runs the suite. -rs prints each skip
    # reason, which must name the switch.
    out = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-rs", "-p", "no:cacheprovider",
         os.path.join("tests", "test_live_integration.py")],
        cwd=REPO_ROOT, env=_env_without_switch(), capture_output=True,
        encoding="utf-8", errors="replace", timeout=120)
    assert out.returncode == 0, out.stdout + out.stderr
    assert "passed" not in out.stdout and "failed" not in out.stdout, out.stdout
    assert "skipped" in out.stdout
    assert f"{_SWITCH}=1" in out.stdout


def test_importing_the_live_module_reads_no_key(monkeypatch):
    monkeypatch.delenv(_SWITCH, raising=False)
    opened = []
    real_open = open

    def watching_open(path, *a, **k):
        opened.append(str(path))
        return real_open(path, *a, **k)

    monkeypatch.setattr("builtins.open", watching_open)
    sys.modules.pop("test_live_integration", None)
    module = importlib.import_module("test_live_integration")
    assert not any("secrets.json" in p for p in opened), opened
    assert module.live_tests_wanted() is False
    monkeypatch.setenv(_SWITCH, "yes")          # only exactly 1 opts in
    assert module.live_tests_wanted() is False
    monkeypatch.setenv(_SWITCH, "1")
    assert module.live_tests_wanted() is True


def test_home_is_a_scratch_folder():
    home = Path(os.environ["HOME"])
    assert home == Path.home()
    assert list(home.iterdir()) == []
    assert not str(home).startswith("/Users/")


@pytest.mark.parametrize("env,problem", [
    ({"CB_TEST_PG_PORT": "55432"}, "CB_TEST_PG_DATABASE"),
    ({"CB_TEST_PG_PORT": "55432", "CB_TEST_PG_DATABASE": "indigo_history"}, "indigo_history"),
    ({"CB_TEST_PG_PORT": "55432", "CB_TEST_PG_DATABASE": "cb_scratch",
      "CB_TEST_PG_HOST": "192.168.1.40"}, "this Mac"),
])
def test_postgres_live_test_refuses_a_real_target(env, problem):
    from test_history_postgres_live import target_problem
    assert problem in (target_problem(env) or "")


def test_postgres_live_test_accepts_a_scratch_database():
    from test_history_postgres_live import target_problem
    assert target_problem({"CB_TEST_PG_PORT": "55432",
                           "CB_TEST_PG_DATABASE": "cb_scratch"}) is None
    assert target_problem({}) is not None


# ── The house guard (audit E8) ──────────────────────────────────────────────

_PROBE = "CB_HOUSE_GUARD_PROBE"
# A name that does not exist: the probe asks for it, so the guard sees the
# attempt, but nothing of the house is read.
_MISSING = "cb-house-guard-probe-does-not-exist"
# Indigo's own web server, and an address kept for documents that nobody has.
_FAR = {"web server": ("127.0.0.1", 8176), "other machine": ("192.0.2.7", 50000)}


@pytest.mark.parametrize("how", ["open", "listdir", "glob", "sqlite", "sqlite address", "web server", "other machine"])
def test_house_guard_probe(how):
    """Run only inside the child pytest below, where it must FAIL."""
    if os.environ.get(_PROBE) != how:
        pytest.skip("run by test_a_test_that_reads_the_house_fails")
    from conftest import HOUSE_ROOT
    target = os.path.join(HOUSE_ROOT, _MISSING)
    try:
        if how == "open":
            open(target, "rb").close()
        elif how == "listdir":
            os.listdir(target)
        elif how == "glob":
            import glob
            glob.glob(os.path.join(target, "*.indiDb"))
        elif how == "sqlite":
            import sqlite3
            sqlite3.connect(f"file:{target}?mode=ro", uri=True).close()
        elif how in _FAR:
            import socket
            socket.create_connection(_FAR[how], timeout=0.1).close()
        else:
            import pathlib
            import sqlite3
            sqlite3.connect(pathlib.Path(target).as_uri() + "?mode=ro", uri=True).close()
    except Exception:
        pass


@pytest.mark.parametrize("how", ["open", "listdir", "glob", "sqlite", "sqlite address", "web server", "other machine"])
def test_a_test_that_reads_the_house_fails(how):
    env = _env_without_switch()
    env[_PROBE] = how
    out = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider",
         os.path.join("tests", "test_live_tests_are_opt_in.py") + f"::test_house_guard_probe[{how}]"],
        cwd=REPO_ROOT, env=env, capture_output=True,
        encoding="utf-8", errors="replace", timeout=120)
    assert out.returncode != 0, out.stdout + out.stderr
    assert "without CLAUDEBRIDGE_LIVE_TESTS=1" in out.stdout, out.stdout
    assert ("connect {} {}".format(*_FAR[how]) if how in _FAR else _MISSING) in out.stdout


def test_the_live_database_test_is_gated(monkeypatch):
    monkeypatch.delenv(_SWITCH, raising=False)
    out = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-rs", "-p", "no:cacheprovider",
         os.path.join("tests", "test_indidb_adapter.py") + "::test_live_database_smoke"],
        cwd=REPO_ROOT, env=_env_without_switch(), capture_output=True,
        encoding="utf-8", errors="replace", timeout=120)
    assert out.returncode == 0, out.stdout + out.stderr
    assert "1 skipped" in out.stdout and f"{_SWITCH}=1" in out.stdout
