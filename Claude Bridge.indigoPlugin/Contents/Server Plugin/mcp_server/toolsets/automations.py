#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    automations.py
# Description: Trigger, schedule and action-group tools — listing, reading the
#              full definition, firing, enabling, editing and deleting.
# Author:      CliveS & Claude Opus 5.5
# Date:        21-11-2026
# Version:     1.2 (3.10.0: who_controls and explain_device_changes)

from typing import Any

from ..common.names import as_id
from ..common.paging import paged_reply, paging_args
from ..registry import tool
from ._schema import (AUTOMATION_ID, AUTOMATION_KIND, AUTOMATION_KINDS, DEVICE, bad_choice, boolean,
                      coerce_bool, enum, id_or_name, integer, number, refuse, string)
from ..common.arg_coercion import SECONDS_RULE, whole_seconds
from ..tools.base_handler import CallerError
from ..tools.schedule_control.schedule_control_handler import (_resolve_action_group,
                                                                _resolve_schedule,
                                                                _resolve_trigger)
from .devices import resolve_device


def _check_kind(kind, allowed=AUTOMATION_KINDS):
    return None if kind in allowed else bad_choice("kind", kind, allowed)


# ── Listing ──────────────────────────────────────────────────────────────────

@tool("list_action_groups", scope="read", cacheable=True, reads={"action_group"},
      description=("List action groups. Sorted by name, a page at a time: the reply says total, offset, count and next_offset, and offset=next_offset gets the next page until it is null."),
      properties={
          "limit": integer("Page size (default 200, most 1000)"),
          "offset": integer("Where the page starts: 0 for the first, then the next_offset "
                            "the previous page gave (default 0)"),
      })
def list_action_groups(ctx, limit=None, offset=None):
    off, lim, problem = paging_args(offset, limit, 200)
    if problem:
        return refuse(problem)
    return paged_reply(ctx.list_handlers.list_all_action_groups(), "action_groups", off, lim)


def _page_listing(result, key, offset, limit):
    """Page a handler's {"success", "count", key: [...]} reply; pass a
    failure through untouched."""
    if not isinstance(result, dict) or not isinstance(result.get(key), list) \
            or result.get("success") is False:
        return result
    return paged_reply(result[key], key, offset, limit, base=result)


# Neither list is cached. A trigger or schedule enabled, renamed or deleted in
# the Indigo client, by another plugin or by an action group never reaches
# the cache: the plugin subscribes to device, variable and action-group
# changes only, and the trigger and schedule change callbacks are not ones
# this codebase can confirm Indigo offers. A cached list served that for the
# whole TTL; both lists are cheap to build.
@tool("list_schedules", scope="read",
      description=("List Indigo schedules with their ID, name, enabled state, and next "
                   "scheduled execution time. Sorted by name, a page at a time: the reply says total, offset, count and next_offset, and offset=next_offset gets the next page until it is null."),
      properties={
          "limit": integer("Page size (default 200, most 1000)"),
          "offset": integer("Where the page starts: 0 for the first, then the next_offset "
                            "the previous page gave (default 0)"),
      })
def list_schedules(ctx, limit=None, offset=None):
    off, lim, problem = paging_args(offset, limit, 200)
    if problem:
        return refuse(problem)
    return _page_listing(ctx.schedule_control_handler.list_schedules(), "schedules", off, lim)


@tool("list_triggers", scope="read",
      description=("List Indigo triggers with their ID, name, enabled state, and plugin "
                   "type information. Sorted by name, a page at a time: the reply says total, offset, count and next_offset, and offset=next_offset gets the next page until it is null."),
      properties={
          "limit": integer("Page size (default 200, most 1000)"),
          "offset": integer("Where the page starts: 0 for the first, then the next_offset "
                            "the previous page gave (default 0)"),
      })
def list_triggers(ctx, limit=None, offset=None):
    off, lim, problem = paging_args(offset, limit, 200)
    if problem:
        return refuse(problem)
    return _page_listing(ctx.schedule_control_handler.list_triggers(), "triggers", off, lim)


# ── Reading one automation ───────────────────────────────────────────────────

@tool("get_automation", scope="read", redact_output=True,
      description=("Full definition of one trigger, schedule or action group: event settings "
                   "(triggers), decoded timing (schedules: time/date type, sun offsets, repeat "
                   "interval), conditions, and the ACTION STEPS — device commands, variable "
                   "sets, embedded and linked scripts, plugin actions — that the IOM does not "
                   "expose. Read from Indigo's database file, so very recent edits may lag by "
                   "a few minutes."),
      properties={
          "kind": AUTOMATION_KIND,
          "id": AUTOMATION_ID,
          "include_scripts": boolean("Include embedded script source (default true; false "
                                     "returns line counts only)"),
      },
      required=["kind", "id"])
def get_automation(ctx, kind, id, include_scripts=True):
    refusal = _check_kind(kind)
    if refusal:
        return refusal
    return ctx.automation_detail_handler.get_details(
        kind, id, include_scripts=coerce_bool(include_scripts, default=True))


_DEPENDENCY_KINDS = ("device", "variable") + AUTOMATION_KINDS


@tool("get_dependencies", scope="read",
      description=("Indigo's own getDependencies() for one object: which devices, variables, "
                   "triggers, schedules, action groups and control pages the server records as "
                   "depending on it. Useful before deleting. For a device or variable, "
                   "find_automation_references is richer: it tags each reference with its role, "
                   "follows action-group chains and scans scripts, none of which the server's "
                   "own graph covers."),
      properties={
          "kind": enum(_DEPENDENCY_KINDS, "Which kind of object"),
          "id": id_or_name("Numeric id (preferred) or exact name"),
      },
      required=["kind", "id"])
def get_dependencies(ctx, kind, id):
    refusal = _check_kind(kind, _DEPENDENCY_KINDS)
    if refusal:
        return refusal
    result = ctx.extended_tools_handler.get_dependencies(kind, id)
    if kind in ("device", "variable") and isinstance(result, dict) and result.get("success"):
        result["see_also"] = ("find_automation_references gives role-tagged references, "
                              "action-group chains and script mentions for this "
                              f"{kind}; the server's graph above has none of those")
    return result


@tool("find_automation_references", scope="read",
      description=("Reverse lookup: which triggers/schedules/action groups reference a device, "
                   "variable, or action group — role-tagged (watches / condition_reads / "
                   "acts_on / sets / executes) and following action-group execution chains "
                   "transitively. Cross-checked against the server's own dependency graph, AND "
                   "against both Python script folders on disk (entity_type 'script', role "
                   "'script_reference', with line numbers) which getDependencies does not "
                   "cover. Also text-scans EMBEDDED scripts — scripted conditions, "
                   "trigger/schedule action scripts and action-group scripts — by numeric ID and "
                   "by quoted name, and finds IDs quoted in messages, values and variables "
                   "(%%d:ID:state%%, %%v:ID%%; role 'text_reference'); those hits carry "
                   "confidence 'heuristic'. Other devices' settings, and plugins that "
                   "hard-code an ID in their own source, remain uncovered. Richer than "
                   "get_dependencies for automation debugging and safe-delete checks."),
      properties={
          "entity_type": enum(["device", "variable", "action_group"],
                              "Kind of entity to find references to"),
          "entity_id": number("Numeric entity ID"),
          "include_server_check": boolean("Also merge indigo getDependencies results "
                                          "(default true)"),
          "include_scripts": boolean("Also scan the Scripts and Python Scripts folders for the "
                                     "ID and the quoted name (default true)"),
      },
      required=["entity_type", "entity_id"])
def find_automation_references(ctx, entity_type, entity_id, include_server_check=True,
                               include_scripts=True):
    return ctx.automation_detail_handler.find_automation_references(
        entity_type, entity_id,
        include_server_check=coerce_bool(include_server_check, default=True),
        include_scripts=coerce_bool(include_scripts, default=True))


@tool("investigate_event", scope="read", redact_output=True,
      description=("Answer 'what caused this device change?' for one change, in depth: its "
                   "likely cause with the evidence, everything that ran near it and why each "
                   "was ruled in or out, and what is hidden from the event log. Found in the "
                   "event log, or in stored history when the log has no line for it. A "
                   "likelihood, never a certainty; no cause is named when none can be shown. "
                   "explain_device_changes covers every change over days."),
      properties={
          "device_id": number("Device whose change to investigate (or use search_text)"),
          "search_text": string("Log-line fragment to locate the target event instead of "
                                "device_id; links to a device are then not checked"),
          "around_time": string("Investigate the change nearest this time, within 5 minutes "
                                "(HH:MM[:SS], the last time it was that, or full "
                                "YYYY-MM-DD HH:MM:SS for any day)"),
          "occurrence": number("1 = most recent change, 2 = one before, ... (default 1)"),
          "lookback_seconds": number("Candidate window before the event (default 60)"),
          "lookahead_seconds": number("Candidate window after the event (default 5)"),
          "search_days": number("How many days to search when around_time is not given "
                                "(default 2, max 14)"),
      })
def investigate_event(ctx, device_id=None, search_text=None, around_time=None, occurrence=None,
                      lookback_seconds=None, lookahead_seconds=None, search_days=None):
    # A null means "not given" and takes the documented default. Some clients
    # send every property, and int(None) used to fail the whole call.
    occurrence = 1 if occurrence is None else occurrence
    lookback_seconds = 60 if lookback_seconds is None else lookback_seconds
    lookahead_seconds = 5 if lookahead_seconds is None else lookahead_seconds
    search_days = 2 if search_days is None else search_days
    return ctx.automation_detail_handler.investigate_event(
        device_id=device_id, search_text=search_text, around_time=around_time,
        occurrence=occurrence, lookback_seconds=lookback_seconds,
        lookahead_seconds=lookahead_seconds, search_days=search_days)


@tool("who_controls", scope="read", redact_output=True,
      description=("Everything that can change one device, in one reply: each schedule, "
                   "trigger and action group that acts on it (directly, through action-group "
                   "chains, or from an embedded or linked script), with WHEN it fires (a "
                   "schedule's time and next run, a trigger's event), its conditions, whether "
                   "it is enabled and what it does to the device (turn on, set brightness "
                   "to 60% after 120 seconds...). Also control page buttons that act on it, "
                   "script files that mention it and which automations run them, other "
                   "devices and plugin settings files that hold its id, and what merely "
                   "watches, checks or quotes it. Text matches are marked heuristic. Use it to answer "
                   "'what turns this on?' or 'what could switch this at 8pm?'; use "
                   "explain_device_changes for what actually did."),
      properties={
          "device": DEVICE,
          "include_scripts": boolean("Search the script folders and follow linked scripts "
                                     "(default true)"),
          "include_plugins": boolean("Search other devices' settings and plugin settings "
                                     "files for the id (default true)"),
          "include_control_pages": boolean("Search control page buttons (default true)"),
      },
      required=["device"])
def who_controls(ctx, device, include_scripts=True, include_plugins=True,
                 include_control_pages=True):
    device_id, match, refusal = resolve_device(ctx, device)
    if refusal:
        return refusal
    result = ctx.device_control_map.who_controls(
        device_id,
        include_scripts=coerce_bool(include_scripts, default=True),
        include_plugins=coerce_bool(include_plugins, default=True),
        include_control_pages=coerce_bool(include_control_pages, default=True))
    if isinstance(result, dict) and match:
        result.update(match)
    return result


@tool("explain_device_changes", scope="read", redact_output=True,
      description=("What changed one device, every time, over the last days: each change "
                   "with its day, what happened and the most likely cause (a trigger, schedule "
                   "or action group that ran just before and does that to it, or Claude Bridge "
                   "itself), plus a summary by cause with the times it happened. Where no "
                   "cause can be shown it says so, and names automations hidden from the event "
                   "log as possible. Narrow it "
                   "with between ('19:30-20:30', may cross midnight) and contains ('on', "
                   "'off', 'brightness'). Use it for 'what turned this on at 8pm last week?' "
                   "or 'why does this keep coming on?'; investigate_event looks at one change "
                   "in more depth."),
      properties={
          "device": DEVICE,
          "days": number("How many days back to look (default 7, most 14)"),
          "between": string("Only changes in this time of day, e.g. '19:30-20:30'"),
          "contains": string("Only changes whose text has this word, e.g. 'on'"),
          "limit": number("Most changes to list, newest first (default 50, most 200)"),
          "lookback_seconds": number("How long before a change to look for its cause "
                                     "(default 60, most 3600); raise it for long delays"),
      },
      required=["device"])
def explain_device_changes(ctx, device, days=None, between=None, contains=None, limit=None,
                           lookback_seconds=None):
    device_id, match, refusal = resolve_device(ctx, device)
    if refusal:
        return refusal
    for name, value in (("days", days), ("limit", limit),
                        ("lookback_seconds", lookback_seconds)):
        if value is not None and (isinstance(value, bool) or not _is_number(value)):
            return refuse(f"explain_device_changes: {name} must be a number, got {value!r}")
    result = ctx.device_control_map.explain_device_changes(
        device_id,
        days=7 if days is None else days,
        between=between, contains=contains,
        limit=50 if limit is None else limit,
        lookback_seconds=60 if lookback_seconds is None else lookback_seconds)
    if isinstance(result, dict) and match:
        result.update(match)
    return result


def _is_number(value):
    try:
        float(value)
        return True
    except (TypeError, ValueError):
        return False


# ── Running ──────────────────────────────────────────────────────────────────

@tool("action_execute_group", scope="write", actuates="automation",
      invalidates={"action_group", "device", "variable"},
      description="Execute an action group, by ID or exact name",
      properties={"action_group_id": id_or_name("The action group's ID, or its exact name "
                                                "(case-insensitive)"),
                  "delay": integer("Leave out: Indigo cannot delay an action group, so any "
                                   "wait is refused and nothing runs")},
      required=["action_group_id"])
def action_execute_group(ctx, action_group_id, delay=None):
    # The handler takes an integer id only, so a name used to come back as
    # "action_group_id must be an integer". Resolve it here, by exact name.
    if isinstance(action_group_id, str) and as_id(action_group_id, signed=True) is None:
        try:
            group = _resolve_action_group(action_group_id)
        except CallerError as exc:
            return refuse(str(exc))
        if group is None:
            return refuse(f"No action group is called '{action_group_id}'. Give its ID "
                          f"(list_action_groups) or its exact name.")
        action_group_id = group.id
    return ctx.action_control_handler.execute(action_group_id, delay)


@tool("execute_schedule_now", scope="write", invalidates={"schedule", "device", "variable"},
      actuates="automation",
      description=("Execute a schedule immediately. ignore_conditions=True bypasses the "
                   "schedule's own conditions."),
      properties={"schedule_id": id_or_name("Schedule ID"),
                  "ignore_conditions": boolean("Bypass the schedule's conditions (default "
                                               "false)")},
      required=["schedule_id"])
def execute_schedule_now(ctx, schedule_id, ignore_conditions=None):
    # The handler takes a numeric id only, so a name (which the schema and the
    # confirm step both accept) failed after the token was spent (finding 126).
    if isinstance(schedule_id, str) and as_id(schedule_id, signed=True) is None:
        try:
            sched = _resolve_schedule(schedule_id)
        except CallerError as exc:
            return refuse(str(exc))
        if sched is None:
            return refuse(f"No schedule is called '{schedule_id}'. Give its ID "
                          f"(list_schedules) or its exact name.")
        schedule_id = sched.id
    ignore = coerce_bool(ignore_conditions, default=False)
    result = ctx.extended_tools_handler.execute_schedule_now(schedule_id,
                                                             ignore_conditions=ignore)
    if not ignore:
        _note_conditions(ctx, result, "schedule", "schedule_id")
    return result


@tool("fire_trigger", scope="write", invalidates={"device", "variable"}, actuates="automation",
      description=("Execute a single Indigo trigger directly by ID or name "
                   "(indigo.trigger.execute). Use this when you want to invoke a specific "
                   "trigger's actions without going through the event system used by "
                   "fire_indigo_event."),
      properties={"trigger_id": id_or_name("Trigger ID (number) or trigger name (string)")},
      required=["trigger_id"])
def fire_trigger(ctx, trigger_id):
    result = ctx.schedule_control_handler.fire_trigger(trigger_id)
    _note_conditions(ctx, result, "trigger", "trigger_id")
    return result


def _note_conditions(ctx, result: Any, kind: str, id_key: str) -> None:
    """Say when a fired trigger or a run schedule has conditions: Indigo runs
    its actions only if they pass, and this reply cannot tell whether they
    did (finding 119). Read from the structure database; when that cannot be
    read, say so rather than imply the actions ran."""
    if not isinstance(result, dict) or result.get("success") is not True:
        return
    from ..adapters.indidb.schema import CONDITION_TYPES
    record = None
    try:
        store = getattr(ctx, "indidb_store", None)
        if store is not None:
            record = store.get_structure(kind, int(result.get(id_key)))
    except Exception:
        record = None
    if not isinstance(record, dict):
        result["conditions"] = "unknown"
        result["note"] = (f"Claude Bridge could not read this {kind}'s conditions. If it has "
                          f"any, its actions ran only if they passed.")
        return
    condition = record.get("Condition")
    if not isinstance(condition, dict) and isinstance(record.get("ActionGroup"), dict):
        condition = record["ActionGroup"].get("Condition")
    code = condition.get("Type") if isinstance(condition, dict) else 0
    if code in (0, None):
        result["conditions"] = "always"
        return
    label = CONDITION_TYPES.get(code, f"type {code}")
    result["conditions"] = label
    result["note"] = (f"This {kind} has a condition ({label}). Indigo runs its actions only "
                      f"if the condition passes, and this reply cannot tell whether it did.")


@tool("fire_indigo_event", scope="write", invalidates={"device", "variable"},
      actuates="automation",
      description=("Fire all Indigo Triggers of type 'Claude Bridge → Claude Event' with a "
                   "structured payload. Use this to drive Indigo automations from a Claude tool "
                   "call. Inside the user's Trigger actions, the payload is available via "
                   "Indigo's event-data substitution %%e:\"name\"%%, %%e:\"data\"%%, "
                   "%%e:\"source\"%%. Users filter on event name with a Script Condition testing "
                   "event_data.get('name')."),
      properties={
          "name": string("Short event name (e.g. 'sunset_routine', 'leak_detected'). Triggers "
                         "can filter on this via a Script Condition on event_data."),
          "data": {"type": "object",
                   "description": ("Optional structured payload. Serialised to JSON and "
                                   "exposed as %%e:\"data\"%%.")},
          "source": string("Origin label, default 'claude'. Useful when multiple agents or "
                           "scripts share the event channel."),
      },
      required=["name"])
def fire_indigo_event(ctx, name, data=None, source="claude"):
    if not ctx.plugin or not hasattr(ctx.plugin, "fire_claude_event"):
        return {"error": "Plugin reference unavailable — cannot fire events"}
    return ctx.plugin.fire_claude_event(name, data, source)


# ── Changing ─────────────────────────────────────────────────────────────────

@tool("set_enabled", scope="write", invalidates={"trigger", "schedule"},
      description=("Enable or disable a trigger or schedule, by id or name. Optionally delay "
                   "the change (delay_seconds) and/or switch it back after duration_seconds — "
                   "e.g. silence a motion trigger for 30 minutes. A duration on something "
                   "already in the state asked for is refused: Indigo would switch it to the "
                   "opposite at the end."),
      properties={
          "kind": enum(["trigger", "schedule"], "trigger or schedule"),
          "id": AUTOMATION_ID,
          "enabled": boolean("true to enable, false to disable"),
          "delay_seconds": integer(f"Seconds to wait before changing (optional). "
                                   f"{SECONDS_RULE}"),
          "duration_seconds": integer(f"Switch it back after this many seconds (optional). "
                                      f"{SECONDS_RULE}"),
      },
      required=["kind", "id", "enabled"])
def set_enabled(ctx, kind, id, enabled, delay_seconds=None, duration_seconds=None):
    refusal = _check_kind(kind, ("trigger", "schedule"))
    if refusal:
        return refusal
    # enabled is required, and a null is not "false": coerce_bool(None) read
    # as False, so a client sending every property disabled the automation.
    if enabled is None:
        return refuse("set_enabled: enabled is required — true to enable, false to disable")
    try:
        delay_seconds = whole_seconds(delay_seconds, "delay_seconds")
        duration_seconds = whole_seconds(duration_seconds, "duration_seconds")
    except ValueError as bad:
        return refuse(f"set_enabled: {bad}")
    sc = ctx.schedule_control_handler
    verb = "enable" if coerce_bool(enabled) else "disable"
    return getattr(sc, f"{verb}_{kind}")(id, delay_seconds=delay_seconds,
                                         duration_seconds=duration_seconds)


@tool("update_automation", scope="write", invalidates={"trigger", "schedule", "action_group"},
      description=("Edit an automation's basic fields and return before/after. Every kind: name "
                   "and description. A trigger watching a device state or a variable can also "
                   "have its event re-pointed: device_id, state_selector, state_change_type, "
                   "state_value, variable_id, variable_change_type, variable_value (change types "
                   "accept e.g. 'becomes_true', 'becomes_false', 'changes'). Schedule timing, "
                   "action steps and conditions cannot be edited through the API (Indigo UI "
                   "only)."),
      properties={
          "kind": AUTOMATION_KIND,
          "id": AUTOMATION_ID,
          "fields": {"type": "object",
                     "description": "Fields to change, e.g. {\"name\": \"New name\"}"},
      },
      required=["kind", "id", "fields"])
def update_automation(ctx, kind, id, fields):
    refusal = _check_kind(kind)
    if refusal:
        return refusal
    return getattr(ctx.schedule_control_handler, f"update_{kind}")(id, fields)


@tool("delete_automation", scope="admin", destructive=True, refresh_search=True,
      invalidates={"trigger", "schedule", "action_group"},
      description=("Permanently delete a trigger, schedule or action group. Automations that "
                   "use it (a trigger that runs a deleted action group) go too, or lose a "
                   "step: the refusal that asks for confirm=true names them, and the reply "
                   "lists in also_deleted what went."),
      properties={"kind": AUTOMATION_KIND, "id": id_or_name("Numeric id")},
      required=["kind", "id"])
def delete_automation(ctx, kind, id):
    refusal = _check_kind(kind)
    if refusal:
        return refusal
    return getattr(ctx.extended_tools_handler, f"delete_{kind}")(id)


@tool("remove_delayed_actions", scope="admin", invalidates={"device", "schedule"},
      description=("Cancel pending delayed actions. kind='device' cancels them for ONE device "
                   "(e.g. a queued auto-off from device_control duration), leaving others alone. "
                   "kind='schedule' does the same for one schedule, and kind='trigger' for one trigger. "
                   "kind='all' removes every pending delayed action on the server — confirm "
                   "with the user first."),
      properties={
          "kind": enum(["device", "schedule", "trigger", "all"], "What to clear"),
          "id": id_or_name("Device, schedule or trigger ID, or its name (not used for 'all')"),
      },
      required=["kind"])
def remove_delayed_actions(ctx, kind, id=None):
    refusal = _check_kind(kind, ("device", "schedule", "trigger", "all"))
    if refusal:
        return refusal
    ext = ctx.extended_tools_handler
    if kind == "all":
        if id is not None:
            return refuse("remove_delayed_actions: id does not apply to kind 'all'")
        return ext.remove_all_delayed_actions()
    if id is None:
        return refuse(f"remove_delayed_actions: kind '{kind}' needs id")
    if kind == "device":
        device_id, match, refusal = resolve_device(ctx, id)
        if refusal:
            return refusal
        result = ext.device_remove_delayed_actions(device_id)
        if isinstance(result, dict):
            result.update(match)
        return result
    resolver = _resolve_schedule if kind == "schedule" else _resolve_trigger
    try:
        elem = resolver(id)
    except CallerError as exc:
        return refuse(str(exc))
    if elem is None:
        return refuse(f"No {kind} matches '{id}' — give its ID or its exact name")
    if kind == "schedule":
        return ext.schedule_remove_delayed_actions(elem.id)
    return ext.trigger_remove_delayed_actions(elem.id)
