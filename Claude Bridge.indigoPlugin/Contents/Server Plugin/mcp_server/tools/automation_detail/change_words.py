#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    change_words.py
# Description: What a line of the event log, or a row of stored history, says
#              about a device: is it a change at all, which way did it go, and
#              does it match the word the caller asked for. Pure functions, used
#              by the one engine behind explain_device_changes.
# Author:      CliveS & Claude Opus 5.6
# Date:        22-12-2026
# Version:     1.0

import datetime
import math
import re
from functools import lru_cache
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

UNKNOWN_BEFORE = "from an earlier value that is not known"

# Whole lines that name a device without changing it: polls, raw traffic,
# wake-ups, and commands that failed.
_NOT_A_CHANGE = re.compile(
    r"\bstatus\s+request\b|\brequest(?:s|ed|ing)?\s+status\b|\braw\b|\bwak(?:e|es|ing|eup)\b"
    r"|\b(?:added|removed|renamed|created|deleted)\b|\bno ack\b|\bfail(?:s|ed|ure)?\b"
    r"|\btimed[\s-]?out\b|\b(?:on|off)[\s-]+(?:time[\s-]?out|request)\b"
    r"|\bun(?:able|reachable)\b|\bcould(?: no|n')t\b|\bcan(?:no|')t\b"
    r"|\b(?:did|does|was|is|has) not\b|\bnot responding\b|\berror\b",
    re.IGNORECASE)

# These say the same when they are what the line is about ("configuration
# parameter 5 is on"), but not when they come after the change they go with:
# "turned off after timeout", "on (requested by app)".
_ASIDE = re.compile(r"\brequest(?:s|ed|ing)?\b|\bconfig\w*\b|\bparameters?\b"
                    r"|\btime[\s-]?outs?\b|\bretry\w*\b", re.IGNORECASE)

# Readings that ride along on a line. Only their own clause goes, so
# "status update is on, battery level 84%" is still a change.
_READING = re.compile(
    r"\b(?:battery|signal|rssi|lqi|link ?quality|illuminance|luminance|lux|humidity|uv"
    r"|energy|voltage|watts?|current(?!\s+(?:state|status|mode|level|position))|temperature(?!\s+set ?point)|power(?!\s+(?:is\s+)?(?:on|off)\b))"
    r"\b[^,;]*", re.IGNORECASE)

# "on" is also a preposition ("listening on port 80"), so it counts only after
# a word that sets or reports a state, or where the clause ends.
_ON = re.compile(
    r"\b(?:is|now|sent|received|turn(?:ed|s|ing)?|switch(?:ed|es|ing)?|toggled|set|to|state|status"
    r"|power|went|came|update|confirmed)\W+on\b(?![-\s]*line\b)"
    r"|^\W*on\b(?![-\s]*line\b)|\bon\W*(?:$|[,;(]|at\s+\d)", re.IGNORECASE)
_OFF = re.compile(r"\boff\b(?![-\s]*line\b)", re.IGNORECASE)
_OPEN = re.compile(r"\bopen(?:s|ed|ing)?\b", re.IGNORECASE)
_CLOSED = re.compile(r"\bclos(?:e|es|ed|ing)\b", re.IGNORECASE)
_LOCKED = re.compile(r"\block(?:s|ed|ing)?\b", re.IGNORECASE)
_UNLOCKED = re.compile(r"\bunlock(?:s|ed|ing)?\b", re.IGNORECASE)
_LEVEL = re.compile(r"\b(?:brightness|level|dimmed|dim|brighten(?:ed)?|position|speed|volume)\b"
                    r"[^\d,;]{0,20}(\d+(?:\.\d+)?)", re.IGNORECASE)
# Indigo's own interfaces write "sent" for what goes out to a device and
# "received" for what the device reports.
_COMMAND = re.compile(r"\s*sent\b(?!.*\b(?:status|energy|battery) request\b)", re.IGNORECASE)
_REPORT = re.compile(r"\s*received\b", re.IGNORECASE)
_HOW = re.compile(r"\(((?:[^()]|\([^()]*\))+)\)\s*$")
# "set to 50%" and "-> 50%", but not "is at 84% charge".
_PERCENT = re.compile(r"(?:\b(?:set|sent|is|to|now|at)\b|->|=>|\u2192)[^\d,;]{0,20}(\d+(?:\.\d+)?)\s?%"
                      r"(?!\s*(?:charg|batter|humid|rh\b|full\b|signal))", re.IGNORECASE)
_NAMED_SPEED = re.compile(r"\bspeed\b[^\d,;]{0,20}\b(?:off|low|med(?:ium)?|high|max(?:imum)?"
                          r"|min(?:imum)?|auto)\b", re.IGNORECASE)
# "mode is heat (requested by app)"
_SET_TO = re.compile(r"(?:\bset ?points?|mode)\s+(?:is|to|now)\s+\w", re.IGNORECASE)
_ARMED = re.compile(r"\barm(?:ed|ing)\b", re.IGNORECASE)
_DISARMED = re.compile(r"\bdisarm(?:s|ed|ing)?\b", re.IGNORECASE)
_TOGGLED = re.compile(r"\btoggl(?:e|es|ed|ing)\b", re.IGNORECASE)
_COLOUR = re.compile(r"\bcolou?rs?\b[^,;]*\d", re.IGNORECASE)
_SETPOINT = re.compile(r"set ?points?", re.IGNORECASE)      # and setpointHeat
_MODE = re.compile(r"mode\b", re.IGNORECASE)

_STAMP = re.compile(r"^\s*\[[\d:.\s-]+\]\s*")
# The value before: "from on to off", "is closed, was opening", "off (was on)",
# "was on, now off". "was" is the news itself where it follows no new value
# ("was opened"), or goes with a doing word ("motion seen, was turned on").
_FROM = re.compile(r"\bfrom\s+\S+\s+to\b", re.IGNORECASE)
_WAS = re.compile(r"(?<=[\w%\"'])\s*(?:[,;]|\()\s*was\s+(?!(?:turned|switched|opened|set|dimmed)\b)"
                  r"[^,;)]*\)?|\bwas\s+\w+,?\s+(?:and\s+)?(?=(?:is|now)\b)", re.IGNORECASE)

_DIRECTIONS = (("off", _OFF), ("on", _ON), ("open", _OPEN), ("closed", _CLOSED),
               ("unlocked", _UNLOCKED), ("locked", _LOCKED),
               ("disarmed", _DISARMED), ("armed", _ARMED))
_OPPOSITES = {frozenset(p) for p in (
    ("on", "off"), ("open", "closed"), ("locked", "unlocked"), ("armed", "disarmed"),
    # A lock switched as a relay: on is locked.
    ("on", "unlocked"), ("off", "locked"))}


def _news(what: Optional[str]) -> str:
    """The words with the value from before taken out."""
    return _WAS.sub("", _FROM.sub(" to ", what or ""))


def is_change(what: str, own_values: Iterable[str] = ()) -> bool:
    """Do these words, the device's name taken out, say that the device
    changed? own_values are the words this device uses for its own state."""
    if _NOT_A_CHANGE.search(what or ""):
        return False
    text = _news(_READING.sub(" ", what or ""))
    clear = [m.start() for p in [*(p for _, p in _DIRECTIONS), _LEVEL, _PERCENT, _NAMED_SPEED,
                         _SET_TO]
             for m in [p.search(text)] if m]
    aside = _ASIDE.search(text)
    if aside:
        return bool(clear) and min(clear) < aside.start()
    if clear or change_topic(text) or _COLOUR.search(text) or _TOGGLED.search(text):
        return True
    return any(re.search(r"(?<!\w)" + re.escape(v) + r"(?!\w)", text, re.IGNORECASE)
               for v in own_values if v)


def change_direction(what: str) -> Optional[str]:
    """'on', 'off', 'open', 'closed', 'locked', 'unlocked', 'armed' or
    'disarmed' for a change's own words, whichever is said first, or None when
    they say none of them. Brightness 0 is off, and any other is on."""
    text = _news(what)
    found = [(m.start(), word) for word, pattern in _DIRECTIONS
             for m in [pattern.search(text)] if m]
    if found:
        return min(found)[1]
    level = _level_in(text)
    if level:
        return "off" if float(level.group(1)) == 0 else "on"
    return None


@lru_cache(maxsize=4096)
def change_level(what: str) -> Optional[float]:
    """The brightness, in percent, that a change's own words give, or None."""
    found = _level_in(_news(_READING.sub(" ", what)))
    return float(found.group(1)) if found else None


_LEVEL_BEFORE = re.compile(r", was (\d+(?:\.\d+)?)%")


def level_before(what: str) -> Optional[float]:
    """The brightness it had before, when the words say so: a light that was
    turned on came from 0."""
    found = _LEVEL_BEFORE.search(what or "")
    if found:
        return float(found.group(1))
    return 0.0 if (what or "").startswith("turned on") and UNKNOWN_BEFORE not in what else None


def _level_in(text: str) -> Optional[re.Match]:
    return (re.search(r"\b(?:brightness|level)\b[^\d,;]{0,20}(\d+(?:\.\d+)?)", text,
                      re.IGNORECASE) or _PERCENT.search(text))


def change_topic(what: str) -> Optional[str]:
    """'setpoint' or 'mode' for a thermostat's words, else None."""
    if _SETPOINT.search(what or ""):
        return "setpoint"
    if _MODE.search(what or ""):
        return "mode"
    return None


# What a plugin says when it did something, and when it only tells how things are.
_DID = r"\b(?:turn|switch|toggl|dimm|brighten|clos|open|lock|unlock)(?:ed|ing|s|es)\b"
_DOING = re.compile(_DID + r"|\b(?:applied|commanded)\b|->|=>|\u2192", re.IGNORECASE)
# "Set" and "sent" say so only of what they are aimed at: "set Hall Light to
# off", "sent off to Hall Light", "Hall Light set to off".
_AIMED_AT_IT = re.compile(r"\b(?:sent|sending|set|setting)\s+(?:(?:an?|the|on|off|open|closed?"
                          r"|lock|unlock|command|to)\s+)*[\"']?$", re.IGNORECASE)
_SET_TO_IT = re.compile(r"[\"']?\s+set\s+to\b", re.IGNORECASE)
# A line about a message passes the news on, and its writer changed nothing.
_A_MESSAGE = re.compile(r"\b(?:notif(?:y|ied|ications?)|messages?|e-?mail(?:s|ed)?"
                        r"|announce(?:d|ments?)?|webhooks?)\b", re.IGNORECASE)
_PASSED_ON = re.compile(r"\b(?:sent|sending|told|tell(?:s|ing)?|said|say(?:s|ing)?|spoke|speaking"
                        r"|post(?:ed|ing)?|log(?:s|ged|ging)?|push(?:ed|over)?|alert(?:s|ed)?"
                        r"|text(?:s|ed)?|sms|get|put|https?|reports?|reported)\b", re.IGNORECASE)
_TELLING = re.compile(r"\b(?:is|are|was|were|has been|already|still|unchanged|skipped|ignored"
                      r"|reports?|reported|reads?|if|when|will|would|should|because|after|since"
                      r"|until|unless|waiting|saw|seen)\b", re.IGNORECASE)


def done_to(line: str, name: str) -> Optional[str]:
    """The way a line says its writer switched this device, or None when it
    does not. "Day state: Hall Light -> off, Porch Light -> on" says a thing
    of each; "Turned off Hall Light and Porch Light" says one of both.
    "Notification sent: Hall Light turned off" only passes the news on."""
    line = _STAMP.sub("", line)
    found = re.search(r"(?<!\w)" + re.escape(name) + r"(?!\w)", line, re.IGNORECASE)
    if not found:
        return None
    before, after = line[:found.start()], line[found.end():]
    head = re.split(r"[;:]", before)[:-1]
    if _A_MESSAGE.search(f"{before} {after}") or _PASSED_ON.search(" ".join(head)) \
            or _in_a_quote(before, after):
        return None
    aimed = _AIMED_AT_IT.search(before)
    if aimed and re.match(r"\W*" + _DID, after, re.IGNORECASE):
        return None             # "sent Hall Light turned off to the phone"
    aimed = aimed or _SET_TO_IT.match(after)
    after = re.split(r"[,;:.(]|\band\b", after, maxsplit=1)[0]
    lead = re.split(r"[;:.]", before)[-1]
    own = re.split(r",|\band\b", lead)[-1]
    for text in (f"{own} {after}", lead):
        if _TELLING.search(text) or _NOT_A_CHANGE.search(text):
            return None
        way = change_direction(text) if aimed or _DOING.search(text) else None
        if way:
            return way
        if after.strip(" \"'"):
            return None
    return None


def _in_a_quote(before: str, after: str) -> bool:
    """Is the name one word of a longer text in quotes: a message quoted?"""
    for first, last in ('""', "''", "\u201c\u201d", "\u2018\u2019"):
        opened = (before.count(first) % 2 if first == last else
                  before.count(first) > before.count(last))
        if opened and last in after and not (before.endswith(first) and after.startswith(last)):
            return True
    return False


def compare_directions(one: Optional[str], other: Optional[str]) -> str:
    """'same', 'opposite', or 'unknown' when they cannot be compared: a relay
    switched on may well be what closes a door."""
    if one is None or other is None:
        return "unknown"
    if one == other or {one, other} in ({"on", "locked"}, {"off", "unlocked"}):
        return "same"
    return "opposite" if frozenset((one, other)) in _OPPOSITES else "unknown"


def same_report(one: str, other: str) -> bool:
    """Do two changes the same way say the same thing? "sent on" and "is on at
    30%" may, a level of 30 and then of 60 do not."""
    numbers = [re.findall(r"\d+(?:\.\d+)?", _news(text))
               for text in (one, other)]
    return not (numbers[0] and numbers[1]) or float(numbers[0][0]) == float(numbers[1][0])


def word_direction(text: str) -> Optional[str]:
    """'on' or 'off' from the words of a name, or None when they say both
    equally or neither. A name is a hint, never proof of what a thing does."""
    lower = (text or "").lower().replace("_", " ")     # Kitchen_Lights_On.py
    on = len(re.findall(r"\bon\b", lower))
    off = len(re.findall(r"\boff\b", lower))
    if on > off:
        return "on"
    if off > on:
        return "off"
    return None


# Calls that switch one way, and those that can go either way or whose effect
# is in another place.
_CODE_WAYS = (("on", re.compile(r"\bturnOn\b")), ("off", re.compile(r"\bturnOff\b")),
              ("locked", re.compile(r"\bdevice\.lock\b")),
              ("unlocked", re.compile(r"\bdevice\.unlock\b")))
_CODE_LEVEL = re.compile(r"\bsetBrightness\b(?:\s*\([^,()]*,\s*(?:value\s*=\s*)?(\d+)\s*[,)])?")
_CODE_EITHER = re.compile(
    r"\btoggle\b|\bbrighten\b|\bdim\b|\bduration\s*=|\bexecuteAction\b|\bactionGroup\.execute\b"
    r"|\bpublish\b|\brequests\.|\burlopen\b|\bsubprocess\b|\bos\.system\b|\bexec\(|\brunpy\b"
    r"|\bgetattr\(")


def code_direction(source: str) -> Optional[str]:
    """What Python that names a device can do to it: 'on', 'off', 'locked' or
    'unlocked' when it only ever goes that way, 'either' when it can go both
    ways or what it calls cannot be seen from here, and None when nothing in
    it was seen to change a device at all."""
    code = re.sub(r"(?m)^\s*#.*$", "", source or "")
    ways = {way for way, pattern in _CODE_WAYS if pattern.search(code)}
    for level in _CODE_LEVEL.finditer(code):
        ways.add("either" if level.group(1) is None else "on" if int(level.group(1)) else "off")
    if _CODE_EITHER.search(code):
        ways.add("either")
    if not ways:
        return None
    return ways.pop() if len(ways) == 1 else "either"


def matches_wanted(what: str, wanted: str, hide: Optional[Callable[[str], str]] = None) -> bool:
    """Does a change match the caller's `contains`? A short word such as 'on'
    is matched whole, since it is inside 'confirmed'; a longer one may be part
    of a word ('bright'), save where that makes it the opposite. The value
    from before is not looked in. `hide` blanks what this caller may not see
    (text_filter.hider), so a guess at a hidden value matches nothing."""
    if not wanted:
        return True
    news = _news(hide(what) if hide else what)
    if (len(wanted) <= 3 and wanted.isalpha()) or wanted.lower() in ("locked", "armed"):
        return bool(re.search(rf"\b{re.escape(wanted)}\b", news, re.IGNORECASE))
    return wanted.lower() in news.lower()


def change_text(message: str, needle: str) -> str:
    """What the line says happened, with the source's own words: the text
    either side of the device name, trimmed."""
    lower = message.lower()
    at = lower.find(needle.lower())
    if at < 0:
        return message.strip()
    before = _STAMP.sub("", message[:at]).strip()
    after = message[at + len(needle):].strip()
    return " ".join(part for part in (before, after) if part) or message.strip()


# ── Stored history ───────────────────────────────────────────────────────────

def as_on(value: Any) -> Optional[bool]:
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


def parse_rows(rows: Optional[Iterable[Dict[str, Any]]]
               ) -> List[Tuple[datetime.datetime, Dict[str, Any]]]:
    """(time, row), oldest first. A row whose time cannot be read is left out.
    Times are whole seconds, so rows of one second go by their id."""
    parsed = []
    for row in rows or []:
        try:
            ts = datetime.datetime.strptime(str(row.get("ts"))[:19], "%Y-%m-%d %H:%M:%S")
        except (AttributeError, TypeError, ValueError):
            continue
        parsed.append((ts, row))
    parsed.sort(key=lambda p: (p[0], p[1].get("id") or 0))
    return parsed


def _number_text(value: Any) -> str:
    try:
        return f"{float(value):g}"
    except (TypeError, ValueError, OverflowError):
        return str(value)


def _as_level(value: Any) -> Any:
    """A stored level, or None for a blank and for what is no number at all."""
    try:
        return value if math.isfinite(float(value)) else None
    except (TypeError, ValueError, OverflowError):
        return None


def history_changes(rows: Iterable[Dict[str, Any]], before: Optional[Dict[str, Any]] = None
                    ) -> List[Tuple[datetime.datetime, str]]:
    """Turn sparse SQL Logger rows (a value only where it changed, else null)
    into (time, what) changes of on/off and brightness. `before` holds the
    value each column had before the oldest row. Without it the first value is
    still a change, since the logger writes a row only when a state changes,
    and it says its earlier value is not known. A brightness that comes with
    an on or an off is folded into it."""
    before = before or {}
    last_on = as_on(before.get("onoffstate"))
    last_level = _as_level(before.get("brightnesslevel"))
    changes: List[Tuple[datetime.datetime, str]] = []
    for ts, row in parse_rows(rows):
        on = as_on(row.get("onoffstate"))
        level = _as_level(row.get("brightnesslevel"))
        what = None
        if on is not None and on != last_on:
            what = "turned on" if on else "turned off"
            if on and level is not None and as_on(level) is not False:
                what += f" at {_number_text(level)}%"
            if last_on is None:
                what += f", {UNKNOWN_BEFORE}"
        if on is not None:
            last_on = on
        if level is not None:
            if what is None and _number_text(level) != _number_text(last_level):
                what = f"brightness {_number_text(level)}%"
                what += (f", {UNKNOWN_BEFORE}" if last_level is None else
                         f", was {_number_text(last_level)}%")
            last_level = level
        if what:
            changes.append((ts, what))
    return changes


# A true/false state is put in words, since "locked is now false" says the
# opposite of what it means to anything that looks for the word "locked".
_FLAGS = ((re.compile(r"(?:is)?locked|lock(?:state|status)"), "locked", "unlocked"),
          (re.compile(r"(?:is)?open"), "open", "closed"),
          (re.compile(r"(?:is)?armed"), "armed", "disarmed"))


def _state_words(column: str, value: Any) -> Optional[str]:
    """A true/false state's value in words, or None for any other state."""
    plain, on = column.lower().replace("_", ""), as_on(value)
    if isinstance(value, (int, float)) and value not in (0, 1):
        return None         # a code of the device's own, not true or false
    for pattern, yes, no in _FLAGS:
        if on is not None and pattern.fullmatch(plain):
            return yes if on else no
    return None


def state_changes(rows: Iterable[Dict[str, Any]], labels: Dict[str, str],
                  before: Optional[Dict[str, Any]] = None
                  ) -> List[Tuple[datetime.datetime, str, Optional[str]]]:
    """The same for a device with no on/off state: each value change of the
    named columns as (time, words, direction): "doorState is now open, was
    opening". The direction is the value's own. A state's name is not one."""
    last = {c: v for c, v in (before or {}).items() if v not in (None, "")}
    changes: List[Tuple[datetime.datetime, str, Optional[str]]] = []
    for ts, row in parse_rows(rows):
        for column, label in labels.items():
            value = row.get(column)
            if value in (None, "") or str(value) == str(last.get(column)) \
                    or (_A_READING.fullmatch(str(value)) and not _is_telling(column)):
                continue
            told, old = _state_words(column, value), last.get(column)
            was = UNKNOWN_BEFORE if old is None else f"was {_state_words(column, old) or old}"
            what = f"now {told}, {was}" if told else f"{label} is now {value}, {was}"
            changes.append((ts, what, told or change_direction(str(value))))
            last[column] = value
    return changes


# States that say what a device is doing, for one with no on/off state. A
# temperature or a power reading is not a change anybody asks the cause of.
_TELLING_STATE = re.compile(
    r"(?:door|lock|gate|garage|cover|blind|valve|alarm|arm(?:ed)?|panel|play|machine|cycle"
    r"|hvac|fan|zone|system|operating|operation|current)*(?:state|status|mode)"
    r"|(?:is)?(?:locked|open|armed)|(?:heat|cool)?setpoint(?:heat|cool)?")


# "21.5", or "21.5, 19.0" from a thermostat with two sensors.
_A_READING = re.compile(r"\s*-?\d+(?:\.\d+)?\s*(?:[,;]\s*-?\d+(?:\.\d+)?\s*)*")


def _is_telling(column: str) -> bool:
    return bool(_TELLING_STATE.fullmatch(column.lower().replace("_", "")))


def telling_columns(columns: Iterable[Dict[str, Any]], display_state: Optional[str]) -> List[str]:
    """Which of a history table's columns to read for a device with no on/off
    state: its display state unless that is a plain reading, and the
    well-known ones. A list state is stored once more per option
    (doorstate_open); those never match."""
    display = (display_state or "").lower().replace(".", "_")
    chosen = []
    for column in columns or []:
        name, kind = str(column.get("name") or ""), column.get("kind")
        if _is_telling(name) or (name.lower() == display and kind != "number"):
            chosen.append(name)
    return chosen


def is_command(message: str) -> bool:
    """Is this line of one of Indigo's interfaces a command it sent? A request
    for the device's state is not one."""
    return bool(_COMMAND.match(message))


def is_report(message: str) -> bool:
    """Is it what a device reported?"""
    return bool(_REPORT.match(message))


def how_it_says(message: str) -> Optional[str]:
    """What a report ends with in brackets, "manually" or "via timer"."""
    found = _HOW.search(message or "")
    return found.group(1).strip() if found else None


_ITS_LEVEL = re.compile(r"(?<= at )\d+(?:\.\d+)?(?=%)|(?<=^brightness )\d+(?:\.\d+)?(?=%)")


def settled_at(what: str, later: str) -> str:
    """The words of a change with the level that a report just after it gave."""
    level = _ITS_LEVEL.search(later)
    if level is None:
        return what
    if what == "turned on":
        return f"{what} at {level.group()}%"
    return _ITS_LEVEL.sub(level.group(), what, count=1)


_BETWEEN_RE = re.compile(r"^\s*(\d{1,2}):(\d{2})\s*-\s*(\d{1,2}):(\d{2})\s*$")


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
