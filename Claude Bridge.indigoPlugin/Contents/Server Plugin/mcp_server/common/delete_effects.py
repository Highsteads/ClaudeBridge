#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    delete_effects.py
# Description: What else goes when a device, variable or folder is deleted
#              (deep review finding 35; variables from batch E, item X2). Indigo 2025.2 deletes, inside the one delete call,
#              every trigger that watches the deleted object and any trigger,
#              schedule or action group that acts on it or tests it (measured
#              08/09-10-2026 by the Conformance probes). The delete tools list
#              the watching triggers before the gate lets the delete through,
#              and read back afterwards which automations really went.
#              Whether later versions do the same is not measured, which is why the
#              reply reports what is gone rather than what should be.
# Author:      CliveS & Claude Opus 5.5
# Date:        07-12-2026
# Version:     1.1 (07-12-2026: variable_delete too; a variable's watching
#              triggers are those whose variableId is the variable)

from typing import Any, Dict, Iterable, List, Optional, Tuple

try:
    import indigo  # type: ignore
except ImportError:  # pragma: no cover - outside Indigo
    indigo = None

_COLLECTIONS = (("trigger", "triggers"), ("schedule", "schedules"),
                ("action_group", "actionGroups"))
_LIST_CAP = 50


def _objects(collection: Any) -> Iterable[Any]:
    """Each object of an Indigo collection, whether iterating gives objects
    or ids."""
    for item in collection:
        yield item if hasattr(item, "name") else collection[item]


def automation_snapshot() -> Optional[Dict[Tuple[str, int], str]]:
    """Every trigger, schedule and action group by (kind, id), or None when
    they cannot be read."""
    try:
        snap: Dict[Tuple[str, int], str] = {}
        for kind, attr in _COLLECTIONS:
            for obj in _objects(getattr(indigo, attr)):
                snap[(kind, int(obj.id))] = str(obj.name)
        return snap
    except Exception:
        return None


def note_removed(reply: Dict[str, Any], before: Optional[Dict[Tuple[str, int], str]]) -> None:
    """Add `also_deleted` to a successful delete reply: the automations that
    were there before the delete and are gone after it."""
    if not isinstance(reply, dict) or reply.get("success") is not True:
        return
    after = automation_snapshot() if before is not None else None
    if before is None or after is None:
        reply["also_deleted"] = None
        reply["also_deleted_note"] = ("Claude Bridge could not list the triggers, schedules "
                                      "and action groups around this delete, so it cannot "
                                      "say whether any went with it. Check list_triggers.")
        return
    gone = [{"kind": kind, "id": oid, "name": name}
            for (kind, oid), name in sorted(before.items(), key=lambda kv: kv[1].lower())
            if (kind, oid) not in after]
    reply["also_deleted"] = gone[:_LIST_CAP]
    if gone:
        reply["also_deleted_count"] = len(gone)
        reply["also_deleted_note"] = (
            f"Indigo deleted {len(gone)} automation(s) along with it, because they watched, "
            f"tested or acted on what was deleted. That cannot be undone.")


def watching_triggers(device_ids: Iterable[int], attr: str = "deviceId") -> List[Dict[str, Any]]:
    """Triggers whose event is a change on one of these devices (or, with
    attr="variableId", variables): the ones Indigo deletes with it. Empty
    when they cannot be read."""
    wanted = {int(d) for d in device_ids}
    found: List[Dict[str, Any]] = []
    try:
        for trig in _objects(indigo.triggers):
            obj_id = getattr(trig, attr, None)
            if isinstance(obj_id, int) and not isinstance(obj_id, bool) and obj_id in wanted:
                found.append({"id": int(trig.id), "name": str(trig.name)})
    except Exception:
        return []
    return found


def _variable_id(value: Any) -> Optional[int]:
    """A variable id from an id or an exact (case-insensitive, unique) name."""
    if isinstance(value, bool):
        return None
    try:
        vid = int(value)
        return vid if vid in indigo.variables else None
    except (TypeError, ValueError):
        pass
    wanted = str(value).strip().lower()
    hits = [v.id for v in _objects(indigo.variables) if str(v.name).lower() == wanted]
    return hits[0] if len(hits) == 1 else None


def _device_id(value: Any) -> Optional[int]:
    """A device id from an id or an exact (case-insensitive, unique) name."""
    if isinstance(value, bool):
        return None
    try:
        did = int(value)
        return did if did in indigo.devices else None
    except (TypeError, ValueError):
        pass
    wanted = str(value).strip().lower()
    hits = [d.id for d in _objects(indigo.devices) if str(d.name).lower() == wanted]
    return hits[0] if len(hits) == 1 else None


def refusal_note(tool_name: str, args: Dict[str, Any]) -> str:
    """A sentence for the delete gate's refusal naming the triggers that
    would go with the device, so they are known before confirm is sent.
    Empty when there are none or they cannot be read."""
    try:
        ids: List[int] = []
        attr = "deviceId"
        if tool_name == "variable_delete":
            vid = _variable_id(args.get("variable_id"))
            ids = [vid] if vid is not None else []
            attr = "variableId"
        elif tool_name == "delete_device":
            did = _device_id(args.get("device_id"))
            ids = [did] if did is not None else []
        elif tool_name == "delete_folder" and args.get("kind") == "device":
            folder = args.get("folder")
            fid = None
            for f in indigo.devices.folders:
                if str(f.id) == str(folder).strip() or \
                        str(f.name).lower() == str(folder).strip().lower():
                    fid = f.id
                    break
            if fid is not None:
                ids = [d.id for d in _objects(indigo.devices) if d.folderId == fid]
        if not ids:
            return ""
        trigs = watching_triggers(ids, attr)
        if not trigs:
            return ""
        names = ", ".join(f"'{t['name']}' ({t['id']})" for t in trigs[:10])
        more = f" and {len(trigs) - 10} more" if len(trigs) > 10 else ""
        return (f" Indigo will also delete {len(trigs)} trigger(s) that watch it: "
                f"{names}{more}.")
    except Exception:
        return ""
