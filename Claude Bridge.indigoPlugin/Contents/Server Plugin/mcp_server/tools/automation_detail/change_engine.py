#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    change_engine.py
# Description: The one engine behind explain_device_changes: what changed a device, and what most likely
#              made it change.
# Author:      CliveS & Claude Opus 5.6
# Date:        22-12-2026
# Version:     1.0

"""
A DeviceInquiry reads everything once for one device and one stretch of time,
then explains each change in the order it happened.

Where a cause comes from, best first:

  1. Claude Bridge's own change log: a command it gave this device, or an
     automation it ran that acts on it.
  2. An automation whose own log line comes just before the change and which
     is linked to the device.
  3. A trigger hidden from the event log, when a device it watches changed the
     way it fires on just before.
  4. A schedule hidden from the event log, at its set time.
  5. A script's own line naming the device, when something hidden from the log
     runs a script that names it.

Before 1 to 5 comes the device's own report. Indigo logs every command that its
Z-Wave, INSTEON and X10 interfaces send, so a change that begins with "received"
and has no "sent" before it was made at the device. Measured on a real house
over a week: 134 of 135 such changes had no command on record, and 364 of the
365 that were commanded began with "sent".

A wrong cause is worse than none. So each is held to the direction of the
change (an off step did not switch a lamp on) and to the order of events (what
ran after a change did not cause it), and one log line explains one change.
What cannot be shown is named as possible, never as likely.
"""

import bisect
import datetime
import logging
import math
import os
import re
from typing import Any, Callable, Dict, Iterable, List, NamedTuple, Optional, Set, Tuple

from ...adapters.indidb import schema
from ...adapters.indidb.store import unread_warning
from ...common import text_filter
from ...common.broadcast_reach import is_native
from ...common.id_text import holds_id, ids_in
from ...common.indigo_plain import to_plain
from ...common.script_effects import ACTS, READS, TELLING_LETTERS, read_script
from ...common.script_refs import quoted_name_re, unread_note
from ..log_query.log_query_handler import scan_problem
from ..plugin_dev_tools.history_masking import is_secret_column, may_hold_a_code
from . import change_words as words
from . import detail_renderer
from .history_reads import HistoryReads
from .script_map import Run

_log = logging.getLogger("Plugin")

# Two lines for one change ("sent ... on", then "received ... is on") are
# counted once when they fall this close together.
SAME_CHANGE_SECONDS = 3.0
# A time on the clock and a command's reply are this close to what they cause.
PROMPT_SECONDS = 5.0
# The longest a call of Claude Bridge's is taken to have run before it ended.
MAX_CALL_SECONDS = 120.0
MAX_BRIDGE_ENTRIES = 20000
PLUGIN_LINE_SECONDS = 3.0
# A script that names the device, when what it does there cannot be read, is
# taken for the cause this soon after it ran and no later. Measured on a real
# house over a week: right 67 times of 67 within ten seconds, and never beyond.
UNREAD_SCRIPT_SECONDS = 10.0
# One of Indigo's own steps acts at once and the device reports within seconds:
# on that house no change came later than three. A lock takes longer, and a
# thermostat on a battery as long as it likes.
STEP_SECONDS = 15.0
LOCK_STEP_SECONDS = 30.0
# How far a level may be from the one that was asked for, and how long a slow
# dimmer reports the levels it passes on its way there.
LEVEL_SLACK = 3.0
RAMP_SECONDS = 15.0
# A line in the event log says "sent" this long, at the most, before the state
# in the stored history follows it.
REPORT_SECONDS = 60.0
MAX_PLUGIN_LINES = 50000
MAX_COMMAND_LINES = 100000
MAX_WATCHED_SOURCES = 40
# Of the automations that run the script which wrote a line, one whose trigger's
# condition was met this close before the line is taken for the one that ran it.
RUNNER_SECONDS = 5.0
RUNNER_TIE_SECONDS = 1.5
# Another plugin's line that says it did this counts this near the change.
CLAIM_SECONDS = 5.0
MAX_POSSIBLE_CAUSES = 10

# An automation's score: up to 1 for being close in time, plus this for what
# links it to the device, so any link outranks timing alone and a decoded step
# outranks a text match.
STRUCTURAL_SCORE = 3.0
CHAIN_DECAY = 0.8
HEURISTIC_SCORE = 1.0
# A plugin's own step aimed at the device: the link is certain, what it does
# is not, so any of Indigo's own steps that fits goes before it.
PLUGIN_STEP_SCORE = 2.0
NAME_AGAINST_SHARE = 0.5
RULED_OUT_SHARE = 0.1

SOURCE_KINDS = {"Trigger": "trigger", "Schedule": "schedule", "Action Group": "action_group"}
# Lines Indigo's own interfaces write, for a device no plugin owns.
_PROTOCOL_SOURCES = {"Z-Wave", "INSTEON", "Insteon", "X10"}

_DECODED = ("action step", "house-wide step")
_ROLES = {**dict.fromkeys(_DECODED, "acts_on"), "embedded script": "script_reference",
          "plugin action setting": "plugin_config_reference", "linked script": "linked_script"}
_LINK_WORDS = {
    "script_reference": "the device id appears in this automation's embedded script",
    "plugin_config_reference": "the device id appears in this automation's plugin configuration"}

_ON_OFF_COLUMNS = ("onoffstate", "brightnesslevel")

# What Claude Bridge's own tools do to a device. Anything else a tool can be
# asked for (a status request, a beep) leaves the device as it was.
_BRIDGE_DEVICE_ACTIONS = {
    "on": "on", "off": "off", "toggle": None, "brightness": None, "brighten": None, "dim": None,
    "color": None, "lock": "locked", "unlock": "unlocked"}
_BRIDGE_ALL_DEVICES = {"lights_on": "on", "lights_off": "off", "all_off": "off"}
_BRIDGE_RUNS = {"action_execute_group": ("action_group", "action_group_id"),
                "execute_schedule_now": ("schedule", "schedule_id"),
                "fire_trigger": ("trigger", "trigger_id")}
_BRIDGE_CODE = ("execute_indigo_python", "run_script")
_BRIDGE_TOOLS = ("device_control", "thermostat_control", "speed_control", "sprinkler_control",
                 "lock_control", "execute_device_action", "all_devices",
                 *_BRIDGE_RUNS, *_BRIDGE_CODE)

DEVICE_ITSELF = "device_itself"
UNSEEN = ("the switch itself, an app, a voice assistant, the device's own timer or a plugin "
          "acting on its own")
_ASK_AGAIN = "Ask again in a moment, or for fewer days."


class Change(NamedTuple):
    ts: datetime.datetime
    upper: datetime.datetime      # history holds whole seconds: it may be this late
    what: str
    source: str
    stamp: str
    line: str
    direction: Optional[str]

    @property
    def topic(self) -> str:
        return words.change_topic(self.what) or "switch"

    @property
    def level(self) -> Optional[float]:
        return words.change_level(self.what) if self.topic == "switch" else None


class Step(NamedTuple):
    """One thing an automation does to the device. direction None can be
    either way; offset is seconds after the automation runs. sure is for what
    Indigo's own codes say, and not for what a script or a plugin may do.
    hint is the way a name points, which may put one automation before another
    but never rules one out. level is the brightness it sets, in percent."""
    direction: Optional[str]
    topic: Optional[str]
    offset: float
    sure: bool = False
    hint: Optional[str] = None
    level: Optional[float] = None


class Writer(NamedTuple):
    """A script that can have written a line: a file, or an automation's own.
    letters is how many of the line's are the script's own fixed ones."""
    letters: int
    source: str
    file: Optional[str] = None
    kind: Optional[str] = None
    id: Optional[int] = None


class Runner(NamedTuple):
    """An automation that runs a script. waits are the seconds its steps wait
    before the script begins, none when that is not known; pause is the most
    that the script itself waits before it logs; doubt says why it may run
    another file."""
    kind: str
    id: int
    waits: Tuple[float, ...] = (0.0,)
    pause: float = 0.0
    doubt: str = ""


class Fit(NamedTuple):
    verdict: str                  # fits, opposite, later, nothing
    lag: float = 0.0
    step: Optional[Step] = None


_HISTORY = "SQL Logger history"
_STAMP = re.compile(r"^\s*\[[\d:.\s-]+\]\s*")


def _heading(change: Change) -> Optional[str]:
    """Which way its light went, "up" or "down", or None where the words do not
    say. An off goes down, and so does a lower level."""
    if change.direction == "off":
        return "down"
    level, was = change.level, words.level_before(change.what)
    if level is None or was is None:
        return "up" if change.direction == "on" else None
    return "down" if level < was else "up"


def _opposed(one: Change, other: Change) -> bool:
    """Did they go opposite ways? A lamp that fades out reports levels that say
    it is on, all the way down to its off."""
    return (words.compare_directions(one.direction, other.direction) == "opposite"
            and not _heading(one) == _heading(other) == "down")


def _nearer(change: Change, asked: Change) -> bool:
    """Did the level move towards what a command asked for?"""
    was = words.level_before(change.what)
    if asked.level is None:                 # only "on" or "off"
        return _heading(change) == _heading(asked)
    return was is not None and abs(change.level - asked.level) < abs(was - asked.level)


def _says_the_same(line: Change, stored: Change) -> bool:
    """Is this line of the event log the change that the history has?"""
    if line.topic != stored.topic or _opposed(line, stored):
        return False
    after = _seconds(stored.ts - line.ts)
    ways = words.compare_directions(line.direction, stored.direction)
    if stored.level is not None and (line.level is None
                                     or abs(line.level - stored.level) > LEVEL_SLACK):
        # A level it passed on the way there, and not somebody dimming it.
        return after <= SAME_CHANGE_SECONDS or (
            after <= RAMP_SECONDS and _nearer(stored, line))
    told = ways == "same" or (line.topic != "switch"
                              and words.same_report(line.what, stored.what))
    return told or after <= SAME_CHANGE_SECONDS


def _seconds(delta: datetime.timedelta) -> float:
    return delta.total_seconds()


def _number(value: Any) -> Optional[float]:
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) else None


def _things(count: int, what: str) -> str:
    return f"{count} {what}{'' if count == 1 else 's'}" if count else ""


def _line_naming(message: str, names_it: Callable[[str], bool]) -> str:
    """The line of a many-line message that names the device."""
    for line in message.splitlines():
        if names_it(line):
            return line
    return message


# Steps that ask or note something and change nothing. A code that is not
# known here may do anything.
_CHANGES_NOTHING = {
    schema.ACTION_CLASS_DEVICE: {11},                         # request status
    schema.ACTION_CLASS_THERMOSTAT: {7, 8, 9, 10, 11, 12, 13},  # requests
    schema.ACTION_CLASS_UNIVERSAL: {11, 30, 100, 101}}        # request, beep, energy
_STEP_DIRECTIONS = {0: "off", 1: "on", 2: "off", 4: "on", 5: "off", 28: "locked",
                    29: "unlocked", 30: "open", 31: "closed"}
_THERMOSTAT_TOPICS = {**dict.fromkeys(range(6), "setpoint"), 100: "mode", 101: "mode"}


def _decoded_step(step: Dict[str, Any], offset: float) -> List[Step]:
    """What a step aimed at the device does, from its codes. An empty list for
    one known to change nothing. A plugin's own step, or a code not known,
    could go either way."""
    kind = step.get("Class")
    action = step.get("HVACAction" if kind == schema.ACTION_CLASS_THERMOSTAT else "DeviceAction")
    if action in _CHANGES_NOTHING.get(kind, ()):
        return []
    if kind == schema.ACTION_CLASS_PLUGIN:
        return [Step(None, None, offset,
                     hint=words.word_direction(str(step.get("TypeLabelPlugin") or "")))]
    if kind == schema.ACTION_CLASS_THERMOSTAT and action in _THERMOSTAT_TOPICS:
        return [Step(None, _THERMOSTAT_TOPICS[action], offset, sure=True)]
    if kind != schema.ACTION_CLASS_DEVICE:
        return [Step(None, None, offset)]
    direction, level = _STEP_DIRECTIONS.get(action), None
    if action == 7:
        tenths = _number(step.get("DeviceActionValue"))
        direction = "off" if tenths == 0 else "on"
        level = None if tenths is None else tenths / 10
    known = action in schema.DEVICE_ACTION_CODES
    steps = [Step(direction, None, offset, sure=known, level=level)]
    countdown = _number(step.get("ComplementCountdown"))
    if step.get("AutoComplement") and countdown:
        back = {"on": "off", "off": "on", "locked": "unlocked", "unlocked": "locked",
                "open": "closed", "closed": "open"}.get(direction)
        steps.append(Step(back, None, offset + countdown, sure=known))
    return steps


def _delay(step: Dict[str, Any]) -> float:
    return (_number(step.get("DelayAmount")) or 0.0) if step.get("DelayAction") else 0.0


class DeviceInquiry:
    """What changed one device between two times, and why. `control_map` is
    the DeviceControlMap whose readers and automation index are used."""

    def __init__(self, control_map, device_id: Optional[int], name: str,
                 start: datetime.datetime, end: Optional[datetime.datetime] = None,
                 lookback_seconds: float = 60, lookahead_seconds: float = 5,
                 max_entries: int = 50000, search_text: Optional[str] = None):
        self.map = control_map
        self.detail = control_map.detail
        self.device_id = device_id
        self.name = name
        self.start, self.end = start, end
        self.lookback = float(lookback_seconds)
        self.lookahead = float(lookahead_seconds)
        self.max_entries = max_entries
        self.search_text = (search_text or "").lower()
        # The caller's words are looked for in the log as that caller may see
        # it, so a guess at a hidden value never finds its line.
        self._hide = text_filter.hider() if self.search_text else None
        self.notes: List[str] = []
        # What there was to say about stored history, when it was read.
        self.history_notes: List[str] = []
        self.change_source = "none found"
        # Changes in the window the caller did not ask for. Explained too, so
        # that a line which caused one of them is not given for another.
        self.passed_over: List[Change] = []
        self.unlogged = 0           # how many of the changes only stored history has
        self.other_lines = 0
        self._history: Optional[HistoryReads] = None
        self._history_hours = 0
        # Watched devices whose history was not read all the way back: held to
        # its limits, or stopped when the time allowed ran out.
        self._short_histories: set = set()
        self._unread_histories: set = set()
        self._used: Dict[Any, List[Tuple[Change, Optional[Step]]]] = {}
        self._due_times: Dict[Tuple[str, int], Any] = {}
        self._written_by: Dict[Tuple[Any, ...], List[Writer]] = {}
        self._explained: List[Change] = []
        self._own_words: List[str] = []
        self._steps_read: Dict[int, List[Step]] = {}
        self._plugin_lines: List[Tuple[Any, ...]] = []
        self._claims: List[Tuple[Any, ...]] = []        # of another plugin, that it did this
        # What Indigo's own interfaces sent, newest first: the time as logged,
        # the interface, and the line where it names this device.
        self._sent: List[Tuple[str, str, Optional[str]]] = []

        self.freshness = control_map.store.freshness() or {}
        self.checked = bool(self.freshness.get("available"))
        unread_scripts: List[str] = []
        self._scripts = None
        if device_id:
            try:
                self._scripts = control_map.script_map()
            except Exception as exc:
                _log.debug(f"Script files could not be read: {exc}")
        self.controls = (control_map._controllers(device_id, unread_scripts, self._scripts)
                         if device_id else [])
        if unread_scripts:
            self.notes.append(unread_note(unread_scripts))
        self.hidden = (control_map._hidden_controllers(device_id, self.controls)
                       if device_id else [])
        # One that is switched off cannot have run.
        off = {(c["entity_type"], c["id"]) for c in self.controls if c.get("enabled") is False}
        # Nor can one whose steps only look at the device have changed it.
        able = {(c["entity_type"], c["id"]) for c in self.controls if self._steps(c)}
        self.hidden = [h for h in self.hidden if (h["entity_type"], h["id"]) in able - off]
        self._hidden_ids = {(h["entity_type"], h["id"]) for h in self.hidden}
        self._reactors = self._automations_watching_it() if device_id else {}
        self._names: Dict[Tuple[str, str], List[int]] = {}
        self._read_names()
        self._read_device()
        self._holders = self._plugins_holding_it() if device_id else {}
        self._read_log()
        self.watchers = self._watched_sources()
        self._bridge: Optional[List[Tuple[Any, ...]]] = None
        self._bridge_log_read = False

    # ── Reading ──────────────────────────────────────────────────────────────

    def _read_names(self) -> None:
        for kind in ("trigger", "schedule", "action_group"):
            for ident, record in (self.map.store.get_all_structures(kind) or {}).items():
                self._names.setdefault((kind, str(record.get("Name"))), []).append(ident)

    def _read_device(self) -> None:
        """The device's own plugin, its state names, and the longer names of
        other devices that contain its name ("Hall Lamp Plug")."""
        self.device, longer, lower = None, set(), self.name.lower()
        self._device_names = set()
        self._on_off: Set[int] = set()          # the devices with an on/off state
        try:
            devices = list(self.map.devices_provider() or [])
        except Exception as exc:
            _log.debug(f"Devices could not be listed: {exc}")
            devices = []
        for dev in devices:
            try:
                other = str(getattr(dev, "name", "") or "").lower()
                self._device_names.add(other)
                if "onOffState" in (getattr(dev, "states", None) or {}):
                    self._on_off.add(dev.id)
                if self.device_id is not None and dev.id == self.device_id:
                    self.device = dev
                elif lower in other and other != lower:
                    longer.add(other)
            except Exception:
                continue
        self._longer = sorted(longer, key=len, reverse=True)
        self._name_re = re.compile(r"(?<!\w)" + re.escape(lower) + r"(?!\w)")
        self._needle = f'"{lower}"'
        plugin_id = str(getattr(self.device, "pluginId", "") or "")
        self.own_plugin = plugin_id
        self.own_source = self.map.plugin_name(plugin_id) if plugin_id else None
        # Whose lines report its changes: its plugin's, or those of Indigo's
        # own interfaces when it has none. Not known when either could not be
        # read.
        self._maker_known = self.device is not None and (
            not plugin_id or self.own_source is not None)
        states = {}
        try:
            states = to_plain(getattr(self.device, "states", None)) or {}
        except Exception as exc:
            _log.debug(f"The device's states could not be read: {exc}")
        self._states = {str(k).lower(): str(k) for k in states} if isinstance(states, dict) else {}
        # The values a list state can hold are its own states, "doorState.open".
        self._own_words = [k.split(".", 1)[1] for k in self._states.values() if "." in k
                           if len(k.split(".", 1)[1]) > 2]

    def _plugins_holding_it(self) -> Dict[str, List[str]]:
        """Log source name -> where that plugin's settings hold the id."""
        found: Dict[str, List[str]] = {}
        ignored: List[str] = []
        try:
            held = self.map._devices_holding_id(self.device_id, ignored)
            prefs = self.map._prefs_holding_id(self.device_id, ignored)
        except Exception as exc:
            _log.debug(f"Plugin settings could not be searched: {exc}")
            return found
        for hit in held + prefs:
            source = self.map.plugin_name(hit["plugin"])
            if source and hit["plugin"] != self.own_plugin and source not in SOURCE_KINDS:
                where = (f"the settings of its device {hit['device']}" if hit.get("device")
                         else "its settings")
                if where not in found.setdefault(source, []):
                    found[source].append(where)
        return found

    def _names_it_quoted(self, text: str) -> bool:
        return self._needle in text.lower()

    def _names_it(self, text: str) -> bool:
        lower = text.lower()
        for other in self._longer:
            lower = lower.replace(other, " ")
        return bool(self._name_re.search(lower))

    @staticmethod
    def _is_script(source: str) -> bool:
        return source == "Script"

    def _useful(self, entry: Dict[str, Any]) -> bool:
        source, message = str(entry.get("TypeStr", "")), str(entry.get("Message", ""))
        if source in SOURCE_KINDS:
            return True
        if self.device_id is None:
            return text_filter.holds(message, self.search_text, self._hide)
        if source in _PROTOCOL_SOURCES and words.is_command(message):
            self._keep_command(entry, source, message)
        if self._names_it_quoted(message) or (
                (self._is_script(source) or source == self.own_source)
                and self._names_it(message)):
            return True
        if self._own_word(source, message):
            ts = self._time_of(entry)
            if ts is not None and len(self._claims) < MAX_PLUGIN_LINES:
                self._claims.append((ts, source, message[:400]))
        if source in self._holders:
            # Kept apart: a chatty plugin must not push the lines that matter
            # out of the read. The log is read newest first, so when there are
            # too many it is the oldest that are left out.
            ts = self._time_of(entry)
            if ts is not None and len(self._plugin_lines) < MAX_PLUGIN_LINES:
                self._plugin_lines.append((ts, source, message[:200]))
        return False

    def _own_word(self, source: str, message: str) -> bool:
        """Is this another plugin saying what it did to the device?"""
        return (self._maker_known and self.name.lower() in message.lower()
                and source not in _PROTOCOL_SOURCES and source != self.own_source
                and not self._is_script(source)
                and not any(w in source.lower() for w in ("error", "warning", "debug"))
                and self._names_it(message)
                and words.done_to(_line_naming(message, self._names_it), self.name) is not None)

    def _keep_command(self, entry: Dict[str, Any], source: str, message: str) -> None:
        """A command to this device, or to a scene, a group or the whole house,
        which may hold it. One to another device says nothing about this one."""
        mine = self._names_it_quoted(message)
        named = re.findall(r'"([^"]+)"', message.lower())
        if mine or not named or any(name not in self._device_names for name in named):
            if len(self._sent) < MAX_COMMAND_LINES:
                self._sent.append((str(entry.get("TimeStamp")), source, message if mine else None))

    def _made_at_the_device(self, change: Change) -> bool:
        """Did the device report this with no command from Indigo before it?"""
        if (change.source not in _PROTOCOL_SOURCES or not words.is_report(change.line)
                or self.device is None or self.log_unread
                or not is_native(self.own_plugin)):
            return False
        since = change.ts - datetime.timedelta(seconds=REPORT_SECONDS)
        if since < self.start - datetime.timedelta(seconds=self.lookback):
            return False                    # the log was not read that far back
        if len(self._sent) >= MAX_COMMAND_LINES and change.stamp < self._sent[-1][0]:
            return False
        first, soon = (str(t) for t in (since, change.ts - datetime.timedelta(
            seconds=PROMPT_SECONDS)))
        for stamp, source, mine in self._sent:
            if not first <= stamp <= change.stamp:
                continue
            if mine is None:
                if source == change.source and stamp >= soon:
                    return False            # a scene or a house-wide command
            elif words.compare_directions(words.change_direction(words.change_text(
                    mine, self._needle)), change.direction) != "opposite":
                return False
        return True

    def _is_notice(self, entry: Dict[str, Any]) -> bool:
        """Another plugin's line about this device."""
        source = str(entry.get("TypeStr", ""))
        return (source not in SOURCE_KINDS and source not in _PROTOCOL_SOURCES
                and source != self.own_source and not self._is_script(source)
                and self._names_it_quoted(str(entry.get("Message", ""))))

    @staticmethod
    def _time_of(entry: Dict[str, Any]) -> Optional[datetime.datetime]:
        for fmt in ("%Y-%m-%d %H:%M:%S.%f", "%Y-%m-%d %H:%M:%S"):
            try:
                return datetime.datetime.strptime(str(entry.get("TimeStamp")), fmt)
            except ValueError:
                continue
        return None

    def _read_log(self) -> None:
        reader = self.detail.log_query_handler
        before = self.end + datetime.timedelta(seconds=self.lookahead) if self.end else None
        entries, self.log_meta = reader._read_log_range(
            self.start - datetime.timedelta(seconds=self.lookback), before, None,
            limit=self.max_entries, keep=self._useful)
        # Set when no part of the log could be read: then "nothing found" says
        # nothing about the device.
        self.log_unread = scan_problem(self.log_meta)
        stamped = [(ts, e) for ts, e in ((self._time_of(e), e) for e in entries)
                   if ts is not None]
        stamped.sort(key=lambda p: p[0])
        self.lines = stamped
        self.automation = [(ts, e) for ts, e in stamped if e.get("TypeStr") in SOURCE_KINDS]
        self._automation_times = [ts for ts, _ in self.automation]
        self.scripts = [(ts, e) for ts, e in stamped
                        if self.device_id and self._is_script(str(e.get("TypeStr", "")))
                        and self._names_it(str(e.get("Message", "")))]
        notices = [(ts, str(e.get("TypeStr", "")), str(e.get("Message", ""))[:200])
                   for ts, e in stamped if self._maker_known and self._is_notice(e)]
        self._claims.sort(key=lambda claim: claim[0])
        self._plugin_lines = sorted([*self._plugin_lines, *notices])

    # ── The changes ──────────────────────────────────────────────────────────

    def _change_in_line(self, ts: datetime.datetime, entry: Dict[str, Any]) -> Optional[Change]:
        """The change a log line reports, or None. Only the device's own
        plugin, or Indigo's own interfaces, report one: another plugin's line
        about it is that plugin's notice, for a device no plugin owns too."""
        source, message = str(entry.get("TypeStr", "")), str(entry.get("Message", ""))
        lower = source.lower()
        if source in SOURCE_KINDS or source.startswith("Script") \
                or any(w in lower for w in ("error", "warning", "debug")):
            return None
        if self._maker_known and source != self.own_source and source not in _PROTOCOL_SOURCES:
            return None
        quoted = self._names_it_quoted(message)
        if not quoted and not (source == self.own_source and self._names_it(message)):
            return None
        line = _line_naming(message, self._names_it_quoted if quoted else self._names_it)
        what = words.change_text(line, self._needle if quoted else self.name)
        if not words.is_change(what, self._own_words):
            return None
        return Change(ts, ts, what, source, str(entry.get("TimeStamp")), line,
                      words.change_direction(what))

    def find_changes(self, accept: Callable[[datetime.datetime, str], bool]) -> List[Change]:
        """Every change in the window that `accept(time, words)` lets through,
        oldest first: those the event log has a line for, and those only the
        stored history knows of. A plugin may log what it sends and say
        nothing of the switch on the wall. When it is not known whose lines
        report this device, stored history goes alone, since a line may be
        another plugin's notice."""
        logged, about_it = [], 0
        for ts, entry in self.lines:
            if ts < self.start or (self.end and ts > self.end):
                continue
            change = self._change_in_line(ts, entry)
            if change is not None:
                logged.append(change)
            else:
                about_it += (entry.get("TypeStr") not in SOURCE_KINDS
                             and not str(entry.get("TypeStr", "")).startswith("Script"))
        self.other_lines = about_it
        # A line from one of Indigo's own interfaces is never in doubt.
        doubtful = not self._maker_known and any(
            c.source not in _PROTOCOL_SOURCES for c in logged)
        said = len(self.notes)
        stored = self._history_changes()
        self.history_notes = self.notes[said:]
        if doubtful:
            self.notes.append(
                f"Which plugin {self.name} belongs to could not be read, so lines of the "
                f"event log about it could not be told from another plugin's notices. "
                + ("The changes come from stored history instead." if stored else
                   "Some of the changes given may be notices."))
            changes = stored or logged
        else:
            changes = sorted(logged + self._without_a_line(stored, logged), key=lambda c: c.ts)
        self.passed_over = self._merged([c for c in changes if not accept(c.ts, c.what)])
        found = self._merged([c for c in changes if accept(c.ts, c.what)])
        self.unlogged = sum(c.source == _HISTORY for c in found)
        if found:
            self.change_source = " and ".join(
                (["event log"] if self.unlogged < len(found) else [])
                + ([_HISTORY] if self.unlogged else []))
        return found

    @staticmethod
    def _without_a_line(stored: List[Change], logged: List[Change]) -> List[Change]:
        """The stored changes that no line of the event log accounts for. The
        line comes with the change, or before it from a device slow to answer,
        and nothing the other way lies between the two."""
        times = [c.ts for c in logged]
        left: List[Change] = []
        for index, change in enumerate(stored):
            opposite = next((c.ts for c in reversed(stored[max(0, index - 50):index])
                             if _opposed(c, change)), None)
            lines = logged[bisect.bisect_left(
                times, change.ts - datetime.timedelta(seconds=REPORT_SECONDS)):bisect.bisect_right(
                times, change.upper + datetime.timedelta(seconds=SAME_CHANGE_SECONDS))]
            if not any((opposite is None or line.ts >= opposite) and _says_the_same(line, change)
                       for line in lines):
                left.append(change)
        return left

    def matching_lines(self) -> List[Change]:
        """For a search by text: every line that holds it, as it stands."""
        return [Change(ts, ts, str(e.get("Message", "")), str(e.get("TypeStr", "")),
                       str(e.get("TimeStamp")), str(e.get("Message", "")),
                       words.change_direction(str(e.get("Message", ""))))
                for ts, e in self.lines
                if text_filter.holds(str(e.get("Message", "")), self.search_text, self._hide)
                and ts >= self.start and not (self.end and ts > self.end)]

    @staticmethod
    def _merged(changes: List[Change]) -> List[Change]:
        """ "sent on" then "received ... is on" is one change; on then off
        inside the same seconds is two. Of two levels the later one stands: a
        lamp may come on at its old level first."""
        kept: List[Change] = []
        for change in changes:
            last = kept[-1] if kept else None
            if last is not None and _seconds(change.ts - last.ts) <= SAME_CHANGE_SECONDS \
                    and change.topic == last.topic and (
                        change.direction is None or last.direction is None
                        or words.compare_directions(change.direction, last.direction) == "same"):
                if last.source == change.source == _HISTORY:
                    kept[-1] = last._replace(what=words.settled_at(last.what, change.what))
                continue
            kept.append(change)
        return kept

    def _read_history(self, device_id: int, columns: List[str]) -> Dict[str, Any]:
        """A device's stored history back to the start of the time searched.
        All the reads of one inquiry share one time budget. The hours are
        worked out once, so that no read is made twice with one hour more."""
        self._open_histories()
        return self._history.read(device_id, self._history_hours, columns)

    def _open_histories(self) -> None:
        if self._history is None:
            self._history = HistoryReads(self.map.history_reader,
                                         variables=self.map.variable_history_reader)
            back = datetime.datetime.now() - self.start
            self._history_hours = max(1, math.ceil(round(_seconds(back)) / 3600))

    @staticmethod
    def _holds_values(reply: Dict[str, Any], columns: Iterable[str]) -> bool:
        before = reply.get("value_before") or {}
        return any(row.get(c) not in (None, "") for row in [before, *(reply.get("rows") or [])]
                   for c in columns)

    def _history_changes(self) -> List[Change]:
        """Changes from stored history. Sets change_source, and leaves a note
        that says what could not be checked."""
        self.change_source = "none found"
        if self.map.history_reader is None:
            self._not_checked("There is no stored history to look in")
            return []
        reply, labels, error = {}, None, None
        for columns in (list(_ON_OFF_COLUMNS), ["onoffstate"], ["brightnesslevel"]):
            reply = self._read_history(self.device_id, columns)
            # Another set of columns is for a device without one of these; a
            # read that ran out of time would only do so again.
            if reply.get("success") or reply.get("ran_out_of_time"):
                break
            error = error or reply.get("error")
        on_off, given_up = reply, reply.get("ran_out_of_time") and not reply.get("success")
        if not given_up and not (reply.get("success")
                                 and self._holds_values(reply, _ON_OFF_COLUMNS)):
            display = getattr(self.device, "displayStateId", None)
            listed = self.map.history_columns(self.device_id)
            chosen = [c for c in words.telling_columns(
                          listed, display if isinstance(display, str) else None)
                      if not (is_secret_column(c, self._states)
                              or may_hold_a_code(c, self._states))]
            if chosen:
                labels = {c: self._states.get(c.lower(), c) for c in chosen}
                reply = self._read_history(self.device_id, chosen)
                error = reply.get("error")
            elif listed and not reply.get("success"):
                self._not_checked("Its stored history holds no on/off, level, lock, door, mode "
                                  "or set point state")
                return []
        if not reply.get("success"):
            if reply.get("ran_out_of_time"):
                self._not_checked("Its SQL Logger history could not be read in the time allowed",
                                  _ASK_AGAIN)
            else:
                self._not_checked("Its stored history could not be read"
                                  + (f" ({error})" if error else ""))
            return []
        rows, before = reply.get("rows") or [], reply.get("value_before")
        found = (words.state_changes(rows, labels, before) if labels else
                 [(ts, what, words.change_direction(what))
                  for ts, what in words.history_changes(rows, before)])
        # How far back the reads had got when the time ran out.
        stopped = [str(r.get("searched_to")) for r in (on_off, reply) if r.get("ran_out_of_time")]
        if stopped:
            what = "changes" if reply.get("ran_out_of_time") else "on and off changes"
            self.notes.append(f"Time ran out while reading the SQL Logger history, so {what} up "
                              f"to {max(stopped)} were not looked for. {_ASK_AGAIN}")
        elif reply.get("truncated"):
            self.notes.append(f"The SQL Logger history held more rows than one read takes, so "
                              f"only changes from {reply.get('ts_oldest')} on were found.")
        found = [Change(ts, ts + datetime.timedelta(milliseconds=999), what,
                        _HISTORY, ts.strftime("%Y-%m-%d %H:%M:%S"), what, way)
                 for ts, what, way in found if ts >= self.start.replace(microsecond=0)
                 and not (self.end and ts > self.end)]
        if found:
            self.change_source = _HISTORY
        elif stopped:
            self.change_source = "not checked"      # part of it was not read
        reach = self._history_reach(reply)
        if reach is not None and found:
            self.notes.append(f"Stored history is read {reach} days back at most, so earlier "
                              f"changes were not looked for in it.")
        elif reach is not None:
            self._not_checked(f"Stored history is read {reach} days back at most, and the time "
                              f"searched starts before that")
        return found

    @staticmethod
    def _history_reach(reply: Dict[str, Any]) -> Optional[int]:
        """The days a read of stored history was held to, or None when it went
        back as far as it was asked to."""
        return round((_number(reply.get("hours")) or 0) / 24) if reply.get("hours_capped") else None

    def _not_checked(self, why: str, advice: str = "") -> None:
        self.change_source = "not checked"
        self.notes.append(f"{why}, so whether {self.name} changed without a line in the event "
                          f"log was not checked. {advice}".rstrip())

    # ── What each automation does to the device ──────────────────────────────

    def _steps(self, control: Dict[str, Any]) -> List[Step]:
        """What one route does to the device, with the seconds it waits."""
        if id(control) not in self._steps_read:
            self._steps_read[id(control)] = self._read_steps(control)
        return self._steps_read[id(control)]

    def _read_steps(self, control: Dict[str, Any]) -> List[Step]:
        how, script = control.get("how"), str(control.get("script") or "")
        named = (words.word_direction(script.rsplit(".", 1)[0])
                 or words.word_direction(str(control.get("name"))))
        chain = [a["id"] for a in control.get("via_action_groups") or []]
        holders = [(control["entity_type"], control["id"])] + [("action_group", a) for a in chain]
        waits = self._waits_through(holders) or {0.0}
        found: List[Step] = []
        read = False
        for step in self._raw_steps(*holders[-1]):
            kind, source = step.get("Class"), None
            if how in _DECODED:
                if (step.get("DeviceID") == self.device_id if how == "action step" else
                        kind == schema.ACTION_CLASS_DEVICE
                        and step.get("DeviceAction") in schema.HOUSE_WIDE_ACTIONS):
                    found += [s._replace(offset=s.offset + w) for w in waits
                              for s in _decoded_step(step, _delay(step))]
                continue
            if how == "embedded script" and kind == schema.ACTION_CLASS_SCRIPT:
                source = str(step.get("ScriptSource") or "")
                if not holds_id(source, self.device_id) and self.name not in source \
                        and self.name not in re.sub(r"\\(['\"])", r"\1", source):
                    continue
            elif how == "linked script" and kind == schema.ACTION_CLASS_SCRIPT:
                wanted = script.rsplit("/", 1)[-1].lower()
                path = next((p for p in detail_renderer.files_run_by(step)
                             if os.path.basename(p).lower() == wanted), None)
                if not path:
                    continue
                source = self._script_text(script, path)
            elif not (how == "plugin action setting" and kind == schema.ACTION_CLASS_PLUGIN):
                continue
            read = True
            found += [s for w in waits
                      for s in self._script_steps(source, named, w + _delay(step))]
        if not read and how not in _DECODED:
            found.append(self._guessed_step(None, named, 0.0))
        return found

    def _waits_through(self, holders: List[Tuple[str, int]]) -> Set[float]:
        """The seconds until the last of these begins, each run by the one
        before it. Empty when a step on the way was not found."""
        waits = {0.0}
        for (kind, ident), (_, group) in zip(holders, holders[1:]):
            waits = {w + _delay(s) for w in waits for s in self._raw_steps(kind, ident)
                     if s.get("Class") == schema.ACTION_CLASS_EXEC_GROUP
                     and s.get("ActionGroupID") == group}
        return waits

    def _script_steps(self, source: Optional[str], named: Optional[str],
                      offset: float) -> List[Step]:
        """What a script does to this device, and not what else is in it. An
        empty list for one that only looks at the device."""
        reading = read_script(source) if source else None
        effect = reading.effect_on(self.device_id, self.name) if reading else None
        if effect is None or effect.verdict not in (ACTS, READS):
            return [self._guessed_step(source, named, offset)]
        return [Step(effect.direction, None, offset)] if effect.verdict == ACTS else []

    @staticmethod
    def _guessed_step(source: Optional[str], named: Optional[str], offset: float) -> Step:
        """What a script or a plugin's setting may do to the device. Only code
        that goes one way and no other gives a direction. A name is a hint,
        and no use at all for code seen to go either way."""
        way = words.code_direction(source or "")
        if way == "either":
            return Step(None, None, offset)
        return Step(way, None, offset, hint=None if way else named)

    def _script_text(self, script: str, linked: str) -> Optional[str]:
        """The source of a script file that names the device, or None when the
        file the automation runs is not in the folders that were searched (one
        of the same name may be)."""
        if self._scripts is None:
            return None
        folder = os.path.basename(os.path.dirname(os.path.normpath(linked))).lower()
        # No folder: a script that opens "X.py" through a folder kept in a name.
        found = not folder or folder in self._scripts.folders
        return self._scripts.files.get(script) if found else None

    def _raw_steps(self, kind: str, ident: int) -> List[Dict[str, Any]]:
        record = self.map._record(kind, ident)
        if not isinstance(record, dict):
            return []
        steps = record.get("ActionSteps")
        if not isinstance(steps, list):
            steps = (record.get("ActionGroup") or {}).get("ActionSteps")
        return [s for s in steps or [] if isinstance(s, dict)]

    def _agrees(self, step: Step, change: Change, lag: float) -> bool:
        """Could this step, due `lag` seconds before, have made this change:
        the same kind of thing, the same way, and to the level it sets?"""
        if step.topic and change.topic != "switch" and step.topic != change.topic:
            return False
        target = 0.0 if step.direction == "off" else step.level
        if step.sure and None not in (target, change.level) \
                and abs(change.level - target) > LEVEL_SLACK:
            return self._on_the_way(change, target, lag)
        if words.compare_directions(step.direction, change.direction) != "opposite":
            return True
        # A script's off, seen as a level on its way down.
        return step.direction == "off" and _heading(change) == "down" and lag <= RAMP_SECONDS

    def _on_the_way(self, change: Change, target: float, lag: float) -> bool:
        """Is this a level a slow dimmer passed on its way to the target?"""
        start = words.level_before(change.what)
        if start is None:
            last = next((c for c in reversed(self._explained[-50:]) if c.ts < change.ts), None)
            start = None if last is None else 0.0 if last.direction == "off" else last.level
        if start is None:       # not known, so only close by, and never on the way down
            return target > 0 and lag <= PROMPT_SECONDS
        low, high = sorted((start, target))
        return lag <= RAMP_SECONDS and low <= change.level <= high

    def _turned_since(self, change: Change, fit: Fit) -> bool:
        """Did the device go the other way after this step was due? Then the
        step's work was done, or it had none to do, before this change."""
        if fit.step is None or fit.step.direction is None:
            return False
        due = change.upper - datetime.timedelta(seconds=fit.lag)
        return any(_seconds(c.ts - due) > SAME_CHANGE_SECONDS and c.ts < change.ts
                   and _opposed(c, change) for c in reversed(self._explained[-50:]))

    @staticmethod
    def _too_long(fit: Fit, how: str) -> bool:
        """Did it act too long before to say that this change was its work?"""
        step = fit.step
        if step is None or (step.topic and step.sure):
            return False
        if step.sure:
            return fit.lag > (LOCK_STEP_SECONDS if step.direction in ("locked", "unlocked")
                              else STEP_SECONDS)
        return step.direction is None and "script" in how and fit.lag > UNREAD_SCRIPT_SECONDS

    def _fit(self, control: Dict[str, Any], ran: datetime.datetime, change: Change,
             delayed: bool = False, slack: float = 0.0) -> Fit:
        """Can this route, run at `ran`, have made this change? A delayed
        step writes its own log line as it acts, so for that line only the
        steps that wait count, and they act at once."""
        steps = self._steps(control)
        if delayed:
            steps = [s._replace(offset=0.0) for s in steps if s.offset] or steps
        if not steps:
            return Fit("nothing")
        fits, early = [], []
        for step in steps:
            lag = _seconds(change.upper - ran) - step.offset
            if not self._agrees(step, change, lag):
                continue
            (fits if lag >= -slack else early).append(Fit("fits", max(0.0, lag), step))
        if fits:
            return min(fits, key=lambda f: (f.step.direction is None,
                                            self._name_against(f.step, change), f.lag))
        return early[0]._replace(verdict="later") if early else Fit("opposite")

    @staticmethod
    def _name_against(step: Optional[Step], change: Change) -> bool:
        """Does only a name say that this step goes the other way?"""
        return step is not None and words.compare_directions(
            step.hint, change.direction) == "opposite"

    def _automations_watching_it(self) -> Dict[Tuple[str, int], Optional[str]]:
        """Triggers that fire on this device, each with the direction it fires
        on ('on' or 'off') when it says one."""
        found: Dict[Tuple[str, int], Optional[str]] = {}
        try:
            refs = self.map.store.find_references("device", self.device_id)
        except Exception:
            return found
        for ref in refs:
            if ref.get("role") == "watches" and ref.get("entity_type") == "trigger":
                record = self.map._record("trigger", ref["id"]) or {}
                found[("trigger", ref["id"])] = {110: "on", 111: "off"}.get(
                    record.get("DeviceStateChange") if record.get("Class") == 501 else None)
        return found

    # ── Ranking what the log shows ran ───────────────────────────────────────

    def rank(self, change: Change) -> List[Dict[str, Any]]:
        """Every automation line near a change, best first. One with
        "not_the_cause" is ruled out, and says why."""
        lo = bisect.bisect_left(self._automation_times,
                                change.ts - datetime.timedelta(seconds=self.lookback))
        hi = bisect.bisect_right(self._automation_times,
                                 change.upper + datetime.timedelta(seconds=self.lookahead))
        ranked, seen = [], set()
        for index in range(lo, hi):
            ts, entry = self.automation[index]
            message = str(entry.get("Message", ""))
            if message == change.line and ts == change.ts:
                continue
            kind, name, delayed = automation_of(entry)
            bare = (SOURCE_KINDS[entry["TypeStr"]], message.strip())
            if bare in self._names:       # a name that has quotes of its own
                kind, name = bare
            idents = self._names.get((kind, name), [])
            ident = idents[0] if len(idents) == 1 else None
            if (kind, ident or name, ts) in seen:
                continue
            seen.add((kind, ident or name, ts))
            ranked.append(self._candidate(change, ts, entry, kind, name, ident, delayed,
                                          ("line", index)))
        ranked.sort(key=lambda c: -c["_order"])
        for rank, candidate in enumerate(ranked, start=1):
            candidate["rank"] = rank
        return ranked

    def _candidate(self, change, ts, entry, kind, name, ident, delayed, line) -> Dict[str, Any]:
        delta = _seconds(change.ts - ts)
        after = ts > change.upper
        if delta >= 0:
            near = max(0.0, 1.0 - delta / self.lookback)
            evidence = [f"fired {delta:.1f}s before the target event"]
        elif not after:
            near, evidence = 1.0, ["fired in the same second as the target event"]
        else:
            near = 0.5 * max(0.0, 1.0 + delta / self.lookback)
            evidence = [f"logged {-delta:.1f}s after the target event"]
        out: Dict[str, Any] = {"entity_type": kind, "name": name, "score": 0.0,
                               "log_timestamp": entry.get("TimeStamp"),
                               "seconds_before_event": round(delta, 1), "evidence": evidence}
        if ident is not None:
            out["id"] = ident
        routes = [c for c in self.controls if (c["entity_type"], c["id"]) == (kind, ident)]
        why_not, score, linked, fit = None, near, 0.0, None
        if routes:
            def worth(control):
                found = self._fit(control, ts, change, delayed)
                chain = control.get("via_action_groups") or []
                weight = HEURISTIC_SCORE
                if control["how"] in _DECODED:
                    sure = found.step is None or found.step.sure
                    weight = ((STRUCTURAL_SCORE if sure else PLUGIN_STEP_SCORE)
                              * CHAIN_DECAY ** len(chain))
                if self._name_against(found.step, change):
                    weight *= NAME_AGAINST_SHARE
                return found.verdict == "fits", weight, found
            rated = [(worth(c), c) for c in routes]
            (_, linked, fit), best = max(rated, key=lambda r: r[0][:2])
            score += linked
            self._describe_link(out, best)
            if best["how"] not in _DECODED:
                out["confidence"] = "heuristic"
            if fit.verdict == "fits" and not fit.step.sure and fit.step.direction is None:
                evidence.append("what it does to the device cannot be seen from here"
                                + (f"; its name points the other way ({fit.step.hint})"
                                   if self._name_against(fit.step, change) else ""))
            if best.get("enabled") is False:
                evidence.append("it is disabled now")
            if best.get("conditions") not in (None, "none", []):
                evidence.append("it has conditions of its own; its log line shows that it ran")
            why_not = {"opposite": f"what it does to the device does not fit '{change.what}'",
                       "nothing": "its step on the device does not change it",
                       "later": "its step for this waits longer than that"}.get(fit.verdict)
        elif self.device_id is None:
            evidence.append("it only ran near it: no device was given, so links to one were "
                            "not checked")
        elif not self.checked:
            evidence.append("it only ran near it: links to the device could not be checked")
        else:
            evidence.append("it only ran near it: nothing links it to the device")
        if after:
            why_not = "it ran after the change"
        if (kind, ident) in self._reactors:
            fires_on = self._reactors[(kind, ident)]
            same_moment = ts.replace(microsecond=0) == change.ts and change.upper != change.ts
            its_own = (fires_on and not delayed and delta <= SAME_CHANGE_SECONDS
                       and words.compare_directions(fires_on, change.direction) == "same")
            if after or same_moment or its_own:
                why_not = "it fires on this device, so it reacted to the change"
        if why_not is None and fit is not None and self._spent(line, change, fit.step):
            why_not = "its run explains an earlier change"
        turned = why_not is None and fit is not None and self._turned_since(change, fit)
        if turned and fit.step.sure:
            why_not = "the device was changed the other way after it ran"
        if why_not:
            score *= RULED_OUT_SHARE
            out["not_the_cause"] = why_not
            evidence.append(f"not the cause: {why_not}")
        out["score"] = round(score, 2)
        # Between two that score alike, one known to switch this way goes first,
        # then one whose name says so.
        step = fit.step if fit else None
        known = 0.002 if step and step.direction else 0.001 if step and step.hint else 0
        out.update(_order=score + known, _sure=bool(step and step.sure),
                   _known=bool(step and (step.sure or step.direction)),
                   _linked=bool(routes), _link=linked, _line=line, _step=fit.step if fit else None,
                   _long_ago=turned or bool(fit and self._too_long(fit, str(best["how"]))))
        return out

    @staticmethod
    def _describe_link(out: Dict[str, Any], control: Dict[str, Any]) -> None:
        role = _ROLES.get(control["how"], control["how"])
        out["relationship"] = {"role": role}
        chain = control.get("via_action_groups") or []
        if chain:
            out["relationship"]["via_action_groups"] = [a["id"] for a in chain]
        if role == "linked_script":
            out["relationship"]["script"] = control.get("script")
            text = (f"it runs the script file {control.get('script')}, which names the device, "
                    f"so it may have changed it")
        elif role == "acts_on" and chain:
            text = ("acts on the device through action group(s): "
                    + " -> ".join(str(a["name"]) for a in chain))
        elif role == "acts_on":
            text = "directly acts on the device"
        else:
            text = _LINK_WORDS.get(role, role)
        if control.get("action") and role == "acts_on":
            text += f" ({control['action']})"
        out["evidence"].append(text)

    def _spent(self, line: Any, change: Change, step: Optional[Step]) -> bool:
        """Has this log line already explained another change? The device
        reporting the same thing again, however late, is not another; and an
        automation that switches a device off and on again explains both."""
        for earlier, by in self._used.get(line, []):
            if _opposed(earlier, change):
                # One step that could go either way went one way, not both.
                if step is not None and step.direction is None and step == by:
                    return True
                continue
            if any(earlier.ts < c.ts < change.ts and _opposed(c, change)
                   for c in reversed(self._explained[-50:])):
                return True     # it went the other way since, so that run had done its work
            if _seconds(change.ts - earlier.ts) <= SAME_CHANGE_SECONDS:
                continue
            if step is not None and step.sure and change.level is not None \
                    and (step.level is not None or step.direction == "off"):
                continue        # a slow dimmer reports more than one level on its way
            if change.topic == "switch" and _heading(change) == _heading(earlier) is not None \
                    and _seconds(change.ts - earlier.ts) <= RAMP_SECONDS:
                continue        # and so it does when a script asked for it
            if not words.same_report(earlier.what, change.what):
                return True
        return False

    def _spend(self, line: Any, change: Change, step: Optional[Step] = None) -> None:
        self._used.setdefault(line, []).append((change, step))

    # ── Claude Bridge's own commands ─────────────────────────────────────────

    def _bridge_effects(self) -> List[Tuple[Any, ...]]:
        """When each of Claude Bridge's own commands to this device was due to
        act, in time order: (due, seconds the call took, entry, step, words)."""
        if self._bridge is not None:
            return self._bridge
        self._bridge = []
        reader = self.map.change_log_reader
        if reader is None or self.device_id is None:
            return self._bridge
        # A command can wait before it acts, or undo itself later. One read of
        # that whole time, for what these tools did and nothing newer: a page
        # of the newest entries would miss an older day on a busy install.
        since = (self.start - datetime.timedelta(days=1)).isoformat(timespec="seconds")
        until = ((self.end or datetime.datetime.now()) + datetime.timedelta(
            seconds=MAX_CALL_SECONDS + 1)).isoformat(timespec="seconds")
        try:
            got = reader(limit=MAX_BRIDGE_ENTRIES, since=since, until=until,
                         keep=lambda e: e.get("tool") in _BRIDGE_TOOLS
                         and e.get("outcome") in ("ok", "running"))
            entries = list(got.get("entries") or [])
        except Exception as exc:
            self.notes.append(f"Claude Bridge's own change log could not be read ({exc}), so a "
                              f"change it made would not be named.")
            return self._bridge
        if got.get("files_not_read"):
            self.notes.append(f"Not read in Claude Bridge's change log folder, as they are not "
                              f"its monthly files: {', '.join(got['files_not_read'])}.")
        self._bridge_log_read = not (got.get("more") or got.get("scan_limit_reached"))
        if not self._bridge_log_read:
            back_to = (str((entries or [{}])[-1].get("time") if got.get("more")
                           else got.get("read_back_to") or "")[:19].replace("T", " "))
            self.notes.append(f"Claude Bridge's own change log holds more than one read takes. "
                              f"It was read only back to {back_to or 'a later time'}, so an "
                              f"earlier change that Claude Bridge made is not named.")
        for entry in entries:
            try:
                when = datetime.datetime.fromisoformat(str(entry.get("time")))
            except ValueError:
                continue
            if when.tzinfo is not None:
                when = when.astimezone().replace(tzinfo=None)
            entry = {**entry, "when": when}
            took = (_number(entry.get("duration_ms")) or 0.0) / 1000
            steps, did = self._bridge_steps(entry)
            if entry.get("scope") == "admin":
                did = ""        # change_log keeps these from other keys too
            self._bridge.extend((when + datetime.timedelta(seconds=step.offset), took,
                                 entry, step, did) for step in steps)
        self._bridge.sort(key=lambda effect: effect[0])
        return self._bridge

    def _bridge_steps(self, entry: Dict[str, Any]) -> Tuple[List[Step], str]:
        """What one command did to this device, and that in words."""
        tool = entry["tool"]
        args = entry.get("args") if isinstance(entry.get("args"), dict) else {}
        action = str(args.get("action") or "").lower()
        if tool == "all_devices":
            direction = _BRIDGE_ALL_DEVICES.get(action)
            return ([Step(direction, None, 0.0, sure=True)] if direction else []), action
        if tool in _BRIDGE_RUNS:
            kind, key = _BRIDGE_RUNS[tool]
            routes = [c for c in self.controls if c["entity_type"] == kind
                      and str(c["id"]) == str(args.get(key))]
            return ([s for c in routes for s in self._steps(c)],
                    f"ran {routes[0]['name']}" if routes else "")
        if tool == "run_script":
            wanted = str(args.get("name") or "").replace("\\", "/").rsplit("/", 1)[-1].lower()
            found = [c for c in self.controls if wanted and wanted.removesuffix(".py") == str(
                c.get("script") or "").rsplit("/", 1)[-1].lower().removesuffix(".py")]
            return ([s for c in found[:1] for s in self._steps(c)],
                    f"ran the script {wanted}, which names it")
        if tool == "execute_indigo_python":
            source = str(args.get("code") or "")
            if not holds_id(source, self.device_id) \
                    and not quoted_name_re(self.name).search(source):
                return [], ""
            steps = self._script_steps(source, None, 0.0)
            if not steps:
                return [], ""               # it only looked at the device
            way = steps[0].direction
            if way is None:
                return [Step(None, None, 0.0)], "ran code that names it"
            return [Step(way, None, 0.0, sure=True)], "ran code that names the device"
        if str(args.get("device", args.get("device_id"))) != str(self.device_id):
            return [], ""
        if tool == "thermostat_control":
            return ([Step(None, "mode" if name.endswith("_mode") else "setpoint", 0.0, sure=True)
                     for name in args if name.startswith(("heat_", "cool_", "hvac_", "fan_"))],
                    "")
        if tool == "execute_device_action":
            return [Step(None, None, 0.0)], f"ran the plugin action {args.get('action_type_id')} on it"
        if tool not in ("device_control", "lock_control"):
            still = action == "stop" or any(_number(args.get(k)) == 0 for k in ("level", "index"))
            return [Step("off" if still else None, None, 0.0, sure=True)], action
        if action not in _BRIDGE_DEVICE_ACTIONS:
            return [], ""
        direction, level = _BRIDGE_DEVICE_ACTIONS[action], None
        if action == "brightness":
            level = _number(args.get("value"))
            direction = "off" if level == 0 else "on"
        wait, lasts = _number(args.get("delay")) or 0.0, _number(args.get("duration")) or 0.0
        steps = [Step(direction, None, wait, sure=True, level=level)]
        if lasts:
            back = {"on": "off", "off": "on"}.get(direction)
            steps.append(Step(back, None, wait + lasts, sure=True))
        return steps, action

    def _bridge_cause(self, change: Change) -> Optional[Dict[str, Any]]:
        best, effects = None, self._bridge_effects()
        first = bisect.bisect_left(effects, change.ts - datetime.timedelta(
            seconds=PROMPT_SECONDS + 1), key=lambda effect: effect[0])
        for due, took, entry, step, did in effects[first:]:
            # The change log keeps when a call ended, cut down to the second, so
            # the call began at that time less how long it took, or later.
            if due - datetime.timedelta(seconds=MAX_CALL_SECONDS) > change.upper:
                break
            if due - datetime.timedelta(seconds=min(took, MAX_CALL_SECONDS)) > change.upper \
                    or not self._agrees(step, change, max(0.0, _seconds(change.ts - due))):
                continue
            nearness = (not step.sure, abs(_seconds(change.ts - due)))
            if best is None or nearness < best[0]:
                best = (nearness, entry, step, did, took)
        if best is None:
            return None
        _, entry, step, did, took = best
        at = entry["when"].strftime("%H:%M:%S")
        if step.sure:
            evidence = [f"Claude Bridge did this at {at} "
                        f"({entry['tool']}{': ' + did if did else ''})"]
        else:
            evidence = [f"Claude Bridge {did or 'used a tool on it'} at {at} ({entry['tool']})",
                        "what that does to the device cannot be seen from here"]
        if step.offset:
            evidence.append(f"it was asked to act {step.offset:g} seconds after that")
        kind, key = _BRIDGE_RUNS.get(entry["tool"], (None, None))
        runs = (kind, str((entry.get("args") or {}).get(key)),
                entry["when"] - datetime.timedelta(seconds=took + 1)) if kind else None
        cause = {"entity_type": "claude_bridge", "name": "Claude Bridge", "tool": entry["tool"],
                 "seconds_before_event": round(_seconds(change.ts - entry["when"]), 1),
                 "evidence": evidence, "_ran": entry["when"], "_sure": step.sure,
                 "_runs": runs}
        if not step.sure:
            cause["confidence"] = "heuristic"
        return cause

    @staticmethod
    def _goes_before(logged: Optional[Dict[str, Any]], bridge: Dict[str, Any],
                     change: Change) -> bool:
        """Is an automation the log shows ran the better cause than a command
        of Claude Bridge's? Where what one of them does is known and the
        other's is not, that one goes first. Else the later of the two does,
        or an automation that ran just before a change the command ended
        after."""
        if logged is None:
            return False
        before = logged["seconds_before_event"]
        if bridge["_runs"]:
            kind, ident, began = bridge["_runs"]
            if (kind, ident) == (logged["entity_type"], str(logged.get("id"))) \
                    and change.ts - datetime.timedelta(seconds=before) >= began:
                return False        # the line is the run Claude Bridge asked for
        if bridge["_sure"] and not logged["_known"]:
            return False
        if logged["_sure"] and not bridge["_sure"]:
            return True
        return (_seconds(change.ts - bridge["_ran"]) > before + 1
                or (bridge["_ran"] > change.upper and before <= PROMPT_SECONDS))

    # ── What a hidden automation would have seen ─────────────────────────────

    def _watched_sources(self) -> List[Dict[str, Any]]:
        """For each hidden, enabled trigger that can change the device, the
        devices it fires on: a device-state trigger's device, or the devices
        named in a plugin event's settings (a group, for example). A device
        whose state the settings only quote is not watched, and ids_in leaves
        it out."""
        out: List[Dict[str, Any]] = []
        for control in self.controls:
            if control["entity_type"] == "trigger" and self._is_live_hidden(control):
                out += [{"control": control, **watch} for watch in self._watches(control["id"])
                        if (watch["kind"], watch["id"]) != ("device", self.device_id)]
        if len(out) > MAX_WATCHED_SOURCES:
            self.notes.append(f"Hidden triggers watch {len(out)} things between them; only the "
                              f"first {MAX_WATCHED_SOURCES} were compared with the changes, so "
                              f"a change one of the others caused may have no cause shown.")
        return out[:MAX_WATCHED_SOURCES]

    def _is_live_hidden(self, control: Dict[str, Any]) -> bool:
        return (control["entity_type"], control["id"]) in self._hidden_ids

    def _watches(self, trigger_id: int) -> List[Dict[str, Any]]:
        """What one trigger fires on, each with the state it looks at and which
        values of it count."""
        from .device_control_map import _any_value, state_event_matcher
        record = self.map._record("trigger", trigger_id)
        if not isinstance(record, dict):
            return []
        # A plugin event does not say which state it fires on. The on/off
        # state of the watched device stands in for it, or for one with none
        # (a timer, a button, a group of sensors) any state at all: "ts".
        found, column, accept, crossing = [], "onoffstate", _any_value, False
        code = record.get("DeviceStateChange")
        if record.get("Class") == 501 and isinstance(record.get("DeviceID"), int):
            found = [("device", record["DeviceID"])]
            column = str(record.get("DeviceStateSelector") or "onOffState").lower()
            accept = state_event_matcher(code, record.get("DeviceStateValue"))
        elif record.get("Class") == 502 and isinstance(record.get("VarID"), int):
            code = record.get("VarChange")
            code = code + 110 if isinstance(code, int) else None
            found, column = [("variable", record["VarID"])], "value"
            accept = state_event_matcher(code, record.get("VarValue"))
        elif record.get("Class") == 598:
            code = None
            found = [("device", i) for i in dict.fromkeys(ids_in(record.get("MetaProps")))
                     if self.detail._lookup_name("device", i) is not None]
        crossing = isinstance(code, int) and 110 <= code <= 115
        return [{"kind": kind, "id": ident, "device": self.detail._display_name(kind, ident),
                 "column": "ts" if record.get("Class") == 598 and self._known_without_on_off(ident)
                 else column,
                 "accept": accept, "crossing": crossing} for kind, ident in found]

    def _known_without_on_off(self, device_id: int) -> bool:
        return bool(self._on_off) and device_id not in self._on_off

    def _watched_times(self, watcher: Dict[str, Any]) -> List[datetime.datetime]:
        """When what is watched changed the way its trigger fires on. Only
        rows where that one state was written with a value the trigger
        accepts: a lux or battery report is not its event. One that waits for
        a state to BECOME something fires as it does, not while it stays so."""
        if "times" not in watcher:
            column = watcher["column"]
            reply = self._watched_history(watcher)
            if reply.get("ran_out_of_time"):
                self._unread_histories.add(watcher["device"])
            elif reply.get("success") and (reply.get("truncated") or reply.get("hours_capped")):
                self._short_histories.add(watcher["device"])
            watcher["read"] = bool(reply.get("success"))
            before = (reply.get("value_before") or {}).get(column)
            held = before not in (None, "") and watcher["accept"](before)
            last = before if column != "ts" else None
            watcher["times"] = []
            for ts, row in words.parse_rows(reply.get("rows") if reply.get("success") else []):
                if row.get(column) is None or (row[column] == ""
                                               and watcher["kind"] == "device"):
                    continue
                if column == "ts":
                    # One of a stream of rows, as a running timer writes,
                    # says nothing of when its event came.
                    if last is None or _seconds(ts - last) > RUNNER_SECONDS:
                        watcher["times"].append(ts)
                    last = ts
                    continue
                fits = watcher["accept"](row[column])
                if fits and row[column] != last and not (held and watcher["crossing"]):
                    watcher["times"].append(ts)
                held, last = fits, row[column]
        return watcher["times"]

    def _watched_history(self, watcher: Dict[str, Any]) -> Dict[str, Any]:
        if self.map.history_reader is None:
            return {"success": False}
        if watcher["kind"] == "device":
            return self._read_history(watcher["id"], [watcher["column"]])
        self._open_histories()
        return self._history.read_variable(watcher["id"], self._history_hours)

    def _watch_cause(self, change: Change) -> Optional[Dict[str, Any]]:
        """The hidden trigger whose watched device changed just before (or
        with) this change, naming any that fit as well."""
        if self.map.history_reader is None:
            return None
        found = []
        for watcher in self.watchers:
            if watcher["column"] == "ts":
                continue                # something changed there, and no more is known
            control, times = watcher["control"], self._watched_times(watcher)
            waits = max([s.offset for s in self._steps(control)]
                        or [0.0])
            lo = bisect.bisect_left(times, change.ts - datetime.timedelta(
                seconds=self.lookback + waits))
            hi = bisect.bisect_right(times, change.upper + datetime.timedelta(seconds=1))
            for when in times[lo:hi]:
                fit = self._fit(control, when, change, slack=1.0)
                # With only a name to go by, and that against it, it stays a
                # possible cause.
                if fit.verdict == "fits" and fit.lag <= self.lookback \
                        and not self._name_against(fit.step, change):
                    same = words.compare_directions(fit.step.direction or fit.step.hint,
                                                    change.direction)
                    found.append((same != "same", fit.lag, when, watcher, fit))
        if not found:
            return None
        found.sort(key=lambda f: f[:2])
        unsure, lag, when, watcher, fit = found[0]
        control = watcher["control"]
        delta = _seconds(change.ts - when)
        evidence = [f"{watcher['device']} changed {abs(round(delta, 1))} seconds "
                    f"{'before' if delta >= 0 else 'after'} it (SQL Logger history), and this "
                    f"trigger fires on {watcher['device']}",
                    "the trigger is set to stay out of the event log, so its run left no line "
                    "of its own"]
        if fit.step.offset:
            evidence.append(f"its step waits {fit.step.offset:g} seconds")
        if not unsure and change.direction:
            evidence.append(f"its name or action is for switching {change.direction}")
        if control.get("conditions") not in (None, "none", []):
            evidence.append("it has conditions, and whether they were met then is not known")
        cause = {"entity_type": "trigger", "id": control["id"], "name": control["name"],
                 "seconds_before_event": round(delta, 1), "evidence": evidence,
                 "confidence": "heuristic", "_sure": fit.step.sure}
        ties = sorted({f[3]["control"]["name"] for f in found
                       if f[0] == unsure and abs(f[1] - lag) < 1} - {control["name"]})
        if ties:
            cause["or_possibly"] = ties
        return cause

    def _set_time_gap(self, control: Dict[str, Any], change: Change
                      ) -> Optional[Tuple[float, Optional[bool]]]:
        """(seconds from when a fixed-time schedule's step was due to the
        change, does it run on that day), or None for one with no fixed time.
        The day is None when that is not known."""
        record = self.map._record("schedule", control["id"]) \
            if control["entity_type"] == "schedule" else None
        if not isinstance(record, dict) or record.get("TimeType") != 0:
            return None
        clock = _number(record.get("Time"))
        if clock is None:
            return None
        midnight = change.ts.replace(hour=0, minute=0, second=0, microsecond=0)
        spread = _number(record.get("RandomizeAmount")) or 0.0
        gaps = []
        for step in self._steps(control):
            due = (clock % 86400) + step.offset
            gap = _seconds(change.upper - midnight) - due
            gap = (gap + 43200) % 86400 - 43200
            # Randomised by up to `spread` either side of its time.
            gaps.append((gap if abs(gap) > spread else 0.0, gap + step.offset))
        if not gaps:
            return None
        gap, since = min(gaps, key=lambda g: abs(g[0]))
        day = detail_renderer.runs_on(record, (change.upper - datetime.timedelta(seconds=since)).date())
        return gap, None if spread and day else day

    def _clock_cause(self, change: Change) -> Optional[Dict[str, Any]]:
        """A hidden schedule whose set time, on a day it runs, is when it
        changed."""
        for control in self.controls:
            if not self._is_live_hidden(control) or not self._may_fit(control, change) \
                    or all(self._name_against(s, change) for s in self._steps(control)):
                continue
            gap = self._set_time_gap(control, change)
            if gap is None or not gap[1] or not 0 <= gap[0] <= PROMPT_SECONDS \
                    or control.get("conditions") not in (None, "none", []):
                continue
            return {"entity_type": "schedule", "id": control["id"], "name": control["name"],
                    "seconds_before_event": round(gap[0], 1), "confidence": "heuristic",
                    "evidence": [f"it runs {control.get('when')} and acts on the device, and the "
                                 f"change came at that time",
                                 "it is set to stay out of the event log, so its run left no "
                                 "line of its own"]}
        return None

    def _may_fit(self, control: Dict[str, Any], change: Change) -> bool:
        """Could a run at some unseen moment have made this change?"""
        # When it ran is not known, so a level has to be the one it sets.
        return any(self._agrees(step, change, RAMP_SECONDS) for step in self._steps(control))

    def possible_causes(self, change: Change) -> List[Dict[str, Any]]:
        """Hidden, enabled automations that could have made this change. Any
        whose name points the other way come last."""
        found: Dict[Tuple[str, int], Dict[str, Any]] = {}
        for control in self.controls:
            if not self._is_live_hidden(control) or not self._may_fit(control, change):
                continue
            gap = self._set_time_gap(control, change)
            if gap is not None and (gap[1] is False or not -1 <= gap[0] <= self.lookback):
                continue        # its set time is another time of day, or another day
            found.setdefault((control["entity_type"], control["id"]), {
                "entity_type": control["entity_type"], "id": control["id"],
                "name": control["name"]})
        against = {(c["entity_type"], c["id"]) for c in self.controls
                   if all(self._name_against(s, change) for s in self._steps(c))}
        return sorted(found.values(), key=lambda p: (p["entity_type"], p["id"]) in against)

    # ── A script's own line, and a plugin's ──────────────────────────────────

    def _script_line(self, change: Change):
        """The nearest script line before the change that names the device and
        does not say the opposite or explain an earlier change."""
        return next(self._script_lines(change), None)

    def _script_lines(self, change: Change):
        """The same, all of them, the nearest first."""
        last = bisect.bisect_right(self.scripts, change.upper, key=lambda line: line[0])
        for index in range(last - 1, -1, -1):
            ts, entry = self.scripts[index]
            if _seconds(change.ts - ts) > self.lookback:
                break
            line = _line_naming(str(entry.get("Message", "")), self._names_it)
            said = words.change_text(line, self.name)
            direction = words.change_direction(said)
            if words.compare_directions(direction, change.direction) == "opposite" \
                    or self._spent(("script", index), change, None):
                continue
            tells = words.is_change(said, self._own_words) and (
                direction is not None or change.direction is None)
            yield index, ts, line[:200], tells

    def _plugin_cause(self, change: Change) -> Optional[Dict[str, Any]]:
        """The plugin that logged, near enough, that it did this. One that
        sets several devices logs when it has finished."""
        near = []
        first = bisect.bisect_left(
            self._claims, change.ts - datetime.timedelta(seconds=CLAIM_SECONDS),
            key=lambda claim: claim[0])
        for index, (ts, source, message) in enumerate(self._claims[first:], start=first):
            before = _seconds(change.ts - ts)
            if _seconds(ts - change.upper) > CLAIM_SECONDS:
                break
            line = _line_naming(message, self._names_it)
            if words.compare_directions(words.done_to(line, self.name),
                                        change.direction) == "same" \
                    and not self._spent(("claim", index), change, None):
                near.append((abs(before), before, index, source, line))
        if not near:
            return None
        _, before, index, source, line = min(near)
        self._spend(("claim", index), change)
        cause = {"entity_type": "plugin", "name": source, "plugin_line": line[:200],
                 "seconds_before_event": round(before, 1),
                 "evidence": [f"{source} logged this change"], "confidence": "heuristic"}
        writers = self._writers(line, change)
        if len(writers) == 1 and writers[0].file and writers[0].letters >= TELLING_LETTERS \
                and self._acts(writers[0]):
            # A plugin that runs scripts logs their lines under its own name.
            cause["script"] = writers[0].file
            cause["evidence"].append(f"{writers[0].file} is the only script here that acts on "
                                     f"the device and can write that line")
        return cause

    def _nearby_plugin_line(self, change: Change) -> Optional[Dict[str, Any]]:
        """A line, just before, of a plugin whose settings hold this device."""
        last = bisect.bisect_right(self._plugin_lines, change.upper, key=lambda line: line[0])
        if not last:
            return None
        ts, source, message = self._plugin_lines[last - 1]
        if _seconds(change.ts - ts) > PLUGIN_LINE_SECONDS:
            return None
        why = (f"holds this device in {self._holders[source][0]}" if source in self._holders
               else "names this device")
        return {"plugin": source, "line": message,
                "seconds_before_event": round(_seconds(change.ts - ts), 1),
                "note": f"{source} {why}, and wrote this just before. A hint, not a cause."}

    # ── One change, explained ────────────────────────────────────────────────

    def explain(self, change: Change) -> Dict[str, Any]:
        """The likely cause of one change (or None), and everything else worth
        saying about it. Ask oldest first: a line used once is spent."""
        ranked, bridge = self.rank(change), self._bridge_cause(change)
        at_device = self._made_at_the_device(change) and not (bridge and bridge["_sure"])
        if at_device:
            for c in ranked:
                # A step can keep its own command out of the log, so one that
                # fits and ran a moment before stays.
                if c["_linked"] and "not_the_cause" not in c and not (
                        c["_sure"] and c["seconds_before_event"] <= PROMPT_SECONDS):
                    c["not_the_cause"] = ("Indigo's log has no command to the device before this, "
                                          "only the device's own report")
        linked = [c for c in ranked if c["_linked"] and "not_the_cause" not in c]
        logged = next((c for c in linked if not c["_long_ago"]), None)
        script = self._script_line(change)
        cause = self._device_itself(change) if at_device and logged is None else None
        if cause is None and bridge is not None \
                and not self._goes_before(logged, bridge, change):
            cause = {k: v for k, v in bridge.items() if not k.startswith("_")}
        out: Dict[str, Any] = {}
        claim = self._plugin_cause(change) if cause is None else None
        if claim is not None and logged is not None and not logged["_sure"] \
                and logged["seconds_before_event"] > UNREAD_SCRIPT_SECONDS:
            logged = None               # ran long before, and only may have done it
        if cause is None and logged is not None:
            cause = {k: logged[k] for k in ("entity_type", "id", "name", "score",
                                            "seconds_before_event", "evidence",
                                            "confidence") if k in logged}
            ties = sorted({c["name"] for c in ranked if c is not logged and c["_linked"]
                           and "not_the_cause" not in c
                           and c["_link"] == logged["_link"]
                           and abs(c["seconds_before_event"] - logged["seconds_before_event"]) < 1}
                          - {logged["name"]})
            if ties:
                cause["or_possibly"] = ties
            self._spend(logged["_line"], change, logged["_step"])
            if logged["entity_type"] == "action_group":
                self._name_what_ran_it(cause, ranked)
        sure = False
        if cause is None:
            cause = self._watch_cause(change) or self._clock_cause(change)
            sure = cause is not None and cause.pop("_sure", False)
            if script is not None and script[3] and not sure \
                    and self._writers(script[2], change):
                # Whose script wrote the line says more than whose trigger was
                # due: another may have been due at the same moment.
                cause = self._script_cause(change, script, [], out) or cause
            elif cause is not None and script is not None:
                cause["evidence"].append(f"a script logged: {script[2]}")
                self._spend(("script", script[0]), change)
        if claim is not None and (cause is None or (
                cause["entity_type"] in ("trigger", "schedule") and "score" not in cause
                and "script_line" not in cause and not sure)):
            cause = claim
        possible = [] if cause is not None else self.possible_causes(change)
        if cause is None and script is not None:
            cause = self._script_cause(change, script, possible, out)
        if cause is None:
            possible += [{k: c[k] for k in ("entity_type", "id", "name", "seconds_before_event")}
                         for c in linked if c["_long_ago"]]
        if cause is not None and "script_line" not in cause \
                and (cause is claim
                     or cause["entity_type"] in ("trigger", "schedule", "action_group")) \
                and (cause.get("confidence") or not logged["_sure"]):
            hidden = {p["name"] for p in self.possible_causes(change)} - {cause["name"]}
            also = sorted(hidden | set(cause.get("or_possibly", [])))
            if also:
                cause["or_possibly"] = also[:MAX_POSSIBLE_CAUSES]
        out["likely_cause"] = cause
        if cause is None and possible:
            out["possible_causes"] = possible[:MAX_POSSIBLE_CAUSES]
        chosen = logged["_line"] if logged and cause and cause.get("score") else None
        near = min((c for c in ranked if c["_line"] != chosen),
                   key=lambda c: abs(c["seconds_before_event"]), default=None)
        if near is not None and (cause is None or not cause.get("score")
                                 or abs(near["seconds_before_event"])
                                 < abs(cause["seconds_before_event"])):
            out["nearest_activity"] = {
                "name": near["name"], "entity_type": near["entity_type"],
                "seconds_before_event": near["seconds_before_event"],
                "note": near.get("not_the_cause") or (
                    "it may change the device, but it ran too long before to say that it made "
                    "this change" if near["_long_ago"] else
                    "ran nearby but nothing links it to the device" if self.checked else
                    "ran nearby; its links to the device could not be checked")}
        if cause is None:
            hint = self._nearby_plugin_line(change)
            if hint is not None:
                out["nearby_plugin_line"] = hint
        self._explained.append(change)
        out["candidates"] = [{k: v for k, v in c.items() if not k.startswith("_")}
                             for c in ranked]
        return out

    def _name_what_ran_it(self, cause: Dict[str, Any], ranked: List[Dict[str, Any]]) -> None:
        """An action group is how it was done. The automation that runs that
        group and was logged at the same moment is who did it."""
        group = cause.get("id")
        runs_it = {(c["entity_type"], c["id"]) for c in self.controls
                   if any(a["id"] == group for a in c.get("via_action_groups") or [])}
        near = sorted((abs(gap), c["name"], c) for c in ranked
                      if (c["entity_type"], c.get("id")) in runs_it
                      for gap in [c["seconds_before_event"] - cause["seconds_before_event"]]
                      if abs(gap) <= RUNNER_TIE_SECONDS)
        if not near:
            return
        who = near[0][2]
        through = {"id": group, "name": cause["name"]}
        others = sorted({name for _, name, _ in near} - {who["name"]})
        cause["evidence"].append(f"the log has {who['entity_type'].replace('_', ' ')} "
                                 f"{who['name']}, which runs {cause['name']}, at the same moment")
        cause.update({k: who[k] for k in ("entity_type", "id", "name", "seconds_before_event")},
                     through_action_group=through)
        if others:
            cause["or_possibly"] = sorted({*others, *cause.get("or_possibly", [])}
                                          - {who["name"]})

    @staticmethod
    def _device_itself(change: Change) -> Dict[str, Any]:
        evidence = [f"{change.source} logged the device's own report, and no command to the "
                    f"device in the {REPORT_SECONDS:.0f} seconds before it"]
        how = words.how_it_says(change.line)
        if how:
            evidence.append(f"its report says: {how}")
        return {"entity_type": DEVICE_ITSELF, "name": "the device itself",
                "seconds_before_event": 0.0, "evidence": evidence, "confidence": "heuristic",
                "means": "its own switch or timer, or another controller it listens to"}

    def _script_cause(self, change, script, possible, out) -> Optional[Dict[str, Any]]:
        """What a script's own line says made the change: the script that wrote
        it, and the automation that ran that script, as far as either can be
        told. A line alone is no cause: its writer may only read the device."""
        index, ts, line, tells = script
        writers = self._writers(line, change)
        rivals = self._another_says_so(change, script, writers) if writers else []
        writers = writers + rivals
        before = round(_seconds(change.ts - ts), 1)
        evidence = [f"a script logged this about the device "
                    f"{abs(before)} seconds {'before' if before >= 0 else 'after'} the change"]
        cause: Dict[str, Any] = {"entity_type": "script"}
        if writers:
            runners = [r for writer in writers for r in self._runners_of(writer)]
            telling = max(w.letters for w in writers) >= TELLING_LETTERS
            files = sorted({w.file for w in writers if w.file})
            if len(writers) == 1 and telling and files:
                cause.update(name=os.path.basename(files[0]), script=files[0])
                evidence.append(f"{files[0]} is the only script here that "
                                f"{'acts on the device and ' if self._acts(writers[0]) else ''}"
                                f"can write that line")
            elif len(writers) == 1:
                evidence.append("the line fits a text in "
                                + (files[0] if files else "this automation's own script"))
            else:
                names = files + sorted({self.detail._display_name(w.kind, w.id) + "'s own script"
                                        for w in writers if not w.file})
                evidence.append(f"the line fits a text in {len(writers)} scripts: "
                                f"{', '.join(names[:5])}")
        else:
            fits = {(p["entity_type"], p["id"]) for p in possible}
            runners = [Runner(c["entity_type"], c["id"],
                              tuple({s.offset for s in self._steps(c)}))
                       for c in self.controls
                       if (c["entity_type"], c["id"]) in fits and "script" in str(c["how"])]
            evidence.append("which script wrote it is not known: the line fits the text of none "
                            "that was read")
        if not tells or not (runners or cause.get("name")):
            out["nearby_script_line"] = {
                "script_line": line, "seconds_before_event": before,
                "note": ("a script named the device just before; "
                         + ("its line does not say it changed it" if runners else
                            "nothing hidden from the event log links a script to it"))}
            return None
        self._spend(("script", index), change)
        runners = self._one_each(runners)
        chosen, why = self._who_ran_it(runners, ts)
        if not chosen and len(writers) == 1 and writers[0].kind:
            # Nothing else has that script, so it ran, due or not.
            chosen = [Runner(writers[0].kind, writers[0].id)]
            why = "its own script wrote the line, but it was not due then: a person, a plugin " \
                  "or another script may have run it"
        if not writers:
            why = ""                    # nothing says that one of these wrote it
        cause.update(script_line=line, seconds_before_event=before, evidence=evidence,
                     confidence="heuristic")
        if len(chosen) == 1 and why:
            kind, ident = chosen[0].kind, chosen[0].id
            evidence.append(why)
            if chosen[0].doubt:
                evidence.append(chosen[0].doubt)
            if self._conditions_of(kind, ident):
                evidence.append("it has conditions, and whether they were met then is not known")
            return {**cause, "entity_type": kind, "id": ident,
                    "name": self.detail._display_name(kind, ident)}
        if chosen:
            cause["run_by_one_of"] = sorted({self.detail._display_name(c.kind, c.id)
                                             for c in chosen})
            for runner in [c for c in chosen if c.doubt][:3]:
                evidence.append(f"{self.detail._display_name(runner.kind, runner.id)}: "
                                f"{runner.doubt}")
        elif runners:
            evidence.append(
                ("none of the automations whose script may have done it was due then"
                 if not writers else "the only automation that runs it was not due then"
                 if len(runners) == 1 else
                 f"none of the {len(runners)} automations that run it was due then")
                + "; a person, a plugin or another script may have run it")
        else:
            evidence.append("no automation was found that runs it; a plugin or another script may")
        gaps = self._runners_not_seen()
        if gaps:
            evidence.append(gaps)
        return cause

    def _another_says_so(self, change: Change, script, writers: List[Writer]) -> List[Writer]:
        """The writers of a line of another script that says, at the same
        moment, that it made this change too: nothing tells the two apart."""
        found: List[Writer] = []
        for index, ts, line, tells in self._script_lines(change):
            if _seconds(change.ts - ts) > RUNNER_TIE_SECONDS:
                break
            if index != script[0] and tells:
                others = self._writers(line, change)
                if others and not set(others) & set(writers):
                    found += [w for w in others if w not in found]
        return found

    def _runners_not_seen(self) -> str:
        """Why the list of what runs a script may not be complete, or ""."""
        if self._scripts is None:
            return "the script folders could not be read, so the list may not be complete"
        self._scripts.runs
        missing = [_things(len(self._scripts.unread), "script file"),
                   _things(len(self._scripts.unknown_links), "automation's linked script")]
        missing = [m for m in missing if m]
        return (f"{' and '.join(missing)} could not be read, so the list may not be complete"
                if missing else "")

    def _conditions_of(self, kind: str, ident: int) -> bool:
        record = self.map._record(kind, ident)
        condition = record.get("Condition") if isinstance(record, dict) else None
        return isinstance(condition, dict) and condition.get("Type") not in (None, 0)

    def _writers(self, line: str, change: Change) -> List[Writer]:
        """The scripts that can have written this line and made this change.
        One that acts on the device goes before one that only names it."""
        if self._scripts is None:
            return []
        key = (_STAMP.sub("", line), change.direction, _heading(change), change.topic)
        if key not in self._written_by:
            self._written_by[key] = self._read_writers(line, change)
        return self._written_by[key]

    def _read_writers(self, line: str, change: Change) -> List[Writer]:
        named = {str(c.get("script")) for c in self.controls if c.get("script")}
        found = [w for w in (self._writer(line, change, self._scripts.files[f], file=f)
                             for f in sorted(named) if f in self._scripts.files) if w]
        found += [w for w in (self._writer(line, change, source, kind=kind, id=ident)
                              for kind, ident, source in self._scripts.embedded) if w]
        if not found:
            # One that finds the device some other way, by a variable say.
            found = [w for w in (self._writer(line, change, text, file=f)
                                 for f, text in self._scripts.files.items() if f not in named)
                     if w and w.letters >= TELLING_LETTERS]
        return found

    def _writer(self, line: str, change: Change, source: str, **which) -> Optional[Writer]:
        reading = read_script(source)
        letters = reading.can_log(line) if reading else 0
        if not letters:
            return None
        effect = reading.effect_on(self.device_id, self.name)
        names_it = holds_id(source, self.device_id) or self.name in source
        if names_it and (effect.verdict == READS or not self._agrees(
                Step(effect.direction, None, 0.0), change, 0.0)):
            return None
        return Writer(letters, source, **which)

    def _acts(self, writer: Writer) -> bool:
        reading = read_script(writer.source)
        return reading.effect_on(self.device_id, self.name).verdict == ACTS

    def _runners_of(self, writer: Writer) -> List[Runner]:
        """What runs this script. One whose link names a folder that was not
        searched runs a file of that name, and gives way to one that is sure
        to run this one."""
        if writer.file:
            runs = self._scripts.runs.get(writer.file, [])
            reading = self._scripts.reading(writer.file)
        else:
            runs = [Run(writer.kind, writer.id, "", False, False, False)]
            reading = read_script(writer.source)
        found = []
        for run in runs:
            for kind, ident, route in self._scripts.starts(run.kind, run.id):
                if self._enabled(kind, ident):
                    holders = [(kind, ident)] + [("action_group", g) for g in route]
                    waits = {w + _delay(step) for w in self._waits_through(holders)
                             for step in self._raw_steps(*holders[-1])
                             if self._runs_it(step, writer, run)}
                    found.append((run.elsewhere, Runner(
                        kind, ident, tuple(waits),
                        math.inf if reading is None else reading.pause, run.doubt)))
        sure = [runner for elsewhere, runner in found if not elsewhere]
        return sure or [runner for _, runner in found]

    @staticmethod
    def _runs_it(step: Dict[str, Any], writer: Writer, run: Run) -> bool:
        if step.get("Class") != schema.ACTION_CLASS_SCRIPT:
            return False
        if writer.file is None:
            return not step.get("ScriptUseLink") and step.get("ScriptSource") == writer.source
        return any(os.path.normpath(p).lower() == run.path
                   for p in detail_renderer.files_run_by(step))

    @staticmethod
    def _one_each(runners: List[Runner]) -> List[Runner]:
        """Each automation once, with every way it runs one of the scripts."""
        found: Dict[Tuple[str, int], Runner] = {}
        for r in runners:
            had = found.get((r.kind, r.id))
            # One way whose wait is not known leaves the whole not known.
            found[(r.kind, r.id)] = r if had is None else had._replace(
                waits=tuple({*had.waits, *r.waits}) if had.waits and r.waits else (),
                pause=max(had.pause, r.pause), doubt=had.doubt and r.doubt)
        return list(found.values())

    def _enabled(self, kind: str, ident: int) -> bool:
        live = self.detail._live_enrichment(kind, ident)
        record = self.map._record(kind, ident) or {}
        return live.get("enabled", record.get("Enabled")) is not False

    def _who_ran_it(self, runners: List[Runner], at: datetime.datetime
                    ) -> Tuple[List[Runner], str]:
        """(the automations that can have run a script at this time, why the
        only one is taken for it). One whose condition was met just before
        goes before the rest, and one known not to have been due goes out: an
        empty list when none of them was."""
        due = {r: self._was_due(r, at) for r in runners}
        met = {r: d for r, d in due.items() if isinstance(d, tuple)}
        if met:
            soonest = min(lag for lag, _ in met.values())
            if soonest <= RUNNER_SECONDS:
                near = [r for r, (lag, _) in met.items()
                        if lag <= soonest + RUNNER_TIE_SECONDS]
                return near, met[near[0]][1]
        left = [r for r, d in due.items() if d is not False]
        if len(left) != 1:
            return left, ""
        if left[0] in met:
            return left, met[left[0]][1]
        if len(runners) > 1:
            return left, "nothing else that runs it was due just then"
        return left, (f"it is the only automation that runs {'a file of that name' if left[0].doubt else 'it'}")

    def _was_due(self, runner: Runner, at: datetime.datetime) -> Any:
        """Was this automation due just before `at`, less the time its steps
        wait? (seconds before, how that is known), False when it was not, or
        None when that cannot be told."""
        found = [self._due_before(runner.kind, runner.id, at, wait)
                 for wait in runner.waits or (0.0,)]
        met = [d for d in found if isinstance(d, tuple)]
        if met:
            return min(met)
        # Not seen to be due says little of a script that waits long before it
        # logs, or of a step whose wait is not known.
        long = runner.pause and runner.pause + RUNNER_SECONDS > self.lookback
        return None if None in found or long or not runner.waits else False

    def _due_before(self, kind: str, ident: int, at: datetime.datetime, wait: float) -> Any:
        record = self.map._record(kind, ident)
        if not isinstance(record, dict):
            return None
        began = at - datetime.timedelta(seconds=wait)
        waited = f", and its step waits {wait:g} seconds" if wait else ""
        if not record.get("Stealth"):
            return self._logged_before(kind, record, at, began, waited)
        if kind == "schedule":
            return self._clock_before(record, began, waited)
        if kind != "trigger":
            return None
        if (kind, ident) not in self._due_times:
            self._due_times[(kind, ident)] = self._watches(ident)
        watches = self._due_times[(kind, ident)]
        best, sure = None, bool(watches)
        for watch in watches:
            times = self._watched_times(watch)
            sure = (sure and watch["read"] and watch["device"] not in self._short_histories
                    and began - datetime.timedelta(seconds=self.lookback) >= self.start)
            # Stored history has whole seconds, so the row may be of a moment
            # just after the line's.
            place = bisect.bisect_right(times, began + datetime.timedelta(seconds=1)) - 1
            if place >= 0:
                lag = max(0.0, _seconds(began - times[place]))
                if lag <= self.lookback and (best is None or lag < best[0]):
                    best = (lag, f"it runs that script and fires on {watch['device']}, which "
                                 f"changed {lag + wait:.1f} seconds before the line (SQL Logger "
                                 f"history){waited}")
        # A plugin event may have come with nothing stored of it.
        return best or (False if sure and record.get("Class") in (501, 502) else None)

    def _logged_before(self, kind: str, record: Dict[str, Any], at: datetime.datetime,
                       began: datetime.datetime, waited: str) -> Any:
        """The same for one whose runs are in the event log. A step that waits
        has a line of its own there when it acts."""
        if self.log_unread or self.log_meta.get("truncated"):
            return None
        name, second = str(record.get("Name")), datetime.timedelta(seconds=1)
        for when, due in ((at, True), (began, False)) if waited else ((at, False),):
            lo = bisect.bisect_left(self._automation_times,
                                    when - datetime.timedelta(seconds=self.lookback))
            hi = bisect.bisect_right(self._automation_times, when + second if waited else when)
            for ts, entry in reversed(self.automation[lo:hi]):
                of_kind, named, delayed = automation_of(entry)
                if delayed is due and ((of_kind, named) == (kind, name) or (
                        SOURCE_KINDS[entry["TypeStr"]] == kind
                        and str(entry.get("Message", "")).strip() == name)):
                    lag = max(0.0, _seconds(when - ts))
                    ago = max(0.0, _seconds(at - ts))
                    return lag, (f"it runs that script, and ran {ago:.1f} seconds before the "
                                 f"line{'' if due else waited}")
        read_from = self.start - datetime.timedelta(seconds=self.lookback)
        return False if began - datetime.timedelta(seconds=self.lookback) >= read_from \
            or not waited else None

    def _clock_before(self, record: Dict[str, Any], at: datetime.datetime, waited: str) -> Any:
        """The same for a schedule that runs at a set time of day."""
        clock = _number(record.get("Time"))
        if record.get("TimeType") != 0 or clock is None:
            return None
        midnight = at.replace(hour=0, minute=0, second=0, microsecond=0)
        spread = _number(record.get("RandomizeAmount")) or 0.0
        lag = (_seconds(at - midnight) - clock % 86400 + 43200) % 86400 - 43200
        if not -1 - spread <= lag <= self.lookback + spread:
            return False
        day = detail_renderer.runs_on(record, (at - datetime.timedelta(seconds=lag)).date())
        if not day:
            return day                  # not on that day, or that is not known
        return (max(0.0, lag) if lag > spread else 0.0,
                f"it runs that script, and that was its set time{waited}")

    # ── What was looked at ───────────────────────────────────────────────────

    def _log_notes(self) -> List[str]:
        """The parts of the event log that were not read, when there are any."""
        notes = [self.log_unread or self.log_meta.get("files_note")]
        first = str(self.log_meta.get("scanned_from") or "")
        if self.log_meta.get("span_clamped") and self.start.date().isoformat() < first:
            notes.append(f"The event log was searched from {first} on, the most it is read back, "
                         f"so what ran before that day was not looked for.")
        if self.log_meta.get("stopped_early"):
            notes.append(self.log_meta.get("truncated_note"))
        elif self.log_meta.get("truncated"):
            notes.append(f"The log window held more relevant lines than this tool keeps "
                         f"({self.max_entries}); only the newest were searched, from "
                         f"{self.log_meta.get('oldest_entry')}. explain_device_changes with "
                         f"around_time looks at an earlier time.")
        return [note for note in notes if note]

    def closing_notes(self, unexplained: int, found: int) -> List[str]:
        """What was looked at, what could not be, and what nothing can see."""
        from .device_control_map import _join
        notes = self._log_notes() + self.notes
        if not self.checked:
            notes.append("Indigo's database file could not be read, so no automation could be "
                         "linked to a change: a change with no cause named here may still have "
                         "been made by one.")
        elif unread_warning(self.freshness):
            notes.append(str(unread_warning(self.freshness)))
        if self._short_histories:
            names = _join(sorted(self._short_histories))
            notes.append(f"The SQL Logger history of {names} could not be read all the way "
                         f"back, so a trigger watching it can be matched only against its "
                         f"newest rows.")
        if self._unread_histories:
            names = _join(sorted(self._unread_histories))
            notes.append(f"The SQL Logger history of {names} was read only in part, or not at "
                         f"all, before the time allowed ran out, so a trigger watching it may "
                         f"be missing as a cause. {_ASK_AGAIN}")
        if self.other_lines and self.device_id is not None:
            one = self.other_lines == 1
            notes.append(f"{self.other_lines} other log {'line' if one else 'lines'} naming it "
                         f"{'is' if one else 'are'} not {'a change' if one else 'changes'} "
                         f"(battery, status request, setup, a failed command or another "
                         f"plugin's notice) and {'was' if one else 'were'} left out.")
        if self.unlogged and self.change_source != _HISTORY:
            one = self.unlogged == 1
            notes.append(f"{self.unlogged} of the changes left no line in the event log. "
                         f"{'It comes' if one else 'They come'} from the SQL Logger's record of "
                         f"its states, which is written a moment after the change.")
        elif self.change_source == _HISTORY and found:
            where = ("changes come from the SQL Logger's record of its states, which is "
                     "written a moment after the change.")
            notes.append(f"The {where}" if self.log_unread else
                         f"{self.name}'s plugin does not log its changes by name, so the "
                         f"{where}")
        if unexplained:
            looked = ([] if self.log_unread else
                      ["automation and script lines in the event log"])
            if self.map.history_reader is not None and self.watchers:
                looked.append("the stored history of what hidden triggers watch")
            if self._bridge_log_read:
                looked.append("Claude Bridge's own change log")
            notes.append((f"Where no cause is named, these were looked at: "
                          f"{', '.join(looked)}. " if looked else "")
                         + f"Indigo keeps no record of {UNSEEN}.")
        if self.hidden:
            one = len(self.hidden) == 1
            names = [h["name"] for h in self.hidden]
            listed = ", ".join(names[:10]) + (" and more" if len(names) > 10 else "")
            notes.append(
                f"{len(names)} {'automation that can change' if one else 'automations that can change'} "
                f"{self.name} {'is' if one else 'are'} set to stay out of the event log "
                f"({listed}), so {'its runs leave' if one else 'their runs leave'} no line to "
                f"match. Turn that off in the automation's own dialog to make its runs "
                f"traceable.")
        return notes


def may_have_been(possible: List[Dict[str, Any]], most: int = MAX_POSSIBLE_CAUSES) -> str:
    """The possible causes in words. A hidden one leaves no line in the event
    log; one that is logged is only possible because it ran so long before."""
    parts = []
    for logged, why in ((False, "hidden from the event log"),
                        (True, "which ran well before and may change it")):
        names = [p["name"] for p in possible if ("seconds_before_event" in p) is logged]
        if names:
            more = " or others" if len(names) > most else ""
            parts.append(f"{' or '.join(names[:most])}{more}, {why}")
    return ", or ".join(parts)


def automation_of(entry: Dict[str, Any]) -> Tuple[Optional[str], str, bool]:
    """(kind, name, is it a delayed step) from an automation's log line. A
    delayed step is logged by the scheduler whatever queued it, as
    'trigger "Name" (delayed action)', so the words name the real kind."""
    message = str(entry.get("Message", ""))
    kind = SOURCE_KINDS.get(str(entry.get("TypeStr")))
    quoted = re.match(r'\s*(trigger|schedule|action group)\s+"', message, re.IGNORECASE)
    if quoted:
        kind = quoted.group(1).lower().replace(" ", "_")
    name = re.search(r'"([^"]+)"', message)
    return (kind, name.group(1) if name else message.strip(),
            "(delayed action)" in message.lower())


def log_file_missing(day: datetime.date) -> Optional[str]:
    """A sentence when there is no event log file for a day, else None."""
    from ..log_query import log_query_handler
    try:
        path = os.path.join(log_query_handler._log_root(), f"{day.isoformat()} Events.txt")
        return None if os.path.exists(path) else f"There is no event log file for {day}."
    except Exception:
        return None
