#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    plugin_prefs.py
# Description: Read another plugin's saved settings, with credentials hidden.
# Author:      CliveS & Claude Opus 5.5
# Date:        24-09-2026
# Version:     1.0

"""
A plugin's saved settings, read from its .indiPref file.

Indigo gives no API for reading another plugin's pluginPrefs, so reading one
meant raw Python and a hand-parsed XML file — which printed every stored
password along with everything else. The file lives at
Preferences/Plugins/<bundle id>.indiPref and is typed XML:

    <Prefs type="dict">
        <holdSeconds type="string">20</holdSeconds>
        <networkSecurityKey type="vector"><Item type="integer">..</Item>...

A value is hidden when its name reads as a credential or when the plugin's
PluginConfig.xml marks the field secure="true". The name test
(device_props.is_secret_name, shared with device props) matches unmistakable
words (password, passkey, secret, token...) anywhere in the name, so
"serverpassword" is caught, and the short ambiguous ones (pass, pin, key,
pwd, psk, pw, logins) only as a word of their own, as in "dahuaPass",
"apiKey" or "cameraLogins", or run together with a word that makes them plain
("wifipass"). A hidden value is hidden whatever its type, lists
and dicts included: a Z-Wave network key is stored as a list of numbers. The
search goes into dicts, lists of dicts and text holding JSON, so a list of
accounts each with its own password is hidden account by account.

What is on disk is what Indigo last saved — it changes when the plugin saves
its prefs (a Configure dialog, or a clean shutdown), so a value the plugin
changed in memory since may not be there yet.
"""

import os
import xml.etree.ElementTree as ET
from typing import Any, Dict, FrozenSet, Optional, Tuple

from . import device_props

MASK = device_props.MASK

# Test hook: a Preferences/Plugins folder to use instead of Indigo's own.
PREFS_DIR_OVERRIDE: Optional[str] = None


def prefs_dir() -> Optional[str]:
    if PREFS_DIR_OVERRIDE:
        return PREFS_DIR_OVERRIDE
    try:
        import indigo
        base = indigo.server.getInstallFolderPath()
    except Exception:
        return None
    return os.path.join(base, "Preferences", "Plugins") if isinstance(base, str) and base else None


def _value(el: ET.Element) -> Any:
    kind = (el.get("type") or "string").lower()
    if kind == "dict":
        return {child.tag: _value(child) for child in el}
    if kind in ("vector", "list", "array"):
        return [_value(child) for child in el]
    text = el.text or ""
    if kind == "bool":
        return text.strip().lower() == "true"
    if kind == "integer":
        try:
            return int(text.strip())
        except ValueError:
            return text
    if kind == "real":
        try:
            return float(text.strip())
        except ValueError:
            return text
    return text


is_secret_name = device_props.is_secret_name


def mask(prefs: Dict[str, Any], secure: FrozenSet[str]) -> Tuple[Dict[str, Any], list]:
    """A copy with credential values replaced by MASK, and the names hidden."""
    hidden: list = []
    return device_props.mask_tree(prefs, secure, "", hidden), hidden


def read(plugin_id: str) -> Dict[str, Any]:
    """{"prefs": {...}, "hidden": [...], "path": ..., "secure_fields_read":
    whether the plugin's own list of secure fields could be read} or
    {"error": ...}."""
    folder = prefs_dir()
    if not folder:
        return {"error": "Could not find Indigo's Preferences/Plugins folder"}
    name = f"{plugin_id}.indiPref"
    # A bundle id never holds a path separator; refuse one rather than read
    # a file outside the prefs folder.
    if os.sep in plugin_id or plugin_id.startswith("."):
        return {"error": f"'{plugin_id}' is not a plugin bundle id"}
    path = os.path.join(folder, name)
    if not os.path.isfile(path):
        return {"error": (f"No saved settings for '{plugin_id}' — a plugin that has never "
                          f"saved its prefs has no {name}")}
    try:
        root = ET.parse(path).getroot()
    except (ET.ParseError, OSError) as exc:
        return {"error": f"Could not read {name}: {exc}"}
    raw = _value(root)
    if not isinstance(raw, dict):
        return {"error": f"{name} does not hold a settings dictionary"}
    secure, known = device_props.secure_fields_read(plugin_id, "PluginConfig.xml")
    prefs, hidden = mask(raw, secure)
    return {"prefs": prefs, "hidden": sorted(hidden), "path": path,
            "secure_fields_read": known}
