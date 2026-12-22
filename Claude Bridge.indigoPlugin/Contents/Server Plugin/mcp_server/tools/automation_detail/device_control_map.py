#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    device_control_map.py
# Description: One-call answers to "what can switch this device, and when?"
#              (who_controls) and "what switched it, each time, over the last
#              days?" (explain_device_changes).
# Author:      CliveS & Claude Opus 5.5
# Date:        21-11-2026
# Version:     1.0

"""
Everything in Indigo that can change one device, in one reply.

find_automation_references already says WHICH automations reference a device.
It does not say when they fire, under what conditions, whether they are
enabled, or what they do to the device, so answering "what turns this on at
8pm?" took one get_automation call per hit. who_controls joins those together,
and also looks in four places no reference lookup covered:

  - control page buttons whose action steps act on the device
  - linked script files: a schedule that runs a .py file on disk which
    mentions the device (embedded scripts were already covered)
  - other devices' settings that hold this device's id (a plugin's group,
    a watchdog, a virtual device pointing at it)
  - plugin settings files (Preferences/Plugins/*.indiPref) that hold the id

explain_device_changes reads the event log the other way round: every line
where the device changed in a window, each with its most likely cause, and a
summary by cause. "It comes on at 8pm when I am away" shows up as one cause
with a column of 8pm times on the days it happened.

Both are reads. Every text match is labelled heuristic; decoded structure is
exact. What neither can see — a plugin's own source code, HomeKit, Alexa, an
app, the wall switch — is said in the reply's notes, not left to be assumed.
"""

import bisect
import datetime
import logging
import os
import re
import xml.etree.ElementTree as ET
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

try:
    import indigo
except ImportError:
    indigo = None

from ..base_handler import BaseToolHandler
from ...adapters.indidb import schema
from ...common import plugin_prefs
from ...common.id_text import holds_id, ids_in
from ...common.script_refs import find_script_references, scripts_dirs
from . import detail_renderer
from .automation_detail_handler import (AUTOMATION_LOG_SOURCES, live_variables,
                                        variables_holding)

# Roles that mean "this can change the device", against roles that only read it.
CONTROL_ROLES = ("acts_on", "script_reference", "plugin_config_reference")

_HOW = {
    "acts_on":                 "action step",
    "script_reference":        "embedded script",
    "plugin_config_reference": "plugin action setting",
}

# Event-log lines that name the device without changing it.
_NOT_A_CHANGE = re.compile(r"\brequest\b|\brequested\b", re.IGNORECASE)

# Two lines for one change ("sent ... on", then "received ... is on") are
# counted once when they fall this close together.
SAME_CHANGE_SECONDS = 3.0

EXPLAIN_DEFAULT_DAYS = 7
EXPLAIN_MAX_DAYS = 14
EXPLAIN_DEFAULT_LIMIT = 50
EXPLAIN_MAX_LIMIT = 200
EXPLAIN_MAX_ENTRIES = 50000

_BETWEEN_RE = re.compile(r"^\s*(\d{1,2}):(\d{2})\s*-\s*(\d{1,2}):(\d{2})\s*$")

_WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday",
             "Saturday", "Sunday")


# ── Small pure helpers (tested directly) ─────────────────────────────────────

def parse_between(text: Optional[str]) -> Tuple[Optional[Tuple[int, int]], Optional[str]]:
    """'19:30-20:30' -> ((1170, 1230), None) in minutes since midnight.

    A window may cross midnight ('23:00-01:00'). Returns (None, None) for no
    window and (None, message) for one that cannot be read.
    """
    if text is None or str(text).strip() == "":
        return None, None
    m = _BETWEEN_RE.match(str(text))
    if not m:
        return None, f"between must look like 19:30-20:30, got {text!r}"
    h1, m1, h2, m2 = (int(g) for g in m.groups())
    if h1 > 23 or h2 > 23 or m1 > 59 or m2 > 59:
        return None, f"between has an impossible time: {text!r}"
    return (h1 * 60 + m1, h2 * 60 + m2), None


def in_window(ts: datetime.datetime, window: Optional[Tuple[int, int]]) -> bool:
    if window is None:
        return True
    start, end = window
    minute = ts.hour * 60 + ts.minute
    if start <= end:
        return start <= minute <= end
    return minute >= start or minute <= end          # crosses midnight


def change_text(message: str, needle: str) -> str:
    """What the line says happened, with the source's own words: the text
    either side of the quoted device name, trimmed."""
    lower = message.lower()
    at = lower.find(needle.lower())
    if at < 0:
        return message.strip()
    before = message[:at].strip()
    after = message[at + len(needle):].strip()
    return " ".join(part for part in (before, after) if part) or message.strip()


def schedule_when(timing: Dict[str, Any]) -> str:
    """A schedule's rendered timing as a phrase a person would say."""
    time_type = str(timing.get("time_type", ""))
    if "absolute" in time_type and timing.get("at"):
        when = f"at {timing['at']}"
    elif "sun" in time_type:
        offset = timing.get("sun_offset")
        base = "sunrise" if "sunrise" in time_type else "sunset"
        when = f"at {base}" + (f" {offset}" if offset and offset not in ("+0m", "-0m") else "")
    elif "interval" in time_type and timing.get("every_seconds"):
        when = f"every {timing['every_seconds']} seconds"
    else:
        when = f"timing {time_type or 'unknown'}"
    repeat = timing.get("repeat_every_days")
    if repeat == 1:
        when += ", every day"
    elif isinstance(repeat, int) and repeat > 1:
        when += f", every {repeat} days"
    elif repeat == 0:
        when += ", once only"
    if timing.get("randomize_window"):
        when += f", randomised by up to {timing['randomize_window']}"
    return when


def trigger_when(event: Dict[str, Any]) -> str:
    """A trigger's rendered event as a phrase."""
    if "device" in event:
        dev = event["device"].get("name") or event["device"].get("id")
        state = event.get("state")
        change = str(event.get("change", "changes")).split(" (")[0]
        value = event.get("value")
        text = f"when {dev}" + (f" {state}" if state else "") + f" {change}"
        return text + (f" {value}" if value else "")
    if "variable" in event:
        var = event["variable"].get("name") or event["variable"].get("id")
        change = str(event.get("change", "changes")).split(" (")[0]
        value = event.get("value")
        return f"when variable {var} {change}" + (f" {value}" if value else "")
    if event.get("event_label") or event.get("plugin_id"):
        return f"on plugin event {event.get('event_label') or event.get('plugin_event_id')}" \
               f" ({event.get('plugin_id')})"
    return f"on {str(event.get('type', 'an event')).split(' (')[0]}"


def condition_is_always(rendered: Dict[str, Any]) -> bool:
    return not rendered or rendered.get("type") == "always" \
        or str(rendered.get("type", "")).startswith("always")


def _steps_of(record: Dict[str, Any]) -> List[Any]:
    """The action steps a trigger, schedule or action group record holds."""
    if not isinstance(record, dict):
        return []
    if isinstance(record.get("ActionSteps"), list):
        return record["ActionSteps"]
    inline = record.get("ActionGroup")
    if isinstance(inline, dict) and isinstance(inline.get("ActionSteps"), list):
        return inline["ActionSteps"]
    return []


def _plain_dict(value: Any) -> Optional[Dict[str, Any]]:
    """An indigo.Dict (not a dict subclass) or dict as a plain dict, else None."""
    if isinstance(value, dict):
        return value
    try:
        return {k: value[k] for k in value.keys()}
    except Exception:
        return None


def _plain_value(value: Any) -> Any:
    d = _plain_dict(value) if not isinstance(value, (str, bytes, int, float, bool)) else None
    if d is not None:
        return {k: _plain_value(v) for k, v in d.items()}
    if not isinstance(value, (str, bytes)) and hasattr(value, "__iter__"):
        try:
            return [_plain_value(v) for v in value]
        except Exception:
            return value
    return value


def _matching_keys(props: Any, entity_id: int, prefix: str = "") -> List[str]:
    """Every key path in a nested settings dict whose value holds the id, or
    whose key is the id (a plugin's settings for each of its devices)."""
    found: List[str] = []
    props = _plain_value(props)
    if isinstance(props, dict):
        for key, value in props.items():
            path = f"{prefix}{key}"
            if holds_id(key, entity_id):
                found.append(path)
            elif isinstance(value, (dict, list)):
                found.extend(_matching_keys(value, entity_id, path + "."))
            elif holds_id(value, entity_id):
                found.append(path)
    elif isinstance(props, list):
        if holds_id(props, entity_id):
            found.append(prefix.rstrip(".") or "(list)")
    return found


def prefs_file_keys(path: str, entity_id: int) -> List[str]:
    """Setting names in one .indiPref file whose value holds the id."""
    try:
        root = ET.parse(path).getroot()
    except (ET.ParseError, OSError):
        return []
    keys: List[str] = []
    for element in root.iter():
        if element is root:
            continue
        if holds_id(element.tag, entity_id) or holds_id(element.text or "", entity_id):
            keys.append(element.tag)
    seen = set()
    return [k for k in keys if not (k in seen or seen.add(k))]


def _as_on(value: Any) -> Optional[bool]:
    """An on/off value from SQL Logger history, which may be a bool, 0/1 or text."""
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    text = str(value).strip().lower()
    if text in ("1", "true", "on", "yes", "t"):
        return True
    if text in ("0", "false", "off", "no", "f"):
        return False
    return None


def history_changes(rows: Iterable[Dict[str, Any]]) -> List[Tuple[datetime.datetime, str]]:
    """Turn sparse SQL Logger rows (a value only where it changed, else null)
    into (time, what) changes. The first value of each column is the starting
    point, not a change. A brightness move in the same row as an on/off change
    is folded into it."""
    parsed = []
    for row in rows or []:
        try:
            ts = datetime.datetime.strptime(str(row.get("ts"))[:19], "%Y-%m-%d %H:%M:%S")
        except (TypeError, ValueError):
            continue
        parsed.append((ts, row))
    parsed.sort(key=lambda p: p[0])
    changes: List[Tuple[datetime.datetime, str]] = []
    last_on: Optional[bool] = None
    last_bri: Any = None
    for ts, row in parsed:
        on = _as_on(row.get("onoffstate"))
        bri = row.get("brightnesslevel")
        what = None
        if on is not None:
            if last_on is not None and on != last_on:
                what = "turned on" if on else "turned off"
            last_on = on
        if bri not in (None, ""):
            if last_bri is not None and str(bri) != str(last_bri) and what is None:
                what = f"brightness {bri}%"
            elif what == "turned on" and str(bri) not in ("", "0"):
                what = f"turned on at {bri}%"
            last_bri = bri
        if what:
            changes.append((ts, what))
    return changes


MAX_WATCHED_SOURCES = 12


def change_direction(what: str) -> Optional[str]:
    """'on' or 'off' for a change's own words, or None when it says neither."""
    text = (what or "").lower()
    if re.search(r"\boff\b", text):
        return "off"
    if re.search(r"\bon\b|brightness|\bopen", text):
        return "on"
    return None


def word_direction(text: str) -> Optional[str]:
    """'on' or 'off' from the words of a trigger's name, action and script,
    or None when they say both equally or neither."""
    lower = (text or "").lower().replace("_", " ")     # Kitchen_Lights_On.py
    on = len(re.findall(r"\bon\b", lower))
    off = len(re.findall(r"\boff\b", lower))
    if on > off:
        return "on"
    if off > on:
        return "off"
    return None


# Event-log text of a send that failed, which names the device without changing it.
_FAILED = re.compile(r"\bno ack\b|\bfailed\b|\btime[d ]?out\b|\btimeout\b",
                     re.IGNORECASE)

_TRUE_WORDS = {"1", "true", "on", "yes"}
_FALSE_WORDS = {"0", "false", "off", "no"}


def _any_value(value: Any) -> bool:
    return True


def state_event_matcher(code: Any, wanted: Any) -> Callable[[Any], bool]:
    """Which logged values of the watched state a device-state trigger fires
    on: on/true, off/false, equal to its value, and so on (Indigo's
    DeviceStateChange codes). An unrecognised code accepts any value."""
    text = lambda v: str(v).strip().lower()          # noqa: E731

    def number(v):
        try:
            return float(str(v).strip())
        except (TypeError, ValueError):
            return None

    if code == 110:
        return lambda v: text(v) in _TRUE_WORDS or (number(v) or 0) != 0
    if code == 111:
        return lambda v: text(v) in _FALSE_WORDS or number(v) == 0
    if code == 112:
        return lambda v: text(v) == text(wanted)
    if code == 113:
        return lambda v: text(v) != text(wanted)
    if code in (114, 115):
        limit = number(wanted)
        if limit is None:
            return _any_value
        if code == 114:
            return lambda v: number(v) is not None and number(v) > limit
        return lambda v: number(v) is not None and number(v) < limit
    return _any_value


def _join(items: List[str]) -> str:
    if not items:
        return ""
    if len(items) == 1:
        return items[0]
    return ", ".join(items[:-1]) + " and " + items[-1]


def _count(n: int, one: str, many: str) -> str:
    return f"{n} {one if n == 1 else many}"


# ── The handler ──────────────────────────────────────────────────────────────

class DeviceControlMap(BaseToolHandler):
    """who_controls and explain_device_changes."""

    def __init__(
        self,
        detail_handler,
        structure_store,
        page_reader: Optional[Callable[[int], Tuple[Optional[list], Optional[str]]]] = None,
        control_pages_provider: Optional[Callable[[], Iterable[Tuple[int, str]]]] = None,
        devices_provider: Optional[Callable[[], Iterable[Any]]] = None,
        prefs_dir_provider: Optional[Callable[[], Optional[str]]] = None,
        script_dirs_provider: Optional[Callable[[], List[str]]] = None,
        history_reader: Optional[Callable[[int, int], Dict[str, Any]]] = None,
        logger: Optional[logging.Logger] = None,
        variables_provider: Optional[Callable[[], Iterable[Any]]] = None,
    ):
        super().__init__(tool_name="device_control_map", logger=logger)
        self.detail = detail_handler
        self.store = structure_store
        self.page_reader = page_reader
        self.control_pages_provider = control_pages_provider or _live_control_pages
        self.devices_provider = devices_provider or _live_devices
        self.variables_provider = variables_provider or live_variables
        self.prefs_dir_provider = prefs_dir_provider or plugin_prefs.prefs_dir
        self.script_dirs_provider = script_dirs_provider or scripts_dirs
        # (device_id, hours) -> a device_history reply. Used when a device's
        # plugin never logs it by name (measured: a Zigbee lamp here whose
        # only log lines are a script's own), so the log has no change lines.
        self.history_reader = history_reader

    # ── who_controls ─────────────────────────────────────────────────────────

    def who_controls(
        self,
        device_id: int,
        include_scripts: bool = True,
        include_plugins: bool = True,
        include_control_pages: bool = True,
    ) -> Dict[str, Any]:
        self.log_incoming_request("who_controls", {"device_id": device_id})
        try:
            name = self.detail._lookup_name("device", device_id)
            if name is None:
                return {"success": False, "error": f"Device {device_id} not found"}

            refs = self.store.find_references("device", device_id)
            controls: List[Dict[str, Any]] = []
            seen = set()
            for ref in refs:
                if ref.get("role") not in CONTROL_ROLES:
                    continue
                entry = self._describe_route(ref, device_id)
                key = (entry["entity_type"], entry["id"], tuple(
                    a["id"] for a in entry.get("via_action_groups", [])), entry["how"])
                if key in seen:
                    continue
                seen.add(key)
                controls.append(entry)

            notes: List[str] = []
            scripts: List[Dict[str, Any]] = []
            if include_scripts:
                scripts = self._script_routes(device_id, name, controls, seen, notes)

            pages: List[Dict[str, Any]] = []
            if include_control_pages:
                pages = self._control_page_buttons(device_id, notes)

            plugin_held: List[Dict[str, Any]] = []
            plugin_prefs_hits: List[Dict[str, Any]] = []
            if include_plugins:
                plugin_held = self._devices_holding_id(device_id, notes)
                plugin_prefs_hits = self._prefs_holding_id(device_id, notes)

            reacts = [self._reader_entry(r) for r in refs if r.get("role") == "watches"]
            checks = [self._reader_entry(r) for r in refs
                      if r.get("role") == "condition_reads"]
            quotes = [self._reader_entry(r) for r in refs
                      if r.get("role") == "text_reference"]
            quotes.extend(self._variables_holding_id(device_id, notes))

            controls.sort(key=lambda c: (not c.get("enabled", True),
                                         c["entity_type"], str(c.get("name", "")).lower()))
            upcoming = sorted(
                ({"name": c["name"], "id": c["id"], "next_run": c["next_run"],
                  "action": c.get("action")}
                 for c in controls
                 if c["entity_type"] == "schedule" and c.get("next_run")
                 and c.get("enabled", True)),
                key=lambda u: u["next_run"])

            notes.append(
                "Not covered by any of these sources: a plugin that keeps the id in its own "
                "code, HomeKit, Alexa, Apple Shortcuts, phone apps, the device's own "
                "built-in schedule and the switch on the wall. explain_device_changes shows "
                "what actually changed the device, including changes with no automation "
                "behind them.")
            if any(c.get("confidence") == "heuristic" for c in controls) \
                    or scripts or plugin_held or plugin_prefs_hits or quotes:
                notes.append(
                    "Entries marked heuristic were found by matching the device's id or "
                    "quoted name as text. A match means the id is there, not that the code "
                    "necessarily switches the device: read it before relying on it.")

            structure = self.store.freshness()
            checked = bool(structure.get("available"))
            summary = self._summary(name, controls, scripts, pages,
                                    plugin_held, plugin_prefs_hits, checked,
                                    readers=len({(r["entity_type"], r["id"])
                                                 for r in reacts + checks + quotes}))
            if not checked:
                notes.insert(0, "Indigo's database file could not be read, so no trigger, "
                                "schedule or action group was checked. An empty list of "
                                "controls here does not mean nothing controls the device.")
            result = {
                "success": True,
                "device": {"id": device_id, "name": name},
                "summary": summary,
                "automations_checked": checked,
                "controls": controls,
                "upcoming": upcoming,
                "control_pages": pages,
                "scripts": scripts,
                "plugin_devices": plugin_held,
                "plugin_settings": plugin_prefs_hits,
                "reacts_to_it": reacts,
                "checks_it": checks,
                "quotes_it": quotes,
                "notes": notes,
                "structure_source": structure,
            }
            self.log_tool_outcome("who_controls", True,
                                  f"'{name}': {len(controls)} automations")
            return result
        except Exception as exc:
            return self.handle_exception(exc, "who_controls")

    # Route description ------------------------------------------------------

    def _record(self, kind: str, entity_id: int) -> Optional[Dict[str, Any]]:
        try:
            return self.store.get_structure(kind, entity_id)
        except Exception:
            return None

    def _describe_route(self, ref: Dict[str, Any], device_id: int) -> Dict[str, Any]:
        kind, cid = ref["entity_type"], ref["id"]
        chain = list(ref.get("via_action_groups") or [])
        chain_ids = [c["id"] if isinstance(c, dict) else c for c in chain]
        entry: Dict[str, Any] = {
            "entity_type": kind,
            "id": cid,
            "name": self.detail._display_name(kind, cid),
            "how": _HOW.get(ref.get("role"), ref.get("role")),
        }
        if ref.get("confidence") == "heuristic":
            entry["confidence"] = "heuristic"
            if ref.get("detail"):
                entry["matched"] = ref["detail"]
        if chain_ids:
            entry["via_action_groups"] = [
                {"id": ag, "name": self.detail._display_name("action_group", ag)}
                for ag in chain_ids]
        self._add_timing(entry, kind, cid)

        # What it does to the device: the steps in the container that holds
        # them (the innermost action group of a chain, else the automation).
        if ref.get("role") == "acts_on":
            holder_kind, holder_id = (("action_group", chain_ids[-1]) if chain_ids
                                      else (kind, cid))
            actions = self._actions_on(holder_kind, holder_id, device_id)
            if actions:
                entry["action"] = _join([a["text"] for a in actions])
                entry["steps"] = actions
            elif ref.get("detail"):
                entry["action"] = str(ref["detail"]).split(" (")[0]

        entry["conditions"] = self._route_conditions(kind, cid, chain_ids)
        return entry

    def _route_conditions(self, kind: str, cid: int, chain_ids: List[int]):
        """Conditions along a route: the automation's own, then each action
        group's on the way, only those that are not "always"."""
        conds = []
        for c_kind, c_id in [(kind, cid)] + [("action_group", ag) for ag in chain_ids]:
            record = self._record(c_kind, c_id)
            if record is None:
                continue
            rendered = detail_renderer.render_condition(
                record.get("Condition"), self.detail._lookup_name, include_scripts=False)
            if not condition_is_always(rendered):
                conds.append({"on": self.detail._display_name(c_kind, c_id),
                              "condition": rendered})
        return conds or "none"

    def _add_timing(self, entry: Dict[str, Any], kind: str, cid: int) -> None:
        record = self._record(kind, cid)
        live = self.detail._live_enrichment(kind, cid)
        if "enabled" in live:
            entry["enabled"] = live["enabled"]
        elif record is not None and "Enabled" in record:
            entry["enabled"] = record.get("Enabled")
        if record is None:
            entry["when"] = "not in the database file yet"
            return
        if kind == "schedule":
            timing = detail_renderer.render_schedule_details(
                record, self.detail._lookup_name, include_scripts=False)["timing"]
            entry["when"] = schedule_when(timing)
            entry["timing"] = timing
            if live.get("next_execution"):
                entry["next_run"] = live["next_execution"]
        elif kind == "trigger":
            event = detail_renderer.render_trigger_details(
                record, self.detail._lookup_name, include_scripts=False)["event"]
            entry["when"] = trigger_when(event)
            entry["event"] = event
        else:
            runners = [r for r in self.store.find_references("action_group", cid)
                       if r.get("role") == "executes"]
            if runners:
                names = [self.detail._display_name(r["entity_type"], r["id"])
                         for r in runners]
                entry["when"] = "when run by " + _join(sorted(set(names)))
            else:
                entry["when"] = ("only when run by hand, a control page, a script or "
                                 "a plugin - no trigger or schedule runs it")

    def _actions_on(self, kind: str, cid: int, device_id: int) -> List[Dict[str, Any]]:
        record = self._record(kind, cid)
        if record is None:
            return []
        rendered = detail_renderer.render_action_steps(
            _steps_of(record), self.detail._lookup_name, include_scripts=False)
        out = []
        for step in rendered:
            dev = step.get("device")
            if not (isinstance(dev, dict) and dev.get("id") == device_id):
                continue
            text = str(step.get("action", step.get("type", "action"))).split(" (")[0]
            if step.get("brightness_percent") is not None:
                text += f" to {step['brightness_percent']:g}%"
            elif step.get("value") not in (None, ""):
                text += f" {step['value']}"
            item = {"step": step.get("step"), "text": text}
            if step.get("delay_seconds"):
                item["delay_seconds"] = step["delay_seconds"]
                item["text"] = f"{text} after {step['delay_seconds']} seconds"
            if step.get("auto_complement_seconds"):
                item["reverts_after_seconds"] = step["auto_complement_seconds"]
            out.append(item)
        return out

    def _reader_entry(self, ref: Dict[str, Any]) -> Dict[str, Any]:
        kind, cid = ref["entity_type"], ref["id"]
        entry = {"entity_type": kind, "id": cid,
                 "name": self.detail._display_name(kind, cid)}
        if ref.get("detail"):
            entry["detail"] = ref["detail"]
        if ref.get("confidence") == "heuristic":
            entry["confidence"] = "heuristic"
        if ref.get("via_action_groups"):
            entry["via_action_groups"] = [
                c.get("name", c.get("id")) if isinstance(c, dict) else c
                for c in ref["via_action_groups"]]
        return entry

    # Scripts on disk, and the automations that run them --------------------

    def _linked_script_runners(self) -> Dict[str, List[Tuple[str, int, str]]]:
        """Script file name -> (kind, id, linked path in lower case) of each
        automation whose step runs a linked file of that name."""
        runners: Dict[str, List[Tuple[str, int, str]]] = {}
        for kind in ("trigger", "schedule", "action_group"):
            for cid, record in (self.store.get_all_structures(kind) or {}).items():
                for step in _steps_of(record):
                    if not (isinstance(step, dict)
                            and step.get("Class") == schema.ACTION_CLASS_SCRIPT
                            and step.get("ScriptUseLink")):
                        continue
                    path = detail_renderer.decode_script_link(step.get("ScriptLink2"))
                    if not path:
                        continue
                    # Indigo's bookmark can hold the path in lower case
                    # (measured: ".../python scripts/kitchen_lights_on.py"
                    # for Kitchen_Lights_On.py), so file names compare
                    # without regard to case.
                    norm = os.path.normpath(path).lower()
                    base = os.path.basename(norm)
                    if (kind, cid, norm) not in runners.setdefault(base, []):
                        runners[base].append((kind, cid, norm))
        return runners

    def _script_routes(self, device_id: int, name: str,
                       controls: List[Dict[str, Any]], seen: set,
                       notes: List[str]) -> List[Dict[str, Any]]:
        try:
            dirs = list(self.script_dirs_provider() or [])
        except Exception as exc:
            notes.append(f"Script folders could not be listed: {exc}")
            return []
        if not dirs:
            notes.append("No Indigo script folder found, so no script files were searched.")
            return []
        try:
            hits = find_script_references(device_id, name, dirs)
        except Exception as exc:
            notes.append(f"Script folder search failed: {exc}")
            return []

        runners = self._linked_script_runners() if hits else {}
        scanned = {os.path.basename(os.path.normpath(d)).lower(): d for d in dirs}
        scripts: List[Dict[str, Any]] = []
        for hit in hits:
            base = hit["script"].split("/")[-1].lower()
            hit_tail = hit["script"].lower()
            run_by = []
            for kind, cid, linked in runners.get(base, []):
                # The linked file's own folder settles which file it runs: a
                # runner of Scripts/X.py is not a runner of Python Scripts/X.py.
                linked_tail = "/".join(linked.split(os.sep)[-2:])
                by_name_only = False
                if linked_tail != hit_tail:
                    if linked.split(os.sep)[-2:-1] and linked.split(os.sep)[-2] in scanned:
                        continue          # the same name in another searched folder
                    by_name_only = True   # a file outside the folders searched
                starts = [(kind, cid, [])]
                if kind == "action_group":
                    for parent in self.store.find_references("action_group", cid):
                        if parent.get("role") == "executes":
                            chain = [c["id"] if isinstance(c, dict) else c
                                     for c in (parent.get("via_action_groups") or [])]
                            starts.append((parent["entity_type"], parent["id"], chain))
                for s_kind, s_id, chain in starts:
                    entry: Dict[str, Any] = {
                        "entity_type": s_kind, "id": s_id,
                        "name": self.detail._display_name(s_kind, s_id),
                        "how": "linked script",
                        "action": f"runs {hit['script'].split('/')[-1]}, "
                                  f"which mentions the device",
                        "script": hit["script"],
                        "confidence": "heuristic",
                        "matched": f"lines {hit['lines'][:5]} of {hit['script']} "
                                   f"(by {' and '.join(hit['matched_by'])})",
                    }
                    if by_name_only:
                        entry["matched"] += (f"; the automation runs {linked}, outside the "
                                             f"folders searched, so it is matched by file "
                                             f"name only")
                    if (s_kind, s_id) != (kind, cid):
                        # The whole route, ending at the group that runs the file.
                        route = chain + ([cid] if not chain or chain[-1] != cid else [])
                        entry["via_action_groups"] = [
                            {"id": ag, "name": self.detail._display_name("action_group", ag)}
                            for ag in route]
                    self._add_timing(entry, s_kind, s_id)
                    entry["conditions"] = self._route_conditions(
                        s_kind, s_id, [a["id"] for a in entry.get("via_action_groups", [])])
                    key =(s_kind, s_id, tuple(a["id"] for a in
                                               entry.get("via_action_groups", [])),
                           "linked script")
                    if key not in seen:
                        seen.add(key)
                        controls.append(entry)
                    run_by.append(entry["name"])
            scripts.append({
                "script": hit["script"],
                "lines": hit["lines"],
                "matched_by": hit["matched_by"],
                "run_by": sorted(set(run_by)) or (
                    "no trigger, schedule or action group runs this file as a linked "
                    "script; a plugin (such as a script runner) or another script may"),
                "confidence": "heuristic",
            })
        return scripts

    # Control pages ----------------------------------------------------------

    def _control_page_buttons(self, device_id: int,
                              notes: List[str]) -> List[Dict[str, Any]]:
        if self.page_reader is None:
            notes.append("Control pages were not searched: no page reader available.")
            return []
        try:
            pages = list(self.control_pages_provider() or [])
        except Exception as exc:
            notes.append(f"Control pages could not be listed: {exc}")
            return []
        found: List[Dict[str, Any]] = []
        unread = 0
        groups = self._groups_acting_on(device_id)
        for page_id, page_name in pages:
            try:
                elements, _note = self.page_reader(page_id)
            except Exception:
                elements = None
            if elements is None:
                unread += 1
                continue
            for element in elements:
                hit = self._element_acts_on(element, device_id, groups)
                if hit is None:
                    continue
                found.append({"page_id": page_id, "page": page_name,
                              "element": element.get("caption")
                              or element.get("type") or "element",
                              "index": element.get("index"),
                              "does": hit})
        if unread:
            notes.append(f"{_count(unread, 'control page', 'control pages')} could not be "
                         f"read, so a button on it would be missed.")
        return found

    def _groups_acting_on(self, device_id: int) -> Dict[int, str]:
        """Action groups whose steps act on the device, directly or through
        groups they run: id -> name."""
        groups: Dict[int, str] = {}
        try:
            refs = self.store.find_references("device", device_id)
        except Exception:
            return groups
        for ref in refs:
            if ref.get("role") != "acts_on":
                continue
            ids = [c["id"] if isinstance(c, dict) else c
                   for c in (ref.get("via_action_groups") or [])]
            if ref.get("entity_type") == "action_group":
                ids.append(ref["id"])
            for ag in ids:
                if isinstance(ag, int) and ag not in groups:
                    groups[ag] = self.detail._display_name("action_group", ag)
        return groups

    @staticmethod
    def _element_acts_on(element: Dict[str, Any], device_id: int,
                         groups: Optional[Dict[int, str]] = None) -> Optional[str]:
        groups = groups or {}
        actions = []
        for step in element.get("on_tap") or []:
            if step.get("device_id") == device_id:
                actions.append(str(step.get("action") or step.get("action_class")
                                   or "acts on it").split(" (")[0])
            elif step.get("action_group_id") in groups:
                actions.append(f"run action group {groups[step['action_group_id']]}, "
                               f"which acts on it")
        if actions:
            return "tapping it will " + _join(actions)
        target = element.get("target") or {}
        if target.get("id") == device_id and element.get("type") == "device" \
                and str(element.get("action_class", "")).startswith("control"):
            return "tapping it controls the device directly"
        if element.get("type") == "action_group" and target.get("id") in groups \
                and str(element.get("action_class", "")) == "execute_group":
            return (f"tapping it runs action group {groups[target['id']]}, "
                    f"which acts on the device")
        return None

    # Variables and plugins that hold the id --------------------------------

    def _variables_holding_id(self, device_id: int,
                              notes: List[str]) -> List[Dict[str, Any]]:
        try:
            return variables_holding(self.variables_provider(), "device", device_id)
        except Exception as exc:
            notes.append(f"Variables' values could not be read: {exc}")
            return []

    def _devices_holding_id(self, device_id: int,
                            notes: List[str]) -> List[Dict[str, Any]]:
        found: List[Dict[str, Any]] = []
        try:
            devices = list(self.devices_provider() or [])
        except Exception as exc:
            notes.append(f"Other devices' settings could not be read: {exc}")
            return found
        for dev in devices:
            try:
                if dev.id == device_id:
                    continue
                global_props = _plain_dict(getattr(dev, "globalProps", None)) or {}
            except Exception:
                continue
            for namespace, props in global_props.items():
                keys = _matching_keys(props, device_id)
                if keys:
                    found.append({"device_id": dev.id, "device": dev.name,
                                  "plugin": namespace, "settings": keys,
                                  "confidence": "heuristic"})
        return found

    def _prefs_holding_id(self, device_id: int,
                          notes: List[str]) -> List[Dict[str, Any]]:
        try:
            folder = self.prefs_dir_provider()
        except Exception:
            folder = None
        if not folder or not os.path.isdir(folder):
            notes.append("Plugin settings files were not searched: folder not found.")
            return []
        found: List[Dict[str, Any]] = []
        for entry in sorted(os.scandir(folder), key=lambda e: e.name.lower()):
            if not entry.name.endswith(".indiPref") or not entry.is_file():
                continue
            keys = prefs_file_keys(entry.path, device_id)
            if keys:
                found.append({"plugin": entry.name[:-len(".indiPref")],
                              "settings": keys, "confidence": "heuristic"})
        return found

    # Summary ----------------------------------------------------------------

    @staticmethod
    def _summary(name, controls, scripts, pages, plugin_held, prefs,
                 automations_checked: bool = True, readers: int = 0) -> str:
        kinds = {"schedule": 0, "trigger": 0, "action_group": 0}
        for c in controls:
            kinds[c["entity_type"]] = kinds.get(c["entity_type"], 0) + 1
        parts = []
        if kinds["schedule"]:
            parts.append(_count(kinds["schedule"], "schedule", "schedules"))
        if kinds["trigger"]:
            parts.append(_count(kinds["trigger"], "trigger", "triggers"))
        if kinds["action_group"]:
            parts.append(_count(kinds["action_group"], "action group", "action groups"))
        if pages:
            parts.append(_count(len(pages), "control page button", "control page buttons"))
        if scripts:
            parts.append(_count(len(scripts), "script file", "script files"))
        if plugin_held:
            parts.append(_count(len(plugin_held), "other device's settings",
                                "other devices' settings"))
        if prefs:
            parts.append(_count(len(prefs), "plugin's settings", "plugins' settings"))
        unchecked = ("" if automations_checked else
                     " Indigo's automations were not checked: the database file could not "
                     "be read.")
        # What only watches, checks or quotes the device does not control it,
        # but it is a use of it, and it breaks if the device is deleted.
        read_by = (f" {_count(readers, 'automation or variable watches', 'automations or variables watch')}, "
                   f"{'checks' if readers == 1 else 'check'} or "
                   f"{'quotes' if readers == 1 else 'quote'} it." if readers else "")
        if not parts:
            searched = ("the control page buttons, scripts or plugin settings"
                        if not automations_checked else
                        "Indigo's automations, control page buttons, scripts or plugin settings")
            verb = "controls" if readers else "refers to"
            return f"Nothing in {searched} {verb} {name}.{read_by}{unchecked}"
        disabled = sum(1 for c in controls if c.get("enabled") is False)
        text = f"{name} is referred to by {_join(parts)}.{unchecked}"
        if disabled:
            text += f" {_count(disabled, 'of the automations is', 'of the automations are')} disabled."
        return text + read_by

    def _changes_from_history(self, device_id, days, window, wanted):
        """Changes from SQL Logger history when the log has none. Returns
        (changes, note) where a note says why history could not be used."""
        reply = None
        for columns in (["onoffstate", "brightnesslevel"], ["onoffstate"],
                        ["brightnesslevel"]):
            try:
                reply = self.history_reader(device_id, days * 24, columns)
            except Exception as exc:
                return [], f"SQL Logger history could not be read: {exc}"
            if isinstance(reply, dict) and reply.get("success"):
                break
        if not (isinstance(reply, dict) and reply.get("success")):
            error = reply.get("error") if isinstance(reply, dict) else None
            return [], ("SQL Logger history had nothing to use"
                        + (f": {error}" if error else "") + ".")
        changes = []
        for ts, what in history_changes(reply.get("rows") or []):
            if not in_window(ts, window) or (wanted and wanted not in what.lower()):
                continue
            stamp = ts.strftime("%Y-%m-%d %H:%M:%S")
            changes.append((ts, {"entry": {"TimeStamp": stamp,
                                           "TypeStr": "SQL Logger history"},
                                 "what": what}))
        note = None
        if reply.get("truncated"):
            note = (f"The SQL Logger history held more rows than one read takes, so only "
                    f"changes from {reply.get('ts_oldest')} on were found.")
        return changes, note

    def _controllers(self, device_id: int) -> List[Dict[str, Any]]:
        """who_controls' automation list (linked scripts included), or []."""
        try:
            mapped = self.who_controls(device_id, include_scripts=True,
                                       include_plugins=False, include_control_pages=False)
        except Exception:
            return []
        return mapped.get("controls", []) if isinstance(mapped, dict) else []

    def _watched_sources(self, controls: List[Dict[str, Any]],
                         device_id: int,
                         notes: Optional[List[str]] = None) -> List[Dict[str, Any]]:
        """For each trigger that can change the device, the devices it fires
        on: a device-state trigger's device, or the devices named in a plugin
        event's settings (a Device Activity Monitor group, for example). A
        device whose state the settings only quote is not watched, so ids_in
        leaves it out. A note says so when there are more than the limit."""
        out, seen = [], set()
        for c in controls:
            if c["entity_type"] != "trigger":
                continue
            record = self._record("trigger", c["id"])
            if not isinstance(record, dict):
                continue
            ids: List[int] = []
            # Which state the trigger fires on, and on what value. A plugin
            # event does not say, so the watched devices' on/off state stands
            # in for it (a group of motion sensors, typically).
            column, accept = "onoffstate", _any_value
            if record.get("Class") == 501 and isinstance(record.get("DeviceID"), int):
                ids.append(record["DeviceID"])
                column = str(record.get("DeviceStateSelector") or "onOffState").lower()
                accept = state_event_matcher(record.get("DeviceStateChange"),
                                             record.get("DeviceStateValue"))
            elif record.get("Class") == 598:
                ids.extend(i for i in ids_in(record.get("MetaProps"))
                           if self.detail._lookup_name("device", i) is not None)
            for wid in ids:
                if wid == device_id or (c["id"], wid) in seen:
                    continue
                if len(out) >= MAX_WATCHED_SOURCES:
                    if notes is not None:
                        notes.append(
                            f"The triggers that can change it watch more than "
                            f"{MAX_WATCHED_SOURCES} devices. Only the first "
                            f"{MAX_WATCHED_SOURCES} were looked at, so a change one of the "
                            f"others caused may have no cause shown.")
                    return out
                seen.add((c["id"], wid))
                out.append({"trigger_id": c["id"], "trigger": c["name"],
                            "device_id": wid,
                            "device": self.detail._display_name("device", wid),
                            "column": column, "accept": accept,
                            "hidden": bool(record.get("Stealth")),
                            "direction": word_direction(
                                f"{c['name']} {c.get('action', '')} {c.get('script', '')}")})
        return out

    def _watched_times(self, watched_id: int, days: int, cache: Dict[Any, Any],
                       column: str = "onoffstate",
                       accept: Optional[Callable[[Any], bool]] = None
                       ) -> List[datetime.datetime]:
        """When a watched device's state changed the way the trigger fires on,
        from SQL Logger history: only rows where that one state was written
        with a value the trigger's event accepts. A lux or battery report is
        not the trigger's event. Cached per call."""
        accept = accept or _any_value
        key = (watched_id, column, accept)
        if key in cache:
            return cache[key]
        times: List[datetime.datetime] = []
        try:
            reply = self.history_reader(watched_id, days * 24, [column])
        except Exception:
            reply = None
        if isinstance(reply, dict) and reply.get("success"):
            if reply.get("truncated"):
                cache.setdefault("_truncated", set()).add(
                    self.detail._display_name("device", watched_id))
            for row in reply.get("rows") or []:
                value = row.get(column)
                if value in (None, "") or not accept(value):
                    continue
                try:
                    times.append(datetime.datetime.strptime(str(row["ts"])[:19],
                                                            "%Y-%m-%d %H:%M:%S"))
                except (KeyError, TypeError, ValueError):
                    continue
        times.sort()
        cache[key] = times
        return times

    def _watch_match(self, ts, what, watchers, days, lookback_seconds, cache):
        """The trigger(s) whose watched device changed just before (or with)
        this change. Returns None, or a cause dict naming the best match and
        any equally good ones."""
        if not watchers or self.history_reader is None:
            return None
        direction = change_direction(what)
        found = []
        for w in watchers:
            times = self._watched_times(w["device_id"], days, cache,
                                        w.get("column", "onoffstate"), w.get("accept"))
            lo = bisect.bisect_left(times, ts - datetime.timedelta(seconds=lookback_seconds))
            hi = bisect.bisect_right(times, ts + datetime.timedelta(seconds=2))
            if hi <= lo:
                continue
            delta = min(((ts - t).total_seconds() for t in times[lo:hi]), key=abs)
            if direction and w["direction"]:
                fit = 0 if w["direction"] == direction else 2
            else:
                fit = 1
            found.append((fit, abs(delta), delta, w))
        if not found:
            return None
        found.sort(key=lambda f: (f[0], f[1]))
        if found[0][0] == 2 and any(f[0] < 2 for f in found):
            found = [f for f in found if f[0] < 2]
        best_fit, best_abs, delta, w = found[0]
        if best_fit == 2:
            return None          # only triggers for the opposite change fired
        ties = [f[3]["trigger"] for f in found
                if f[0] == best_fit and abs(f[1] - best_abs) < 1 and f[3] is not w]
        evidence = [f"{w['device']} changed {abs(round(delta, 1))} seconds "
                    f"{'before' if delta >= 0 else 'after'} it (SQL Logger history), "
                    f"and this trigger fires on {w['device']}"]
        if w["hidden"]:
            evidence.append("the trigger is set to stay out of the event log, so its run "
                            "left no line of its own")
        if best_fit == 0:
            evidence.append(f"its name or action is for switching {direction}")
        cause = {"entity_type": "trigger", "id": w["trigger_id"], "name": w["trigger"],
                 "seconds_before_event": round(delta, 1), "evidence": evidence,
                 "confidence": "heuristic"}
        if ties:
            cause["or_possibly"] = sorted(set(ties))
        return cause

    def _longer_names(self, name: str) -> List[str]:
        """Other devices' names (lower case) that contain this one, longest first."""
        lower = name.lower()
        try:
            names = {str(getattr(d, "name", "") or "").lower()
                     for d in (self.devices_provider() or [])}
        except Exception:
            return []
        return sorted((n for n in names if lower in n and n != lower), key=len, reverse=True)

    def _hidden_controllers(self, device_id: int,
                            controls: Optional[List[Dict[str, Any]]] = None
                            ) -> List[Dict[str, Any]]:
        """Automations that can change the device and are set to stay out of
        the event log (the record's Stealth flag), so a log reader cannot see
        them run. Linked scripts included; plugins and pages are not needed."""
        if controls is None:
            controls = self._controllers(device_id)
        hidden, seen = [], set()
        for c in controls:
            record = self._record(c["entity_type"], c["id"])
            if not (isinstance(record, dict) and record.get("Stealth")):
                continue
            key = (c["entity_type"], c["id"])
            if key in seen:
                continue
            seen.add(key)
            hidden.append({"entity_type": c["entity_type"], "id": c["id"],
                           "name": c["name"]})
        return hidden

    # ── explain_device_changes ───────────────────────────────────────────────

    def explain_device_changes(
        self,
        device_id: int,
        days: int = EXPLAIN_DEFAULT_DAYS,
        between: Optional[str] = None,
        contains: Optional[str] = None,
        limit: int = EXPLAIN_DEFAULT_LIMIT,
        lookback_seconds: int = 60,
    ) -> Dict[str, Any]:
        self.log_incoming_request("explain_device_changes",
                                  {"device_id": device_id, "days": days,
                                   "between": between, "contains": contains})
        try:
            reader = getattr(self.detail, "log_query_handler", None)
            if reader is None:
                return {"success": False, "error": "Event-log reader unavailable"}
            name = self.detail._lookup_name("device", device_id)
            if name is None:
                return {"success": False, "error": f"Device {device_id} not found"}
            window, problem = parse_between(between)
            if problem:
                return {"success": False, "error": problem}
            days = max(1, min(int(days), EXPLAIN_MAX_DAYS))
            limit = max(1, min(int(limit), EXPLAIN_MAX_LIMIT))
            lookback_seconds = max(1, min(int(lookback_seconds), 3600))
            needle = f'"{name}"'
            needle_lower = needle.lower()
            wanted = (contains or "").strip().lower()

            name_lower = name.lower()
            name_re = re.compile(r"(?<![\w])" + re.escape(name_lower) + r"(?![\w])")
            # Longer device names that contain this one ("Hall Lamp Plug" for
            # "Hall Lamp") are blanked out first, so a line about them is not
            # read as a line about this device.
            longer = self._longer_names(name)

            def _is_script_line(entry):
                source = str(entry.get("TypeStr", ""))
                if not source.startswith("Script") or "error" in source.lower():
                    return False
                text = str(entry.get("Message", "")).lower()
                for other in longer:
                    text = text.replace(other, " ")
                return bool(name_re.search(text))

            def _useful(entry):
                return (entry.get("TypeStr") in AUTOMATION_LOG_SOURCES
                        or needle_lower in str(entry.get("Message", "")).lower()
                        or _is_script_line(entry))

            now = datetime.datetime.now()
            entries, meta = reader._read_log_range(
                now - datetime.timedelta(days=days), None, None,
                limit=EXPLAIN_MAX_ENTRIES, keep=_useful)

            stamped = [(ts, e) for ts, e in self.detail._timestamped(entries)]
            stamped.sort(key=lambda p: p[0])
            automation = [(ts, e) for ts, e in stamped
                          if e.get("TypeStr") in AUTOMATION_LOG_SOURCES]
            auto_times = [ts for ts, _ in automation]
            # A script's own line naming the device ("Kitchen Spot Lights turned
            # OFF") is the evidence left when the automation that ran it is set
            # to stay out of the event log: measured on this house, where most
            # lighting triggers are, so their runs log nothing at all.
            script_lines = [(ts, e) for ts, e in stamped if _is_script_line(e)]
            script_times = [ts for ts, _ in script_lines]
            controls = self._controllers(device_id)
            hidden = self._hidden_controllers(device_id, controls)
            watch_notes: List[str] = []
            watchers = self._watched_sources(controls, device_id, watch_notes)
            watch_cache: Dict[Any, Any] = {}

            changes: List[Tuple[datetime.datetime, Dict[str, Any]]] = []
            last_ts, last_direction = None, None
            for ts, e in stamped:
                message = str(e.get("Message", ""))
                if needle_lower not in message.lower() or _NOT_A_CHANGE.search(message):
                    continue
                if e.get("TypeStr") in AUTOMATION_LOG_SOURCES \
                        or str(e.get("TypeStr", "")).startswith("Script"):
                    continue
                # A failed send or an error line names the device without
                # changing it.
                if "error" in str(e.get("TypeStr", "")).lower() or _FAILED.search(message):
                    continue
                if not in_window(ts, window):
                    continue
                what = change_text(message, needle)
                if wanted and wanted not in what.lower():
                    continue
                direction = change_direction(what)
                # "sent on" then "received ... is on" is one change; on then
                # off inside the same seconds is two.
                if last_ts is not None \
                        and (ts - last_ts).total_seconds() <= SAME_CHANGE_SECONDS \
                        and (direction is None or last_direction is None
                             or direction == last_direction):
                    continue
                last_ts, last_direction = ts, direction
                changes.append((ts, {"entry": e, "what": what}))

            change_source = "event log"
            history_note = None
            if not changes and self.history_reader is not None:
                changes, history_note = self._changes_from_history(
                    device_id, days, window, wanted)
                change_source = "SQL Logger history" if changes else "none found"

            total = len(changes)
            shown = changes[-limit:]
            events: List[Dict[str, Any]] = []
            by_cause: Dict[Tuple[str, Any], Dict[str, Any]] = {}
            for ts, item in reversed(shown):
                lo = bisect.bisect_left(auto_times, ts - datetime.timedelta(seconds=lookback_seconds))
                hi = bisect.bisect_right(auto_times, ts + datetime.timedelta(seconds=5))
                candidates = automation[lo:hi]
                ranked = self.detail._rank_candidates(candidates, ts, device_id,
                                                      lookback_seconds) if candidates else []
                top = ranked[0] if ranked else None
                # Only an automation that is linked to the device is named as
                # the cause. Timing alone blamed a leak-sensor trigger for a
                # kitchen light in the first live run.
                likely = top is not None and top.get("relationship") is not None
                # The nearest script line at or before the change.
                s_lo = bisect.bisect_left(script_times,
                                          ts - datetime.timedelta(seconds=lookback_seconds))
                s_hi = bisect.bisect_right(script_times, ts)
                script_hit = script_lines[s_hi - 1] if s_hi > s_lo else None
                # No logged automation: did something a controlling trigger
                # fires on change at that moment? Measured case: a kitchen
                # light switched on by a hidden trigger whose presence sensors
                # changed in the same second, with no log line at all.
                watch_hit = (None if likely else
                             self._watch_match(ts, item["what"], watchers, days,
                                               lookback_seconds, watch_cache))
                event = {
                    "time": item["entry"].get("TimeStamp"),
                    "day": _WEEKDAYS[ts.weekday()],
                    "source": item["entry"].get("TypeStr"),
                    "what": item["what"],
                }
                if likely:
                    event["likely_cause"] = {k: top[k] for k in
                                             ("entity_type", "id", "name", "score",
                                              "seconds_before_event", "evidence")
                                             if k in top}
                    key = (top["entity_type"], top.get("id", top["name"]))
                    label = f"{top['entity_type'].replace('_', ' ')} {top['name']}"
                elif watch_hit is not None:
                    if script_hit is not None:
                        watch_hit["evidence"].append(
                            "a script logged: " + str(script_hit[1].get("Message", ""))[:200])
                    event["likely_cause"] = watch_hit
                    key = ("trigger", watch_hit["id"])
                    label = f"trigger {watch_hit['name']}"
                elif script_hit is not None and hidden:
                    # Named as the cause only where an automation that can
                    # change the device is hidden from the event log, so its
                    # run left nothing else: a script line alone may only
                    # read the device.
                    s_ts, s_entry = script_hit
                    event["likely_cause"] = {
                        "entity_type": "script",
                        "script_line": str(s_entry.get("Message", ""))[:200],
                        "seconds_before_event": round((ts - s_ts).total_seconds(), 1),
                        "evidence": ["a script logged a line naming the device just "
                                     "before the change, and an automation that can change "
                                     "it is hidden from the event log"],
                        "confidence": "heuristic",
                        "run_by_one_of": [h["name"] for h in hidden],
                    }
                    key = ("script", None)
                    label = ("a script that logs the device by name (run by an automation "
                             "hidden from the event log)")
                else:
                    event["likely_cause"] = None
                    if script_hit is not None:
                        event["nearby_script_line"] = {
                            "script_line": str(script_hit[1].get("Message", ""))[:200],
                            "seconds_before_event": round(
                                (ts - script_hit[0]).total_seconds(), 1),
                            "note": ("a script named the device just before; nothing "
                                     "hidden from the event log links a script to it")}
                    if top is not None:
                        event["nearest_activity"] = {
                            "name": top["name"], "entity_type": top["entity_type"],
                            "seconds_before_event": top.get("seconds_before_event"),
                            "note": "ran nearby but nothing links it to the device"}
                    key = ("none", None)
                    label = ("nothing logged near it links to the device: manual, a plugin, "
                             "an app, HomeKit, the device itself"
                             + (", or an automation hidden from the event log"
                                if hidden else ""))
                events.append(event)
                group = by_cause.setdefault(key, {"cause": label, "count": 0, "times": [],
                                                  "days": []})
                group["count"] += 1
                group["times"].append(ts.strftime("%H:%M"))
                group["days"].append(ts.strftime("%a %d %b"))

            summary = sorted(by_cause.values(), key=lambda g: -g["count"])
            for group in summary:
                times = sorted(group["times"])
                group["earliest"], group["latest"] = times[0], times[-1]
                group["times"] = group["times"][:20]
                group["days"] = group["days"][:20]

            notes: List[str] = []
            if not self.store.freshness().get("available"):
                notes.append("Indigo's database file could not be read, so no automation "
                             "could be linked to a change: a change with no cause named here "
                             "may still have been made by one.")
            notes.extend(watch_notes)
            truncated = sorted(watch_cache.get("_truncated", ()))
            if truncated:
                notes.append(f"The SQL Logger history of {_join(truncated)} held more rows "
                             f"than one read takes, so a trigger watching it can be matched "
                             f"only against its newest rows.")
            if total > len(shown):
                notes.append(f"{total} changes matched; the newest {len(shown)} are shown. "
                             f"Narrow it with between, contains or fewer days.")
            if change_source == "SQL Logger history":
                notes.append(f"{name}'s plugin does not log its changes by name, so the "
                             f"changes come from the SQL Logger's record of its on/off and "
                             f"brightness states, which is written a moment after the change.")
            if history_note:
                notes.append(history_note)
            if not total:
                notes.append(f"No change to {name} was found in the window, in the event log"
                             + (" or the SQL Logger history" if self.history_reader else "")
                             + ". Indigo logs a device change only when the device or its "
                               "plugin logs it.")
            if hidden:
                names = [h["name"] for h in hidden]
                notes.append(
                    f"{_count(len(hidden), 'automation that can change', 'automations that can change')} "
                    f"{name} {'is' if len(hidden) == 1 else 'are'} set to stay out of the event "
                    f"log ({_join(names[:10])}{' and more' if len(names) > 10 else ''}), so "
                    f"{'its runs leave' if len(hidden) == 1 else 'their runs leave'} no line to "
                    f"match. Turn that off in the automation's own dialog to make its runs "
                    f"traceable.")
            notes.append("A cause is a likelihood from what ran just before the change and "
                         "whether it is linked to the device, never a certainty. A device's own "
                         "logging can lag its command by a few seconds.")
            result = {
                "hidden_from_event_log": hidden,
                "automations_checked": bool(self.store.freshness().get("available")),
                "success": True,
                "device": {"id": device_id, "name": name},
                "window": {"days": days, "between": between, "contains": contains,
                           "lookback_seconds": lookback_seconds},
                "change_count": total,
                "change_source": change_source,
                "by_cause": summary,
                "events": events,
                "notes": notes,
                "log_scan": self.detail._scan_summary(meta),
            }
            self.log_tool_outcome("explain_device_changes", True,
                                  f"'{name}': {total} changes")
            return result
        except Exception as exc:
            return self.handle_exception(exc, "explain_device_changes")


# ── Live providers ───────────────────────────────────────────────────────────

def _live_control_pages() -> List[Tuple[int, str]]:
    if indigo is None:
        return []
    return [(cp.id, cp.name) for cp in indigo.controlPages]


def _live_devices() -> List[Any]:
    if indigo is None:
        return []
    return list(indigo.devices)
