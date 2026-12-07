#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_client_setup_batch_e.py
# Description: Claude Code auto-setup, run against temporary folders: a start
#              that reads no key keeps the deployed proxy's working key, the
#              settings.json entry is added once and a removal is respected,
#              the dotfiles are replaced in one step keeping their mode, and
#              the HTTP entry keeps an https host and brackets an IPv6 one.
# Author:      CliveS & Claude Opus 5.5
# Date:        07-12-2026
# Version:     1.0

import json
import os
import stat

import pytest

from mcp_server import client_setup
import test_client_setup as _cs
from test_client_setup import _run, _token_in, _write_secrets

env = _cs.env          # the fixture, shared

MCP_PATH = "/message/com.clives.indigoplugin.claudebridge/mcp/"


# ── 77 / 117 ────────────────────────────────────────────────────────────────

def test_a_start_with_no_key_keeps_the_working_proxy(env):
    _write_secrets(env, ["working-key-1"])
    _run(env)
    assert _token_in(env.proxy) == "working-key-1"
    (env.install / "Preferences" / "secrets.json").write_text("")     # mid-edit
    changed = _run(env)
    assert _token_in(env.proxy) == "working-key-1"
    assert "proxy script" not in changed
    assert "keeps the key it already had" in env.rec.text("ERROR")
    assert stat.S_IMODE(os.stat(env.proxy).st_mode) == 0o600


def test_a_bundle_without_a_token_line_leaves_the_working_proxy(env):
    _write_secrets(env, ["working-key-1"])
    _run(env)
    before = env.proxy.read_text(encoding="utf-8")
    (env.bundle / "indigo_mcp_proxy.py").write_text("TOKEN_RENAMED = ''\n", encoding="utf-8")
    _run(env)
    assert env.proxy.read_text(encoding="utf-8") == before


def test_with_no_key_anywhere_the_placeholder_is_still_an_error(env):
    changed = _run(env)
    assert "proxy script" not in changed
    assert "No bearer token" in env.rec.text("ERROR")


# ── 76 ───────────────────────────────────────────────────────────────────────

def _settings(env):
    return env.home / ".claude" / "settings.json"


def test_the_settings_entry_is_added_once_and_a_removal_is_respected(env):
    _write_secrets(env, ["t"])
    _run(env)
    data = json.loads(_settings(env).read_text())
    assert "indigo-mcp" in data["enabledMcpjsonServers"]
    data["enabledMcpjsonServers"].remove("indigo-mcp")
    _settings(env).write_text(json.dumps(data))
    changed = _run(env)
    assert "~/.claude/settings.json" not in changed
    assert "indigo-mcp" not in json.loads(_settings(env).read_text())["enabledMcpjsonServers"]


def test_an_entry_the_user_already_had_counts_as_added(env):
    _settings(env).parent.mkdir()
    _settings(env).write_text(json.dumps({"enabledMcpjsonServers": ["indigo-mcp"]}))
    _write_secrets(env, ["t"])
    _run(env)
    _settings(env).write_text(json.dumps({"enabledMcpjsonServers": []}))
    _run(env)
    assert json.loads(_settings(env).read_text())["enabledMcpjsonServers"] == []


# ── 78 ───────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("mode", [0o644, 0o600])
def test_a_rewritten_dotfile_keeps_its_mode(env, mode):
    mcp = env.home / ".mcp.json"
    mcp.write_text(json.dumps({"mcpServers": {"other": {"command": "x"}}}))
    os.chmod(mcp, mode)
    _write_secrets(env, ["t"])
    _run(env)
    assert stat.S_IMODE(os.stat(mcp).st_mode) == mode
    assert set(json.loads(mcp.read_text())["mcpServers"]) == {"other", "indigo-mcp"}


def test_a_failed_replace_leaves_the_old_file_whole(env, monkeypatch):
    mcp = env.home / ".mcp.json"
    original = json.dumps({"mcpServers": {"other": {"command": "x"}}})
    mcp.write_text(original)

    real_replace = os.replace

    def _fail(src, dst, *a, **k):
        if str(dst).endswith(".mcp.json"):
            raise OSError(28, "No space left on device")
        return real_replace(src, dst, *a, **k)

    monkeypatch.setattr(client_setup.os, "replace", _fail)
    _write_secrets(env, ["t"])
    _run(env)
    assert mcp.read_text() == original
    assert [p.name for p in env.home.iterdir() if p.name.endswith(".tmp")] == []


# ── 118 / 176 ────────────────────────────────────────────────────────────────

def test_an_https_entry_keeps_the_certificates_host(monkeypatch):
    monkeypatch.setattr(client_setup.socket, "gethostname", lambda: "Indigo-Mac")
    entry = client_setup.mcp_entry("/x/proxy.py", "http", "https://indigo-mac.local:8176")
    assert entry["url"] == f"https://indigo-mac.local:8176{MCP_PATH}"


def test_an_http_entry_on_this_mac_is_still_localhost(monkeypatch):
    monkeypatch.setattr(client_setup.socket, "gethostname", lambda: "Indigo-Mac")
    entry = client_setup.mcp_entry("/x/proxy.py", "http", "http://indigo-mac.local:8176")
    assert entry["url"] == f"http://localhost:8176{MCP_PATH}"


def test_an_ipv6_host_gets_its_brackets_back():
    entry = client_setup.mcp_entry("/x/proxy.py", "http", "http://[2001:db8::5]:8176")
    assert entry["url"] == f"http://[2001:db8::5]:8176{MCP_PATH}"
