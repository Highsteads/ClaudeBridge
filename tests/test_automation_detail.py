#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_automation_detail.py
# Description: Tests for the automation introspection handler + renderer
#              (get_*_details, find_automation_references, investigate_event)
#              added in ClaudeBridge v2.12.0.
# Author:      CliveS & Claude Fable 5
# Date:        03-07-2026
# Version:     1.0

import datetime

import pytest

from mcp_server.adapters.indidb.store import IndiDbStructureStore
from mcp_server.tools.automation_detail import detail_renderer
from mcp_server.tools.automation_detail.automation_detail_handler import (
    AutomationDetailHandler,
)

from test_indidb_adapter import (
    SYNTHETIC_DB, DEV_LAMP, DEV_SENSOR, VAR_MODE,
    AG_INNER, AG_OUTER, TRIG_MOTION, SCHED_NIGHT,
)

NAMES = {
    ("device", DEV_LAMP):        "Test Lamp",
    ("device", DEV_SENSOR):      "Test Motion Sensor",
    ("variable", VAR_MODE):      "house_mode",
    ("action_group", AG_INNER):  "Inner Lamp Group",
    ("action_group", AG_OUTER):  "Outer Wrapper Group",
}


def _name_lookup(kind, entity_id):
    return NAMES.get((kind, entity_id))


@pytest.fixture()
def store(tmp_path):
    path = tmp_path / "Synthetic.indiDb"
    path.write_text(SYNTHETIC_DB, encoding="utf-8")
    return IndiDbStructureStore(lambda: str(path), stat_throttle_seconds=0.0)


class FakeLogQuery:
    """Stub with the _read_log_range surface investigate_event uses."""

    def __init__(self, entries):
        self.entries = entries

    def _read_log_range(self, after_dt, before_dt, line_count, limit=2000, keep=None):
        # Matches the real (entries, meta) return added in v2.17.0, and the
        # limit/keep parameters investigate_event passes since 3.0.1.
        kept = [e for e in self.entries if keep is None or keep(e)]
        return kept, {"scanned_from": "", "scanned_to": "",
                      "span_days": 1, "span_clamped": False}


@pytest.fixture()
def handler(store):
    return AutomationDetailHandler(
        data_provider=None, structure_store=store, log_query_handler=None)


# ── Renderer: conditions ─────────────────────────────────────────────────────

def test_render_compound_condition(store):
    record = store.get_structure("trigger", TRIG_MOTION)
    rendered = detail_renderer.render_condition(record["Condition"], _name_lookup)
    assert rendered["type"].startswith("compound")
    assert rendered["logic"].startswith("AND")
    inner_types = [c["type"] for c in rendered["conditions"]]
    assert any(t.startswith("variable comparison") for t in inner_types)
    assert any(t.startswith("device state comparison") for t in inner_types)
    var_cond = rendered["conditions"][0]
    assert var_cond["variable"] == {"id": VAR_MODE, "name": "house_mode"}


def test_render_always_condition():
    assert detail_renderer.render_condition(None, _name_lookup) == {"type": "always"}
    assert detail_renderer.render_condition({"Type": 0}, _name_lookup)["type"].startswith("always")


# ── Renderer: action steps ───────────────────────────────────────────────────

def test_render_action_steps_decoding(store):
    record = store.get_structure("trigger", TRIG_MOTION)
    steps = detail_renderer.render_action_steps(
        record["ActionGroup"]["ActionSteps"], _name_lookup)
    assert len(steps) == 3
    # Brightness value 660 is tenths of a percent.
    assert steps[0]["action"].startswith("set brightness")
    assert steps[0]["brightness_percent"] == 66.0
    assert steps[0]["device"] == {"id": DEV_LAMP, "name": "Test Lamp"}
    assert steps[1]["action_group"] == {"id": AG_OUTER, "name": "Outer Wrapper Group"}
    assert steps[2]["variable"] == {"id": VAR_MODE, "name": "house_mode"}
    assert steps[2]["value"] == "active"


def test_render_embedded_script_and_delay(store):
    record = store.get_structure("schedule", SCHED_NIGHT)
    steps = detail_renderer.render_action_steps(
        record["ActionGroup"]["ActionSteps"], _name_lookup, include_scripts=True)
    assert steps[0]["delay_seconds"] == 120
    script = steps[1]["script"]
    assert script["kind"] == "embedded"
    assert str(DEV_LAMP) in script["source"]

    trimmed = detail_renderer.render_action_steps(
        record["ActionGroup"]["ActionSteps"], _name_lookup, include_scripts=False)
    assert "source" not in trimmed[1]["script"]
    assert trimmed[1]["script"]["lines"] == 2


# ── Handler: get_details ─────────────────────────────────────────────────────

def test_get_trigger_details(handler):
    details = handler.get_details("trigger", TRIG_MOTION)
    assert details["success"] is True
    assert details["name"] == "Motion Turns On Lamp"
    assert details["event"]["device"]["id"] == DEV_SENSOR
    assert details["event"]["change"].startswith("becomes on/true")
    assert len(details["action_steps"]) == 3
    assert details["structure_source"]["available"] is True


def test_get_schedule_details_timing(handler):
    details = handler.get_details("schedule", SCHED_NIGHT)
    assert details["success"] is True
    assert details["timing"]["at"] == "23:50"
    assert details["timing"]["repeat_every_days"] == 1


def test_get_details_by_name_and_missing(handler):
    by_name = handler.get_details("action_group", "Inner Lamp Group")
    assert by_name["success"] is True and by_name["id"] == AG_INNER
    missing = handler.get_details("trigger", 999)
    assert missing["success"] is False and "not found" in missing["error"]
    bad_type = handler.get_details("banana", 1)
    assert bad_type["success"] is False


# ── Handler: find_automation_references ──────────────────────────────────────

def test_find_references_roles_and_chain(handler):
    result = handler.find_automation_references(
        "device", DEV_LAMP, include_server_check=False)
    assert result["success"] is True
    assert result["target"]["name"] == "Test Lamp"
    by_role = {}
    for ref in result["references"]:
        by_role.setdefault(ref["role"], []).append(ref)
    assert "acts_on" in by_role and "condition_reads" in by_role
    chained = [r for r in result["references"]
               if "via_action_groups" in r and r["id"] == TRIG_MOTION]
    assert chained
    chain_names = [ag["name"] for ag in chained[0]["via_action_groups"]]
    assert chain_names == ["Outer Wrapper Group", "Inner Lamp Group"]
    assert all(ref["source"] == "database_file" for ref in result["references"])


def test_find_references_requires_numeric_id(handler):
    result = handler.find_automation_references("device", "Test Lamp")
    assert result["success"] is False


# ── Handler: investigate_event ───────────────────────────────────────────────

def _log_entry(ts, source, message):
    return {"TimeStamp": ts.strftime("%Y-%m-%d %H:%M:%S.000"),
            "TypeStr": source, "Message": message}


def test_investigate_event_ranks_structural_cause_first(store):
    now = datetime.datetime.now().replace(microsecond=0)
    entries = [
        _log_entry(now - datetime.timedelta(seconds=95), "Schedule",
                   "Nightly Lamp Off"),
        _log_entry(now - datetime.timedelta(seconds=3), "Trigger",
                   "Motion Turns On Lamp"),
        _log_entry(now - datetime.timedelta(seconds=2), "Action Group",
                   "Some Unrelated Group"),
        _log_entry(now, "Z-Wave",
                   'received "Test Lamp" status update is on'),
    ]
    handler = AutomationDetailHandler(
        data_provider=None, structure_store=store,
        log_query_handler=FakeLogQuery(entries))

    result = handler.investigate_event(device_id=DEV_LAMP,
                                       lookback_seconds=60)
    assert result["success"] is True
    assert result["target_event"]["device"]["name"] == "Test Lamp"
    candidates = result["candidates"]
    assert candidates, "expected ranked candidates"
    top = candidates[0]
    assert top["name"] == "Motion Turns On Lamp"
    assert top["relationship"]["role"] == "acts_on"
    # The schedule fired outside the 60s lookback — must be absent.
    assert all(c["name"] != "Nightly Lamp Off" for c in candidates)
    unrelated = [c for c in candidates if c["name"] == "Some Unrelated Group"]
    assert unrelated and "it only ran near it" in unrelated[0]["evidence"][-1]


def test_investigate_event_no_match(store):
    handler = AutomationDetailHandler(
        data_provider=None, structure_store=store,
        log_query_handler=FakeLogQuery([]))
    result = handler.investigate_event(search_text="never logged anywhere")
    assert result["success"] is False
    assert "hint" in result


def test_investigate_event_requires_target(store):
    handler = AutomationDetailHandler(
        data_provider=None, structure_store=store,
        log_query_handler=FakeLogQuery([]))
    result = handler.investigate_event()
    assert result["success"] is False


# ── Handler: script-folder references (v2.22.0) ──────────────────────────────

@pytest.fixture()
def script_folder(tmp_path):
    d = tmp_path / "Python Scripts"
    d.mkdir()
    (d / "Lamp_Driver.py").write_text(
        f"LAMP = {DEV_LAMP}\n"
        f"indigo.device.turnOn({DEV_LAMP})\n",
        encoding="utf-8",
    )
    (d / "Innocent.py").write_text("x = 1\n", encoding="utf-8")
    return d


@pytest.fixture()
def script_handler(store, script_folder):
    return AutomationDetailHandler(
        data_provider=None, structure_store=store, log_query_handler=None,
        script_dirs_provider=lambda: [str(script_folder)])


def test_find_references_includes_scripts(script_handler):
    result = script_handler.find_automation_references(
        "device", DEV_LAMP, include_server_check=False)
    scripts = [r for r in result["references"] if r["entity_type"] == "script"]
    assert len(scripts) == 1
    ref = scripts[0]
    assert ref["name"] == "Lamp_Driver.py"
    assert ref["role"] == "script_reference"
    assert ref["lines"] == [1, 2]
    assert ref["source"] == "script_folder"
    assert "lines 1, 2" in ref["detail"]
    # The script reference is counted like any other.
    assert result["count"] == len(result["references"])


def test_script_references_do_not_break_the_server_merge(script_handler):
    """_merge_server_dependencies keys on (entity_type, id) and a script has no
    id — so the scan must run after it, not before."""
    result = script_handler.find_automation_references(
        "device", DEV_LAMP, include_server_check=True)
    assert result["success"] is True
    assert any(r["entity_type"] == "script" for r in result["references"])


def test_what_only_the_server_knows_of_is_listed_too(handler, monkeypatch):
    """Indigo is asked about this one object, not the rest of a device's
    group, and what its file does not show is marked as the server's."""
    from types import SimpleNamespace

    from mcp_server.common import delete_effects
    asked = []

    def get_dependencies(oid, includeGroupedElems=True):
        asked.append((oid, includeGroupedElems))
        return {"triggers": [{"ID": TRIG_MOTION, "Name": "Motion Turns On Lamp"},
                             {"ID": 909090909, "Name": "Made a moment ago"}]}

    def references(lookup):
        monkeypatch.setattr(delete_effects, "indigo",
                            SimpleNamespace(device=SimpleNamespace(getDependencies=lookup)))
        return handler.find_automation_references("device", DEV_LAMP, include_scripts=False)
    out = references(get_dependencies)
    source = {r["id"]: r["source"] for r in out["references"]}
    assert asked == [(DEV_LAMP, False)]
    assert source[TRIG_MOTION] == "database_file+server" and source[909090909] == "server"

    def broken(oid, includeGroupedElems=True):
        raise OSError("no reply")
    assert any("dependency check unavailable: no reply" in n for n in references(broken)["notes"])


def test_include_scripts_false_suppresses_the_scan(script_handler):
    result = script_handler.find_automation_references(
        "device", DEV_LAMP, include_server_check=False, include_scripts=False)
    assert not [r for r in result["references"] if r["entity_type"] == "script"]
    assert not any("plugin bundles" in n for n in result["notes"])


def test_plugin_source_caveat_is_always_stated(script_handler):
    """An empty script result must not read as 'nothing references this'."""
    result = script_handler.find_automation_references(
        "device", DEV_SENSOR, include_server_check=False)
    assert any("plugin bundles" in n for n in result["notes"])


def test_missing_script_folder_is_reported_not_silent(store):
    handler = AutomationDetailHandler(
        data_provider=None, structure_store=store, log_query_handler=None,
        script_dirs_provider=lambda: [])
    result = handler.find_automation_references(
        "device", DEV_LAMP, include_server_check=False)
    assert result["success"] is True
    assert any("No Indigo script folder" in n for n in result["notes"])


def test_script_scan_failure_degrades_with_a_note(store):
    def boom():
        raise OSError("disk gone")

    handler = AutomationDetailHandler(
        data_provider=None, structure_store=store, log_query_handler=None,
        script_dirs_provider=boom)
    result = handler.find_automation_references(
        "device", DEV_LAMP, include_server_check=False)
    assert result["success"] is True
    assert any("Script folder scan unavailable" in n for n in result["notes"])



# ── Indigo's own schedules are not in the database file (3.12.11) ───────────

def test_indigos_own_schedule_is_named_as_such(handler, monkeypatch):
    monkeypatch.setattr(handler, "_lookup_name",
                        lambda kind, eid: "_internal_sunrise_" if (kind, eid) == ("schedule", 754025948) else None)
    eid, record, why = handler._resolve_structure("schedule", 754025948)
    assert eid is None and record is None
    assert "Indigo's own" in why and "_internal_sunrise_" in why
    assert "flushed" not in why


def test_an_ordinary_missing_id_keeps_the_not_flushed_reply(handler, monkeypatch):
    monkeypatch.setattr(handler, "_lookup_name", lambda kind, eid: None)
    _eid, _record, why = handler._resolve_structure("schedule", 754025948)
    assert "may not be flushed yet" in why and "Indigo's own" not in why


def test_a_live_object_with_an_ordinary_name_keeps_the_not_flushed_reply(handler, monkeypatch):
    monkeypatch.setattr(handler, "_lookup_name", lambda kind, eid: "Bedtime")
    _eid, _record, why = handler._resolve_structure("schedule", 754025948)
    assert "may not be flushed yet" in why and "Indigo's own" not in why


def test_a_name_lookup_that_fails_still_answers_not_found(handler, monkeypatch):
    def boom(kind, eid):
        raise RuntimeError("store has no names")
    monkeypatch.setattr(handler, "_lookup_name", boom)
    _eid, _record, why = handler._resolve_structure("schedule", 754025948)
    assert "may not be flushed yet" in why


def test_only_a_schedule_is_looked_up_by_name(handler, monkeypatch):
    seen = []
    monkeypatch.setattr(handler, "_lookup_name", lambda kind, eid: seen.append(kind) or "_internal_x")
    _eid, _record, why = handler._resolve_structure("trigger", 754025948)
    assert seen == [] and "may not be flushed yet" in why



def test_rule_comparison_codes_are_named():
    """Every device-state and variable rule code 0-5 has a name (12-12-2026: code 2,
    is equal to, read "unknown", and code 5 read "numeric comparison against value")."""
    for code in range(6):
        dev = detail_renderer.render_condition(
            {"Type": 7, "DevID": 0, "DevState": "voltage", "DevComp": code,
             "DevValue": "12.3"}, _name_lookup, True)
        var = detail_renderer.render_condition(
            {"Type": 3, "VarID": 0, "VarState": code, "VarValue": "home"},
            _name_lookup, True)
        assert not dev["comparison"].startswith("unknown"), dev
        assert not var["comparison"].startswith("unknown"), var
        assert dev["comparison"].endswith(f"(code {code})")
    less = detail_renderer.render_condition(
        {"Type": 7, "DevID": 0, "DevState": "voltage", "DevComp": 5, "DevValue": "12.3"},
        _name_lookup, True)
    assert less["comparison"] == "is less than value (code 5)"
    assert less["value"] == "12.3"
    equal = detail_renderer.render_condition(
        {"Type": 7, "DevID": 0, "DevState": "timerStatus", "DevComp": 2,
         "DevValue": "inactive"}, _name_lookup, True)
    assert equal["comparison"] == "is equal to value (unverified) (code 2)"
    assert detail_renderer.render_condition(
        {"Type": 7, "DevID": 0, "DevComp": 6}, _name_lookup, True)["comparison"] \
        == "unknown (code 6)"
