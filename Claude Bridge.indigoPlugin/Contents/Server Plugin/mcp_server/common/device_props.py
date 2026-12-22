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
from functools import lru_cache
from typing import Any, Callable, Dict, FrozenSet, Iterator, List, Optional, Tuple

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
    """Return a device's network/bus address, native attribute or props, as
    it is: compare with it, and show mask_text() of it, because an address can
    hold a login (rtsp://user:password@host).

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
#
# The rule has one home, here. Every reply, log line and history column that
# can carry somebody's settings asks one of four questions:
#   is_secret_name         a setting, a prop or a variable
#   is_secret_state_name   a device state, or its history column
#   is_secret_action_name  a field of an action, where a code is a door code
#   is_secret_message_name anything in a webhook message, which leaves the house
# tests/masking_table.py lists names and values with the expected answers, and
# every user of the rule is tested against that one list.
_STRONG = re.compile(r"password|passwd|passcode|passphrase|passkey|pincode|secret|token"
                     r"|api[_-]?key|credential|bearer|private[_-]?key"
                     r"|auth[_-]?(?:header|code)|authori[sz]ation|qr[_-]?code"
                     r"|setup[_-]?(?:code|uri|payload)|xhm"
                     r"|(?:pair(?:ing)?|install|activation|verification|recovery)[_-]?code", re.I)
_WEAK = frozenset({"pass", "pin", "key", "pwd", "psk", "pw", "logins", "cookie", "otp",
                   "pins", "keys", "signature"})
_HARDWARE_PIN = frozenset({"gpio", "led", "relay", "io", "input", "output", "data", "clock",
                           "sda", "scl", "button", "sensor", "trigger", "echo", "reset",
                           "enable", "power", "pwm", "analog", "digital", "tx", "rx", "pir",
                           "dht", "motor", "servo", "buzzer", "interrupt", "irq"})
_WORDS = re.compile(r"[A-Z]+(?=[A-Z][a-z])|[A-Z]?[a-z]+|[A-Z]+|\d+")
# Keys on a keyboard, not keys to a door.
_KEYBOARD = frozenset({"hot", "short", "arrow"})
# A short word is unmistakable after one of these, run together ("wifipass",
# "MQTTpw") or not ("wifi_pass"). They are listed, because a short ending alone
# would also catch "bypass", "compass" and "monkey".
_JOINED = re.compile(
    r"(?:wifi|wlan|wpa\d?|wep|mqtt|db|sql|smtp|imap|pop3?|e?mail|s?ftp|ssh|web|user|admin"
    r"|root|login|router|network|server|camera|cam|rtsp|api|app|aes|alarm|door|gate|garage"
    r"|lock|keypad|device|local|access|client|encryption|master|security|unlock|disarm"
    r"|homekit)"
    r"(?:keys?|pass|pwd|psk|pw|pins?)"
    r"|[a-z]+(?:pwd|psk)")
_LETTERS = re.compile(r"[a-z]+")


def _name_words(text: str) -> List[str]:
    return [w.lower() for w in _WORDS.findall(text)]


def _is_joined(rule: Any, text: str, words: List[str]) -> bool:
    """"wifipass", "WPAkey", "wifi_pass", "doorCode": a short word made plain
    by the one before it, run together or not."""
    return any(rule.fullmatch(run) for run in _LETTERS.findall(text.lower())) \
        or any(rule.fullmatch(a + b) for a, b in zip(words, words[1:]))


@lru_cache(maxsize=4096)
def _secret_setting(text: str) -> bool:
    if _STRONG.search(text):
        return True
    words = _name_words(text)
    for i, word in enumerate(words):
        before = words[i - 1] if i else ""
        if word in ("pin", "pins") and before in _HARDWARE_PIN:
            continue
        if word in ("key", "keys") and before in _KEYBOARD:
            continue
        if word in _WEAK:
            return True
    return (bool(words) and words[-1] == "auth") \
        or _is_joined(_JOINED, text, words) or _is_joined(_JOINED_CODE, text, words)


@lru_cache(maxsize=4096)
def _secret_state(text: str) -> bool:
    if _STRONG.search(text):
        return True
    # "userPinCount" says how many there are, in history's lower case as well.
    return not text.lower().endswith("count") and _is_joined(_JOINED, text, _name_words(text))


# Words that make a code an ordinary one: a postcode, not a door code.
_PLAIN_CODE = frozenset({"country", "post", "postal", "zip", "area", "dial", "error", "status",
                         "result", "return", "response", "exit", "colour", "color", "source",
                         "language", "currency", "weather", "http", "ir", "rf"})
# And words that make it the code of a door, a lock or an alarm, in the
# settings of a device as well as in an action's.
_CODE_OF = frozenset({"user", "lock", "unlock", "keypad", "door", "gate", "garage", "alarm",
                      "access", "entry", "arm", "disarm", "bypass", "duress", "security",
                      "master", "guest"})
_JOINED_CODE = re.compile(f"(?:{'|'.join(sorted(_CODE_OF))})(?:codes?|pins?)")


@lru_cache(maxsize=4096)
def _secret_action(text: str) -> bool:
    if _secret_setting(text):
        return True
    words = _name_words(text)
    return any(word in ("code", "codes") and (not i or words[i - 1] not in _PLAIN_CODE)
               for i, word in enumerate(words))


# In a message the two words may also stand the other way round or with a number
# between them ("codeLock", "lock 3 code"). The weather code or fault code of an
# ordinary sensor is sent.
@lru_cache(maxsize=4096)
def _secret_message(text: str) -> bool:
    return _secret_setting(text) or _tells_a_code(text)


@lru_cache(maxsize=4096)
def _tells_a_code(text: str) -> bool:
    words = [w for w in _name_words(text) if not w.isdigit()]
    return "oauth" in words or any(
        word in ("code", "codes") and not _CODE_OF.isdisjoint(words[max(i - 1, 0):i + 2])
        for i, word in enumerate(words))


# Words that name an ordinary reading as often as a secret: the key last
# pressed on a remote, a board's pin.
_TWO_MEANINGS = frozenset({"key", "keys", "pin", "pins", "signature"})
_A_DATE = re.compile(r"\d{4}-\d\d-\d\d(?:[T ]|$)")


@lru_cache(maxsize=4096)
def _says_no_more_than_key(text: str) -> bool:
    """Whether a word with two meanings is all that makes this name a secret
    one, or it is a count ("userPinCount")."""
    if text.lower().endswith("count"):
        return True
    words = _name_words(text)
    return not (_secret_state(text) or _tells_a_code(text) or _is_joined(_JOINED_CODE, text, words)
                or words[-1:] == ["auth"] or any(w in _WEAK - _TWO_MEANINGS for w in words))


def is_secret_name(name: Any) -> bool:
    """Whether a setting's or prop's name marks its value as a credential."""
    return _secret_setting(str(name or ""))


def is_secret_state_name(name: Any) -> bool:
    """A device state is hidden only for an unmistakable name ("pincode",
    "passkey", "wifiPass"...): states are what every reader comes for, and the
    short words alone would hide too many of them."""
    return _secret_state(str(name or ""))


# Four digits or more, with spaces or hyphens between them or not.
_FOUR_DIGITS = re.compile(r"(?<!\d)\d(?:[ -]?\d){3,}")


def names_a_code(name: Any) -> bool:
    """Whether a state's name says it is about the code of a door, a lock or an
    alarm: "userCode1", "guestPin", "pin". The number of a slot goes by such a
    name as often as the code itself ("lastUserCode" at 3)."""
    text = str(name or "")
    if text.lower().endswith("count"):
        return False
    words = _name_words(text)
    return _tells_a_code(text) or _is_joined(_JOINED_CODE, text, words) or any(
        word in ("pin", "pins") and (not i or words[i - 1] not in _HARDWARE_PIN)
        for i, word in enumerate(words))


def holds_a_code(value: Any) -> bool:
    """Whether a value has a code in it: four digits or more that are not a date."""
    mapping, sequence = as_mapping(value), as_sequence(value)
    if mapping is not None or sequence is not None:
        return any(holds_a_code(v) for v in (mapping.values() if mapping is not None else sequence))
    if value is None or isinstance(value, bool):
        return False
    text = str(value).strip()
    return not _A_DATE.match(text) and bool(_FOUR_DIGITS.search(text))


def hides_state(name: Any, value: Any) -> bool:
    """Whether a device state's value is a credential: its name is an
    unmistakable one and it is no count of tokens, or it holds the code of a
    door, a lock or an alarm. Replies, history and the value a trigger
    compares with all ask here."""
    if is_secret_state_name(name):
        return not is_token_count(name, value)
    return names_a_code(name) and holds_a_code(value)


def is_secret_action_name(name: Any) -> bool:
    """Whether a field of an ACTION holds a credential: as for a setting, and
    also a code with no more to its name than that ("code", "newCode"), which
    is what a lock or alarm action takes. Not a postcode, an error code or the
    like."""
    return _secret_action(str(name or ""))


def is_secret_message_name(name: Any) -> bool:
    """Whether a state or variable must not leave the house under this name: as
    for a setting, and also a lock's or an alarm's codes ("userCode",
    "bypass_code") and anything called authorization or oauth."""
    return _secret_message(str(name or ""))


def is_plain_reading(name: Any, value: Any) -> bool:
    """Whether a value under a name that only says key or pin is an ordinary
    one: "lastKeyPressed" at 3, "pinState" at "high". A code has four digits or
    more, and a key eight characters or more with a digit among them."""
    if not isinstance(value, (str, int, float)) or not _says_no_more_than_key(str(name or "")):
        return False
    text = str(value).strip()
    if _A_DATE.match(text):
        return True
    digits = re.sub(r"[\s-]", "", text)
    if digits.isdigit():
        return len(digits) < 4
    return len(text) < 8 or " " in text or not any(c.isdigit() for c in text)


# A count of tokens is not a token. SigenEnergyManager's Battery Manager keeps
# its Octopus Happy Hour tokens in the state happyHourTokens (an integer, 4 on
# 07-12-2026) and the setting happyHourTokensRequired ("2"), and both read
# "********" because "token" is a strong word. A credential token is a long
# string; a count is a number. So a name whose ONLY credential word is "token",
# and which says it counts them ("tokens", "tokenCount", "maxToken"), is shown
# when it holds an int or float, or text of one to four digits. One token
# ("accessToken") is hidden whatever it holds. Any other credential word in the
# name ("pinToken", "tokenSecret", "bearerToken"), a field the plugin marks
# secure, and any other value keep the mask.
_TOKEN = re.compile(r"token", re.I)
_COUNTS_TOKENS = re.compile(
    r"[Tt]okens(?![a-z])|TOKENS"
    r"|(?i:tokens?[_-]?(?:count|used|left|remaining|required|limit|total"
    r"|today|yesterday|week|month|year)"
    r"|(?:max|min|num|total)[_-]?tokens?)")
_SHORT_COUNT = re.compile(r"\d{1,4}")


def is_token_count(name: Any, value: Any) -> bool:
    """Whether a value whose name reads as a credential only because it says
    "token" is a count of tokens (shown) rather than a token (masked)."""
    text = str(name or "")
    if not _COUNTS_TOKENS.search(text) or is_secret_name(_TOKEN.sub("_", text)):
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


# The shapes a credential takes inside a longer text. Every pattern below either
# consumes what it looks at or is bounded in length, so the time taken grows in
# step with the text (a 250 KB action spec goes through here).
#
# A web or stream address, up to its query. The login in it is found by
# _without_login, and what follows a "?" by _QUERY.
_URL = re.compile(r"(?i)([a-z][a-z0-9+.\-]{0,30}://)([^\s?#]*)")
_HOST_ENDS = re.compile(r"[/@]")
_PORT = re.compile(r"\d+(?:/|$)")
# The same with a password that holds a "?" or a "#", which would otherwise end
# the address early. A port is digits, so host:8080?at=a@b is not one.
_ODD_LOGIN = re.compile(
    r"(?i)([a-z][a-z0-9+.\-]{0,30}://)[^/@\s:\[\]?#]{0,256}:(?!\d*[?#])[^/\s?#@]{0,256}"
    r"[?#][^\s/]{0,512}@")
# Where a name before the "@" with no password is itself a key as often as not.
# Elsewhere (ssh://user@host) it is only a user.
_LONE_LOGIN = ("http://", "https://", "rtsp://", "rtsps://")
# ?token=..., &api_key=..., "Server=x; Password=y" in a connection string (or
# "Password=y" at its start), and --password=... in a command. A value that
# starts with a quote is left to _HELD, though a backslash comes first.
_QUERY = re.compile(r"([?&#]|;[ \t]{0,4}|\A[ \t]{0,4}|(?<=\s)--)"
                    r"([A-Za-z0-9_.\-]{1,64})=(?!\\[\"'])([^&;\s#\"'<>]+)")
_QUERY_ONLY = frozenset({"appid", "app_id", "sig", "authkey"})
# A backslash before a quote that ends the value: another setting or flag follows.
_LAST_SLASH = r"\\(?=[\"'](?:[ \t]{0,4};[ \t]{0,4}[\w.\-]{1,64}=|[ \t]{1,4}--?[A-Za-z])|\n|\Z)"
# A value in quotes (group 3), which can hold a blank, a ";" and its own quote:
# doubled in a connection string, after a backslash in a command, and '\'' in a
# shell. No two of the choices can start alike, so a long text is read once.
# The closing quote may have been cut off.
_QUOTED = (r"(\\?[\"'])((?:\3(?:\\\3)?\3|(?!\3)(?:\\{3}[\"']|(?!\\{3}[\"'])(?:" + _LAST_SLASH
           + r"|(?!" + _LAST_SLASH + r")\\[^\n]|[^\\\n]))){1,512})(?:\3|\Z)")
# The same as _QUERY with a value in quotes, or in the braces ODBC uses for one.
_HELD = re.compile(
    r"(;[ \t]{0,4}|\A[ \t]{0,4}|(?<=\s)--)([A-Za-z0-9_.\-]{1,64})="
    r"(?:" + _QUOTED + r"|(\{(?:[^}\n]|\}\}){1,256}\}))")
# --password y in a command, with a blank before the value.
_FLAG = re.compile(
    r"((?:\A|(?<=\s))--([A-Za-z0-9_.\-]{1,64})[ \t]{1,4})"
    r"(?:" + _QUOTED + r"|([^\s\"'<>|;&(\-][^\s\"'<>|;&]*))")
# A flag that takes no password after it, or the name of something that holds one.
_PLAIN_FLAG = re.compile(r"(?i)(?:no|ask)[_-].*|.*[_-](?:stdin|file|path|prompt|limit|name)")
# What follows a flag in a sentence about it ("use --password to set one").
_FLAG_WORDS = frozenset({
    "a", "an", "and", "are", "argument", "as", "at", "but", "by", "can", "does", "flag", "for",
    "from", "has", "if", "in", "instead", "is", "it", "may", "means", "must", "not", "of", "on",
    "option", "or", "parameter", "setting", "should", "so", "that", "the", "then", "this", "to",
    "value", "was", "when", "which", "will", "with", "without"})
# "Pwd" is a password in a connection string, and the working folder elsewhere.
_CONNECTION = re.compile(
    r"(?i)(?:\A|[;\"'\s])(?:server|data source|host|uid|user id|user|username|dsn|driver"
    r"|database|initial catalog)[ \t]{0,4}=")
# A place kept for a value the script puts in holds no credential.
_FILLED_IN = re.compile(r"\{|%s|%\(")
# The same where braces can also hold a real value: {password}, {self.pwd},
# {0} and $PASSWORD name one, {ab} is one. $(...) and `...` are commands that
# fetch one.
_NAMES_ONE = re.compile(r"%s|%\(|\$\(|`|\{\d*\}|\{([A-Za-z_][\w.]*)[^{}]*\}$|\$\{?([A-Za-z_]\w*)\}?$")
# Between two strings of a script that joins them: "...;Password=" + word + ";...",
# after the quotes the script puts round the word, if it does.
_JOIN = re.compile(r"[\"']*[ \t]*(?:[+%&][ \t]|[,)\]](?:[\s,)\]:]|$)|\.format\b)")
# The header that carries a login. Its value has blanks, commas and quotes of
# its own (Digest, AWS), so where it ends is worked out in _mask_authorization.
_AUTHORIZATION = re.compile(
    r"(?i)(?<![a-z])authori[sz]ation(?P<named>[\"']?)\]?(?P<sep>[ \t]{0,4}[:=]{1,2}[ \t]{0,4})"
    r"(?:[bfru]{0,2}(?P<quote>[\"']))?")
_AUTH_SCHEME = re.compile(
    r"(?i)(?:basic|bearer|digest|token|jwt|api-?key|aws4-hmac-sha256|hawk|hmac|negotiate|ntlm"
    r"|oauth)(?:[ \t]{1,4}|$)")
_HEADER_ENDS = {'"': re.compile(r'(?<!\\)"|[\r\n]'), "'": re.compile(r"(?<!\\)'|[\r\n]"),
                "": re.compile(r"[\r\n]")}
_WORD_ENDS = re.compile(r"[\s\"',;&)}\]]")
_HEADER = re.compile(
    r"(?i)\b([a-z0-9\-]{1,40}-(?:token|secret)|x-[a-z0-9\-]{1,40}-key"
    r"|(?:api|auth|access|app|client|subscription)-key)"
    r"([\"']?[ \t]{0,4}[:=][ \t]{0,4}[\"']?(?:(?:basic|bearer|digest|token)[ \t]{1,4})?)"
    r"([^\s\"',;]+)")
_BEARER = re.compile(r"(?i)\b(bearer[ \t]{1,4})([a-z0-9._~+/=\-]{16,})")
_CURL_USER = re.compile(
    r"((?:^|(?<=\s))(?:-[a-zA-Z]{0,6}[uU]|--user|--proxy-user)(?:=|\s{0,8}))"
    r"(?:\"[^\"\n]{1,512}\"|'[^'\n]{1,512}'|[^\s\"':]{0,256}:\S+)")
# A HomeKit pairing address: whoever has it can pair with the bridge.
_HOMEKIT = re.compile(r"(?i)x-hm://[^\s\"'<>]*")


def _without_login(rest: str, scheme: str) -> str:
    """The part of an address after "scheme://" with the login masked.

    Everything up to the LAST "@" before the host is masked, so a password
    holding "/" or "@" is hidden whole. Text after a colon that is a port
    (host:8080/path) is not a password, a user name may be empty
    (redis://:secret@host), and an "@" in a path (/@user:abc/) is not a login."""
    at = rest.rfind("@")
    while at >= 0:
        stop = _HOST_ENDS.search(rest, at + 1)
        if (stop.start() if stop else len(rest)) > at + 1 and (not stop or stop.group() == "/"):
            break
        at = rest.rfind("@", 0, at)
    if at >= 0:
        user, colon, _ = rest[:at].partition(":")
        if colon and not re.search(r"[/\[\]]", user) and not _PORT.match(rest, len(user) + 1):
            return MASK + rest[at:]
    if scheme.lower() in _LONE_LOGIN:
        host = rest.partition("/")[0]
        at = host.rfind("@")
        if 0 < at < len(host) - 1:
            return MASK + rest[at:]
    return rest


def _mask_authorization(value: str) -> str:
    """A text with what follows every "Authorization:" masked. The name of a
    known scheme is kept. The value runs to its closing quote, or without one
    to the end of the line; after "=" or a quoted name (code) it is one word."""
    out, done = [], 0
    match = _AUTHORIZATION.search(value)
    while match:
        before = value[match.start() - 1:match.start()]
        quote = match["quote"] or (before if before in ("'", '"') and not match["named"] else "")
        one_word = not quote and (match["named"] or "=" in match["sep"])
        ends = (_WORD_ENDS if one_word else _HEADER_ENDS[quote]).search(value, match.end())
        stop = ends.start() if ends else len(value)
        scheme = _AUTH_SCHEME.match(value, match.end(), stop)
        start = scheme.end() if scheme else match.end()
        held = value[start:stop]
        shown = held if not held.strip() or _FILLED_IN.match(held) else MASK
        out += [value[done:start], shown]
        done = stop
        match = _AUTHORIZATION.search(value, stop)
    return "".join(out) + value[done:]


def _names_one(held: str) -> bool:
    """Whether a value only says where the credential will be put in."""
    match = _NAMES_ONE.match(held)
    if not match:
        return False
    name = match.group(1) or match.group(2)
    return name is None or is_secret_name(name)


def _mask_shapes(value: str, is_secret: Callable[[Any], bool]) -> str:
    """A string with every credential of a known shape masked."""
    # Searched for once: a text can hold any number of them.
    connection = "pwd" in value.lower() and bool(_CONNECTION.search(value))

    def held_value(m: "re.Match") -> str:
        mark, name, quote, quoted, braced = m.groups()
        if braced and mark == "--":
            return m.group(0)
        # A login header has been seen to already, and "Bearer " + key holds none.
        if _AUTHORIZATION.search(f"{name}=") and MASK not in (quoted or ""):
            return m.group(0)
        if not (is_secret_state_name(name) or ((connection or braced) and name.lower() == "pwd")) \
                or _names_one(braced or quoted) or (quoted and _JOIN.match(quoted)) \
                or is_token_count(name, quoted):
            return m.group(0)
        return f"{mark}{name}={MASK}"

    def flag(m: "re.Match") -> str:
        start, name, quote, quoted, word = m.groups()
        held = quoted or word
        if not is_secret_state_name(name) or _PLAIN_FLAG.fullmatch(name) or _names_one(held) \
                or (quoted and _JOIN.match(quoted)) or is_token_count(name, held):
            return m.group(0)
        # In a sentence, or "--password PASSWORD" in a list of the options.
        said = _name_words(word) if word and word.isupper() else []
        if word and (word.rstrip(".,:)!?").lower() in _FLAG_WORDS
                     or (said and set(said) <= set(_name_words(name)))):
            return m.group(0)
        return f"{start}{MASK}"

    def query(m: "re.Match") -> str:
        mark, name, held = m.groups()
        # Only in an address are the short names meant: the rest is also Python.
        secret = is_secret_state_name(name) if mark not in ("?", "&", "#") else (
            is_secret(name) or is_secret_name(name) or name.lower() in _QUERY_ONLY)
        if not secret or _FILLED_IN.match(held) or is_token_count(name, held):
            return m.group(0)
        return f"{mark}{name}={MASK}"

    def pwd(m: "re.Match") -> str:
        """The "Pwd=" of a connection string, asked only when there is one."""
        mark, name, held = m.groups()
        if name.lower() != "pwd" or _FILLED_IN.match(held):
            return m.group(0)
        return f"{mark}{name}={MASK}"

    def header(m: "re.Match") -> str:
        name, sep, held = m.groups()
        # A script that builds the header holds no credential here.
        if _FILLED_IN.match(held) or held.lower() in ("basic", "bearer", "digest", "f"):
            return m.group(0)
        # After "=" it may stand in an address: keep the parameters after it.
        cut = held.find("&") if "=" in sep else -1
        return f"{name}{sep}{MASK}{held[cut:] if cut >= 0 else ''}"

    if "://" in value:
        value = _HOMEKIT.sub(MASK, value)
        value = _ODD_LOGIN.sub(lambda m: f"{m.group(1)}{MASK}@", value)
        value = _URL.sub(lambda m: m.group(1) + (_without_login(m.group(2), m.group(1))
                                                 if "@" in m.group(2) else m.group(2)), value)
    if "=" in value:
        value = _QUERY.sub(query, value)
    if ":" in value or "=" in value:
        value = _mask_authorization(value)
        value = _HEADER.sub(header, value)
    lower = value.lower()
    if "bearer" in lower:
        value = _BEARER.sub(lambda m: m.group(1) + MASK, value)
    if "curl" in lower:
        value = _CURL_USER.sub(lambda m: m.group(1) + MASK, value)
    # Last, because these take out quotes and names the others look for. Here
    # they can only hide more.
    if "=" in value:
        value = _HELD.sub(held_value, value)
        value = _QUERY.sub(pwd, value) if connection else value
    if "--" in value:
        value = _FLAG.sub(flag, value)
    return value


def _mask_text(value: str, path: str, hidden: list, secure: FrozenSet[str],
               is_secret: Callable[[Any], bool] = is_secret_name) -> str:
    """A string with the credentials in JSON text, in web addresses, in
    Authorization headers and in curl commands masked; otherwise unchanged."""
    if value.lstrip()[:1] in ("{", "["):
        try:
            parsed = json.loads(value)
            before = len(hidden)
            masked = mask_tree(parsed, secure, path, hidden, is_secret)
            return json.dumps(masked) if len(hidden) > before else value
        except ValueError:
            pass
        except RecursionError:                  # nested too deep to look through
            hidden.append(path[:-1] if path.endswith(".") else path)
            return MASK
    text = _mask_shapes(value, is_secret)
    if text != value:
        hidden.append(path[:-1] if path.endswith(".") else path)
    return text


def mask_text(value: Any, is_secret: Callable[[Any], bool] = is_secret_name) -> Any:
    """One string with the credentials inside it masked (see _mask_text), for
    a value shown on its own. Anything but a string comes back as it is."""
    return _mask_text(value, "", [], frozenset(), is_secret) if isinstance(value, str) else value


# How a picture starts, as a data address or as base64 (PNG, JPEG, GIF, SVG, WebP).
_PICTURE = ("data:image/", "iVBORw0KGgo", "/9j/", "R0lGOD", "PHN2Zy", "UklGR")
_PICTURE_CHARS = 200


def _hidden(value: Any) -> str:
    """What stands in for a credential. A picture under a credential name (a
    pairing QR code) says that it is one, and how large."""
    if isinstance(value, str) and len(value) >= _PICTURE_CHARS and value.startswith(_PICTURE):
        return f"[image, {len(value)} characters]"
    return MASK


def mask_tree(value: Any, secure: FrozenSet[str] = frozenset(), path: str = "",
              hidden: Optional[list] = None,
              is_secret: Callable[[Any], bool] = is_secret_name) -> Any:
    """A copy of a settings value with every credential replaced by MASK,
    through mappings, lists, mappings inside lists, strings holding JSON,
    the same held as bytes, and the shapes _mask_shapes knows. Containers
    are recognised by how they behave, not by type, so indigo.Dict and
    indigo.List are searched too. A value is hidden, whatever its type, when
    its own name is a credential name or a field the plugin marks secure.
    `is_secret` is the name rule to use (is_secret_action_name for an action).
    `hidden` collects the dotted names hidden (list items as name[0])."""
    if value is None or isinstance(value, (bool, int, float)):
        return value
    hidden = [] if hidden is None else hidden
    mapping = as_mapping(value)
    if mapping is not None:
        out = {}
        for key, item in mapping.items():
            name = f"{path}{key}"
            named = hides_state(key, item) if is_secret is is_secret_state_name \
                else is_secret(key) and not is_token_count(key, item)
            if (named or str(key) in secure) and _worth_masking(item):
                out[key] = _hidden(item)
                hidden.append(name)
            else:
                out[key] = mask_tree(item, secure, name + ".", hidden, is_secret)
        return out
    sequence = as_sequence(value)
    if sequence is not None:
        base = path[:-1] if path.endswith(".") else path
        return [mask_tree(item, secure, f"{base}[{i}].", hidden, is_secret)
                for i, item in enumerate(sequence)]
    if isinstance(value, str):
        return _mask_text(value, path, hidden, secure, is_secret)
    if isinstance(value, (bytes, bytearray)):
        try:
            text = bytes(value).decode("utf-8")
        except UnicodeDecodeError:
            return value
        before = len(hidden)
        masked = _mask_text(text, path, hidden, secure, is_secret)
        return masked.encode("utf-8") if len(hidden) > before else value
    return value

# The dict(dev) keys that carry props: the owner's view, the repaired read,
# the shared set, and globalProps, which holds EVERY plugin's props by id.
_PROP_BLOCKS = ("pluginProps", "ownerProps", "sharedProps")

_SECURE_LOCK = threading.Lock()
# Settings file -> (stamp of every file read for it, its secure field ids,
# whether all of it could be read).
_SECURE_BY_PATH: Dict[str, Tuple[Dict[str, Any], FrozenSet[str], bool]] = {}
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


def _scan_bundles(folder: str) -> Dict[str, str]:
    """Bundle id -> Contents folder, for the bundles in one folder."""
    found: Dict[str, str] = {}
    try:
        entries = sorted(os.listdir(folder))
    except OSError:
        return found
    for entry in entries:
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
    return found


def _contents_for(plugin_id: str) -> Optional[str]:
    """The Contents folder of the plugin with this bundle id, enabled or
    disabled (Indigo moves a disabled bundle to "Plugins (Disabled)", and its
    devices keep their props). The map is rebuilt at once when the bundle has
    gone from where it was (renamed, moved, switched off), and otherwise at
    most every _PLUGIN_RESCAN_SECONDS, when an id is missing."""
    global _PLUGIN_SCAN_AT
    path = _CONTENTS_BY_PLUGIN.get(plugin_id)
    if path is not None and os.path.isdir(path):
        return path
    if path is None and _PLUGIN_SCAN_AT is not None \
            and time.monotonic() - _PLUGIN_SCAN_AT < _PLUGIN_RESCAN_SECONDS:
        return None
    _PLUGIN_SCAN_AT = time.monotonic()
    folder = _plugins_dir()
    if not folder:
        return None
    found = _scan_bundles(os.path.join(os.path.dirname(folder), "Plugins (Disabled)"))
    found.update(_scan_bundles(folder))
    _CONTENTS_BY_PLUGIN.clear()
    _CONTENTS_BY_PLUGIN.update(found)
    return found.get(plugin_id)


_TEMPLATE_TAGS = frozenset({"Template", "Template1", "Template2", "Template3", "Template4"})
# Comments in a JSON settings file; a string is matched too, so that a "//"
# inside one is left alone.
_JSON_COMMENT = re.compile(r'"(?:\\.|[^"\\])*"|//[^\n]*|/\*.*?\*/', re.S)


def _stamp(path: str) -> Any:
    """What tells one version of a file from the next; None when there is none."""
    try:
        st = os.stat(path)
    except FileNotFoundError:
        return None
    except OSError:
        return "unreadable"
    return (st.st_mtime_ns, st.st_size)


def _json_elements(node: Any, tag: str = "") -> Iterator[Tuple[str, Dict[str, str]]]:
    """(tag, attributes) of every element of a settings file kept as JSON,
    where an attribute is a key starting with "@"."""
    if isinstance(node, list):
        for item in node:
            yield from _json_elements(item, tag)
    elif isinstance(node, dict):
        yield tag, {k[1:]: str(v) for k, v in node.items() if k.startswith("@")}
        for key, item in node.items():
            if not key.startswith("@"):
                yield from _json_elements(item, key)


def _elements(path: str) -> List[Tuple[str, Dict[str, str]]]:
    """(tag, attributes) of every element of one settings file. Raises when
    the file cannot be read."""
    if path.endswith(".json"):
        with open(path, encoding="utf-8") as fh:
            text = _JSON_COMMENT.sub(
                lambda m: " " if m.group(0).startswith("/") else m.group(0), fh.read())
        return list(_json_elements(json.loads(text)))
    return [(el.tag, dict(el.attrib)) for el in ET.parse(path).iter()]


def _read_secure(folder: str, base: str) -> Tuple[Dict[str, Any], FrozenSet[str], bool]:
    """The secure field ids of one settings file, read as Indigo reads it: the
    .json form first, else the .xml, and the files its <Template file="...">
    elements bring in. Returns (stamps of every file looked at, ids, whether
    all of it was read)."""
    stamps: Dict[str, Any] = {}
    ids = set()
    complete = True
    root = os.path.realpath(folder) + os.sep

    def pick(name: str, inside: bool = True) -> Optional[str]:
        names = [name] if name.endswith((".json", ".xml")) else [name + ".json", name + ".xml"]
        for candidate in names:
            path = os.path.realpath(os.path.join(folder, candidate))
            if inside and not path.startswith(root):
                return None                     # a template outside the plugin
            stamps[path] = _stamp(path)
            if stamps[path] is not None:
                return path
        return None

    def take(path: str, field_id: str, templates: bool) -> bool:
        try:
            elements = _elements(path)
        except Exception:
            return False
        good = True
        for tag, attrs in elements:
            if attrs.get("id") and attrs.get("secure", "").strip().lower() == "true":
                ids.add(attrs["id"].replace("_FIELDID", field_id) if field_id else attrs["id"])
            if templates and tag in _TEMPLATE_TAGS and attrs.get("file"):
                part = pick(attrs["file"])
                good = bool(part) and take(part, attrs.get("id", ""), False) and good
        return good

    main = pick(base, inside=False)
    if main:
        complete = take(main, "", True)
        if not complete and main.endswith(".json"):
            other = pick(base + ".xml", inside=False)    # better these than none
            if other:
                take(other, "", True)
    return stamps, frozenset(ids), complete


def secure_fields_read(plugin_id: str, xml_name: str = "Devices.xml") -> Tuple[FrozenSet[str], bool]:
    """(field ids the plugin's Devices.xml, Actions.xml, Events.xml or
    PluginConfig.xml marks secure="true", whether that could be read).

    An empty set with True means the plugin marks none; with False it means
    nobody knows, and only the names of its settings can be judged. Cached
    until one of the files read changes."""
    if not plugin_id:
        return frozenset(), True
    try:
        with _SECURE_LOCK:
            contents = _contents_for(plugin_id)
            if not contents:
                return frozenset(), False
            folder = os.path.join(contents, "Server Plugin")
            if not os.path.isdir(folder):
                return frozenset(), False
            key = os.path.join(folder, xml_name)
            cached = _SECURE_BY_PATH.get(key)
            if cached is None or any(_stamp(p) != was for p, was in cached[0].items()):
                cached = _read_secure(folder, os.path.splitext(xml_name)[0])
                _SECURE_BY_PATH[key] = cached
            return cached[1], cached[2]
    except Exception:
        return frozenset(), False


def _secure_fields(plugin_id: str, xml_name: str = "Devices.xml") -> FrozenSet[str]:
    """The ids alone. Any failure gives an empty set: name-based masking still
    applies, so a broken lookup never un-masks anything."""
    return secure_fields_read(plugin_id, xml_name)[0]


def redact_props(props: Any, plugin_id: str = "", xml_name: str = "Devices.xml") -> Any:
    """A copy of one plugin's props with credential values replaced by MASK.

    A value is masked, whatever its type, when its key reads as a credential
    name, or when the owning plugin's Devices.xml (PluginConfig.xml for plugin
    settings) declares that field secure; dicts, lists and JSON text inside
    the props are searched the same way (see mask_tree)."""
    if as_mapping(props) is None:
        return props
    return mask_tree(props, _secure_fields(plugin_id, xml_name))


def redact_action_props(props: Any, plugin_id: str = "", xml_name: str = "Actions.xml") -> Any:
    """The settings of a plugin's action, or of its event (Events.xml), with
    credentials masked, the codes a lock or an alarm takes included."""
    return mask_tree(props, _secure_fields(plugin_id, xml_name),
                     is_secret=is_secret_action_name)


def _state_base(name: Any) -> str:
    """A state's name without the ".ui" of its display twin."""
    text = str(name)
    return text[:-3] if text.endswith(".ui") else text


def redact_states(states: Any) -> Any:
    """A copy of a device's states with credential-named ones masked (a
    HomeKit bridge's setup code, a weather station's pass key) and their .ui
    twins with them; a count of tokens is shown (see is_token_count). Text in
    the other states has the credentials inside it masked."""
    if states is None:
        return states
    try:
        plain = dict(states)
    except Exception:
        return states

    def secret(key: Any) -> bool:
        # The state itself says whether it is a count. Its twin only repeats
        # it, in words ("4 tokens"), and is judged only when it stands alone.
        base = _state_base(key)
        return hides_state(base, plain[base] if base in plain else plain[key])

    return {k: _hidden(v) if _worth_masking(v) and secret(k)
            else mask_tree(v, is_secret=is_secret_state_name)
            for k, v in plain.items()}


# A variable is always text, so a plain yes or no in one is a word.
_YES_OR_NO = frozenset({"true", "false", "yes", "no", "on", "off"})
_SMALL_NUMBER = re.compile(r"-?\d{1,3}(?:\.\d+)?")


def hides_variable(name: Any, value: Any) -> bool:
    """Whether a variable's name marks this value of it as a credential. Its
    owner chose the name, as with a setting, so the setting's rule is used and
    not the narrower one of states: "alarm_code" and "PIN" are hidden. A count
    of tokens, the yes or no of "wifi_password_set", and a number too small to
    be a code under a name that says no more than key ("key_light_level"), are
    not."""
    if not _worth_masking(value) or not is_secret_name(name) or is_token_count(name, value):
        return False
    text = str(value).strip()
    return text.lower() not in _YES_OR_NO and not (
        _SMALL_NUMBER.fullmatch(text) and _says_no_more_than_key(str(name or "")))


def shown_variable_value(name: Any, value: Any) -> Any:
    """A variable's value as a reply, the event log or the search index may
    show it: hidden when its name marks it as a credential (hides_variable),
    and otherwise without the login inside it. Only a key with admin is given
    the value itself, and only by asking for that variable by id (the
    dispatcher puts it back)."""
    if hides_variable(name, value):
        return _hidden(value)
    return mask_text(value, is_secret_state_name)


def shown_state_value(name: Any, value: Any) -> Any:
    """What a trigger or a condition compares a device state with, as a reply
    may show it: for a state that holds a credential it is the credential
    itself. A count of tokens is shown. It is device_history's rule."""
    if value and hides_state(name, value):
        return MASK
    return mask_tree(value, is_secret=is_secret_state_name)


VARIABLE_HIDDEN = ("The value is hidden, because the variable's name reads as a credential or the "
                   "value holds a login. A key with admin can read it with get_variable_by_id.")


def variable_dict(var: Any, say_so: bool = True) -> Dict[str, Any]:
    """dict(var) with its credentials hidden, its value among them. `masked`
    and `masked_note` say so when the value was hidden, unless `say_so` is
    off (the search index)."""
    data = redact_entity_data(dict(var))
    value = data.get("value")
    shown = shown_variable_value(data.get("name"), value)
    if shown != value:
        data["value"] = shown
        if say_so:
            data.update(masked=True, masked_note=VARIABLE_HIDDEN)
    return data


# dict(dev) repeats one state, the one shown in the client's list, under these.
_DISPLAY_VALUES = ("displayStateVal", "displayStateValRaw", "displayStateValUi")


def _redact_display(data: Dict[str, Any], raw_states: Any) -> None:
    """Hide the display value of a state that was itself hidden, in place."""
    raw, shown = as_mapping(raw_states) or {}, as_mapping(data.get("states")) or {}
    base = _state_base(data.get("displayStateId") or "")
    held = {str(v) for k, v in raw.items() if shown.get(k) != v and _worth_masking(v)
            and hides_state(_state_base(k), raw.get(_state_base(k), v))}
    for key in _DISPLAY_VALUES:
        value = data.get(key)
        if not _worth_masking(value):
            continue
        if base:
            secret = hides_state(base, raw.get(base, value))
        else:
            secret = str(value) in held
        data[key] = _hidden(value) if secret else mask_tree(value, is_secret=is_secret_state_name)


def redact_entity_data(data: Dict[str, Any]) -> Dict[str, Any]:
    """Mask credentials in the props blocks of a serialised variable or
    action group (dict(var) carries globalProps, pluginProps and sharedProps
    as a device does), in place."""
    if isinstance(data, dict):
        redact_device_data(data, "")
    return data


def redact_device_data(data: Dict[str, Any], plugin_id: str = "") -> Dict[str, Any]:
    """Mask credentials in every props block of a serialised device, in its
    states and the display value that repeats one of them, and a login in its
    address, in place."""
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
    raw_states = data.get("states")
    if "states" in data:
        data["states"] = redact_states(raw_states)
    _redact_display(data, raw_states)
    for key in ("address", "resolvedAddress"):
        if key in data:
            data[key] = mask_text(data[key])
    return data


def device_dict(dev) -> Dict[str, Any]:
    """dict(dev), with `pluginProps` repaired and its source recorded, and
    credential values masked (see redact_device_data).

    Drop-in replacement for `dict(dev)` anywhere a device is serialised for a
    tool response or the entity index. Adds `pluginPropsSource` so an empty
    result is explicit rather than being read as "this device has no props".
    Raises when the device cannot be read: {} would look like a device.
    """
    data = dict(dev)

    props, source = device_props_with_source(dev)
    data["pluginProps"] = props
    data["pluginPropsSource"] = source
    redact_device_data(data, str(_safe_getattr(dev, "pluginId") or ""))

    # Keep the derived address alongside the native one. Callers auditing
    # addresses should use this rather than `address`.
    try:
        data["resolvedAddress"] = mask_text(device_address(dev))
    except Exception:
        pass

    return data
