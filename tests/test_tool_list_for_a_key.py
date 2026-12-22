#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_tool_list_for_a_key.py
# Description: A key that scopes.json limits is shown only the tools it may
#              call, and the confirm tool can be marked so that a person has to
#              approve it.
# Author:      CliveS & Claude Opus 5.6
# Date:        22-12-2026
# Version:     1.0

import json

import pytest

from mcp_server import registry, runtime_config
from mcp_server.security import ScopeManager
from mcp_server.security.scope_manager import required_scope_for, scopes_offering
from test_protocol_handle_request import _make_handler, _post

READ, WRITE, ADMIN, NONE = "r" * 24, "w" * 24, "a" * 24, "n" * 24
ALL = ["read", "write", "admin"]


def _handler(tmp_path, scopes=True):
    h = _make_handler(tmp_path)
    h.entity_index_manager = h.external_tools = None
    h._tools = {n: {"description": s.description, "inputSchema": {"type": "object", "properties": {}}}
                for n, s in registry.load().items()}
    if scopes:
        f = tmp_path / "scopes.json"
        f.write_text(json.dumps({"tokens": {
            READ: {"name": "reader", "scopes": ["read"]},
            WRITE: {"name": "writer", "scopes": ["read", "write"]},
            ADMIN: {"name": "owner", "scopes": ALL},
            NONE: {"name": "nothing", "scopes": []}}}), encoding="utf-8")
        h.scope_manager = ScopeManager(scopes_file=str(f), logger=h.logger)
    return h


def _listed(h, key):
    head = {"authorization": f"Bearer {key}"} if key else {}
    init = _post(h, {"jsonrpc": "2.0", "id": 1, "method": "initialize",
                     "params": {"protocolVersion": h.PROTOCOL_VERSION}}, head)
    head["mcp-session-id"] = init["headers"].get("Mcp-Session-Id", "")
    body = json.loads(_post(h, {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}, head)["content"])
    return {t["name"]: t for t in body.get("result", {}).get("tools", [])}


def test_each_key_sees_exactly_what_it_may_call(tmp_path):
    h = _handler(tmp_path)
    for key, scopes in ((READ, {"read"}), (WRITE, {"read", "write"}), (ADMIN, set(ALL))):
        want = {n for n in registry.load() if scopes_offering(n) & scopes}
        assert set(_listed(h, key)) == want
    reader, owner = _listed(h, READ), _listed(h, ADMIN)
    assert "home_status" in reader and "device_control" not in reader
    assert "execute_indigo_python" not in reader and "execute_indigo_python" in owner
    assert set(owner) == set(registry.load())
    assert _listed(h, NONE) == {}


def test_nothing_changes_without_scopes_json(tmp_path):
    h = _handler(tmp_path, scopes=False)
    assert set(_listed(h, None)) == set(registry.load())


def test_a_tool_is_offered_when_only_one_of_its_actions_is_allowed():
    mixed = [n for n, s in registry.load().items()
             if any(sc != s.scope for _, sc in s.action_scopes)]
    assert mixed, "no tool has an action with its own scope any more: this test needs a new example"
    for name in mixed:
        assert scopes_offering(name) > {required_scope_for(name)}
    assert scopes_offering("no_such_tool") == {"admin"}


@pytest.mark.parametrize("step, person, marked", [
    (True, False, False), (True, True, True), (True, "false", False), (False, True, False)])
def test_only_the_owners_choice_puts_a_person_in_the_way(tmp_path, monkeypatch, step, person, marked):
    monkeypatch.setitem(runtime_config._config, "confirm_step_enabled", step)
    monkeypatch.setitem(runtime_config._config, "confirm_by_person", person)
    tools = _listed(_handler(tmp_path), ADMIN)
    meta = tools["confirm"].get("_meta", {})
    assert meta.get("anthropic/requiresUserInteraction", False) is marked
    assert not any("_meta" in t for n, t in tools.items() if n != "confirm")


def test_it_is_off_until_chosen():
    assert runtime_config._DEFAULTS["confirm_by_person"] is False
