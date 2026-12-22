"""
Renderers that turn raw .indiDb automation records into readable structures.

Pure functions over decoded record dicts — no indigo import, so the whole
module unit-tests standalone. Name resolution comes in as a callable
(kind, id) -> Optional[str] supplied by the handler.
"""

import base64
import datetime
import re
from typing import Any, Callable, Dict, List, Optional

from ...adapters.indidb import schema
from ...common.device_props import (is_secret_state_name, mask_tree, redact_action_props,
                                    shown_state_value, shown_variable_value)

NameLookup = Callable[[str, int], Optional[str]]

# Unset sentinel for TimeStartCap/TimeEndCap and condition end times.
_UNSET_SENTINELS = {4294967295, 18446744073709551615}

# Printable POSIX path ending in a script extension, for ScriptLink2 decode.
# The path in a script link: ASCII or UTF-8 letters, up to an extension that
# ends a name (not the ".sh" of a folder called my.shows).
_LINK_PATH_RE = re.compile(rb"/(?:[ -~]|[\xc2-\xf4][\x80-\xbf]{1,3}){3,300}?"
                           rb"\.(?:py|scpt|applescript|sh)(?![0-9A-Za-z_./-])")
# For a link with something else straight after the path.
_LINK_ANY_RE = re.compile(rb"/[ -~]{3,300}?\.(?:py|scpt|applescript|sh)")


def _named(name_lookup: NameLookup, kind: str, entity_id: Any) -> Dict[str, Any]:
    """{'id': N, 'name': ...} with name resolved best-effort."""
    entry: Dict[str, Any] = {"id": entity_id}
    if isinstance(entity_id, int):
        name = name_lookup(kind, entity_id)
        entry["name"] = name if name is not None else f"<unknown {kind} {entity_id}>"
    return entry


def _plugin_config(meta: Dict[str, Any], plugin_id: Any, xml_name: str) -> Any:
    """A plugin step's or event's own settings, with credentials masked. The
    record keeps them by plugin id; when this plugin's are not there, all of
    them are shown, each masked by its own plugin's fields."""
    if plugin_id and plugin_id in meta:
        return redact_action_props(meta[plugin_id], str(plugin_id), xml_name)
    return {key: redact_action_props(props, str(key), xml_name) if isinstance(props, dict)
            else redact_action_props({key: props})[key] for key, props in meta.items()}


def _time_of_day(seconds: Any) -> Optional[str]:
    """A time window's start or end as HH:MM, or the number itself when it is
    not a time of day, so that it does not read as unset."""
    said = schema.seconds_to_hhmm(seconds)
    if said is None and seconds is not None:
        return f"not decoded (the file holds {seconds})"
    return said


def decode_script_link(link_b64: Any) -> Optional[str]:
    """
    Best-effort path extraction from a ScriptLink2 value (base64 macOS
    bookmark blob). The embedded sandbox-extension string carries the full
    POSIX path in printable ASCII — regex it out. None if undecodable.
    """
    if not isinstance(link_b64, str) or not link_b64:
        return None
    try:
        blob = base64.b64decode(link_b64, validate=False)
    except Exception:
        return None
    # The sandbox-extension copy is the longest, most complete occurrence.
    for match in sorted(_LINK_PATH_RE.findall(blob) or _LINK_ANY_RE.findall(blob),
                        key=len, reverse=True):
        try:
            return match.decode("utf-8")
        except UnicodeDecodeError:
            continue
    return None


# A quoted name ending in .py, in a script that runs what it opens.
_PY_NAME_RE  = re.compile(r"""["']([^"'\n]*\.py)["']""")
_RUNS_ONE_RE = re.compile(r"\b(?:exec|execfile|runpy|run_path|subprocess|popen|os\.system|"
                          r"spec_from_file_location)\b", re.IGNORECASE)


def files_run_by(step: Dict[str, Any]) -> List[str]:
    """The .py files a script step runs: the linked one, or those its embedded
    script opens and runs itself, as exec(open(".../X.py").read()) does. The
    second is found by reading the text, so it is a likelihood."""
    if step.get("ScriptUseLink"):
        path = decode_script_link(step.get("ScriptLink2"))
        return [path] if path else []
    source = step.get("ScriptSource")
    if not isinstance(source, str):
        return []
    code = "\n".join(line for line in source.splitlines() if not line.lstrip().startswith("#"))
    return list(dict.fromkeys(_PY_NAME_RE.findall(code))) if _RUNS_ONE_RE.search(code) else []


# ── Embedded scripts ──────────────────────────────────────────────────────────

# Ceiling on how much embedded source one rendered script may carry. An action
# group can hold hundreds of lines, and get_automation renders every
# step, so an uncapped renderer can hand back more text than the question was
# worth — a context bill the caller never agreed to. Truncation is always
# SIGNALLED, never silent: a script cut off without saying so reads as a
# complete one that simply ends early, which is a worse answer than no source.
MAX_SCRIPT_CHARS = 4000


def render_embedded_script(
    source: Any, script_type: Any, include_scripts: bool
) -> Dict[str, Any]:
    """Render one embedded script body.

    Shared by action steps and scripted conditions. They store the same two
    keys (ScriptSource + ScriptType) and used to be rendered by one branch
    only, which is how condition scripts came to be invisible.
    """
    text = source if isinstance(source, str) else ""
    script: Dict[str, Any] = {
        "kind":     "embedded",
        "language": schema.label(schema.SCRIPT_TYPES, script_type,
                                 prefix="ScriptType"),
        "lines":    text.count("\n") + 1 if text else 0,
        "chars":    len(text),
    }
    if not text:
        return script

    if include_scripts:
        if len(text) > MAX_SCRIPT_CHARS:
            script["source"]    = text[:MAX_SCRIPT_CHARS]
            script["truncated"] = True
            script["note"] = (
                f"source truncated at {MAX_SCRIPT_CHARS} of {len(text)} characters"
            )
        else:
            script["source"]    = text
            script["truncated"] = False
    else:
        # A line count alone does not say what the script DOES. The opening
        # line usually does, and costs almost nothing.
        script["first_line"] = text.splitlines()[0].strip()[:200]
    return script


# ── Conditions ────────────────────────────────────────────────────────────────

# The VarState and DevComp codes that compare with a value (equal, not equal,
# greater, less). With these an empty value or a 0 means something.
_COMPARING_CONDITIONS = frozenset({2, 3, 4, 5})


def _compares(record: Dict[str, Any], change: str, comparing: Any, known: Any, value: str) -> bool:
    """Is the value beside a condition's or a trigger's code one it compares
    with? With a code that is not known it may be."""
    code = record.get(change)
    return code in comparing or (code not in known and bool(record.get(value)))


def render_condition(
    condition: Any, name_lookup: NameLookup, include_scripts: bool = True
) -> Dict[str, Any]:
    """Decode one Condition dict (recursing into compounds)."""
    if not isinstance(condition, dict) or "Type" not in condition:
        return {"type": "always"}
    cond_type = condition.get("Type")

    # A SCRIPTED condition keeps its Python in the Condition dict itself.
    # Detected by the PRESENCE of ScriptSource rather than by the Type code:
    # no first-party source documents that code and this install has never
    # held one to measure, so a presence test is right whatever it turns out
    # to be. The raw code is carried in the label either way. Type 100 is
    # excluded so a compound can never lose its nested list to this branch.
    script_source = condition.get("ScriptSource")
    if (cond_type != 100 and isinstance(script_source, str) and script_source):
        return {
            "type":   f"scripted condition (type {cond_type})",
            "script": render_embedded_script(script_source,
                                             condition.get("ScriptType"),
                                             include_scripts),
        }

    rendered: Dict[str, Any] = {
        "type": schema.label(schema.CONDITION_TYPES, cond_type, prefix="type"),
    }

    if cond_type == 3:
        rendered["variable"] = _named(name_lookup, "variable", condition.get("VarID"))
        rendered["comparison"] = schema.label(schema.VAR_STATE_CODES,
                                              condition.get("VarState"))
        if _compares(condition, "VarState", _COMPARING_CONDITIONS,
                     schema.VAR_STATE_CODES, "VarValue"):
            rendered["value"] = shown_variable_value(rendered["variable"].get("name"),
                                                     condition.get("VarValue", ""))
        var2 = condition.get("VarID2")
        if isinstance(var2, int) and var2 > 0:
            rendered["compare_to_variable"] = _named(name_lookup, "variable", var2)
    elif cond_type == 5:
        start = condition.get("StartTimeDate")
        end = condition.get("EndTimeDate")
        rendered["start"] = _time_of_day(start)
        rendered["end"] = None if end in _UNSET_SENTINELS else _time_of_day(end)
        rendered["operator"] = schema.label(schema.TIME_DATE_OPERATORS,
                                            condition.get("TimeDateCompareOperator"))
    elif cond_type == 7:
        rendered["device"] = _named(name_lookup, "device", condition.get("DevID"))
        if condition.get("DevState"):
            rendered["state"] = condition["DevState"]
        rendered["comparison"] = schema.label(schema.DEV_COMP_CODES,
                                              condition.get("DevComp"))
        if _compares(condition, "DevComp", _COMPARING_CONDITIONS,
                     schema.DEV_COMP_CODES, "DevValue"):
            rendered["value"] = shown_state_value(condition.get("DevState"),
                                                  condition.get("DevValue", ""))
    elif cond_type == 100:
        condition_list = condition.get("ConditionList") or {}
        rendered["logic"] = schema.label(schema.CONDITION_LOGIC,
                                         condition_list.get("Logic"))
        rendered["conditions"] = [
            render_condition(item, name_lookup, include_scripts)
            for item in (condition_list.get("Conditions") or [])
            if isinstance(item, dict)
        ]
    return rendered


# ── Action steps ──────────────────────────────────────────────────────────────

def render_action_steps(
    steps: Any,
    name_lookup: NameLookup,
    include_scripts: bool = True,
) -> List[Dict[str, Any]]:
    """Decode an ActionSteps vector into readable step dicts, in order."""
    rendered: List[Dict[str, Any]] = []
    if not isinstance(steps, list):
        return rendered

    for position, step in enumerate(steps, start=1):
        if not isinstance(step, dict):
            continue
        step_class = step.get("Class")
        entry: Dict[str, Any] = {
            "step": position,
            "type": schema.action_class_label(step_class),
        }
        if step.get("DelayAction"):
            entry["delay_seconds"] = step.get("DelayAmount")
            if step.get("ReplaceExistingDelayedAction"):
                entry["replaces_existing_delayed"] = True

        if step_class == schema.ACTION_CLASS_DEVICE:
            entry["device"] = _named(name_lookup, "device", step.get("DeviceID"))
            action_code = step.get("DeviceAction")
            entry["action"] = schema.label(schema.DEVICE_ACTION_CODES, action_code)
            value = step.get("DeviceActionValue")
            if action_code == 7 and isinstance(value, int):
                entry["brightness_percent"] = value / 10.0  # stored in tenths
            elif isinstance(value, int) and value != 0:
                entry["value"] = value
            levels = step.get("DeviceActionValueDict")
            if isinstance(levels, dict) and levels:
                entry["levels"] = mask_tree(levels, is_secret=is_secret_state_name)
            if action_code in schema.HOUSE_WIDE_ACTIONS:
                entry["reach"] = "house-wide: every device of Indigo's own that answers it"
            if step.get("AutoComplement"):
                entry["auto_complement_seconds"] = step.get("ComplementCountdown")

        elif step_class == schema.ACTION_CLASS_THERMOSTAT:
            entry["device"] = _named(name_lookup, "device", step.get("DeviceID"))
            entry["action"] = schema.label(schema.THERMOSTAT_ACTION_CODES,
                                           step.get("HVACAction"))
            raw_value = step.get("HVACActionValue")
            if raw_value not in (None, ""):
                entry["value"] = raw_value

        elif step_class == schema.ACTION_CLASS_UNIVERSAL:
            entry["device"] = _named(name_lookup, "device", step.get("DeviceID"))
            entry["action"] = schema.label(schema.UNIVERSAL_ACTION_CODES,
                                           step.get("DeviceAction"))

        elif step_class == schema.ACTION_CLASS_EXEC_GROUP:
            entry["action_group"] = _named(name_lookup, "action_group",
                                           step.get("ActionGroupID"))

        elif step_class == schema.ACTION_CLASS_SCRIPT:
            if step.get("ScriptUseLink"):
                path = decode_script_link(step.get("ScriptLink2"))
                entry["script"] = {"kind": "linked file", "path": path}
                if path is None:
                    entry["script"]["note"] = ("the link to the file could not be read, so "
                                               "which script it runs is not known")
            else:
                entry["script"] = render_embedded_script(
                    step.get("ScriptSource"), step.get("ScriptType"),
                    include_scripts)

        elif step_class == schema.ACTION_CLASS_VARIABLE:
            entry["variable"] = _named(name_lookup, "variable", step.get("VarID"))
            entry["action"] = schema.label(schema.VAR_ACTION_CODES,
                                           step.get("VarAction"))
            entry["value"] = shown_variable_value(entry["variable"].get("name"), step.get("VarValue"))

        elif step_class == schema.ACTION_CLASS_PLUGIN:
            entry["plugin_id"] = step.get("PluginID")
            if step.get("TypeLabelPlugin"):
                entry["action"] = step["TypeLabelPlugin"]
            device_id = step.get("DeviceID")
            if isinstance(device_id, int) and device_id > 0:
                entry["device"] = _named(name_lookup, "device", device_id)
            meta = step.get("MetaProps")
            if isinstance(meta, dict):
                entry["config"] = _plugin_config(meta, step.get("PluginID"), "Actions.xml")

        elif step_class not in schema.ACTION_CLASSES:
            for key, kind in (("DeviceID", "device"), ("DevID", "device"),
                              ("VarID", "variable"), ("ActionGroupID", "action_group")):
                if isinstance(step.get(key), int) and step[key] > 0:
                    entry[kind] = _named(name_lookup, kind, step[key])
            entry["note"] = "Claude Bridge does not decode what this kind of step does"

        rendered.append(entry)
    return rendered


# ── Whole-record renderers ────────────────────────────────────────────────────

def _common_fields(record: dict) -> Dict[str, Any]:
    common: Dict[str, Any] = {
        "id":   record.get("ID"),
        "name": record.get("Name"),
    }
    if record.get("Description"):
        common["description"] = record["Description"]
    if "Enabled" in record:
        common["enabled"] = record.get("Enabled")
    folder = record.get("FolderID")
    if isinstance(folder, int) and folder > 0:
        common["folder_id"] = folder
    if record.get("Stealth"):
        common["hidden_from_event_log"] = True
    return common


def render_trigger_details(
    record: dict, name_lookup: NameLookup, include_scripts: bool = True
) -> Dict[str, Any]:
    details = _common_fields(record)
    details["entity_type"] = "trigger"

    trigger_class = record.get("Class")
    event: Dict[str, Any] = {
        "type": schema.label(schema.TRIGGER_CLASSES, trigger_class, prefix="class"),
    }
    if trigger_class == 501:
        event["device"] = _named(name_lookup, "device", record.get("DeviceID"))
        if record.get("DeviceStateSelector"):
            event["state"] = record["DeviceStateSelector"]
        event["change"] = schema.label(schema.DEVICE_STATE_CHANGE_CODES,
                                       record.get("DeviceStateChange"))
        if _compares(record, "DeviceStateChange", schema.COMPARING_STATE_CHANGES,
                     schema.DEVICE_STATE_CHANGE_CODES, "DeviceStateValue"):
            event["value"] = shown_state_value(record.get("DeviceStateSelector"),
                                               record.get("DeviceStateValue", ""))
    elif trigger_class == 502:
        event["variable"] = _named(name_lookup, "variable", record.get("VarID"))
        event["change"] = schema.label(schema.VAR_CHANGE_CODES,
                                       record.get("VarChange"))
        if _compares(record, "VarChange", schema.COMPARING_VAR_CHANGES,
                     schema.VAR_CHANGE_CODES, "VarValue"):
            event["value"] = shown_variable_value(event["variable"].get("name"),
                                                  record.get("VarValue", ""))
    elif trigger_class == 598:
        event["plugin_id"] = record.get("PluginID")
        if record.get("TypeLabelPlugin"):
            event["event_label"] = record["TypeLabelPlugin"]
        if record.get("TypeIdPlugin"):
            event["plugin_event_id"] = record["TypeIdPlugin"]
        meta = record.get("MetaProps")
        if isinstance(meta, dict):
            event["config"] = _plugin_config(meta, record.get("PluginID"), "Events.xml")
    details["event"] = event

    details["condition"] = render_condition(record.get("Condition"), name_lookup,
                                            include_scripts)
    inline_group = record.get("ActionGroup") or {}
    details["action_steps"] = render_action_steps(
        inline_group.get("ActionSteps") if isinstance(inline_group, dict) else None,
        name_lookup, include_scripts)
    return details


_MONTHS = ("January", "February", "March", "April", "May", "June", "July", "August",
           "September", "October", "November", "December")


def _date_words(day: Any, month: Any, year: Any) -> Optional[str]:
    """'3 December 2026', or None when the parts are not a date."""
    try:
        datetime.date(year, month, day)
    except (TypeError, ValueError, OverflowError):
        return None
    return f"{day} {_MONTHS[month - 1]} {year}"


def _date_in(record: Dict[str, Any], prefix: str) -> Optional[str]:
    return _date_words(*(record.get(prefix + part) for part in ("Day", "Month", "Year")))


def _length(seconds: Any) -> str:
    """1800 -> '30 minutes'"""
    if isinstance(seconds, int) and seconds >= 60 and seconds % 60 == 0:
        count, unit = seconds // 60, "minute"
    else:
        count, unit = seconds, "second"
    return f"{count} {unit}" + ("" if count == 1 else "s")


def _every(count: Any, unit: str) -> str:
    return f"every {unit}" if count == 1 else f"every {count} {unit}s"


def _which_days(timing: Dict[str, Any]) -> str:
    """The days part of schedule_when's phrase."""
    kind = str(timing.get("date_type", ""))
    if "repeat_every_weeks" in timing or "weekdays" in timing:
        days, repeat = timing.get("weekdays"), timing.get("repeat_every_weeks")
        if not days:
            return ", which days of the week: timing not decoded"
        listed = days[0] if len(days) == 1 else f"{', '.join(days[:-1])} and {days[-1]}"
        if repeat == 0:
            return f", on {listed}, once only"
        if isinstance(repeat, int) and repeat > 1:
            return f", {_every(repeat, 'week')} on {listed}"
        return f", every {listed}"
    if "repeat_every_years" in timing or "date" in timing:
        date, repeat = timing.get("date"), timing.get("repeat_every_years")
        if not date:
            return ", on one date: timing not decoded"
        if isinstance(repeat, int) and repeat > 0:
            return f", {_every(repeat, 'year')} from {date}"
        return f" on {date}, once only"
    repeat = timing.get("repeat_every_days")
    if repeat is None:
        return "" if not kind or kind.startswith("every day") else \
            f", which days: timing not decoded ({kind.rsplit('(', 1)[-1].rstrip(')')})"
    return ", once only" if repeat == 0 else f", {_every(repeat, 'day')}"


def schedule_when(timing: Dict[str, Any]) -> str:
    """A schedule's rendered timing as a phrase a person would say. What the
    file holds that is not decoded is said to be, never guessed."""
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
        when = "at a time: timing not decoded" + (f" ({time_type})" if time_type else "")
    when += _which_days(timing)
    first, last = timing.get("not_before"), timing.get("not_after")
    if first and last:
        when += f", between {first} and {last}"
    elif first or last:
        when += f", not before {first}" if first else f", not after {last}"
    if timing.get("randomize_window_seconds"):
        when += f", moved at random by up to {_length(timing['randomize_window_seconds'])}"
    ends = timing.get("end_limit")
    if ends:
        last_day = _date_words(ends.get("day"), ends.get("month"), ends.get("year"))
        when += f", until {last_day}" if last_day else ", until a date that is not decoded"
    return when


_WEEK = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")


def schedule_timing(record: Dict[str, Any]) -> Dict[str, Any]:
    """A schedule record's timing, decoded. schedule_when puts it in words."""
    time_type = record.get("TimeType")
    timing: Dict[str, Any] = {
        "time_type": schema.label(schema.TIME_TYPES, time_type, prefix="TimeType"),
        "date_type": schema.label(schema.DATE_TYPES, record.get("DateType"),
                                  prefix="DateType"),
    }
    if time_type == 0:
        timing["at"] = schema.seconds_to_hhmm(record.get("Time"))
    elif time_type in (1, 2):
        delta = record.get("SunDelta")
        if isinstance(delta, int):
            sign = "+" if delta >= 0 else "-"
            timing["sun_offset"] = f"{sign}{abs(delta) // 60}m"
    elif time_type == 3:
        timing["every_seconds"] = record.get("Countdown")
    date_type = record.get("DateType")
    if date_type == 1:
        timing["weekdays"] = schema.weekdays(record.get("DayFlag"))
    elif date_type == 2:
        timing["date"] = _date_in(record, "DateStart")
    repeat, unit = record.get("RepeatInterval"), schema.REPEAT_UNITS.get(date_type)
    if isinstance(repeat, int) and unit:
        timing[f"repeat_every_{unit}"] = repeat  # 0 = fire once only
    for used, key, name in (("UseStartCap", "TimeStartCap", "not_before"),
                            ("UseEndCap", "TimeEndCap", "not_after")):
        if record.get(used):
            timing[name] = _time_of_day(record.get(key))
    if record.get("RandomizeAmount"):
        timing["randomize_window_seconds"] = record["RandomizeAmount"]
    if record.get("UseEndLimit"):
        timing["end_limit"] = {
            "day":   record.get("DateEndDay"),
            "month": record.get("DateEndMonth"),
            "year":  record.get("DateEndYear"),
        }
    if record.get("AutoDelete"):
        timing["auto_delete_after_firing"] = True
    return timing


def runs_on(record: Dict[str, Any], day: datetime.date) -> Optional[bool]:
    """Does a schedule's day pattern hold this day? None when the pattern is
    not decoded, or repeats in a way that needs a first day to count from."""
    kind, repeat = record.get("DateType"), record.get("RepeatInterval")
    if record.get("UseEndLimit"):
        last = tuple(record.get(f"DateEnd{part}") for part in ("Year", "Month", "Day"))
        if not all(isinstance(n, int) for n in last):
            return None
        if (day.year, day.month, day.day) > last:
            return False
    if kind == 1:
        days = schema.weekdays(record.get("DayFlag"))
        if days is None:
            return None
        if _WEEK[day.weekday()] not in days:
            return False
    elif kind == 2:
        first = tuple(record.get(f"DateStart{part}") for part in ("Year", "Month", "Day"))
        if not all(isinstance(n, int) for n in first):
            return None
        if (day.month, day.day) != first[1:] or day.year < first[0] \
                or (repeat == 0 and day.year != first[0]):
            return False
        if repeat == 0:
            return True
    elif kind != 0:
        return None
    return True if repeat == 1 else None


def render_schedule_details(
    record: dict, name_lookup: NameLookup, include_scripts: bool = True
) -> Dict[str, Any]:
    details = _common_fields(record)
    details["entity_type"] = "schedule"
    timing = schedule_timing(record)
    details["when"] = schedule_when(timing)
    details["timing"] = timing

    details["condition"] = render_condition(record.get("Condition"), name_lookup,
                                            include_scripts)
    inline_group = record.get("ActionGroup") or {}
    details["action_steps"] = render_action_steps(
        inline_group.get("ActionSteps") if isinstance(inline_group, dict) else None,
        name_lookup, include_scripts)
    return details


def render_action_group_details(
    record: dict, name_lookup: NameLookup, include_scripts: bool = True
) -> Dict[str, Any]:
    details = _common_fields(record)
    details["entity_type"] = "action_group"
    details["condition"] = render_condition(record.get("Condition"), name_lookup,
                                            include_scripts)
    details["action_steps"] = render_action_steps(
        record.get("ActionSteps"), name_lookup, include_scripts)
    return details
