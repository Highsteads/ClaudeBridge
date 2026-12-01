#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_confirm_gate.py
# Description: The confirm step (3.12.0): which devices and automations are
#              gated, the single-use tokens, and the whole round trip through
#              the real dispatcher, where nothing runs until `confirm`.
# Author:      CliveS & Claude Opus 5.5
# Date:        01-12-2026
# Version:     1.0

import json
import logging
import threading
from collections import deque
from types import SimpleNamespace

import pytest

from mcp_server import runtime_config
from mcp_server.common.tool_cache import ToolCache
from mcp_server.mcp_handler import MCPHandler
from mcp_server.security import RateLimiter, ScopeManager, confirm_gate
from mcp_server.tools.search_entities.result_formatter import ResultFormatter

_LOG = logging.getLogger("test-confirm")


class Devices(dict):
    """Enough of indigo.devices: `in`, [] and iteration over the objects."""

    def __iter__(self):
        return iter(self.values())


def _dev(did, name, sub="", **owner):
    return SimpleNamespace(id=did, name=name, subType=sub, ownerProps=dict(owner),
                           pluginProps={}, globalProps={})


LOCK = _dev(100000101, "Front Door Lock", IsLockSubType=True)
GARAGE = _dev(100000102, "Garage Opener", sub="Garage Controller")
FIRE = _dev(100000103, "Fire Plug")
LAMP = _dev(100000104, "Hall Lamp")
MARKED = SimpleNamespace(id=100000105, name="Boiler", subType="", ownerProps={}, pluginProps={},
                         globalProps={"com.perceptiveautomation.webserver": {"MCPMustConfirm": True}})

GROUPS = {
    100000201: SimpleNamespace(id=100000201, name="Open Garage"),
    100000202: SimpleNamespace(id=100000202, name="Evening Lights"),
    100000203: SimpleNamespace(id=100000203, name="Goodnight"),
    100000204: SimpleNamespace(id=100000204, name="Scripted"),
    100000205: SimpleNamespace(id=100000205, name="Unreadable"),
}
STRUCTURES = {
    ("action_group", 100000201): {"ActionSteps": [{"Class": 1, "DeviceID": 100000102}]},
    ("action_group", 100000202): {"ActionSteps": [{"Class": 1, "DeviceID": 100000104}]},
    # Goodnight runs Open Garage through a nested group step.
    ("action_group", 100000203): {"ActionSteps": [{"Class": 7, "ActionGroupID": 100000201}]},
    ("action_group", 100000204): {"ActionSteps": [{"ScriptSource": "indigo.device.turnOn(100000104)"}]},
}


def _read(kind, eid):
    return STRUCTURES.get((kind, eid))


@pytest.fixture(autouse=True)
def fake_indigo(monkeypatch):
    devices = Devices({d.id: d for d in (LOCK, GARAGE, FIRE, LAMP, MARKED)})
    groups = Devices(GROUPS)
    fake = SimpleNamespace(devices=devices, actionGroups=groups,
                           triggers=Devices(), schedules=Devices())
    monkeypatch.setattr(confirm_gate, "indigo", fake)
    runtime_config.configure(confirm_step_enabled=True, confirm_devices="100000103")
    yield fake
    runtime_config.configure(confirm_step_enabled=True, confirm_devices="")


# ── Which devices ────────────────────────────────────────────────────────────

@pytest.mark.parametrize("device,expected", [
    (LOCK, "device is a lock"),
    (GARAGE, "device is a garage door controller"),
    (FIRE, "device is on Claude Bridge's confirm list"),
    (MARKED, "device is marked MCPMustConfirm"),
    (LAMP, None),
])
def test_device_reasons(device, expected):
    assert confirm_gate.device_reason(device) == expected


def test_device_list_ignores_anything_but_ids():
    assert confirm_gate.listed_device_ids("100000103, 100000104\nabc; 100000105  x7") == {100000103, 100000104, 100000105}


# ── Which calls ──────────────────────────────────────────────────────────────

def test_switching_a_gated_device_is_gated_and_reading_it_is_not():
    assert confirm_gate.check("device_control", {"device": 100000103, "action": "on"}, _read)
    assert confirm_gate.check("device_control", {"device": "Fire Plug", "action": "off"}, _read)
    for action in ("status_request", "beep", "ping"):
        assert confirm_gate.check("device_control", {"device": 100000103, "action": action}, _read) is None
    assert confirm_gate.check("device_control", {"device": 100000104, "action": "on"}, _read) is None


def test_lock_control_is_always_gated():
    d = confirm_gate.check("lock_control", {"device": 100000101, "action": "unlock"}, _read)
    assert d["reason"] == "device is a lock" and d["object"] == "Front Door Lock"
    assert confirm_gate.check("lock_control", {"device": 100000104, "action": "lock"}, _read)


def test_plugin_action_on_a_gated_device_is_gated():
    assert confirm_gate.check("execute_device_action",
                              {"device_id": 100000102, "action_type_id": "open"}, _read)
    assert confirm_gate.check("execute_device_action",
                              {"plugin_id": "x", "action_type_id": "report"}, _read) is None


@pytest.mark.parametrize("group,gated,words", [
    (100000201, True, "Garage Opener"),
    (100000203, True, "Garage Opener"),          # through a nested group
    (100000204, True, "script"),
    (100000205, True, "could not read"),         # fails closed
    (100000202, False, None),
])
def test_action_groups(group, gated, words):
    d = confirm_gate.check("action_execute_group", {"action_group_id": group}, _read)
    assert bool(d) is gated
    if words:
        assert words in d["reason"]


def test_nested_groups_that_loop_do_not_hang():
    a, b = 1000001, 1000002
    loop = {("action_group", a): {"ActionSteps": [{"ActionGroupID": b}]},
            ("action_group", b): {"ActionSteps": [{"ActionGroupID": a}]}}
    reads = []

    def read(kind, eid):
        reads.append(eid)
        return loop.get((kind, eid))

    why = confirm_gate.automation_reason("action_group", a, read, lambda r: None,
                                         lambda r: r in (a, b), set())
    assert why is None
    assert reads == [a, b]          # each read once: the loop was followed and stopped


def test_switched_off_gates_nothing():
    runtime_config.configure(confirm_step_enabled=False)
    assert confirm_gate.check("lock_control", {"device": 100000101, "action": "unlock"}, _read) is None


def test_unknown_device_is_left_to_the_tool_to_refuse():
    assert confirm_gate.check("device_control", {"device": 100000999, "action": "on"}, _read) is None


# ── Tokens ───────────────────────────────────────────────────────────────────

def test_token_is_single_use_tied_to_its_key_and_expires():
    now = [0.0]
    store = confirm_gate.PendingStore(ttl=120, clock=lambda: now[0])
    tok = store.issue("key-a", "lock_control", {"device": 100000101, "action": "unlock"})
    assert store.take(tok, "key-b")[0] is None             # another key
    entry, _ = store.take(tok, "key-a")
    assert entry["args"] == {"device": 100000101, "action": "unlock"}
    assert store.take(tok, "key-a")[0] is None             # spent
    tok2 = store.issue("key-a", "lock_control", {})
    now[0] = 121.0
    entry, why = store.take(tok2, "key-a")
    assert entry is None and "expired" in why


# ── The round trip through the real dispatcher ──────────────────────────────

def _handler(tmp_path, calls):
    h = object.__new__(MCPHandler)
    h.logger = _LOG
    h.scope_manager = ScopeManager(scopes_file=str(tmp_path / "scopes.json"), logger=_LOG)
    h.rate_limiter = RateLimiter(per_minute=1000, per_day=10_000, admin_multiplier=1.0, logger=_LOG)
    h.tool_cache = ToolCache(default_ttl=0, logger=_LOG)
    h._telemetry_lock = threading.Lock()
    h._tool_call_log = deque(maxlen=50)
    h._tool_error_count = 0
    h.entity_index_manager = None
    h.indidb_store = SimpleNamespace(get_structure=_read)

    def lock_control(**kw):
        calls.append(kw)
        return json.dumps({"success": True})

    schema = {"type": "object", "properties": {"device": {"type": "integer"},
                                               "action": {"type": "string"}},
              "required": ["device", "action"]}
    h._tools = {
        "lock_control": {"description": "t", "inputSchema": schema, "function": lock_control},
        "confirm": {"description": "t", "inputSchema": {
            "type": "object", "properties": {"token": {"type": "string"}},
            "required": ["token"]}, "function": lambda **kw: "unreachable"},
    }
    return h


def _call(h, name, args, key="key-a"):
    return h._handle_tools_call(1, {"name": name, "arguments": args},
                                {"authorization": f"Bearer {key}"})


def _payload(resp):
    return json.loads(resp["result"]["content"][0]["text"])


def test_nothing_runs_until_confirmed_and_then_exactly_once(tmp_path):
    calls = []
    h = _handler(tmp_path, calls)
    first = _call(h, "lock_control", {"device": 100000101, "action": "unlock"})
    body = _payload(first)
    assert first["result"]["isError"] is False             # waiting, not failed
    assert body["confirmationRequired"] is True and body["object"] == "Front Door Lock"
    assert "user themselves asked" in body["instruction"]
    assert calls == []                                     # nothing happened yet

    done = _call(h, "confirm", {"token": body["token"]})
    assert _payload(done) == {"success": True}
    assert calls == [{"device": 100000101, "action": "unlock"}]

    again = _call(h, "confirm", {"token": body["token"]})
    assert again["result"]["isError"] is True and len(calls) == 1


def test_another_key_cannot_spend_the_token(tmp_path):
    calls = []
    h = _handler(tmp_path, calls)
    tok = _payload(_call(h, "lock_control", {"device": 100000101, "action": "lock"}))["token"]
    resp = _call(h, "confirm", {"token": tok}, key="key-b")
    assert resp["result"]["isError"] is True and calls == []


def test_confirm_rechecks_scope_as_the_original_call(tmp_path):
    """A read-only key holding a token (however it got one) still cannot unlock."""
    calls = []
    (tmp_path / "scopes.json").write_text(json.dumps(
        {"tokens": {"phone": {"name": "phone", "scopes": ["read"]}}}), encoding="utf-8")
    h = _handler(tmp_path, calls)
    tok = h._confirm_store().issue("phone", "lock_control", {"device": 100000101, "action": "unlock"})
    resp = _call(h, "confirm", {"token": tok}, key="phone")
    assert "error" in resp and calls == []


def test_an_ungated_call_runs_at_once(tmp_path):
    calls = []
    h = _handler(tmp_path, calls)
    runtime_config.configure(confirm_step_enabled=False)
    resp = _call(h, "lock_control", {"device": 100000101, "action": "lock"})
    assert _payload(resp) == {"success": True} and len(calls) == 1


# ── Search: an honest "not found" ────────────────────────────────────────────

def _fmt(scores, state=False):
    results = {"devices": [{"id": i, "name": f"d{i}", "_similarity_score": s}
                           for i, s in enumerate(scores)]}
    return ResultFormatter().format_search_results(results, "kitchen lamp",
                                                   state_detected=state)


def test_all_partial_hits_say_no_match():
    out = _fmt([0.25, 0.25])
    assert out["no_match"] is True and "near misses" in out["note"]
    assert all(e["partial_match"] for e in out["results"]["devices"])


def test_a_real_match_keeps_partial_ones_marked():
    out = _fmt([0.95, 0.25])
    assert "no_match" not in out
    first, second = out["results"]["devices"]
    assert "partial_match" not in first and second["partial_match"] is True


def test_nothing_found_says_no_match():
    out = _fmt([])
    assert out["no_match"] is True and out["total_count"] == 0


def test_a_state_query_is_not_flagged():
    out = _fmt([0.25], state=True)
    assert "no_match" not in out and "partial_match" not in out["results"]["devices"][0]


# ── The device list setting (3.12.1) ─────────────────────────────────────────

def test_confirm_ids_text_reads_text_and_list_forms():
    from conftest import load_plugin_module
    mod = load_plugin_module()
    assert mod.confirm_ids_text(None) == ""
    assert mod.confirm_ids_text("1556331297, 814381805") == "1556331297, 814381805"
    assert mod.confirm_ids_text(["1556331297", "814381805"]) == "1556331297, 814381805"


def test_saved_text_list_is_moved_to_list_form_once():
    from conftest import load_plugin_module
    mod = load_plugin_module()
    p = object.__new__(mod.Plugin)
    p.pluginPrefs = {"confirm_devices": "1556331297, 814381805\n58134337"}
    p._migrate_confirm_devices()
    assert list(p.pluginPrefs["confirm_devices"]) == ["1556331297", "814381805", "58134337"]
    assert p.confirm_devices == "1556331297, 814381805, 58134337"
    p._migrate_confirm_devices()                       # already a list: left alone
    assert list(p.pluginPrefs["confirm_devices"]) == ["1556331297", "814381805", "58134337"]
