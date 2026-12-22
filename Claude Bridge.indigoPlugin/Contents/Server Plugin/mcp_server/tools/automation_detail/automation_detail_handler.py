"""
Automation introspection handler for ClaudeBridge MCP server.

Tools:
  - get_trigger_details        : full trigger definition incl. action steps
  - get_schedule_details       : full schedule definition incl. timing + steps
  - get_action_group_details   : full action group definition incl. steps
  - find_automation_references : role-tagged reverse lookup for an entity
  - explain_one_change         : for explain_device_changes, one change in depth: rank likely causes of a device change

Action steps, conditions and embedded scripts come from the read-only
.indiDb structure store (the IOM does not expose them); live fields
(enabled, next execution) come from the IOM and always win where both exist.
find_automation_references also scans the two script folders on disk, which
neither of those sources covers.
"""

import datetime
import logging
from typing import Any, Dict, List, Optional, Tuple, Union

try:
    import indigo
except ImportError:
    pass

from ..base_handler import BaseToolHandler
from ...adapters.indidb.store import unread_warning
from ...common.indigo_plain import to_plain
from typing import TYPE_CHECKING

if TYPE_CHECKING:   # type hint only — importing it here would be circular
    from ...adapters.indigo_data_provider import IndigoDataProvider
from ...adapters.indidb import IndiDbStructureStore
from ...common.arg_coercion import window_length
from ...common.delete_effects import server_dependencies
from ...common.device_props import shown_state_value, shown_variable_value
from ...common.id_text import holds_id
from ...common import names, text_filter
from ...common.refusals import no_such
from ...common.script_refs import find_script_references, scripts_dirs, unread_note
from ...common.text_safety import short_label
from . import change_engine, change_words as words, detail_renderer
from .script_map import NOT_RUN_BY, ScriptMap

AUTOMATION_TYPES = ("trigger", "schedule", "action_group")
REFERENCE_TYPES = ("device", "variable", "action_group")

# Most entries explain_one_change holds from one scan. It keeps only the lines
# it can use (automation activity and lines naming the target), so this is a
# guard against a runaway log, not a window: a fortnight of this house's log
# holds a few thousand such lines.
INVESTIGATE_MAX_ENTRIES = 50000

# around_time finds a change this near it, or says how far off the nearest is.
AROUND_WINDOW_HOURS = 12
# The furthest back a change is looked for, and so the longest look around one.
SEARCH_MAX_DAYS = 14
AROUND_NEAR_SECONDS = 300

_LIVE_COLLECTIONS = {
    "trigger":      "triggers",
    "schedule":     "schedules",
    "action_group": "actionGroups",
}

_DEPENDENCY_NAMESPACES = {
    "device":       "device",
    "variable":     "variable",
    "action_group": "actionGroup",
}


def live_variables() -> List[Any]:
    """Every Indigo variable, whether iterating gives objects or ids."""
    return [v if hasattr(v, "value") else indigo.variables[v] for v in indigo.variables]


def variables_holding(variables: Any, kind: str, entity_id: int) -> List[Dict[str, Any]]:
    """The variables whose value holds an object's id, alone, in a list, or in
    a substitution: often how a script is told which devices to use. The value
    itself is not shown. Errors are the caller's to report."""
    return [{"entity_type": "variable", "id": var.id, "name": str(var.name),
             "role": "text_reference", "detail": f"id {entity_id} found in its value",
             "confidence": "heuristic"}
            for var in variables
            if not (kind == "variable" and var.id == entity_id)
            and holds_id(str(var.value), entity_id, kind)]


class AutomationDetailHandler(BaseToolHandler):
    """Handler for automation introspection and cause investigation."""

    def __init__(
        self,
        data_provider: "IndigoDataProvider",
        structure_store: IndiDbStructureStore,
        log_query_handler=None,
        logger: Optional[logging.Logger] = None,
        script_dirs_provider=None,
    ):
        super().__init__(tool_name="automation_detail", logger=logger)
        self.data_provider = data_provider
        self.structure_store = structure_store
        self.log_query_handler = log_query_handler
        # Injectable so the script scan can be driven against a temp folder in
        # tests; defaults to the real Indigo script folders.
        self.script_dirs_provider = script_dirs_provider or scripts_dirs
        # The DeviceControlMap, which sets itself here; explain_one_change uses
        # its readers. One is made when nothing else has.
        self.control_map = None

    # ── Shared resolution helpers ────────────────────────────────────────────

    def _lookup_name(self, kind: str, entity_id: int) -> Optional[str]:
        """Name from the structure store, falling back to the live IOM
        (a freshly created element may not be in the file yet)."""
        name = self.structure_store.lookup_name(kind, entity_id)
        if name is not None:
            return name
        try:
            if kind == "device" and entity_id in indigo.devices:
                return indigo.devices[entity_id].name
            if kind == "variable" and entity_id in indigo.variables:
                return indigo.variables[entity_id].name
            collection_name = _LIVE_COLLECTIONS.get(kind)
            if collection_name is not None:
                collection = getattr(indigo, collection_name)
                if entity_id in collection:
                    return collection[entity_id].name
        except Exception:
            pass
        return None

    def _display_name(self, kind: str, entity_id: Any) -> str:
        if isinstance(entity_id, int):
            name = self._lookup_name(kind, entity_id)
            if name is not None:
                return name
        return str(entity_id)

    def _resolve_structure(
        self, entity_type: str, id_or_name: Union[int, str]
    ) -> Tuple[Optional[int], Optional[dict], Optional[str]]:
        """
        Resolve a db-file structure by numeric ID or (case-insensitive,
        unique) name. Returns (id, record, error_message).
        """
        structures = self.structure_store.get_all_structures(entity_type)
        matches = names.called(structures.items(), id_or_name,
                               key=lambda pair: str(pair[1].get("Name", "")))
        try:
            # Read as the tools that act read it: "+12" and "1_2" are names.
            entity_id = names.whole_id(id_or_name)
            if entity_id is None:
                raise ValueError
            record = structures.get(entity_id)
            if record is not None:
                return entity_id, record, None
            if matches:                    # something called "2025", not an id
                raise ValueError
            # Indigo keeps its own sunrise and sunset schedules in memory and
            # never writes them to the database file, so "not flushed yet"
            # would send the caller waiting for something that cannot come
            # (seen on Indigo 2025.2, 07-12-2026).
            live_name = None
            if entity_type == "schedule":
                try:
                    live_name = self._lookup_name(entity_type, entity_id)
                except Exception:
                    # A name lookup that fails must not turn "not found"
                    # into an error of its own.
                    live_name = None
            if live_name is not None and str(live_name).startswith("_internal_"):
                return None, None, (
                    f"{entity_type} {entity_id} ('{live_name}') is one of Indigo's own "
                    f"schedules (sunrise and sunset). The server keeps it in memory and "
                    f"does not write it to the database file, so it has no steps or "
                    f"conditions to read")
            return None, None, (
                f"{entity_type} {entity_id} not found in the database file "
                f"(a very recent creation may not be flushed yet)")
        except (ValueError, TypeError):
            pass

        if len(matches) == 1:
            return matches[0][0], matches[0][1], None
        if len(matches) > 1:
            ids = ", ".join(str(eid) for eid, _ in matches)
            return None, None, (
                f"Name '{id_or_name}' matches {len(matches)} {entity_type}s "
                f"({ids}) — use the numeric ID")
        return None, None, f"{entity_type} '{id_or_name}' not found"

    def _live_enrichment(self, entity_type: str, entity_id: int) -> Dict[str, Any]:
        """Live IOM fields that beat the (possibly stale) file copy."""
        live: Dict[str, Any] = {}
        try:
            collection = getattr(indigo, _LIVE_COLLECTIONS[entity_type])
            if entity_id not in collection:
                return live
            elem = collection[entity_id]
            # Name FIRST, and `enabled` guarded on its own. An indigo.ActionGroup
            # has no `enabled` attribute, so reading it first raised immediately
            # and the blanket except returned an EMPTY dict for every action
            # group — the live name never won over the file copy, silently
            # breaking this method's whole contract. Per-attribute guards keep one
            # missing field from discarding all the others, as nextExecution
            # already does below.
            live["name"] = elem.name
            try:
                live["enabled"] = elem.enabled
            except AttributeError:
                pass          # action groups have no enabled state
            if entity_type == "schedule":
                try:
                    nxt = elem.nextExecution
                    live["next_execution"] = str(nxt) if nxt else None
                except AttributeError:
                    pass
        except Exception:
            pass
        return live

    # ── get_{trigger,schedule,action_group}_details ─────────────────────────

    def get_details(
        self,
        entity_type: str,
        entity_id: Union[int, str],
        include_scripts: bool = True,
    ) -> Dict[str, Any]:
        self.log_incoming_request(f"get_{entity_type}_details",
                                  {"entity_id": entity_id})
        try:
            if entity_type not in AUTOMATION_TYPES:
                return {"success": False,
                        "error": f"Invalid entity_type '{entity_type}' — "
                                 f"valid: {', '.join(AUTOMATION_TYPES)}"}
            resolved_id, record, error = self._resolve_structure(entity_type, entity_id)
            if record is None:
                # not_found is True only when the database was read and the
                # object is not in it: a file that is missing or failing to
                # read is a fault, not an answer about the object.
                failing = getattr(self.structure_store, "current_file_failing", None)
                not_found = not (callable(failing) and failing())
                if not not_found:
                    error = (f"Claude Bridge could not read Indigo's database file just now, so "
                             f"it cannot say whether there is a {entity_type} "
                             f"{short_label(str(entity_id))}. Try again in a moment.")
                return {"success": False, "error": error, "not_found": not_found}

            if entity_type == "trigger":
                details = detail_renderer.render_trigger_details(
                    record, self._lookup_name, include_scripts)
            elif entity_type == "schedule":
                details = detail_renderer.render_schedule_details(
                    record, self._lookup_name, include_scripts)
            else:
                details = detail_renderer.render_action_group_details(
                    record, self._lookup_name, include_scripts)

            self._add_present_values(details.get("condition"))
            details.update(self._live_enrichment(entity_type, resolved_id))
            details["success"] = True
            details["structure_source"] = self.structure_store.freshness()
            self.log_tool_outcome(f"get_{entity_type}_details", True,
                                  f"'{details.get('name')}' ({resolved_id})")
            return details
        except Exception as exc:
            return self.handle_exception(exc, f"get_{entity_type}_details")

    def _add_present_values(self, condition: Any) -> None:
        """Beside each simple device or variable condition, what the state or
        the variable holds now (`value_now`). Whether the condition holds is
        Indigo's to say, so no verdict is given."""
        if not isinstance(condition, dict):
            return
        for nested in condition.get("conditions") or []:
            self._add_present_values(nested)
        try:
            if isinstance(condition.get("variable"), dict):
                for key, said in (("variable", "value_now"),
                                  ("compare_to_variable", "compare_to_value_now")):
                    if isinstance(condition.get(key), dict):
                        var = indigo.variables[condition[key]["id"]]
                        condition[said] = shown_variable_value(var.name, str(var.value))
            elif isinstance(condition.get("device"), dict) and condition.get("state"):
                state = condition["state"]
                condition["value_now"] = shown_state_value(
                    state, to_plain(indigo.devices[condition["device"]["id"]].states[state]))
        except Exception:                                      # noqa: BLE001
            condition["value_now_note"] = "what it holds now could not be read"

    # ── find_automation_references ───────────────────────────────────────────

    def find_automation_references(
        self,
        entity_type: str,
        entity_id: Union[int, str],
        include_server_check: bool = True,
        include_scripts: bool = True,
    ) -> Dict[str, Any]:
        """Role-tagged reverse lookup across all three places a reference hides:
        the .indiDb action steps and conditions, the server's own dependency
        graph, and the Python scripts on disk."""
        self.log_incoming_request("find_automation_references",
                                  {"entity_type": entity_type,
                                   "entity_id": entity_id})
        try:
            if entity_type not in REFERENCE_TYPES:
                return {"success": False,
                        "error": f"Invalid entity_type '{entity_type}' — "
                                 f"valid: {', '.join(REFERENCE_TYPES)}"}
            entity_id = names.whole_id(entity_id)
            if entity_id is None:
                return {"success": False,
                        "error": "entity_id must be numeric — use "
                                 "search_entities to find the ID first"}

            references = self.structure_store.find_references(entity_type, entity_id)
            control_map = self._control_map()
            if entity_type == "device":
                references += control_map.house_wide_references(entity_id)
            for ref in references:
                ref["name"] = self._display_name(ref["entity_type"], ref["id"])
                ref["source"] = "database_file"
                if "via_action_groups" in ref:
                    ref["via_action_groups"] = [
                        {"id": ag_id,
                         "name": self._display_name("action_group", ag_id)}
                        for ag_id in ref["via_action_groups"]
                    ]

            notes: List[str] = []
            exists = self._exists(entity_type, entity_id)
            noun = entity_type.replace("_", " ")
            if include_server_check:
                self._merge_server_dependencies(entity_type, entity_id,
                                                references, notes)

            target_name = self._display_name(entity_type, entity_id)

            # Scripts are covered by neither the structure store nor
            # getDependencies. Appended last because _merge_server_dependencies
            # keys every reference on (entity_type, id) and a script has no ID.
            self._append_variable_references(entity_type, entity_id, references, notes)

            if include_scripts:
                self._append_script_references(control_map, entity_id, target_name,
                                               references, notes)

            self._append_setting_references(control_map, entity_type, entity_id,
                                            references, notes)
            if entity_type in ("device", "variable") and control_map.page_reader is not None:
                quoted = control_map.pages_quoting(entity_type, entity_id,
                                                   control_map.read_pages(notes))
                references.extend(dict(ref, source="control_page_text") for ref in quoted)

            if exists is None:
                notes.insert(0, f"Whether this {noun} exists could not be checked.")
            elif not exists:
                notes.insert(0,
                    f"No {noun} with id {entity_id} exists in Indigo now. Check the id. "
                    + ("What is listed still refers to it." if references else
                       "Finding no references says nothing about the one you meant."))
            structure = self.structure_store.freshness()
            for said in (control_map.undecoded_note(), unread_warning(structure)):
                if said:
                    notes.insert(0, said)

            if any(ref.get("confidence") == "heuristic" for ref in references):
                notes.append(
                    "Some references were matched as TEXT inside an embedded "
                    "script, a plugin's config, a message or a value, not decoded "
                    "from structure — those carry confidence 'heuristic'. "
                    "Role 'text_reference' means the text quotes the entity "
                    "(such as %%d:ID:state%% or %%v:ID%%) and would break without "
                    "it; it does not act on it. An ID built by "
                    "concatenation or an f-string is missed, and an ID is "
                    "unique only within its class, so a cross-class collision "
                    "could attribute one to the wrong entity."
                )

            self.log_tool_outcome("find_automation_references", True,
                                  f"{entity_type} '{target_name}': "
                                  f"{len(references)} references")
            return {
                "success": True,
                "target": {"entity_type": entity_type, "id": entity_id,
                           "name": target_name, "exists": exists},
                "count": len(references),
                "references": references,
                "notes": notes,
                "structure_source": structure,
            }
        except Exception as exc:
            return self.handle_exception(exc, "find_automation_references")

    @staticmethod
    def _exists(kind: str, entity_id: int) -> Optional[bool]:
        """Does Indigo have the object now? None when it could not be asked."""
        collection = {"device": "devices", "variable": "variables"}.get(kind) \
            or _LIVE_COLLECTIONS.get(kind)
        try:
            return bool(entity_id in getattr(indigo, collection))
        except Exception:                                      # noqa: BLE001
            return None

    @staticmethod
    def _append_setting_references(
        control_map: Any, entity_type: str, entity_id: int,
        references: List[Dict[str, Any]], notes: List[str],
    ) -> None:
        """Other devices and plugins whose settings hold the id: a virtual
        device keeps what it switches there. The same search as who_controls."""
        listed = {(ref["entity_type"], ref.get("id")) for ref in references}
        for held in control_map._devices_holding_id(entity_id, notes, entity_type):
            if ("device", held["device_id"]) not in listed:
                references.append({
                    "entity_type": "device", "id": held["device_id"], "name": held["device"],
                    "role": "setting_reference", "confidence": "heuristic",
                    "detail": f"id found in its {held['plugin']} settings: "
                              f"{', '.join(held['settings'])}",
                    "source": "device_settings"})
        for held in control_map._prefs_holding_id(entity_id, notes):
            references.append({
                "entity_type": "plugin", "name": held["plugin"],
                "role": "setting_reference", "confidence": "heuristic",
                "detail": f"id found in the plugin's settings: {', '.join(held['settings'])}",
                "source": "plugin_settings"})

    def _append_variable_references(
        self, entity_type: str, entity_id: int,
        references: List[Dict[str, Any]], notes: List[str],
    ) -> None:
        """Variables whose value holds the id. One the server already listed
        is not listed twice."""
        try:
            held = variables_holding(live_variables(), entity_type, entity_id)
        except Exception as exc:
            notes.append(f"Variables' values could not be read: {exc}")
            return
        listed = {(ref["entity_type"], ref.get("id")) for ref in references}
        references.extend({**ref, "source": "variable_value"} for ref in held
                          if ("variable", ref["id"]) not in listed)

    def _append_script_references(
        self,
        control_map: Any,
        entity_id: int,
        target_name: str,
        references: List[Dict[str, Any]],
        notes: List[str],
    ) -> None:
        """Scan both Indigo script folders and append what mentions this entity.

        Matching is by numeric ID and by quoted name. No role is inferred: a
        script mentioning an ID may read it, write it or merely log it, and a
        guessed role here would be worse than none. The line numbers are given
        so the caller can go and look.
        """
        try:
            script_dirs = list(self.script_dirs_provider() or [])
        except Exception as exc:
            notes.append(f"Script folder scan unavailable: {exc}")
            return

        if not script_dirs:
            notes.append("No Indigo script folder found — scripts were not scanned.")
            return

        try:
            script_map = ScriptMap(self.structure_store, script_dirs)
            unreadable = script_map.unread
            hits = find_script_references(entity_id, target_name,
                                          files=script_map.files.items())
        except Exception as exc:
            notes.append(f"Script folder scan failed: {exc}")
            return

        if unreadable:
            notes.append(unread_note(unreadable))
        for hit in hits:
            lines = hit["lines"]
            shown = ", ".join(str(n) for n in lines[:5])
            if len(lines) > 5:
                shown += f", +{len(lines) - 5} more"
            plural = "line" if len(lines) == 1 else "lines"
            runners = control_map.script_runners(script_map, hit["script"])
            references.append({
                "entity_type": "script",
                "name":        hit["script"],
                "role":        "script_reference",
                "detail":      f"{plural} {shown} "
                               f"(matched by {' and '.join(hit['matched_by'])})",
                "lines":       lines,
                "matched_by":  hit["matched_by"],
                "run_by":      runners or NOT_RUN_BY,
                "source":      "script_folder",
            })

        notes.append(
            "Scanned %d script folder(s). A plugin that hard-codes this ID in "
            "its own source is still not covered by any of these sources — grep "
            "the plugin bundles before deleting." % len(script_dirs)
        )

    def _merge_server_dependencies(
        self,
        entity_type: str,
        entity_id: int,
        references: List[Dict[str, Any]],
        notes: List[str],
    ) -> None:
        """Cross-check against the server's own dependency graph; anything the
        file scan missed is appended as source='server'."""
        namespace_name = _DEPENDENCY_NAMESPACES.get(entity_type)
        if namespace_name is None:
            return
        try:
            deps = server_dependencies(namespace_name, entity_id)
        except Exception as exc:
            notes.append(f"Server dependency check unavailable: {exc}")
            return

        seen = {(ref["entity_type"], ref["id"]) for ref in references}
        kind_map = {
            "triggers":     "trigger",
            "schedules":    "schedule",
            "actionGroups": "action_group",
            "devices":      "device",
            "variables":    "variable",
            "controlPages": "control_page",
        }
        for deps_key, kind in kind_map.items():
            try:
                items = list(deps[deps_key] or [])
            except Exception:
                continue
            for item in items:
                try:
                    dep_id, dep_name = item["ID"], item["Name"]
                except Exception:
                    continue
                key = (kind, dep_id)
                if key in seen:
                    for ref in references:
                        if (ref["entity_type"], ref["id"]) == key:
                            ref["source"] = "database_file+server"
                    continue
                seen.add(key)
                references.append({
                    "entity_type": kind,
                    "id": dep_id,
                    "name": dep_name,
                    "role": "referenced",
                    "source": "server",
                })

    # ── One change in depth ──────────────────────────────────────────────────

    def explain_one_change(
        self,
        device_id: Optional[int] = None,
        search_text: Optional[str] = None,
        around_time: Optional[str] = None,
        occurrence: int = 1,
        between: Optional[str] = None,
        contains: Optional[str] = None,
        lookback_seconds: int = 60,
        lookahead_seconds: int = 5,
        search_days: float = 2,
    ) -> Dict[str, Any]:
        self.log_incoming_request("explain_device_changes",
                                  {"device_id": device_id,
                                   "search_text": search_text, "around_time": around_time,
                                   "between": between, "contains": contains})
        try:
            if self.log_query_handler is None:
                return {"success": False,
                        "error": "Event-log reader unavailable"}

            if device_id is not None:
                device_id = names.whole_id(device_id)
                if device_id is None:
                    return {"success": False, "error": "device_id must be numeric"}
                name = self._lookup_name("device", device_id)
                if name is None:
                    return {"success": False,
                            "error": no_such("device", device_id)}
            elif search_text:
                name = str(search_text)
            else:
                return {"success": False,
                        "error": "Provide device_id or search_text"}

            hours, problem = words.parse_between(between)
            if problem:
                return {"success": False, "error": problem}
            wanted = (contains or "").strip()
            search_days = window_length(search_days, SEARCH_MAX_DAYS)
            occurrence = max(1, int(occurrence))
            longest = SEARCH_MAX_DAYS * 86400
            lookback_seconds = min(max(1, int(lookback_seconds)), longest)
            lookahead_seconds = min(max(0, int(lookahead_seconds)), longest)

            now = datetime.datetime.now()
            around, start, end = None, now - datetime.timedelta(days=search_days), None
            time_note = None
            if around_time:
                from ..log_query.log_query_handler import (TIME_FORMS, _CLOCK_RE,
                                                           _parse_time_param)
                around = _parse_time_param(str(around_time), now.date())
                if around is None:
                    return {"success": False,
                            "error": f"Could not parse around_time "
                                     f"'{around_time}' — use {TIME_FORMS}"}
                # A time of day alone, still to come today, was yesterday's. A
                # minute's grace is for a time rounded up.
                if _CLOCK_RE.match(str(around_time).strip()) \
                        and around > now + datetime.timedelta(minutes=1):
                    around -= datetime.timedelta(days=1)
                    time_note = (f"{around_time} is still to come today, so yesterday was "
                                 f"looked at ({around:%Y-%m-%d %H:%M:%S}).")
                # Look where the caller points, however long ago that is.
                window = datetime.timedelta(hours=AROUND_WINDOW_HOURS)
                start, end = around - window, around + window

            inquiry = change_engine.DeviceInquiry(
                self._control_map(), device_id, name, start, end,
                lookback_seconds, lookahead_seconds, INVESTIGATE_MAX_ENTRIES,
                search_text=None if device_id is not None else name)
            hide = text_filter.hider() if wanted else None
            changes = (inquiry.find_changes(
                lambda ts, what: words.in_window(ts, hours)
                and words.matches_wanted(what, wanted, hide)) if device_id is not None
                else [c for c in inquiry.matching_lines() if words.in_window(c.ts, hours)
                      and words.matches_wanted(c.line, wanted, hide)])
            target, refusal = self._choose_change(changes, around, occurrence)
            if refusal:
                if inquiry.log_unread and not changes:
                    refusal = {"error": inquiry.log_unread}   # not "none found"
                refusal.update({
                    "success": False, "searched_for": name,
                    "searched_from": start.strftime("%Y-%m-%d %H:%M"),
                    "searched_to": (end or now).strftime("%Y-%m-%d %H:%M"),
                    "notes": [n for n in inquiry.closing_notes(0, 0)
                              if n != refusal["error"]],
                    "log_scan": self._scan_summary(inquiry.log_meta)})
                missing = around and change_engine.log_file_missing(around.date())
                if missing:
                    refusal["notes"].insert(0, missing)
                if time_note:
                    refusal["notes"].insert(0, time_note)
                self.log_tool_outcome("explain_device_changes", False, refusal["error"])
                return refusal

            # Oldest first, so that a log line which explains an earlier
            # change is not given as the cause of this one as well.
            for change in sorted(changes + inquiry.passed_over, key=lambda c: c.ts):
                if change is target:
                    break
                if (target.ts - change.ts).total_seconds() <= 2 * lookback_seconds:
                    inquiry.explain(change)
            found = inquiry.explain(target)
            notes = inquiry.closing_notes(int(found["likely_cause"] is None), 1)
            if found["likely_cause"] is None:
                notes.insert(0, self._nothing_found(found, device_id is not None,
                                                    bool(inquiry.log_unread)))
            if time_note:
                notes.append(time_note)
            result: Dict[str, Any] = {
                "success": True,
                "target_event": {"timestamp": target.stamp, "source": target.source,
                                 "line": target.line, "what": target.what},
                "window": {"lookback_seconds": lookback_seconds,
                           "lookahead_seconds": lookahead_seconds},
                **found,
                "match_count": len(changes),
                "notes": notes,
                "structure_source": inquiry.freshness,
            }
            if around is not None:
                result["target_event"]["seconds_from_around_time"] = round(
                    (target.ts - around).total_seconds(), 1)
            if device_id is not None:
                result["target_event"]["device"] = {"id": device_id, "name": name}
                result["change_source"] = inquiry.change_source
                result["hidden_from_event_log"] = inquiry.hidden
            result["log_scan"] = self._scan_summary(inquiry.log_meta)
            self.log_tool_outcome("explain_device_changes", True,
                                  f"{len(found['candidates'])} candidates for {name}")
            return result
        except Exception as exc:
            return self.handle_exception(exc, "explain_device_changes")

    def _control_map(self):
        if self.control_map is None:
            from .device_control_map import DeviceControlMap    # it imports this package
            DeviceControlMap(detail_handler=self, structure_store=self.structure_store,
                             script_dirs_provider=self.script_dirs_provider, logger=self.logger)
        return self.control_map

    @staticmethod
    def _choose_change(changes, around, occurrence):
        """(the change asked about, None), or (None, why it cannot be given)."""
        if not changes:
            return None, {"error": "No matching change was found in the event log or the stored "
                                   "history that could be read",
                          "hint": "The change may predate the searched window: give around_time "
                                  "a full date to look at any day. The device may also log "
                                  "under a different name: try search_text with a distinctive "
                                  "fragment."}
        if around is None:
            if occurrence > len(changes):
                return None, {"error": f"occurrence {occurrence} was asked for, but only "
                                       f"{len(changes)} matched in the time searched",
                              "match_count": len(changes)}
            return changes[-occurrence], None
        nearest = min(changes, key=lambda c: abs((c.ts - around).total_seconds()))
        away = abs((nearest.ts - around).total_seconds())
        if away > AROUND_NEAR_SECONDS:
            return None, {"error": f"Nothing matched within {AROUND_NEAR_SECONDS // 60} minutes "
                                   f"of {around:%Y-%m-%d %H:%M:%S}. The nearest is at "
                                   f"{nearest.stamp}, {round(away / 60)} minutes away.",
                          "nearest": {"timestamp": nearest.stamp, "what": nearest.what},
                          "match_count": len(changes)}
        return nearest, None

    @staticmethod
    def _nothing_found(found: Dict[str, Any], about_a_device: bool,
                       log_unread: bool = False) -> str:
        if not about_a_device:
            return ("No device was given, so what is linked to it was not looked for: give "
                    "the device for that. An automation set to stay out of the event log leaves "
                    "no line here.")
        possible = found.get("possible_causes") or []
        if possible:
            return (f"Nothing {'that was looked at' if log_unread else 'in the event log'} "
                    f"is linked to this change. It may have been "
                    f"{change_engine.may_have_been(possible)}, or something Indigo does not "
                    f"record.")
        return (f"Nothing that was looked at is linked to this change. It may have been "
                f"{change_engine.UNSEEN}.")

    @staticmethod
    def _scan_summary(meta: Dict[str, Any]) -> Dict[str, Any]:
        summary = {"scanned_from": meta.get("scanned_from"),
                   "scanned_to": meta.get("scanned_to"),
                   "relevant_lines": meta.get("matched_before_limit"),
                   "truncated": bool(meta.get("truncated")),
                   "oldest_entry": meta.get("oldest_entry")}
        # What could not be looked at, when there is any.
        for key in ("files_missing", "files_unreadable", "files_note",
                    "stopped_early", "read_back_to"):
            if meta.get(key):
                summary[key] = meta[key]
        return summary
