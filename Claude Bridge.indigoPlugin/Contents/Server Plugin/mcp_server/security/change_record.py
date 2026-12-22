#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    change_record.py
# Description: What an object was just before a call changed it, for the change
#              log: its kind, id and name, and its old value or state.
# Author:      CliveS & Claude Opus 5.6
# Date:        22-12-2026
# Version:     1.0

"""
A change-log entry used to say "variable_delete, variable_id 12345": once the
variable is gone, nothing says what it was called or what it held. So the
dispatcher asks here, just before a tool runs, what the call is about to
change.

One lookup at most, the same one the tool makes; where the confirm step has
already found the object, that one is used and there is none. Whatever goes
wrong here, the call goes on: before_call never raises, and an entry whose
object could not be read says so.

A variable's value under a credential's name is never kept, old or new, nor is
the state a trigger compares under one. The value a trigger compares a variable
with is never kept: only a second lookup would give that variable's name. Names
are judged by the wide rule the rest of the log uses, because nothing ever
deletes it. The entry is then redacted by value and by shape, as its arguments
are.
"""

from typing import Any, Dict, NamedTuple, Optional

try:
    import indigo
except ImportError:
    pass

from ..adapters.indigo_data_provider import IndigoDataProvider
from ..common import names
from ..common.device_props import is_token_count
from .secret_redactor import is_credential_name

REDACTED = "[redacted: credential]"

_COLLECTIONS = {"device": "devices", "variable": "variables", "trigger": "triggers",
                "schedule": "schedules", "action_group": "actionGroups"}

# What is kept of an object besides its kind, id and name: {name in the entry:
# attribute}. A device without one of them (a relay has no brightness) is
# simply without it.
_ENABLED = {"enabled": "enabled"}
_FOLDER = {"folder_id": "folderId"}
_LEVELS = {"on": "onState", "brightness": "brightness"}
_THERMOSTAT = {"heat_setpoint": "heatSetpoint", "cool_setpoint": "coolSetpoint",
               "hvac_mode": "hvacMode", "fan_mode": "fanMode"}
_VALUE = {"value": "value"}


class _Rule(NamedTuple):
    """Which object a tool changes. `kind` None: the call's own "kind" says.
    `arg` is the argument that names the object."""
    kind: Optional[str]
    arg: str
    keeps: Dict[str, str]


# Every tool that deletes, renames, moves, disables, sets or overwrites one
# object that Indigo holds. tests/test_change_record.py holds the registry
# against this list, so a new tool cannot be left out unseen.
RULES = {
    "delete_automation":   _Rule(None, "id", {**_ENABLED, **_FOLDER}),
    "delete_device":       _Rule("device", "device_id", {**_ENABLED, **_FOLDER}),
    "variable_delete":     _Rule("variable", "variable_id", {**_VALUE, **_FOLDER}),
    "variable_update":     _Rule("variable", "variable_id", _VALUE),
    "rename_device":       _Rule("device", "device_id", {}),
    "enable_device":       _Rule("device", "device_id", _ENABLED),
    "set_enabled":         _Rule(None, "id", _ENABLED),
    "move_to_folder":      _Rule(None, "id", _FOLDER),
    "update_automation":   _Rule(None, "id", {}),
    "duplicate":           _Rule(None, "id", {}),
    "device_control":      _Rule("device", "device", _LEVELS),
    "lock_control":        _Rule("device", "device", _LEVELS),
    "speed_control":       _Rule("device", "device", {"on": "onState", "level": "speedLevel",
                                                      "index": "speedIndex"}),
    "sprinkler_control":   _Rule("device", "device", {"on": "onState", "zone": "activeZone"}),
    "thermostat_control":  _Rule("device", "device", _THERMOSTAT),
    "execute_device_action": _Rule("device", "device_id", _LEVELS),
    "zwave":               _Rule("device", "device_id", {}),
    "remove_delayed_actions": _Rule(None, "id", {}),
    "action_execute_group": _Rule("action_group", "action_group_id", {}),
    "fire_trigger":        _Rule("trigger", "trigger_id", {}),
    "execute_schedule_now": _Rule("schedule", "schedule_id", {}),
}

# update_automation's fields, by the attribute each one sets.
_EDITED = {"name": "name", "description": "description", "device_id": "deviceId",
           "state_selector": "stateSelector", "state_selector_index": "stateSelectorIndex",
           "state_change_type": "stateChangeType", "state_value": "stateValue",
           "variable_id": "variableId", "variable_change_type": "variableChangeType"}

_NOT_READ = "it could not be read just before the call"
_LEFT_OUT = "[left out: {}, so it may be a credential]"

# An attribute whose value has a name on either platform, even as a bare number.
_MODES = {"hvacMode": IndigoDataProvider.hvac_mode_name, "fanMode": IndigoDataProvider.fan_mode_name}


def _plain(attribute: str, value: Any) -> Any:
    """A value as JSON can hold it: an Indigo enum as its own word, though its
    member may be a number as well."""
    if attribute in _MODES:
        try:
            return _MODES[attribute](value)
        except Exception:                       # noqa: BLE001 - this Indigo names no modes
            pass
    if type(value) in (bool, int, float, str):
        return value
    word = getattr(value, "name", None)
    return word if isinstance(word, str) else str(value).rsplit(".", 1)[-1]


def _attributes(obj: Any, keeps: Dict[str, str]) -> Dict[str, Any]:
    was = {}
    for name, attribute in keeps.items():
        try:
            value = getattr(obj, attribute)
        except Exception:                       # noqa: BLE001 - it has none, or will not say
            continue
        if value is not None:
            was[name] = _plain(attribute, value)
    return was


def _edited(obj: Any, fields: Any) -> Dict[str, Any]:
    """What the fields update_automation is about to set hold now. The value a
    trigger compares a variable with is left out: whether it is a credential
    depends on the variable's name, which would be a second lookup. The state a
    value belongs to is kept with it."""
    asked = set(fields) if isinstance(fields, dict) else set()
    if "state_value" in asked:
        asked.add("state_selector")
    was = _attributes(obj, {name: _EDITED[name] for name in _EDITED if name in asked})
    if "state_value" in was:
        was["state_value"] = _kept(was.get("state_selector"), was["state_value"])
    return was


def _kept(name: Any, value: Any) -> Any:
    """A value as the log keeps it, by the name of what holds it."""
    hidden = value not in (None, "") and is_credential_name(name) \
        and not is_token_count(name, value)
    return REDACTED if hidden else value


def _look_up(kind: str, given: Any) -> Any:
    return names.find(getattr(indigo, _COLLECTIONS[kind]), given, kind).obj


def _folder(args: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    kind = args.get("kind")
    folders = getattr(indigo, _COLLECTIONS[kind]).folders
    folder = names.find_folder(folders, args.get("folder"), f"{kind} folder").obj
    return folder and {"kind": f"{kind} folder", "id": folder.id, "name": str(folder.name)}


def _webhook(args: Dict[str, Any], plugin: Any) -> Optional[Dict[str, Any]]:
    wanted = str(args.get("subscription_id") or "")
    # The form it is listed in, which holds no key and only the address's host.
    hook = wanted and plugin.webhook_handler.list_subscriptions(wanted).get("subscription")
    if not hook:
        return None
    return {"kind": "webhook", "id": wanted, "name": str(hook.get("description") or ""),
            "was": {k: hook.get(k) for k in ("webhook_url", "entity_type", "entity_id",
                                             "enabled")}}


def before_call(tool: str, args: Any, obj: Any = None,
                plugin: Any = None) -> Optional[Dict[str, Any]]:
    """What `tool` is about to change, as {kind, id, name, was}, or None when
    it changes no one object, or none that exists. `obj` is the object when
    the caller already has it. Never raises."""
    args = args if isinstance(args, dict) else {}
    kind = None
    try:
        if tool == "delete_folder":
            kind = "folder"
            return _folder(args)
        if tool == "webhook_delete":
            kind = "webhook"
            return _webhook(args, plugin)
        if tool in ("delete_script", "write_script"):
            # The old text is in the backup both of them make.
            return {"kind": "script", "name": str(args.get("name") or "")}
        rule = RULES.get(tool)
        kind = rule and (rule.kind or args.get("kind"))
        if kind not in _COLLECTIONS or args.get(rule.arg) is None:
            return None
        if obj is None:
            obj = _look_up(kind, args[rule.arg])
            if obj is None:
                return None
        entry = {"kind": kind, "id": obj.id, "name": str(obj.name)}
        was = _edited(obj, args.get("fields")) if tool == "update_automation" \
            else _attributes(obj, rule.keeps)
        if kind == "variable" and "value" in was:
            was["value"] = _kept(obj.name, was["value"])
        if was:
            entry["was"] = was
        return entry
    except Exception as exc:                    # noqa: BLE001 - never at the call's expense
        return {"kind": str(kind or "object"), "not_known": f"{_NOT_READ} ({type(exc).__name__})"}


def _fields_to_keep(fields: Dict[str, Any], about: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """update_automation's new fields without what may be a credential: a value
    compared with a state goes by the name of that state, old or new, and one
    compared with a variable is never kept, as its old value is not."""
    kept = dict(fields)
    if "variable_value" in kept:
        kept["variable_value"] = _LEFT_OUT.format("the variable's name was not looked up")
    if "state_value" in kept:
        was = ((about or {}).get("was") or {}).get("state_selector")
        states = [s for s in (was, kept.get("state_selector")) if s]
        for state in states:
            kept["state_value"] = _kept(state, kept["state_value"])
        if not states:
            kept["state_value"] = _LEFT_OUT.format("the state's name could not be read")
    return kept


def args_to_keep(tool: str, args: Any, about: Optional[Dict[str, Any]]) -> Any:
    """The arguments with the new value of a variable, or of what a trigger
    compares, hidden when it may be a credential: nothing in "value" says so.
    `about` is before_call()'s answer, None when there is no such variable;
    then the name the call gave is judged. A name that could not be read hides
    the value."""
    if tool == "update_automation" and isinstance(args, dict) \
            and isinstance(args.get("fields"), dict):
        return {**args, "fields": _fields_to_keep(args["fields"], about)}
    if not isinstance(args, dict) or "value" not in args:
        return args
    if tool == "variable_create":
        name = args.get("name")
    elif tool == "variable_update":
        if about and "not_known" in about:
            return {**args, "value": _LEFT_OUT.format("the variable's name could not be read")}
        name = about["name"] if about else args.get("variable_id")
    else:
        return args
    return {**args, "value": _kept(name, args["value"])}
