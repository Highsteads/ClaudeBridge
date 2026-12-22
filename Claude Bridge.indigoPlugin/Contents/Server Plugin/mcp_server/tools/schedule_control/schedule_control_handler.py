"""
Schedule and trigger control handler for ClaudeBridge MCP server.

Tools:
  - list_schedules     : list all Indigo schedules with enabled state
  - enable_schedule    : enable a schedule by ID or name (optional auto-revert)
  - disable_schedule   : disable a schedule by ID or name (optional auto-revert)
  - list_triggers      : list all Indigo triggers with enabled state and type
  - enable_trigger     : enable a trigger by ID or name (optional auto-revert)
  - disable_trigger    : disable a trigger by ID or name (optional auto-revert)
  - fire_trigger       : execute a trigger directly by ID or name (indigo.trigger.execute)
  - update_trigger     : edit a trigger's name/description/event settings
  - update_schedule    : rename a schedule / edit its description
  - update_action_group: rename an action group / edit its description

Schedule TIMING attributes (timeType, absoluteTime, sunDelta, randomizeBy,
autoDelete, dateType) are READ-ONLY on live IOM instances (verified on
2025.2 — setattr raises 'the attribute "X" is read-only on this instance'),
so update_schedule deliberately offers name/description only.
"""

import logging
import time
from typing import Any, Dict, List, Optional, Tuple, Union

try:
    import indigo
except ImportError:
    pass

from ..base_handler import BaseToolHandler
from ...common import names, text_filter, timed_commands
from ...common.arg_coercion import whole_seconds
from ...common.device_props import (MASK, is_token_count, shown_state_value,
                                    shown_variable_value)
from ...common.text_safety import short_label
from ...common.walk import note_unreadable, walk
from ...security.secret_redactor import is_credential_name
from typing import TYPE_CHECKING

if TYPE_CHECKING:   # type hint only — importing it here would be circular
    from ...adapters.indigo_data_provider import IndigoDataProvider


# How long to wait for a trigger or schedule to read as it was asked to, and
# how often to look. Indigo's web server waits with it, so no longer than for
# switching a device on or off.
_READBACK_WAIT = 0.5
_READBACK_STEP = 0.05

# The most state names a reply lists.
_STATES_SHOWN = 30


def _schedule_to_dict(s) -> Dict[str, Any]:
    """Convert an Indigo schedule object to a plain dict."""
    d: Dict[str, Any] = {
        "id":      s.id,
        "name":    s.name,
        "enabled": s.enabled,
    }
    # nextExecution may not exist on all schedule types
    try:
        nxt = s.nextExecution
        d["next_execution"] = str(nxt) if nxt else None
    except AttributeError:
        d["next_execution"] = None
    try:
        d["folder_id"] = s.folderId
    except AttributeError:
        pass
    return d


def _trigger_to_dict(t) -> Dict[str, Any]:
    """Convert an Indigo trigger object to a plain dict."""
    d: Dict[str, Any] = {
        "id":      t.id,
        "name":    t.name,
        "enabled": t.enabled,
    }
    try:
        d["plugin_id"]      = t.pluginId
        d["plugin_type_id"] = t.pluginTypeId
    except AttributeError:
        pass
    try:
        d["folder_id"] = t.folderId
    except AttributeError:
        pass
    return d


def _enabled_now(kind: str, oid: int, wanted: Optional[bool]) -> Optional[bool]:
    """Whether a trigger or schedule reads as enabled, waiting a moment for
    `wanted` when it is given. None when it cannot be read, or when the answer
    is not yes or no."""
    deadline = time.monotonic() + _READBACK_WAIT
    while True:
        try:
            now = (indigo.schedules if kind == "schedule" else indigo.triggers)[oid].enabled
        except Exception:                                      # noqa: BLE001
            now = None
        if not isinstance(now, bool):
            now = None
        if wanted is None or now is wanted or time.monotonic() >= deadline:
            return now
        time.sleep(_READBACK_STEP)


def _indigos_own_states() -> Any:
    """The enumeration the documents call kStateSelector: Indigo's own names,
    such as OnOffState, for the states every device of a class has. None on a
    server without it, as Indigo 2026.1 is (measured)."""
    return getattr(indigo, "kStateSelector", None)


# Fields whose value the server turns into the type it wants.
_VALUE_FIELDS = ("state_value", "variable_value", "state_selector_index")


def _same(field: str, asked: Any, stored: str) -> bool:
    """Is `stored`, read back as text, the value that was asked for? Spaces at
    the ends, and in a value 80.0 for "80" or True for "true", are the server's
    own way of writing it."""
    text, stored = str(asked).strip(), stored.strip()
    if field == "state_selector" and _indigos_own_states() is not None:
        # Such a server may answer OnOffState for onOffState. Any other keeps
        # the text it was given, so another spelling is one it did not take.
        return text.casefold() == stored.casefold()
    if text == stored or field not in _VALUE_FIELDS:
        return text == stored
    try:
        return float(text) == float(stored)
    except ValueError:
        return text.lower() == stored.lower() and text.lower() in ("true", "false")


class ScheduleControlHandler(BaseToolHandler):
    """Handler for Indigo schedule and trigger management."""

    def __init__(
        self,
        data_provider: "IndigoDataProvider",
        logger: Optional[logging.Logger] = None,
        structure_store=None,
    ):
        super().__init__(tool_name="schedule_control", logger=logger)
        self.data_provider = data_provider
        # Reads the timing from the database file; None when nothing gave one.
        self.structure_store = structure_store

    def _set_enabled(self, kind: str, id_or_name: Union[int, str], enable: bool,
                     delay_seconds: Any, duration_seconds: Any) -> Dict[str, Any]:
        """Enable or disable a trigger or schedule, now or after delay_seconds,
        and with duration_seconds put it back to the opposite at the end. Both
        are Indigo's own parameters."""
        tool = f"{'enable' if enable else 'disable'}_{kind}"
        self.log_incoming_request(tool, {f"{kind}_id": id_or_name})
        try:
            delay    = whole_seconds(delay_seconds, "delay_seconds")
            duration = whole_seconds(duration_seconds, "duration_seconds")
            collection = indigo.schedules if kind == "schedule" else indigo.triggers
            elem, why = names.resolve(collection, id_or_name, kind)
            if elem is None:
                return {"success": False, "error": why}
            try:
                was = elem.enabled
            except Exception:                                  # noqa: BLE001
                was = None                                     # could not tell
            if duration and was is enable:
                return {"success": False, "previous_enabled": was,
                        "error": self._already_so(kind, elem, enable, delay, duration)}

            kwargs: Dict[str, Any] = {"value": enable}
            if delay:
                kwargs["delay"] = delay
            if duration:
                kwargs["duration"] = duration
            (indigo.schedule if kind == "schedule" else indigo.trigger).enable(elem, **kwargs)

            steps = timed_commands.RECORD.add(
                kind, elem.id, "enable it" if enable else "disable it",
                "disable it" if enable else "enable it", delay, duration)
            now = _enabled_now(kind, elem.id, None if delay else enable)
            result = self._enable_reply(kind, elem, enable, delay, duration, steps, now)
            result["previous_enabled"] = was
            self.log_tool_outcome(tool, result["success"],
                                  result.get("message") or result["error"])
            return result
        except ValueError as bad:
            return {"success": False, "error": str(bad)}
        except Exception as exc:
            return self.handle_exception(exc, tool)

    @staticmethod
    def _enable_reply(kind: str, elem: Any, enable: bool, delay: int, duration: int,
                      steps: List[Tuple[float, str]], now: Optional[bool]) -> Dict[str, Any]:
        """What to say once Indigo has been asked. `now` is the enabled flag
        read back, and only that says it was done."""
        verb = "enable" if enable else "disable"
        done, undone = ("enabled", "disabled") if enable else ("disabled", "enabled")
        this = f"{kind} '{elem.name}' (ID {elem.id})"
        result: Dict[str, Any] = {"success": True, "enabled": now,
                                  "confirmed": not delay and now is enable}
        if not delay and now is (not enable):
            result.update(success=False, error=(
                f"Indigo was asked, but still reports the {this} as {undone}. Why it is still "
                f"{undone} may be in the event log (query_event_log)."))
            if steps:
                timed_commands.add_note(result, (
                    f"The timer that went with it may still run: Indigo may "
                    f"{timed_commands.steps_text(steps)}. To cancel it use "
                    f"{timed_commands.how_to_cancel(kind, elem.id)}."))
            return timed_commands.add_note(
                result, timed_commands.pending_note(kind, elem.id, besides=steps))

        parts = []
        if delay:
            parts.append(f"in {delay}s")
        if duration:
            parts.append(f"auto-reverts to {undone} after {duration}s")
        when = (f" ({', '.join(parts)}): Indigo will {timed_commands.steps_text(steps)}"
                if parts else "")
        if delay:
            result["message"] = f"Asked for: {this} {done}{when}"
        elif result["confirmed"]:
            result["message"] = f"{this[:1].upper()}{this[1:]} {done}{when}"
        else:
            result["message"] = f"Asked Indigo to {verb} the {this}{when}"
            result["note"] = (f"Claude Bridge could not read it back, so it cannot say whether "
                              f"it is {done}.")
        if duration:
            result["changes_back_at"] = timed_commands.clock_text(steps[-1][0])
        return timed_commands.add_note(
            result, timed_commands.pending_note(kind, elem.id, besides=steps))

    @staticmethod
    def _already_so(kind: str, elem: Any, enable: bool, delay: int, duration: int) -> str:
        """Why "off for a while" is refused for something already off. At the
        end of the time Indigo switches it to the opposite of what was asked,
        not back to how it was, so an automation someone had retired would
        come to life."""
        now, opposite = ("enabled", "OFF") if enable else ("disabled", "ON")
        ends = timed_commands.RECORD.at(delay + duration)
        text = (f"The {kind} '{elem.name}' (ID {elem.id}) is already {now}, so nothing was "
                f"changed. With a duration, Indigo would switch it {opposite} at {ends}. ")
        change = (f"set_enabled with enabled {'false' if enable else 'true'} and delay_seconds "
                  f"set to the wait")
        steps = timed_commands.RECORD.pending(kind, elem.id)
        if steps:
            return (text + f"A timer Claude Bridge set earlier is still running: Indigo will "
                    f"{timed_commands.steps_text(steps)}. To change when that happens, call "
                    f"{timed_commands.how_to_cancel(kind, elem.id)}, then {change}.")
        return (text + f"To leave it {now}, leave the duration out. If you do want it switched "
                f"{opposite} later, call {change}.")

    # ────────────────────────────────────────────────────────────────────────
    # Schedules
    # ────────────────────────────────────────────────────────────────────────

    def _add_timing(self, schedules: List[Dict[str, Any]]) -> Optional[str]:
        """Put `when` in each row: its timing in words, as get_automation says
        it. Returns what has to be said about the database file, or None."""
        from ...adapters.indidb.store import unread_warning
        from ..automation_detail.detail_renderer import schedule_timing, schedule_when
        try:
            state = self.structure_store.freshness()
            records = self.structure_store.get_all_structures("schedule") or {}
        except Exception:                                      # noqa: BLE001
            state, records = {}, {}
        if not state.get("available"):
            return ("Indigo's database file could not be read, so when each schedule runs is "
                    "not given beyond its next run.")
        for row in schedules:
            record = records.get(row["id"])
            row["when"] = ("not in the database file yet" if record is None
                           else schedule_when(schedule_timing(record)))
        return unread_warning(state)

    def list_schedules(self) -> Dict[str, Any]:
        """Return all Indigo schedules."""
        self.log_incoming_request("list_schedules", {})
        try:
            schedules = walk(indigo.schedules, _schedule_to_dict, "schedule", self.logger)
            schedules.sort(key=lambda x: x["name"].lower())
            note = self._add_timing(schedules)
            result = {
                "success": True,
                "count":   len(schedules),
                "schedules": schedules,
            }
            note_unreadable(result, schedules.unreadable, "schedule")
            if note:
                result["note"] = " ".join(n for n in (result.get("note"), note) if n)
            self.log_tool_outcome("list_schedules", True,
                                  f"{len(schedules)} schedules")
            return result
        except Exception as exc:
            return self.handle_exception(exc, "list_schedules")

    def enable_schedule(self, schedule_id: Union[int, str],
                        delay_seconds: Optional[int] = None,
                        duration_seconds: Optional[int] = None) -> Dict[str, Any]:
        """Enable a schedule by ID or name, with optional delay/auto-revert."""
        return self._set_enabled("schedule", schedule_id, True, delay_seconds, duration_seconds)

    def disable_schedule(self, schedule_id: Union[int, str],
                         delay_seconds: Optional[int] = None,
                         duration_seconds: Optional[int] = None) -> Dict[str, Any]:
        """Disable a schedule by ID or name, with optional delay/auto-revert."""
        return self._set_enabled("schedule", schedule_id, False, delay_seconds, duration_seconds)

    # ────────────────────────────────────────────────────────────────────────
    # Triggers
    # ────────────────────────────────────────────────────────────────────────

    def list_triggers(self) -> Dict[str, Any]:
        """Return all Indigo triggers."""
        self.log_incoming_request("list_triggers", {})
        try:
            triggers = walk(indigo.triggers, _trigger_to_dict, "trigger", self.logger)
            triggers.sort(key=lambda x: x["name"].lower())
            result = {
                "success":  True,
                "count":    len(triggers),
                "triggers": triggers,
            }
            note_unreadable(result, triggers.unreadable, "trigger")
            self.log_tool_outcome("list_triggers", True,
                                  f"{len(triggers)} triggers")
            return result
        except Exception as exc:
            return self.handle_exception(exc, "list_triggers")

    def enable_trigger(self, trigger_id: Union[int, str],
                       delay_seconds: Optional[int] = None,
                       duration_seconds: Optional[int] = None) -> Dict[str, Any]:
        """Enable a trigger by ID or name, with optional delay/auto-revert."""
        return self._set_enabled("trigger", trigger_id, True, delay_seconds, duration_seconds)

    def disable_trigger(self, trigger_id: Union[int, str],
                        delay_seconds: Optional[int] = None,
                        duration_seconds: Optional[int] = None) -> Dict[str, Any]:
        """Disable a trigger by ID or name, with optional delay/auto-revert."""
        return self._set_enabled("trigger", trigger_id, False, delay_seconds, duration_seconds)

    def fire_trigger(self, trigger_id: Union[int, str]) -> Dict[str, Any]:
        """Fire a trigger by ID or name via indigo.trigger.execute()."""
        self.log_incoming_request("fire_trigger", {"trigger_id": trigger_id})
        try:
            t, why = names.resolve(indigo.triggers, trigger_id, "trigger")
            if t is None:
                return {"success": False, "error": why}
            if not t.enabled:
                return {"success": False,
                        "error": f"Trigger '{t.name}' (ID {t.id}) is disabled"}
            indigo.trigger.execute(t)
            result = {"success": True,
                      "message": f"Trigger '{t.name}' (ID {t.id}) fired",
                      "trigger_id":   t.id,
                      "trigger_name": t.name}
            self.log_tool_outcome("fire_trigger", True, result["message"])
            return result
        except Exception as exc:
            return self.handle_exception(exc, "fire_trigger")

    # ────────────────────────────────────────────────────────────────────────
    # Field editing (update_trigger / update_schedule / update_action_group)
    # ────────────────────────────────────────────────────────────────────────

    # Editable trigger fields: snake_case tool field -> (IOM attribute,
    # enum class name or None). The device_* fields exist only on
    # device-state-change triggers, the variable_* fields only on
    # variable-change triggers — setattr on the wrong subclass fails and is
    # surfaced as an error. enabled/folderId are deliberately absent (the
    # enable/move tools own those).
    _TRIGGER_EDIT_FIELDS = {
        "name":                 ("name", None),
        "description":          ("description", None),
        "device_id":            ("deviceId", None),
        "state_selector":       ("stateSelector", None),
        "state_selector_index": ("stateSelectorIndex", None),
        "state_change_type":    ("stateChangeType", "kStateChange"),
        "state_value":          ("stateValue", None),
        "variable_id":          ("variableId", None),
        "variable_change_type": ("variableChangeType", "kVarChange"),
        "variable_value":       ("variableValue", None),
    }
    # Schedule timing is read-only on live instances (see module docstring).
    _SCHEDULE_EDIT_FIELDS = {
        "name":        ("name", None),
        "description": ("description", None),
    }
    _ACTION_GROUP_EDIT_FIELDS = {
        "name":        ("name", None),
        "description": ("description", None),
    }

    @staticmethod
    def _to_indigo_enum(enum_name: str, value: Any):
        """'becomes_true' or 'BecomesTrue' -> indigo.kStateChange.BecomesTrue."""
        enum_cls = getattr(indigo, enum_name)
        text = str(value)
        camel = ("".join(part.capitalize() for part in text.split("_"))
                 if "_" in text or text.islower() else text)
        if not hasattr(enum_cls, camel):
            valid = sorted(n for n in dir(enum_cls) if n[:1].isupper())
            raise ValueError(
                f"Invalid {enum_name} value {value!r} — valid: {', '.join(valid)}")
        return getattr(enum_cls, camel)

    @staticmethod
    def _snapshot(elem, field_map, field_names) -> Dict[str, Any]:
        snap: Dict[str, Any] = {}
        for field in field_names:
            attr, _enum = field_map[field]
            try:
                snap[field] = str(getattr(elem, attr))
            except Exception:                                  # noqa: BLE001
                snap[field] = None                             # could not tell
        return snap

    def _update_fields(self, entity_label: str, elem, collection,
                       field_map: Dict[str, Any],
                       fields: Dict[str, Any]) -> Dict[str, Any]:
        """Shared edit path: validate, snapshot, setattr, replaceOnServer,
        re-fetch, report before/after plus anything the server ignored."""
        unknown = sorted(f for f in fields if f not in field_map)
        if unknown:
            return {"success": False,
                    "error": (f"Field(s) not editable for a {entity_label}: "
                              f"{', '.join(unknown)}. Editable: "
                              f"{', '.join(sorted(field_map))}")}
        if not fields:
            return {"success": False,
                    "error": "No fields provided — pass e.g. "
                             "{\"name\": \"New name\"}"}

        # A blank name is one nobody can call the thing by, and null is not text.
        if "name" in fields and not (isinstance(fields["name"], str) and fields["name"].strip()):
            return {"success": False,
                    "error": f"name must be text and not blank, got "
                             f"{short_label(repr(fields['name']))}. Nothing was changed."}

        # Referenced entities must exist — a typo'd id would silently
        # re-point the trigger at nothing.
        for field, where, noun in (("device_id", "devices", "device"),
                                   ("variable_id", "variables", "variable")):
            if field in fields:
                found, why = names.resolve(getattr(indigo, where), fields[field], noun)
                if found is None:
                    return {"success": False, "error": f"{field}: {why}"}
                fields = dict(fields, **{field: found.id})
        refusal, caution, selector = self._watched_state(elem, fields)
        if refusal:
            return {"success": False, "error": refusal}
        if "state_selector" in fields:
            fields = dict(fields, state_selector=selector)

        # A trigger on another device is only right if the rest of its event
        # fits that device, so the event is shown with it.
        shown = list(fields)
        if "device_id" in fields:
            shown += [f for f in self._EVENT_FIELDS if f not in fields]
        before = self._snapshot(elem, field_map, shown)
        seen = {"before": self._as_seen(before, elem)}
        # What each field was actually set to. For an enum that is the Indigo
        # value, not the caller's spelling: "becomes_true" is BecomesTrue, so
        # comparing the caller's text with the snapshot reported a field the
        # server had accepted as "kept the old value".
        sent: Dict[str, Any] = {}
        for field, value in fields.items():
            attr, enum_name = field_map[field]
            if enum_name is not None:
                value = self._to_indigo_enum(enum_name, value)
            sent[field] = value
            try:
                setattr(elem, attr, value)
            except (AttributeError, TypeError) as exc:
                return {"success": False,
                        "error": (f"Cannot set '{field}' on this {entity_label} "
                                  f"({exc}) — device_* fields only apply to "
                                  f"device-state-change triggers, variable_* "
                                  f"fields to variable-change triggers")}
        elem.replaceOnServer()

        try:
            now = collection[elem.id]
            after = self._snapshot(now, field_map, shown)
            seen["after"] = self._as_seen(after, now)
        except Exception:                                      # noqa: BLE001
            after = seen["after"] = dict.fromkeys(shown)
        return {**self._edit_reply(elem.id, sent, before, after, caution), **seen}

    @staticmethod
    def _as_seen(snap: Dict[str, Any], elem: Any) -> Dict[str, Any]:
        """The fields as the key that is calling may see them. What a trigger
        compares a state or a variable with is a credential itself when that
        state or variable holds one, so without admin it is hidden, by the
        rules the change log and the variables' own replies use."""
        if text_filter.sees_all():
            return snap

        def of_state(value: Any) -> Any:
            name = elem.stateSelector
            if is_credential_name(name) and not is_token_count(name, value):
                return MASK
            return shown_state_value(name, value)

        rules = {"state_value":    of_state,
                 "variable_value": lambda value: shown_variable_value(
                     indigo.variables[elem.variableId].name, value)}
        seen = dict(snap)
        for field, shown in rules.items():
            if seen.get(field):
                try:
                    seen[field] = shown(seen[field])
                except Exception:       # noqa: BLE001 - its name is not known, so it may be one
                    seen[field] = MASK
        return seen

    @staticmethod
    def _edit_reply(oid: int, sent: Dict[str, Any], before: Dict[str, Any],
                    after: Dict[str, Any], caution: str) -> Dict[str, Any]:
        """What an edit did, going by the values read back."""
        unread = sorted(f for f in sent if after[f] is None)
        read = [f for f in sorted(sent) if f not in unread]
        wrong = [f for f in read if not _same(f, sent[f], after[f])]
        kept = [f for f in wrong if after[f] == before[f]]
        other = [f for f in wrong if f not in kept]
        changed = any(after[f] != before[f] for f in read)

        result: Dict[str, Any] = {"success": True, "id": oid, "before": before, "after": after}
        if kept and not changed and not unread:
            result.update(success=False, error=(
                f"The server kept the old value for: {', '.join(kept)}. Nothing was changed."))
            return result
        result["note"] = ("Field editing uses replaceOnServer(), which never touches action "
                          "steps or conditions — verify with get_automation if in doubt.")
        warnings = [caution] if caution else []
        if kept:
            warnings.append(f"The server kept the old value for: {', '.join(kept)}.")
        if other:
            warnings.append(f"The server stored a value of its own for: {', '.join(other)} "
                            f"(see after).")
        if unread:
            warnings.append(f"Claude Bridge could not read back: {', '.join(unread)}, so it "
                            f"cannot say whether that changed.")
        if warnings:
            result["warning"] = " ".join(warnings)
        return result

    # What a device trigger waits for, beside the device itself.
    _EVENT_FIELDS = ("state_selector", "state_change_type", "state_value")

    @staticmethod
    def _watched_state(elem: Any, fields: Dict[str, Any]) -> Tuple[str, str, Any]:
        """(why the edit is refused, what to warn of, the state to write) when a
        trigger is given another device or state. Indigo keeps any text it is
        given, and only the device's own state id, spelled as the device
        spells it, ever fires. So a state the caller named must be one the
        device has, capitals aside, and is written the device's way. A device
        on its own is let through with a warning, since the state may follow
        in a second call."""
        given = "state_selector" in fields
        if "device_id" not in fields and not given:
            return "", "", None
        try:
            device_id = fields.get("device_id", getattr(elem, "deviceId"))
            state = fields.get("state_selector", getattr(elem, "stateSelector"))
        except AttributeError:
            # not a device trigger: setting the field says so
            return "", "", fields.get("state_selector")
        name, states = f"device {device_id}", None
        try:
            device = indigo.devices[device_id]
            name = f"'{device.name}'"
            states = sorted(str(s) for s in device.states.keys() if not str(s).endswith(".ui"))
        except Exception:                                      # noqa: BLE001
            pass                                               # could not tell
        listed = ", ".join((states or [])[:_STATES_SHOWN]) or "none"
        if states and len(states) > _STATES_SHOWN:
            listed += f" and {len(states) - _STATES_SHOWN} more"
        text = str(state).strip()
        shown = short_label(text)
        if given and not (isinstance(state, str) and text):
            return (f"state_selector must be the name of a state, got {short_label(repr(state))}. "
                    f"Nothing was changed."
                    + ("" if states is None else f" The states of {name}: {listed}.")), "", state
        if states is None:
            return "", (f"Claude Bridge could not read the states of {name}, so it could not "
                        f"check that it has '{shown}'."), text
        meant = names.called(states, text, key=str)
        if given and len(meant) == 1:
            return "", "", meant[0]
        if given and meant:
            return (f"{name} has {len(meant)} states that differ from '{shown}' only in their "
                    f"capitals: {', '.join(meant)}. Nothing was changed. Give the one you mean "
                    f"exactly as written here."), "", text
        if str(state) in states:
            return "", "", text
        # A name of Indigo's own is a member of an enumeration, used only where
        # the server has one and the device has no state of that name. One read
        # from the trigger may be a member already.
        own = getattr(_indigos_own_states(), text, None) if text[:1].isupper() else None
        if own is not None or not isinstance(state, str):
            return "", "" if meant else (
                f"'{shown}' is one of Indigo's own names for a state, so Claude Bridge could "
                f"not check that {name} has it."), state if own is None else own
        if given:
            return (f"{name} has no state called '{shown}', so the trigger would have nothing to "
                    f"watch. Nothing was changed. Its states: {listed}."), "", text
        return "", (f"The trigger still watches the state '{shown}', which {name} does not have. "
                    f"Set state_selector to one of its states: {', '.join(meant) or listed}."), text

    def update_trigger(self, trigger_id: Union[int, str],
                       fields: Dict[str, Any]) -> Dict[str, Any]:
        """Edit a trigger's name, description, or event settings."""
        self.log_incoming_request("update_trigger",
                                  {"trigger_id": trigger_id, "fields": fields})
        try:
            t, why = names.resolve(indigo.triggers, trigger_id, "trigger")
            if t is None:
                return {"success": False, "error": why}
            result = self._update_fields("trigger", t, indigo.triggers,
                                         self._TRIGGER_EDIT_FIELDS,
                                         dict(fields or {}))
            self.log_tool_outcome("update_trigger", result.get("success", False),
                                  f"'{t.name}' ({t.id})")
            return result
        except Exception as exc:
            return self.handle_exception(exc, "update_trigger")

    def update_schedule(self, schedule_id: Union[int, str],
                        fields: Dict[str, Any]) -> Dict[str, Any]:
        """Rename a schedule or edit its description (timing is read-only)."""
        self.log_incoming_request("update_schedule",
                                  {"schedule_id": schedule_id, "fields": fields})
        try:
            s, why = names.resolve(indigo.schedules, schedule_id, "schedule")
            if s is None:
                return {"success": False, "error": why}
            result = self._update_fields("schedule", s, indigo.schedules,
                                         self._SCHEDULE_EDIT_FIELDS,
                                         dict(fields or {}))
            self.log_tool_outcome("update_schedule", result.get("success", False),
                                  f"'{s.name}' ({s.id})")
            return result
        except Exception as exc:
            return self.handle_exception(exc, "update_schedule")

    def update_action_group(self, action_group_id: Union[int, str],
                            fields: Dict[str, Any]) -> Dict[str, Any]:
        """Rename an action group or edit its description."""
        self.log_incoming_request("update_action_group",
                                  {"action_group_id": action_group_id,
                                   "fields": fields})
        try:
            ag, why = names.resolve(indigo.actionGroups, action_group_id, "action group")
            if ag is None:
                return {"success": False, "error": why}
            result = self._update_fields("action group", ag, indigo.actionGroups,
                                         self._ACTION_GROUP_EDIT_FIELDS,
                                         dict(fields or {}))
            self.log_tool_outcome("update_action_group",
                                  result.get("success", False),
                                  f"'{ag.name}' ({ag.id})")
            return result
        except Exception as exc:
            return self.handle_exception(exc, "update_action_group")
