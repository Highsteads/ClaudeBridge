#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_search_honesty.py
# Description: search_entities must call a near miss a near miss: a name that
#              only looks like the query, a query that holds a state word but
#              applies no filter, and an index that has not loaded yet.
# Author:      CliveS & Claude Opus 5.5
# Date:        07-12-2026
# Version:     1.0
#
# Deep review 07-12-2026, findings 31, 32 and 128. Every test goes through
# MCPHandler's dispatcher (conftest.dispatch_tool) with a real
# SearchEntitiesHandler over a real EntityIndex.

import logging

import pytest

from conftest import dispatch_tool
from mcp_server.common.entity_index.main import EntityIndex
from mcp_server.tools.search_entities.main import SearchEntitiesHandler

_LOG = logging.getLogger("test-search-honesty")

_DEVICES = [
    {"id": 418230571, "name": "Bedroom 3 Lamp", "description": "", "model": "Dimmer",
     "type": "dimmer", "onState": True},
    {"id": 418230572, "name": "Landing One", "description": "", "model": "Relay",
     "type": "relay", "onState": False},
    {"id": 418230573, "name": "Front Door Lock", "description": "", "model": "Lock",
     "type": "relay", "onState": True},
    {"id": 418230574, "name": "Kitchen Lights", "description": "", "model": "Dimmer",
     "type": "dimmer", "onState": False},
    {"id": 418230575, "name": "Hall Heater", "description": "warm air blower",
     "model": "Relay", "type": "relay", "onState": False},
]


class _Provider:
    def __init__(self, devices):
        self._by_id = {d["id"]: d for d in devices}

    def get_device(self, dev_id):
        return dict(self._by_id[dev_id]) if dev_id in self._by_id else None

    def get_variable(self, var_id):
        return None


def _handler(devices=_DEVICES, ready=None):
    index = EntityIndex(logger=_LOG)
    index.load_entities(devices, [], [])
    extra = {} if ready is None else {"ready": ready}
    return SearchEntitiesHandler(data_provider=_Provider(devices), entity_index=index,
                                 logger=_LOG, **extra)


def _search(tmp_path, handler, **args):
    return dispatch_tool(tmp_path, "search_entities", args, search_handler=handler)


# ── 31: a fuzzy look-alike is a near miss, whatever its ratio ───────────────

@pytest.mark.parametrize("query,neighbour", [
    ("bedroom 2 lamp", "Bedroom 3 Lamp"),     # ratio 0.93
    ("landing two", "Landing One"),           # 0.82
    ("back door lock", "Front Door Lock"),    # 0.69
])
def test_fuzzy_lookalike_is_labelled_a_near_miss(tmp_path, query, neighbour):
    reply = _search(tmp_path, _handler(), query=query, entity_types=["devices"])
    devices = reply["results"]["devices"]
    hit = next(d for d in devices if d["name"] == neighbour)
    assert hit.get("partial_match") is True
    assert reply.get("no_match") is True
    assert "near misses" in reply.get("note", "")
    assert not any("_fuzzy" in d or "_match_kind" in d for d in devices)


def test_description_hit_still_counts_as_an_answer(tmp_path):
    reply = _search(tmp_path, _handler(), query="warm air blower", entity_types=["devices"])
    hit = reply["results"]["devices"][0]
    assert hit["name"] == "Hall Heater"
    assert "partial_match" not in hit
    assert "no_match" not in reply


def test_exact_name_is_not_a_near_miss(tmp_path):
    reply = _search(tmp_path, _handler(), query="Bedroom 3 Lamp", entity_types=["devices"])
    hit = reply["results"]["devices"][0]
    assert hit["name"] == "Bedroom 3 Lamp" and "partial_match" not in hit


def test_control_by_name_refuses_a_lone_fuzzy_lookalike(tmp_path):
    from mcp_server.toolsets.devices import resolve_device_for_control
    only = {"id": 418230571, "name": "Hall Lamps", "relevance_score": 0.95,
            "partial_match": True}
    device, refusal = resolve_device_for_control("hall lamp", [only])
    assert device is None and refusal["success"] is False


# ── 32: a state WORD applies no filter, so it must not hide the labels ──────

def test_state_word_without_filter_keeps_the_labels(tmp_path):
    reply = _search(tmp_path, _handler(), query="back door open", entity_types=["devices"])
    devices = reply["results"]["devices"]
    assert devices, "the look-alike lock should still be listed"
    assert all(d.get("partial_match") is True for d in devices)
    assert reply.get("no_match") is True


def test_applied_state_filter_still_skips_the_labels(tmp_path):
    reply = _search(tmp_path, _handler(), query="lamp", entity_types=["devices"],
                    state_filter={"onState": True})
    names = [d["name"] for d in reply["results"]["devices"]]
    assert "Bedroom 3 Lamp" in names
    assert "no_match" not in reply


# ── 128: an index that has not loaded must not say 'Nothing matched' ───────

def test_search_refuses_until_the_index_has_loaded(tmp_path):
    handler = _handler(devices=[], ready=lambda: False)
    reply = _search(tmp_path, handler, query="Bedroom 3 Lamp")
    text = str(reply)
    assert "Nothing matched" not in text
    assert "not finished loading" in text


def test_control_by_name_refuses_while_the_index_loads(tmp_path):
    from unittest.mock import MagicMock
    handler = _handler(devices=[], ready=lambda: False)
    ctl = MagicMock()
    reply = dispatch_tool(tmp_path, "device_control",
                          {"device": "Bedroom 3 Lamp", "action": "on"},
                          search_handler=handler, device_control_handler=ctl)
    assert "not finished loading" in str(reply)
    assert not ctl.method_calls


def test_manager_is_ready_only_after_a_load():
    from mcp_server.common.entity_index import EntityIndexManager

    class _P:
        def get_all_entities_for_index(self):
            return {"devices": [], "variables": [], "actions": []}

    m = EntityIndexManager(_P(), logger=_LOG, update_interval=0)
    m._initialize_entity_index()
    assert m.is_ready() is False
    m.update_now()
    assert m.is_ready() is True
