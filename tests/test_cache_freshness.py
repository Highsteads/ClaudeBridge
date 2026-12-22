#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_cache_freshness.py
# Description: Three ways the read cache used to serve stale answers: the
#              script readers were cached though scripts change outside Claude
#              Bridge, a variable rename or move never told the cache, and a
#              background exec job that changed things after its call returned
#              left answers cached from before it.
# Author:      CliveS & Claude Opus 5.5
# Date:        24-09-2026
# Version:     1.0

import logging
import threading
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

import small_house as house
from conftest import FakeDevice, load_plugin_module
from mcp_server import registry
from mcp_server.common import exec_lock
from mcp_server.common.tool_cache import ToolCache
from mcp_server.mcp_handler import MCPHandler

_LOG = logging.getLogger("test-cache-freshness")


@pytest.mark.parametrize("name", ["read_script", "list_python_scripts"])
def test_the_script_readers_are_not_cached(name):
    assert registry.spec_for(name).cacheable is False
    cache = ToolCache(default_ttl=60, logger=_LOG)
    first, _ = cache.get_or_compute(name, {}, lambda: "old source")
    second, hit = cache.get_or_compute(name, {}, lambda: "new source")
    assert (first, second, hit) == ("old source", "new source", False)


# ── a variable rename or move ────────────────────────────────────────────────

def _plugin():
    mod = load_plugin_module()
    p = object.__new__(mod.Plugin)
    p.pluginId = "com.clives.indigoplugin.claudebridge"
    p.logger = _LOG
    cache = MagicMock()
    p.mcp_handler = SimpleNamespace(entity_index_manager=MagicMock(), tool_cache=cache)
    p.webhooks_enabled = False
    p.webhook_manager = None
    p.webhook_dispatcher = None
    return p, cache


def _var(**kw):
    base = dict(id=5, name="house_mode", folderId=0, readOnly=False, value="home")
    base.update(kw)
    return FakeDevice(**base)


@pytest.mark.parametrize("change", [{"name": "house_mode_old"}, {"folderId": 99}])
def test_a_rename_or_move_marks_the_variable_domain(change):
    p, cache = _plugin()
    p.variableUpdated(_var(), _var(**change))
    cache.note_external_change.assert_called_with("variable")


def test_a_value_change_still_marks_it_and_a_non_change_does_not():
    p, cache = _plugin()
    p.variableUpdated(_var(), _var(value="away"))
    assert cache.note_external_change.call_count == 1
    p.variableUpdated(_var(), _var())
    assert cache.note_external_change.call_count == 1


# ── a background exec job finishing ──────────────────────────────────────────

@pytest.fixture
def clean_jobs():
    exec_lock.reset_for_tests()
    yield
    exec_lock.set_finish_listener(None)
    exec_lock.reset_for_tests()


def test_a_job_that_finishes_after_its_call_clears_the_cache(clean_jobs):
    h = object.__new__(MCPHandler)
    h.logger = _LOG
    h.tool_cache = ToolCache(default_ttl=60, logger=_LOG)
    exec_lock.set_finish_listener(h._on_exec_job_finished)

    release = threading.Event()
    job, refusal = exec_lock.start("execute_indigo_python", "", lambda: (release.wait(5), {"success": True})[1])
    assert refusal is None
    # The call "returns" while the job runs on; a read is cached in between.
    assert exec_lock.wait(job, 0)["status"] == "running"
    h.tool_cache.get_or_compute("list_devices", {}, lambda: "before the job")
    assert h.tool_cache.get_or_compute("list_devices", {}, lambda: "x")[1] is True

    release.set()
    job.done.wait(5)
    job.thread.join(5)
    value, hit = h.tool_cache.get_or_compute("list_devices", {}, lambda: "after the job")
    assert (value, hit) == ("after the job", False)


def test_stop_removes_only_its_own_listener(clean_jobs):
    h = object.__new__(MCPHandler)
    h.logger = _LOG
    h.tool_cache = ToolCache(default_ttl=60, logger=_LOG)
    h.entity_index_manager = None
    exec_lock.set_finish_listener(h._on_exec_job_finished)
    h.stop()
    assert exec_lock._on_finished is None

    other = MagicMock()
    exec_lock.set_finish_listener(other)
    h.stop()
    assert exec_lock._on_finished is other


# ── answers Indigo sends no change for ───────────────────────────────────────

def test_an_answer_indigo_sends_no_change_for_is_not_cached():
    told = registry.CHANGE_DOMAINS | registry.TTL_ONLY_BUCKETS
    for name in registry.cacheable_names():
        unheard = registry.spec_for(name).reads - told
        # A search that reads triggers or schedules is never stored.
        assert not unheard or name == "search_entities", f"{name} is cached and shows {unheard}"


@pytest.fixture()
def desk(monkeypatch, tmp_path):
    yield from house.whole(monkeypatch, tmp_path, cache_ttl_seconds=60)


def _read(desk, tool, args=None, **headers):
    return desk.h._handle_tools_call(1, {"name": tool, "arguments": args or {}},
                                     headers={**house.AUTH, **headers})["result"]


@pytest.mark.parametrize("tool", ["list_variable_folders", "list_variables"])
def test_a_variable_folder_renamed_in_the_client_is_seen_at_once(desk, tool):
    assert "Example Folder" in _read(desk, tool)["content"][0]["text"]
    desk.indigo.variables.folders[0].name = "Renamed Folder"
    assert "Renamed Folder" in _read(desk, tool)["content"][0]["text"]


def test_a_no_cache_read_replaces_the_stored_answer(desk):
    device = desk.indigo.devices.items[house.RELAY]
    args = {"device_id": house.RELAY}
    assert "Example Relay" in _read(desk, "get_device_by_id", args)["content"][0]["text"]
    device.name = "New Name"
    plain = _read(desk, "get_device_by_id", args)
    assert plain["_meta"]["cache_hit"] is True          # nobody told the cache
    fresh = _read(desk, "get_device_by_id", args, **{"cache-control": "no-cache"})
    assert fresh["_meta"]["cache_hit"] is False
    after = _read(desk, "get_device_by_id", args)
    assert after["_meta"]["cache_hit"] is True
    assert "New Name" in fresh["content"][0]["text"] and "New Name" in after["content"][0]["text"]


def test_a_no_cache_read_that_spans_a_change_or_fails_leaves_nothing_behind():
    cache = ToolCache(default_ttl=60, logger=_LOG)
    read = lambda value, **kw: cache.get_or_compute("list_devices", {}, value, **kw)   # noqa: E731
    read(lambda: "old")

    def changing():
        cache.note_external_change("device")
        return "half old"
    assert read(changing, no_cache=True) == ("half old", False)
    assert read(lambda: "new") == ("new", False)

    assert read(lambda: "bad", no_cache=True, cache_ok=lambda _: False) == ("bad", False)
    assert read(lambda: "newer") == ("newer", False)


def test_a_change_to_the_plugins_own_device_marks_the_device_domain():
    p, cache = _plugin()
    p._handle_mcp_server_device_update = MagicMock()
    own = dict(id=9, name="Server", pluginId=p.pluginId, deviceTypeId="mcpServer", enabled=True)
    p.deviceUpdated(FakeDevice(**own), FakeDevice(**{**own, "enabled": False}))
    cache.note_external_change.assert_called_once_with("device")


# ── a device folder renamed in the client ────────────────────────────────────

def test_a_list_by_folder_is_not_kept_past_a_rename_of_the_folder(desk):
    old, new = "Example Room", "Renamed Room"
    desk.indigo.devices.folders[0].name = old
    first = _read(desk, "list_devices", {"folder": old})
    assert first["isError"] is False
    assert _read(desk, "list_devices", {"folder": old})["_meta"]["cache_hit"] is True
    desk.indigo.devices.folders[0].name = new
    assert _read(desk, "list_devices", {"folder": old})["isError"] is True
    assert _read(desk, "list_devices", {"folder": new})["isError"] is False


def test_a_folder_renamed_while_an_answer_is_worked_out_keeps_it_from_the_cache():
    names = {1: "Old"}
    cache = ToolCache(default_ttl=60, logger=_LOG, folder_names=lambda: dict(names))

    def renamed():
        names[1] = "New"
        return "half old"
    assert cache.get_or_compute("list_devices", {}, renamed) == ("half old", False)
    assert cache.get_or_compute("list_devices", {}, lambda: "new") == ("new", False)
    assert cache.get_or_compute("list_devices", {}, lambda: "x") == ("new", True)


def test_an_answer_with_no_devices_in_it_does_not_look_at_the_folders():
    looks = []
    cache = ToolCache(default_ttl=60, logger=_LOG, folder_names=lambda: looks.append(1))
    cache.get_or_compute("get_variable_by_id", {}, lambda: "v")
    assert looks == []


def test_a_search_finds_a_device_by_the_new_name_of_its_folder(desk):
    folder = desk.indigo.devices.folders[0]
    manager = desk.h.entity_index_manager
    manager._warmup_thread.join(10)
    folder.name = "Orangery"
    assert "Example Relay" in _read(desk, "search_entities", {"query": "orangery"})["content"][0][
        "text"]
    folder.name = "Scullery"
    text = _read(desk, "search_entities", {"query": "scullery"})["content"][0]["text"]
    assert "Example Relay" in text
    text = _read(desk, "search_entities", {"query": "orangery"})["content"][0]["text"]
    assert "Example Relay" not in text


def test_a_search_does_not_rebuild_when_no_folder_changed_or_they_cannot_be_read(desk):
    manager = desk.h.entity_index_manager
    manager._warmup_thread.join(10)
    manager.refresh_if_dirty()
    assert manager.refresh_if_dirty() is False
    for unknown in ({}, None):
        manager.data_provider.device_folder_names = lambda: unknown
        assert manager.refresh_if_dirty() is False


# ── the home view and the plugins it names ──────────────────────────────────

def test_the_home_view_is_worked_out_again_each_time(desk):
    """It names the plugins that are not running, and Indigo does not say when
    one starts, so a kept copy would go on saying that a mended one is down."""
    assert "home_status" not in registry.cacheable_names()
    assert [(_read(desk, "home_status").get("_meta") or {}).get("cache_hit", False)
            for _ in range(2)] == [False, False]


# ── A command that fails may still have changed something ────────────────────

def test_a_failed_command_still_drops_what_was_stored(desk, monkeypatch):
    device = desk.indigo.devices.items[house.RELAY]
    args = {"device_id": house.RELAY}
    _read(desk, "get_device_by_id", args)
    assert _read(desk, "get_device_by_id", args)["_meta"]["cache_hit"] is True

    def half_done(*a, **k):
        device.name = "Changed On The Way"
        raise RuntimeError("the device did not answer")
    monkeypatch.setattr(desk.indigo.device, "turnOff", half_done)
    assert _read(desk, "device_control", {"device": house.RELAY, "action": "off"})["isError"]
    after = _read(desk, "get_device_by_id", args)
    assert after["_meta"]["cache_hit"] is False
    assert "Changed On The Way" in after["content"][0]["text"]
