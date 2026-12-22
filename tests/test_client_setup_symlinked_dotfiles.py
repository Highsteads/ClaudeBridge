#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_client_setup_symlinked_dotfiles.py
# Description: A dotfile kept as a symbolic link (in a repository or a synced
#              folder) stays a link when Claude Bridge updates it: the file the
#              link points at is replaced, through one link or a chain of two,
#              and keeps its mode. Audit E2: 3.12.6 put a plain file in place
#              of the link, so later edits went to a copy.
# Author:      CliveS & Claude Opus 5.5
# Date:        07-12-2026
# Version:     1.0

import json
import logging
import os
import stat

import pytest

from mcp_server import client_setup

_LOG = logging.getLogger("test-client-setup-symlinks")


def _linked(tmp_path, name, hops):
    """home/<name> as a chain of `hops` links ending at a real file kept
    elsewhere; returns (home, the real file)."""
    home = tmp_path / "home"
    store = tmp_path / "dotfiles-repo"
    home.mkdir()
    store.mkdir()
    real = store / name.replace("/", "_")
    link = home / name
    link.parent.mkdir(parents=True, exist_ok=True)
    target = real
    for hop in range(hops - 1):
        middle = store / f"hop{hop}-{real.name}"
        middle.symlink_to(target)
        target = middle
    link.symlink_to(target)
    return home, link, real


@pytest.mark.parametrize("hops", [1, 2])
def test_a_symlinked_settings_file_stays_a_link(tmp_path, hops):
    home, link, real = _linked(tmp_path, ".claude/settings.json", hops)
    real.write_text(json.dumps({"theme": "dark"}), encoding="utf-8")
    os.chmod(real, 0o640)
    assert client_setup.update_claude_settings(home, _LOG) is True
    assert link.is_symlink()
    data = json.loads(real.read_text(encoding="utf-8"))
    assert data["theme"] == "dark"
    assert client_setup.SERVER_KEY in data["enabledMcpjsonServers"]
    assert stat.S_IMODE(os.stat(real).st_mode) == 0o640
    assert not [p for p in real.parent.iterdir() if p.name.endswith(".tmp")]


@pytest.mark.parametrize("hops", [1, 2])
def test_a_symlinked_mcp_json_stays_a_link(tmp_path, hops):
    home, link, real = _linked(tmp_path, ".mcp.json", hops)
    real.write_text(json.dumps({"mcpServers": {"other": {"command": "x"}}}), encoding="utf-8")
    assert client_setup.update_mcp_json(home, tmp_path / "proxy.py", _LOG) == "added"
    assert link.is_symlink()
    data = json.loads(real.read_text(encoding="utf-8"))
    assert set(data["mcpServers"]) == {"other", client_setup.SERVER_KEY}


def test_a_plain_file_is_still_replaced_in_place(tmp_path):
    path = tmp_path / "plain.json"
    path.write_text("{}", encoding="utf-8")
    client_setup.write_keeping_mode(path, '{"a": 1}\n')
    assert not path.is_symlink() and json.loads(path.read_text()) == {"a": 1}
