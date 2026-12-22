#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_confirm_gate.py
# Description: The confirm step: which devices and automations are held, the
#              single-use tokens, and the whole round trip through the real
#              dispatcher and the real registry tools, where the gate judges
#              exactly the object the tool will act on, in every argument form
#              the tool accepts, and nothing runs until `confirm`.
# Author:      CliveS & Claude Opus 5.5
# Date:        01-12-2026 (rewritten 07-12-2026 to drive the real tools)
# Version:     1.1

import json
import logging
import sys
import threading
from collections import deque
from types import SimpleNamespace

import pytest

from conftest import refusal_of
from mcp_server import registry, runtime_config
from mcp_server.common.tool_cache import ToolCache
from mcp_server.mcp_handler import MCPHandler
from mcp_server.security import RateLimiter, ScopeManager, confirm_gate
from mcp_server.tools.plugin_control import plugin_control_handler as pch_mod
from mcp_server.tools.schedule_control import schedule_control_handler as sch_mod
from mcp_server.tools.search_entities.result_formatter import ResultFormatter

_LOG = logging.getLogger("test-confirm")


# ── A small house (made-up ids) ──────────────────────────────────────────────

class Coll(dict):
    """Enough of an Indigo collection: `in`, [] and iteration over objects."""

    def __iter__(self):
        return iter(list(self.values()))


class RelayDevice(SimpleNamespace):
    pass


class DimmerDevice(SimpleNamespace):
    pass


def _dev(cls, did, name, sub="", plugin="", gp=None, **owner):
    return cls(id=did, name=name, subType=sub, ownerProps=dict(owner), pluginProps={},
               globalProps=gp or {}, pluginId=plugin, enabled=True)


LOCK    = _dev(RelayDevice, 100000101, "Front Door Lock", IsLockSubType=True)
GARAGE  = _dev(RelayDevice, 100000102, "Garage Opener", sub="Garage Controller",
               plugin="com.example.garage")
FIRE    = _dev(RelayDevice, 100000103, "Fire Plug", plugin="com.example.plug")
LAMP    = _dev(DimmerDevice, 100000104, "Hall Lamp")
MARKED  = _dev(RelayDevice, 100000105, "Boiler", plugin="com.example.boiler",
               gp={"com.perceptiveautomation.webserver": {"MCPMustConfirm": True}})
DIGITS  = _dev(DimmerDevice, 100000106, "2024")
LANDING = _dev(DimmerDevice, 100000107, "Landing Lamp")
DEVICES = (LOCK, GARAGE, FIRE, LAMP, MARKED, DIGITS, LANDING)


def _named(ids_names):
    return Coll({i: SimpleNamespace(id=i, name=n, enabled=True) for i, n in ids_names})


GROUPS = _named([
    (100000201, "Open Garage"), (100000202, "Evening Lights"), (100000203, "Goodnight"),
    (100000204, "Scripted"), (100000205, "Unreadable"), (100000206, "Shapeless"),
    (100000207, "Empty"), (100000208, "Open garage"), (100000209, "2025"),
    (100000211, "Twin"), (100000212, "Twin"),
    (100000221, "Deep 1"), (100000222, "Deep 2"), (100000223, "Deep 3"),
    (100000224, "Deep 4"), (100000225, "Deep 5"), (100000226, "Deep 6"),
    (100000227, "Deep 7"),
    (100000231, "House Off"), (100000232, "Lights Up"), (100000233, "Odd Step"),
    (100000234, "Script Class"), (100000235, "Linked Script"), (100000236, "Guarded"),
    (100000237, "Nested Guard"), (100000238, "Lights Down"),
])
TRIGGERS = _named([(100000301, "Arrive Home"), (100000302, "Porch Light"),
                   (100000305, "Guarded Porch")])
SCHEDULES = _named([(100000401, "Morning Garage"), (100000402, "Morning Lamp")])


def _steps(*steps):
    return {"ActionSteps": list(steps)}


STRUCTURES = {
    ("action_group", 100000201): _steps({"Class": 1, "DeviceID": 100000102}),
    ("action_group", 100000202): _steps({"Class": 1, "DeviceID": 100000104}),
    ("action_group", 100000203): _steps({"Class": 7, "ActionGroupID": 100000201}),
    ("action_group", 100000204): _steps({"ScriptSource": "indigo.device.turnOn(100000104)"}),
    ("action_group", 100000206): {"Name": "Shapeless", "Steps": [{"DeviceID": 100000101}]},
    ("action_group", 100000207): _steps(),
    ("action_group", 100000208): _steps({"Class": 1, "DeviceID": 100000104}),
    ("action_group", 100000209): _steps({"Class": 1, "DeviceID": 100000104}),
    ("action_group", 100000211): _steps(),
    ("action_group", 100000212): _steps(),
    ("trigger", 100000301): {"ActionGroup": _steps({"Class": 1, "DeviceID": 100000101})},
    ("trigger", 100000302): {"ActionGroup": _steps({"Class": 1, "DeviceID": 100000104})},
    ("trigger", 100000303): {"ActionGroup": _steps({"Class": 1, "DeviceID": 100000101})},
    ("trigger", 100000304): {"ActionGroup": _steps({"Class": 1, "DeviceID": 100000104})},
    ("schedule", 100000401): {"ActionGroup": _steps({"Class": 1, "DeviceID": 100000102})},
    ("schedule", 100000402): {"ActionGroup": _steps({"Class": 1, "DeviceID": 100000104})},
    # House-wide device steps (DeviceAction 0 all off, 1 all lights on, 2 all
    # lights off) name no device; 99 is a code Claude Bridge does not know.
    ("action_group", 100000231): _steps({"Class": 1, "DeviceAction": 0}),
    ("action_group", 100000232): _steps({"Class": 1, "DeviceAction": 1}),
    ("action_group", 100000233): _steps({"Class": 1, "DeviceAction": 99}),
    ("action_group", 100000234): _steps({"Class": 101, "ScriptType": 0}),
    ("action_group", 100000235): _steps({"ScriptLink2": "YmFzZTY0IGJvb2ttYXJr"}),
    ("action_group", 100000236): {**_steps({"Class": 1, "DeviceID": 100000104}),
                                  "Condition": {"Type": 4, "ScriptSource": "return True"}},
    ("action_group", 100000237): {**_steps({"Class": 1, "DeviceID": 100000104}),
                                  "Condition": {"Type": 100, "ConditionList": {
                                      "Conditions": [{"Type": 4, "ScriptSource": "return 1"}]}}},
    ("action_group", 100000238): _steps({"Class": 1, "DeviceAction": 2}),
    ("trigger", 100000305): {"Condition": {"Type": 4, "ScriptSource": "return True"},
                             "ActionGroup": _steps({"Class": 1, "DeviceID": 100000104})},
}
# Deep 1 runs Deep 2 ... runs Deep 7, which unlocks: past the depth limit.
for _n in range(1, 7):
    STRUCTURES[("action_group", 100000220 + _n)] = _steps({"ActionGroupID": 100000221 + _n})
STRUCTURES[("action_group", 100000227)] = _steps({"DeviceID": 100000101})


def _read(kind, eid):
    return STRUCTURES.get((kind, eid))


@pytest.fixture(autouse=True)
def fake_indigo(monkeypatch):
    fired = []
    fake = SimpleNamespace(devices=Coll({d.id: d for d in DEVICES}), actionGroups=GROUPS,
                           triggers=TRIGGERS, schedules=SCHEDULES,
                           trigger=SimpleNamespace(execute=lambda t: fired.append(t.id)))
    fake.fired = fired
    monkeypatch.setattr(confirm_gate, "indigo", fake)
    monkeypatch.setattr(sch_mod, "indigo", fake)
    monkeypatch.setattr(pch_mod, "indigo", fake)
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


@pytest.mark.parametrize("sub", ["Garage Controller", "garage-controller", "GARAGECONTROLLER",
                                 "kRelayDeviceSubType.GarageController",
                                 "kRelayDeviceSubType.GarageController, ui=Garage Door",
                                 "Garage_Controller"])
def test_sub_type_is_read_whatever_its_spelling(sub):
    dev = _dev(RelayDevice, 100000901, "Door", sub=sub)
    assert confirm_gate.device_reason(dev) == "device is a garage door controller"


def test_a_device_whose_settings_cannot_be_read_is_held():
    class Broken:
        def get(self, *a):
            raise RuntimeError("no")
    dev = RelayDevice(id=100000902, name="Odd", subType="", ownerProps=Broken())
    assert "could not read" in confirm_gate.device_reason(dev, set())
    assert confirm_gate.is_lock(dev) is True


def test_device_list_ignores_anything_but_ids():
    assert confirm_gate.listed_device_ids("100000103, 100000104\nabc; 100000105  x7") == {
        100000103, 100000104, 100000105}


# ── Automation records ───────────────────────────────────────────────────────

def _reason(kind, eid):
    return confirm_gate.automation_reason(
        kind, eid, _read, lambda r: confirm_gate.indigo.devices.get(r),
        lambda r: r in GROUPS, {100000103})


@pytest.mark.parametrize("kind,eid,words", [
    ("action_group", 100000201, "Garage Opener"),
    ("action_group", 100000203, "Garage Opener"),         # through a nested group
    ("action_group", 100000204, "script"),
    ("action_group", 100000205, "could not read"),        # no record: fails closed
    ("action_group", 100000206, "could not read"),        # a shape not recognised
    ("action_group", 100000221, "nested too deep"),       # past the depth limit
    ("trigger", 100000301, "Front Door Lock"),            # inline ActionGroup steps
    ("schedule", 100000401, "Garage Opener"),
    ("action_group", 100000202, None),
    ("action_group", 100000207, None),                    # genuinely no steps
    ("trigger", 100000302, None),
    ("schedule", 100000402, None),
])
def test_automation_reasons(kind, eid, words):
    why = _reason(kind, eid)
    if words is None:
        assert why is None
    else:
        assert words in why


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


# ── The handler, with the real registry tools ────────────────────────────────

class Recorder:
    """Any handler method: records (method, args) and answers success."""

    def __init__(self, calls):
        self._calls = calls

    def __getattr__(self, name):
        def method(*args, **kwargs):
            self._calls.append((name, args, kwargs))
            return {"success": True}
        return method


class PluginActions(Recorder):
    _resolve_device = pch_mod.PluginControlHandler._resolve_device
    _plugin_id_for_action = pch_mod.PluginControlHandler._plugin_id_for_action
    _find_plugin = pch_mod.PluginControlHandler._find_plugin
    _plugin_info = staticmethod(pch_mod.PluginControlHandler._plugin_info)

    @staticmethod
    def _scan_plugins(include_disabled):
        """What is installed, as the plugin folders would give it."""
        return [{"id": "com.example.x", "name": "Example"},
                {"id": confirm_gate.VIRTUAL_DEVICES_PLUGIN, "name": "Virtual Devices"}]


class FakeSearch:
    """Scores like the real search where it matters here: 1.0 when the
    phrase is in the name, 0.95 when every word is, else nothing."""

    def __init__(self, fail=False):
        self.fail = fail

    def search(self, query, entity_types=None, detail=None, top_k=None):
        if self.fail:
            raise RuntimeError("index unavailable")
        q = query.strip().lower()
        words = q.split()
        hits = []
        for d in DEVICES:
            name = d.name.lower()
            score = 1.0 if q in name else (0.95 if words and all(w in name for w in words)
                                           else 0.0)
            if score:
                hits.append({"id": d.id, "name": d.name, "relevance_score": score})
        return {"results": {"devices": hits}}


class ChangeLogDouble:
    def __init__(self):
        self.entries = []

    def record(self, **kw):
        self.entries.append(kw)


def _handler(tmp_path, scopes=None, per_minute=1000):
    if scopes is not None:
        (tmp_path / "scopes.json").write_text(json.dumps(scopes), encoding="utf-8")
    calls = []
    h = object.__new__(MCPHandler)
    h.logger = _LOG
    h.scope_manager = ScopeManager(scopes_file=str(tmp_path / "scopes.json"), logger=_LOG)
    h.rate_limiter = RateLimiter(per_minute=per_minute, per_day=10_000, admin_multiplier=1.0,
                                 logger=_LOG)
    h.tool_cache = ToolCache(default_ttl=0, logger=_LOG)
    h._telemetry_lock = threading.Lock()
    h._tool_call_log = deque(maxlen=50)
    h._tool_error_count = 0
    h.entity_index_manager = None
    h.change_log = ChangeLogDouble()
    h.indidb_store = SimpleNamespace(get_structure=_read, current_file_failing=lambda: False)
    h.search_handler = FakeSearch()
    h.device_control_handler = Recorder(calls)
    h.extended_tools_handler = Recorder(calls)
    h.action_control_handler = Recorder(calls)
    h.plugin_control_handler = PluginActions(calls)
    h.schedule_control_handler = sch_mod.ScheduleControlHandler(data_provider=None, logger=_LOG)
    h.plugin = SimpleNamespace(
        event_triggers={},
        fire_claude_event=lambda name, data, source: calls.append(("fire_claude_event",
                                                                   (name,), {})) or {})
    h._tools = h._build_tools()
    h.calls = calls
    return h


def _call(h, name, args, key="key-a"):
    return h._handle_tools_call(1, {"name": name, "arguments": args},
                                {"authorization": f"Bearer {key}"})


def _payload(resp):
    return json.loads(resp["result"]["content"][0]["text"])


def _held(resp):
    if "result" not in resp or resp["result"].get("isError"):
        return False
    return _payload(resp).get("confirmationRequired") is True


# ── Every argument form the tools accept: the gate sees the same object ──────

LOCK_FORMS = [100000101, 100000101.0, "100000101", " 100000101 ", "100000101.0",
              "1.00000101e8", "Front Door Lock", "front door lock", "front door",
              "door front lock", "FRONT DOOR"]


@pytest.mark.parametrize("form", LOCK_FORMS)
def test_lock_control_holds_every_form_that_reaches_the_lock(tmp_path, form):
    h = _handler(tmp_path)
    resp = _call(h, "lock_control", {"device": form, "action": "unlock"})
    assert _held(resp), resp
    body = _payload(resp)
    assert body["object_id"] == 100000101 and body["object"] == "Front Door Lock"
    assert body["arguments"] == {"device": 100000101, "action": "unlock"}
    assert h.calls == []                                   # nothing happened yet
    done = _call(h, "confirm", {"token": body["token"]})
    assert done["result"]["isError"] is False
    assert h.calls == [("unlock_device", (100000101,), {})]


@pytest.mark.parametrize("tool,extra", [
    ("device_control", {"action": "off"}),
    ("thermostat_control", {"heat_setpoint": 20}),
    ("speed_control", {"level": 50}),
    ("sprinkler_control", {"action": "run"}),
])
@pytest.mark.parametrize("form", [100000102, 100000102.0, "100000102", "100000102.0",
                                  "1.00000102e8", " 100000102 ", "Garage Opener",
                                  "garage opener", "garage", "opener garage"])
def test_every_device_tool_holds_every_form_that_reaches_a_gated_device(tmp_path, tool,
                                                                       extra, form):
    h = _handler(tmp_path)
    resp = _call(h, tool, {"device": form, **extra})
    assert _held(resp), resp
    assert _payload(resp)["object_id"] == 100000102
    assert h.calls == []


@pytest.mark.parametrize("tool,args", [
    ("lock_control", {"action": "unlock"}),
    ("device_control", {"action": "off"}),
])
@pytest.mark.parametrize("form", ["+100000101", "100_000_101", "Back Door", "1.5"])
def test_a_form_that_names_nothing_is_refused_and_nothing_runs(tmp_path, tool, args, form):
    h = _handler(tmp_path)
    resp = _call(h, tool, {"device": form, **args})
    assert resp["result"]["isError"] is True and h.calls == []
    assert "token" not in _payload(resp)


@pytest.mark.parametrize("asked", ["2024", 2024])
def test_a_name_made_of_digits_is_found_by_the_tool_and_the_gate(tmp_path, monkeypatch, asked):
    monkeypatch.setitem(sys.modules, "indigo", confirm_gate.indigo)
    h = _handler(tmp_path)
    body = _payload(_call(h, "device_control", {"device": asked, "action": "on"}))
    assert body["success"] is True and body["matched_device"] == "2024"
    assert h.calls == [("turn_on", (DIGITS.id,), {"delay": 0, "duration": 0})]


def test_a_number_that_is_neither_an_id_nor_a_name_is_refused(tmp_path, monkeypatch):
    monkeypatch.setitem(sys.modules, "indigo", confirm_gate.indigo)
    h = _handler(tmp_path)
    resp = _call(h, "device_control", {"device": "2025", "action": "on"})
    assert resp["result"]["isError"] is True and "No device has id 2025" in str(_payload(resp))
    assert h.calls == []


def test_an_ungated_device_runs_at_once_by_its_id_and_keeps_the_match_note(tmp_path):
    h = _handler(tmp_path)
    body = _payload(_call(h, "device_control", {"device": "hall lamp", "action": "on"}))
    assert body["success"] is True and body["matched_device"] == "Hall Lamp"
    assert h.calls == [("turn_on", (100000104,), {"delay": 0, "duration": 0})]


def test_reading_a_gated_device_is_not_held(tmp_path):
    h = _handler(tmp_path)
    for action in ("status_request", "beep", "ping"):
        assert not _held(_call(h, "device_control", {"device": 100000103, "action": action}))
    assert len(h.calls) == 3


def test_an_error_while_finding_the_device_refuses_the_call_and_issues_no_token(tmp_path):
    # Held, the token would carry the name, and the confirm would resolve it
    # afresh and run on an object the reply never named.
    h = _handler(tmp_path)
    h.search_handler = FakeSearch(fail=True)
    for tool, args in (("lock_control", {"device": "front door", "action": "unlock"}),
                       ("device_control", {"device": "front door", "action": "off"})):
        resp = _call(h, tool, args)
        body = _payload(resp)
        assert resp["result"]["isError"] is True and "token" not in body
        assert "could not look the device up" in body["error"]
        assert h.change_log.entries[-1]["outcome"] == "failed"
    h.search_handler = FakeSearch()
    assert _held(_call(h, "device_control", {"device": "front door", "action": "off"}))
    assert h.calls == []


def test_a_write_key_is_told_the_lookup_failed_not_that_it_needs_admin(tmp_path):
    h = _handler(tmp_path, scopes=_KEYS)
    h.search_handler = FakeSearch(fail=True)
    resp = _call(h, "device_control", {"device": "hall lamp", "action": "on"}, key="tablet")
    body = _payload(resp)
    assert "error" not in resp and "could not look the device up" in body["error"]
    assert "admin" not in body["error"] and h.calls == []


def test_a_confirmed_call_whose_lookup_fails_says_to_make_the_original_call_again(
        tmp_path, monkeypatch):
    # The token is spent by then, so "try again" would send Claude to confirm
    # with a token that no longer works.
    h = _handler(tmp_path)
    held = _payload(_call(h, "device_control", {"device": 100000103, "action": "off"}))

    def fail(*args, **kwargs):
        raise RuntimeError("no answer")
    monkeypatch.setattr(confirm_gate, "resolve_target", fail)
    resp = _call(h, "confirm", {"token": held["token"]})
    said = _payload(resp)["error"]
    assert resp["result"]["isError"] is True and h.calls == []
    assert "nothing was done; make the original call again if the person still wants it" in said
    assert "Try again in a moment" not in said
    assert h.change_log.entries[-1]["error"] == said


class _UnreadableSettings(DimmerDevice):
    @property
    def globalProps(self):
        raise RuntimeError("settings unavailable")


def test_a_device_whose_settings_cannot_be_read_is_not_called_a_lock(tmp_path, fake_indigo):
    odd = _UnreadableSettings(id=100000108, name="Odd Lamp", subType="", ownerProps={},
                              pluginProps={}, pluginId="", enabled=True)
    fake_indigo.devices[odd.id] = odd
    h = _handler(tmp_path, scopes=_KEYS)
    resp = _call(h, "device_control", {"device": 100000108, "action": "on"}, key="tablet")
    msg = resp["error"]["message"]
    assert resp["error"]["code"] == -32099 and "could not read this device's settings" in msg
    assert "switching a lock" not in msg and h.calls == []


def test_an_unresolved_target_still_needs_admin_for_device_control():
    assert confirm_gate.device_control_scope("device_control", {"action": "on"}, None) == "admin"
    assert confirm_gate.device_control_scope("device_control", {"action": "ping"}, None) is None


# ── device_control on a lock needs admin, as lock_control does ───────────────

_KEYS = {"tokens": {"tablet": {"name": "tablet", "scopes": ["read", "write"]},
                    "desk": {"name": "desk", "scopes": ["read", "write", "admin"]}}}


@pytest.mark.parametrize("enabled", [True, False])
def test_a_write_key_cannot_switch_a_lock_through_device_control(tmp_path, enabled):
    runtime_config.configure(confirm_step_enabled=enabled)
    h = _handler(tmp_path, scopes=_KEYS)
    for action in ("on", "off", "toggle"):
        resp = _call(h, "device_control", {"device": "front door", "action": action},
                     key="tablet")
        assert resp["error"]["code"] == -32099 and "admin" in resp["error"]["message"]
    assert h.calls == []
    assert h.change_log.entries[-1]["outcome"] == "refused"
    # a write key may still poll the lock, and switch anything else
    assert not _held(_call(h, "device_control", {"device": 100000101,
                                                  "action": "status_request"}, key="tablet"))
    resp = _call(h, "device_control", {"device": "front door", "action": "off"}, key="desk")
    assert _held(resp) is enabled


def test_a_token_held_by_a_write_key_still_cannot_unlock(tmp_path):
    h = _handler(tmp_path, scopes=_KEYS)
    tok = h._confirm_store().issue("tablet", "device_control",
                                   {"device": 100000101, "action": "off"})
    resp = _call(h, "confirm", {"token": tok}, key="tablet")
    assert "error" in resp and h.calls == []


# ── Automations: every form, duplicates, records ─────────────────────────────

AUTOMATION_TOOLS = [("action_execute_group", "action_group_id", 100000201, 100000202,
                     "Open Garage", "Evening Lights"),
                    ("fire_trigger", "trigger_id", 100000301, 100000302,
                     "Arrive Home", "Porch Light"),
                    ("execute_schedule_now", "schedule_id", 100000401, 100000402,
                     "Morning Garage", "Morning Lamp")]


def _forms(oid, name):
    return [oid, float(oid), str(oid), f" {oid} ", f"{oid}.0", f"{oid / 1e8:.8f}e8",
            name, name.upper()]


@pytest.mark.parametrize("tool,arg,gated_id,safe_id,gated_name,safe_name", AUTOMATION_TOOLS)
def test_automation_tools_hold_every_form_of_a_gated_one(tmp_path, tool, arg, gated_id,
                                                        safe_id, gated_name, safe_name):
    for form in _forms(gated_id, gated_name):
        if tool == "action_execute_group" and form == "OPEN GARAGE":
            continue                       # two groups match without case: see below
        h = _handler(tmp_path)
        resp = _call(h, tool, {arg: form})
        assert _held(resp), (form, resp)
        assert _payload(resp)["object_id"] == gated_id
        assert _payload(resp)["arguments"][arg] == gated_id
        assert h.calls == [] and confirm_gate.indigo.fired == []


@pytest.mark.parametrize("tool,arg,gated_id,safe_id,gated_name,safe_name", AUTOMATION_TOOLS)
def test_automation_tools_run_an_ungated_one_by_its_id(tmp_path, tool, arg, gated_id,
                                                       safe_id, gated_name, safe_name):
    for form in _forms(safe_id, safe_name):
        h = _handler(tmp_path)
        resp = _call(h, tool, {arg: form})
        assert resp["result"]["isError"] is False and not _held(resp), (form, resp)
        ran = h.calls[0][1][0] if h.calls else confirm_gate.indigo.fired[-1]
        assert ran == safe_id, form


@pytest.mark.parametrize("tool,arg", [(t[0], t[1]) for t in AUTOMATION_TOOLS])
@pytest.mark.parametrize("form", ["+100000201", "100_000_201", "No Such Thing", 100000299,
                                  100000201.5])
def test_automation_forms_that_name_nothing_are_refused(tmp_path, tool, arg, form):
    h = _handler(tmp_path)
    resp = _call(h, tool, {arg: form})
    assert resp["result"]["isError"] is True and h.calls == []
    assert confirm_gate.indigo.fired == []


def test_names_that_match_two_objects_are_refused_not_picked(tmp_path):
    h = _handler(tmp_path)
    for form in ("Twin", "OPEN GARAGE"):
        resp = _call(h, "action_execute_group", {"action_group_id": form})
        assert resp["result"]["isError"] is True and "give the id" in str(_payload(resp))
    # the exact-case name picks one, and it is the one judged and run
    resp = _call(h, "action_execute_group", {"action_group_id": "Open garage"})
    assert not _held(resp) and h.calls[-1][1][0] == 100000208


def test_a_group_named_with_digits_is_found_by_name(tmp_path):
    h = _handler(tmp_path)
    _call(h, "action_execute_group", {"action_group_id": "2025"})
    assert h.calls[-1][1][0] == 100000209


def test_the_challenge_says_what_the_steps_act_on(tmp_path):
    h = _handler(tmp_path)
    body = _payload(_call(h, "action_execute_group", {"action_group_id": "Goodnight"}))
    assert body["acts_on"] == ["Garage Opener"]
    assert body["reason"] == ("it acts on 'Garage Opener' (device is a garage door "
                              "controller)")


@pytest.mark.parametrize("gid,words", [(100000204, "script"), (100000205, "could not read"),
                                       (100000206, "could not read"),
                                       (100000221, "nested too deep")])
def test_unreadable_scripted_and_deep_groups_are_held(tmp_path, gid, words):
    h = _handler(tmp_path)
    resp = _call(h, "action_execute_group", {"action_group_id": gid})
    assert _held(resp) and words in _payload(resp)["reason"]


def test_a_group_with_no_steps_runs(tmp_path):
    h = _handler(tmp_path)
    assert not _held(_call(h, "action_execute_group", {"action_group_id": 100000207}))


def test_a_failing_database_file_holds_every_automation(tmp_path):
    h = _handler(tmp_path)
    h.indidb_store.current_file_failing = lambda: True
    resp = _call(h, "action_execute_group", {"action_group_id": 100000202})
    assert _held(resp) and "not reading cleanly" in _payload(resp)["reason"]


def test_an_error_while_checking_the_steps_holds_the_call(tmp_path, fake_indigo):
    class Exploding(Coll):
        def __contains__(self, key):
            raise RuntimeError("server busy")
    h = _handler(tmp_path)
    resp = _call(h, "action_execute_group", {"action_group_id": 100000202})
    assert not _held(resp)
    fake_indigo.devices = Exploding(fake_indigo.devices)
    resp = _call(h, "action_execute_group", {"action_group_id": 100000202})
    assert _held(resp) and "could not" in _payload(resp)["reason"]


# ── fire_indigo_event runs every Claude Event trigger ────────────────────────

def _claude_triggers(*ids_names):
    return {i: SimpleNamespace(id=i, name=n, pluginTypeId="claudeEvent")
            for i, n in ids_names}


def test_fire_indigo_event_is_held_when_a_claude_event_trigger_reaches_a_lock(tmp_path):
    h = _handler(tmp_path)
    h.plugin.event_triggers = _claude_triggers((100000303, "Claude Unlock"),
                                               (100000304, "Claude Lamp"))
    resp = _call(h, "fire_indigo_event", {"name": "arrive_home"})
    assert _held(resp)
    body = _payload(resp)
    assert len(body["triggers"]) == 1 and body["triggers"][0].startswith("Claude Unlock")
    assert h.calls == []
    _call(h, "confirm", {"token": body["token"]})
    assert h.calls == [("fire_claude_event", ("arrive_home",), {})]


def test_fire_indigo_event_runs_when_its_triggers_reach_nothing_gated(tmp_path):
    h = _handler(tmp_path)
    h.plugin.event_triggers = _claude_triggers((100000304, "Claude Lamp"))
    assert not _held(_call(h, "fire_indigo_event", {"name": "lamp"}))
    assert h.calls[0][0] == "fire_claude_event"


# ── all_devices reaches every native device at once ──────────────────────────

def test_all_off_is_held_when_a_native_gated_device_answers_it(tmp_path):
    h = _handler(tmp_path)
    body = _payload(_call(h, "all_devices", {"action": "all_off"}))
    assert body["confirmationRequired"] is True
    assert body["devices"] == ["Front Door Lock (device is a lock)"]
    assert h.calls == []


def test_all_off_is_held_though_the_lock_says_it_does_not_answer(tmp_path, monkeypatch):
    monkeypatch.setattr(LOCK, "supportsAllOff", False, raising=False)
    assert _held(_call(_handler(tmp_path), "all_devices", {"action": "all_off"}))


def test_all_off_is_held_for_a_lock_on_indigos_own_z_wave(tmp_path, monkeypatch):
    monkeypatch.setattr(LOCK, "pluginId", "com.perceptiveautomation.indigoplugin.zwave",
                        raising=False)
    body = _payload(_call(_handler(tmp_path), "all_devices", {"action": "all_off"}))
    assert body["devices"] == ["Front Door Lock (device is a lock)"]


def test_all_off_is_held_for_a_gated_device_of_a_class_not_known(tmp_path):
    class NewKindOfDevice(SimpleNamespace):
        pass
    h = _handler(tmp_path)
    confirm_gate.indigo.devices[100000199] = _dev(NewKindOfDevice, 100000199, "New Kind")
    runtime_config.configure(confirm_devices="100000199")
    body = _payload(_call(h, "all_devices", {"action": "all_off"}))
    assert any(d.startswith("New Kind") for d in body["devices"])


def test_lights_broadcasts_count_only_native_dimmers(tmp_path):
    h = _handler(tmp_path)
    assert not _held(_call(h, "all_devices", {"action": "lights_on"}))    # lock is a relay
    runtime_config.configure(confirm_devices="100000103, 100000107")
    body = _payload(_call(h, "all_devices", {"action": "lights_off"}))
    assert body["devices"] == ["Landing Lamp (device is on Claude Bridge's confirm list)"]


# ── execute_device_action: the device and the devices its settings name ──────

def test_a_plugin_action_whose_settings_name_a_lock_is_held(tmp_path):
    h = _handler(tmp_path)
    resp = _call(h, "execute_device_action", {
        "plugin_id": "com.example.actions", "action_type_id": "matchOnStateToVariable",
        "props": {"variable": "100000501", "deviceList": ["100000101"]}})
    assert _held(resp) and _payload(resp)["object_id"] == 100000101
    assert h.calls == []


def test_a_plugin_action_on_a_gated_device_is_held_and_a_harmless_one_runs(tmp_path):
    h = _handler(tmp_path)
    assert _held(_call(h, "execute_device_action",
                       {"device_id": "Garage Opener", "action_type_id": "open"}))
    assert not _held(_call(h, "execute_device_action",
                           {"plugin_id": "com.example.actions", "action_type_id": "report",
                            "props": {"deviceList": [100000104.0]}}))
    assert h.calls[0][0] == "execute_device_action"


# ── Settings ─────────────────────────────────────────────────────────────────

def test_switched_off_holds_nothing(tmp_path):
    runtime_config.configure(confirm_step_enabled=False)
    h = _handler(tmp_path)
    assert not _held(_call(h, "lock_control", {"device": "front door", "action": "unlock"}))
    assert h.calls == [("unlock_device", (100000101,), {})]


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


def test_one_key_flooding_cannot_evict_another_keys_token():
    now = [0.0]
    store = confirm_gate.PendingStore(clock=lambda: now[0])
    theirs = store.issue("key-b", "lock_control", {})
    mine = []
    for i in range(confirm_gate.MAX_PENDING + 10):
        now[0] += 0.01
        mine.append(store.issue("key-a", "lock_control", {"n": i}))
    assert store.take(theirs, "key-b")[0] is not None
    assert store.take(mine[0], "key-a")[0] is None        # the flooder lost its own oldest
    assert store.take(mine[-1], "key-a")[0] is not None


def test_the_default_clock_keeps_counting():
    store = confirm_gate.PendingStore()
    assert callable(store._clock) and store._clock() >= 0


def test_nothing_runs_until_confirmed_and_then_exactly_once(tmp_path):
    h = _handler(tmp_path)
    body = _payload(_call(h, "lock_control", {"device": 100000101, "action": "unlock"}))
    assert "user themselves asked" in body["instruction"]
    for key in ("confirmationRequired", "token", "tool", "instruction"):
        assert key in body
    assert _call(h, "confirm", {"token": body["token"]})["result"]["isError"] is False
    again = _call(h, "confirm", {"token": body["token"]})
    assert again["result"]["isError"] is True and len(h.calls) == 1


def test_another_key_cannot_spend_the_token_and_the_refusal_is_logged(tmp_path):
    h = _handler(tmp_path)
    tok = _payload(_call(h, "lock_control", {"device": 100000101, "action": "lock"}))["token"]
    resp = _call(h, "confirm", {"token": tok}, key="key-b")
    assert resp["result"]["isError"] is True and h.calls == []
    last = h.change_log.entries[-1]
    assert last["tool"] == "confirm" and last["outcome"] == "refused"
    assert tok not in json.dumps(h.change_log.entries)


def test_an_expired_or_unknown_token_is_refused_and_logged(tmp_path):
    h = _handler(tmp_path)
    now = [0.0]
    h._confirm_pending = confirm_gate.PendingStore(clock=lambda: now[0])
    tok = _payload(_call(h, "lock_control", {"device": 100000101, "action": "lock"}))["token"]
    now[0] = 500.0
    assert "expired" in _payload(_call(h, "confirm", {"token": tok}))["error"]
    assert _call(h, "confirm", {"token": "made-up"})["result"]["isError"] is True
    assert [e["outcome"] for e in h.change_log.entries if e["tool"] == "confirm"] == [
        "refused", "refused"]
    assert h.calls == []


def test_confirming_a_tool_that_no_longer_exists_is_refused(tmp_path):
    h = _handler(tmp_path)
    tok = _payload(_call(h, "lock_control", {"device": 100000101, "action": "lock"}))["token"]
    del h._tools["lock_control"]
    resp = _call(h, "confirm", {"token": tok})
    assert resp["error"]["code"] == -32602 and h.calls == []


def test_a_rate_limited_confirm_keeps_its_token(tmp_path):
    h = _handler(tmp_path, per_minute=1)
    tok = _payload(_call(h, "lock_control", {"device": 100000101, "action": "lock"}))["token"]
    limited = _call(h, "confirm", {"token": tok})
    assert limited["error"]["code"] == -32099 and h.calls == []
    h.rate_limiter = RateLimiter(per_minute=1000, per_day=10_000, logger=_LOG)
    assert _call(h, "confirm", {"token": tok})["result"]["isError"] is False
    assert h.calls == [("lock_device", (100000101,), {})]


def test_the_change_log_records_the_hold_and_the_confirmed_run(tmp_path):
    h = _handler(tmp_path, scopes=_KEYS)
    tok = _payload(_call(h, "lock_control", {"device": "front door", "action": "unlock"},
                         key="desk"))["token"]
    _call(h, "confirm", {"token": tok}, key="desk")
    held, ran = h.change_log.entries
    assert (held["tool"], held["outcome"], held["key"]) == ("lock_control",
                                                            "awaiting confirmation", "desk")
    assert (ran["tool"], ran["outcome"], ran["key"]) == ("lock_control", "ok", "desk")
    assert ran["args"] == {"device": 100000101, "action": "unlock"}
    assert "desk" not in json.dumps([e["args"] for e in h.change_log.entries])


def test_confirm_after_the_step_is_switched_off_still_runs_once(tmp_path):
    h = _handler(tmp_path)
    tok = _payload(_call(h, "lock_control", {"device": 100000101, "action": "lock"}))["token"]
    runtime_config.configure(confirm_step_enabled=False)
    _call(h, "confirm", {"token": tok})
    assert len(h.calls) == 1


# ── Both protocol eras behave the same ───────────────────────────────────────

def _era_handler(tmp_path):
    from test_protocol_handle_request import _make_handler as proto_handler
    h = _handler(tmp_path)
    p = proto_handler(tmp_path)
    for attr in ("_sessions", "_sessions_lock", "_session_idle_ttl", "_session_max",
                 "_resources"):
        setattr(h, attr, getattr(p, attr))
    h.external_tools = None
    return h


def test_legacy_and_modern_clients_are_both_held_and_confirm_the_same_way(tmp_path):
    from test_protocol_2026 import _modern
    from test_protocol_handle_request import _initialize, _post
    auth = {"authorization": "Bearer key-a"}

    legacy = _era_handler(tmp_path)
    sid = _initialize(legacy)

    def legacy_call(name, args):
        resp = _post(legacy, {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                              "params": {"name": name, "arguments": args}},
                     {"mcp-session-id": sid, **auth})
        return json.loads(resp["content"])["result"]

    body = json.loads(legacy_call("lock_control", {"device": "front door",
                                                   "action": "unlock"})["content"][0]["text"])
    assert body["confirmationRequired"] is True and legacy.calls == []
    legacy_call("confirm", {"token": body["token"]})
    assert legacy.calls == [("unlock_device", (100000101,), {})]

    modern = _era_handler(tmp_path)

    def modern_call(name, args):
        _, out = _modern(modern, "tools/call", {"name": name, "arguments": args},
                         headers={"mcp-protocol-version": "2026-07-28",
                                  "mcp-method": "tools/call", "mcp-name": name, **auth})
        return out["result"]

    body = json.loads(modern_call("lock_control", {"device": "front door",
                                                   "action": "unlock"})["content"][0]["text"])
    assert body["confirmationRequired"] is True and modern.calls == []
    modern_call("confirm", {"token": body["token"]})
    assert modern.calls == [("unlock_device", (100000101,), {})]


# ── Nothing actuating can skip the step unnoticed ────────────────────────────

# Tools that change something but cannot move a device the step guards.
HARMLESS = {
    "create_folder": "makes a folder",
    "delete_automation": "deletes, behind the delete gate; running nothing",
    "delete_device": "deletes, behind the delete gate; switching nothing",
    "delete_folder": "deletes a folder, behind the delete gate",
    "delete_script": "deletes a script file",
    "enable_device": "turns Indigo's communication with a device on or off, not the device",
    "log_message": "writes to the event log",
    "move_to_folder": "files an object in a folder",
    "plugin_refresh_deps": "reinstalls a plugin's packages",
    "rename_device": "renames a device",
    "restart_plugin": "restarts a plugin",
    "send_email": "sends an e-mail",
    "send_notification": "sends a notification",
    "variable_create": "makes a new variable, which no trigger watches yet",
    "variable_delete": "deletes a variable",
    "webhook_create": "adds an outbound webhook",
    "webhook_delete": "removes an outbound webhook",
    "webhook_list": "lists outbound webhooks",
}


def test_every_write_or_admin_tool_is_checked_or_exempt_with_a_reason():
    gated = registry.actuating_names()
    for name, spec in registry.load().items():
        if spec.scope == "read":
            continue
        reasons = [name in gated, name in confirm_gate.NOT_COVERED, name in HARMLESS]
        assert sum(reasons) == 1, (f"{name} must be exactly one of: actuates= on its @tool, "
                                   f"confirm_gate.NOT_COVERED, or HARMLESS here")
    for table in (confirm_gate.NOT_COVERED, HARMLESS):
        for name, why in table.items():
            assert registry.spec_for(name) is not None, f"{name} is not a tool any more"
            assert why.strip()


def test_every_actuating_tool_has_a_target_rule_and_its_argument_exists():
    gated = registry.actuating_names()
    assert set(confirm_gate._TARGETS) == set(gated)
    for name in gated:
        arg = confirm_gate._TARGETS[name][0]
        if arg is None:
            continue
        spec = registry.spec_for(name)
        assert arg in spec.properties, f"{name} has no argument {arg!r}"
        if name != "execute_device_action":
            assert arg in spec.required, f"{name}'s {arg!r} should be required"


def test_every_device_control_action_is_held_or_listed_as_not_moving():
    actions = set(registry.spec_for("device_control").properties["action"]["enum"])
    assert actions == set(confirm_gate._STATE_ACTIONS) | set(confirm_gate.NON_MOVING_ACTIONS)
    assert not set(confirm_gate._STATE_ACTIONS) & set(confirm_gate.NON_MOVING_ACTIONS)


def test_a_declared_tool_with_no_target_rule_is_held(monkeypatch):
    monkeypatch.delitem(confirm_gate._TARGETS, "fire_trigger")
    target = confirm_gate.Target(args={"trigger_id": 1})
    detail = confirm_gate.check("fire_trigger", {"trigger_id": 1}, target, _read)
    assert detail and "does not know" in detail["reason"]


def test_a_read_tool_cannot_declare_that_it_actuates():
    with pytest.raises(ValueError):
        registry.tool("x_nothing", description="d", scope="read", actuates="device")
    with pytest.raises(ValueError):
        registry.tool("x_nothing", description="d", scope="write", actuates="valve")


def test_the_security_page_names_every_tool_the_step_does_not_cover():
    import os
    from conftest import REPO_ROOT
    with open(os.path.join(REPO_ROOT, "docs", "security.md"), encoding="utf-8") as fh:
        text = fh.read()
    section = text.split("## The confirm step", 1)[1].split("\n## ", 1)[0]
    outside = section.split("### What it does not cover", 1)[1]
    for name in confirm_gate.NOT_COVERED:
        assert f"`{name}`" in outside, f"docs/security.md does not list {name} as not covered"
    for name in registry.actuating_names():
        assert f"`{name}`" in section, f"docs/security.md does not say {name} is checked"


# ── Plugin-provided tools can ask for the step ───────────────────────────────

def test_a_provider_tool_that_asks_is_held_and_one_that_does_not_runs(tmp_path):
    h = _handler(tmp_path)
    ran = []
    for name, confirm in (("garage_open", True), ("garage_status", False)):
        h._tools[name] = {"description": "d",
                          "inputSchema": {"type": "object", "properties": {}},
                          "function": (lambda n: lambda **kw: ran.append(n) or "{}")(name),
                          "external_provider": "com.example.garage", "write": True,
                          "confirm": confirm}
    from mcp_server.security import scope_manager
    scope_manager.register_dynamic_scope("garage_open", "write")
    scope_manager.register_dynamic_scope("garage_status", "write")
    try:
        resp = _call(h, "garage_open", {})
        assert _held(resp) and "com.example.garage" in _payload(resp)["reason"]
        assert ran == []
        _call(h, "confirm", {"token": _payload(resp)["token"]})
        assert ran == ["garage_open"]
        assert not _held(_call(h, "garage_status", {}))
    finally:
        scope_manager.unregister_dynamic_scopes(["garage_open", "garage_status"])


@pytest.mark.parametrize("still_allowed", [True, False])
def test_the_delete_setting_is_asked_again_when_a_held_call_is_confirmed(
        tmp_path, monkeypatch, still_allowed):
    """A plugin's tool that both removes something and asks to be confirmed:
    held, and run only if deleting is still allowed when the yes arrives."""
    from mcp_server.security import delete_gate, scope_manager
    monkeypatch.setattr(runtime_config, "_config",
                        {**runtime_config._config, "allow_destructive_delete": True})
    h = _handler(tmp_path)
    ran = []
    h._tools["garage_forget"] = {
        "description": "d", "external_provider": "com.example.garage", "write": True,
        "confirm": True, "function": lambda **kw: ran.append(kw) or "{}",
        "inputSchema": {"type": "object", "properties": {"confirm": {"type": "boolean"}}}}
    scope_manager.register_dynamic_scope("garage_forget", "write")
    delete_gate.register_dynamic_destructive("garage_forget")
    try:
        resp = _call(h, "garage_forget", {"confirm": True})
        assert _held(resp) and ran == []
        runtime_config.configure(allow_destructive_delete=still_allowed)
        _call(h, "confirm", {"token": _payload(resp)["token"]})
        assert ran == ([{}] if still_allowed else [])
    finally:
        scope_manager.unregister_dynamic_scopes(["garage_forget"])
        delete_gate.unregister_dynamic_destructive(["garage_forget"])


def test_callers_with_no_key_are_one_caller_to_the_confirm_step(tmp_path):
    """With no key there is nothing to tell two of them apart, so either may
    say yes; a caller with a key is not one of them, and the yes works once."""
    h = _handler(tmp_path)

    def keyless(name, args):
        return h._handle_tools_call(1, {"name": name, "arguments": args}, {})

    token = _payload(keyless("lock_control", {"device": 100000101, "action": "lock"}))["token"]
    assert _call(h, "confirm", {"token": token})["result"]["isError"] is True and h.calls == []
    assert keyless("confirm", {"token": token})["result"]["isError"] is False
    assert keyless("confirm", {"token": token})["result"]["isError"] is True
    assert len(h.calls) == 1


# ── The database store says when its newest file will not parse ──────────────

def test_the_store_reports_a_file_that_fails_to_parse(tmp_path):
    from mcp_server.adapters.indidb import IndiDbStructureStore
    db = tmp_path / "Indigo.indiDb"
    db.write_text("<not xml", encoding="utf-8")
    store = IndiDbStructureStore(db_path_supplier=lambda: str(db), logger=_LOG,
                                 stat_throttle_seconds=0)
    assert store.get_structure("action_group", 1) is None
    assert store.current_file_failing() is True


# ── Search: an honest "not found" ────────────────────────────────────────────

def _fmt(scores, state=False, filtered=False):
    results = {"devices": [{"id": i, "name": f"d{i}", "_similarity_score": s}
                           for i, s in enumerate(scores)]}
    return ResultFormatter().format_search_results(results, "kitchen lamp",
                                                   state_detected=state,
                                                   state_filtered=filtered)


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


def test_a_filter_does_not_turn_a_near_miss_into_a_match():
    # The rows all pass the filter; whether the words matched is another thing.
    out = _fmt([0.25], state=True, filtered=True)
    assert out["no_match"] is True and out["results"]["devices"][0]["partial_match"] is True


def test_a_state_word_with_no_filter_keeps_the_labels():
    # Deep review finding 128: a state word skipped the labels even when no
    # state filter ran, so a near miss read as a match.
    out = _fmt([0.25], state=True)
    assert out["no_match"] is True and out["results"]["devices"][0]["partial_match"] is True


# ── The device list setting (3.12.1) ─────────────────────────────────────────

def test_confirm_ids_text_reads_text_and_list_forms():
    from conftest import load_plugin_module
    mod = load_plugin_module()
    assert mod.confirm_ids_text(None) == ""
    assert mod.confirm_ids_text("100000301, 100000302") == "100000301, 100000302"
    assert mod.confirm_ids_text(["100000301", "100000302"]) == "100000301, 100000302"


def test_saved_text_list_is_moved_to_list_form_once():
    from conftest import load_plugin_module
    mod = load_plugin_module()
    p = object.__new__(mod.Plugin)
    p.pluginPrefs = {"confirm_devices": "100000301, 100000302\n100000303"}
    p._migrate_confirm_devices()
    assert list(p.pluginPrefs["confirm_devices"]) == ["100000301", "100000302", "100000303"]
    assert p.confirm_devices == "100000301, 100000302, 100000303"
    p._migrate_confirm_devices()                       # already a list: left alone
    assert list(p.pluginPrefs["confirm_devices"]) == ["100000301", "100000302", "100000303"]


# ── House-wide steps, script steps and condition scripts ─────────────────────

@pytest.mark.parametrize("gid,words", [
    (100000231, "'all off' step would switch Front Door Lock"),
    (100000233, "does not recognise"),
    (100000234, "runs a script"),
    (100000235, "runs a script"),
    (100000236, "condition is a script"),
    (100000237, "condition is a script"),
])
def test_house_wide_script_and_condition_steps_are_held(tmp_path, gid, words):
    h = _handler(tmp_path)
    resp = _call(h, "action_execute_group", {"action_group_id": gid})
    assert _held(resp) and words in _payload(resp)["reason"], resp
    assert h.calls == []


def test_all_lights_steps_run_when_no_gated_dimmer_answers_them(tmp_path):
    h = _handler(tmp_path)
    assert not _held(_call(h, "action_execute_group", {"action_group_id": 100000232}))
    assert not _held(_call(h, "action_execute_group", {"action_group_id": 100000238}))
    runtime_config.configure(confirm_devices="100000107")
    body = _payload(_call(h, "action_execute_group", {"action_group_id": 100000238}))
    assert "'all lights off' step would switch Landing Lamp" in body["reason"]
    assert "all lights off (every native device)" in body["acts_on"]


@pytest.mark.parametrize("tool,arg,oid", [
    ("fire_trigger", "trigger_id", 100000305),
])
def test_a_trigger_with_a_condition_script_is_held(tmp_path, tool, arg, oid):
    h = _handler(tmp_path)
    body = _payload(_call(h, tool, {arg: oid}))
    assert body["confirmationRequired"] is True and "a condition script" in body["acts_on"]


def test_a_broadcast_step_in_a_claude_event_trigger_is_held(tmp_path):
    STRUCTURES[("trigger", 100000306)] = {"ActionGroup": _steps({"Class": 1,
                                                                 "DeviceAction": 0})}
    try:
        h = _handler(tmp_path)
        h.plugin.event_triggers = _claude_triggers((100000306, "Claude All Off"))
        assert _held(_call(h, "fire_indigo_event", {"name": "bedtime"}))
    finally:
        del STRUCTURES[("trigger", 100000306)]


# ── The database file: a torn read or a vanished file holds that same call ───

def test_the_read_that_finds_a_torn_file_holds_its_own_call(tmp_path):
    h = _handler(tmp_path)
    failing = [False]

    def read(kind, eid):
        failing[0] = True                 # this read discovered the torn file
        return _read(kind, eid)
    h.indidb_store = SimpleNamespace(get_structure=read,
                                     current_file_failing=lambda: failing[0])
    resp = _call(h, "action_execute_group", {"action_group_id": 100000202})
    assert _held(resp) and "not reading cleanly" in _payload(resp)["reason"]


def test_a_failing_database_file_holds_claude_event_triggers(tmp_path):
    h = _handler(tmp_path)
    h.plugin.event_triggers = _claude_triggers((100000304, "Claude Lamp"))
    h.indidb_store.current_file_failing = lambda: True
    body = _payload(_call(h, "fire_indigo_event", {"name": "lamp"}))
    assert body["confirmationRequired"] is True
    assert "not reading cleanly" in body["triggers"][0] and h.calls == []


def test_the_store_reports_a_file_that_has_gone_missing(tmp_path):
    from mcp_server.adapters.indidb import IndiDbStructureStore
    db = tmp_path / "Indigo.indiDb"
    db.write_text('<?xml version="1.0" encoding="UTF-8"?>\n<Database type="dict">'
                  '<AppVers type="string">2025.2.0</AppVers></Database>', encoding="utf-8")
    store = IndiDbStructureStore(db_path_supplier=lambda: str(db), logger=_LOG,
                                 stat_throttle_seconds=0)
    store.get_structure("action_group", 1)
    assert store.current_file_failing() is False
    db.unlink()
    store.get_structure("action_group", 1)
    assert store.current_file_failing() is True


# ── Gaps the mutation run found ──────────────────────────────────────────────

def test_whole_float_ids_in_settings_reach_the_lock(tmp_path):
    h = _handler(tmp_path)
    for props in ({"target": 100000101.0}, {"deviceList": [100000104, 100000101.0]},
                  {"nested": {"ids": [100000101.0]}}):
        resp = _call(h, "execute_device_action", {
            "plugin_id": "com.example.actions", "action_type_id": "apply", "props": props})
        assert _held(resp) and _payload(resp)["object_id"] == 100000101, props
    assert h.calls == []


def test_a_confirmed_call_is_scope_checked_again_as_itself(tmp_path):
    # lock_control needs admin. A write key holding a token for it (it could
    # never get one through the front door) must still be refused.
    h = _handler(tmp_path, scopes=_KEYS)
    tok = h._confirm_store().issue("tablet", "lock_control",
                                   {"device": 100000104, "action": "unlock"})
    resp = _call(h, "confirm", {"token": tok}, key="tablet")
    assert resp["error"]["code"] == -32099 and h.calls == []


def test_lock_control_is_held_whatever_may_be_a_lock(tmp_path, fake_indigo):
    fake_indigo.devices[100000108] = _dev(RelayDevice, 100000108, "Shed Bolt")
    h = _handler(tmp_path)
    body = _payload(_call(h, "lock_control", {"device": 100000108, "action": "lock"}))
    assert body["confirmationRequired"] is True and body["reason"] == "locking or unlocking"
    assert h.calls == []


def test_lock_control_of_a_lamp_is_refused_and_nobody_is_asked(tmp_path):
    h = _handler(tmp_path)
    body = _payload(_call(h, "lock_control", {"device": 100000104, "action": "lock"}))
    assert "is not a lock" in body["error"] and "confirmationRequired" not in body
    assert h.calls == []


@pytest.mark.parametrize("platform,attrs,expected", [
    ("linux", {"CLOCK_BOOTTIME": 7, "CLOCK_MONOTONIC": 1}, 7),
    ("darwin", {"CLOCK_MONOTONIC": 6}, 6),
])
def test_the_token_clock_is_one_that_counts_through_sleep(monkeypatch, platform, attrs,
                                                         expected):
    used = []
    fake_time = SimpleNamespace(monotonic=lambda: -1.0,
                                clock_gettime=lambda cid: used.append(cid) or 42.0, **attrs)
    monkeypatch.setattr(confirm_gate, "time", fake_time)
    monkeypatch.setattr(confirm_gate.sys, "platform", platform)
    store = confirm_gate.PendingStore()
    assert store._clock() == 42.0 and used == [expected]


# ── Replies: the name note and the time taken ───────────────────────────────

def test_a_device_named_by_name_reports_its_match_and_time_taken(tmp_path):
    h = _handler(tmp_path)
    body = _payload(_call(h, "device_control", {"device": "hall lamp", "action": "on"}))
    assert body["matched_device"] == "Hall Lamp"
    assert isinstance(body["elapsed_ms"], int) and body["elapsed_ms"] >= 0


# ── duplicate: a copy is judged as running the original would be ─────────────
# A copied trigger or schedule is switched off, but set_enabled (not checked)
# could switch it on, so the copy is checked when it is made (wave 3, 3.13.0).

@pytest.mark.parametrize("kind,form,oid,method", [
    ("trigger", 100000301, 100000301, "duplicate_trigger"),
    ("trigger", "Arrive Home", 100000301, "duplicate_trigger"),
    ("trigger", "100000301", 100000301, "duplicate_trigger"),
    ("schedule", "morning garage", 100000401, "duplicate_schedule"),
    ("action_group", 100000201.0, 100000201, "duplicate_action_group"),
    ("action_group", "Goodnight", 100000203, "duplicate_action_group"),
])
def test_a_copy_of_an_automation_that_reaches_a_door_is_held(tmp_path, kind, form, oid,
                                                             method):
    h = _handler(tmp_path)
    resp = _call(h, "duplicate", {"kind": kind, "id": form, "new_name": "Spare"})
    assert _held(resp), resp
    body = _payload(resp)
    assert body["object_id"] == oid and body["action"] == f"copy {kind.replace('_', ' ')}"
    assert body["arguments"]["id"] == oid
    assert h.calls == []
    done = _call(h, "confirm", {"token": body["token"]})
    assert done["result"]["isError"] is False
    assert h.calls == [(method, (oid,), {"new_name": "Spare"})]


@pytest.mark.parametrize("kind,oid", [("trigger", 100000302), ("schedule", 100000402),
                                      ("action_group", 100000202)])
def test_a_copy_of_an_automation_that_reaches_nothing_held_runs(tmp_path, kind, oid):
    h = _handler(tmp_path)
    resp = _call(h, "duplicate", {"kind": kind, "id": oid})
    assert not _held(resp), resp
    assert h.calls and h.calls[0][1] == (oid,)


def test_a_copy_of_a_held_device_is_held_and_says_the_copy_is_not_listed(tmp_path):
    h = _handler(tmp_path)
    body = _payload(_call(h, "duplicate", {"kind": "device", "id": "100000103"}))
    assert body["confirmationRequired"] is True
    assert "not on the list" in body["reason"] and body["action"] == "copy device"
    assert body["arguments"]["id"] == 100000103
    assert not _held(_call(h, "duplicate", {"kind": "device", "id": 100000104}))
    assert h.calls == [("duplicate_device", (100000104,), {"new_name": None})]


@pytest.mark.parametrize("args,words", [
    ({"kind": "device", "id": "Front Door Lock"}, "numeric id"),
    ({"kind": "device", "id": 999}, "No device has id 999"),
    ({"kind": "action_group", "id": "Twin"}, "2 action groups are called 'Twin'"),
    ({"kind": "trigger", "id": "Nobody"}, "No trigger is called 'Nobody'"),
])
def test_a_copy_whose_source_names_nothing_or_too_much_is_refused(tmp_path, args, words):
    h = _handler(tmp_path)
    resp = _call(h, "duplicate", args)
    assert resp["result"]["isError"] is True
    assert words in _payload(resp)["error"]
    assert h.calls == []


def test_a_copy_of_a_kind_duplicate_does_not_take_is_refused_by_the_tool(tmp_path):
    h = _handler(tmp_path)
    resp = _call(h, "duplicate", {"kind": "variable", "id": 1})
    assert "'kind' must be one of" in refusal_of(resp) and h.calls == []


# ── Settings that are missing, or not a plain yes or no ──────────────────────

@pytest.mark.parametrize("saved", [None, "maybe"])
def test_the_step_stays_on_when_its_setting_is_missing_or_unreadable(tmp_path, monkeypatch,
                                                                     saved):
    monkeypatch.setattr(runtime_config, "_config",
                        {} if saved is None else {"confirm_step_enabled": saved})
    h = _handler(tmp_path)
    assert _held(_call(h, "lock_control", {"device": 100000101, "action": "unlock"}))
    assert h.calls == []


@pytest.mark.parametrize("setting", ["IsLockSubType", "MCPMustConfirm"])
@pytest.mark.parametrize("word", ["True", "1", "yes", "on"])
def test_a_device_setting_written_as_a_word_still_holds(tmp_path, fake_indigo, setting, word):
    plug = _dev(RelayDevice, 100000108, "Shed Plug", **{setting: word})
    fake_indigo.devices[plug.id] = plug
    h = _handler(tmp_path)
    assert _held(_call(h, "device_control", {"device": 100000108, "action": "on"}))
    assert h.calls == []


def test_a_house_wide_command_counts_a_kind_of_device_it_does_not_know(tmp_path,
                                                                      fake_indigo):
    class NewKindOfDevice(SimpleNamespace):
        pass
    fake_indigo.devices[100000108] = _dev(NewKindOfDevice, 100000108, "New Thing")
    runtime_config.configure(confirm_devices="100000108")
    for action in ("lights_on", "lights_off", "all_off"):
        h = _handler(tmp_path)
        resp = _call(h, "all_devices", {"action": action})
        assert _held(resp) and "New Thing" in str(_payload(resp)["devices"]), action
        assert h.calls == []


# ── What a condition and a plugin action reach ───────────────────────────────

def test_a_condition_script_kept_with_the_action_steps_is_held(tmp_path):
    h = _handler(tmp_path)
    steps = {**_steps({"Class": 1, "DeviceID": 100000104}),
             "Condition": {"Type": 4, "ScriptSource": "return True"}}
    h.indidb_store = SimpleNamespace(get_structure=lambda kind, eid: {"ActionGroup": steps},
                                     current_file_failing=lambda: False)
    resp = _call(h, "execute_schedule_now", {"schedule_id": 100000402})
    assert _held(resp) and "condition is a script" in _payload(resp)["reason"], resp
    assert h.calls == []


def test_a_confirmed_plugin_action_reaches_the_device_it_was_held_for(tmp_path, fake_indigo):
    """Held by name; by the time it is approved another device has the name."""
    h = _handler(tmp_path)
    resp = _call(h, "execute_device_action",
                 {"device_id": "Garage Opener", "action_type_id": "open"})
    assert _held(resp)
    fake_indigo.devices[100000102] = _dev(RelayDevice, 100000102, "Old Garage Opener",
                                          sub="Garage Controller",
                                          plugin="com.example.garage")
    fake_indigo.devices[100000108] = _dev(RelayDevice, 100000108, "Garage Opener",
                                          plugin="com.example.other")
    _call(h, "confirm", {"token": _payload(resp)["token"]})
    ((_, args, kwargs),) = h.calls
    sent = list(args) + list(kwargs.values())
    assert 100000102 in sent and "Garage Opener" not in sent, sent


def test_what_is_approved_is_what_was_asked_though_the_caller_changes_it():
    store = confirm_gate.PendingStore()
    args = {"device": 100000101, "action": "unlock"}
    token = store.issue("key-a", "lock_control", args)
    args["device"] = 100000104
    entry, _ = store.take(token, "key-a")
    assert entry["args"] == {"device": 100000101, "action": "unlock"}
