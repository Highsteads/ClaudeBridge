#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_plugin_dev_checks.py
# Description: plugin_check's html sweep keeps inside its time budget and
#              writes its scratch files in the plugin's cache folder, never the
#              default temp folder; plugin_refresh_deps restarts only an
#              enabled plugin and says so when it does not. Through the real
#              dispatcher.
# Author:      CliveS & Claude Opus 5.5
# Date:        07-12-2026
# Version:     1.0

import os
import plistlib
import subprocess
from types import SimpleNamespace

from conftest import dispatch_tool


def _bundle(tmp_path, blocks=0):
    bundle = tmp_path / "Widgets.indigoPlugin"
    res = bundle / "Contents" / "Resources"
    res.mkdir(parents=True)
    html = "".join(f"<script>var a{i} = {i};</script>\n" for i in range(blocks))
    (res / "index.html").write_text(html, encoding="utf-8")
    pk = bundle / "Contents" / "Packages"
    pk.mkdir()
    (pk / "3.13-pip-install-log-success.txt").write_text("ok", encoding="utf-8")
    with open(bundle / "Contents" / "Info.plist", "wb") as f:
        plistlib.dump({"CFBundleIdentifier": "com.example.widgets"}, f)
    return str(bundle)


def _handler(monkeypatch, bundle):
    from mcp_server.tools.plugin_dev_tools import plugin_dev_tools_handler as mod
    monkeypatch.setattr(mod, "_resolve_installed_bundle", lambda name: bundle)
    return mod, mod.PluginDevToolsHandler(data_provider=None)


def test_the_html_sweep_stays_inside_its_budget_and_out_of_tmp(tmp_path, monkeypatch):
    mod, handler = _handler(monkeypatch, _bundle(tmp_path, blocks=4))
    monkeypatch.setattr(mod, "_resolve_node", lambda: "/usr/local/bin/node")
    clock = [5000.0]
    monkeypatch.setattr(mod.time, "time", lambda: clock[0])
    timeouts, dirs = [], []

    def run(cmd, **kw):
        if "--version" in cmd:
            return SimpleNamespace(stdout="v24.0.0\n", stderr="", returncode=0)
        timeouts.append(kw["timeout"])
        dirs.append(os.path.dirname(cmd[-1]))
        clock[0] += kw["timeout"]            # a node that hangs to its limit
        raise subprocess.TimeoutExpired(cmd, kw["timeout"])

    monkeypatch.setattr(mod.subprocess, "run", run)
    out = dispatch_tool(tmp_path, "plugin_check",
                        {"plugin_name": "Widgets", "checks": ["html"]},
                        plugin_dev_tools_handler=handler)
    assert out["checks"]["html"]["success"] is True
    assert sum(timeouts) <= mod._NODE_CHECK_BUDGET_SECONDS
    cache = os.path.realpath(os.path.join(os.path.expanduser("~"), "Library", "Caches",
                                          "ClaudeBridge"))
    assert dirs and all(os.path.realpath(d).startswith(cache) for d in dirs)


def test_refresh_deps_does_not_restart_a_plugin_that_is_not_enabled(tmp_path, monkeypatch):
    mod, handler = _handler(monkeypatch, _bundle(tmp_path))
    restarted = []
    handler.restarter = restarted.append
    plugin = SimpleNamespace(pluginFolderPath="/x/Widgets.indigoPlugin",
                             isEnabled=lambda: False)
    monkeypatch.setattr(mod.indigo.server, "getPlugin", lambda pid: plugin)
    out = dispatch_tool(tmp_path, "plugin_refresh_deps",
                        {"plugin_name": "Widgets", "restart": True},
                        plugin_dev_tools_handler=handler)
    assert out["success"] is True and out["restarted"] is False
    assert "not enabled" in out["message"] and restarted == []
    assert out["markers_removed"] == ["3.13-pip-install-log-success.txt"]


def test_refresh_deps_restarts_an_enabled_plugin(tmp_path, monkeypatch):
    mod, handler = _handler(monkeypatch, _bundle(tmp_path))
    restarted = []
    handler.restarter = lambda pid: restarted.append(pid) or {
        "success": True, "started": True, "message": "Widgets restarted in 1 s."}
    plugin = SimpleNamespace(pluginFolderPath="/x/Widgets.indigoPlugin",
                             isEnabled=lambda: True)
    monkeypatch.setattr(mod.indigo.server, "getPlugin", lambda pid: plugin)
    out = dispatch_tool(tmp_path, "plugin_refresh_deps",
                        {"plugin_name": "Widgets", "restart": True},
                        plugin_dev_tools_handler=handler)
    assert out["restarted"] is True and restarted == ["com.example.widgets"]


def test_the_handler_itself_reads_restart_no_as_no(tmp_path, monkeypatch):
    # Audit C14: an in-process caller reaches the handler without the
    # dispatcher's coercion, so the handler must read "no" as no itself.
    mod, handler = _handler(monkeypatch, _bundle(tmp_path))
    asked = []
    monkeypatch.setattr(mod.indigo.server, "getPlugin", lambda pid: asked.append(pid))
    for word in ("no", "off", "0", "false"):
        out = handler.plugin_refresh_deps("Widgets", restart=word)
        assert out["success"] is True and out["restart_requested"] is False, word
    assert asked == []
