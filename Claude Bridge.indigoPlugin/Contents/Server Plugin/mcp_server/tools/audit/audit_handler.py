"""
Audit handler for ClaudeBridge MCP server.

Provides configuration health checks and housekeeping analysis:
  - audit_home            : comprehensive health check across all Indigo objects
  - find_devices_in_error : devices currently in error or offline state
  - find_low_battery      : devices with battery level below threshold
  - find_stale_devices    : devices with no state change in N days
  - audit_variables       : variables with empty/null values or no script references
  - find_conflicts        : duplicate names, shared addresses, scripts naming deleted ids
"""

import logging
import os
import re
import time
from typing import Any, Dict, List, Optional, Set

try:
    import indigo
except ImportError:
    pass

from ..base_handler import BaseToolHandler
from ...common.device_props import device_address, mask_text, shown_variable_value
from typing import TYPE_CHECKING

if TYPE_CHECKING:   # type hint only — importing it here would be circular
    from ...adapters.indigo_data_provider import IndigoDataProvider
from ...common.device_errors import brief as _brief, could_not_read, errors_among
from ...common.device_rows import never_changed
from ...common.battery import LOW_BATTERY_RULE_ALL, ZERO_NOTE, battery_sweep
from ...common.id_text import hits_in
from ...common.indigo_plain import deps_to_plain
from ...common.plugin_prefs import prefs_dir
from ...common.walk import having, note_counts, note_unreadable, walk
from ...common.script_refs import (
    LiveIds,
    judge,
    possible_lines,
    scripts_dirs as _scripts_dirs,
    iter_script_files as _iter_script_files,
    scan_scripts_for_ids as _scan_scripts_for_ids,
    sort_ids,
)


def _safe_len(collection) -> Optional[int]:
    try:
        return len(collection)
    except Exception:
        return None


def _days_since(ts) -> Optional[float]:
    """Return days since a timestamp (datetime or epoch float). None if unavailable."""
    try:
        if ts is None:
            return None
        if isinstance(ts, (int, float)):
            return (time.time() - float(ts)) / 86400.0
        # datetime object
        if hasattr(ts, "timestamp"):
            return (time.time() - ts.timestamp()) / 86400.0
    except Exception:
        pass
    return None


def _folder_of(dev, folders: Dict[int, str]) -> Dict[str, str]:
    """{"folderName": ...}, usually the room, or {} when it is in none."""
    name = folders.get(getattr(dev, "folderId", 0))
    return {"folderName": name} if name else {}


def _one_device_group(dev_ids: List[int]) -> Optional[bool]:
    """True when every id belongs to one Indigo device group — the sub-devices
    of one piece of hardware (a Z-Wave node's motion, lux and temperature
    devices), which share an address by design. Measured 24-09-2026: 15 of the
    17 "shared address" conflicts reported here were exactly that. Devices that
    share an address WITHOUT being grouped (two plugs given one IP) are still
    reported. None when Indigo could not say which devices are grouped."""
    try:
        group = set(indigo.device.getGroupList(dev_ids[0]))
    except Exception:
        return None
    return len(group) > 1 and set(dev_ids) <= group


class AuditHandler(BaseToolHandler):
    """Handler for Indigo configuration audit and housekeeping tools."""

    def __init__(
        self,
        data_provider: "IndigoDataProvider",
        logger: Optional[logging.Logger] = None,
    ):
        super().__init__(tool_name="audit", logger=logger)
        self.data_provider = data_provider
        self.structure_store = None      # the automations as saved, set by MCPHandler

    def _walk(self, collection, noun: str, *attributes: str):
        """Every object of a collection that gives its id, name and these."""
        return walk(collection, having("id", "name", *attributes), noun, self.logger)

    def _devices(self):
        return self._walk(indigo.devices, "device", "enabled", "pluginId")

    def _folder_names(self) -> Dict[int, str]:
        """{device folder id: name}, empty when the folders cannot be read."""
        try:
            return {f.id: str(f.name) for f in indigo.devices.folders}
        except Exception:
            return {}

    # ────────────────────────────────────────────────────────────────────────
    # audit_home — comprehensive health snapshot
    # ────────────────────────────────────────────────────────────────────────

    def audit_home(self) -> Dict[str, Any]:
        """
        Run a full configuration health check and return a summary covering:
        devices in error, low-battery devices, stale devices, empty variables,
        disabled triggers, disabled schedules, and a count of Python scripts.
        """
        self.log_incoming_request("audit_home", {})
        try:
            no_error_state: List[Dict[str, Any]] = []
            no_last_change: List[Dict[str, Any]] = []
            devices    = self._devices()
            variables  = self._walk(indigo.variables, "variable", "value")
            triggers   = self._walk(indigo.triggers, "trigger", "enabled")
            schedules  = self._walk(indigo.schedules, "schedule", "enabled")
            groups     = walk(indigo.actionGroups, None, "action group", self.logger)
            folders_by_id = self._folder_names()
            errors     = self._collect_device_errors(devices, no_error_state)
            batteries  = self._collect_low_battery(devices, 20, folders_by_id)
            stale      = self._collect_stale_devices(devices, 7, no_last_change, folders_by_id)
            doubtful   = self._collect_doubtful_batteries(devices)

            # Variables with empty or "null" values.
            # "false" is NOT one of them: every boolean flag in the estate sits
            # at "false" half the time, and counting those made the audit's
            # empty-variable figure meaningless — the number moved with the
            # state of the house rather than with anything needing attention.
            empty_vars = []
            for v in variables:
                val = str(v.value).strip().lower()
                if val in ("", "none", "null") and not v.readOnly:
                    empty_vars.append({"id": v.id, "name": v.name, "value": v.value})

            # Disabled triggers
            disabled_triggers = []
            for t in triggers:
                if not t.enabled:
                    disabled_triggers.append({"id": t.id, "name": t.name})

            # Disabled schedules
            disabled_schedules = []
            for s in schedules:
                if not s.enabled:
                    disabled_schedules.append({"id": s.id, "name": s.name})

            # Script count (across both Indigo script folders)
            unreadable: List[str] = []
            folders      = _scripts_dirs()
            script_count = (sum(1 for _ in _iter_script_files(folders, unreadable))
                            + len(unreadable)) if folders else None

            result = {
                "success": True,
                "summary": {
                    "devices_in_error":    len(errors),
                    "low_battery_devices": len(batteries),
                    "battery_reported_zero": len(doubtful["zero"]),
                    "stale_devices_7d":    len(stale),
                    "never_changed":       sum(1 for d in stale if d.get("never_changed")),
                    "empty_variables":     len(empty_vars),
                    "disabled_triggers":   len(disabled_triggers),
                    "disabled_schedules":  len(disabled_schedules),
                    "python_scripts":      script_count,
                    "total_devices":       len(devices) + devices.unreadable,
                    # len() counts devices whose config was never saved, which
                    # iterating indigo.devices skips (measured under Indigo).
                    "total_devices_len":   _safe_len(indigo.devices),
                    "total_variables":     len(variables) + variables.unreadable,
                    "total_triggers":      len(triggers) + triggers.unreadable,
                    "total_schedules":     len(schedules) + schedules.unreadable,
                    "total_action_groups": len(groups) + groups.unreadable,
                },
                "devices_in_error":   errors[:20],
                "low_battery":        batteries[:20],
                "low_battery_rule":   LOW_BATTERY_RULE_ALL,
                "battery_reported_zero": doubtful["zero"][:20],
                "stale_devices":      stale[:20],
                "empty_variables":    empty_vars[:20],
                "disabled_triggers":  disabled_triggers[:20],
                "disabled_schedules": disabled_schedules[:20],
            }
            note_counts(result, devices=devices, variables=variables, triggers=triggers,
                        schedules=schedules, action_groups=groups)
            # Devices each check had to pass over, so a short list is not read
            # as a clean bill of health.
            passed_over = could_not_read(
                {"error_state": no_error_state, "last_changed": no_last_change,
                 "battery": doubtful["unusable"]}, 20)
            if passed_over:
                result["could_not_read"] = passed_over
            if not folders:
                result["scripts_note"] = "No Indigo script folder was found."
            self.log_tool_outcome("audit_home", True, "Home audit complete")
            return result
        except Exception as exc:
            return self.handle_exception(exc, "audit_home")

    # ────────────────────────────────────────────────────────────────────────
    # find_devices_in_error
    # ────────────────────────────────────────────────────────────────────────

    def find_devices_in_error(self) -> Dict[str, Any]:
        """Return all devices currently in error or offline state."""
        self.log_incoming_request("find_devices_in_error", {})
        try:
            skipped: List[Dict[str, Any]] = []
            devices = self._devices()
            errors = self._collect_device_errors(devices, skipped)
            result = {
                "success": True,
                "count":   len(errors),
                "devices": errors,
            }
            if skipped:
                result["could_not_read"] = skipped
                result["note"] = (f"The error state of {len(skipped)} device(s) could not be "
                                  f"read, so they are neither in error nor clear of it.")
            note_unreadable(result, devices.unreadable, "device")
            self.log_tool_outcome("find_devices_in_error", True,
                                  f"{len(errors)} devices in error")
            return result
        except Exception as exc:
            return self.handle_exception(exc, "find_devices_in_error")

    def _collect_device_errors(self, devices, skipped: Optional[list] = None) -> List[Dict[str, Any]]:
        """Devices in error; one whose error state cannot be read goes in `skipped`."""
        errors, not_read = errors_among(devices)
        if skipped is not None:
            skipped += [_brief(dev) for dev in not_read]
        return [{
            "id":         dev.id,
            "name":       dev.name,
            "error":      err,
            "plugin_id":  dev.pluginId,
            "enabled":    dev.enabled,
        } for dev, err in errors]

    # ────────────────────────────────────────────────────────────────────────
    # find_low_battery
    # ────────────────────────────────────────────────────────────────────────

    def find_low_battery(self, threshold: int = 20) -> Dict[str, Any]:
        """Return devices whose battery reads at or below the threshold (%), and
        apart from them the ones that report 0% or a figure that means nothing."""
        self.log_incoming_request("find_low_battery", {"threshold": threshold})
        try:
            try:
                threshold = int(threshold)
            except (ValueError, TypeError):
                self.logger.warning(
                    f"find_low_battery: non-numeric threshold {threshold!r}; using 20"
                )
                threshold = 20
            devices = self._devices()
            low = self._collect_low_battery(devices, threshold, self._folder_names())
            result = {
                "success":   True,
                "threshold": threshold,
                "count":     len(low),
                "devices":   low,
                "rule":      LOW_BATTERY_RULE_ALL,
            }
            doubtful = self._collect_doubtful_batteries(devices)
            result["reported_zero_count"] = len(doubtful["zero"])
            if doubtful["zero"]:
                result["reported_zero"]      = doubtful["zero"]
                result["reported_zero_note"] = (
                    f"{ZERO_NOTE[0].upper()}{ZERO_NOTE[1:]}. Which it is cannot be told from "
                    f"here: look at when the device last reported.")
            if doubtful["unusable"]:
                result["unusable_reading"]      = doubtful["unusable"]
                result["unusable_reading_note"] = ("The battery figure could not be read, or is "
                                                   "not a percentage.")
            note_unreadable(result, devices.unreadable, "device")
            self.log_tool_outcome("find_low_battery", True,
                                  f"{len(low)} devices below {threshold}%")
            return result
        except Exception as exc:
            return self.handle_exception(exc, "find_low_battery")

    def _collect_low_battery(self, devices, threshold: int,
                             folders: Dict[int, str]) -> List[Dict[str, Any]]:
        # Disabled devices count here (LOW_BATTERY_RULE_ALL); home_status
        # counts enabled ones only. Each entry says which it is.
        return [{
            "id":           dev.id,
            "name":         dev.name,
            "battery_pct":  pct,
            "plugin_id":    dev.pluginId,
            "enabled":      bool(getattr(dev, "enabled", True)),
            **_folder_of(dev, folders),
        } for dev, pct in battery_sweep(devices, threshold, include_disabled=True)["low"]]

    def _collect_doubtful_batteries(self, devices) -> Dict[str, List[Dict[str, Any]]]:
        """{"zero": [...], "unusable": [...]}: the devices the low-battery list
        leaves out although it cannot say their batteries are well."""
        sweep = battery_sweep(devices, 0, include_disabled=True)
        return {key: [_brief(dev) for dev in sweep[key]] for key in ("zero", "unusable")}

    # ────────────────────────────────────────────────────────────────────────
    # find_stale_devices
    # ────────────────────────────────────────────────────────────────────────

    def find_stale_devices(self, days: int = 7) -> Dict[str, Any]:
        """
        Return devices whose lastChanged timestamp is more than `days` days ago,
        among ENABLED devices (disabled ones are skipped; virtual devices are not).
        """
        self.log_incoming_request("find_stale_devices", {"days": days})
        try:
            try:
                days = float(days)
                days = int(days) if days == int(days) else days
            except (ValueError, TypeError):
                self.logger.warning(
                    f"find_stale_devices: non-numeric days {days!r}; using 7"
                )
                days = 7
            skipped: List[Dict[str, Any]] = []
            devices = self._devices()
            stale = self._collect_stale_devices(devices, days, skipped, self._folder_names())
            result = {
                "success":   True,
                "threshold_days": days,
                "count":     len(stale),
                "never_changed_count": sum(1 for d in stale if d.get("never_changed")),
                "devices":   stale,
            }
            if skipped:
                result["could_not_read"] = skipped
                result["note"] = (f"When {len(skipped)} device(s) last changed could not be "
                                  f"read, so they may be stale too.")
            note_unreadable(result, devices.unreadable, "device")
            self.log_tool_outcome("find_stale_devices", True,
                                  f"{len(stale)} devices stale > {days}d")
            return result
        except Exception as exc:
            return self.handle_exception(exc, "find_stale_devices")

    def _collect_stale_devices(self, devices, days: int, skipped: Optional[list],
                               folders: Dict[int, str]) -> List[Dict[str, Any]]:
        """Longest unchanged first, then the devices with no change on record.
        One whose last change cannot be read goes in `skipped`."""
        stale, never = [], []
        for dev in devices:
            if not dev.enabled:
                continue
            try:
                lc = dev.lastChanged
            except Exception:
                lc = None
            if never_changed(lc):
                never.append({
                    "id":           dev.id,
                    "name":         dev.name,
                    "days_since_change": None,
                    "last_changed": None,
                    "never_changed": True,
                    "plugin_id":    dev.pluginId,
                    **_folder_of(dev, folders),
                })
                continue
            age = _days_since(lc)
            if age is None:
                if skipped is not None:
                    skipped.append(_brief(dev))
            elif age > days:
                stale.append({
                    "id":           dev.id,
                    "name":         dev.name,
                    "days_since_change": round(age, 1),
                    "last_changed": str(lc) if lc else None,
                    "plugin_id":    dev.pluginId,
                    **_folder_of(dev, folders),
                })
        stale.sort(key=lambda x: x["days_since_change"], reverse=True)
        return stale + never

    # ────────────────────────────────────────────────────────────────────────
    # audit_variables
    # ────────────────────────────────────────────────────────────────────────

    def audit_variables(self) -> Dict[str, Any]:
        """
        Report variables for which NO reference can be found anywhere ClaudeBridge
        can see, and separately flag variables whose value is empty/None/'null'.

        A variable is only listed as 'unreferenced' when ALL of these hold:
          1. its numeric ID is not found in either Indigo script folder
             (Scripts + Python Scripts), AND
          2. its NAME is not found (word-boundary) in any script — variables are
             often used by name, not ID, AND
          3. indigo.variable.getDependencies() returns no triggers / schedules /
             action groups / control pages / devices / variables referencing it, AND
          4. its ID is in no automation's messages or embedded scripts, no other
             variable's value, and no device's or plugin's settings.

        This is deliberately a CANDIDATE list, not a safe-to-delete list: a plugin
        that hard-codes the ID in its own source is invisible to all four checks,
        so the caller must still re-check (getDependencies immediately before any
        delete) before acting. Name matching errs toward 'referenced' on purpose —
        a false 'referenced' is safe, a false 'unreferenced' could cost a live
        variable.
        """
        self.log_incoming_request("audit_variables", {})
        try:
            script_dirs = _scripts_dirs()
            id_map      = _scan_scripts_for_ids(script_dirs)
            # One corpus for name-based detection (read each file once).
            not_read: List[str] = []
            corpus = "\n".join(content for _name, content
                               in _iter_script_files(script_dirs, not_read))
            # ...and one token set over it. The per-variable `\b<name>\b` regex
            # rescanned the ENTIRE corpus once per variable — O(variables ×
            # corpus), seconds of frozen dispatch thread on a large estate. Indigo
            # variable names carry no spaces, so a whole-word match on a \w+ name
            # is exactly a token-set membership test. Names with any non-word
            # character still take the regex path, so behaviour is unchanged.
            corpus_tokens = set(re.findall(r"\w+", corpus))

            unused      = []
            problematic = []
            total = failed = 0

            variables = self._walk(indigo.variables, "variable", "value")
            for v in variables:
                val = str(v.value).strip().lower()
                total += 1

                in_scripts = id_map.get(v.id, [])
                if not v.name:
                    name_ref = False
                elif re.fullmatch(r"\w+", v.name):
                    name_ref = v.name in corpus_tokens
                else:
                    name_ref = re.search(
                        r"\b" + re.escape(v.name) + r"\b", corpus
                    ) is not None

                # Authoritative reverse-dependency check (the data behind Indigo's
                # own "used by…" delete warning).
                # Only the question to Indigo is inside the try: a mistake of our
                # own in there once looked like a failed check for every variable,
                # and the list was always empty.
                try:
                    deps = indigo.variable.getDependencies(v.id)
                    if deps is None:
                        raise ValueError("no answer")
                except Exception as exc:
                    # Fail CLOSED: if we couldn't determine dependencies, do NOT
                    # imply the variable is unreferenced — flagging a referenced
                    # var as a deletion candidate is the dangerous direction.
                    self.logger.debug(f"[audit]: getDependencies({v.id}) failed: {exc}")
                    failed += 1
                    dep_check_failed, linked = True, False
                else:
                    dep_check_failed = False
                    linked = any(deps_to_plain(deps).values())

                if (not in_scripts and not name_ref
                        and not linked and not dep_check_failed):
                    unused.append({
                        "id":    v.id,
                        "name":  v.name,
                        "value": shown_variable_value(v.name, v.value),
                    })

                if val in ("", "none", "null") and not v.readOnly:
                    problematic.append({
                        "id":    v.id,
                        "name":  v.name,
                        "value": v.value,
                        "issue": "empty/null value",
                    })

            gaps = []
            if unused:
                held = self._held_elsewhere(variables, {row["id"] for row in unused}, gaps)
                unused = [row for row in unused if row["id"] not in held]

            result = {
                "success":              True,
                "total_variables":      total,
                # Null, not 0, when Indigo could not be asked about any of them.
                "unreferenced_count":   None if total and failed == total else len(unused),
                "dependency_check_failed": failed,
                "problematic_count":    len(problematic),
                "note": (
                    "'unreferenced' = no reference found by ID OR name in either "
                    "script folder (Scripts + Python Scripts), no getDependencies "
                    "link, and its ID in no automation, other variable's value, or "
                    "device's or plugin's settings. This is a CANDIDATE list, NOT "
                    "'safe to delete' — a plugin that hard-codes the ID in its own "
                    "source cannot be detected here. "
                    "Always re-check (e.g. find_automation_references) immediately before deleting."
                ),
                "unreferenced": unused,
                "problematic":  problematic,
            }
            note_unreadable(result, variables.unreadable, "variable")
            if failed:
                gaps.append(f"Indigo could not say what uses {failed} of the {total} "
                            f"variables, so none of those is listed")
            if not script_dirs:
                gaps.append("no Indigo script folder was found, so scripts were not searched")
            if not_read:
                result["scripts_not_read"] = not_read
                gaps.append(f"{len(not_read)} script(s) could not be read, so a listed variable "
                            f"may be used there")
            if gaps:
                text = "; ".join(gaps)
                result["not_checked"] = f"{text[0].upper()}{text[1:]}."
            self.log_tool_outcome("audit_variables", True,
                                  f"{len(unused)} candidate-unreferenced, {len(problematic)} problematic")
            return result
        except Exception as exc:
            return self.handle_exception(exc, "audit_variables")

    def _held_elsewhere(self, variables, candidates: Set[int], gaps: List[str]) -> Set[int]:
        """Those of the candidates whose id stands somewhere else that
        find_automation_references looks: an automation's messages and scripts,
        another variable's value, a device's or a plugin's settings. A place
        that cannot be read is named in gaps. A number that only looks like the
        id errs the safe way: the variable is not listed."""
        held: Set[int] = set()
        store = self.structure_store
        if store is None or not store.freshness().get("available"):
            gaps.append("the automations' own messages and scripts could not be searched")
        else:
            held.update(i for i in candidates if store.find_references("variable", i))

        def note(value, own=None):
            held.update(hit.id for hit in hits_in(value) if hit.kind != "device" and hit.id != own)

        for var in variables:
            note(str(var.value), var.id)
        unread = 0
        for dev in self._devices():
            try:
                note(dev.globalProps)
            except Exception:
                unread += 1
        if unread:
            gaps.append(f"the settings of {unread} device(s) could not be read")
        folder = prefs_dir()
        try:
            files = [e.path for e in os.scandir(folder) if e.name.endswith(".indiPref")]
            for path in files:
                with open(path, encoding="utf-8", errors="replace") as f:
                    note(f.read())
        except (OSError, TypeError):             # no folder, or one that cannot be opened
            gaps.append("plugins' settings files could not all be searched")
        return held & candidates

    # ────────────────────────────────────────────────────────────────────────
    # dependency_map
    # ────────────────────────────────────────────────────────────────────────

    # ────────────────────────────────────────────────────────────────────────
    # find_conflicts
    # ────────────────────────────────────────────────────────────────────────

    def find_conflicts(self) -> Dict[str, Any]:
        """
        Detect configuration conflicts in Indigo.

        Device conflicts:
          - Duplicate device names (two devices with the same name)
          - Multiple devices sharing the same hardware address

        Automation conflicts:
          - Triggers with duplicate names
          - Python scripts naming IDs that nothing in Indigo has any more
            (orphaned references — the device or automation was likely deleted)
          - Multiple scripts writing to the same variable ID via updateValue()
            (potential race condition)
        """
        self.log_incoming_request("find_conflicts", {})
        try:
            # ── Collect the ids Indigo has ────────────────────────────────
            live = LiveIds(indigo)

            # ── Device: duplicate names ────────────────────────────────────
            name_map: Dict[str, List] = {}
            addr_map: Dict[str, List] = {}
            devices  = self._devices()
            triggers = self._walk(indigo.triggers, "trigger", "enabled")
            for dev in devices:
                name_map.setdefault(dev.name.lower(), []).append(
                    {"id": dev.id, "name": dev.name, "enabled": dev.enabled}
                )
                # device_address, not dev.address: many plugins leave the
                # native attribute EMPTY and keep the real address in their own
                # props. Live 21-Jul-2026 — all 19 ShellyDirect devices had an
                # empty dev.address, so this check was blind to every one of
                # them and reported "no duplicates" over a real IP clash.
                addr = device_address(dev)
                if addr:
                    # Keyed by plugin as well: Z-Wave node "41" and another
                    # plugin's "41" are different things (3.0.2). Compared as it
                    # is, shown without the login it may hold.
                    addr_map.setdefault((dev.pluginId, addr), []).append(
                        {"id": dev.id, "name": dev.name, "address": mask_text(addr),
                         "addressSource": ("native"
                                           if (getattr(dev, "address", "") or "").strip()
                                           else "pluginProps")}
                    )

            duplicate_names = [
                {"name": devs[0]["name"], "devices": devs}
                for devs in name_map.values() if len(devs) > 1
            ]
            shared_addresses = []
            for key, devs in addr_map.items():
                grouped = _one_device_group([d["id"] for d in devs]) if len(devs) > 1 else True
                if grouped:
                    continue
                shared = {"address": mask_text(key[1]), "plugin_id": key[0], "devices": devs}
                if grouped is None:
                    shared["note"] = ("Whether these are parts of one device could not be read "
                                      "from Indigo, so this may be no conflict.")
                shared_addresses.append(shared)

            # ── Automation: duplicate trigger names ────────────────────────
            trig_name_map: Dict[str, List] = {}
            for t in triggers:
                trig_name_map.setdefault(t.name.lower(), []).append(
                    {"id": t.id, "name": t.name, "enabled": t.enabled}
                )
            duplicate_trigger_names = [
                {"name": trigs[0]["name"], "triggers": trigs}
                for trigs in trig_name_map.values() if len(trigs) > 1
            ]

            # ── Script analysis (across BOTH Indigo script folders) ────────
            script_dirs = _scripts_dirs()

            # One pass over the script folders, and one rule for which numbers
            # are ids (script_refs.ids_in_script), shared with the
            # orphaned_scripts audit.
            unreadable: List[str] = []
            files  = list(_iter_script_files(script_dirs, unreadable))
            sorted_ids = sort_ids(files)
            not_judged = unreadable + [s["script"] for s in sorted_ids["not_judged"]]

            # Write conflicts: multiple scripts calling updateValue(SAME_VAR_ID)
            write_pat = re.compile(r"updateValue\s*\(\s*(\d{6,12})\s*[,)]")
            var_ids   = live.by_collection.get("variables", set())
            write_map: Dict[int, List[str]] = {}
            for name, content in files:
                for m in write_pat.findall(content):
                    iid = int(m)
                    if iid in var_ids:
                        write_map.setdefault(iid, [])
                        if name not in write_map[iid]:
                            write_map[iid].append(name)

            gone, not_known = judge(sorted_ids["ids"], live)
            orphaned_refs = [
                {"id": iid, "scripts": sorted_ids["ids"][iid],
                 "note": "Used as an id in scripts, but no device, variable, action group, "
                         "trigger or schedule has it"}
                for iid in sorted(gone)
            ]
            # Numbers that may be ids are listed by line and not counted.
            possible_refs = [{"script": name, "lines": lines}
                             for name, numbers in sorted(sorted_ids["possible"].items())
                             if (lines := possible_lines(numbers, live))]
            could_judge = bool(script_dirs) and not live.not_read and not not_known

            write_conflicts = []
            for var_id, scripts in write_map.items():
                if len(scripts) > 1:
                    vname = ""
                    try:
                        vname = indigo.variables[var_id].name
                    except Exception:
                        pass
                    write_conflicts.append({
                        "variable_id":   var_id,
                        "variable_name": vname,
                        "scripts":       scripts,
                        "note": "Multiple scripts write to this variable — potential race condition",
                    })

            total_conflicts = (len(duplicate_names) + len(shared_addresses)
                               + len(duplicate_trigger_names)
                               + len(orphaned_refs) + len(write_conflicts))

            result = {
                "success": True,
                "summary": {
                    "duplicate_device_names":   len(duplicate_names),
                    "shared_device_addresses":  len(shared_addresses),
                    "duplicate_trigger_names":  len(duplicate_trigger_names),
                    "orphaned_script_refs":     len(orphaned_refs) if could_judge else None,
                    "variable_write_conflicts": (
                        len(write_conflicts) if script_dirs and "variables" in live.by_collection
                        else None),
                    "total_conflicts":          total_conflicts,
                },
                "device_conflicts": {
                    "duplicate_names":  duplicate_names[:20],
                    "shared_addresses": shared_addresses[:20],
                },
                "automation_conflicts": {
                    "duplicate_trigger_names":  duplicate_trigger_names[:20],
                    "orphaned_script_refs":     orphaned_refs[:30],
                    "possible_script_refs":     possible_refs[:30],
                    "variable_write_conflicts": write_conflicts[:20],
                },
            }
            note_counts(result, devices=devices, triggers=triggers)
            if not script_dirs:
                result["scripts_note"] = "No Indigo script folder was found, so no script " \
                                         "was checked."
            if not_judged:
                result["scripts_not_judged"] = not_judged
            if live.not_read:
                result["collections_not_read"] = live.not_read
            if not_known:
                result["ids_not_judged"] = sorted(not_known)
            self.log_tool_outcome("find_conflicts", True,
                                  f"{total_conflicts} potential conflicts found")
            return result
        except Exception as exc:
            return self.handle_exception(exc, "find_conflicts")
