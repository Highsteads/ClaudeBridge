#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    group_steps.py
# Description: What an action group's own steps act on, in a few words, for the
#              reply to a run. Read from Indigo's database file, since Indigo's
#              own objects do not show a group's steps.
# Author:      CliveS & Claude Opus 5.6
# Date:        22-12-2026
# Version:     1.0

from typing import Any, Dict, List, Optional

try:
    import indigo
except ImportError:
    indigo = None

from ...adapters.indidb import schema
from ...security import confirm_gate

A_SCRIPT, A_PLUGIN_ACTION = "a script", "a plugin action"
UNKNOWN_STEP = "a step Claude Bridge does not recognise"

_DEVICE_STEPS = (schema.ACTION_CLASS_DEVICE, schema.ACTION_CLASS_THERMOSTAT,
                 schema.ACTION_CLASS_UNIVERSAL, schema.ACTION_CLASS_PLUGIN)


def describe(store: Any, group_id: int) -> Dict[str, Any]:
    """{"acts_on": [...], "note": ...}, or only a note saying why there is no
    list. Never an empty list, which would read as "it does nothing"."""
    steps = None
    try:
        record = store.get_structure("action_group", group_id)
        if not store.current_file_failing():           # else the record is an old one
            steps = confirm_gate._steps_of(record)
        named = [text for step in steps or [] for text in _acts_on(step)]
    except Exception:                                          # noqa: BLE001
        steps = None
    if steps is None:
        return {"note": ("Claude Bridge could not read this group's steps from Indigo's "
                         "database file, so it cannot list what they act on.")}
    if not steps:
        return {"note": ("Indigo's database file, which can be a few minutes behind, shows no "
                         "steps in this group.")}
    note = ("acts_on lists the group's own steps, from Indigo's database file, which can be a "
            "few minutes behind.")
    if A_SCRIPT in named or A_PLUGIN_ACTION in named:
        note += " It includes a script or a plugin action, so it may do more."
    return {"acts_on": confirm_gate._capped(list(dict.fromkeys(named))), "note": note}


def _acts_on(step: Any) -> List[str]:
    if not isinstance(step, dict):
        return [UNKNOWN_STEP]
    kind, code = step.get("Class"), step.get("DeviceAction")
    found = []
    if (kind == schema.ACTION_CLASS_DEVICE and isinstance(code, int)
            and not isinstance(code, bool) and code in confirm_gate._BROADCAST_CODES):
        words = confirm_gate._BROADCAST_WORDS[confirm_gate._BROADCAST_CODES[code]]
        found.append(f"{words} (every native device)")
    elif kind in _DEVICE_STEPS:
        device_id = step.get("DeviceID")
        if isinstance(device_id, int) and device_id > 0:
            found.append(_name("devices", device_id) or f"device {device_id}")
    elif kind == schema.ACTION_CLASS_EXEC_GROUP:
        name = _name("actionGroups", step.get("ActionGroupID"))
        found.append(f"the action group '{name}'" if name
                     else f"action group {step.get('ActionGroupID')}")
    elif kind == schema.ACTION_CLASS_VARIABLE:
        name = _name("variables", step.get("VarID"))
        found.append(f"the variable '{name}'" if name else f"variable {step.get('VarID')}")
    if kind == schema.ACTION_CLASS_PLUGIN:
        found.append(A_PLUGIN_ACTION)
    if confirm_gate._has_script(step):
        found.append(A_SCRIPT)
    return found or [UNKNOWN_STEP]


def _name(collection: str, oid: Any) -> Optional[str]:
    """The object's name, or None when it cannot be read."""
    try:
        return str(getattr(indigo, collection)[oid].name)
    except Exception:                                          # noqa: BLE001
        return None
