#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_quiet_and_clean_start.py
# Description: Starting up: one line in the event log, nothing left running when
#              the server cannot be built, the device's name and its Last
#              Activity, a device gone from the confirm list, and a scopes.json
#              that has gone since the plugin last ran.
# Author:      CliveS & Claude Opus 5.6
# Date:        22-12-2026
# Version:     1.0

import json
import logging
import sys
import threading
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from conftest import load_plugin_module
import test_plugin_lifecycle as _lc
from test_plugin_lifecycle import _bare
from mcp_server import orphan_prefs, runtime_config
from mcp_server.mcp_handler import MCPHandler
from mcp_server.security.scope_manager import ScopeManager

started = _lc.started  # the fixture, shared
_LOG = logging.getLogger("test-plugin-lifecycle")

A_KEY = "kX7pQ2mZ9vR4tL8wN3bY6cF1"


def _texts(caplog, level):
    return [r.getMessage() for r in caplog.records if r.levelno == level]


# ── A healthy start is one line ──────────────────────────────────────────────

def test_a_healthy_start_says_one_thing(started, caplog, monkeypatch):
    """The real handler, built with a real folder, not a stand-in."""
    p = started.plugin
    # As it would be on an established house: device there, files in place.
    monkeypatch.setattr(started.mod, "MCPHandler", MCPHandler)
    monkeypatch.setattr(p, "_init_webhooks", lambda: None)
    provider = MagicMock()
    provider.get_all_devices.return_value = []
    monkeypatch.setattr(started.mod, "IndigoDataProvider", lambda **k: provider)
    with caplog.at_level(logging.DEBUG):
        p.startup()
        handler = p.mcp_handler
        assert handler is not None, _texts(caplog, logging.ERROR)
        handler.stop()
    info = _texts(caplog, logging.INFO)
    assert len(info) == 1 and "is serving" in info[0], info


def test_a_device_starting_or_stopping_is_not_news(monkeypatch, caplog):
    mod = load_plugin_module()
    p = _bare(mod)
    dev = _lc._Dev()
    monkeypatch.setattr(sys.modules["indigo"], "server", SimpleNamespace(getTime=lambda: "now"))
    with caplog.at_level(logging.DEBUG, logger=_LOG.name):
        p.deviceStartComm(dev)
        p.deviceStopComm(dev)
    assert not _texts(caplog, logging.INFO)


def test_last_activity_is_not_touched_by_a_restart(monkeypatch):
    mod = load_plugin_module()
    p = _bare(mod)
    monkeypatch.setattr(sys.modules["indigo"], "server", SimpleNamespace(getTime=lambda: "now"))
    for states in ({}, {"lastActivity": "last week"}):
        dev = _lc._Dev(**states)
        p.deviceStartComm(dev)
        assert dev.states.get("lastActivity") == states.get("lastActivity")
        assert "lastActivity" not in dev.writes and dev.writes


# ── A server that cannot be built ────────────────────────────────────────────

@pytest.mark.parametrize("step", ["_init_handlers", "_build_tools", "_register_resources"])
def test_a_half_built_server_stops_what_it_started(monkeypatch, tmp_path, step):
    from mcp_server.common import exec_lock, output_clip
    before = set(threading.enumerate())
    listener, redactor = exec_lock._on_finished, output_clip._failure_redactor

    def _fail(self, *a, **k):
        raise RuntimeError("cannot be built")

    monkeypatch.setattr(MCPHandler, step, _fail)
    with pytest.raises(RuntimeError, match="cannot be built"):
        MCPHandler(data_provider=MagicMock(), logger=_LOG, change_log_dir=str(tmp_path / "log"))
    for thread in set(threading.enumerate()) - before:
        thread.join(10)
        assert not thread.is_alive(), thread.name
    assert (exec_lock._on_finished, output_clip._failure_redactor) in (
        (listener, redactor), (None, None))


# ── The device's name ────────────────────────────────────────────────────────

@pytest.mark.parametrize("taken,name", [
    ([], "Claude Bridge"), (["claude bridge"], "Claude Bridge"),
    (["Claude Bridge"], "Claude Bridge 2"),
    (["Claude Bridge", "Claude Bridge 2", "Claude Bridge 3"], "Claude Bridge 4")])
def test_the_device_takes_the_next_free_name(started, monkeypatch, caplog, taken, name):
    ind = sys.modules["indigo"]
    ind.devices.iter.return_value = []
    ind.devices.__iter__.side_effect = lambda: iter([SimpleNamespace(name=n) for n in taken])
    made = []

    def _create(protocol=None, name=None, deviceTypeId=None, pluginId=None, props=None):
        if name in taken:
            raise ValueError("NameNotUniqueError")
        made.append(name)

    monkeypatch.setattr(ind, "device", SimpleNamespace(create=_create), raising=False)
    monkeypatch.setattr(ind, "kProtocol", SimpleNamespace(Plugin="Plugin"), raising=False)
    with caplog.at_level(logging.INFO, logger=_LOG.name):
        started.plugin.startup()
    assert made == [name]
    assert any(f"'{name}'" in m for m in _texts(caplog, logging.INFO))


# ── The confirm list ─────────────────────────────────────────────────────────

def test_a_deleted_device_on_the_confirm_list_is_named(monkeypatch, caplog):
    mod = load_plugin_module()
    p = _bare(mod)
    for name in ("_mark_index_dirty", "_note_cache_change", "_webhook_entity_deleted"):
        monkeypatch.setattr(p, name, lambda *a: None)
    runtime_config.configure(confirm_devices="111, 222")
    try:
        with caplog.at_level(logging.WARNING, logger=_LOG.name):
            p.deviceDeleted(SimpleNamespace(id=333, name="Lamp"))
            assert not caplog.records
            p.deviceDeleted(SimpleNamespace(id=222, name="Side Door"))
        assert len(caplog.records) == 1
        said = caplog.records[0].getMessage()
        assert "'Side Door' (222)" in said and "Also confirm these devices" in said
    finally:
        runtime_config.configure(confirm_devices="")


@pytest.mark.parametrize("listed,said", [("111", 0), ("111 222", 1), ("", 0)])
def test_a_listed_device_gone_while_the_plugin_was_off(started, monkeypatch, caplog, listed, said):
    class _Devices(dict):
        def iter(self, _what):
            return [SimpleNamespace(deviceTypeId="mcpServer")]

        def subscribeToChanges(self):
            pass

    monkeypatch.setattr(sys.modules["indigo"], "devices", _Devices({111: object()}))
    started.plugin.confirm_devices = listed
    with caplog.at_level(logging.WARNING, logger=_LOG.name):
        started.plugin.startup()
    runtime_config.configure(confirm_devices="")
    warned = [m for m in _texts(caplog, logging.WARNING) if "no longer in Indigo" in m]
    assert len(warned) == said and all("222" in m and "111" not in m for m in warned)


# ── scopes.json ──────────────────────────────────────────────────────────────

def _manager(path, prefs, log="t-scopes-again"):
    logger = logging.getLogger(log)
    logger.setLevel(logging.DEBUG)
    return ScopeManager(str(path), logger, seen_before=prefs.get("seen", False),
                        note_seen=lambda seen: prefs.update(seen=seen))


def test_a_scopes_file_gone_since_the_last_run_leaves_read_only(tmp_path, caplog):
    path, prefs = tmp_path / "scopes.json", {}
    path.write_text(json.dumps({"tokens": {A_KEY: {"name": "cc", "scopes": ["read"]}}}))
    _manager(path, prefs)
    assert prefs == {"seen": True}
    path.unlink()
    with caplog.at_level(logging.ERROR):
        again = _manager(path, prefs)                       # the plugin starts again
    assert again.scopes_for_token(A_KEY) == {"read"}
    assert again.is_configured
    said = _texts(caplog, logging.ERROR)
    assert len(said) == 1 and str(path) in said[0] and "Stop Using scopes.json" in said[0]
    assert again.reload() is False and again.scopes_for_token(A_KEY) == {"read"}
    # And the way back, on purpose, which lasts.
    assert again.stop_using_file() is True and prefs == {"seen": False}
    assert again.scopes_for_token(A_KEY) == {"read", "write", "admin"}
    assert "admin" in _manager(path, prefs).scopes_for_token(A_KEY)


def test_the_way_back_does_nothing_while_the_file_is_there(tmp_path):
    path, prefs = tmp_path / "scopes.json", {}
    path.write_text(json.dumps({"tokens": {A_KEY: {"name": "cc", "scopes": ["read"]}}}))
    mgr = _manager(path, prefs)
    assert mgr.stop_using_file() is False
    assert mgr.scopes_for_token(A_KEY) == {"read"} and prefs == {"seen": True}


def test_a_broken_file_after_the_way_back_still_means_read_only(tmp_path):
    path, prefs = tmp_path / "scopes.json", {}
    path.write_text(json.dumps({"tokens": {A_KEY: {"scopes": ["read", "write", "admin"]}}}))
    mgr = _manager(path, prefs)
    path.unlink()
    assert mgr.stop_using_file() is True
    path.write_text("{broken")
    assert mgr.reload() is False and mgr.scopes_for_token(A_KEY) == {"read"}


def test_a_house_that_never_had_one_is_as_before(tmp_path):
    prefs = {}
    mgr = _manager(tmp_path / "scopes.json", prefs)
    assert mgr.scopes_for_token(A_KEY) == {"read", "write", "admin"} and prefs == {}


@pytest.mark.parametrize("scopes,warned", [
    (["admin"], True), (["write"], True), (["write", "admin"], True), (["read", "admin"], True),
    (["read"], False), (["read", "write"], False), (["read", "write", "admin"], False), ([], False)])
def test_a_key_that_can_change_and_not_look_is_warned_about(tmp_path, caplog, scopes, warned):
    path = tmp_path / "scopes.json"
    path.write_text(json.dumps({"tokens": {A_KEY: {"name": "phone", "scopes": scopes}}}))
    path.chmod(0o600)
    with caplog.at_level(logging.WARNING):
        _manager(path, {})
    said = _texts(caplog, logging.WARNING)
    assert bool(said) is warned
    assert all("phone" in m and A_KEY[:6] not in m for m in said)
    path.write_text(json.dumps({"default_scopes": scopes, "tokens": {}}))
    caplog.clear()
    with caplog.at_level(logging.WARNING):
        _manager(path, {})
    said = _texts(caplog, logging.WARNING)
    assert bool(said) is warned and all("default_scopes" in m for m in said)


@pytest.mark.parametrize("scopes,missing", [(["admin"], ['"read"', '"write"']),
                                            (["write"], ['"read"']), (["read", "admin"], ['"write"'])])
def test_every_missing_permission_is_named_in_one_warning(tmp_path, caplog, scopes, missing):
    path = tmp_path / "scopes.json"
    path.write_text(json.dumps({"tokens": {A_KEY: {"name": "phone", "scopes": scopes}}}))
    path.chmod(0o600)
    with caplog.at_level(logging.WARNING):
        _manager(path, {})
    (said,) = _texts(caplog, logging.WARNING)
    assert [w for w in ('"read"', '"write"') if w in said] == missing


# ── The plugin remembers ─────────────────────────────────────────────────────

def test_both_facts_reach_the_handler_and_are_saved_at_once(started, monkeypatch):
    p = started.plugin
    p.savePluginPrefs = MagicMock()
    p.pluginPrefs = {orphan_prefs.SCOPES_FILE_SEEN: "true"}
    p.startup()
    given = started.mod.MCPHandler.call_args.kwargs
    assert given["scopes_seen_before"] is True
    given["note_scopes_seen"](False)
    assert p.pluginPrefs[orphan_prefs.SCOPES_FILE_SEEN] is False
    once = started.setup.call_args.kwargs["mcp_json_once"]
    assert once.was_done is False
    once.note()
    assert p.pluginPrefs[orphan_prefs.MCP_JSON_ENTRY_ADDED] is True
    assert p.savePluginPrefs.call_count == 2
    once.first_telling()
    assert p.pluginPrefs[orphan_prefs.MCP_JSON_GONE_TOLD] is True
    del p._facts                                            # as after a restart
    p._configure_claude_code()
    again = started.setup.call_args.kwargs["mcp_json_once"]
    assert again.was_done is True and again.told is True
    once.forget()
    assert not any(p.pluginPrefs[k] for k in (orphan_prefs.MCP_JSON_ENTRY_ADDED,
                                              orphan_prefs.MCP_JSON_GONE_TOLD))


def test_saving_a_dialog_that_was_open_all_along_loses_neither_fact(started):
    p = started.plugin
    p.savePluginPrefs = MagicMock()
    p.indigo_log_handler = p.plugin_file_handler = logging.NullHandler()
    p._reconfigure_webhooks = lambda: None
    p.startup()
    p._remember({orphan_prefs.SCOPES_FILE_SEEN: True, orphan_prefs.MCP_JSON_ENTRY_ADDED: True})
    p.pluginPrefs = {}                                      # Indigo puts the old settings back
    try:
        p.closedPrefsConfigUi({}, False)
    finally:
        runtime_config.configure(confirm_devices="")
    assert p.pluginPrefs == {orphan_prefs.SCOPES_FILE_SEEN: True,
                             orphan_prefs.MCP_JSON_ENTRY_ADDED: True}


def test_what_the_plugin_remembers_is_never_cleared_out(monkeypatch):
    import os
    from conftest import SERVER_PLUGIN
    keys = (orphan_prefs.SCOPES_FILE_SEEN, orphan_prefs.MCP_JSON_ENTRY_ADDED,
            orphan_prefs.MCP_JSON_GONE_TOLD)
    prefs = dict.fromkeys(keys, True)
    assert orphan_prefs.purge_orphan_prefs(
        prefs, os.path.join(SERVER_PLUGIN, "PluginConfig.xml"), retired=keys) == []
    assert set(prefs) == set(keys)


def test_set_up_is_told_which_version_is_writing_the_script(started):
    started.plugin.startup()
    assert started.setup.call_args.kwargs["plugin_version"] == started.plugin.pluginVersion


def test_an_example_key_is_warned_about_with_the_box_unticked(started, caplog):
    """Indigo takes the guide's old example from anyone who has read the guide."""
    import os
    install = sys.modules["indigo"].server.getInstallFolderPath()
    os.makedirs(os.path.join(install, "Preferences"))
    with open(os.path.join(install, "Preferences", "secrets.json"), "w") as f:
        json.dump(["a-real-one-for-tests", "a-long-random-phrase-of-your-own"], f)
    p = started.plugin
    p.pluginPrefs = {"auto_configure_claude_code": "false"}
    with caplog.at_level(logging.DEBUG, logger=_LOG.name):
        p._configure_claude_code()
    (said,) = _texts(caplog, logging.ERROR)
    assert "Key 2 in Indigo's secrets.json" in said and "phrase" not in said
    started.setup.assert_not_called()


@pytest.mark.parametrize("text", [None, "", "{}", "[not json", '["a-real-one", 7]',
                                  '["odd\\nkey"]'])
def test_with_the_box_unticked_nothing_else_about_the_keys_is_said(started, caplog, text):
    import os
    folder = os.path.join(sys.modules["indigo"].server.getInstallFolderPath(), "Preferences")
    os.makedirs(folder)
    if text is not None:
        with open(os.path.join(folder, "secrets.json"), "w") as f:
            f.write(text)
    started.plugin.pluginPrefs = {"auto_configure_claude_code": "false"}
    with caplog.at_level(logging.DEBUG, logger=_LOG.name):
        started.plugin._configure_claude_code()
    assert not [r for r in caplog.records if r.levelno > logging.DEBUG]


def test_the_plugin_says_whether_it_writes_the_script(started):
    p = started.plugin
    assert p.writes_go_between() is True
    p._configure_claude_code({"auto_configure_claude_code": "false"})
    assert p.writes_go_between() is False
    p._configure_claude_code({"auto_configure_claude_code": "true"})
    assert p.writes_go_between() is True


def test_ticking_auto_configure_again_starts_afresh(started):
    p = started.plugin
    p.savePluginPrefs = MagicMock()
    p.startup()
    assert started.setup.call_args.kwargs["start_afresh"] is False
    p._configure_claude_code({"auto_configure_claude_code": "false"})
    p._configure_claude_code({"auto_configure_claude_code": "true"})
    assert started.setup.call_args.kwargs["start_afresh"] is True
    p._configure_claude_code({"auto_configure_claude_code": "true"})
    assert started.setup.call_args.kwargs["start_afresh"] is False


def test_the_stop_using_menu_item_is_wired_and_says_what_applies(monkeypatch, tmp_path, caplog):
    import os
    from conftest import SERVER_PLUGIN
    with open(os.path.join(SERVER_PLUGIN, "MenuItems.xml"), encoding="utf-8") as f:
        assert "<CallbackMethod>stop_using_scopes_menu</CallbackMethod>" in f.read()
    mod = load_plugin_module()
    p = _bare(mod)
    said = []
    monkeypatch.setattr(mod, "server_log", lambda text, **k: said.append(text))
    path = tmp_path / "scopes.json"
    path.write_text("{}")
    mgr = _manager(path, {})
    p.mcp_handler = SimpleNamespace(scope_manager=mgr)
    p.stop_using_scopes_menu()
    assert len(said) == 1 and str(path) in said[0] and mgr.is_configured
    path.unlink()
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger=_LOG.name):
        p.stop_using_scopes_menu()
    assert not mgr.is_configured and said[-1] == "Claude Bridge no longer uses scopes.json."
    assert ["every access key" in t for t in _texts(caplog, logging.WARNING)] == [True]


# ── A client's slip, and the starter file ────────────────────────────────────

def test_a_request_that_is_not_json_is_counted_and_not_called_an_error(tmp_path, caplog):
    handler = MCPHandler(data_provider=MagicMock(), logger=_LOG,
                         scopes_file=str(tmp_path / "scopes.json"))
    try:
        caplog.clear()
        with caplog.at_level(logging.DEBUG):
            reply = handler.handle_request("POST", {"Accept": "application/json"}, "{not json")
        assert json.loads(reply["content"])["error"]["code"] == -32700
        assert not [r for r in caplog.records if r.levelno > logging.DEBUG]
        assert handler.get_health_data()["tool_calls"]["not_valid_json_lifetime"] == 1
    finally:
        handler.stop()


def test_the_starter_file_says_when_it_takes_effect(monkeypatch, tmp_path):
    mod = load_plugin_module()
    p = _bare(mod)
    said = []
    monkeypatch.setattr(mod, "server_log", lambda text, **k: said.append(text))
    monkeypatch.setattr(sys.modules["indigo"], "server",
                        SimpleNamespace(getInstallFolderPath=lambda: str(tmp_path)))
    p.scaffold_scopes_menu()
    text = " ".join(said)
    assert "Nothing changes until" in text and "can only read" in text and "delete the file" in text


def test_a_refused_delete_says_not_to_do_it_another_way():
    from mcp_server.security import delete_gate
    with pytest.raises(delete_gate.DeleteDenied, match="Do not delete it another way"):
        delete_gate.check("delete_device", {"device_id": 1})
