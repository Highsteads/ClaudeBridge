#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    plugin_actions.py
# Description: Read a plugin's Actions.xml so a caller can be told what is
#              callable BEFORE dispatching, and refused when the call would
#              silently do nothing.
# Author:      CliveS & Claude Opus 5.5
# Date:        01-12-2026
# Version:     1.1   (01-12-2026: field details, hidden actions and
#                    deviceFilter matching for list_plugin_actions)

"""
Why this exists at all.

`indigo.server.getPlugin(id).executeAction(actionTypeId, deviceId=0, props=None)`
is the only route to another plugin's own actions, and it fails SILENTLY in two
ways that are indistinguishable from success at the call site:

  1. An action declared with `deviceFilter=` is a DEVICE action. Called without
     a `deviceId` it returns None and does nothing at all. Measured 06-09-2026:
     `setTimerStartValue` with the device id moved the timer 60 -> 43 seconds;
     the identical call without it returned None and left it at 60. This is the
     whole of the long-standing "Email+ drops its props" folklore — the props
     arrive intact, the DEVICE is what was missing.

  2. A misspelt actionTypeId reaches no callback. With waitUntilDone=False it
     returns None and does nothing; with True Indigo raises InvalidAction and
     the owning plugin logs an Error (measured 01-12-2026, Timers and Pesters).

Neither raises. So the only way to give a caller a real answer is to read the
plugin's own Actions.xml and check the call against it first.

Pure text in, dict out — no `indigo` import, so it runs under the test suite
with no live server.
"""

import os
import xml.etree.ElementTree as ET
from typing import Any, Dict, List, Optional, Union

# Field types that carry no value — they are layout, not input. Reporting them
# as accepted props would send a caller looking for a "separator" to fill in.
# A button runs a callback in the dialog; it carries no value either.
_NON_INPUT_FIELD_TYPES = {"label", "separator", "button"}

# Relative path of a plugin's action definitions inside its bundle.
ACTIONS_XML_RELPATH = os.path.join("Contents", "Server Plugin", "Actions.xml")


def actions_xml_path(plugin_folder_path: str) -> str:
    """Absolute path to a plugin bundle's Actions.xml.

    `pluginFolderPath` resolves the disabled folder too, so this works for a
    plugin sitting in `Plugins (Disabled)/`. It is `''` for an unknown plugin
    id — the caller checks that, because `getPlugin()` given a wrong id returns
    an object whose isInstalled/isEnabled/isRunning are all False and therefore
    reads exactly like a real outage.
    """
    if not plugin_folder_path:
        return ""
    return os.path.join(plugin_folder_path, ACTIONS_XML_RELPATH)


def parse_actions_xml(xml_text: Union[str, bytes]) -> Dict[str, Dict[str, Any]]:
    """Return {action_id: {name, device_action, fields, callback, ui_path}}.

    `device_action` is True when the <Action> carries a `deviceFilter`, which
    is Indigo's own marker that the action operates on a device and therefore
    needs a deviceId.

    Raises ET.ParseError on malformed XML — the caller degrades rather than
    refusing, since a plugin we cannot parse may still be perfectly callable.
    """
    root = ET.fromstring(xml_text)
    actions: Dict[str, Dict[str, Any]] = {}
    for node in root.findall("Action"):
        action_id = node.get("id")
        if not action_id:
            continue
        if len(node) == 0:
            # A menu separator (<Action id="sep1" uiPath="DeviceActions"/>) is
            # an empty element: nothing to call.
            continue
        fields: List[str] = []
        for field in node.findall(".//Field"):
            if field.get("type") in _NON_INPUT_FIELD_TYPES:
                continue
            fid = field.get("id")
            if fid:
                fields.append(fid)
        name_node = node.find("Name")
        cb_node = node.find("CallbackMethod")
        config_ui = node.find("ConfigUI")
        actions[action_id] = {
            "name": (name_node.text or "").strip() if name_node is not None else "",
            "device_action": bool(node.get("deviceFilter")),
            "device_filter": node.get("deviceFilter") or "",
            "fields": fields,
            "field_details": [_field_detail(f) for f in node.findall(".//Field")
                              if f.get("id") and f.get("type") not in _NON_INPUT_FIELD_TYPES],
            "callback": (cb_node.text or "").strip() if cb_node is not None else "",
            "ui_path": node.get("uiPath") or "",
            "has_config_ui": config_ui is not None,
            # A ConfigUI pulled in from another file: its fields exist but are
            # not in this XML, so an empty field list does not mean "no props".
            "uses_template": config_ui is not None and config_ui.find(".//Template") is not None,
        }
    return actions


def _text(node) -> str:
    return (node.text or "").strip() if node is not None else ""


def _field_detail(field) -> Dict[str, Any]:
    """One input field as a caller needs it: what to send and what it accepts.

    Indigo stores every ConfigUI value as a string except a checkbox, so the
    type is reported so the caller knows which. A <List> with <Option>s is a
    fixed menu and its values are listed; a <List class=...> is filled at run
    time (from Indigo's own objects or the plugin's callback) and only its
    source can be named.
    """
    detail: Dict[str, Any] = {
        "id": field.get("id"),
        "type": field.get("type") or "",
        "label": _text(field.find("Label")),
    }
    if field.get("defaultValue") is not None:
        detail["default"] = field.get("defaultValue")
    if (field.get("hidden") or "").lower() == "true":
        # Set by the plugin itself, never by the person filling the dialog.
        detail["hidden"] = True
    if (field.get("secure") or "").lower() == "true":
        detail["secure"] = True
    list_node = field.find("List")
    if list_node is not None:
        options = [{"value": o.get("value"), "text": _text(o)}
                   for o in list_node.findall("Option") if o.get("value") is not None]
        if options:
            detail["options"] = options
        elif list_node.get("class"):
            source = {"class": list_node.get("class")}
            for attr in ("filter", "method"):
                if list_node.get(attr):
                    source[attr] = list_node.get(attr)
            detail["options_from"] = source
    return detail


def device_filter_matches(device_filter: str, plugin_id: str,
                          device_plugin_id: str, device_type_id: str) -> Optional[bool]:
    """Does a device fit an action's deviceFilter?

    The filter is a comma list. A part is judged from the device alone where
    it can be: "self" (any device of the action's plugin), "self.<typeId>"
    (that device type), and another plugin's id, alone or with ".<typeId>"
    (the device's own plugin and type, or plainly some other plugin's). An
    Indigo class ("indigo.relay", "indigo.zwave") or a props test
    ("props.SupportsOnState") cannot be judged here.

    True when any part fits; else None when any part could not be judged
    (the caller reports that as unknown rather than guessing); else False.
    """
    parts = [p.strip() for p in (device_filter or "").split(",") if p.strip()]
    if not parts:
        return None
    unknown = False
    for part in parts:
        if part == "self":
            if device_plugin_id == plugin_id:
                return True
        elif part.startswith("self."):
            if device_plugin_id == plugin_id and part[5:] == device_type_id:
                return True
        elif part.startswith(("indigo.", "props.")) or "." not in part:
            unknown = True
        elif device_plugin_id and part in (device_plugin_id,
                                           f"{device_plugin_id}.{device_type_id}"):
            return True
        elif device_plugin_id and part.startswith(device_plugin_id + "."):
            # The device's own plugin, another of its types; or, rarely, a
            # plugin whose id begins with this one's. Not judged.
            unknown = True
        # Otherwise the part names some other plugin, and a device that is
        # not that plugin's (or no plugin's) does not fit it.
    return None if unknown else False


def read_plugin_actions(plugin_folder_path: str) -> Dict[str, Any]:
    """Read and parse one plugin's Actions.xml.

    Never raises. Returns {"available": bool, "actions": {...}, "reason": str}
    so a plugin whose XML is missing or malformed degrades to "dispatch without
    the guard, and say so" rather than blocking a call that would have worked.
    """
    path = actions_xml_path(plugin_folder_path)
    if not path:
        return {"available": False, "actions": {}, "path": "",
                "reason": "plugin folder path is empty (unknown plugin id?)"}
    if not os.path.exists(path):
        return {"available": False, "actions": {}, "path": path,
                "reason": "the plugin declares no Actions.xml"}
    try:
        # Bytes, not text: the parser then reads the file in the encoding its
        # own first line declares. Decoding it as UTF-8 here made an older
        # plugin's ISO-8859-1 file unreadable, and its actions went unchecked.
        with open(path, "rb") as handle:
            raw = handle.read()
        return {"available": True, "actions": parse_actions_xml(raw), "path": path,
                "reason": ""}
    except ET.ParseError as exc:
        return {"available": False, "actions": {}, "path": path,
                "reason": f"Actions.xml did not parse: {exc}"}
    except Exception as exc:                                  # noqa: BLE001
        return {"available": False, "actions": {}, "path": path,
                "reason": f"could not read Actions.xml: {exc}"}


def summarise_actions(actions: Dict[str, Dict[str, Any]]) -> List[Dict[str, Any]]:
    """A compact, ordered listing for an error message or a discovery call."""
    out = []
    for action_id in sorted(actions):
        meta = actions[action_id]
        out.append({
            "action_type_id": action_id,
            "name":           meta.get("name", ""),
            "needs_device":   meta.get("device_action", False),
            "props":          meta.get("fields", []),
        })
    return out


def check_call(
    actions: Dict[str, Dict[str, Any]],
    action_type_id: str,
    device_id: Optional[int],
    props: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Decide whether this call can possibly do anything.

    Returns {"ok": bool, "error": str, "warnings": [str], "action": {...}}.
    Separated from the dispatch so the decision is testable on its own — the
    guard is the point of the tool, and a guard nothing can drive is a comment.
    """
    warnings: List[str] = []

    meta = actions.get(action_type_id)
    if meta is None:
        return {
            "ok": False,
            "error": (f"'{action_type_id}' is not an action this plugin declares. "
                      f"Sent to Indigo it would do nothing: without waiting it returns "
                      f"silently, and waiting it raises InvalidAction and logs an Error "
                      f"in the plugin's name. list_plugin_actions shows the real ids."),
            "warnings": warnings,
            "action": None,
        }

    if meta["device_action"] and device_id is None:
        return {
            "ok": False,
            "error": (f"'{action_type_id}' is a DEVICE action (deviceFilter="
                      f"'{meta['device_filter']}') and needs device_id. Without it "
                      f"Indigo returns None and does nothing, with no error — pass "
                      f"the device this action should operate on."),
            "warnings": warnings,
            "action": meta,
        }

    if not meta["device_action"] and device_id is not None:
        warnings.append(
            f"'{action_type_id}' is a plugin-level action (no deviceFilter); "
            f"device_id {device_id} will be passed but the plugin may ignore it."
        )

    if props:
        declared = set(meta["fields"])
        # Only worth saying when the action declares SOME fields. An action with
        # no ConfigUI at all (every IWS hidden action) legitimately takes props
        # that appear nowhere in the XML.
        if declared:
            undeclared = sorted(set(props) - declared)
            if undeclared:
                warnings.append(
                    f"props not declared in this action's ConfigUI: "
                    f"{', '.join(undeclared)} (declared: {', '.join(sorted(declared)) or 'none'}) "
                    f"— check for a typo; the plugin will simply not find them."
                )

    return {"ok": True, "error": "", "warnings": warnings, "action": meta}
