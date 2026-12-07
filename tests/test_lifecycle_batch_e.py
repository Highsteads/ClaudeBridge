#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_lifecycle_batch_e.py
# Description: Start-up and Configure wording: connection URLs follow the web
#              server's real scheme and port, a start logs one summary line
#              after everything is up, a save with warnings does not claim
#              success, devices dropped from the confirm list are named, and
#              the plugin-provided tools menu says "tick", not "untick".
# Author:      CliveS & Claude Opus 5.5
# Date:        07-12-2026
# Version:     1.0

import logging
import sys
from types import SimpleNamespace
from unittest.mock import MagicMock

from conftest import load_plugin_module
import test_plugin_lifecycle as _lc
from test_plugin_lifecycle import _bare

started = _lc.started  # the fixture, shared

_LOG = logging.getLogger("test-plugin-lifecycle")


def _server(monkeypatch, url, **extra):
    ns = SimpleNamespace(getWebServerURL=lambda: url, getReflectorURL=lambda: None, **extra)
    monkeypatch.setattr(sys.modules["indigo"], "server", ns)


# ── 82 ───────────────────────────────────────────────────────────────────────

def test_connection_urls_use_the_web_servers_scheme_and_port(monkeypatch):
    mod = load_plugin_module()
    p = _bare(mod)
    _server(monkeypatch, "https://203.0.113.5:8443")
    urls = [u["url"] for u in p._get_mcp_client_urls()]
    assert urls
    for url in urls:
        assert url.startswith("https://") and ":8443/" in url, url


def test_connection_urls_keep_the_old_default_when_indigo_cannot_say(monkeypatch):
    mod = load_plugin_module()
    p = _bare(mod)
    _server(monkeypatch, "")
    assert p._get_mcp_client_urls()[0]["url"].startswith("http://localhost:8176/")


# ── 156 ──────────────────────────────────────────────────────────────────────

def test_start_logs_one_summary_line_once_everything_is_up(started, caplog, monkeypatch):
    p = started.plugin
    monkeypatch.setattr(p, "_get_mcp_client_urls", lambda: [
        {"label": "Localhost", "url": "http://localhost:8176/message/x/mcp/"}])
    with caplog.at_level(logging.DEBUG, logger=_LOG.name):
        p.startup()
    info = [r.getMessage() for r in caplog.records if r.levelno == logging.INFO]
    assert not any(m.rstrip().endswith(" ready") for m in info), info
    summary = [m for m in info if "is serving" in m]
    assert len(summary) == 1 and "http://localhost:8176/message/x/mcp/" in summary[0]
    assert info.index(summary[0]) == len(info) - 1, "the summary is not the last line"


def _saving(mod, monkeypatch, apply):
    p = _bare(mod)
    monkeypatch.setattr(p, "_apply_prefs", apply)
    return p


def test_a_save_with_warnings_does_not_claim_success(monkeypatch, caplog):
    mod = load_plugin_module()
    p = _saving(mod, monkeypatch, lambda v: _LOG.warning("Could not apply webhook settings: x"))
    with caplog.at_level(logging.INFO, logger=_LOG.name):
        p.closedPrefsConfigUi({}, False)
    text = "\n".join(r.getMessage() for r in caplog.records)
    assert "successfully" not in text
    assert "1 warning(s)" in text


def test_a_clean_save_still_says_so(monkeypatch, caplog):
    mod = load_plugin_module()
    p = _saving(mod, monkeypatch, lambda v: None)
    with caplog.at_level(logging.INFO, logger=_LOG.name):
        p.closedPrefsConfigUi({}, False)
    assert "successfully" in caplog.records[-1].getMessage()


# ── 80 ───────────────────────────────────────────────────────────────────────

def test_devices_dropped_from_the_confirm_list_are_named(monkeypatch, caplog):
    mod = load_plugin_module()
    p = _bare(mod)
    devices = {12345678: SimpleNamespace(name="Landing Lamp"),
               23456789: SimpleNamespace(name="Front Door Lock")}
    monkeypatch.setattr(sys.modules["indigo"], "devices", devices)
    with caplog.at_level(logging.INFO, logger=_LOG.name):
        p._log_confirm_list_change("12345678 23456789", "12345678")
    warned = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warned) == 1 and "'Front Door Lock' (23456789)" in warned[0]
    assert "Landing Lamp" not in warned[0]


def test_an_unchanged_confirm_list_logs_nothing(monkeypatch, caplog):
    mod = load_plugin_module()
    p = _bare(mod)
    monkeypatch.setattr(sys.modules["indigo"], "devices", {})
    with caplog.at_level(logging.DEBUG, logger=_LOG.name):
        p._log_confirm_list_change("12345678, 23456789", "23456789 12345678")
    assert not caplog.records


# ── 155 ──────────────────────────────────────────────────────────────────────

def test_the_provider_menu_says_tick_to_allow_writes(monkeypatch):
    mod = load_plugin_module()
    p = _bare(mod)
    logged = []
    _server(monkeypatch, "", log=lambda text, **k: logged.append(text))
    p.mcp_handler = MagicMock()
    p.mcp_handler.external_tools.summary.return_value = ["example.plugin: one tool"]
    p.external_tools_allow_writes = False
    p.print_external_tools_menu()
    assert "untick" not in logged[0] and "tick 'Allow plugin-provided tools" in logged[0]
