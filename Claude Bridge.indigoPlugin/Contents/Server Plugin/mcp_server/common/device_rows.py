#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    device_rows.py
# Description: The short rows a device is listed as. slim_row is the row of a
#              device list, search_row the shorter one of a search hit. Both
#              carry an error state and a battery level when there is one, so a
#              device in trouble never looks healthy, and both write the time
#              it last changed through last_changed.
# Author:      CliveS & Claude Opus 5.6
# Date:        22-12-2026
# Version:     1.0

from types import SimpleNamespace
from typing import Any, Dict, Iterable, List, Optional

from .battery import battery_sweep
from .indigo_device_types import DeviceClassifier
from .json_encoder import KEYS_TO_KEEP_MINIMAL_DEVICES


def never_changed(ts: Any) -> bool:
    """True for the date Indigo keeps for a device that has never changed: its
    clock starts at 1 January 2000, so a stored nought reads as that day."""
    if isinstance(ts, (int, float)) and not isinstance(ts, bool):
        return ts < 1009843200          # 1 January 2002, as a Unix time
    if isinstance(ts, str):
        return ts[:5] in ("2000-", "2001-")
    return getattr(ts, "year", 9999) <= 2001


def last_changed(ts: Any) -> Any:
    """A device's lastChanged as a short row shows it."""
    return "never" if never_changed(ts) else ts


def slim_row(device: Dict[str, Any]) -> Dict[str, Any]:
    """One device of a list: the usual keys, and what is wrong with it."""
    row = {key: device[key] for key in KEYS_TO_KEEP_MINIMAL_DEVICES if key in device}
    if "lastChanged" in row:
        row["lastChanged"] = last_changed(row["lastChanged"])
    if device.get("errorState"):
        row["errorState"] = device["errorState"]
    if device.get("batteryLevel") is not None:
        row["batteryLevel"] = device["batteryLevel"]
    return row


def slim_rows(devices: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
    return [row for row in map(slim_row, devices) if row]


def _battery(device: Dict[str, Any]) -> Optional[int]:
    """The battery percentage by the one rule (common/battery.py), 0 for a
    device that reports nought, None when it says nothing usable."""
    dev = SimpleNamespace(states=device.get("states"), batteryLevel=device.get("batteryLevel"))
    sweep = battery_sweep([dev], 100, include_disabled=True)
    if sweep["low"]:
        return sweep["low"][0][1]
    return 0 if sweep["zero"] else None


def _reading(device: Dict[str, Any]) -> Dict[str, Any]:
    """What the device says now: on or off, its level, and the state Indigo
    shows for it in its own list, in Indigo's words."""
    out = {key: device[key] for key in ("onState", "brightness") if device.get(key) is not None}
    states = device.get("states") or {}
    shown = device.get("displayStateId")
    text = device.get("displayStateValUi")
    if text in (None, "") and shown:
        text = states.get(f"{shown}.ui", states.get(shown))
    if text not in (None, ""):
        out["state"] = text
        # "21.4" alone does not say of what; on/off needs no such help.
        if shown and "onState" not in out:
            out["stateName"] = shown
    return out


def search_row(device: Dict[str, Any], folder: Optional[str] = None,
               states: Iterable[str] = ()) -> Dict[str, Any]:
    """One device of a search reply: what it is, where it is and what it says
    now. `states` are the names a state_filter used, shown with their values.
    Everything else is left to detail='full'."""
    row: Dict[str, Any] = {"id": device.get("id"), "name": device.get("name", "Unknown"),
                           "type": DeviceClassifier.classify_device(device)}
    for key in ("deviceTypeId", "pluginId"):
        if device.get(key):
            row[key] = device[key]
    if folder:
        row["folder"] = folder
    row["enabled"] = device.get("enabled", True)
    row.update(_reading(device))
    if device.get("errorState"):
        row["errorState"] = device["errorState"]
    battery = _battery(device)
    if battery is not None:
        row["batteryLevel"] = battery
    if device.get("lastChanged") is not None:
        row["lastChanged"] = last_changed(device["lastChanged"])
    held = device.get("states") or {}
    named = {name: held[name] for name in states if name not in row and name in held}
    named.update({name: device[name] for name in states
                  if name not in row and name not in named and name in device})
    if named:
        row["states"] = named
    return row
