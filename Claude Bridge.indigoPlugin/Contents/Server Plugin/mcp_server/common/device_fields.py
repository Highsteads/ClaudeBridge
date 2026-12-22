#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    device_fields.py
# Description: What a `fields` list asks for: a device property, a state, one
#              setting of the owning plugin or of another one, the folder's
#              name, or every state whose name fits a * pattern. A setting is
#              picked out of the block device_dict has already masked, so a
#              value that a full read hides is hidden here too.
# Author:      CliveS & Claude Opus 5.6
# Date:        22-12-2026
# Version:     1.0

import re
from typing import Any, Callable, Dict, List, Optional, Tuple

from .device_props import as_mapping
from .device_rows import last_changed
from .state_filter import held

_OTHER_PROPS = re.compile(r"props\[([^\[\]]+)\]\.(.+)", re.DOTALL)
_MOST_FIELDS = 100

FIELDS_HELP = ("a property (address, pluginId, lastChanged...), a state name, props.<name> "
               "(a setting of its own plugin), props[<plugin id>].<name>, folder, or part "
               "of a state name with * at an end (update*)")


def problem_with(fields: Any) -> Optional[str]:
    """Why a `fields` argument cannot be used, or None."""
    if not isinstance(fields, list) or not all(isinstance(f, str) and f.strip() for f in fields):
        return f"fields must be a list of names, each {FIELDS_HELP}"
    if not fields:
        return "fields is empty - leave it out for the standard reply"
    if len(fields) > _MOST_FIELDS:
        return f"fields can name at most {_MOST_FIELDS}, got {len(fields)}"
    for field in (f.strip() for f in fields):
        if field.startswith(("props.", "props[")):
            if field == "props." or (field[5] == "[" and not _OTHER_PROPS.fullmatch(field)):
                return (f"fields: '{field}' is not complete. Use props.<name>, or "
                        f"props[<plugin id>].<name>.")
        elif "*" in field:
            part = field.strip("*")
            if not part or "*" in part:
                return (f"fields: '{field}' cannot be used. * goes at the start or the end of "
                        f"part of a state name, such as update*, *Count or *error*. For every "
                        f"state ask for 'states'.")
    return None


def _setting(device: Dict[str, Any], plugin_id: str, name: str) -> Tuple[bool, Any]:
    """One setting from a device's (masked) props. The owning plugin's are read
    where they can be relied on, as device_props does for a live device."""
    own = plugin_id == (device.get("pluginId") or "")
    blocks = [(as_mapping(device.get("globalProps")) or {}).get(plugin_id)]
    if own:
        blocks += [device.get("pluginProps"), device.get("ownerProps")]
    for block in blocks:
        props = as_mapping(block)
        if props:
            return (True, props[name]) if name in props else (False, None)
    return False, None


def _states_like(device: Dict[str, Any], pattern: str) -> Dict[str, Any]:
    """The states whose names fit, case ignored. A ".ui" companion comes only
    when the pattern has a dot itself."""
    part, dotted = pattern.strip("*").casefold(), "." in pattern
    fits: Callable[[str], bool]
    if pattern.startswith("*") and pattern.endswith("*"):
        def fits(name):
            return part in name
    elif pattern.startswith("*"):
        def fits(name):
            return name.endswith(part)
    else:
        def fits(name):
            return name.startswith(part)
    return {name: value for name, value in (device.get("states") or {}).items()
            if (dotted or "." not in str(name)) and fits(str(name).casefold())}


def pick(devices: List[Dict[str, Any]], fields: List[str],
         folders: Optional[Dict[int, str]] = None) -> Tuple[List[Dict[str, Any]], List[str]]:
    """(rows, fields that no device has). Each row is id, name and the fields.

    A field is a device property first and then a state, by the reading a
    state_filter uses. `folders` is {id: name}, None when it was not read.
    """
    fields = [f.strip() for f in fields]
    rows, seen = [], set()
    for device in devices:
        row = {"id": device.get("id"), "name": device.get("name")}
        for field in fields:
            other = _OTHER_PROPS.fullmatch(field)
            if other:
                found, value = _setting(device, other[1].strip(), other[2])
            elif field.startswith("props."):
                found, value = _setting(device, device.get("pluginId") or "", field[6:])
            elif field == "folder":
                fid = device.get("folderId") or 0
                found = folders is not None
                value = (folders or {}).get(fid, "(top level)" if fid == 0
                                            else f"(folder {fid}, which has no name)")
            elif "*" in field:
                states = _states_like(device, field)
                row.update({name: v for name, v in states.items() if name not in ("id", "name")})
                if states:
                    seen.add(field)
                continue
            else:
                found, value = held(device, field)
                if field == "lastChanged":
                    value = last_changed(value)
            if found:
                row[field] = value
                seen.add(field)
        rows.append(row)
    return rows, [f for f in fields if f not in seen]


def not_found_note(missing: List[str], subject: str = "No listed device has") -> str:
    """What to say about fields nothing had."""
    if missing == ["folder"]:
        return "The device folders could not be read, so no folder is shown. Try again."
    return (f"{subject} these as a property, a state or a setting. State and setting names are "
            f"case-sensitive (brightnessLevel, not brightnesslevel); * at an end of part of a "
            f"state name finds the ones that fit.")
