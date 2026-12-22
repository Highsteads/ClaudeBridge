#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_scope_reload.py
# Description: scopes.json reloads are all or nothing, a listed key with no
#              usable scopes gets none, a vanished file keeps the last good
#              scopes, placeholder keys admit nothing, and no part of a key
#              ever reaches the log.
# Author:      CliveS & Claude Opus 5.5
# Date:        07-12-2026
# Version:     1.0

import json
import logging

import pytest

from mcp_server.security.scope_manager import (UNCONFIGURED_MESSAGE, ScopeManager,
                                               is_placeholder_key)

ADMIN_KEY = "kX7pQ2mZ9vR4tL8wN3bY6cF1"
PHONE_KEY = "hJ5sD0gA3qW8eR2tY7uI4oP9"
STRANGER  = "zM1nB6vC2xL7kJ3hG8fD4sA0"

GOOD = {"tokens": {ADMIN_KEY: {"name": "claude-code", "scopes": ["read", "write", "admin"]},
                   PHONE_KEY: {"name": "phone", "scopes": ["read"]}}}


def _write(path, data):
    path.write_text(data if isinstance(data, str) else json.dumps(data), encoding="utf-8")


def _snapshot(mgr):
    return {k: mgr.scopes_for_token(k) for k in (ADMIN_KEY, PHONE_KEY, STRANGER, None)}


def _logger(name):
    log = logging.getLogger(name)
    log.setLevel(logging.DEBUG)
    return log


BROKEN = {
    "malformed default_scopes": {**GOOD, "default_scopes": {"read": True}},
    "tokens not an object": {"default_scopes": ["read", "write", "admin"],
                             "tokens": ["not", "an", "object"]},
    "scopes not a list": {"default_scopes": ["read", "write", "admin"],
                          "tokens": {ADMIN_KEY: {"name": "cc", "scopes": {"admin": True}}}},
    "invalid JSON": "{ this is not json",
    "half written": json.dumps(GOOD)[: len(json.dumps(GOOD)) // 2],
}


@pytest.mark.parametrize("kind", sorted(BROKEN))
def test_a_broken_reload_changes_no_key(tmp_path, caplog, kind):
    path = tmp_path / "scopes.json"
    _write(path, GOOD)
    mgr = ScopeManager(str(path), logger=_logger("t-reload-" + kind))
    before = _snapshot(mgr)
    assert before[STRANGER] == set()
    _write(path, BROKEN[kind])
    with caplog.at_level(logging.ERROR):
        assert mgr.reload() is False
    assert _snapshot(mgr) == before
    assert mgr.summary()["names"] == [{"name": "claude-code", "scopes": ["read", "write", "admin"]},
                                      {"name": "phone", "scopes": ["read"]}]
    assert any("KEEPING the previously loaded scopes" in r.getMessage() for r in caplog.records)
    assert mgr.last_reload["result"] == "invalid_kept"


def test_a_listed_key_with_no_scopes_gets_none(tmp_path, caplog):
    """A typo ("scope" for "scopes") used to inherit every scope."""
    path = tmp_path / "scopes.json"
    _write(path, {"tokens": {PHONE_KEY: {"name": "phone", "scope": ["read"]}}})
    with caplog.at_level(logging.WARNING):
        mgr = ScopeManager(str(path), logger=_logger("t-noscopes"))
    assert mgr.scopes_for_token(PHONE_KEY) == set()
    text = " ".join(r.getMessage() for r in caplog.records)
    assert "('phone') has no 'scopes' list" in text
    assert "has 1 field that means nothing here" in text      # counted, never named


def test_a_listed_key_with_no_scopes_does_not_take_an_explicit_default(tmp_path):
    path = tmp_path / "scopes.json"
    _write(path, {"default_scopes": ["read", "write"], "tokens": {PHONE_KEY: {"name": "phone"}}})
    mgr = ScopeManager(str(path), logger=_logger("t-noscopes-default"))
    assert mgr.scopes_for_token(PHONE_KEY) == set()
    assert mgr.scopes_for_token(STRANGER) == {"read", "write"}


@pytest.mark.parametrize("entry", [["read"], "read", 3, None])
def test_an_entry_that_is_not_an_object_gets_no_scopes(tmp_path, caplog, entry):
    path = tmp_path / "scopes.json"
    _write(path, {"default_scopes": ["read", "write"], "tokens": {PHONE_KEY: entry}})
    with caplog.at_level(logging.WARNING):
        mgr = ScopeManager(str(path), logger=_logger("t-notobject"))
    assert mgr.scopes_for_token(PHONE_KEY) == set()
    assert any("entry 1 under 'tokens' is not an object" in r.getMessage()
               for r in caplog.records)


def test_no_part_of_a_key_reaches_the_log(tmp_path, caplog):
    path = tmp_path / "scopes.json"
    _write(path, {"default_scopes": "read", "tokens": {
        ADMIN_KEY: {"scopes": "admin"},                      # string scope: warned
        PHONE_KEY: {"name": "phone", "scopes": ["Read"]},     # unknown scope: warned
        STRANGER:  ["read"],                                  # not an object: warned
    }})
    with caplog.at_level(logging.DEBUG):
        mgr = ScopeManager(str(path), logger=_logger("t-nokey"))
        _write(path, {"tokens": {ADMIN_KEY: {"scopes": {"x": 1}}}})   # raises
        mgr.reload()
    text = "\n".join(r.getMessage() for r in caplog.records)
    assert text, "the cases above must log something"
    for key in (ADMIN_KEY, PHONE_KEY, STRANGER):
        for i in range(len(key) - 5):
            assert key[i:i + 6] not in text, "a fragment of a key reached the log"
    assert "entry 1" in text and "entry 2 ('phone')" in text


def test_a_vanished_file_keeps_the_last_good_scopes(tmp_path, caplog):
    path = tmp_path / "scopes.json"
    _write(path, GOOD)
    mgr = ScopeManager(str(path), logger=_logger("t-vanish"))
    before = _snapshot(mgr)
    path.unlink()
    with caplog.at_level(logging.ERROR):
        assert mgr.reload() is False
    assert _snapshot(mgr) == before
    assert mgr.scopes_for_token(STRANGER) == set()
    assert mgr.is_configured
    assert mgr.last_reload["result"] == "missing_kept"
    assert any(r.levelno == logging.ERROR and "has gone" in r.getMessage()
               for r in caplog.records)


def test_no_file_at_start_is_unconfigured_and_says_so_at_warning(tmp_path, caplog):
    with caplog.at_level(logging.WARNING):
        mgr = ScopeManager(str(tmp_path / "absent.json"), logger=_logger("t-absent"))
    assert mgr.scopes_for_token(STRANGER) == {"read", "write", "admin"}
    assert not mgr.is_configured
    (rec,) = [r for r in caplog.records if UNCONFIGURED_MESSAGE in r.getMessage()]
    assert rec.levelno == logging.WARNING
    assert "full access" in mgr.status_line() and "admin" in mgr.status_line()


@pytest.mark.parametrize("key", ["REPLACE_WITH_FULL_BEARER_TOKEN_FOR_CLAUDE_CODE",
                                 "replace_with_my_key", "<bearer-token>"])
def test_a_placeholder_key_admits_nothing(tmp_path, caplog, key):
    assert is_placeholder_key(key)
    path = tmp_path / "scopes.json"
    _write(path, {"default_scopes": [], "tokens": {key: {"name": "cc", "scopes": ["admin"]}}})
    with caplog.at_level(logging.ERROR):
        mgr = ScopeManager(str(path), logger=_logger("t-placeholder"))
    assert mgr.scopes_for_token(key) == set()
    assert mgr.summary()["tokens_configured"] == 0
    assert any(r.levelno == logging.ERROR and "placeholder" in r.getMessage()
               for r in caplog.records)


def test_a_listed_key_without_a_name_is_not_called_unregistered(tmp_path):
    path = tmp_path / "scopes.json"
    _write(path, {"tokens": {PHONE_KEY: {"scopes": ["read"]}}})
    mgr = ScopeManager(str(path), logger=_logger("t-unnamed"))
    assert mgr.name_for_token(PHONE_KEY) == "unnamed"
    assert mgr.name_for_token(STRANGER) == "unregistered"


# ── the Reload scopes.json menu item ─────────────────────────────────────────

class _Said:
    def __init__(self):
        self.lines = []

    def debug(self, msg):
        pass

    def warning(self, msg):
        self.lines.append(("WARNING", msg))

    def error(self, msg):
        self.lines.append(("ERROR", msg))


@pytest.mark.parametrize("start_with_file, expect_level, expect_text", [
    (False, "WARNING", "full access"),
    (True, "ERROR", "has gone"),
])
def test_the_reload_menu_says_what_access_now_applies(tmp_path, start_with_file,
                                                      expect_level, expect_text):
    from types import SimpleNamespace

    from conftest import load_plugin_module
    path = tmp_path / "scopes.json"
    if start_with_file:
        _write(path, GOOD)
    module = load_plugin_module()
    plugin = object.__new__(module.Plugin)
    plugin.logger = _Said()
    mgr = ScopeManager(str(path), logger=plugin.logger)      # the plugin's own, as in the plugin
    if start_with_file:
        path.unlink()
    plugin.mcp_handler = SimpleNamespace(scope_manager=mgr)
    plugin.logger.lines.clear()
    plugin.reload_scopes_menu()
    ((level, line),) = plugin.logger.lines
    assert level == expect_level and expect_text in line
    assert "using defaults" not in line


# B4: a mis-nested file can make an access key a stray field of the entry
# before it, a key can be pasted into a scopes list, or a string scopes value
# can be a key. None of them may reach the event log, which a read key can
# query. The warnings give counts and the entry, never the text.
@pytest.mark.parametrize("data", [
    {"tokens": {ADMIN_KEY: {"name": "a", "scopes": ["read"],
                            PHONE_KEY: {"name": "phone", "scopes": ["read"]}}}},
    {"tokens": {ADMIN_KEY: {"name": "a", "scopes": ["read", PHONE_KEY]}}},
    {"tokens": {ADMIN_KEY: {"name": "a", "scopes": PHONE_KEY}}},
    {"default_scopes": [PHONE_KEY], "tokens": {}},
    {"default_scopes": PHONE_KEY, "tokens": {}},
])
def test_a_key_misplaced_in_the_file_never_reaches_the_log(tmp_path, caplog, data):
    path = tmp_path / "scopes.json"
    _write(path, data)
    with caplog.at_level(logging.DEBUG):
        mgr = ScopeManager(str(path), logger=_logger("t-misplaced"))
        mgr.reload()
    text = "\n".join(r.getMessage() for r in caplog.records)
    assert "scopes.json" in text, "the case must log a warning"
    for key in (ADMIN_KEY, PHONE_KEY):
        for i in range(len(key) - 5):
            assert key[i:i + 6] not in text, "a fragment of a key reached the log"


def test_the_warnings_still_say_what_is_wrong_and_where(tmp_path, caplog):
    path = tmp_path / "scopes.json"
    _write(path, {"tokens": {ADMIN_KEY: {"name": "desk", "scopes": ["read", "Admin", "wirte"],
                                         "scope": ["x"]}}})
    with caplog.at_level(logging.WARNING):
        ScopeManager(str(path), logger=_logger("t-where"))
    text = "\n".join(r.getMessage() for r in caplog.records)
    assert "entry 1 ('desk') names 2 scopes this server does not know" in text
    assert "entry 1 ('desk') has 1 field that means nothing here" in text
