#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_search_automations.py
# Description: Wave 3 (3.13.0). search_entities finds triggers, schedules and
#              control pages by name and description when entity_types names
#              them, read from Indigo at the time of the search (the plugin is
#              not told when one is renamed, so the index keeps no copy). An
#              ordinary search keeps its old shape, and a collection that
#              cannot be read is named rather than reported as no match.
# Author:      CliveS & Claude Opus 5.5
# Date:        10-12-2026
# Version:     1.0

import logging
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from mcp_server.common.entity_index.main import EntityIndex
from mcp_server.tools.search_entities import automation_rows
from mcp_server.tools.search_entities.main import SearchEntitiesHandler


class Coll(dict):
    def __iter__(self):
        return iter(list(self.values()))


class PluginEventTrigger(SimpleNamespace):
    pass


class Schedule(SimpleNamespace):
    pass


@pytest.fixture
def server(monkeypatch):
    triggers = Coll({
        71: PluginEventTrigger(id=71, name="Front Door Opened", description="alarm chain",
                               folderId=3, enabled=True, pluginId="com.example.door",
                               pluginTypeId="opened",
                               pluginProps={"password": "not-for-search"}),
        72: PluginEventTrigger(id=72, name="Hall Motion", description="lights the landing",
                               folderId=0, enabled=False, pluginId="", pluginTypeId=""),
    })
    schedules = Coll({81: Schedule(id=81, name="Garage Lights Off", description="",
                                   folderId=4, enabled=True,
                                   nextExecution="2026-12-10 23:00:00")})
    pages = Coll({91: SimpleNamespace(id=91, name="Garage Panel", description="door page",
                                      folderId=0)})
    fake = SimpleNamespace(triggers=triggers, schedules=schedules, controlPages=pages)
    monkeypatch.setattr(automation_rows, "indigo", fake)
    return fake


def _handler():
    index = EntityIndex(logger=logging.getLogger("t"))
    index.load_entities(
        devices=[{"id": 1, "name": "Garage Door", "class": "RelayDevice", "deviceTypeId": "x",
                  "states": {}}],
        variables=[{"id": 2, "name": "garage_open", "value": "false"}],
        actions=[{"id": 3, "name": "Open Garage"}])
    return SearchEntitiesHandler(MagicMock(), index, logger=logging.getLogger("t"))


def test_triggers_schedules_and_pages_are_found_when_asked_for(server):
    out = _handler().search("garage", entity_types=["trigger", "schedule", "control_page"])
    res = out["results"]
    assert [r["name"] for r in res["schedules"]] == ["Garage Lights Off"]
    assert [r["name"] for r in res["control_pages"]] == ["Garage Panel"]
    assert res["triggers"] == []
    assert "devices" in res and res["devices"] == []        # not asked for
    sched = res["schedules"][0]
    assert sched["folder_id"] == 4 and sched["enabled"] is True
    assert sched["next_execution"] == "2026-12-10 23:00:00"


def test_a_description_finds_a_trigger_and_no_plugin_settings_are_returned(server):
    out = _handler().search("landing", entity_types=["trigger"])
    trig = out["results"]["triggers"][0]
    assert trig["id"] == 72 and trig["enabled"] is False
    out = _handler().search("front door", entity_types=["trigger"])
    trig = out["results"]["triggers"][0]
    assert trig["plugin_id"] == "com.example.door"
    assert "not-for-search" not in repr(out)


def test_an_ordinary_search_keeps_its_shape_and_reads_no_automations(server, monkeypatch):
    monkeypatch.setattr(automation_rows, "read_live",
                        lambda kinds: (_ for _ in ()).throw(AssertionError("read")))
    out = _handler().search("garage")
    assert set(out["results"]) == {"devices", "variables", "actions"}


def test_a_rename_is_seen_at_once(server):
    h = _handler()
    assert h.search("pantry", entity_types=["schedule"])["results"]["schedules"] == []
    server.schedules[81].name = "Pantry Lights Off"
    assert h.search("pantry", entity_types=["schedule"])["results"]["schedules"][0]["id"] == 81


def test_a_collection_that_cannot_be_read_is_named_not_called_empty(server, monkeypatch):
    class Broken:
        def __iter__(self):
            raise RuntimeError("server busy")
    monkeypatch.setattr(server, "triggers", Broken())
    out = _handler().search("nothing like it", entity_types=["trigger", "schedule"])
    assert out["unreadable"] == ["triggers"]
    assert "no_match" not in out and "note" not in out
    assert "proves nothing" in out["unreadable_note"]


def test_mixed_with_devices_both_come_back(server):
    out = _handler().search("garage", entity_types=["device", "control_page"])
    assert [r["name"] for r in out["results"]["devices"]] == ["Garage Door"]
    assert [r["name"] for r in out["results"]["control_pages"]] == ["Garage Panel"]


def test_a_reply_read_live_says_so_and_an_ordinary_one_does_not(server):
    assert _handler().search("garage", entity_types=["schedule"])["read_live"] == ["schedules"]
    assert "read_live" not in _handler().search("garage")


def test_a_search_read_live_is_never_kept_in_the_cache(server):
    import json
    from mcp_server.mcp_handler import MCPHandler
    live = json.dumps(_handler().search("garage", entity_types=["schedule"]))
    plain = json.dumps(_handler().search("garage"))
    assert MCPHandler._storable(live) is False
    assert MCPHandler._storable(plain) is True
    assert MCPHandler._storable(json.dumps({"success": False, "error": "x"})) is False
