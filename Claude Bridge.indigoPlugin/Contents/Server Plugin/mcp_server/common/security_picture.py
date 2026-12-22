#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    security_picture.py
# Description: The one place that says what is open, unlocked, moving or going
#              off, for the JSON views and the written report alike, with how
#              many of each kind it looked at.
# Author:      CliveS & Claude Opus 5.6
# Date:        22-12-2026
# Version:     1.0

"""
A person who asks "is the house locked up?" acts on the answer, so:
  * every sentence is built from counts of what was looked at. A house with no
    door sensor is told none was recognised, never that all doors are shut;
  * a device that is disabled, in error or not answering is named as not known,
    with what it last read, and never counted as shut, locked or quiet;
  * a door that keeps its own state speaks for the sensors named in its own
    settings: the sensor at the top of a garage door reads the other way round;
  * a contact the owner listed in Configure as reading "on" when shut is turned
    round here, and nowhere else needs to know.
"""

from typing import Any, Dict, Iterable, List, Optional

from . import device_roles as roles

# The lists, in the order a person needs them.
LISTS = ("active_alerts", "open_doors", "open_contacts", "unlocked_locks", "unread",
         "active_motion", "presence", "unclassified", "left_to_a_door")

_KINDS = {                      # kind: (count's name, notable word, quiet word)
    "alarm":    ("alarms", "going_off", "quiet"),
    "door":     ("doors", "open", "shut"),
    "contact":  ("contacts", "open", "shut"),
    "lock":     ("locks", "unlocked", "locked"),
    "motion":   ("motion", "moving", "still"),
    "presence": ("presence", "present", "absent"),
}
_NOTABLE_LIST = {"alarm": "active_alerts", "door": "open_doors", "contact": "open_contacts",
                 "lock": "unlocked_locks", "motion": "active_motion", "presence": "presence"}
# Not knowing one of these leaves the question "is it all shut?" open.
_MATTERS = ("alarm", "door", "contact", "lock")


def _judge(dev: Any, turned_round: set) -> Optional[tuple]:
    """(kind, is it in its notable state, extra fields) for a device that has a
    part in the picture, or None. The middle one is None when it cannot say."""
    role = roles.sensor_role(dev)
    if dev.id in turned_round and roles.may_be_a_contact(dev):
        on = roles.on_state(dev)
        return "contact", (None if on is None else not on), {}
    if role is not None:
        extra = {}
        if role == roles.ALARM and getattr(dev, "subType", ""):
            extra["type"] = str(dev.subType)
        return role, roles.on_state(dev), extra
    if type(dev).__name__ == "RelayDevice":
        lock = roles.lock_state(dev)
        if lock:                             # a lock's onState True means LOCKED
            on = roles.on_state(dev)
            return "lock", (None if on is None else not on), {}
        if lock is None:
            return "lock", None, {"why": "its settings could not be read, so it may be a lock"}
    return None


def _find_doors(devices: List[Any]) -> tuple:
    """The devices that keep a door's state, by id: the house's own doors, the
    sensors those speak for (with the door's name), doors with nothing to say
    whose they are, and the error for each device that could not be looked at.
    An appliance's door is in none of them."""
    doors, spoken_for, others, failed = {}, {}, {}, {}
    sensors, locks = set(), set()
    for dev in devices:
        try:
            if roles.is_lock(dev):
                locks.add(dev.id)
            elif roles.may_be_a_contact(dev) or roles.is_door_opener(dev):
                sensors.add(dev.id)
        except Exception as exc:                               # noqa: BLE001
            failed[dev.id] = exc
    for dev in devices:
        try:
            state = roles.door_state(dev)
            if state is None or roles.is_appliance(dev):
                continue
            shut, word = state
            if shut is None and roles.sensor_role(dev) == roles.CONTACT:
                continue                     # its own on or off says more
            used = roles.ids_in_settings(dev)
            if not word and (dev.id in locks or used & locks):
                continue                     # a lock with no reading of its door
            if roles.is_house_door(dev, sensors | locks):
                doors[dev.id] = state
                for did in used - locks:
                    spoken_for.setdefault(did, dev.name)
            elif word:
                others[dev.id] = state
        except Exception as exc:                               # noqa: BLE001
            failed[dev.id] = exc
    return doors, spoken_for, others, failed


def security_picture(devices: Iterable[Any]) -> Dict[str, Any]:
    """Every door, window, lock, alarm, motion and presence sensor, judged by
    what each device is (device_roles.py). See the note at the top."""
    picture: Dict[str, Any] = {name: [] for name in LISTS}
    counts = {name: {"total": 0, notable: 0, quiet: 0, "not_known": 0}
              for name, notable, quiet in _KINDS.values()}
    turned_round = roles.reversed_contact_ids()

    def add(dev, kind, notable, extra):
        name, notable_word, quiet_word = _KINDS[kind]
        entry = {"id": dev.id, "name": dev.name}
        entry.update({k: v for k, v in extra.items() if k != "why"})
        counts[name]["total"] += 1
        why = (extra.get("why") or roles.why_not_known(dev)
               or ("no state" if notable is None else ""))
        if kind == "alarm" and notable and why and why != "disabled":
            # An alarm that last read "on" is shown as going off even when its
            # sensor has since failed: the wrong way round costs too much.
            entry["why"] = why
            why = ""
        if why:
            counts[name]["not_known"] += 1
            entry.update(kind=kind, why=why)
            if notable is not None:
                entry["last_read"] = (notable_word if notable else quiet_word).replace("_", " ")
            picture["unread"].append(entry)
        elif notable:
            counts[name][notable_word] += 1
            picture[_NOTABLE_LIST[kind]].append(entry)
        else:
            counts[name][quiet_word] += 1

    devices = list(devices)
    doors, spoken_for, other_doors, failed = _find_doors(devices)
    for dev in devices:
        try:
            if dev.id in failed:
                raise failed[dev.id]
            if dev.id in doors:
                shut, word = doors[dev.id]
                extra = {"state": word}
                if shut is None:
                    extra["why"] = roles.why_not_known(dev) or f"its state reads {word or 'blank'!r}"
                add(dev, "door", None if shut is None else not shut, extra)
                if not roles.is_lock(dev):
                    continue
            elif roles.is_door_opener(dev):
                if dev.id not in spoken_for:
                    add(dev, "door", None, {
                        "why": "a door opener, whose on or off does not say where the door is"})
                continue
            judged = _judge(dev, turned_round)
            if judged is None:
                if not getattr(dev, "enabled", True):
                    continue
                if dev.id in other_doors:
                    shut, word = other_doors[dev.id]
                    picture["unclassified"].append({
                        "id": dev.id, "name": dev.name,
                        "on": None if shut is None else not shut, "state": word})
                elif roles.could_be_a_door(dev):
                    picture["unclassified"].append(
                        {"id": dev.id, "name": dev.name, "on": roles.on_state(dev)})
                continue
            if judged[0] == "contact" and dev.id in spoken_for:
                picture["left_to_a_door"].append(
                    {"id": dev.id, "name": dev.name, "door": spoken_for[dev.id]})
                continue
            add(dev, *judged)
        except Exception as exc:                               # noqa: BLE001
            picture["unread"].append({
                "id": getattr(dev, "id", None), "name": str(getattr(dev, "name", "a device")),
                "kind": "device", "why": f"could not be looked at ({type(exc).__name__})"})
    picture["unclassified"].sort(key=lambda e: not e["on"])       # on (maybe open) first
    picture["looked_at"] = counts
    return picture


# ── In words ─────────────────────────────────────────────────────────────────

def names_text(names: List[str], cap: Optional[int] = None) -> str:
    """"A, B and C", or "A, B and 7 more" past the cap."""
    names = [str(n) for n in names]
    if cap is not None and len(names) > cap:
        return ", ".join(names[:cap]) + f" and {len(names) - cap} more"
    if len(names) < 2:
        return "".join(names)
    return ", ".join(names[:-1]) + " and " + names[-1]


def _quiet_sentence(count: Dict[str, int], quiet: str, one: str, many: str, verb: str) -> str:
    """"All 6 door and window sensors read shut.", from the counts."""
    total, said = count["total"], count[quiet]
    if said == total:
        return f"The one {one} {verb}s {quiet}." if total == 1 else \
            f"All {total} {many} {verb} {quiet}."
    if said == 0:
        return ""
    return f"{said} of {total} {many} {verb}{'s' if said == 1 else ''} {quiet}."


def alarm_sentences(picture: Dict[str, Any], cap: Optional[int] = None) -> List[str]:
    """The alarms: what is going off, or how many were looked at."""
    count = picture["looked_at"]["alarms"]
    going = picture["active_alerts"]
    if going:
        said = [e["name"] + (f" ({e['why']}, so this may be old)" if e.get("why") else "")
                for e in going]
        return [f"⚠ **{'Alarm' if len(going) == 1 else f'{len(going)} alarms'} going off**: "
                f"{names_text(said, cap)}."]
    if not count["total"]:
        return ["No smoke, leak or other alarm sensor was recognised."]
    if count["total"] == 1 and count["quiet"]:
        return ["The one smoke, leak or other alarm sensor is quiet."]
    if count["quiet"] == count["total"]:
        return [f"All {count['total']} smoke, leak and other alarm sensors are quiet."]
    return [f"{count['quiet']} of {count['total']} smoke, leak and other alarm sensors "
            f"{'is' if count['quiet'] == 1 else 'are'} quiet."] if count["quiet"] else []


def not_known_sentence(entries: List[Dict[str, Any]], cap: Optional[int] = None) -> str:
    """Which doors, windows, locks and alarms could not be read, and why."""
    if not entries:
        return ""
    said = [f"{e['name']} ({e['why']}"
            + (f", last read {e['last_read']}" if e.get("last_read") else "") + ")"
            for e in entries]
    return (f"**{len(entries)} could not be read**, so "
            f"{'it is' if len(entries) == 1 else 'they are'} not counted as shut, locked or "
            f"quiet: {names_text(said, cap)}.")


def matters(entry: Dict[str, Any]) -> bool:
    """Whether not knowing this one leaves "is it all shut?" unanswered."""
    return entry.get("kind") in _MATTERS or entry.get("kind") == "device"


def security_in_words(picture: Dict[str, Any], cap: Optional[int] = None) -> List[str]:
    """The picture in sentences, worst first, each from the counts."""
    looked = picture["looked_at"]
    said = alarm_sentences(picture) if picture["active_alerts"] else []

    not_shut = [f"{e['name']}" + (f" ({e['state'].lower()})" if e["state"].lower() != "open" else "")
                for e in picture["open_doors"]] + [e["name"] for e in picture["open_contacts"]]
    if not_shut:
        said.append(f"**{len(not_shut)} open**: {names_text(not_shut, cap)}.")
    unlocked = [e["name"] for e in picture["unlocked_locks"]]
    if unlocked:
        said.append(f"**Unlocked**: {names_text(unlocked, cap)}.")
    unread = [e for e in picture["unread"] if matters(e)]
    said.append(not_known_sentence(unread, cap))

    if looked["doors"]["total"]:
        said.append(_quiet_sentence(looked["doors"], "shut",
                                    "door that reports its own state",
                                    "doors that report their own state", "read"))
    if looked["contacts"]["total"]:
        said.append(_quiet_sentence(looked["contacts"], "shut", "door or window sensor",
                                    "door and window sensors", "read"))
    elif looked["doors"]["total"]:
        said.append("No other door or window sensor was recognised.")
    else:
        said.append("No door or window sensor was recognised.")
    said.append(_quiet_sentence(looked["locks"], "locked", "lock", "locks", "read")
                if looked["locks"]["total"] else "No lock was found.")
    if not picture["active_alerts"]:
        said += alarm_sentences(picture)

    motion = looked["motion"]
    if picture["active_motion"]:
        said.append(f"Motion at {motion['moving']} of {motion['total']} motion "
                    f"sensor{'' if motion['total'] == 1 else 's'}: "
                    f"{names_text([e['name'] for e in picture['active_motion']], cap)}.")
    elif motion["still"]:
        said.append(f"No motion at the {motion['still']} motion "
                    f"sensor{'' if motion['still'] == 1 else 's'} that could be read.")
    elif not motion["total"]:
        said.append("No motion sensor was recognised.")
    if motion["not_known"]:
        said.append(f"{motion['not_known']} motion sensor"
                    f"{'' if motion['not_known'] == 1 else 's'} could not be read.")
    present = looked["presence"]
    if present["total"]:
        there = [e["name"] for e in picture["presence"]]
        said.append(
            f"{len(there) or 'None'} of {present['total']} presence "
            f"sensor{'' if present['total'] == 1 else 's'} (people, phones or rooms) "
            f"read{'s' if len(there) < 2 else ''} present"
            + (f": {names_text(there, cap)}." if there else ".")
            + (f" {present['not_known']} could not be read." if present["not_known"] else ""))
    vague = [f"{e['name']} ({e.get('state') or ('on' if e['on'] else 'off')})"
             for e in picture["unclassified"]]
    if vague:
        what = ("on/off or door sensor" if any("state" in e for e in picture["unclassified"])
                else "on/off sensor")
        said.append(f"{len(vague)} other {what}{'' if len(vague) == 1 else 's'} "
                    f"{'does' if len(vague) == 1 else 'do'} not say what "
                    f"{'it watches' if len(vague) == 1 else 'they watch'}, so "
                    f"{'it is' if len(vague) == 1 else 'they are'} not covered here: "
                    f"{names_text(vague, cap)}.")
    return [s for s in said if s]
