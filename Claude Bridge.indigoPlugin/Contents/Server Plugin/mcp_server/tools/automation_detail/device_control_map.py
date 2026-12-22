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
  - script files: a schedule that runs a .py file on disk (linked, or opened
    by its own embedded script) which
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

import datetime
import logging
import os
import xml.etree.ElementTree as ET
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

try:
    import indigo
except ImportError:
    indigo = None

from ..base_handler import BaseToolHandler
from ...common import plugin_prefs, text_filter
from ...adapters.indidb import schema
from ...adapters.indidb.store import unread_warning
from ...common.arg_coercion import window_length
from ...common.broadcast_reach import reaches
from ...common.control_page import POPUP_CONTROLS
from ...common.id_text import hits_in, holds_id
from ...common.refusals import no_such
from ...common.script_refs import find_script_references, scripts_dirs, unread_note
from . import change_engine, detail_renderer
from .automation_detail_handler import live_variables, variables_holding
from .change_words import in_window, matches_wanted, parse_between
from .script_map import NOT_RUN_BY, ScriptMap, steps_of as _steps_of
# Read from here by callers and tests that knew them here.
from ...common.id_text import ids_in  # noqa: F401
from .change_words import (change_direction, change_text, history_changes,  # noqa: F401
                           word_direction)

# Roles that mean "this can change the device", against roles that only read it.
CONTROL_ROLES = ("acts_on", "script_reference", "plugin_config_reference")

_HOW = {
    "acts_on":                 "action step",
    "script_reference":        "embedded script",
    "plugin_config_reference": "plugin action setting",
}

EXPLAIN_DEFAULT_DAYS = 7
EXPLAIN_MAX_DAYS = 14
EXPLAIN_DEFAULT_LIMIT = 50
EXPLAIN_MAX_LIMIT = 200
EXPLAIN_MAX_ENTRIES = 50000
EXPLAIN_TIMES_SHOWN = 20

_WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday",
             "Saturday", "Sunday")


# ── Small pure helpers (tested directly) ─────────────────────────────────────

def trigger_when(event: Dict[str, Any]) -> str:
    """A trigger's rendered event as a phrase."""
    for kind, word in (("device", ""), ("variable", "variable ")):
        if kind in event:
            thing = event[kind].get("name") or event[kind].get("id")
            state = f" {event['state']}" if event.get("state") else ""
            code = str(event.get("change", "changes"))
            change = code if code.startswith("unknown") else code.split(" (")[0]
            if "value" in event:        # "becomes equal to value" -> "becomes equal to 5"
                value = event["value"]
                change = f"{change.removesuffix(' value')} {value if value != '' else 'nothing'}"
            return f"when {word}{thing}{state} {change}"
    if event.get("event_label") or event.get("plugin_id"):
        return f"on plugin event {event.get('event_label') or event.get('plugin_event_id')}" \
               f" ({event.get('plugin_id')})"
    return f"on {str(event.get('type', 'an event')).split(' (')[0]}"


def condition_is_always(rendered: Dict[str, Any]) -> bool:
    return not rendered or rendered.get("type") == "always" \
        or str(rendered.get("type", "")).startswith("always")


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


def _matching_keys(props: Any, entity_id: int, prefix: str = "",
                   kind: str = "device") -> List[str]:
    """Every key path in a nested settings dict whose value holds the id, or
    whose key is the id (a plugin's settings for each of its devices)."""
    found: List[str] = []
    props = _plain_value(props)
    if isinstance(props, dict):
        for key, value in props.items():
            path = f"{prefix}{key}"
            if holds_id(key, entity_id, kind):
                found.append(path)
            elif isinstance(value, (dict, list)):
                found.extend(_matching_keys(value, entity_id, path + ".", kind))
            elif holds_id(value, entity_id, kind):
                found.append(path)
    elif isinstance(props, list):
        if holds_id(props, entity_id, kind):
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


_TRUE_WORDS = {"1", "true", "on", "yes"}
_FALSE_WORDS = {"0", "false", "off", "no"}


def _any_value(value: Any) -> bool:
    return True


def state_event_matcher(code: Any, wanted: Any) -> Callable[[Any], bool]:
    """Which logged values of the watched state a device-state trigger fires
    on: on/true, off/false, equal to its value, and so on (Indigo's
    DeviceStateChange codes; a variable's are the same less 110). An
    unrecognised code accepts any value."""
    text = lambda v: str(v).strip().lower()          # noqa: E731

    def number(v):
        try:
            return float(str(v).strip())
        except (TypeError, ValueError):
            return None

    def equal(v):
        # On/off columns are read as true or false, whichever database they
        # are in; a trigger may hold 1, true or on for the same thing.
        if isinstance(v, bool):
            return text(wanted) in (_TRUE_WORDS if v else _FALSE_WORDS)
        # A trigger set to 20 fires on a stored 20.0.
        return text(v) == text(wanted) or (number(v) is not None and number(v) == number(wanted))

    if code == 110:
        return lambda v: text(v) in _TRUE_WORDS or (number(v) or 0) != 0
    if code == 111:
        return lambda v: text(v) in _FALSE_WORDS or number(v) == 0
    if code == 112:
        return equal
    if code == 113:
        return lambda v: not equal(v)
    if code in (114, 115):
        limit = number(wanted)
        if limit is None:
            return _any_value
        if code == 114:
            return lambda v: number(v) is not None and number(v) > limit
        return lambda v: number(v) is not None and number(v) < limit
    return _any_value


def _join(items: List[str], word: str = "and") -> str:
    if not items:
        return ""
    if len(items) == 1:
        return items[0]
    return ", ".join(items[:-1]) + f" {word} " + items[-1]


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
        history_reader: Optional[Callable[..., Dict[str, Any]]] = None,
        column_reader: Optional[Callable[[int], Dict[str, Any]]] = None,
        change_log_reader: Optional[Callable[..., Dict[str, Any]]] = None,
        plugin_name_provider: Optional[Callable[[str], Optional[str]]] = None,
        logger: Optional[logging.Logger] = None,
        variables_provider: Optional[Callable[[], Iterable[Any]]] = None,
        variable_history_reader: Optional[Callable[..., Dict[str, Any]]] = None,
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
        # (device_id, hours, columns, seconds) -> rows as objects, read within
        # that many seconds; it says truncated and ran_out_of_time when it
        # could not read them all. Called through HistoryReads, which shares
        # one time budget across an answer. Used when a device's
        # plugin never logs it by name (measured: a Zigbee lamp here whose
        # only log lines are a script's own), so the log has no change lines.
        self.history_reader = history_reader
        # (variable_id, hours, seconds) -> the same for a variable a trigger watches.
        self.variable_history_reader = variable_history_reader
        # (device_id) -> the columns of its history table, for a device with
        # no on/off state.
        self.column_reader = column_reader
        # ChangeLog.read, so that Claude Bridge can own up to what it did.
        self.change_log_reader = change_log_reader
        # A plugin's bundle id -> the name its lines carry in the event log.
        self.plugin_name_provider = plugin_name_provider or _live_plugin_name
        # one change in depth is on the detail handler and shares the engine.
        detail_handler.control_map = self

    def plugin_name(self, plugin_id: str) -> Optional[str]:
        try:
            return self.plugin_name_provider(plugin_id) or None
        except Exception:
            return None

    def history_columns(self, device_id: int) -> List[Dict[str, Any]]:
        try:
            reply = self.column_reader(device_id) if self.column_reader else {}
        except Exception:
            return []
        return (reply.get("columns") or []) if isinstance(reply, dict) else []

    # ── who_controls ─────────────────────────────────────────────────────────

    def who_controls(
        self,
        device_id: int,
        include_scripts: bool = True,
        include_plugins: bool = True,
        include_control_pages: bool = True,
        unreadable: Optional[List[str]] = None,
        script_map: Optional[ScriptMap] = None,
    ) -> Dict[str, Any]:
        self.log_incoming_request("who_controls", {"device_id": device_id})
        try:
            name = self.detail._lookup_name("device", device_id)
            if name is None:
                return {"success": False, "error": no_such("device", device_id)}

            refs = self.store.find_references("device", device_id)
            refs += self.house_wide_references(device_id)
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
                scripts = self._script_routes(device_id, name, controls, seen, notes,
                                              [] if unreadable is None else unreadable,
                                              script_map)

            pages: List[Dict[str, Any]] = []
            if include_control_pages:
                read = self.read_pages(notes)
                pages = self._control_page_buttons(device_id, notes, read, controls,
                                                   {s["script"] for s in scripts})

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
            if include_control_pages:
                quotes.extend(self.pages_quoting("device", device_id, read))
            if include_control_pages or include_plugins:
                quotes.extend(
                    entry for entry in self._server_only(
                        device_id, controls, pages, reacts + checks + quotes, notes)
                    if include_control_pages or entry["entity_type"] != "control_page")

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
            places = ["Indigo's automations"] if checked else []
            places += (["control page buttons"] if include_control_pages else [])
            places += (["scripts"] if include_scripts else [])
            places += (["plugin settings"] if include_plugins else [])
            summary = self._summary(name, controls, scripts, pages, plugin_held,
                                    plugin_prefs_hits, checked, places,
                                    reacts, checks, quotes)
            if structure.get("stale"):
                summary += " It rests on an older copy of Indigo's database: see notes."
            undecoded = self.undecoded_note()
            if undecoded:
                notes.append(undecoded)
            warning = unread_warning(structure)
            if warning:
                notes.insert(0, warning)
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

    def house_wide_references(self, device_id: int) -> List[Dict[str, Any]]:
        """References for the 'all off' and 'all lights' steps that reach the
        device though they do not name it."""
        try:
            dev = indigo.devices[device_id]
        except Exception:
            return []
        return [ref for code, action in schema.HOUSE_WIDE_ACTIONS.items()
                if reaches(dev, action)
                for ref in self.store.find_references("house_wide", code)]

    def undecoded_note(self) -> Optional[str]:
        """How many steps Claude Bridge cannot read, or None for none."""
        try:
            steps = self.store.undecoded_steps()
            count, holders = len(steps), len({step[:2] for step in steps})
        except Exception:
            return None
        if not count:
            return None
        return (f"{_count(count, 'step', 'steps')} in "
                f"{_count(holders, 'automation is', 'automations are')} of a kind Claude Bridge "
                f"does not decode. An id in one is listed as heuristic.")

    def script_runners(self, script_map: ScriptMap, listed: str) -> List[Dict[str, Any]]:
        """The triggers, schedules and action groups that run a script file."""
        found = {}
        for run in script_map.runs.get(listed, []):
            for kind, ident, _route in script_map.starts(run.kind, run.id):
                found[(kind, ident)] = {"entity_type": kind, "id": ident,
                                        "name": self.detail._display_name(kind, ident)}
        return sorted(found.values(), key=lambda r: str(r["name"]).lower())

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
            if str(ref.get("detail", "")).startswith("house-wide"):
                entry["how"] = "house-wide step"
                entry["action"] = ref["detail"].split(": ", 1)[-1]
            elif actions:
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
            rendered = detail_renderer.render_schedule_details(
                record, self.detail._lookup_name, include_scripts=False)
            entry["when"], entry["timing"] = rendered["when"], rendered["timing"]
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

    def script_map(self) -> ScriptMap:
        """Which automation runs which file, read now."""
        return ScriptMap(self.store, list(self.script_dirs_provider() or []))

    def _script_routes(self, device_id: int, name: str,
                       controls: List[Dict[str, Any]], seen: set, notes: List[str],
                       unreadable: List[str], script_map: Optional[ScriptMap] = None
                       ) -> List[Dict[str, Any]]:
        try:
            script_map = script_map or self.script_map()
        except Exception as exc:
            notes.append(f"Script folders could not be read: {exc}")
            return []
        if not script_map.dirs:
            notes.append("No Indigo script folder found, so no script files were searched.")
            return []
        unreadable.extend(script_map.unread)
        if unreadable:
            notes.append(unread_note(unreadable))
        hits = find_script_references(device_id, name, files=script_map.files.items())
        scripts: List[Dict[str, Any]] = []
        for hit in hits:
            run_by = []
            for run in script_map.runs.get(hit["script"], []):
                for s_kind, s_id, route in script_map.starts(run.kind, run.id):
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
                    if run.opened:
                        entry["matched"] += "; the automation's own script opens that file"
                    if run.doubt:
                        entry["matched"] += f"; {run.doubt}"
                    if route:
                        # The whole route, ending at the group that runs the file.
                        entry["via_action_groups"] = [
                            {"id": ag, "name": self.detail._display_name("action_group", ag)}
                            for ag in route]
                    self._add_timing(entry, s_kind, s_id)
                    entry["conditions"] = self._route_conditions(s_kind, s_id, route)
                    key = (s_kind, s_id, tuple(route), "linked script", hit["script"])
                    if key not in seen:
                        seen.add(key)
                        controls.append(entry)
                    run_by.append(entry["name"])
            scripts.append({
                "script": hit["script"],
                "lines": hit["lines"],
                "matched_by": hit["matched_by"],
                "run_by": sorted(set(run_by)) or NOT_RUN_BY,
                "confidence": "heuristic",
            })
        return scripts

    # Control pages ----------------------------------------------------------

    def read_pages(self, notes: List[str]) -> List[Tuple[int, str, List[Dict[str, Any]]]]:
        """(id, name, elements) of every control page. One that could not be
        read is said in `notes`."""
        if self.page_reader is None:
            notes.append("Control pages were not searched: no page reader available.")
            return []
        try:
            pages = list(self.control_pages_provider() or [])
        except Exception as exc:
            notes.append(f"Control pages could not be listed: {exc}")
            return []
        read, unread = [], 0
        for page_id, page_name in pages:
            try:
                elements, _note = self.page_reader(page_id)
            except Exception:
                elements = None
            if elements is None:
                unread += 1
            else:
                read.append((page_id, page_name, elements))
        if unread:
            notes.append(f"{_count(unread, 'control page', 'control pages')} could not be "
                         f"read, so a use on it would be missed.")
        return read

    def _control_page_buttons(self, device_id: int, notes: List[str], pages: Iterable[Tuple],
                              controls: Iterable[Dict[str, Any]] = (),
                              scripts: Iterable[str] = ()) -> List[Dict[str, Any]]:
        found: List[Dict[str, Any]] = []
        unclear = 0
        groups = self._groups_acting_on(controls)
        files = {name.rsplit("/", 1)[-1].lower() for name in scripts}
        try:                    # a sensor's popup only shows it
            popup = type(indigo.devices[device_id]).__name__ != "SensorDevice"
        except Exception:
            popup = True
        for page_id, page_name, elements in pages:
            for element in elements:
                hit, sure = self._element_acts_on(element, device_id, groups, files, popup)
                if hit is None:
                    unclear += any(step.get("not_read") for step in element.get("on_tap") or [])
                    continue
                entry = {"page_id": page_id, "page": page_name,
                         "element": element.get("caption")
                         or element.get("type") or "element",
                         "index": element.get("index"),
                         "does": hit}
                if not sure:
                    entry["confidence"] = "heuristic"
                found.append(entry)
        if unclear:
            notes.append(f"{_count(unclear, 'control page button runs', 'control page buttons run')}"
                         f" a script or a step that could not be read, so what it does to the "
                         f"device is not known.")
        return found

    @staticmethod
    def pages_quoting(kind: str, entity_id: int, pages: Iterable[Tuple]) -> List[Dict[str, Any]]:
        """Control pages with a text that shows a value of the object, as
        %%d:ID:state%% or %%v:ID%%."""
        found: List[Dict[str, Any]] = []
        for page_id, page_name, elements in pages:
            quoted = next((hit.text for element in elements for hit in hits_in(element)
                           if hit.substitution and hit.kind == kind and hit.id == entity_id), None)
            if quoted:
                found.append({"entity_type": "control_page", "id": page_id, "name": page_name,
                              "role": "text_reference", "detail": f"{quoted} found in its text",
                              "confidence": "heuristic"})
        return found

    def _server_only(self, device_id: int, controls: List[Dict[str, Any]],
                     pages: List[Dict[str, Any]], readers: List[Dict[str, Any]],
                     notes: List[str]) -> List[Dict[str, Any]]:
        """What Indigo's own list of uses has and nothing else here found."""
        listed: List[Dict[str, Any]] = []
        self.detail._merge_server_dependencies("device", device_id, listed, notes)
        known = {(e["entity_type"], e["id"]) for e in controls + readers}
        known |= {("action_group", ag["id"]) for c in controls
                  for ag in c.get("via_action_groups", [])}
        known |= {("control_page", p["page_id"]) for p in pages}
        return [{"entity_type": e["entity_type"], "id": e["id"], "name": e["name"],
                 "detail": "Indigo lists it as using the device; how was not found here"}
                for e in listed if (e["entity_type"], e["id"]) not in known]

    @staticmethod
    def _groups_acting_on(controls: Iterable[Dict[str, Any]]) -> Dict[int, Tuple[str, bool]]:
        """Action groups that act on the device, by a step, a script or a
        plugin's action, directly or through groups they run:
        id -> (name, is it certain)."""
        groups: Dict[int, Tuple[str, bool]] = {}
        for control in controls:
            sure = control.get("confidence") != "heuristic"
            held = [(ag["id"], ag["name"]) for ag in control.get("via_action_groups") or []]
            if control.get("entity_type") == "action_group":
                held.append((control["id"], control["name"]))
            for ident, name in held:
                groups[ident] = (name, sure or groups.get(ident, (name, False))[1])
        return groups

    @staticmethod
    def _element_acts_on(element: Dict[str, Any], device_id: int,
                         groups: Optional[Dict[int, Tuple[str, bool]]] = None,
                         files: Iterable[str] = (), popup_switches: bool = True
                         ) -> Tuple[Optional[str], bool]:
        """(what tapping it does to the device, is that certain), or
        (None, False) when nothing ties it to the device."""
        groups = groups or {}
        actions, sure = [], False

        def through(group_id: Any) -> str:
            name, certain = groups[group_id]
            return f"action group {name}, which {'acts on it' if certain else 'may act on it'}"

        for step in element.get("on_tap") or []:
            if step.get("device_id") == device_id:
                actions.append(str(step.get("action") or step.get("action_class")
                                   or "acts on it").split(" (")[0])
                sure = True
            elif step.get("action_group_id") in groups:
                actions.append(f"run {through(step['action_group_id'])}")
                sure = sure or groups[step["action_group_id"]][1]
            elif device_id in (step.get("ids_in_it") or ()):
                what = "a script" if "script" in step else "a step"
                actions.append(f"run {what} that holds the device's id")
            elif str(step.get("script") or "").rsplit("/", 1)[-1].lower() in files:
                actions.append(f"run {step['script'].rsplit('/', 1)[-1]}, "
                               f"which mentions the device")
        if actions:
            return "tapping it will " + _join(actions), sure
        target = element.get("target") or {}
        if target.get("id") == device_id and element.get("type") == "device":
            if str(element.get("action_class", "")).startswith("control"):
                return "tapping it controls the device directly", True
            if popup_switches and element.get("client_action_code") == POPUP_CONTROLS:
                return "tapping it opens the device's own controls", True
        if element.get("type") == "action_group" and target.get("id") in groups \
                and str(element.get("action_class", "")) == "execute_group":
            return f"tapping it runs {through(target['id'])}", groups[target["id"]][1]
        return None, False

    # Variables and plugins that hold the id --------------------------------

    def _variables_holding_id(self, device_id: int,
                              notes: List[str]) -> List[Dict[str, Any]]:
        try:
            return variables_holding(self.variables_provider(), "device", device_id)
        except Exception as exc:
            notes.append(f"Variables' values could not be read: {exc}")
            return []

    def _devices_holding_id(self, device_id: int, notes: List[str],
                            kind: str = "device") -> List[Dict[str, Any]]:
        found: List[Dict[str, Any]] = []
        try:
            devices = list(self.devices_provider() or [])
        except Exception as exc:
            notes.append(f"Other devices' settings could not be read: {exc}")
            return found
        for dev in devices:
            try:
                if kind == "device" and dev.id == device_id:
                    continue
                global_props = _plain_dict(getattr(dev, "globalProps", None)) or {}
            except Exception:
                continue
            for namespace, props in global_props.items():
                keys = _matching_keys(props, device_id, kind=kind)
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
                 automations_checked: bool, places: List[str],
                 reacts: List[Dict[str, Any]], checks: List[Dict[str, Any]],
                 quotes: List[Dict[str, Any]]) -> str:
        """One or two sentences. Automations are counted once each however many
        ways they use the device, and only the places searched are named."""
        def distinct(entries):
            return {(e["entity_type"], e["id"]) for e in entries}

        holders = distinct(controls)
        parts = [_count(count, one, many) for count, one, many in (
            (sum(kind == "schedule" for kind, _ in holders), "schedule", "schedules"),
            (sum(kind == "trigger" for kind, _ in holders), "trigger", "triggers"),
            (sum(kind == "action_group" for kind, _ in holders), "action group", "action groups"),
            (len(pages), "control page button", "control page buttons"),
            (len(scripts), "script file", "script files"),
            (len(plugin_held), "other device's settings", "other devices' settings"),
            (len(prefs), "plugin's settings", "plugins' settings")) if count]
        unchecked = ("" if automations_checked else
                     " Indigo's automations were not checked: the database file could not "
                     "be read.")
        # What only watches, checks or quotes the device does not control it,
        # but it is a use of it, and it breaks if the device is deleted.
        reacting = distinct(reacts)
        checking = distinct(checks) - reacting
        uses = [_count(len(found), one, many) for found, one, many in (
            (reacting, "trigger reacts to it", "triggers react to it"),
            (checking, "automation checks it in a condition",
             "automations check it in a condition"),
            (distinct(quotes) - reacting - checking, "other thing quotes or lists it",
             "other things quote or list it")) if found]
        read_by = f" {_join(uses)}." if uses else ""
        if not parts:
            searched = _join(places, "or") if places else "what was searched"
            verb = "controls" if uses else "refers to"
            return f"Nothing in {searched} {verb} {name}.{read_by}{unchecked}"
        disabled = len(distinct(c for c in controls if c.get("enabled") is False))
        text = f"{name} is referred to by {_join(parts)}.{unchecked}"
        if disabled:
            text += f" {_count(disabled, 'of the automations is', 'of the automations are')} disabled."
        return text + read_by

    def _controllers(self, device_id: int,
                     unreadable: Optional[List[str]] = None,
                     script_map: Optional[ScriptMap] = None) -> List[Dict[str, Any]]:
        """who_controls' automation list (linked scripts included), or []. A
        script that could not be read is added to `unreadable`."""
        try:
            mapped = self.who_controls(device_id, include_scripts=True,
                                       include_plugins=False, include_control_pages=False,
                                       unreadable=unreadable, script_map=script_map)
        except Exception:
            return []
        return mapped.get("controls", []) if isinstance(mapped, dict) else []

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
        days: float = EXPLAIN_DEFAULT_DAYS,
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
                return {"success": False, "error": no_such("device", device_id)}
            window, problem = parse_between(between)
            if problem:
                return {"success": False, "error": problem}
            days = window_length(days, EXPLAIN_MAX_DAYS)
            limit = max(1, min(int(limit), EXPLAIN_MAX_LIMIT))
            lookback_seconds = max(1, min(int(lookback_seconds), 3600))
            wanted = (contains or "").strip()
            hide = text_filter.hider() if wanted else None

            inquiry = change_engine.DeviceInquiry(
                self, device_id, name,
                start=datetime.datetime.now() - datetime.timedelta(days=days),
                lookback_seconds=lookback_seconds, max_entries=EXPLAIN_MAX_ENTRIES)
            changes = inquiry.find_changes(
                lambda ts, what: in_window(ts, window) and matches_wanted(what, wanted, hide))

            if inquiry.log_unread and not changes:
                # Not "no change": nobody looked.
                self.log_tool_outcome("explain_device_changes", False, inquiry.log_unread)
                return {"success": False,
                        "error": " ".join([inquiry.log_unread, *inquiry.history_notes]),
                        "log_scan": self.detail._scan_summary(inquiry.log_meta)}

            # Every change is explained, oldest first, and only the newest are
            # listed: the summary by cause counts them all.
            events: List[Dict[str, Any]] = []
            by_cause: Dict[Tuple[str, Any], Dict[str, Any]] = {}
            unexplained = 0
            asked = {id(change): number for number, change in enumerate(changes)}
            for change in sorted(changes + inquiry.passed_over, key=lambda c: c.ts):
                found, number = inquiry.explain(change), asked.get(id(change))
                if number is None:
                    continue
                cause = found["likely_cause"]
                unexplained += cause is None
                if number >= len(changes) - limit:
                    found.pop("candidates")
                    events.append({"time": change.stamp, "day": _WEEKDAYS[change.ts.weekday()],
                                   "source": change.source, "what": change.what, **found})
                key, label = self._cause_label(cause, bool(inquiry.log_unread))
                group = by_cause.setdefault(key, {"cause": label, "count": 0, "times": [],
                                                  "days": [], "_possible": {},
                                                  "_unnamed": cause is None})
                group["count"] += 1
                group["times"].append(change.ts.strftime("%H:%M"))
                group["days"].append(change.ts.strftime("%a %d %b"))
                for possible in found.get("possible_causes") or []:
                    group["_possible"].setdefault(possible["name"], possible)
            events.reverse()

            total = len(changes)
            notes: List[str] = []
            if total > len(events):
                notes.append(f"{total} changes matched; the newest {len(events)} are listed, and "
                             f"by_cause counts them all. Narrow it with between, contains or "
                             f"fewer days.")
            if not total:
                if inquiry.change_source == "not checked":
                    notes.append(f"No change line for {name} was found in the event log.")
                else:
                    notes.append(f"No change to {name} was found in the window, in the event "
                                 f"log or the SQL Logger history.")
                if wanted or window:
                    notes.append("Only changes that fit between and contains were looked for.")
            notes += inquiry.closing_notes(unexplained, total)
            notes.append("A cause is a likelihood from what ran just before the change and "
                         "whether it is linked to the device, never a certainty. A device's own "
                         "logging can lag its command by a few seconds.")
            result = {
                "hidden_from_event_log": inquiry.hidden,
                "automations_checked": inquiry.checked,
                "success": True,
                "device": {"id": device_id, "name": name},
                "window": {"days": days, "between": between, "contains": contains,
                           "lookback_seconds": lookback_seconds},
                "change_count": total,
                "change_source": inquiry.change_source,
                "by_cause": self._cause_summary(by_cause.values()),
                "events": events,
                "notes": notes,
                "log_scan": self.detail._scan_summary(inquiry.log_meta),
            }
            self.log_tool_outcome("explain_device_changes", True,
                                  f"'{name}': {total} changes")
            return result
        except Exception as exc:
            return self.handle_exception(exc, "explain_device_changes")

    @staticmethod
    def _cause_label(cause: Optional[Dict[str, Any]],
                     log_unread: bool = False) -> Tuple[Tuple[str, Any], str]:
        """The key and the words one cause is counted under."""
        if cause is None:
            return ("none", None), (
                "not known, since the event log could not be read" if log_unread else
                "nothing logged near it links to the device")
        kind = cause["entity_type"]
        if kind == "script" and cause.get("script"):
            return ("script", cause["script"]), f"the script {cause['name']}"
        if kind == "script":
            return ("script", None), ("a script that logs the device by name (run by an "
                                      "automation hidden from the event log)")
        if kind == "claude_bridge":
            return (kind, None), "Claude Bridge's own command"
        if kind == change_engine.DEVICE_ITSELF:
            return (kind, None), ("the device itself: its own switch or timer, or another "
                                  "controller it listens to (it reported the change, and Indigo "
                                  "had sent it no command)")
        if kind == "plugin" and cause.get("script"):
            return ((kind, (cause["name"], cause["script"])),
                    f"plugin {cause['name']}, running {cause['script'].rsplit('/', 1)[-1]}")
        group = cause.get("through_action_group")
        return ((kind, cause.get("id", cause["name"])),
                f"{kind.replace('_', ' ')} {cause['name']}"
                + (f", through {group['name']}" if group else ""))

    @staticmethod
    def _cause_summary(groups: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """The causes, most frequent first. Counts, earliest and latest cover
        every change; times and days list the newest EXPLAIN_TIMES_SHOWN."""
        summary = []
        for group in sorted(groups, key=lambda g: -g["count"]):
            possible, unnamed = list(group.pop("_possible").values()), group.pop("_unnamed")
            times, days = group["times"][::-1], group["days"][::-1]
            group["earliest"], group["latest"] = min(times), max(times)
            group["on_days"] = len(set(days))
            group["times"], group["days"] = (times[:EXPLAIN_TIMES_SHOWN],
                                             days[:EXPLAIN_TIMES_SHOWN])
            if len(times) > EXPLAIN_TIMES_SHOWN:
                group["times_shown"] = EXPLAIN_TIMES_SHOWN
            if unnamed:
                if possible:
                    group["possible_causes"] = [
                        p["name"] for p in possible[:change_engine.MAX_POSSIBLE_CAUSES]]
                    group["cause"] += (f": perhaps {change_engine.may_have_been(possible, 3)}, "
                                       f"or something Indigo does not record")
                else:
                    group["cause"] += f": perhaps {change_engine.UNSEEN}"
            summary.append(group)
        return summary


# ── Live providers ───────────────────────────────────────────────────────────

def _live_control_pages() -> List[Tuple[int, str]]:
    if indigo is None:
        return []
    return [(cp.id, cp.name) for cp in indigo.controlPages]


def _live_devices() -> List[Any]:
    if indigo is None:
        return []
    return list(indigo.devices)


def _live_plugin_name(plugin_id: str) -> Optional[str]:
    if indigo is None:
        return None
    name = getattr(indigo.server.getPlugin(plugin_id), "pluginDisplayName", None)
    return name if isinstance(name, str) else None
