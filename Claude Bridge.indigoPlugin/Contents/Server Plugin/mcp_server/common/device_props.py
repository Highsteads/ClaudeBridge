#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    device_props.py
# Description: Reliable reads of ANOTHER plugin's device properties.
# Author:      CliveS & Claude Opus 4.8
# Date:        21-07-2026
# Version:     1.0
#
# WHY THIS EXISTS
# ---------------
# Read from inside Claude Bridge's own plugin host, `dev.pluginProps` is EMPTY
# for most devices owned by a DIFFERENT plugin. Measured live on 21-Jul-2026:
# 18 of 19 ShellyDirect devices returned {} from `dev.pluginProps` while
# `dev.globalProps[dev.pluginId]` returned the full 11-12 key dictionary for
# all 19. `dict(dev)` carries the same empty copy, so every tool that
# serialised a device inherited the hole.
#
# `dev.ownerProps` also returns data, but it can be STALE — on 21-Jul-2026 it
# lagged several saved-prop versions on an ApplianceMonitor device. It is
# therefore a fallback, never the first choice.
#
# The failure is silent and it reads as "the property is not set", which is the
# dangerous part. A duplicate-IP audit reported "no duplicates" while a real
# clash was corrupting energy data, and a plugin-review finding was nearly
# given the wrong severity off the same empty read.
#
# RULE: never read a foreign device's props directly. Call device_props(dev).

import json
import os
import plistlib
import re
import threading
import time
import xml.etree.ElementTree as ET
from typing import Any, Dict, FrozenSet, Optional, Tuple

try:
    import indigo
except ImportError:
    pass


# Property keys that plugins commonly use to hold a network address. Checked in
# order, after the native `dev.address` attribute. Many plugins leave the native
# attribute EMPTY and keep the real address here — live-confirmed 21-Jul-2026:
# all 19 ShellyDirect devices have an empty `dev.address` and carry the IP in
# the `ip_address` plugin prop, so an address audit reading only the native
# attribute is blind to them.
ADDRESS_PROP_KEYS = (
    "address", "ip_address", "ipAddress", "ip",
    "host", "hostname", "hostName", "deviceAddress",
)


def _safe_getattr(obj: Any, name: str) -> Any:
    """getattr that swallows ANY exception, not just AttributeError.

    These attributes are properties on the Indigo objects, so a failing one
    raises whatever it likes. A props read must never propagate into a tool
    response — an unreliable read is the whole reason this module exists.
    """
    try:
        return getattr(obj, name, None)
    except Exception:
        return None


def _as_plain_dict(value: Any) -> Optional[Dict[str, Any]]:
    """Coerce an indigo.Dict (or anything mapping-like) to a plain dict.

    Returns None when the value is missing or not mapping-like, so the caller
    can tell "absent" from "present but empty".
    """
    if value is None:
        return None
    try:
        return dict(value)
    except Exception:
        return None


def device_props_with_source(dev) -> Tuple[Dict[str, Any], str]:
    """Return (props, source) for a device, preferring the reliable read.

    Order: globalProps[pluginId] -> pluginProps -> ownerProps.

    globalProps is first because it is the only one measured correct for every
    foreign device. pluginProps comes next because when it IS populated it is
    the owning plugin's live view. ownerProps is last because it can be stale.

    `source` is one of "globalProps", "pluginProps", "ownerProps" or "empty",
    and is what lets a caller report "no properties found" honestly instead of
    silently treating an empty read as "property absent".
    """
    if dev is None:
        return {}, "empty"

    plugin_id = _safe_getattr(dev, "pluginId") or ""
    if plugin_id:
        global_props = _safe_getattr(dev, "globalProps")
        if global_props is not None:
            try:
                scoped = global_props[plugin_id]
            except Exception:
                scoped = None
            props = _as_plain_dict(scoped)
            if props:
                return props, "globalProps"

    props = _as_plain_dict(_safe_getattr(dev, "pluginProps"))
    if props:
        return props, "pluginProps"

    # Last resort. Can lag the saved props, so only used when nothing else has
    # anything at all.
    props = _as_plain_dict(_safe_getattr(dev, "ownerProps"))
    if props:
        return props, "ownerProps"

    return {}, "empty"


def device_props(dev) -> Dict[str, Any]:
    """Return a device's plugin properties, reliably, as a plain dict."""
    return device_props_with_source(dev)[0]


def device_address(dev) -> str:
    """Return a device's network/bus address, native attribute or props.

    The native `dev.address` wins when set. Otherwise the first populated key
    in ADDRESS_PROP_KEYS is used, so devices whose plugin keeps the address in
    its own props are not invisible to address auditing.
    """
    native = _safe_getattr(dev, "address") or ""
    native = str(native).strip()
    if native:
        return native

    props = device_props(dev)
    for key in ADDRESS_PROP_KEYS:
        value = props.get(key)
        if value is None:
            continue
        value = str(value).strip()
        if value:
            return value
    return ""


# ── Credential masking ───────────────────────────────────────────────────────
#
# A device's props can hold its plugin's credentials: Email+ keeps the SMTP
# password in serverPassword, UniFiHealth the controller password in password.
# Both are marked secure="true" in their Devices.xml, which the Indigo client
# honours and a raw dict(dev) does not — every read-scope device tool returned
# them in clear. Masked here, where props leave the plugin.

MASK = "********"

# Which names mark a value as a credential, for device props, plugin settings
# and (strong words only) device states. Unmistakable words match anywhere in
# the name, so "serverpassword" is caught. The short, ambiguous ones must be a
# word of the name on their own, so "dahuaPass", "apiKey" and "userPin" are
# hidden but "pingInterval", "compass", "signalThreshold" and "assignedRoom"
# are not. Two of them need their neighbours: "pin" after a word that names a
# board connection ("gpioPin", "ledPin") is a pin number, not a PIN; and
# "auth" counts only as the last word ("basicAuth", not "authMode").
_STRONG = re.compile(r"password|passwd|passcode|passphrase|passkey|pincode|secret|token"
                     r"|apikey|credential|bearer|privatekey", re.I)
_WEAK = frozenset({"pass", "pin", "key", "pwd", "psk", "pw", "logins", "cookie", "otp"})
_HARDWARE_PIN = frozenset({"gpio", "led", "relay", "io", "input", "output", "data", "clock",
                           "sda", "scl", "button", "sensor", "trigger", "echo", "reset",
                           "enable", "power", "pwm", "analog", "digital", "tx", "rx", "pir",
                           "dht", "motor", "servo", "buzzer", "interrupt", "irq"})
_WORDS = re.compile(r"[A-Z]+(?=[A-Z][a-z])|[A-Z]?[a-z]+|[A-Z]+|\d+")


def is_secret_name(name: Any) -> bool:
    """Whether a setting's or prop's name marks its value as a credential."""
    text = str(name or "")
    if _STRONG.search(text):
        return True
    words = [w.lower() for w in _WORDS.findall(text)]
    for i, word in enumerate(words):
        if word == "pin" and i > 0 and words[i - 1] in _HARDWARE_PIN:
            continue
        if word in _WEAK:
            return True
    return bool(words) and words[-1] == "auth"


def is_secret_state_name(name: Any) -> bool:
    """A device state is hidden only for an unmistakable name ("pincode",
    "passkey", "token"...): states are what every reader comes for, and the
    short words would hide too many of them."""
    return bool(_STRONG.search(str(name or "")))


# A count of tokens is not a token. SigenEnergyManager's Battery Manager keeps
# its Octopus Happy Hour tokens in the state happyHourTokens (an integer, 4 on
# 07-12-2026) and the setting happyHourTokensRequired ("2"), and both read
# "********" because "token" is a strong word. A credential token is a long
# string; a count is a number. So a name whose ONLY credential word is "token"
# is shown when it holds an int or float, or text of one to four digits. Any
# other credential word in the name ("pinToken", "tokenSecret", "bearerToken"),
# a field the plugin marks secure, and any other value keep the mask.
_TOKEN = re.compile(r"token", re.I)
_SHORT_COUNT = re.compile(r"\d{1,4}")


def is_token_count(name: Any, value: Any) -> bool:
    """Whether a value whose name reads as a credential only because it says
    "token" is a count of tokens (shown) rather than a token (masked)."""
    text = str(name or "")
    if not _TOKEN.search(text) or is_secret_name(_TOKEN.sub("_", text)):
        return False
    if isinstance(value, bool):
        return False
    if isinstance(value, (int, float)):
        return True
    return isinstance(value, str) and bool(_SHORT_COUNT.fullmatch(value.strip()))


def as_mapping(value: Any) -> Optional[Dict[Any, Any]]:
    """A plain dict copy of anything that behaves as a mapping (keys() and
    item access), or None. indigo.Dict is not a dict subclass, so a test by
    type passed over nested settings on a real device and left them in clear."""
    if isinstance(value, dict):
        return value
    if isinstance(value, (str, bytes, bytearray)) or not hasattr(value, "keys") \
            or not hasattr(value, "__getitem__"):
        return None
    try:
        return {key: value[key] for key in value.keys()}
    except Exception:
        return None


def as_sequence(value: Any) -> Optional[list]:
    """A list copy of any non-text container that is not a mapping (it has a
    length and can be iterated), or None. indigo.List is not a list subclass."""
    if isinstance(value, (list, tuple)):
        return list(value)
    if isinstance(value, (str, bytes, bytearray)) or as_mapping(value) is not None:
        return None
    if not (hasattr(value, "__iter__") and hasattr(value, "__len__")):
        return None
    try:
        return list(value)
    except Exception:
        return None


def _worth_masking(value: Any) -> bool:
    """Anything but an empty value or a plain on/off flag."""
    if value is None or isinstance(value, bool):
        return False
    if isinstance(value, (str, bytes, bytearray)):
        return len(value) > 0
    for container in (as_mapping(value), as_sequence(value)):
        if container is not None:
            return len(container) > 0
    return True


# user:password@ inside a URL value (a camera's rtsp://user:pass@host/ address):
# the userinfo is masked and the rest of the URL kept. Everything from the
# "//" to the LAST "@" before the host is masked, so a password holding "/"
# or "@" is hidden whole (audit D7). The password may not hold "?", "#" or a
# space, which keeps an "@" in a query (?email=a@example.com) out of it, and one
# starting with digits then "/" is read as a port (host:8080/path), not a
# password. A user name may be empty (redis://:secret@host) but cannot hold
# "[" , so an IPv6 host ([::1]:8080) is never taken for one.
_URL_USERINFO = re.compile(
    r"(?i)\b([a-z][a-z0-9+.\-]*://)"
    r"([^/@\s:\[\]?#]*:(?!\d+(?:/|$))[^\s?#]*)"
    r"@(?=[^\s/@?#]+(?:[/?#\s]|$))")


def _mask_text(value: str, path: str, hidden: list, secure: FrozenSet[str]) -> str:
    """A string with the userinfo of any URL in it masked, and the credentials
    in JSON text masked; otherwise the string unchanged."""
    if value.lstrip()[:1] in ("{", "["):
        try:
            parsed = json.loads(value)
        except ValueError:
            parsed = None
        if parsed is not None:
            before = len(hidden)
            masked = mask_tree(parsed, secure, path, hidden)
            return json.dumps(masked) if len(hidden) > before else value
    if "@" in value and "://" in value:
        text, count = _URL_USERINFO.subn(lambda m: f"{m.group(1)}{MASK}@", value)
        if count:
            hidden.append(path[:-1] if path.endswith(".") else path)
            return text
    return value


def mask_tree(value: Any, secure: FrozenSet[str] = frozenset(), path: str = "",
              hidden: Optional[list] = None) -> Any:
    """A copy of a settings value with every credential replaced by MASK,
    through mappings, lists, mappings inside lists, strings holding JSON,
    the same held as bytes, and the user:password part of a URL. Containers
    are recognised by how they behave, not by type, so indigo.Dict and
    indigo.List are searched too. A value is hidden, whatever its type, when
    its own name is a credential name or a field the plugin marks secure.
    `hidden` collects the dotted names hidden (list items as name[0])."""
    hidden = [] if hidden is None else hidden
    mapping = as_mapping(value)
    if mapping is not None:
        out = {}
        for key, item in mapping.items():
            name = f"{path}{key}"
            named = is_secret_name(key) and not is_token_count(key, item)
            if (named or str(key) in secure) and _worth_masking(item):
                out[key] = MASK
                hidden.append(name)
            else:
                out[key] = mask_tree(item, secure, name + ".", hidden)
        return out
    sequence = as_sequence(value)
    if sequence is not None:
        base = path[:-1] if path.endswith(".") else path
        return [mask_tree(item, secure, f"{base}[{i}].", hidden)
                for i, item in enumerate(sequence)]
    if isinstance(value, str):
        return _mask_text(value, path, hidden, secure)
    if isinstance(value, (bytes, bytearray)):
        try:
            text = bytes(value).decode("utf-8")
        except UnicodeDecodeError:
            return value
        before = len(hidden)
        masked = _mask_text(text, path, hidden, secure)
        return masked.encode("utf-8") if len(hidden) > before else value
    return value

# The dict(dev) keys that carry props: the owner's view, the repaired read,
# the shared set, and globalProps, which holds EVERY plugin's props by id.
_PROP_BLOCKS = ("pluginProps", "ownerProps", "sharedProps")

_SECURE_LOCK = threading.Lock()
_SECURE_BY_PATH: Dict[str, Tuple[float, FrozenSet[str]]] = {}
# Bundle id -> the bundle's Contents folder, for every installed plugin.
_CONTENTS_BY_PLUGIN: Dict[str, str] = {}
# None = never scanned. Not 0.0: time.monotonic() counts from boot, so on a
# Mac up for less than _PLUGIN_RESCAN_SECONDS a 0.0 made the first scan look
# recent and skipped it, leaving secure="true" fields unmasked for the first
# minutes after every reboot (found by CI, whose runners are freshly booted).
_PLUGIN_SCAN_AT: Optional[float] = None
_PLUGIN_RESCAN_SECONDS = 300.0

# Test hook: a folder of .indigoPlugin bundles to use instead of Indigo's own.
PLUGINS_DIR_OVERRIDE: Optional[str] = None


def _plugins_dir() -> Optional[str]:
    if PLUGINS_DIR_OVERRIDE:
        return PLUGINS_DIR_OVERRIDE
    try:
        base = indigo.server.getInstallFolderPath()
    except Exception:
        return None
    return os.path.join(base, "Plugins") if isinstance(base, str) and base else None


def _contents_for(plugin_id: str) -> Optional[str]:
    """The Contents folder of the plugin with this bundle id. The map is
    rebuilt at most every _PLUGIN_RESCAN_SECONDS, when an id is missing."""
    global _PLUGIN_SCAN_AT
    path = _CONTENTS_BY_PLUGIN.get(plugin_id)
    if path is not None or (_PLUGIN_SCAN_AT is not None
                             and time.monotonic() - _PLUGIN_SCAN_AT < _PLUGIN_RESCAN_SECONDS):
        return path
    _PLUGIN_SCAN_AT = time.monotonic()
    folder = _plugins_dir()
    if not folder or not os.path.isdir(folder):
        return None
    found: Dict[str, str] = {}
    for entry in os.listdir(folder):
        if not entry.endswith(".indigoPlugin"):
            continue
        contents = os.path.join(folder, entry, "Contents")
        try:
            with open(os.path.join(contents, "Info.plist"), "rb") as fh:
                bundle_id = plistlib.load(fh).get("CFBundleIdentifier")
        except Exception:
            continue
        if bundle_id:
            found[str(bundle_id)] = contents
    _CONTENTS_BY_PLUGIN.clear()
    _CONTENTS_BY_PLUGIN.update(found)
    return found.get(plugin_id)


def _secure_fields(plugin_id: str, xml_name: str = "Devices.xml") -> FrozenSet[str]:
    """Field ids the plugin's Devices.xml (or PluginConfig.xml, for its
    settings) marks secure="true", cached by the file's path and mtime. Any
    failure gives an empty set: name-based masking still applies, so a broken
    lookup never un-masks anything."""
    if not plugin_id:
        return frozenset()
    try:
        with _SECURE_LOCK:
            contents = _contents_for(plugin_id)
            path = (os.path.join(contents, "Server Plugin", xml_name)
                    if contents else None)
            if not path or not os.path.isfile(path):
                return frozenset()
            mtime = os.stat(path).st_mtime
            cached = _SECURE_BY_PATH.get(path)
            if cached and cached[0] == mtime:
                return cached[1]
            ids = frozenset(
                str(el.get("id")) for el in ET.parse(path).iter()
                if el.get("id") and str(el.get("secure", "")).strip().lower() == "true")
            _SECURE_BY_PATH[path] = (mtime, ids)
            return ids
    except Exception:
        return frozenset()


def redact_props(props: Any, plugin_id: str = "", xml_name: str = "Devices.xml") -> Any:
    """A copy of one plugin's props with credential values replaced by MASK.

    A value is masked, whatever its type, when its key reads as a credential
    name, or when the owning plugin's Devices.xml (PluginConfig.xml for plugin
    settings) declares that field secure; dicts, lists and JSON text inside
    the props are searched the same way (see mask_tree)."""
    if as_mapping(props) is None:
        return props
    return mask_tree(props, _secure_fields(plugin_id, xml_name))


def redact_states(states: Any) -> Any:
    """A copy of a device's states with credential-named ones masked (a
    HomeKit bridge's setup code, a weather station's pass key); a count of
    tokens is shown (see is_token_count)."""
    if states is None:
        return states
    try:
        plain = dict(states)
    except Exception:
        return states
    return {k: (MASK if is_secret_state_name(k) and not is_token_count(k, v)
                and _worth_masking(v) else v)
            for k, v in plain.items()}


def redact_entity_data(data: Dict[str, Any]) -> Dict[str, Any]:
    """Mask credentials in the props blocks of a serialised variable or
    action group (dict(var) carries globalProps, pluginProps and sharedProps
    as a device does), in place."""
    if isinstance(data, dict):
        redact_device_data(data, "")
    return data


def redact_device_data(data: Dict[str, Any], plugin_id: str = "") -> Dict[str, Any]:
    """Mask credentials in every props block of a serialised device, and in
    its states, in place."""
    for block in _PROP_BLOCKS:
        if as_mapping(data.get(block)) is not None:
            data[block] = redact_props(data[block], plugin_id)
    gp = data.get("globalProps")
    if gp is not None:
        try:
            plain = {str(pid): _as_plain_dict(scoped) for pid, scoped in dict(gp).items()}
            data["globalProps"] = {pid: redact_props(scoped, pid) if scoped is not None else None
                                   for pid, scoped in plain.items()}
        except Exception:
            data["globalProps"] = {}
    if "states" in data:
        data["states"] = redact_states(data["states"])
    return data


def device_dict(dev) -> Dict[str, Any]:
    """dict(dev), with `pluginProps` repaired and its source recorded, and
    credential values masked (see redact_device_data).

    Drop-in replacement for `dict(dev)` anywhere a device is serialised for a
    tool response or the entity index. Adds `pluginPropsSource` so an empty
    result is explicit rather than being read as "this device has no props".
    """
    try:
        data = dict(dev)
    except Exception:
        return {}

    props, source = device_props_with_source(dev)
    data["pluginProps"] = props
    data["pluginPropsSource"] = source
    redact_device_data(data, str(_safe_getattr(dev, "pluginId") or ""))

    # Keep the derived address alongside the native one. Callers auditing
    # addresses should use this rather than `address`.
    try:
        data["resolvedAddress"] = device_address(dev)
    except Exception:
        pass

    return data
