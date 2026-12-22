#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    device_roles.py
# Description: What part a device plays in the house for the status views —
#              contact, motion, alarm, lock, thermostat — read from what Indigo
#              knows about it, not from words in its name.
# Author:      CliveS & Claude Opus 5.5
# Date:        24-09-2026
# Version:     1.0

"""
Until 3.0.2 home_status sorted devices by words in their names and treated
"on" as "open". Live on 24-09-2026 that listed a LOCKED front door lock and two
garage-door relays as open doors, filed "Front Door Motion" as a door, and
dropped an UNLOCKED lock altogether.

Indigo already says what a device is:
  * a sensor's `subType` is one of indigo.kSensorDeviceSubType
    ("Door/Window", "Motion", "Presence", "Water Leak", "Smoke", ...);
  * a lock is a relay whose props carry IsLockSubType (or subType "Lock"),
    and its onState True means LOCKED;
  * a thermostat is an indigo.ThermostatDevice.
Names are the last resort, and only for SENSORS that declare no subType, or one
in a plugin's own words — never for relays, dimmers or buttons, which is how the
false doors got in.
"""

import re
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

from .. import runtime_config

# The owner's list of contacts that read "on" when the door or window is shut
# (Configure > Doors that read backwards), as text: "id, id, ...".
REVERSED_CONTACTS_KEY = "contacts_on_when_shut"


# ── Reading a device's settings and sub-type ─────────────────────────────────
# The one copy: the confirm step (security/confirm_gate.py) uses these too, so
# the two parts of the plugin cannot disagree on what a lock or a door is.

def truthy(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in ("true", "1", "yes", "on")


def prop_dicts(device: Any) -> Iterable[Any]:
    for attr in ("ownerProps", "pluginProps"):
        props = getattr(device, attr, None)
        if props is not None:
            yield props
    gp = getattr(device, "globalProps", None)
    if gp is not None:
        for value in gp.values():
            if hasattr(value, "get"):
                yield value


def subtype_key(value: Any) -> str:
    """A sub-type as letters only, lower case: "Garage Controller",
    "garage-controller" and Indigo's enum form
    "kRelayDeviceSubType.GarageController, ui=Garage Door" all give
    "garagecontroller"."""
    text = str(value or "").split(",", 1)[0].rsplit(".", 1)[-1]
    return "".join(ch for ch in text if ch.isalpha()).lower()


def lock_state(device: Any) -> Optional[bool]:
    """True for a lock by its settings or its sub-type, False for a device
    that is plainly not one, None when its settings cannot be read."""
    if device is None:
        return False
    try:
        for props in prop_dicts(device):
            if truthy(props.get("IsLockSubType", False)):
                return True
    except Exception:                                          # noqa: BLE001
        return None
    return subtype_key(getattr(device, "subType", "")) == "lock"


def ids_in_text(text: Any) -> Set[int]:
    """Device ids separated by commas, semicolons, spaces or new lines.
    Anything that is not a whole number is ignored (the dialog checks them)."""
    return {int(word) for word in re.split(r"[,;\s]+", str(text or ""))
            if word.isascii() and word.isdigit()}


# ── What a device is ─────────────────────────────────────────────────────────

CONTACT, MOTION, PRESENCE, ALARM = "contact", "motion", "presence", "alarm"

# Sub-types by their letters (see subtype_key), so both "Carbon Monoxide" and
# Indigo's own name for it, "CO", are found.
_SUBTYPE_ROLES = {
    "doorwindow": CONTACT,
    "motion": MOTION,
    "presence": PRESENCE,
    "waterleak": ALARM, "gasleak": ALARM, "smoke": ALARM, "co": ALARM,
    "carbonmonoxide": ALARM, "glassbreak": ALARM, "tamper": ALARM,
}
# The rest of Indigo's own list, but for Binary and Zone, which say only "an
# on/off input". Those, and any words of its own a plugin writes as a sub-type
# ("Contact", "Smoke Detector"), are read as words.
_OTHER_SUBTYPES = {"analog", "humidity", "illuminance", "pressure", "temperature", "uv",
                   "vibration", "voltage"}
_INDIGO_SUBTYPES = set(_SUBTYPE_ROLES) | _OTHER_SUBTYPES
_OPENER_SUBTYPES = {"garagecontroller", "doorcontroller"}

# Words in a name or in a plugin's own sub-type. "Floodlight", "Outdoor",
# "Doorbell" and "Carbon Dioxide" are not a flood, a door, a door and carbon
# monoxide; a "Door Lock" sensor reads on when locked, or when unlocked. A
# "Water Sensor" with an on and off is there for a leak; one for the rain, a
# pool or a tank, or its level, need not be. And an alarm's battery, or whether
# it is switched on, is not the alarm.
_ALARM_WORDS    = re.compile(
    r"leak|smoke|carbon(?!\s*dioxide)|\bco\b|flood(?!\s*light)"
    r"|\bwater (?:sensor|detector|alarm)s?\b")
# Only at the end of a name: "Battery Room Smoke Alarm" is an alarm.
_NOT_THE_ALARM  = re.compile(
    r"\b(?:battery|batteries|enabled|armed|muted?|silenced|hush)"
    r"(?: (?:low|level|ok|status|state|warning))*\s*$")
_OTHER_WATER    = re.compile(
    r"\b(?:hot|cold|rain|pool|pond|plants?|tank|spa|tub|butt|barrel|well|soil|garden|fish"
    r"|aquarium|cistern|reservoir)\s+water (?:sensor|detector|alarm)s?\b"
    r"|\bwater (?:sensor|detector|alarm)s? (?:level|flow|temperature|pressure|count|test)\b")
_MOTION_WORDS   = re.compile(r"motion|\bpir\b")
_PRESENCE_WORDS = re.compile(r"presence|occupancy")
_CONTACT_WORDS  = re.compile(r"(?<!in)(?<!out)door(?!\s*(?:bell|lock))|window|contact|\breed\b")

# A door that keeps its own state in words. The state's name as letters only.
_DOOR_STATE_KEYS = {"doorstate", "doorstatus", "garagedoorstate", "garagedoorstatus",
                    "garagestate", "barrierstate", "barrierstatus", "gatestate", "gatestatus",
                    "dooropen"}
_DOOR_SHUT       = {"closed", "shut"}
_DOOR_NOT_SHUT   = {"open", "opened", "opening", "closing", "stopped", "moving", "stuck",
                    "ajar", "partlyopen", "partiallyopen", "partopen"}
# Words with which a lock says it has no sensor for its door, or has not found
# out whether it has one.
_NO_DOOR_SENSOR  = {"nosensor", "notfitted", "notknownyet"}

# These alone do not make a house door: a washing machine has a doorState too.
_PLAIN_DOOR_KEYS  = {"doorstate", "doorstatus", "dooropen"}
_HOUSE_DOOR_WORDS = re.compile(
    r"garage|\bgates?\b|barrier|opener|(?<!in)(?<!out)door(?!\s*bell)")
_APPLIANCE_WORDS  = re.compile(
    r"appliance|washer|washing|dryer|\boven\b|microwave|fridge|refrigerator|freezer")

# States in which a plugin says whether it can reach the device.
_ANSWERING_KEYS = ("online", "deviceOnline", "isOnline", "reachable", "availability", "available",
                   "connected")
# Those that speak of the sensor itself. For a phone or a person the others mean
# "away", which is an answer.
_OWN_LINK_KEYS  = ("deviceOnline", "availability")
_NOT_ANSWERING  = {"false", "offline", "unavailable", "unreachable", "no", "0"}


def _class_name(dev: Any) -> str:
    return type(dev).__name__


def states_of(dev: Any) -> Dict[str, Any]:
    """The device's states as a plain dict; {} when it has none."""
    states = getattr(dev, "states", None)
    if not states:
        return {}
    return {key: states[key] for key in states.keys()}


def text_bool(value: Any) -> Optional[bool]:
    """A state that means yes or no, or None when it says neither. Some
    plugins' states arrive as the words "True" and "False"."""
    if isinstance(value, (bool, int, float)):
        return bool(value)
    word = str(value if value is not None else "").strip().lower()
    if word in ("true", "yes", "on", "1"):
        return True
    if word in ("false", "no", "off", "0"):
        return False
    return None


def is_lock(dev: Any) -> bool:
    return _class_name(dev) == "RelayDevice" and lock_state(dev) is True


_LIGHT_WORDS = re.compile(r"\b(?:lights?|lamps?|bulbs?|(?:spot|flood|down|up|night)lights?|spots"
                          r"|lighting|lantern|chandelier|leds?)\b")


def is_light(dev: Any) -> bool:
    """A dimmer, or a switch that its own name calls a light."""
    kind, name = _class_name(dev), str(getattr(dev, "name", ""))
    return kind == "DimmerDevice" or (
        kind == "RelayDevice" and not is_lock(dev) and not is_door_opener(dev)
        and any(_LIGHT_WORDS.search(text) for text in (_spaced(name), _words_apart(name))))


def words_of_name(dev: Any) -> frozenset:
    return frozenset(re.findall(r"\w+", _words_apart(getattr(dev, "name", ""))))


def only_feeds_a_light(dev: Any, dimmers: List[frozenset]) -> bool:
    """A switch such as "Hall Lamp Plug" beside a dimmer "Hall Lamp". It gives
    that lamp its power, and stays on when the lamp is off. `dimmers` holds
    words_of_name for each dimmer."""
    words = words_of_name(dev)
    return any(len(lamp) > 1 and lamp < words for lamp in dimmers)


def is_thermostat(dev: Any) -> bool:
    return _class_name(dev) == "ThermostatDevice"


def is_door_opener(dev: Any) -> bool:
    """A garage or door controller: its on or off is the button, not the door."""
    return subtype_key(getattr(dev, "subType", "")) in _OPENER_SUBTYPES


def _is_button(dev: Any) -> bool:
    # A button or remote reports "on" for a press, not for an open door; live,
    # "Hall Garage Door Opener" (a z2m button) read as an open contact.
    type_id = str(getattr(dev, "deviceTypeId", "")).lower()
    return (any(w in type_id for w in ("button", "remote", "scene", "switch"))
            or any(w in subtype_key(getattr(dev, "subType", ""))
                   for w in ("button", "remote", "scene")))


def _spaced(text: Any) -> str:
    """Lower case with its words apart: "SmokeDetector", "smoke_detector" and
    "Smoke Detector" all give "smoke detector"."""
    text = re.sub(r"([a-z0-9])([A-Z])|([A-Z])(?=[A-Z][a-z])",
                  lambda m: f"{m[1]} {m[2]}" if m[1] else f"{m[3]} ", str(text or ""))
    return text.replace("_", " ").replace("-", " ").lower()


def _words_apart(name: Any) -> str:
    """Lower case, with "_" and "-" as spaces, and "LEDs" still one word."""
    return re.sub(r"[_-]", " ", str(name).lower())


def _role_in_words(text: str) -> Optional[str]:
    # Alarm and motion first: "Front Door Motion" is a motion sensor, not a door.
    if _ALARM_WORDS.search(text):
        plain = _OTHER_WATER.sub(" ", text)      # "Pool Water Sensor Leak" is an alarm
        return ALARM if _ALARM_WORDS.search(plain) and not _NOT_THE_ALARM.search(text) else None
    for words, role in ((_MOTION_WORDS, MOTION),
                        (_PRESENCE_WORDS, PRESENCE), (_CONTACT_WORDS, CONTACT)):
        if words.search(text):
            return role
    return None


def _can_be_on(dev: Any) -> bool:
    """False for a sensor that gives only a number: Indigo then holds no on or
    off at all. One that has an on/off but no reading yet can be on."""
    if on_state(dev) is not None:
        return True
    supports = getattr(dev, "supportsOnState", None)
    return bool(error_text(dev)) if supports is None else bool(supports)


def sensor_role(dev: Any) -> Optional[str]:
    """CONTACT, MOTION, PRESENCE, ALARM or None for a sensor; None for anything
    that is not a SensorDevice."""
    if _class_name(dev) != "SensorDevice":
        return None
    sub = subtype_key(getattr(dev, "subType", ""))
    if sub in _INDIGO_SUBTYPES:
        return _SUBTYPE_ROLES.get(sub)      # None: temperature, lux...
    # From here on it is a guess from words, so "Smoke Alarm Temperature", which
    # is only a number, must not count as an alarm that cannot be read.
    if _is_button(dev) or not _can_be_on(dev):
        return None
    name = _role_in_words(_words_apart(getattr(dev, "name", "")))
    if not sub:
        return name
    said = _role_in_words(_spaced(str(dev.subType).split(",", 1)[0].rsplit(".", 1)[-1]))
    # A sub-type that says nothing of doors, on a sensor named after one, may
    # mean a person seen or a bell pressed there: could_be_a_door lists it.
    return said or (None if name == CONTACT else name)


def may_be_a_contact(dev: Any) -> bool:
    """A door or window sensor, or a sensor whose type leaves room for one."""
    role = sensor_role(dev)
    return role == CONTACT or (
        role is None and _class_name(dev) == "SensorDevice"
        and subtype_key(getattr(dev, "subType", "")) not in _INDIGO_SUBTYPES)


def could_be_a_door(dev: Any) -> bool:
    """An on/off sensor whose type and name do not say what it watches. It may
    be a door ("Haustuer"), so an all-clear must not pass over it in silence."""
    return (may_be_a_contact(dev) and sensor_role(dev) is None
            and not _is_button(dev) and on_state(dev) is not None)


def door_state(dev: Any) -> Optional[Tuple[Optional[bool], str]]:
    """(is it shut, the state's own word) for a device with a state for a door,
    or None for one that has none or says it has no sensor for it. The first is
    None when the word is not one known to mean shut or not shut ("unknown", a
    number, "" for blank). It need not be a house door: see is_house_door."""
    found = []
    states = states_of(dev)
    for key, value in states.items():
        name = subtype_key(key)              # "doorState.open" gives "open"
        if name not in _DOOR_STATE_KEYS:
            continue
        word = str(value if value is not None else "").strip()
        if name == "dooropen" and text_bool(value) is not None:
            word = "open" if text_bool(value) else "shut"
        letters = "".join(ch for ch in word.lower() if ch.isalpha())
        if letters in _DOOR_SHUT:
            return True, word
        if letters in _DOOR_NOT_SHUT:
            return False, word
        if not {letters, subtype_key(states.get("doorSensor"))} & _NO_DOOR_SENSOR:
            found.append((None, word))
    return next((f for f in found if f[1]), found[0] if found else None)


def is_appliance(dev: Any) -> bool:
    """A washing machine, a dishwasher and the like: its door is not a way in."""
    return "cycleState" in states_of(dev) or bool(
        _APPLIANCE_WORDS.search(_spaced(getattr(dev, "deviceTypeId", ""))))


def is_house_door(dev: Any, sensors: Set[int]) -> bool:
    """Whether a device with a door's state, and no appliance, is a way into the
    house: by what it is, by its state's name, by its own name or type, or
    because its settings name one of `sensors` (the ids of contacts, door
    openers and locks)."""
    if sensor_role(dev) == CONTACT or is_door_opener(dev) or lock_state(dev):
        return True
    if any(subtype_key(key) in _DOOR_STATE_KEYS - _PLAIN_DOOR_KEYS for key in states_of(dev)):
        return True                          # its state's name says garage, gate or barrier
    said = _spaced(f"{getattr(dev, 'deviceTypeId', '')} {getattr(dev, 'name', '')}")
    if _HOUSE_DOOR_WORDS.search(said) and not _APPLIANCE_WORDS.search(said):
        return True
    return bool(ids_in_settings(dev) & sensors)


def ids_in_settings(dev: Any) -> Set[int]:
    """Every device id a device's own settings may name: whole numbers, alone
    or in a list. The caller keeps those that are contacts."""
    found: Set[int] = set()
    for props in prop_dicts(dev):
        for key in props.keys():
            value = props[key]
            if value is None or hasattr(value, "keys"):
                continue                     # a ticked box reads "True": no number
            if isinstance(value, (str, int, float)):
                found |= ids_in_text(int(value) if isinstance(value, float) else value)
            elif hasattr(value, "__iter__"):
                for item in value:
                    found |= ids_in_text(item)
    return found


def reversed_contact_ids() -> Set[int]:
    return ids_in_text(runtime_config.get(REVERSED_CONTACTS_KEY, ""))


def reversed_contacts_problem(text: Any, devices: Any) -> str:
    """What is wrong with the Configure field's text, or "" when it is fine."""
    unknown: List[str] = []
    not_contacts: List[str] = []
    for word in re.split(r"[,;\s]+", str(text or "").strip()):
        if not word:
            continue
        if not (word.isascii() and word.isdigit()) or int(word) not in devices:
            unknown.append(word)
            continue
        if not may_be_a_contact(devices[int(word)]):
            not_contacts.append(word)
    said = []
    if unknown:
        said.append("Not the id of a device: " + ", ".join(unknown[:5]) + ".")
    if not_contacts:
        said.append("Not a door or window sensor: " + ", ".join(not_contacts[:5]) + ".")
    return " ".join(said)


def on_state(dev: Any) -> Optional[bool]:
    try:
        return text_bool(dev.onState)
    except Exception:                                          # noqa: BLE001
        return None


def error_text(dev: Any) -> str:
    """The device's error, "" for none."""
    return str(getattr(dev, "errorState", "") or "").strip()


def why_not_known(dev: Any) -> str:
    """Why a device's reading cannot be trusted now, "" when it can."""
    if not getattr(dev, "enabled", True):
        return "disabled"
    if error_text(dev):
        return "in error"
    states = states_of(dev)
    keys = _OWN_LINK_KEYS if sensor_role(dev) == PRESENCE else _ANSWERING_KEYS
    for key in keys:
        if key in states and str(states[key]).strip().lower() in _NOT_ANSWERING:
            return "not answering"
    return ""


# ── Heating ──────────────────────────────────────────────────────────────────

_MODES = {
    "off": "off",
    "heat": "heat",
    "cool": "cool",
    "heatcool": "heat and cool",
    "auto": "heat and cool",
    "programheat": "heating programme",
    "programcool": "cooling programme",
    "programheatcool": "heating and cooling programme",
    "programauto": "heating and cooling programme",
}
# indigo.kHvacMode by number, as the state holds it (measured on Indigo).
_MODE_NUMBERS = ("off", "heat", "cool", "heatcool", "programheat", "programcool",
                 "programheatcool")


def _mode_key(dev: Any) -> str:
    """The mode as one of _MODES' keys, "" for none, or its own text."""
    states = states_of(dev)
    value = states.get("hvacOperationMode")
    if value is None:
        value = getattr(dev, "hvacMode", None)
    if value is None or isinstance(value, bool):
        return ""
    text = str(value).strip()
    try:
        number = int(float(text))
        return _MODE_NUMBERS[number] if 0 <= number < len(_MODE_NUMBERS) else text
    except (ValueError, OverflowError):
        pass
    key = "".join(ch for ch in text.rsplit(".", 1)[-1].lower() if ch.isalpha())
    key = key[4:] if key.startswith("hvac") else key
    return key if key in _MODES else text


def thermostat_mode(dev: Any) -> Optional[str]:
    """The mode in plain words; an unknown one as it reads; None for none."""
    key = _mode_key(dev)
    return _MODES.get(key, key) or None


def reading_text(states: Dict[str, Any], *keys: str) -> Optional[str]:
    """The first of these states that holds a value, in the text Indigo shows
    for it, which carries the unit the device uses. Without that text, the bare
    number: the unit is not known, so none is given."""
    for key in keys:
        value = states.get(key)
        if value is None or value == "":
            continue
        shown = str(states.get(f"{key}.ui") or "").strip()
        return shown or str(value)
    return None


def _number(states: Dict[str, Any], *keys: str) -> Optional[float]:
    for key in keys:
        try:
            return float(states[key])
        except (KeyError, TypeError, ValueError):
            continue
    return None


def _said_by_itself(dev: Any, flag: str, other_flag: str,
                    off_modes: Set[str]) -> Optional[bool]:
    """Whether it is running, from what the device itself says, or None."""
    states = states_of(dev)
    said = text_bool(states.get(flag))
    if said is not None:
        return said
    if text_bool(states.get(other_flag)) or _mode_key(dev) in off_modes:
        return False
    return None


def heating_is_worked_out(dev: Any) -> bool:
    """Is thermostat_is_heating's answer only that the setpoint is above the
    room, or not, because the thermostat does not say whether it calls for heat?"""
    return thermostat_is_heating(dev) is not None and _said_by_itself(dev, *_HEATER) is None


def _is_running(dev: Any, flag: str, other_flag: str, off_modes: Set[str],
                setpoint_keys: Tuple[str, ...], above: bool) -> Optional[bool]:
    if why_not_known(dev):
        return None
    states = states_of(dev)
    said = _said_by_itself(dev, flag, other_flag, off_modes)
    if said is not None:
        return said
    setpoint = _number(states, *setpoint_keys)
    room = _number(states, "temperatureInput1", "temperature")
    if setpoint is None or room is None:
        return None
    return setpoint > room if above else setpoint < room


_HEATER = ("hvacHeaterIsOn", "hvacCoolerIsOn", {"off", "cool", "programcool"})


def thermostat_is_heating(dev: Any) -> Optional[bool]:
    """True/False where the device can say, None where it cannot.

    Indigo's own flag comes first (the state hvacHeaterIsOn; heatIsOn is only a
    property, and reads False when the state is absent). Without it, a zone
    that is cooling, off or set to cool is not heating; failing that, it is
    heating when its setpoint is above the room. A setpoint on its own proves
    nothing: an idle zone sits at its frost setpoint."""
    return _is_running(dev, *_HEATER, ("setpointHeat", "heatSetpoint", "setpoint"), above=True)


def thermostat_is_cooling(dev: Any) -> Optional[bool]:
    """As thermostat_is_heating, for cooling. A thermostat with no cooling
    setpoint and no flag has nothing to cool with."""
    states = states_of(dev)
    if "hvacCoolerIsOn" not in states and _number(states, "setpointCool", "coolSetpoint") is None:
        return None if why_not_known(dev) else False
    return _is_running(dev, "hvacCoolerIsOn", "hvacHeaterIsOn",
                       {"off", "heat", "programheat"},
                       ("setpointCool", "coolSetpoint"), above=False)
