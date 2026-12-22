#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_device_control_causes.py
# Description: who_controls and explain_device_changes through the real
#              dispatcher: a plugin event that only watches a device is not a
#              control; a watched device's unrelated reports (lux, battery) or
#              the wrong value are not a trigger's event; a script line is a
#              cause only on word boundaries, before the change, and where an
#              automation is hidden; an unreadable database is said, not read
#              as "nothing"; buttons that run an action group are found; a
#              linked script is matched by its folder, and its route is whole;
#              failed sends and a quick reversal are counted right.
# Author:      CliveS & Claude Opus 5.5
# Date:        07-12-2026
# Version:     1.0

import base64
import datetime

from conftest import dispatch_tool
from mcp_server.adapters.indidb.store import IndiDbStructureStore
import test_device_control_map as _map
from test_device_control_map import (FakeDev, SCHED_LINKED, TRIG_OFF,  # noqa: F401
                                     _db_with_linked_schedule, _line, _switch, _write)

rig = _map.rig   # the shared fixture, made visible to pytest in this module
from test_indidb_adapter import AG_INNER, AG_OUTER, DEV_LAMP, DEV_SENSOR, TRIG_MOTION


def _who(tmp_path, cmap, device, **extra):
    return dispatch_tool(tmp_path, "who_controls", {"device": device, **extra},
                         device_control_map=cmap)


def _explain(tmp_path, cmap, device, **extra):
    return dispatch_tool(tmp_path, "explain_device_changes", {"device": device, **extra},
                         device_control_map=cmap)


def _ago(hours=2):
    return datetime.datetime.now().replace(microsecond=0) - datetime.timedelta(hours=hours)


# ── who_controls ─────────────────────────────────────────────────────────────

def test_a_plugin_event_that_watches_the_device_does_not_control_it(rig, tmp_path):
    cmap, _ = rig
    out = _who(tmp_path, cmap, DEV_SENSOR)
    assert TRIG_OFF not in [c["id"] for c in out["controls"]]
    assert TRIG_OFF in [r["id"] for r in out["reacts_to_it"]]


def test_an_unreadable_database_is_said_not_read_as_nothing(rig, tmp_path, monkeypatch):
    cmap, _ = rig
    gone = IndiDbStructureStore(lambda: str(tmp_path / "gone.indiDb"), stat_throttle_seconds=0)
    cmap.store = gone
    monkeypatch.setattr(cmap.detail, "_lookup_name",
                        lambda kind, eid: "Test Lamp" if eid == DEV_LAMP else None)
    out = _who(tmp_path, cmap, DEV_LAMP, include_scripts=False, include_plugins=False,
               include_control_pages=False)
    assert out["automations_checked"] is False
    assert "not checked" in out["summary"] and not out["summary"].startswith("Nothing in Indigo")


def test_a_button_that_runs_an_action_group_acting_on_it_is_found(rig, tmp_path):
    cmap, _ = rig
    pages = {7001: [{"index": 0, "type": "action_group", "caption": "Evening",
                     "on_tap": [{"action_class": "action group (class 100)",
                                 "action_group_id": AG_OUTER}]},
                    {"index": 1, "type": "action_group", "caption": "Inner",
                     "target": {"id": AG_INNER}, "action_class": "execute_group"}]}
    cmap.page_reader = lambda pid: (pages.get(pid), None)
    cmap.control_pages_provider = lambda: [(7001, "Study")]
    out = _who(tmp_path, cmap, DEV_LAMP)
    found = {p["element"]: p["does"] for p in out["control_pages"]}
    assert "Outer Wrapper Group" in found["Evening"]
    assert "Inner Lamp Group" in found["Inner"]


def _link(path):
    return base64.b64encode(b"\x00\x01book\x00" + path.encode("ascii") + b"\x00\x02").decode()


def test_a_linked_script_is_matched_by_its_folder_and_the_whole_route(rig, tmp_path):
    cmap, _ = rig
    step = f"""<Action type="dict">
                        <Class type="integer">101</Class>
                        <ScriptUseLink type="bool">true</ScriptUseLink>
                        <ScriptLink2 type="string">{_link('/x/python scripts/chain_test.py')}</ScriptLink2>
                    </Action>
                </ActionSteps>"""
    db = _db_with_linked_schedule()
    at = db.index(f"<ID type=\"integer\">{AG_INNER}</ID>")
    end = db.index("</ActionSteps>", at)
    (tmp_path / "Synthetic.indiDb").write_text(
        db[:end] + step + db[end + len("</ActionSteps>"):], encoding="utf-8")
    py = tmp_path / "Python Scripts"
    other = tmp_path / "Scripts"
    other.mkdir()
    (py / "Chain_Test.py").write_text(f"indigo.device.turnOn({DEV_LAMP})\n", encoding="utf-8")
    # The schedule's linked file is .../scripts/lamp_evening.py: the copy in
    # Python Scripts is a different file of the same name.
    (other / "Lamp_Evening.py").write_text(f"indigo.device.turnOn({DEV_LAMP})\n",
                                           encoding="utf-8")
    cmap.script_dirs_provider = lambda: [str(py), str(other)]
    out = _who(tmp_path, cmap, DEV_LAMP, include_plugins=False, include_control_pages=False)
    scripts = {s["script"]: s for s in out["scripts"]}
    assert scripts["Scripts/Lamp_Evening.py"]["run_by"] == ["Evening Lamp Script"]
    assert isinstance(scripts["Python Scripts/Lamp_Evening.py"]["run_by"], str)  # nobody
    routes = [c for c in out["controls"] if c["how"] == "linked script"
              and c["id"] == TRIG_MOTION]
    assert routes and [a["id"] for a in routes[0]["via_action_groups"]] == [AG_OUTER, AG_INNER]


# ── explain_device_changes ───────────────────────────────────────────────────

def _history(rows_by_device):
    fmt = "%Y-%m-%d %H:%M:%S"

    def reader(did, hours, columns, seconds=None):
        rows = rows_by_device.get(did)
        if rows is None:
            return {"success": False, "error": "no table"}
        out = []
        for ts, values in rows:
            row = {"ts": ts.strftime(fmt)}
            row.update({c: values.get(c) for c in (columns or values)})
            out.append(row)
        return {"success": True, "rows": out}
    return reader


def test_a_lux_report_from_a_watched_sensor_is_not_the_triggers_event(rig, tmp_path):
    cmap, logs = rig
    at = _ago()
    cmap.history_reader = _history({DEV_SENSOR: [(at, {"illuminance": 40})]})
    _write(logs, [(at, _line(at, "Z-Wave", 'sent "Test Lamp" off'))])
    event = _explain(tmp_path, cmap, DEV_LAMP, days=1)["events"][0]
    assert event["likely_cause"] is None


def test_the_wrong_value_is_not_the_triggers_event(rig, tmp_path):
    cmap, logs = rig
    at = _ago()
    # The motion trigger fires on the sensor becoming on; it went off.
    cmap.history_reader = _history({DEV_SENSOR: [(at, {"onoffstate": 0})]})
    _write(logs, [(at, _line(at, "Z-Wave", 'sent "Test Lamp" on'))])
    event = _explain(tmp_path, cmap, DEV_LAMP, days=1)["events"][0]
    assert event["likely_cause"] is None


def test_a_script_line_about_a_longer_name_is_not_the_cause(rig, tmp_path):
    cmap, logs = rig
    devices = list(cmap.devices_provider()) + [FakeDev(444999111, "Test Lamp Plug", {})]
    cmap.devices_provider = lambda: devices
    at = _ago()
    _write(logs, [
        (at - datetime.timedelta(seconds=1),
         _line(at - datetime.timedelta(seconds=1), "Script", "Test Lamp Plug turned ON")),
        (at, _line(at, "Z-Wave", 'sent "Test Lamp" on')),
    ])
    assert _explain(tmp_path, cmap, DEV_LAMP, days=1)["events"][0]["likely_cause"] is None


def test_a_script_error_or_a_later_line_is_not_the_cause(rig, tmp_path):
    cmap, logs = rig
    at = _ago()
    _write(logs, [
        (at - datetime.timedelta(seconds=1),
         _line(at - datetime.timedelta(seconds=1), "Script Error", "Test Lamp failed")),
        (at, _line(at, "Z-Wave", 'sent "Test Lamp" on')),
        (at + datetime.timedelta(seconds=1),
         _line(at + datetime.timedelta(seconds=1), "Script", "Test Lamp is now on")),
    ])
    assert _explain(tmp_path, cmap, DEV_LAMP, days=1)["events"][0]["likely_cause"] is None


def test_a_script_line_is_a_cause_only_with_a_hidden_automation(rig, tmp_path, monkeypatch):
    cmap, logs = rig
    _switch(tmp_path, SCHED_LINKED, Enabled=True, TimeType=2)
    at = _ago()
    _write(logs, [
        (at - datetime.timedelta(seconds=1),
         _line(at - datetime.timedelta(seconds=1), "Script", "Test Lamp turned ON")),
        (at, _line(at, "Z-Wave", 'sent "Test Lamp" on')),
    ])
    cause = _explain(tmp_path, cmap, DEV_LAMP, days=1)["events"][0]["likely_cause"]
    assert cause["entity_type"] == "script" and cause["confidence"] == "heuristic"
    monkeypatch.setattr(cmap, "_hidden_controllers", lambda *a, **k: [])
    event = _explain(tmp_path, cmap, DEV_LAMP, days=1)["events"][0]
    assert event["likely_cause"] is None and "nearby_script_line" in event


def test_a_failed_send_is_not_a_change_and_a_quick_reversal_is_two(rig, tmp_path):
    cmap, logs = rig
    at = _ago()
    _write(logs, [
        (at - datetime.timedelta(minutes=5),
         _line(at - datetime.timedelta(minutes=5), "Z-Wave Error",
               'send "Test Lamp" on failed (no ack)')),
        (at, _line(at, "Z-Wave", 'sent "Test Lamp" on')),
        (at + datetime.timedelta(seconds=1),
         _line(at + datetime.timedelta(seconds=1), "Z-Wave", 'received "Test Lamp" is on')),
        (at + datetime.timedelta(seconds=2),
         _line(at + datetime.timedelta(seconds=2), "Z-Wave", 'sent "Test Lamp" off')),
    ])
    out = _explain(tmp_path, cmap, DEV_LAMP, days=1)
    assert out["change_count"] == 2
    assert [e["what"] for e in out["events"]] == ["sent off", "sent on"]


def test_a_newer_file_that_will_not_parse_marks_the_reply_stale(rig, tmp_path):
    import os
    cmap, _ = rig
    assert _who(tmp_path, cmap, DEV_LAMP)["structure_source"].get("stale") is None
    db = tmp_path / "Synthetic.indiDb"
    db.write_text("<Database><broken", encoding="utf-8")
    later = db.stat().st_mtime + 60
    os.utime(db, (later, later))
    source = _who(tmp_path, cmap, DEV_LAMP)["structure_source"]
    assert source["available"] is True and source["stale"] is True
    assert "could not be read" in source["note"]
