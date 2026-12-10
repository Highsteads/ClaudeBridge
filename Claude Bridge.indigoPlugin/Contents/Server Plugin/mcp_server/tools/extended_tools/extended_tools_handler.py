#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    extended_tools_handler.py
# Description: IOM-wrapping tools that fill the gaps in Claude Bridge's original
#              tool surface. Devices (CRUD + folder moves), variables (delete +
#              move), schedules (delete/duplicate/execute_now/etc), triggers,
#              action groups, sprinklers, thermostat fan mode, speed control,
#              server tools (speak/sunrise/sunset/getDeprecatedElems/etc),
#              control pages and a cross-plugin update checker.
# Author:      CliveS & Claude Opus 4.7
# Date:        20-11-2026
# Version:     1.1 (3.9.2: Z-Wave replies read cmdSuccess; turned-off refusals)
#
# Each method returns a dict shaped {"success": bool, ...}. The dispatch layer
# in mcp_handler.py wraps these with safe_json_dumps. Every method follows the
# same pattern used by system_tools_handler.py — try/except, structured result
# and log_tool_outcome on success — so logs match the rest of the plugin.

import logging
import math
import threading
from typing import Any, Dict, List, Optional, Tuple

try:
    import indigo
except ImportError:
    pass

from ..base_handler import BaseToolHandler, interface_refusal
from ...common import delete_effects
from typing import TYPE_CHECKING

if TYPE_CHECKING:   # type hint only — importing it here would be circular
    from ...adapters.indigo_data_provider import IndigoDataProvider
from ...common.control_page import PAGE_FLAGS_WITH_ACTIONS, describe_element
# One boolean coercion for the whole plugin. The name is kept because the
# handlers here (and a test) use it.
from ...toolsets._schema import coerce_bool as _coerce_bool


# ── ID coercion helper ──────────────────────────────────────────────────────

def _coerce_id(value) -> int:
    """Accept int or str (numeric) and return int. Raises ValueError otherwise."""
    # bool subclasses int, so True/False would sail through the isinstance check
    # below and act as IDs 1 and 0. That reaches the delete and folder-move tools,
    # and folder_id 0 is a REAL value (root), so a stray JSON false would be
    # silently accepted as a destination rather than rejected.
    if isinstance(value, bool):
        raise ValueError(f"Expected numeric ID, got {value!r}")
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    raise ValueError(f"Expected numeric ID, got {value!r}")


def _folder_refusal(collection, fid: int, kind: str) -> Optional[Dict[str, Any]]:
    """A refusal when folder `fid` is not one of this collection's folders
    (0, the top level, always is). Deep review U5: a folder id from another
    collection, or one that does not exist, went straight to moveToFolder."""
    if fid == 0:
        return None
    try:
        known = {int(f.id) for f in collection.folders}
    except Exception:
        return None          # cannot list them: let the move and the read-back decide
    if fid in known:
        return None
    a = "an" if kind[:1] in "aeiou" else "a"
    return {"success": False,
            "error": (f"Folder {fid} is not {a} {kind} folder, so nothing was moved. Use "
                      f"folder_id 0 for the top level, or {a} {kind} folder's id.")}


def _moved_reply(collection, oid: int, fid: int, kind: str, name: str) -> Dict[str, Any]:
    """Read the object's folder back after a move and report what it is."""
    try:
        now = collection[oid].folderId
    except Exception:
        now = None
    if now is None:
        return {"success": True, "folder_id": fid, "confirmed": False,
                "message": f"Asked to move {kind} '{name}' to folder {fid}",
                "note": "Claude Bridge could not read the folder back after the move."}
    if int(now) != fid:
        return {"success": False, "folder_id": int(now), "requested_folder_id": fid,
                "error": (f"The {kind} '{name}' is still in folder {now}, not {fid}, "
                          f"after the move.")}
    return {"success": True, "folder_id": fid, "confirmed": True,
            "message": f"Moved {kind} '{name}' to folder {fid}"}


def _whole_number(value, name: str) -> int:
    """A whole number from an int, a whole float or a numeric string. A
    fraction, a boolean or anything that is not a finite number raises
    ValueError naming the argument: int() silently cut 2.7 to 2, and sent the
    cut value as if it had been asked for (finding 131)."""
    if isinstance(value, bool):
        raise ValueError(f"{name} must be a whole number, got {value!r}")
    if isinstance(value, int):
        return value
    try:
        number = float(str(value).strip()) if isinstance(value, str) else float(value)
    except (TypeError, ValueError):
        raise ValueError(f"{name} must be a whole number, got {value!r}") from None
    if not math.isfinite(number) or number != int(number) or (
            isinstance(value, str) and "_" in value):
        raise ValueError(f"{name} must be a whole number, got {value!r}")
    return int(number)


# ── Z-Wave and ping replies ─────────────────────────────────────────────────
#
# What Indigo 2025.2 answers, measured against a real Z-Wave controller on
# 19-11-2026:
#   * sendConfigParm and sendRaw with waitUntilAck=True:
#       {"cmdSuccess": True, "endpoint": 1 or None, "nodeId": <node>,
#        "queuedForNextWake": False}
#   * the same calls without waiting: None
#   * indigo.device.ping: {"Success": True, "TimeDelta": 16}
# The waited sendConfigParm was measured in its nodeId= form. This tool calls
# it with device=, and that form's reply is taken to be the same by inference.
# Until 3.9.2 the config tool read only Success, which that reply does not
# carry, so a waited set reported "no acknowledgement flag".
# Success, success and TimeDelta are still read: ping answers them, and so may
# another server or an older Indigo. Not measured: a failed waited send, and a
# send to a sleeping device. queuedForNextWake was False in every reply seen,
# so what True means is read from its name alone.

def _reply_dict(reply) -> Dict[str, Any]:
    """A reply as a plain dict; None (an unwaited send) becomes {}.

    The reply's type was not recorded; it may be an indigo.Dict, which is not
    a dict subclass. Read it through keys(), which an indigo.Dict has, before
    trying to iterate it."""
    if reply is None:
        return {}
    if isinstance(reply, dict):
        return dict(reply)
    try:
        return {k: reply[k] for k in reply.keys()}
    except Exception:
        pass
    try:
        return {k: reply[k] for k in reply}
    except Exception:
        return {"raw": str(reply)}


def _reply_flag(value) -> Optional[bool]:
    """A reply's flag as True, False or None (absent or unreadable)."""
    if value is None:
        return None
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    text = str(value).strip().lower()
    if text in ("true", "yes", "1"):
        return True
    if text in ("false", "no", "0"):
        return False
    return None


def _first_present(detail: Dict[str, Any], *keys):
    for key in keys:
        if detail.get(key) is not None:
            return detail[key]
    return None


def read_zwave_reply(reply) -> Dict[str, Any]:
    """What a Z-Wave sender or ping answered, in one shape.

    acknowledged: Indigo's cmdSuccess, else Success or success; None if the
    reply carries none of them. queued_for_next_wake: queuedForNextWake, or
    None. time_delta_ms: TimeDelta (ping), or None. detail: the reply itself."""
    detail = _reply_dict(reply)
    return {
        "acknowledged":         _reply_flag(_first_present(detail, "cmdSuccess", "Success",
                                                           "success")),
        "queued_for_next_wake": _reply_flag(detail.get("queuedForNextWake")),
        "time_delta_ms":        _first_present(detail, "TimeDelta", "timeDelta"),
        "detail":               detail,
    }




def _readback(collection, elem_id, attr: str, expected):
    """Re-fetch an element and return (actual_value, matched_expected).

    Writes to an object owned by ANOTHER plugin can fail WITHOUT raising —
    replacePluginPropsOnServer is silently ignored, and replaceOnServer can be
    rejected or overridden by the owning plugin. So the requested value is never
    evidence that the write landed; only a re-read is. On a fetch failure this
    returns (None, False) rather than assuming success.

    Mirrors the pattern already used by schedule_control_handler.update_*.
    """
    try:
        actual = getattr(collection[elem_id], attr)
    except Exception:
        return None, False
    return actual, actual == expected


def _deps_to_plain(deps) -> Dict[str, Any]:
    """Deep-convert an indigo.Dict of dependents to plain JSON-friendly types.

    getDependencies() returns an indigo.Dict keyed
    actionGroups/controlPages/devices/schedules/triggers/variables, whose VALUES
    are indigo.List objects of indigo.Dict entries ({"ID":.., "Name":..}). A
    shallow dict(deps) leaves those values as indigo.List, which the JSON encoder
    serialises to {} via its __dict__ fallback — so every dependency list came
    back EMPTY and the "useful before deleting" check always said "no dependents".
    Convert each entry explicitly.
    """
    out: Dict[str, Any] = {}
    for key, lst in (dict(deps) if deps else {}).items():
        items = []
        for entry in (lst or []):
            try:
                items.append(dict(entry))
            except (TypeError, ValueError):
                items.append({"ID": getattr(entry, "id", None),
                              "Name": getattr(entry, "name", str(entry))})
        out[key] = items
    return out


class ExtendedToolsHandler(BaseToolHandler):
    """All the IOM wrappers added in v2.5.0."""

    # With Interfaces > Z-Wave turned off, Indigo 2025.2 refused these calls
    # with InterfaceError "interface Z-Wave is not enabled" and sent nothing
    # (measured 19-11-2026). stopNetworkOptimize and exitInclusionExclusionMode
    # were measured as this tool calls them. sendConfigParm was measured in its
    # nodeId= form and this tool uses device=; sendRaw's device= form raised the
    # same, so the device= config set is taken to as well (inference). Not
    # measured, so not listed: startNetworkOptimize, enterInclusionMode,
    # enterExclusionMode and indigo.device.ping. They still get the refusal,
    # without the words "Nothing was sent".
    SENT_NOTHING_MEASURED = frozenset({
        "zwave_send_config_parameter",
        "zwave_stop_network_optimize",
        "zwave_exit_inclusion_exclusion_mode",
    })

    def __init__(
        self,
        data_provider: "IndigoDataProvider",
        logger: Optional[logging.Logger] = None,
    ):
        super().__init__(tool_name="extended_tools", logger=logger)
        self.data_provider = data_provider

    def _settled(self, attr: str, device_id: int, previous: Any) -> Dict[str, Any]:
        """Wait briefly for a device attribute to move after a command and say
        what it reads now, rather than reporting the command as the result."""
        poll = getattr(self.data_provider, "_poll_for_change", None)
        current = previous
        if callable(poll):
            try:
                current = poll(device_id, attr, previous)
            except Exception:
                current = previous
        return {"previous": previous, "current": current, "changed": current != previous}

    # ════════════════════════════════════════════════════════════════════════
    # Device CRUD + folder operations
    # ════════════════════════════════════════════════════════════════════════

    def delete_device(self, device_id) -> Dict[str, Any]:
        """Permanently delete a device. Cannot be undone."""
        self.log_incoming_request("delete_device", {"device_id": device_id})
        try:
            did = _coerce_id(device_id)
            dev = indigo.devices[did]
            name = dev.name
            before = delete_effects.automation_snapshot()
            indigo.device.delete(did)
            msg = f"Deleted device '{name}' (ID {did})"
            self.log_tool_outcome("delete_device", True, msg)
            reply = {"success": True, "device_id": did, "name": name, "message": msg}
            delete_effects.note_removed(reply, before)
            return reply
        except Exception as exc:
            return self.handle_exception(exc, "delete_device")

    def duplicate_device(self, device_id, new_name: Optional[str] = None) -> Dict[str, Any]:
        """Duplicate a device. If new_name omitted, Indigo uses 'Copy of <name>'."""
        self.log_incoming_request("duplicate_device", {"device_id": device_id, "new_name": new_name})
        try:
            did = _coerce_id(device_id)
            kwargs = {"duplicateName": new_name} if new_name else {}
            new_dev = indigo.device.duplicate(did, **kwargs)
            msg = f"Duplicated device {did} → '{new_dev.name}' (ID {new_dev.id})"
            self.log_tool_outcome("duplicate_device", True, msg)
            return {"success": True, "source_id": did,
                    "new_device_id": new_dev.id, "name": new_dev.name, "message": msg}
        except Exception as exc:
            return self.handle_exception(exc, "duplicate_device")

    def move_device_to_folder(self, device_id, folder_id) -> Dict[str, Any]:
        """Move a device to a different folder. folder_id=0 means root."""
        self.log_incoming_request("move_device_to_folder",
                                  {"device_id": device_id, "folder_id": folder_id})
        try:
            did = _coerce_id(device_id)
            fid = _coerce_id(folder_id)
            dev = indigo.devices[did]
            refusal = _folder_refusal(indigo.devices, fid, "device")
            if refusal:
                return refusal
            indigo.device.moveToFolder(did, value=fid)
            reply = _moved_reply(indigo.devices, did, fid, "device", dev.name)
            reply["device_id"] = did
            self.log_tool_outcome("move_device_to_folder", reply["success"], reply.get("message")
                                  or reply.get("error", ""))
            return reply
        except Exception as exc:
            return self.handle_exception(exc, "move_device_to_folder")

    def enable_device(self, device_id, value: bool = True) -> Dict[str, Any]:
        """Enable or disable a device's communication. NOT the same as on/off."""
        self.log_incoming_request("enable_device", {"device_id": device_id, "value": value})
        try:
            did = _coerce_id(device_id)
            dev = indigo.devices[did]
            # Coerce stringy booleans once: a saved/strung 'false'/'0'/'no'/'off'/''
            # must mean disable, not enable (bool('false') would be True). Base the
            # enable call AND the message/return on this single value so they agree.
            enable = value if isinstance(value, bool) else \
                str(value).strip().lower() not in ("false", "0", "no", "off", "")
            indigo.device.enable(did, value=enable)
            # Read the value back rather than echoing the request. This is the
            # tool that once reported success while doing the opposite, and a
            # write that the owning plugin rejects or overrides does not raise —
            # so an unverified "success" is indistinguishable from a real one.
            actual, confirmed = _readback(indigo.devices, did, "enabled", enable)
            msg = f"{'Enabled' if enable else 'Disabled'} device '{dev.name}'"
            if not confirmed:
                msg += f" — but the server still reports enabled={actual!r}"
                self.logger.warning(f"enable_device {did}: requested {enable}, "
                                    f"server reports {actual!r}")
            self.log_tool_outcome("enable_device", confirmed, msg)
            # success follows the READBACK, as rename_device and
            # reset_energy_accumulator already do. Reporting success while the
            # server still says otherwise is the failure mode the readback exists
            # to catch — a write to a foreign device can fail without raising.
            return {"success": confirmed, "device_id": did, "enabled": actual,
                    "requested": enable, "confirmed": confirmed, "message": msg}
        except Exception as exc:
            return self.handle_exception(exc, "enable_device")

    def rename_device(self, device_id, new_name: str) -> Dict[str, Any]:
        """Rename a device. Uses dev.name = ... + replaceOnServer()."""
        self.log_incoming_request("rename_device",
                                  {"device_id": device_id, "new_name": new_name})
        try:
            did = _coerce_id(device_id)
            new_name = (new_name or "").strip()
            if not new_name:
                return {"success": False, "error": "new_name is required"}
            dev = indigo.devices[did]
            old_name = dev.name
            dev.name = new_name
            dev.replaceOnServer()
            # Re-read: replaceOnServer on a device owned by another plugin can
            # fail without raising, so the requested name is not evidence.
            actual, confirmed = _readback(indigo.devices, did, "name", new_name)
            msg = f"Renamed device {did}: '{old_name}' → '{actual}'"
            if not confirmed:
                msg = (f"Rename of device {did} did NOT take effect — asked for "
                       f"'{new_name}', server still reports '{actual}'")
                self.logger.warning(msg)
            self.log_tool_outcome("rename_device", confirmed, msg)
            return {"success": confirmed, "device_id": did,
                    "old_name": old_name, "new_name": actual,
                    "requested": new_name, "confirmed": confirmed, "message": msg}
        except Exception as exc:
            return self.handle_exception(exc, "rename_device")

    def device_toggle(self, device_id) -> Dict[str, Any]:
        """Toggle on/off state. Auto-detects dimmer vs relay vs speedcontrol."""
        self.log_incoming_request("device_toggle", {"device_id": device_id})
        try:
            did = _coerce_id(device_id)
            dev = indigo.devices[did]
            previous = getattr(dev, "onState", None)
            if isinstance(dev, indigo.DimmerDevice):
                indigo.dimmer.toggle(did)
                kind = "dimmer"
            elif isinstance(dev, indigo.RelayDevice):
                indigo.relay.toggle(did)
                kind = "relay"
            elif isinstance(dev, indigo.SpeedControlDevice):
                indigo.speedcontrol.toggle(did)
                kind = "speedcontrol"
            else:
                return {"success": False,
                        "error": f"Device '{dev.name}' is not toggleable "
                                 f"({type(dev).__name__})"}
            reply = self._settled("onState", did, previous)
            msg = (f"Toggled {kind} '{dev.name}': "
                   + (f"now {'on' if reply['current'] else 'off'}" if reply["changed"]
                      else "no change reported yet"))
            self.log_tool_outcome("device_toggle", True, msg)
            return {"success": True, "device_id": did, "kind": kind, **reply, "message": msg}
        except Exception as exc:
            return self.handle_exception(exc, "device_toggle")

    def dimmer_brighten_by(self, device_id, amount: int) -> Dict[str, Any]:
        """Increase brightness by N percent. Clamps at 100."""
        self.log_incoming_request("dimmer_brighten_by",
                                  {"device_id": device_id, "amount": amount})
        try:
            did = _coerce_id(device_id)
            try:
                amount = _whole_number(amount, "amount")
            except ValueError as bad:
                return {"success": False, "error": str(bad)}
            if amount <= 0:
                return {"success": False,
                        "error": f"amount must be a positive number of percentage points, "
                                 f"got {amount}; use dim to go the other way"}
            dev = indigo.devices[did]
            if not isinstance(dev, indigo.DimmerDevice):
                return {"success": False, "error": f"'{dev.name}' is not a dimmer"}
            previous = getattr(dev, "brightness", None)
            indigo.dimmer.brighten(did, by=amount)
            reply = self._settled("brightness", did, previous)
            msg = f"Brightened '{dev.name}' by {amount}%: {previous} -> {reply['current']}"
            self.log_tool_outcome("dimmer_brighten_by", True, msg)
            return {"success": True, "device_id": did, "amount": amount, **reply,
                    "message": msg}
        except Exception as exc:
            return self.handle_exception(exc, "dimmer_brighten_by")

    def dimmer_dim_by(self, device_id, amount: int) -> Dict[str, Any]:
        """Decrease brightness by N percent. Clamps at 0."""
        self.log_incoming_request("dimmer_dim_by",
                                  {"device_id": device_id, "amount": amount})
        try:
            did = _coerce_id(device_id)
            try:
                amount = _whole_number(amount, "amount")
            except ValueError as bad:
                return {"success": False, "error": str(bad)}
            if amount <= 0:
                return {"success": False,
                        "error": f"amount must be a positive number of percentage points, "
                                 f"got {amount}; use brighten to go the other way"}
            dev = indigo.devices[did]
            if not isinstance(dev, indigo.DimmerDevice):
                return {"success": False, "error": f"'{dev.name}' is not a dimmer"}
            previous = getattr(dev, "brightness", None)
            indigo.dimmer.dim(did, by=amount)
            reply = self._settled("brightness", did, previous)
            msg = f"Dimmed '{dev.name}' by {amount}%: {previous} -> {reply['current']}"
            self.log_tool_outcome("dimmer_dim_by", True, msg)
            return {"success": True, "device_id": did, "amount": amount, **reply,
                    "message": msg}
        except Exception as exc:
            return self.handle_exception(exc, "dimmer_dim_by")

    # ════════════════════════════════════════════════════════════════════════
    # Variable gaps
    # ════════════════════════════════════════════════════════════════════════

    def variable_delete(self, variable_id) -> Dict[str, Any]:
        """Permanently delete a variable. Cannot be undone."""
        self.log_incoming_request("variable_delete", {"variable_id": variable_id})
        try:
            vid = _coerce_id(variable_id)
            var = indigo.variables[vid]
            name = var.name
            # Indigo deletes the triggers watching the variable with it (X2);
            # read back which automations really went.
            before = delete_effects.automation_snapshot()
            indigo.variable.delete(vid)
            msg = f"Deleted variable '{name}' (ID {vid})"
            self.log_tool_outcome("variable_delete", True, msg)
            reply = {"success": True, "variable_id": vid, "name": name, "message": msg}
            delete_effects.note_removed(reply, before)
            return reply
        except Exception as exc:
            return self.handle_exception(exc, "variable_delete")

    def variable_move_to_folder(self, variable_id, folder_id) -> Dict[str, Any]:
        """Move a variable to a different folder. folder_id=0 means root."""
        self.log_incoming_request("variable_move_to_folder",
                                  {"variable_id": variable_id, "folder_id": folder_id})
        try:
            vid = _coerce_id(variable_id)
            fid = _coerce_id(folder_id)
            var = indigo.variables[vid]
            refusal = _folder_refusal(indigo.variables, fid, "variable")
            if refusal:
                return refusal
            indigo.variable.moveToFolder(vid, value=fid)
            reply = _moved_reply(indigo.variables, vid, fid, "variable", var.name)
            reply["variable_id"] = vid
            self.log_tool_outcome("variable_move_to_folder", reply["success"], reply.get("message")
                                  or reply.get("error", ""))
            return reply
        except Exception as exc:
            return self.handle_exception(exc, "variable_move_to_folder")

    # ════════════════════════════════════════════════════════════════════════
    # Schedule CRUD (no create — Indigo schedule definitions are GUI-authored)
    # ════════════════════════════════════════════════════════════════════════

    def delete_schedule(self, schedule_id) -> Dict[str, Any]:
        """Permanently delete a schedule."""
        self.log_incoming_request("delete_schedule", {"schedule_id": schedule_id})
        try:
            sid = _coerce_id(schedule_id)
            sched = indigo.schedules[sid]
            name = sched.name
            indigo.schedule.delete(sid)
            msg = f"Deleted schedule '{name}' (ID {sid})"
            self.log_tool_outcome("delete_schedule", True, msg)
            return {"success": True, "schedule_id": sid, "name": name, "message": msg}
        except Exception as exc:
            return self.handle_exception(exc, "delete_schedule")

    def duplicate_schedule(self, schedule_id, new_name: Optional[str] = None) -> Dict[str, Any]:
        """Duplicate a schedule. The copy is switched off (see _duplicate_disabled)."""
        return self._duplicate_disabled("schedule", schedule_id, new_name)

    def duplicate_trigger(self, trigger_id, new_name: Optional[str] = None) -> Dict[str, Any]:
        """Duplicate a trigger. The copy is switched off (see _duplicate_disabled)."""
        return self._duplicate_disabled("trigger", trigger_id, new_name)

    # kind -> (IOM namespace, collection, noun)
    _SWITCHABLE = {"trigger": ("trigger", "triggers", "trigger"),
                   "schedule": ("schedule", "schedules", "schedule")}

    def _duplicate_disabled(self, kind: str, source, new_name: Optional[str]) -> Dict[str, Any]:
        """Duplicate a trigger or schedule and switch the copy off.

        A copy watches the same event or runs at the same time as its source,
        so a copy left on would run every step twice (two Pushover messages,
        a door told to lock twice). Indigo's documents do not say whether
        duplicate() keeps the source's enabled flag, so the copy is always
        switched off and read back. The source is found by id or exact name
        with the same resolver the confirm step uses, so a name picks one
        object or is refused with the ids of all it could mean."""
        tool = f"duplicate_{kind}"
        self.log_incoming_request(tool, {"id": source, "new_name": new_name})
        try:
            namespace_name, collection_name, noun = self._SWITCHABLE[kind]
            namespace = getattr(indigo, namespace_name)
            collection = getattr(indigo, collection_name)
            from ...security.confirm_gate import resolve_automation
            original, why = resolve_automation(collection, source, noun)
            if original is None:
                return {"success": False, "error": why}
            oid = int(original.id)
            name = (new_name or "").strip() if isinstance(new_name, str) else new_name
            kwargs = {"duplicateName": name} if name else {}
            copy = namespace.duplicate(oid, **kwargs)
            new_id = int(copy.id)
            id_key = f"new_{kind}_id"
            try:
                namespace.enable(new_id, value=False)
            except Exception as exc:
                self.logger.warning(f"{tool}: could not switch off copy {new_id}: {exc}")
            enabled, off = _readback(collection, new_id, "enabled", False)
            try:
                copy_name = collection[new_id].name
            except Exception:
                copy_name = getattr(copy, "name", None)
            if not off:
                msg = (f"Indigo made the copy '{copy_name}' (ID {new_id}) of {noun} "
                       f"'{original.name}', but it could not be switched off: the server "
                       f"reads enabled={enabled!r}. While it is on it runs alongside the "
                       f"original. Switch it off with set_enabled, or delete it.")
                self.logger.warning(msg)
                self.log_tool_outcome(tool, False, msg)
                return {"success": False, "source_id": oid, id_key: new_id,
                        "name": copy_name, "enabled": enabled, "error": msg}
            msg = (f"Duplicated {noun} '{original.name}' (ID {oid}) as '{copy_name}' "
                   f"(ID {new_id}). The copy is switched off.")
            self.log_tool_outcome(tool, True, msg)
            note = ("The copy watches the same event as the original. update_automation can "
                    "point it at another device state or variable; then set_enabled switches "
                    "it on." if kind == "trigger" else
                    "The copy runs at the same time as the original, and a schedule's timing "
                    "can only be changed in the Indigo client; set_enabled switches it on.")
            return {"success": True, "source_id": oid, id_key: new_id, "name": copy_name,
                    "enabled": False, "message": msg, "note": note}
        except Exception as exc:
            return self.handle_exception(exc, tool)

    def execute_schedule_now(self, schedule_id, ignore_conditions: bool = False) -> Dict[str, Any]:
        """Execute a schedule immediately. ignore_conditions=True bypasses its conditions."""
        self.log_incoming_request("execute_schedule_now",
                                  {"schedule_id": schedule_id, "ignore_conditions": ignore_conditions})
        try:
            sid = _coerce_id(schedule_id)
            ignore = _coerce_bool(ignore_conditions)
            sched = indigo.schedules[sid]
            indigo.schedule.execute(sid, ignoreConditions=ignore)
            msg = (f"Executed schedule '{sched.name}'"
                   f"{' (conditions bypassed)' if ignore else ''}")
            self.log_tool_outcome("execute_schedule_now", True, msg)
            return {"success": True, "schedule_id": sid,
                    "ignore_conditions": ignore, "message": msg,
                    "enabled": bool(getattr(sched, "enabled", True))}
        except Exception as exc:
            return self.handle_exception(exc, "execute_schedule_now")

    def schedule_remove_delayed_actions(self, schedule_id) -> Dict[str, Any]:
        """Remove any pending delayed actions for a schedule."""
        self.log_incoming_request("schedule_remove_delayed_actions",
                                  {"schedule_id": schedule_id})
        try:
            sid = _coerce_id(schedule_id)
            sched = indigo.schedules[sid]
            indigo.schedule.removeDelayedActions(sid)
            msg = f"Removed delayed actions for schedule '{sched.name}'"
            self.log_tool_outcome("schedule_remove_delayed_actions", True, msg)
            return {"success": True, "schedule_id": sid, "message": msg}
        except Exception as exc:
            return self.handle_exception(exc, "schedule_remove_delayed_actions")

    def trigger_remove_delayed_actions(self, trigger_id) -> Dict[str, Any]:
        """Remove any pending delayed actions a trigger queued
        (indigo.trigger.removeDelayedActions), leaving every other one alone."""
        self.log_incoming_request("trigger_remove_delayed_actions", {"trigger_id": trigger_id})
        try:
            tid = _coerce_id(trigger_id)
            trig = indigo.triggers[tid]
            indigo.trigger.removeDelayedActions(tid)
            msg = f"Removed delayed actions for trigger '{trig.name}'"
            self.log_tool_outcome("trigger_remove_delayed_actions", True, msg)
            return {"success": True, "trigger_id": tid, "message": msg}
        except Exception as exc:
            return self.handle_exception(exc, "trigger_remove_delayed_actions")

    # ════════════════════════════════════════════════════════════════════════
    # Trigger CRUD
    # ════════════════════════════════════════════════════════════════════════

    def delete_trigger(self, trigger_id) -> Dict[str, Any]:
        """Permanently delete a trigger."""
        self.log_incoming_request("delete_trigger", {"trigger_id": trigger_id})
        try:
            tid = _coerce_id(trigger_id)
            trig = indigo.triggers[tid]
            name = trig.name
            indigo.trigger.delete(tid)
            msg = f"Deleted trigger '{name}' (ID {tid})"
            self.log_tool_outcome("delete_trigger", True, msg)
            return {"success": True, "trigger_id": tid, "name": name, "message": msg}
        except Exception as exc:
            return self.handle_exception(exc, "delete_trigger")

    def move_trigger_to_folder(self, trigger_id, folder_id) -> Dict[str, Any]:
        """Move a trigger to a different folder. folder_id=0 means root."""
        return self._move_automation("trigger", trigger_id, folder_id)

    def move_schedule_to_folder(self, schedule_id, folder_id) -> Dict[str, Any]:
        """Move a schedule to a different schedule folder. folder_id=0 means root."""
        return self._move_automation("schedule", schedule_id, folder_id)

    def move_action_group_to_folder(self, action_group_id, folder_id) -> Dict[str, Any]:
        """Move an action group to a different action group folder. 0 means root."""
        return self._move_automation("action_group", action_group_id, folder_id)

    # kind -> (IOM namespace, collection, noun)
    _AUTOMATION_KINDS = {"trigger": ("trigger", "triggers", "trigger"),
                         "schedule": ("schedule", "schedules", "schedule"),
                         "action_group": ("actionGroup", "actionGroups", "action group")}

    def _move_automation(self, kind: str, source, folder_id) -> Dict[str, Any]:
        """Move a trigger, schedule or action group into one of its own
        collection's folders and read the folder back. The object is found by
        id or exact name with the confirm step's resolver; a name several
        objects share is refused with their ids."""
        tool = f"move_{kind}_to_folder"
        self.log_incoming_request(tool, {"id": source, "folder_id": folder_id})
        try:
            namespace_name, collection_name, noun = self._AUTOMATION_KINDS[kind]
            collection = getattr(indigo, collection_name)
            fid = _coerce_id(folder_id)
            from ...security.confirm_gate import resolve_automation
            obj, why = resolve_automation(collection, source, noun)
            if obj is None:
                return {"success": False, "error": why}
            oid = int(obj.id)
            refusal = _folder_refusal(collection, fid, noun)
            if refusal:
                return refusal
            getattr(indigo, namespace_name).moveToFolder(oid, value=fid)
            reply = _moved_reply(collection, oid, fid, noun, obj.name)
            reply[f"{kind}_id"] = oid
            self.log_tool_outcome(tool, reply["success"], reply.get("message")
                                  or reply.get("error", ""))
            return reply
        except Exception as exc:
            return self.handle_exception(exc, tool)

    # ════════════════════════════════════════════════════════════════════════
    # Action Group CRUD
    # ════════════════════════════════════════════════════════════════════════

    def delete_action_group(self, action_group_id) -> Dict[str, Any]:
        """Permanently delete an action group."""
        self.log_incoming_request("delete_action_group", {"action_group_id": action_group_id})
        try:
            aid = _coerce_id(action_group_id)
            ag = indigo.actionGroups[aid]
            name = ag.name
            indigo.actionGroup.delete(aid)
            msg = f"Deleted action group '{name}' (ID {aid})"
            self.log_tool_outcome("delete_action_group", True, msg)
            return {"success": True, "action_group_id": aid, "name": name, "message": msg}
        except Exception as exc:
            return self.handle_exception(exc, "delete_action_group")

    def duplicate_action_group(self, action_group_id,
                               new_name: Optional[str] = None) -> Dict[str, Any]:
        """Duplicate an action group."""
        self.log_incoming_request("duplicate_action_group",
                                  {"action_group_id": action_group_id, "new_name": new_name})
        try:
            from ...security.confirm_gate import resolve_automation
            source, why = resolve_automation(indigo.actionGroups, action_group_id,
                                             "action group")
            if source is None:
                return {"success": False, "error": why}
            aid = int(source.id)
            name = new_name.strip() if isinstance(new_name, str) else new_name
            kwargs = {"duplicateName": name} if name else {}
            new_ag = indigo.actionGroup.duplicate(aid, **kwargs)
            msg = f"Duplicated action group {aid} → '{new_ag.name}' (ID {new_ag.id})"
            self.log_tool_outcome("duplicate_action_group", True, msg)
            return {"success": True, "source_id": aid,
                    "new_action_group_id": new_ag.id, "name": new_ag.name, "message": msg}
        except Exception as exc:
            return self.handle_exception(exc, "duplicate_action_group")

    # enable_action_group / disable_action_group removed in v2.10.0: the IOM has
    # no indigo.actionGroup.enable and ActionGroup has no 'enabled' state, so
    # both always raised AttributeError. Action groups cannot be enabled/disabled
    # (unlike triggers and schedules) — there is nothing to wrap.

    # Every kind getDependencies() exists for: (IOM namespace, collection).
    _DEPENDENCY_KINDS = {
        "device":       ("device", "devices"),
        "variable":     ("variable", "variables"),
        "trigger":      ("trigger", "triggers"),
        "schedule":     ("schedule", "schedules"),
        "action_group": ("actionGroup", "actionGroups"),
    }

    def get_dependencies(self, kind: str, entity_id) -> Dict[str, Any]:
        """Indigo's own getDependencies() for any object, as a plain dict.

        One method for every kind rather than one per kind: they differed only
        in the namespace they called. An id is preferred; an exact name is
        looked up in the matching collection.
        """
        self.log_incoming_request("get_dependencies", {"kind": kind, "id": entity_id})
        try:
            if kind not in self._DEPENDENCY_KINDS:
                return {"success": False,
                        "error": f"kind must be one of {', '.join(self._DEPENDENCY_KINDS)}"}
            namespace, collection_name = self._DEPENDENCY_KINDS[kind]
            collection = getattr(indigo, collection_name)
            try:
                eid = _coerce_id(entity_id)
            except ValueError:
                try:
                    eid = collection[str(entity_id)].id
                except Exception:
                    return {"success": False,
                            "error": f"No {kind.replace('_', ' ')} called {entity_id!r}"}
            deps = getattr(indigo, namespace).getDependencies(eid)
            return {"success": True, "kind": kind, "id": eid,
                    "dependencies": _deps_to_plain(deps)}
        except Exception as exc:
            return self.handle_exception(exc, "get_dependencies")

    # ════════════════════════════════════════════════════════════════════════
    # Z-Wave management (config parameters, network heal, inclusion/exclusion)
    # ════════════════════════════════════════════════════════════════════════

    # The values a parameter of each byte width can carry. Z-Wave parameters
    # are signed, but many manuals quote the unsigned form (255 for "-1"), so
    # both readings are accepted; anything wider cannot be sent in that size.
    _PARAM_RANGES = {1: (-128, 255), 2: (-32768, 65535), 4: (-2 ** 31, 2 ** 32 - 1)}

    def zwave_send_config_parameter(self, device_id, param_index: int,
                                    param_size: int, param_value: int,
                                    wait_for_ack: bool = False) -> Dict[str, Any]:
        """Set a Z-Wave configuration parameter on a device (indigo.zwave.sendConfigParm).
        param_size is the byte width Indigo should send (1, 2 or 4).

        wait_for_ack defaults to False: waiting holds the web server's request
        thread until the radio answers, which on a sleeping or dead node is a
        long time. With it on, the reply reports the acknowledgement Indigo
        returned (its cmdSuccess) rather than assuming one, and says queued if
        Indigo reports the set as held for a sleeping device's next wake
        (queuedForNextWake; not yet seen True). Without it Indigo answers None,
        and the reply claims nothing."""
        self.log_incoming_request("zwave_send_config_parameter",
                                  {"device_id": device_id, "param_index": param_index,
                                   "param_size": param_size, "param_value": param_value})
        try:
            did = _coerce_id(device_id)
            try:
                pidx = _whole_number(param_index, "param_index")
                psize = _whole_number(param_size, "param_size")
                pval = _whole_number(param_value, "param_value")
            except ValueError as bad:
                return {"success": False, "error": str(bad)}
            if psize not in (1, 2, 4):
                return {"success": False, "error": "param_size must be 1, 2 or 4 (bytes)"}
            if any(isinstance(v, bool) for v in (param_index, param_size, param_value)):
                return {"success": False,
                        "error": "param_index, param_size and param_value must be integers"}
            low, high = self._PARAM_RANGES[psize]
            if not (low <= pval <= high):
                return {"success": False,
                        "error": f"param_value {pval} does not fit in {psize} byte(s) "
                                 f"(allowed {low} to {high})"}
            wait = _coerce_bool(wait_for_ack, default=False)
            dev = indigo.devices[did]
            reply = indigo.zwave.sendConfigParm(device=dev, paramIndex=pidx, paramSize=psize,
                                                paramValue=pval, waitUntilAck=wait)
            read = read_zwave_reply(reply) if wait else None
            acked = read["acknowledged"] if read else None
            queued = read["queued_for_next_wake"] if read else None
            if not wait:
                status = "sent"
                msg = (f"Sent Z-Wave config param {pidx}={pval} ({psize}-byte) to "
                       f"'{dev.name}' without waiting for an acknowledgement")
            elif queued:
                # Unmeasured: queuedForNextWake has only been seen False. This
                # branch is a chosen reading of the key's name: a queued set has
                # not reached the device, so it is not acknowledged, whatever
                # cmdSuccess says beside it, and not a failure either. Revisit
                # it if a real reply ever carries True. Indigo's reply goes back
                # in detail, so the caller can see both flags.
                status, acked = "queued", None
                msg = (f"Z-Wave config param {pidx}={pval} ({psize}-byte) for '{dev.name}': "
                       f"Indigo reports it queued for the device's next wake "
                       f"(queuedForNextWake). That reply has not been seen from a real "
                       f"device, so read the parameter back once the device has woken")
            elif acked:
                status = "acknowledged"
                msg = (f"Z-Wave config param {pidx}={pval} ({psize}-byte) acknowledged "
                       f"by '{dev.name}'")
            elif acked is False:
                status = "not_acknowledged"
                msg = (f"Z-Wave config param {pidx}={pval} was NOT acknowledged by "
                       f"'{dev.name}' — the device may be asleep or out of range")
            else:
                status = "no_flag"
                msg = (f"Sent Z-Wave config param {pidx}={pval} to '{dev.name}'; Indigo "
                       f"returned no acknowledgement flag")
            ok = acked is not False
            self.log_tool_outcome("zwave_send_config_parameter", ok, msg)
            result = {"success": ok, "device_id": did, "param_index": pidx,
                      "param_size": psize, "param_value": pval, "waited_for_ack": wait,
                      "status": status, "acknowledged": acked,
                      "queued_for_next_wake": queued, "message": msg}
            if read:
                result["detail"] = read["detail"]
            return result
        except Exception as exc:
            return self.handle_exception(exc, "zwave_send_config_parameter")

    def zwave_start_network_optimize(self, device_id=None) -> Dict[str, Any]:
        """Start a Z-Wave network optimisation (mesh heal). Optionally scope it to
        one device/node; omit device_id to optimise the whole network."""
        self.log_incoming_request("zwave_start_network_optimize", {"device_id": device_id})
        try:
            # A JSON false or 0.0 compared equal to 0 here and started a whole-
            # mesh heal; only an absent id, "" or a real 0 means the whole network.
            # A whole-number float id (JSON clients send 123456789.0) is read as
            # that id; 0.0 and a fraction stay refused.
            if isinstance(device_id, float) and device_id.is_integer() and device_id != 0:
                device_id = int(device_id)
            if isinstance(device_id, bool) or (isinstance(device_id, float)):
                return {"success": False,
                        "error": (f"device_id must be a device id, or left out for the whole "
                                  f"network, got {device_id!r}")}
            if device_id is None or (isinstance(device_id, str) and device_id.strip() in ("", "0")) \
                    or (type(device_id) is int and device_id == 0):
                indigo.zwave.startNetworkOptimize()
                target = "whole network"
            else:
                did = _coerce_id(device_id)
                dev = indigo.devices[did]
                # The native dev.address is EMPTY on a large share of the estate
                # (many plugins keep the address in a plugin prop instead), and
                # startNetworkOptimize(nodeId=None) is the WHOLE-NETWORK form —
                # so an unvalidated address silently turns "optimise this node"
                # into a full mesh heal, reported as "node None".
                node = (str(getattr(dev, "address", "") or "")).strip()
                if not node:
                    return {
                        "success": False,
                        "error": (
                            f"Device {did} ('{dev.name}') has no Z-Wave node address, so it "
                            f"cannot be optimised individually. Omit device_id to optimise "
                            f"the whole network, or check this is a Z-Wave device."
                        ),
                    }
                if not node.isdigit():
                    return {
                        "success": False,
                        "error": (
                            f"Device {did} ('{dev.name}') has address {node!r}, which is not a "
                            f"Z-Wave node id. This tool only accepts Z-Wave devices."
                        ),
                    }
                indigo.zwave.startNetworkOptimize(nodeId=int(node))
                target = f"node {node} ('{dev.name}')"
            msg = f"Started Z-Wave network optimisation ({target})"
            self.log_tool_outcome("zwave_start_network_optimize", True, msg)
            return {"success": True, "target": target, "message": msg}
        except Exception as exc:
            return self.handle_exception(exc, "zwave_start_network_optimize")

    def zwave_stop_network_optimize(self) -> Dict[str, Any]:
        """Stop an in-progress Z-Wave network optimisation."""
        self.log_incoming_request("zwave_stop_network_optimize", {})
        try:
            indigo.zwave.stopNetworkOptimize()
            self.log_tool_outcome("zwave_stop_network_optimize", True, "stopped")
            return {"success": True, "message": "Stopped Z-Wave network optimisation"}
        except Exception as exc:
            return self.handle_exception(exc, "zwave_stop_network_optimize")

    def zwave_enter_inclusion_mode(self, use_encryption: bool = False) -> Dict[str, Any]:
        """Put the Z-Wave controller into INCLUSION mode to add a new device. The
        controller stays in this mode until a device is added or you call
        zwave(action='exit_inclusion_exclusion'). Physically pairs hardware."""
        self.log_incoming_request("zwave_enter_inclusion_mode",
                                  {"use_encryption": use_encryption})
        try:
            indigo.zwave.enterInclusionMode(useEncryption=_coerce_bool(use_encryption))
            msg = ("Z-Wave controller is now in INCLUSION mode — activate the new device's "
                   "pairing/learn button. Call zwave(action='exit_inclusion_exclusion') to cancel.")
            self.log_tool_outcome("zwave_enter_inclusion_mode", True, msg)
            return {"success": True, "mode": "inclusion",
                    "encrypted": _coerce_bool(use_encryption), "message": msg}
        except Exception as exc:
            return self.handle_exception(exc, "zwave_enter_inclusion_mode")

    def zwave_enter_exclusion_mode(self) -> Dict[str, Any]:
        """Put the Z-Wave controller into EXCLUSION mode to remove a device.
        Physically unpairs hardware."""
        self.log_incoming_request("zwave_enter_exclusion_mode", {})
        try:
            indigo.zwave.enterExclusionMode()
            msg = ("Z-Wave controller is now in EXCLUSION mode — activate the device's "
                   "pairing/learn button to remove it. Call zwave(action='exit_inclusion_exclusion') to cancel.")
            self.log_tool_outcome("zwave_enter_exclusion_mode", True, msg)
            return {"success": True, "mode": "exclusion", "message": msg}
        except Exception as exc:
            return self.handle_exception(exc, "zwave_enter_exclusion_mode")

    def zwave_exit_inclusion_exclusion_mode(self) -> Dict[str, Any]:
        """Take the Z-Wave controller back out of inclusion/exclusion mode."""
        self.log_incoming_request("zwave_exit_inclusion_exclusion_mode", {})
        try:
            indigo.zwave.exitInclusionExclusionMode()
            self.log_tool_outcome("zwave_exit_inclusion_exclusion_mode", True, "exited")
            return {"success": True, "message": "Z-Wave controller left inclusion/exclusion mode"}
        except Exception as exc:
            return self.handle_exception(exc, "zwave_exit_inclusion_exclusion_mode")

    # ════════════════════════════════════════════════════════════════════════
    # Sprinkler suite
    # ════════════════════════════════════════════════════════════════════════

    def sprinkler_set_zone(self, device_id, zone_index: int) -> Dict[str, Any]:
        """Set the active zone on a sprinkler device (1-based index)."""
        self.log_incoming_request("sprinkler_set_zone",
                                  {"device_id": device_id, "zone_index": zone_index})
        try:
            did = _coerce_id(device_id)
            try:
                zone_index = int(zone_index)
            except (TypeError, ValueError):
                return {"success": False, "error": "zone_index must be an integer"}
            dev = indigo.devices[did]
            if not isinstance(dev, indigo.SprinklerDevice):
                return {"success": False, "error": f"'{dev.name}' is not a sprinkler"}
            zones = getattr(dev, "zoneCount", None)
            known = isinstance(zones, int) and not isinstance(zones, bool) and zones > 0
            if zone_index < 1 or (known and zone_index > zones):
                return {"success": False,
                        "error": f"zone must be 1-{zones if known else 'n'} for "
                                 f"'{dev.name}' (zones count from 1), got {zone_index}"}
            indigo.sprinkler.setActiveZone(did, index=zone_index)
            msg = f"Set sprinkler '{dev.name}' to zone {zone_index}"
            self.log_tool_outcome("sprinkler_set_zone", True, msg)
            return {"success": True, "device_id": did,
                    "zone_index": zone_index, "message": msg}
        except Exception as exc:
            return self.handle_exception(exc, "sprinkler_set_zone")

    def _sprinkler_simple(self, device_id, action_name: str, indigo_fn) -> Dict[str, Any]:
        """Shared shape for sprinkler run/stop/pause/resume/next/prev."""
        self.log_incoming_request(f"sprinkler_{action_name}", {"device_id": device_id})
        try:
            did = _coerce_id(device_id)
            dev = indigo.devices[did]
            if not isinstance(dev, indigo.SprinklerDevice):
                return {"success": False, "error": f"'{dev.name}' is not a sprinkler"}
            indigo_fn(did)
            msg = f"Sprinkler '{dev.name}': {action_name}"
            self.log_tool_outcome(f"sprinkler_{action_name}", True, msg)
            return {"success": True, "device_id": did, "action": action_name, "message": msg}
        except Exception as exc:
            return self.handle_exception(exc, f"sprinkler_{action_name}")

    def sprinkler_run(self, device_id) -> Dict[str, Any]:
        return self._sprinkler_simple(device_id, "run", indigo.sprinkler.run)

    def sprinkler_stop(self, device_id) -> Dict[str, Any]:
        return self._sprinkler_simple(device_id, "stop", indigo.sprinkler.stop)

    def sprinkler_pause(self, device_id) -> Dict[str, Any]:
        return self._sprinkler_simple(device_id, "pause", indigo.sprinkler.pause)

    def sprinkler_resume(self, device_id) -> Dict[str, Any]:
        return self._sprinkler_simple(device_id, "resume", indigo.sprinkler.resume)

    def sprinkler_next_zone(self, device_id) -> Dict[str, Any]:
        return self._sprinkler_simple(device_id, "next_zone", indigo.sprinkler.nextZone)

    def sprinkler_previous_zone(self, device_id) -> Dict[str, Any]:
        return self._sprinkler_simple(device_id, "previous_zone", indigo.sprinkler.previousZone)

    # ════════════════════════════════════════════════════════════════════════
    # Thermostat fan mode
    # ════════════════════════════════════════════════════════════════════════

    def set_fan_mode(self, device_id, mode: str) -> Dict[str, Any]:
        """Set the fan mode on a thermostat. mode ∈ {auto, alwaysOn}."""
        self.log_incoming_request("set_fan_mode", {"device_id": device_id, "mode": mode})
        try:
            did = _coerce_id(device_id)
            dev = indigo.devices[did]
            if not isinstance(dev, indigo.ThermostatDevice):
                return {"success": False, "error": f"'{dev.name}' is not a thermostat"}
            mode_map = {
                "auto":     indigo.kFanMode.Auto,
                "alwayson": indigo.kFanMode.AlwaysOn,
                "always_on": indigo.kFanMode.AlwaysOn,
            }
            key = (mode or "").strip().lower()
            if key not in mode_map:
                return {"success": False,
                        "error": f"Unknown fan mode '{mode}'. Use 'auto' or 'alwaysOn'."}
            indigo.thermostat.setFanMode(did, value=mode_map[key])
            msg = f"Set fan mode on '{dev.name}' to {mode}"
            self.log_tool_outcome("set_fan_mode", True, msg)
            return {"success": True, "device_id": did, "mode": mode, "message": msg}
        except Exception as exc:
            return self.handle_exception(exc, "set_fan_mode")

    # ════════════════════════════════════════════════════════════════════════
    # Speed control
    # ════════════════════════════════════════════════════════════════════════

    def speedcontrol_set_index(self, device_id, index: int) -> Dict[str, Any]:
        """Set the speed index on a speed-control device (e.g. 0=off, 1=low, 2=med, 3=high)."""
        self.log_incoming_request("speedcontrol_set_index",
                                  {"device_id": device_id, "index": index})
        try:
            did = _coerce_id(device_id)
            try:
                index = _whole_number(index, "index")
            except ValueError as bad:
                return {"success": False, "error": str(bad)}
            dev = indigo.devices[did]
            if not isinstance(dev, indigo.SpeedControlDevice):
                return {"success": False,
                        "error": f"'{dev.name}' is not a speed control device"}
            count = getattr(dev, "speedIndexCount", None)
            top = (count - 1) if isinstance(count, int) and not isinstance(count, bool) \
                and count > 0 else None
            if index < 0 or (top is not None and index > top):
                return {"success": False,
                        "error": f"index must be 0-{top if top is not None else 'n'} for "
                                 f"'{dev.name}', got {index}"}
            previous = getattr(dev, "speedIndex", None)
            indigo.speedcontrol.setSpeedIndex(did, value=index)
            reply = self._settled("speedIndex", did, previous)
            msg = f"Set '{dev.name}' speed index to {index} (reads {reply['current']})"
            self.log_tool_outcome("speedcontrol_set_index", True, msg)
            return {"success": True, "device_id": did, "index": index, **reply,
                    "confirmed": reply["current"] == index, "message": msg}
        except Exception as exc:
            return self.handle_exception(exc, "speedcontrol_set_index")

    def speedcontrol_increase(self, device_id) -> Dict[str, Any]:
        """Increase the speed index by one."""
        self.log_incoming_request("speedcontrol_increase", {"device_id": device_id})
        try:
            did = _coerce_id(device_id)
            dev = indigo.devices[did]
            if not isinstance(dev, indigo.SpeedControlDevice):
                return {"success": False,
                        "error": f"'{dev.name}' is not a speed control device"}
            previous = getattr(dev, "speedIndex", None)
            indigo.speedcontrol.increaseSpeedIndex(did)
            reply = self._settled("speedIndex", did, previous)
            msg = f"Increased speed index on '{dev.name}': {previous} -> {reply['current']}"
            self.log_tool_outcome("speedcontrol_increase", True, msg)
            return {"success": True, "device_id": did, **reply, "message": msg}
        except Exception as exc:
            return self.handle_exception(exc, "speedcontrol_increase")

    def speedcontrol_decrease(self, device_id) -> Dict[str, Any]:
        """Decrease the speed index by one."""
        self.log_incoming_request("speedcontrol_decrease", {"device_id": device_id})
        try:
            did = _coerce_id(device_id)
            dev = indigo.devices[did]
            if not isinstance(dev, indigo.SpeedControlDevice):
                return {"success": False,
                        "error": f"'{dev.name}' is not a speed control device"}
            previous = getattr(dev, "speedIndex", None)
            indigo.speedcontrol.decreaseSpeedIndex(did)
            reply = self._settled("speedIndex", did, previous)
            msg = f"Decreased speed index on '{dev.name}': {previous} -> {reply['current']}"
            self.log_tool_outcome("speedcontrol_decrease", True, msg)
            return {"success": True, "device_id": did, **reply, "message": msg}
        except Exception as exc:
            return self.handle_exception(exc, "speedcontrol_decrease")

    # ════════════════════════════════════════════════════════════════════════
    # Server-level tools
    # ════════════════════════════════════════════════════════════════════════

    @staticmethod
    def _sun_date(date_iso: Optional[str]):
        """The date to ask Indigo about: date_iso, or TODAY when none is given.

        Called with no argument, indigo.server.calculateSunrise() returns the
        NEXT sunrise, so after dawn "today" came back as tomorrow's sunrise
        beside today's sunset (measured 24-09-2026). Always pass a date."""
        from datetime import date as _date, datetime as _dt
        return _dt.fromisoformat(date_iso).date() if date_iso else _date.today()

    def calculate_sunrise(self, date_iso: Optional[str] = None) -> Dict[str, Any]:
        """Sunrise for today or a given YYYY-MM-DD date."""
        self.log_incoming_request("calculate_sunrise", {"date_iso": date_iso})
        try:
            d = self._sun_date(date_iso)
            t = indigo.server.calculateSunrise(d)
            return {"success": True, "sunrise": t.isoformat() if t else None,
                    "date": d.isoformat()}
        except Exception as exc:
            return self.handle_exception(exc, "calculate_sunrise")

    def calculate_sunset(self, date_iso: Optional[str] = None) -> Dict[str, Any]:
        """Sunset for today or a given YYYY-MM-DD date."""
        self.log_incoming_request("calculate_sunset", {"date_iso": date_iso})
        try:
            d = self._sun_date(date_iso)
            t = indigo.server.calculateSunset(d)
            return {"success": True, "sunset": t.isoformat() if t else None,
                    "date": d.isoformat()}
        except Exception as exc:
            return self.handle_exception(exc, "calculate_sunset")

    def get_latitude_longitude(self) -> Dict[str, Any]:
        """Return (latitude, longitude) configured in Indigo prefs."""
        self.log_incoming_request("get_latitude_longitude", {})
        try:
            lat, lon = indigo.server.getLatitudeAndLongitude()
            return {"success": True, "latitude": lat, "longitude": lon}
        except Exception as exc:
            return self.handle_exception(exc, "get_latitude_longitude")

    def get_web_server_url(self) -> Dict[str, Any]:
        """Return the local Indigo web server URL."""
        self.log_incoming_request("get_web_server_url", {})
        try:
            url = indigo.server.getWebServerURL() or ""
            return {"success": True, "url": url}
        except Exception as exc:
            return self.handle_exception(exc, "get_web_server_url")

    def get_deprecated_elements(self, include_warnings: bool = False) -> Dict[str, Any]:
        """Scan for deprecated objects. include_warnings=True surfaces warning-level items too."""
        self.log_incoming_request("get_deprecated_elements",
                                  {"include_warnings": include_warnings})
        try:
            result = indigo.server.getDeprecatedElems(includeWarnings=bool(include_warnings))
            # Result is an indigo.Dict — convert to plain dict for JSON serialisation
            out = {}
            if result:
                try:
                    # DEEP convert. dict(result) is shallow, and every value here
                    # is an indigo.List — a Boost.Python type, not a list subclass
                    # — which the JSON encoder collapses to {} through its
                    # __dict__ fallback. The deprecation lists would arrive empty.
                    out = _deps_to_plain(result)
                except Exception:
                    out = {"_raw": str(result)}
            return {"success": True, "include_warnings": bool(include_warnings),
                    "deprecated": out}
        except Exception as exc:
            return self.handle_exception(exc, "get_deprecated_elements")

    def remove_all_delayed_actions(self) -> Dict[str, Any]:
        """Remove every pending delayed action across all schedules. Destructive."""
        self.log_incoming_request("remove_all_delayed_actions", {})
        try:
            indigo.server.removeAllDelayedActions()
            msg = "Removed all pending delayed actions"
            self.log_tool_outcome("remove_all_delayed_actions", True, msg)
            return {"success": True, "message": msg}
        except Exception as exc:
            return self.handle_exception(exc, "remove_all_delayed_actions")

    # ════════════════════════════════════════════════════════════════════════
    # Control pages
    # ════════════════════════════════════════════════════════════════════════

    def list_control_pages(self) -> Dict[str, Any]:
        """List all control pages with id/name/folder/hideTabBar."""
        self.log_incoming_request("list_control_pages", {})
        try:
            pages = []
            for cp in indigo.controlPages:
                pages.append({
                    "id":              cp.id,
                    "name":            cp.name,
                    "folderId":        getattr(cp, "folderId", 0),
                    "hideTabBar":      getattr(cp, "hideTabBar", False),
                    "remoteDisplay":   getattr(cp, "displayInRemoteUI", True),
                    "description":     getattr(cp, "description", ""),
                })
            return {"success": True, "count": len(pages), "control_pages": pages}
        except Exception as exc:
            return self.handle_exception(exc, "list_control_pages")

    def _control_page_elements(self, pid: int) -> Tuple[Optional[list], Optional[str]]:
        """Fetch and decode a control page's layout. Returns (elements, note).

        The IOM never covered control pages — indigo.ControlPage carries the
        page's own properties and NOTHING about its contents, and the `controls`
        attribute this method used to reach for has never existed on any Indigo
        version, so it silently returned an empty list for years. The layout is
        only reachable through indigo.rawServerRequest, the same undocumented
        call Perceptive Automation's own utils.py uses to render a page.

        Scope note: this stays a READ tool even though raw_server_request is
        ADMIN. That classification is about raw_server_request's open-ended
        surface — arbitrary Get* names — whereas this is one fixed call against a
        validated page id, returning data this tool already claimed to return.
        """
        fn = getattr(indigo, "rawServerRequest", None)
        if fn is None:
            return None, ("Page contents unavailable: indigo.rawServerRequest is "
                          "absent on this Indigo version.")
        try:
            raw = fn("GetControlPage", {"ID": pid,
                                        "GetPageFlags": PAGE_FLAGS_WITH_ACTIONS})
        except Exception as exc:
            return None, f"Page contents unavailable: {exc}"

        elements = []
        for entry in (raw.get("PageElemList", []) or []):
            try:
                elements.append(describe_element(dict(entry)))
            except Exception:
                # One malformed element must not cost the whole layout.
                elements.append({"type": "undecodable"})
        return elements, None

    @staticmethod
    def _flag_missing_targets(elements: list) -> int:
        """Mark elements pointing at objects that no longer exist.

        This is the reason to read a page at all: a control left behind by a
        deleted device still draws, and nothing in Indigo tells you it is dead.
        """
        missing = 0
        for el in elements:
            target = el.get("target")
            if not target or not target.get("collection"):
                continue
            coll = getattr(indigo, target["collection"], None)
            if coll is None:
                continue
            try:
                exists = target["id"] in coll
            except Exception:
                continue
            target["exists"] = exists
            if not exists:
                missing += 1
        return missing

    def get_control_page(self, page_id) -> Dict[str, Any]:
        """Return a control page's properties AND its layout."""
        self.log_incoming_request("get_control_page", {"page_id": page_id})
        try:
            pid = _coerce_id(page_id)
            cp = indigo.controlPages[pid]
            data = {
                "id":            cp.id,
                "name":          cp.name,
                "folderId":      getattr(cp, "folderId", 0),
                "hideTabBar":    getattr(cp, "hideTabBar", False),
                "remoteDisplay": getattr(cp, "displayInRemoteUI", True),
                "description":   getattr(cp, "description", ""),
                "width":         getattr(cp, "width", None),
                "height":        getattr(cp, "height", None),
            }

            elements, note = self._control_page_elements(pid)
            if elements is None:
                data["elements"] = []
                data["elements_note"] = note
            else:
                missing = self._flag_missing_targets(elements)
                data["elements"] = elements
                data["element_count"] = len(elements)
                if missing:
                    data["broken_references"] = missing
            return {"success": True, "control_page": data}
        except Exception as exc:
            return self.handle_exception(exc, "get_control_page")

    # ════════════════════════════════════════════════════════════════════════
    # Plugin updates — cross-plugin sweep
    # ════════════════════════════════════════════════════════════════════════

    def check_plugin_updates(self) -> Dict[str, Any]:
        """
        Walk every installed plugin via indigo.server.getPluginList() and report
        compatibleUpdateAvailable / latestCompatibleVers in one call. Saves the
        per-plugin round-trips that get_plugin_status would need.
        """
        self.log_incoming_request("check_plugin_updates", {})
        try:
            results: List[Dict[str, Any]] = []
            # getPluginList() returns PluginInfo objects, not id strings — use them
            # directly. Passing one back into getPlugin() raised a
            # getPlugin(PluginInfo) signature mismatch and serialised plugin_id as {}.
            plugins = indigo.server.getPluginList() or []
            for p in plugins:
                try:
                    if p is None:
                        continue
                    pid = getattr(p, "pluginId", "")
                    results.append({
                        "plugin_id":             pid,
                        "display_name":          getattr(p, "pluginDisplayName", pid),
                        "current_version":       getattr(p, "pluginVersion", None),
                        "latest_compatible":     getattr(p, "latestCompatibleVers", None),
                        "latest_any":            getattr(p, "latestVers", None),
                        "update_available":      bool(getattr(p, "compatibleUpdateAvailable", False)),
                        "incompatible_update":   bool(getattr(p, "incompatibleUpdateAvailable", False)),
                        "is_enabled":            bool(p.isEnabled()) if hasattr(p, "isEnabled") else None,
                        "is_running":            bool(p.isRunning()) if hasattr(p, "isRunning") else None,
                        "included_with_server":  bool(getattr(p, "includedWithServer", False)),
                        "download_url":          getattr(p, "latestCompatibleDownloadURL", ""),
                    })
                except Exception as inner:
                    results.append({"plugin_id": pid, "error": str(inner)})
            updates = [r for r in results if r.get("update_available")]
            return {
                "success":           True,
                "plugin_count":      len(results),
                "updates_available": len(updates),
                "updates":           updates,
                "all_plugins":       results,
            }
        except Exception as exc:
            return self.handle_exception(exc, "check_plugin_updates")

    # ════════════════════════════════════════════════════════════════════════
    # v2.9.0 — device diagnostics, energy reset, delayed actions, broadcasts
    # ════════════════════════════════════════════════════════════════════════

    def beep_device(self, device_id) -> Dict[str, Any]:
        """Ask a device to beep (identification). Not all devices support it."""
        self.log_incoming_request("beep_device", {"device_id": device_id})
        try:
            did = _coerce_id(device_id)
            dev = indigo.devices[did]
            indigo.device.beep(did)
            msg = f"Beep sent to '{dev.name}' (unsupported devices ignore it silently)"
            self.log_tool_outcome("beep_device", True, msg)
            return {"success": True, "device_id": did, "message": msg}
        except Exception as exc:
            return self.handle_exception(exc, "beep_device")

    # How long ping_device waits for the radio before answering "pending". The
    # ping blocks until the device answers or the interface gives up, which on
    # a dead Z-Wave node is many seconds — and the tool call runs on the web
    # server's request thread, so it must not wait that long.
    PING_WAIT_S = 5.0

    @staticmethod
    def _ping_payload(result) -> Dict[str, Any]:
        # ping answers {"Success": True, "TimeDelta": 16} (measured 19-11-2026),
        # perhaps as an indigo.Dict; normalise it.
        return _reply_dict(result)

    @staticmethod
    def _ping_message(name: str, payload: Dict[str, Any]) -> Tuple[bool, str]:
        read = read_zwave_reply(payload)
        ok = bool(read["acknowledged"])
        delta = read["time_delta_ms"]
        msg = (f"Ping '{name}': {'reachable' if ok else 'NO RESPONSE'}"
               + (f" ({delta} ms)" if delta is not None else ""))
        return ok, msg

    def ping_device(self, device_id) -> Dict[str, Any]:
        """Ping a device (Z-Wave reachability check). Returns the round-trip result.

        The ping runs in a worker thread. If it has not answered within
        PING_WAIT_S the reply says it is still waiting, and the worker writes
        the result to the event log when it arrives.
        """
        self.log_incoming_request("ping_device", {"device_id": device_id})
        try:
            did = _coerce_id(device_id)
            dev = indigo.devices[did]
            name = dev.name
            box: Dict[str, Any] = {"late": False}
            done = threading.Event()
            lock = threading.Lock()

            def _run():
                try:
                    box["result"] = indigo.device.ping(did, suppressLogging=True)
                except Exception as exc:   # reported by whoever reads the box
                    box["error"] = exc
                finally:
                    with lock:
                        done.set()
                        late = box["late"]
                    if late:
                        if "error" in box:
                            refusal = interface_refusal(box["error"])
                            said = refusal["error"] if refusal else box["error"]
                            self.logger.warning(f"Ping '{name}' failed: {said}")
                        else:
                            _, late_msg = self._ping_message(
                                name, self._ping_payload(box.get("result")))
                            self.logger.info(f"{late_msg} (answered after the tool replied)")

            threading.Thread(target=_run, name=f"cb-ping-{did}", daemon=True).start()
            done.wait(self.PING_WAIT_S)
            with lock:
                if not done.is_set():
                    box["late"] = True
            if box["late"]:
                msg = (f"Ping sent to '{name}'; no answer within {self.PING_WAIT_S:g} s. "
                       f"Still waiting — the result will be written to the Indigo event log.")
                self.log_tool_outcome("ping_device", True, msg)
                return {"success": True, "status": "pending", "device_id": did,
                        "message": msg}
            if "error" in box:
                raise box["error"]
            payload = self._ping_payload(box.get("result"))
            ok, msg = self._ping_message(name, payload)
            self.log_tool_outcome("ping_device", True, msg)
            return {"success": True, "status": "answered", "device_id": did,
                    "reachable": ok, "detail": payload, "message": msg}
        except Exception as exc:
            return self.handle_exception(exc, "ping_device")

    RESET_WAIT_S = 1.5

    def reset_energy_accumulator(self, device_id) -> Dict[str, Any]:
        """Reset a device's accumulated energy total (kWh) to zero."""
        self.log_incoming_request("reset_energy_accumulator", {"device_id": device_id})
        try:
            did = _coerce_id(device_id)
            dev = indigo.devices[did]
            previous = getattr(dev, "energyAccumTotal", None)
            if previous is None:
                return {
                    "success": False, "device_id": did,
                    "error": (f"Device '{dev.name}' reports no energy accumulator "
                              f"(energyAccumTotal is absent), so there is nothing to reset."),
                }
            indigo.device.resetEnergyAccumTotal(did)
            # Re-read rather than assume: the reset is a request to the owning
            # plugin, which may not honour it — and which answers in its own
            # time, so wait briefly for the zero before judging. A total that
            # has not reached zero yet is UNCONFIRMED, not failed.
            actual = previous
            poll = getattr(self.data_provider, "_poll_for_change", None)
            if callable(poll):
                try:
                    actual = poll(did, "energyAccumTotal", previous, timeout=self.RESET_WAIT_S,
                                  target=0)
                except Exception:
                    actual = previous
            if actual == previous:
                actual, _ = _readback(indigo.devices, did, "energyAccumTotal", 0.0)
            confirmed = (isinstance(actual, (int, float)) and not isinstance(actual, bool)
                         and abs(actual) < 1e-9)
            if confirmed:
                msg = f"Energy total reset on '{dev.name}' (was {previous} kWh)"
            else:
                msg = (f"Energy reset sent to '{dev.name}' but not yet confirmed — it "
                       f"still reports {actual} kWh (was {previous}). The owning plugin "
                       f"may apply it shortly; read the device again to check.")
            self.log_tool_outcome("reset_energy_accumulator", True, msg)
            return {"success": True, "status": "confirmed" if confirmed else "unconfirmed",
                    "device_id": did, "previous_kwh": previous, "current_kwh": actual,
                    "confirmed": confirmed, "message": msg}
        except Exception as exc:
            return self.handle_exception(exc, "reset_energy_accumulator")

    def device_remove_delayed_actions(self, device_id) -> Dict[str, Any]:
        """Cancel pending delayed/timed actions for ONE device (e.g. a queued
        duration-off), leaving every other device's delayed actions alone."""
        self.log_incoming_request("device_remove_delayed_actions", {"device_id": device_id})
        try:
            did = _coerce_id(device_id)
            dev = indigo.devices[did]
            indigo.device.removeDelayedActions(did)
            msg = f"Cleared delayed actions for '{dev.name}'"
            self.log_tool_outcome("device_remove_delayed_actions", True, msg)
            return {"success": True, "device_id": did, "message": msg}
        except Exception as exc:
            return self.handle_exception(exc, "device_remove_delayed_actions")

    # NOTE on the three broadcast commands below: they are NATIVE-protocol
    # broadcasts (Z-Wave / Insteon / X10 interfaces). Devices owned by plugins
    # (zigbee2mqtt, Shelly, Tasmota, ...) do NOT receive them — the description
    # says so, so Claude can warn the user rather than over-promise.

    def all_lights_off(self) -> Dict[str, Any]:
        """Send the native all-lights-off broadcast (Z-Wave/Insteon/X10 only)."""
        self.log_incoming_request("all_lights_off", {})
        try:
            indigo.dimmer.allLightsOff()
            msg = "All-lights-OFF broadcast sent to native-protocol interfaces"
            self.log_tool_outcome("all_lights_off", True, msg)
            return {"success": True, "message": msg,
                    "note": "Plugin-owned devices (zigbee2mqtt/Shelly/Tasmota) are not affected"}
        except Exception as exc:
            return self.handle_exception(exc, "all_lights_off")

    def all_lights_on(self) -> Dict[str, Any]:
        """Send the native all-lights-on broadcast (Z-Wave/Insteon/X10 only)."""
        self.log_incoming_request("all_lights_on", {})
        try:
            indigo.dimmer.allLightsOn()
            msg = "All-lights-ON broadcast sent to native-protocol interfaces"
            self.log_tool_outcome("all_lights_on", True, msg)
            return {"success": True, "message": msg,
                    "note": "Plugin-owned devices (zigbee2mqtt/Shelly/Tasmota) are not affected"}
        except Exception as exc:
            return self.handle_exception(exc, "all_lights_on")

    def all_devices_off(self) -> Dict[str, Any]:
        """Send the native all-off broadcast (Z-Wave/Insteon/X10 only)."""
        self.log_incoming_request("all_devices_off", {})
        try:
            indigo.device.allOff()
            msg = "All-devices-OFF broadcast sent to native-protocol interfaces"
            self.log_tool_outcome("all_devices_off", True, msg)
            return {"success": True, "message": msg,
                    "note": "Plugin-owned devices (zigbee2mqtt/Shelly/Tasmota) are not affected"}
        except Exception as exc:
            return self.handle_exception(exc, "all_devices_off")
