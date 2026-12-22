#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    delete_effects.py
# Description: What goes with a device, variable, automation or folder when it
#              is deleted. effects_of() is the one place that works it out. The
#              refusal that comes before confirm, the reply after the delete
#              and every deleting tool use it.
#              Measured on real Indigo:
#              - deleting a device or a variable also deletes the triggers that
#                watch it, a schedule with a condition on it, and an action
#                group whose only step uses it; deleting an action group deletes
#                the trigger whose only step runs it, also when the action
#                group itself went with a variable. What happens to one that
#                has other steps as well was not measured, so the wording is
#                "will go, or lose a step" (2025.2);
#              - deleting a device also deletes every device in its group,
#                unless autoDeleteSiblingDevices=False is given (2026.1.0);
#              - a copy made by duplicate joins the group of its original
#                (2026.1.0);
#              - going through indigo.devices leaves out a device that is not
#                configured, though it is there by id (2025.2). Such a device
#                is often one part of a group, so every id known beforehand is
#                looked up by id.
#              A lookup that fails is said, never read as "nothing goes".
# Author:      CliveS & Claude Opus 5.5
# Date:        07-12-2026
# Version:     1.1 (07-12-2026: variable_delete too; a variable's watching
#              triggers are those whose variableId is the variable)

import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Iterable, List, Optional, Set, Tuple

from . import names

try:
    import indigo  # type: ignore
except ImportError:  # pragma: no cover - outside Indigo
    indigo = None

from .arg_coercion import TRUE_WORDS

Key = Tuple[str, int]                    # (kind, id)

# kind -> (IOM namespace, collection, noun)
_KINDS = {"device":       ("device", "devices", "device"),
          "variable":     ("variable", "variables", "variable"),
          "trigger":      ("trigger", "triggers", "trigger"),
          "schedule":     ("schedule", "schedules", "schedule"),
          "action_group": ("actionGroup", "actionGroups", "action group")}
# getDependencies' own list names, in the order they are told to a person.
_DEPENDENCY_LISTS = (("triggers", "trigger"), ("schedules", "schedule"),
                     ("actionGroups", "action_group"), ("controlPages", "control_page"),
                     ("devices", "device"), ("variables", "variable"))
_AUTOMATIONS = ("trigger", "schedule", "action_group")
_WATCH_ATTR = {"device": "deviceId", "variable": "variableId"}

_LIST_CAP = 50      # also_deleted: the only record of what was lost
_NAME_CAP = 10      # every other list
_LOOKUP_CAP = 25    # getDependencies can be slow, and other callers wait for it
# Every measurement of what a delete takes read Indigo back 0.8 s later, so the
# reply allows it a moment: up to _GONE_WAIT for the object itself, and
# _SETTLE for an automation that used it and is still listed.
_GONE_WAIT = 1.0
_SETTLE = 0.5
_STEP = 0.1
# getGroupList can be slow too, and a folder asks once for each lone device.
# Past _GROUP_WAIT the rest of the folder's groups count as not read, and past
# _ASKING no more is looked up. Other callers wait for all of it.
_GROUP_WAIT = 5.0
_ASKING = 8.0
# Schedules Indigo makes and removes by itself for a delayed step. One that
# ends while a delete is running was not lost to the delete.
_INDIGOS_OWN = ("_delayed_action_", "_auto_enable_")


def _objects(collection: Any) -> Iterable[Any]:
    """Each object of an Indigo collection, whether iterating gives objects
    or ids."""
    for item in collection:
        yield item if hasattr(item, "name") else collection[item]


def _noun(kind: str, count: int = 1) -> str:
    return kind.replace("_", " ") + ("" if count == 1 else "s")


def _rows(found: Dict[Key, str], kinds: Iterable[str]) -> List[Dict[str, Any]]:
    return [{"kind": kind, "id": oid, "name": name}
            for wanted in kinds
            for (kind, oid), name in sorted(found.items(), key=lambda kv: kv[1].lower())
            if kind == wanted]


def _named(names: Dict[int, str]) -> str:
    """'A' (1), 'B' (2) and 3 more: at most ten names, always the count."""
    items = sorted(names.items(), key=lambda kv: kv[1].lower())
    text = ", ".join(f"'{name}' ({oid})" for oid, name in items[:_NAME_CAP])
    return text + (f" and {len(items) - _NAME_CAP} more" if len(items) > _NAME_CAP else "")


def _listed(found: Dict[Key, str]) -> str:
    """1 trigger: 'A' (1); 2 schedules: 'B' (2), 'C' (3)"""
    parts = []
    for _, kind in _DEPENDENCY_LISTS:
        some = {oid: name for (k, oid), name in found.items() if k == kind}
        if some:
            parts.append(f"{len(some)} {_noun(kind, len(some))}: {_named(some)}")
    return "; ".join(parts)


# ── Groups ───────────────────────────────────────────────────────────────────

def group_partners(device_id: int) -> Optional[Dict[int, str]]:
    """The other devices in this one's Indigo group, {id: name}. Empty when it
    stands alone, None when the group cannot be read."""
    try:
        ids = [int(i) for i in indigo.device.getGroupList(int(device_id))]
    except Exception:
        return None
    partners: Dict[int, str] = {}
    for oid in ids:
        if oid == int(device_id):
            continue
        try:
            partners[oid] = str(indigo.devices[oid].name)
        except Exception:
            partners[oid] = f"device {oid}"
    return partners


# ── What goes with it ────────────────────────────────────────────────────────

@dataclass
class Effects:
    """What deleting some objects of one kind reaches."""
    kind: str
    ids: List[int]
    # Triggers, schedules and action groups that will go, or lose a step.
    holders: Dict[Key, str] = field(default_factory=dict)
    # Control pages, and any device or variable, that refer to it.
    refers: Dict[Key, str] = field(default_factory=dict)
    # Devices grouped with it that are not being deleted.
    partners: Dict[int, str] = field(default_factory=dict)
    # Devices whose group could not be read.
    group_unknown: List[int] = field(default_factory=list)
    # What could not be found out, as whole sentences.
    unknown: List[str] = field(default_factory=list)


def _watching_triggers(kind: str, wanted: Set[int]) -> Dict[Key, str]:
    """Triggers whose event is a change of one of these devices or variables.
    Raises when they cannot be read."""
    found: Dict[Key, str] = {}
    for trig in _objects(indigo.triggers):
        obj_id = getattr(trig, _WATCH_ATTR[kind], None)
        if isinstance(obj_id, int) and not isinstance(obj_id, bool) and obj_id in wanted:
            found[("trigger", int(trig.id))] = str(trig.name)
    return found


def _is_argument_refusal(exc: Exception) -> bool:
    """True for Python's TypeError and Boost's ArgumentError: the call was
    turned away for its arguments, before it did anything."""
    return isinstance(exc, TypeError) or type(exc).__name__ == "ArgumentError"


def server_dependencies(namespace: str, oid: int) -> Any:
    """indigo.<namespace>.getDependencies() for this one object, as Indigo
    gives it. For a device Indigo adds what uses the rest of its group unless
    told not to, and the rest of the group is another question."""
    lookup = getattr(indigo, namespace).getDependencies
    if namespace != "device":
        return lookup(oid)
    try:
        return lookup(oid, includeGroupedElems=False)
    except Exception as exc:
        if not _is_argument_refusal(exc):
            raise
        return lookup(oid)


def _dependencies(kind: str, oid: int) -> Dict[Key, str]:
    """Indigo's own list of what uses this object. Raises when it cannot be
    read."""
    deps = server_dependencies(_KINDS[kind][0], oid)
    found: Dict[Key, str] = {}
    present = set(deps.keys())            # an empty reply means nothing uses it
    if present and not present & {name for name, _ in _DEPENDENCY_LISTS}:
        raise ValueError("Indigo's reply held none of its usual lists")
    for list_name, found_kind in _DEPENDENCY_LISTS:
        if list_name in present:
            for entry in deps[list_name] or ():
                found[(found_kind, int(entry["ID"]))] = str(entry["Name"])
    return found


def _add_what_runs_the_action_groups(found: Dict[Key, str], doomed: Set[Key],
                                     late: Callable[[], bool]) -> bool:
    """An action group that goes takes the trigger that runs it, so follow
    each one found, and any action group that adds. False when one could not
    be asked about, there were too many, or the time was up."""
    asked = set(doomed)
    for _ in range(_LOOKUP_CAP):
        todo = [key for key in found if key[0] == "action_group" and key not in asked]
        if not todo:
            return True
        if late():
            return False
        asked.add(todo[0])
        try:
            deps = _dependencies("action_group", todo[0][1])
        except Exception:
            return False
        found.update({key: name for key, name in deps.items() if key[0] in _AUTOMATIONS})
    return not [key for key in found if key[0] == "action_group" and key not in asked]


def _in_folder(device_id: int, folder_id: Optional[int]) -> bool:
    try:
        return folder_id is not None and indigo.devices[device_id].folderId == folder_id
    except Exception:
        return False


def _read_groups(out: Effects, folder_id: Optional[int]) -> None:
    """Fill in the devices grouped with these. One in the folder that is being
    deleted is one of these too, though Indigo's list may have left it out."""
    seen: Set[int] = set()
    start = time.monotonic()
    for oid in list(out.ids):
        if oid in seen:
            continue
        late = time.monotonic() - start > _GROUP_WAIT
        others = None if late else group_partners(oid)
        if others is None:
            out.group_unknown.append(oid)
            continue
        seen.update(others)
        for other, name in others.items():
            if other in out.ids:
                continue
            if _in_folder(other, folder_id):
                out.ids.append(other)
            else:
                out.partners[other] = name


def effects_of(kind: str, ids: Iterable[int], folder_id: Optional[int] = None) -> Effects:
    """What goes with these objects, or refers to them, or is grouped with
    them. `folder_id` is the folder being deleted with them, if one is. Never
    raises: what could not be read is in `unknown`."""
    start = time.monotonic()

    def late() -> bool:
        return time.monotonic() - start > _ASKING

    out = Effects(kind=kind, ids=[int(i) for i in ids])
    if kind == "device":
        _read_groups(out, folder_id)
        if folder_id is not None and folder_group_refusal(out):
            return out                    # it is refused, whatever else uses them
    wanted = out.ids
    doomed = {(kind, oid) for oid in wanted}
    found: Dict[Key, str] = {}
    if kind in _WATCH_ATTR and wanted:
        try:
            found.update(_watching_triggers(kind, set(wanted)))
        except Exception:
            out.unknown.append("Claude Bridge could not read the triggers, so it cannot say "
                               "which of them watch it.")
    failed = asked = 0
    for oid in wanted[:_LOOKUP_CAP]:
        if asked and late():
            break
        asked += 1
        try:
            found.update(_dependencies(kind, oid))
        except Exception:
            failed += 1
    if failed:
        what = "it" if len(wanted) == 1 else f"{failed} of the {_noun(kind, 2)}"
        out.unknown.append(f"Claude Bridge could not ask Indigo what uses {what}, so more may "
                           f"go than it can name.")
    if len(wanted) > asked:
        out.unknown.append(f"Claude Bridge asked Indigo about the first {asked} of "
                           f"{len(wanted)} {_noun(kind, 2)} only, so more may go than it can "
                           f"name.")
    if not _add_what_runs_the_action_groups(found, doomed, late):
        out.unknown.append("Claude Bridge could not find out what runs every action group that "
                           "may go, so more may go than it can name.")
    if out.group_unknown:
        what = "it is" if len(wanted) == 1 else f"{len(out.group_unknown)} of them are"
        out.unknown.append(f"Claude Bridge could not tell whether {what} grouped with "
                           f"other devices.")
    for key, name in found.items():
        if key in doomed or (key[0] == "device" and key[1] in out.partners):
            continue
        (out.holders if key[0] in _AUTOMATIONS else out.refers)[key] = name
    return out


def _partners_sentence(partners: Dict[int, str]) -> str:
    count = len(partners)
    return (f"{count} other device{'' if count == 1 else 's'} in its group "
            f"{'stays' if count == 1 else 'stay'}: {_named(partners)}.")


# ── The refusal, before confirm ──────────────────────────────────────────────

def _find_id(collection: Any, value: Any, noun: str) -> Optional[int]:
    """The id of the one object `value` means, or None."""
    obj = names.find(collection, value, noun).obj
    return None if obj is None else int(obj.id)


def folder_members(collection: Any, folder: Any) -> Dict[int, str]:
    """The objects in a folder, {id: name}."""
    return {int(o.id): str(o.name) for o in collection.iter() if o.folderId == folder.id}


def folder_group_refusal(effects: Effects) -> str:
    """Why a device folder cannot be deleted with its devices, or "". Indigo's
    folder delete has no argument that keeps the rest of a device's group."""
    if effects.kind != "device":
        return ""
    advice = ("Delete the devices one at a time with delete_device, which leaves the rest of "
              "the group alone, and then the empty folder.")
    if effects.partners:
        count = len(effects.partners)
        return (f"Devices in this folder are grouped with {count} "
                f"{_noun('device', count)} outside it, which Indigo may delete too: "
                f"{_named(effects.partners)}. {advice}")
    if effects.group_unknown:
        return (f"Claude Bridge could not tell whether {len(effects.group_unknown)} of the "
                f"folder's devices are grouped with devices outside it, which Indigo may "
                f"delete too. {advice}")
    return ""


def refusal_note(tool_name: str, args: Dict[str, Any]) -> str:
    """What the delete gate's refusal says would go with the object, so it is
    known before confirm is sent. Empty when nothing would, or the call would
    be refused anyway."""
    try:
        folder = None
        if tool_name == "delete_folder":
            kind = args.get("kind")
            # Read before the arguments are coerced, so "yes" and 1 count here.
            if kind not in ("device", "variable") or \
                    str(args.get("delete_children")).strip().lower() not in TRUE_WORDS + ("1.0",):
                return ""
            collection = getattr(indigo, _KINDS[kind][1])
            # The finder the delete itself uses, so the two agree.
            found = names.find_folder(collection.folders, args.get("folder"), f"{kind} folder")
            if found.several:
                return f" {found.why}."
            folder = found.obj
            ids = list(folder_members(collection, folder)) if folder is not None else []
        else:
            kind, value = {"delete_device": ("device", args.get("device_id")),
                           "variable_delete": ("variable", args.get("variable_id")),
                           "delete_automation": (args.get("kind"), args.get("id")),
                           }.get(tool_name, (None, None))
            allowed = _AUTOMATIONS if tool_name == "delete_automation" else _KINDS
            if kind not in allowed or value is None:
                return ""
            oid = _find_id(getattr(indigo, _KINDS[kind][1]), value, _noun(kind, 1))
            ids = [oid] if oid is not None else []
        if not ids:
            return ""
        effects = effects_of(kind, ids, folder.id if folder is not None else None)
        ids = effects.ids
        blocked = folder_group_refusal(effects) if folder is not None else ""
        if blocked:
            return f" With confirm it would still be refused. {blocked}"
        parts = []
        if folder is not None:
            parts.append(f"The folder holds {len(ids)} {_noun(kind, len(ids))}, which would "
                         f"be deleted.")
        if effects.holders:
            parts.append(f"With {'it' if len(ids) == 1 else 'them'}, these will go, or lose a "
                         f"step: {_listed(effects.holders)}.")
        if effects.refers:
            parts.append(f"These refer to {'it' if len(ids) == 1 else 'them'}: "
                         f"{_listed(effects.refers)}.")
        if effects.partners:
            parts.append(_partners_sentence(effects.partners))
        parts.extend(effects.unknown)
        return "".join(" " + part for part in parts)
    except Exception:
        return (" Claude Bridge could not work out what else would go with it, so check with "
                "get_dependencies before you confirm.")


# ── The delete itself, and the reply ─────────────────────────────────────────

def delete_one_device(effects: Effects, name: str) -> str:
    """Delete the one device `effects` is about and leave its group alone.
    Returns "", or why nothing was deleted."""
    did = effects.ids[0]
    try:
        indigo.device.delete(did, autoDeleteSiblingDevices=False)
        return ""
    except Exception as exc:
        if not _is_argument_refusal(exc) or did not in indigo.devices:
            raise
    # An older Indigo without the argument deletes the whole group, so the
    # plain call is only safe for a device known to stand alone.
    separate = (f"To take it out of its group first, run indigo.device.ungroupDevice({did}) "
                f"with execute_indigo_python, then delete it again.")
    if effects.partners:
        return (f"'{name}' was not deleted. This version of Indigo cannot delete one device of "
                f"a group on its own, so these would have gone too: "
                f"{_named(effects.partners)}. {separate}")
    if effects.group_unknown:
        return (f"'{name}' was not deleted. This version of Indigo deletes a device's whole "
                f"group with it, and Claude Bridge could not tell whether this one is in a "
                f"group. {separate}")
    indigo.device.delete(did)
    return ""


@dataclass
class Snapshot:
    """Every object by (kind, id), and the kinds that could not be read."""
    names: Dict[Key, str] = field(default_factory=dict)
    unread: Set[str] = field(default_factory=set)


def snapshot(effects: Effects) -> Snapshot:
    """What there is now. The objects `effects` is about, and the rest of
    their group, are looked up by id where the list leaves them out."""
    snap = Snapshot()
    for kind, (_, collection, _noun_) in _KINDS.items():
        try:
            snap.names.update({(kind, int(o.id)): str(o.name)
                               for o in _objects(getattr(indigo, collection))})
        except Exception:
            snap.unread.add(kind)
    for kind, oid in ([(effects.kind, i) for i in effects.ids]
                      + [("device", i) for i in effects.partners]):
        if (kind, oid) in snap.names:
            continue
        try:
            collection = getattr(indigo, _KINDS[kind][1])
            if oid in collection:
                snap.names[(kind, oid)] = str(collection[oid].name)
        except Exception:
            snap.unread.add(kind)
    return snap


def _settled_snapshot(effects: Effects) -> Snapshot:
    """What is left once Indigo has had a moment to finish the delete."""
    start = time.monotonic()
    while True:
        after = snapshot(effects)
        waited = time.monotonic() - start
        asked_left = any((effects.kind, oid) in after.names for oid in effects.ids)
        holder_left = any(key in after.names for key in effects.holders)
        if waited >= (_GONE_WAIT if asked_left else _SETTLE if holder_left else 0):
            return after
        time.sleep(_STEP)


def note_effects(reply: Dict[str, Any], effects: Effects, before: Snapshot) -> None:
    """Add to a delete's reply what went with it (also_deleted), what used it
    and is still there (still_there), what refers to it (refers_to_it) and the
    rest of its group (group_kept). All but refers_to_it is read back from
    Indigo, not assumed; so is the delete, and confirmed says whether it was
    seen to go. One still listed after a second is not a failure: a busy server
    may be slow to tell its plugins. A folder's deleted_children becomes the
    number that really went."""
    after = _settled_snapshot(effects)
    unread = before.unread | after.unread
    asked = {(effects.kind, oid) for oid in effects.ids}
    left_over = {oid: after.names[(kind, oid)] for kind, oid in asked
                 if (kind, oid) in after.names}
    if effects.kind in after.unread:
        _could_not_look(reply)
    _confirm(reply, left_over)
    if "deleted_children" in reply:
        reply["deleted_children"] = len(asked) - len(left_over)
    nothing_went = len(left_over) == len(asked)
    gone = {key: name for key, name in before.names.items()
            if key not in after.names and key not in asked and key[0] not in unread
            and not name.startswith(_INDIGOS_OWN)}
    rows = _rows(gone, ("device", "variable") + _AUTOMATIONS)
    reply["also_deleted"] = rows[:_LIST_CAP]
    notes = []
    if rows:
        reply["also_deleted_count"] = len(rows)
        count = len(rows)
        notes.append(f"Indigo deleted {count} other object{'' if count == 1 else 's'}"
                     f"{'' if nothing_went else ' along with it'}. That cannot be undone.")
    if unread:
        if not rows:
            reply["also_deleted"] = None      # an empty list would read as "nothing went"
        what = ", ".join(_noun(k, 2) for k in _KINDS if k in unread)
        notes.append(f"Claude Bridge could not list the {what} before and after this delete, "
                     f"so it cannot say whether any of them went too.")
    if notes:
        reply["also_deleted_note"] = " ".join(notes)

    holders = _rows({k: n for k, n in effects.holders.items() if k in after.names},
                    _AUTOMATIONS)
    if holders and not nothing_went:
        reply["still_there"] = holders[:_NAME_CAP]
        reply["still_there_count"] = len(holders)
        reply["still_there_note"] = ("These used what was deleted and are still there. They "
                                     "may have lost a step, so check them.")
    refers = _rows({k: n for k, n in effects.refers.items() if k not in gone},
                   ("control_page", "device", "variable"))
    if refers:
        reply["refers_to_it"] = refers[:_NAME_CAP]
        reply["refers_to_it_count"] = len(refers)
    if effects.partners and "device" not in unread:
        kept = {oid: name for oid, name in effects.partners.items()
                if ("device", oid) in after.names}
        reply["group_kept"] = [{"id": oid, "name": name}
                               for oid, name in sorted(kept.items())[:_NAME_CAP]]
        reply["group_kept_count"] = len(kept)
    if effects.unknown:
        reply["could_not_check"] = " ".join(effects.unknown)


def _could_not_look(reply: Dict[str, Any]) -> None:
    """Indigo took the delete, and what is left cannot be read."""
    reply["confirmed"] = False
    reply["message"] = ("Not confirmed: Indigo was asked to delete it, and Claude Bridge could "
                        "not read afterwards what is left. Look before you say that it has gone.")


def _confirm(reply: Dict[str, Any], left_over: Dict[int, str], what: str = "") -> None:
    """Set confirmed, and say what was asked for and is still listed."""
    reply["confirmed"] = reply.get("confirmed", True) and not left_over
    if left_over:
        one = len(left_over) == 1
        reply["message"] = (
            f"Not confirmed: Indigo was asked to delete {what}{_named(left_over)} and still lists "
            f"{'it' if one else 'them'}. It may only be slow, so look again before you say that "
            f"{'it has' if one else 'they have'} gone or ask for this again.")


def note_folder(reply: Dict[str, Any], collection: Any, folder: Any) -> None:
    """The same for the folder itself, once Indigo has had a moment."""
    start = time.monotonic()
    while True:
        try:
            left = {f.id: str(f.name) for f in collection.folders if f.id == folder.id}
        except Exception:
            return _could_not_look(reply)
        if not left or time.monotonic() - start >= _GONE_WAIT:
            break
        time.sleep(_STEP)
    if left and reply.get("confirmed", True):
        _confirm(reply, left, "the folder ")
    reply["confirmed"] = reply.get("confirmed", True) and not left


# ── A copy of a grouped device ───────────────────────────────────────────────

def separate_copy(source_id: int, copy_id: int) -> Dict[str, Any]:
    """Take a device's copy out of its original's group, and say how that
    went: {} when neither is in a group, else shares_group (true, false, or
    null for "could not tell") and group_note."""
    source, copy = group_partners(source_id), group_partners(copy_id)
    if source == {} and copy == {}:
        return {}
    before, joined = source, bool(copy)
    try:
        indigo.device.ungroupDevice(copy_id)
    except Exception:
        pass                              # the reads below say how it stands
    start = time.monotonic()
    while True:
        source, copy = group_partners(source_id), group_partners(copy_id)
        out = copy == {} and copy_id not in (source or {})
        if out or time.monotonic() - start >= _GONE_WAIT:
            break
        time.sleep(_STEP)
    if out:
        done = ("Indigo put the copy in the original's group. Claude Bridge has taken it out"
                if joined else "The copy is not in the original's group")
        note = f"{done}, so deleting the copy leaves the original alone."
        if before is None or source is None:
            note += (" Claude Bridge could not check that the original is still grouped with "
                     "the devices it was grouped with before.")
        else:
            lost = {i: n for i, n in before.items() if i != copy_id and i not in source}
            if lost:
                note += (f" But the original is no longer grouped with {_named(lost)}, as it "
                         f"was before. Group them again in the Indigo client.")
        return {"shares_group": False, "group_note": note}
    if copy is None:
        lead, shares = ("Claude Bridge could not tell whether the copy shares a group with "
                        "the original."), None
    else:
        others = copy or {source_id: "the original"}
        lead, shares = f"The copy still shares a group with {_named(others)}.", True
    return {"shares_group": shares,
            "group_note": (f"{lead} Deleting the copy in the Indigo client could delete the "
                           f"originals too. delete_device deletes only the one it is given.")}
