#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    devices.py
# Description: Device tools — finding, reading and controlling devices.
# Author:      CliveS & Claude Opus 5.5
# Date:        25-09-2026
# Version:     1.1 (3.5.0: list_devices pages, with offset and next_offset)

import time
from typing import Any, Dict, List, Optional, Tuple

from ..common import device_capabilities, device_fields, names
from ..common.outcome import succeeded
from ..common.paging import paged_reply, paging_args
from ..common.device_roles import lock_state
from ..common.refusals import no_such
from ..common.state_filter import REGEX_MAX_PATTERN, filter_problem
from ..common.walk import ReadFailed
from ..common.indigo_device_types import DeviceTypeResolver, IndigoDeviceType, IndigoEntityType
from ..common.arg_coercion import whole_number, whole_seconds
from ..common.text_safety import short_label
from ..registry import tool
from ..tools.device_control.color_names import parse_color
from ._schema import (DELAY, DEVICE, DURATION, bad_choice, boolean, coerce_bool, enum,
                      id_or_name, integer, number, numbers, numeric_id, refuse, string, unused_args)

_DEVICE_TYPES_HELP = ("Valid types: dimmer, relay, sensor, multiio, speedcontrol, sprinkler, "
                      "thermostat, device. Aliases: light→dimmer (dimmers only; a light on a "
                      "relay or plug is under relay), switch→relay, motion→sensor, "
                      "fan→speedcontrol, etc.")
# The words an asker uses for a lamp, all of which mean dimmer here.
LIGHT_WORDS = frozenset(alias for alias, kind in DeviceTypeResolver.DEVICE_TYPE_ALIASES.items()
                        if kind == IndigoDeviceType.DIMMER)
_LIGHT_NOTE = ("'{asked}' lists dimmers only. A light on a relay or a plug is a relay: ask for "
               "device_type relay as well before saying which lights there are or are on.")


def _light_note(reply: Any, asked: Any) -> Any:
    """Say in a reply that "light" left out the lights that are relays."""
    if isinstance(reply, dict) and reply.get("success") is not False and "error" not in reply \
            and str(asked).strip().lower() in LIGHT_WORDS:
        reply["type_note"] = _LIGHT_NOTE.format(asked=str(asked).strip())
    return reply


# ── Shared helpers ───────────────────────────────────────────────────────────

def enrich_device_capabilities(device):
    """Attach a capabilities block to a serialised device dict, in place, read
    live off the device (``supports*`` flags). Advisory metadata — absent when
    the device cannot be resolved or exposes no flags."""
    if not isinstance(device, dict):
        return device
    try:
        import indigo
        dev = indigo.devices[device["id"]]
    except Exception:
        return device
    caps = device_capabilities.live_capabilities(dev)
    if caps:
        device["capabilities"] = caps
    return device


def device_group(device_id) -> Optional[List[Dict[str, Any]]]:
    """Every device in this one's Indigo group, itself included (a
    multi-endpoint Z-Wave node, a camera's detection sensors), oldest — the
    group's root — first. Empty when the device stands alone, None when the
    group cannot be read."""
    try:
        import indigo
        ids = list(indigo.device.getGroupList(int(device_id)))
    except Exception:
        return None
    if len(ids) < 2:
        return []
    members = []
    for member in ids:
        try:
            name = indigo.devices[member].name
        except Exception:
            name = None
        members.append({"id": member, "name": name})
    return members


def compact_device(device: Any) -> Any:
    """One device without the repeats, in place.

    dict(dev) carries the owning plugin's props three times over (pluginProps,
    ownerProps and that plugin's entry in globalProps), the supports* flags
    both at the top level and in `capabilities`, and a dozen properties that
    are simply null on most devices. What goes:
      - ownerProps, when it matches pluginProps (kept when it differs — it can
        be stale, and the difference is then worth seeing);
      - globalProps; other plugins' props, if any, stay as otherPluginProps;
      - empty sharedProps, and top-level flags repeated in capabilities;
      - properties whose value is null.
    detail="full" on the tools returns the device untouched.
    """
    if not isinstance(device, dict):
        return device
    owner = device.get("pluginId") or ""
    props = device.get("pluginProps")
    if device.get("ownerProps") == props:
        device.pop("ownerProps", None)
    global_props = device.pop("globalProps", None)
    if isinstance(global_props, dict):
        others = {pid: scoped for pid, scoped in global_props.items()
                  if pid != owner and scoped}
        if others:
            device["otherPluginProps"] = others
    if not device.get("sharedProps"):
        device.pop("sharedProps", None)
    for flag, value in (device.get("capabilities") or {}).items():
        if device.get(flag) == value:
            device.pop(flag, None)
    for key in [k for k, v in device.items() if v is None]:
        device.pop(key)
    return device


def present_device(device: Any, detail: Optional[str]) -> Any:
    """What get_device_by_id / get_device_by_name return for one device."""
    device = enrich_device_capabilities(device)
    if isinstance(device, dict) and "id" in device:
        group = device_group(device["id"])
        if group:
            device["group"] = group
        elif group is None:
            device["group_note"] = "Claude Bridge could not read this device's group."
    return device if detail == "full" else compact_device(device)


# The lowest score that means every word of the name is a whole word of the
# device's name, with each number after the same word (common/words.py): 1.0 for
# the whole phrase, 0.95 for all the words in any order. Anything lower is a
# plural, part-word, look-alike or synonym guess, and a guess never switches a
# device — asking for a "Landing Two" that does not exist must not switch
# "Landing One" because the two names look alike.
_CONTROL_MIN_SCORE = 0.95


def resolve_device_for_control(name: str, devices: List[Dict[str, Any]],
                               candidates: Optional[List[Dict[str, Any]]] = None):
    """Pick the ONE device a spoken name means, or refuse.

    Acts on a single exact-name match, or else on a single candidate scoring
    0.5 or more — and then only when that candidate contains every word of the
    name (score 0.95 or more). `candidates` are the devices of the kind the
    tool drives, when it drives only one; a device called exactly the name is
    looked for among them all, so another kind's is never passed over in
    silence. A lone looser match is refused with the
    candidate named, never acted on. Until 2.27.3 it took the top hit whenever
    that scored 0.5, and any name merely containing the words scores 1.0 — so
    with two "Hall Lamp..." devices it could switch whichever the search listed
    first. Returns (device, None) or (None, refusal).
    """
    def _cands(items):
        return [{"id": d.get("id"), "name": d.get("name"),
                 "score": d.get("relevance_score")} for d in items[:5]]

    def _named(items):
        more = f" and {len(items) - 3} more" if len(items) > 3 else ""
        return ", ".join(f"'{d.get('name')}' (ID {d.get('id')})" for d in items[:3]) + more

    exact = names.called(devices, name or "")
    if len(exact) == 1:
        return exact[0], None
    if not exact:
        # The same name written another way: case, a straight or curly
        # apostrophe left out or put in, extra spaces ("Janes Lamp" for
        # "Jane's Lamp"). Only a single such device counts (audit D6).
        folded = [d for d in devices if _fold_name(d.get("name")) == _fold_name(name)]
        if len(folded) == 1:
            return folded[0], None
        exact = folded
    if len(exact) > 1:
        return None, {"success": False,
                      "error": f"{names.shared_name(exact, name, 'device')}. Nothing was "
                               f"switched; use the device id instead.",
                      "candidates": _cands(exact)}
    devices = candidates or devices
    confident = [d for d in devices if (d.get("relevance_score") or 0) >= 0.5]
    if len(confident) == 1:
        only = confident[0]
        score = only.get("relevance_score") or 0
        # A name that only looks like the one asked for ('Bedroom 3 Lamp' for
        # 'Bedroom 2 Lamp') comes back marked partial_match whatever its score.
        if score >= _CONTROL_MIN_SCORE and not only.get("partial_match"):
            return only, None
        return None, {"success": False,
                      "error": f"No device is called '{name}'. The nearest is "
                               f"'{only.get('name')}' (ID {only.get('id')}, score "
                               f"{score:.2f}), which is only a "
                               f"loose match, so nothing was switched. Use its exact name "
                               f"or its device id if that is the one you mean.",
                      "candidates": _cands(confident)}
    if not confident:
        top = devices[0]
        return None, {"success": False,
                      "error": f"No confident match for '{name}' (best: "
                               f"'{top.get('name')}' score="
                               f"{(top.get('relevance_score') or 0):.2f}). Nothing was "
                               f"switched. The nearest: {_named(devices)}.",
                      "suggestions": [d.get("name") for d in devices[:3]],
                      "candidates": _cands(devices)}
    # Only a device with every word in its name fits. The rest are here for
    # being alike, and counting them said a house had twelve hall lamps.
    full = [d for d in confident if (d.get("relevance_score") or 0) >= _CONTROL_MIN_SCORE
            and not d.get("partial_match")]
    then = "Use the full name or the device id."
    if len(full) == 1:
        others = [d for d in confident if d is not full[0]]
        why = (f"No device is called '{name}'. {_named(full)} has every word of it, but "
               f"{_named(others)} {'is' if len(others) == 1 else 'are'} close")
        then = "If the first is the one you mean, repeat with its id."
    elif full:
        why = f"'{name}' fits {len(full)} devices: {_named(full)}"
    else:
        why = f"No device is called '{name}'. The nearest are {_named(confident)}"
    return None, {"success": False, "error": f"{why}. Nothing was switched. {then}",
                  "candidates": _cands(confident)}


def _fold_name(value: Any) -> str:
    """A device name with case, apostrophes (straight or curly) and runs of
    spaces folded away, for telling one name written two ways."""
    text = str(value or "").casefold()
    for mark in ("'", "\u2018", "\u2019", "\u02bc", "`"):
        text = text.replace(mark, "")
    return " ".join(text.split())


_RESOLVE_TOP_K = 50


_FILTER_HELP = ("Operators: eq, ne, gt, gte, lt, lte, contains, regex. gt to lte also take "
                "times: an ISO date-time, or -10m, -1h, -2d for a while ago, as in "
                "{\"lastChanged\": {\"gt\": \"-1h\"}}. A regex is at most "
                f"{REGEX_MAX_PATTERN} characters, and one that could run long is refused with "
                "the reason.")


def _state_filter_refusal(state_filter) -> Optional[Dict[str, Any]]:
    """A refusal when a state_filter cannot be judged (see state_filter.py)."""
    problem = filter_problem(state_filter) if state_filter is not None else None
    return refuse(problem) if problem else None


# The class of device each of these tools drives. lock_control's is judged by
# device_roles, a lock being a relay with a lock's settings.
_DRIVES = {"thermostat_control": "ThermostatDevice", "speed_control": "SpeedControlDevice",
           "sprinkler_control": "SprinklerDevice", "lock_control": "RelayDevice"}
_DEVICE_CLASSES = frozenset(("DimmerDevice", "RelayDevice", "SensorDevice", "ThermostatDevice",
                             "SpeedControlDevice", "SprinklerDevice", "MultiIODevice"))


def _may_drive(tool_name: Optional[str], device_id: Any) -> bool:
    """False only for a device this tool plainly cannot drive. One that cannot
    be read, or of a class not known here, stays a rival for the name."""
    wanted = _DRIVES.get(tool_name or "")
    if wanted is None:
        return True
    try:
        import indigo
        dev = indigo.devices[device_id]
    except Exception:                                              # noqa: BLE001
        return True
    kind = type(dev).__name__
    if kind in _DEVICE_CLASSES and kind != wanted:
        return False
    return tool_name != "lock_control" or lock_state(dev) is not False


def _numbered(device_id: int, text: str) -> Tuple[Optional[int], Dict[str, Any],
                                                   Optional[Dict[str, Any]]]:
    """A whole number: the id of a device, or else the exact name of one. A
    number that is neither goes on as the id it looks like, for the tool to
    say there is no such device."""
    try:
        import indigo
        if device_id in indigo.devices:
            return device_id, {}, None
    except Exception:                                              # noqa: BLE001
        return device_id, {}, None              # the tool reads it again, and says why
    try:
        hits = names.called(names.objects_of(indigo.devices), text)
    except Exception as exc:                                       # noqa: BLE001
        return None, {}, refuse(f"No device has id {device_id}, and Indigo's devices could not "
                                f"be read to see whether one is called that "
                                f"({type(exc).__name__}). Nothing was done.")
    if len(hits) == 1:
        return hits[0].id, {"matched_device": hits[0].name, "match_score": 1.0}, None
    if hits:
        return None, {}, refuse(f"No device has id {device_id}, and "
                                f"{names.shared_name(hits, text, 'device')}. Nothing was done.")
    return device_id, {}, None


def resolve_device(ctx, device, tool_name=None) -> Tuple[Optional[int], Dict[str, Any], Optional[Dict[str, Any]]]:
    """Turn a `device` argument (id or name) into a device id. `tool_name` is
    the control tool asking, which may drive only one kind of device; the
    confirm step passes the same one, so both find the same device.

    Returns (device_id, match_info, refusal). match_info is non-empty only when
    a name was resolved, and names what was matched so the reply can say so.
    """
    if device is None or isinstance(device, bool) or (isinstance(device, str) and not device.strip()):
        return None, {}, refuse("device is required: a device id or its name")
    if isinstance(device, (int, float)):
        if float(device).is_integer():
            return _numbered(int(device), str(int(device)))
        return None, {}, refuse(f"device id must be a whole number, got {device!r}")
    text = str(device).strip()
    device_id = names.whole_id(text, signed=True)
    if device_id is not None:
        return _numbered(device_id, text)
    # A fixed top_k: without it, words in the NAME ("one", "all", "list"...)
    # set the result count, and "Landing One" came back as one hit that could
    # be "Landing One Nightlight" instead of the device called exactly that.
    found = ctx.search_handler.search(query=text, entity_types=["devices"], detail="slim",
                                      top_k=_RESOLVE_TOP_K)
    if not succeeded(found):
        return None, {}, refuse(str(found.get("error") or "Device search failed"))
    devices = (found.get("results") or {}).get("devices") or []
    if not devices:
        return None, {}, refuse(f"No device found matching '{text}'")
    top, refusal = resolve_device_for_control(
        text, devices, [d for d in devices if _may_drive(tool_name, d.get("id"))])
    if refusal:
        return None, {}, refusal
    return top["id"], {"matched_device": top.get("name"),
                       "match_score": top.get("relevance_score")}, None


def _error_text(result: Any) -> str:
    return str(result.get("error")) if isinstance(result, dict) else str(result)


def _with_match(result: Any, match: Dict[str, Any]) -> Any:
    if isinstance(result, dict) and match:
        result.update(match)
    return result


def _resolve_types(device_types) -> Tuple[Optional[List[str]], Optional[Dict[str, Any]]]:
    """Resolve device-type aliases, or return a refusal with suggestions."""
    resolved, invalid = DeviceTypeResolver.resolve_device_types(device_types)
    if not invalid:
        return resolved, None
    parts = [f"Invalid device types: {invalid}",
             f"Valid types: {IndigoDeviceType.get_all_types()}"]
    for bad in invalid:
        suggestions = DeviceTypeResolver.get_suggestions_for_invalid_type(bad)
        if suggestions:
            parts.append(f"Did you mean: {', '.join(suggestions)}")
    return None, refuse(" | ".join(parts))


# ── Reading ──────────────────────────────────────────────────────────────────

@tool("search_entities", scope="read", cacheable=True,
      reads={"device", "variable", "action_group", "trigger", "schedule"},
      description=("Search for Indigo entities using natural language. Results are slim by "
                   "default (id, name, state, lastChanged). Use detail='full' only when you "
                   "need complete device properties such as Z-Wave config or plugin props. "
                   "Triggers, schedules and control pages are searched by name and "
                   "description when entity_types names them; they are read from Indigo for "
                   "each search and that reply is never cached. "
                   "A hit that shares only some of the query's words is marked "
                   "partial_match; when every hit is partial, or none came back, the reply "
                   "carries no_match: true, so treat those as near misses, not answers."),
      properties={
          "query": string("Natural language search query"),
          "device_types": {"type": "array", "items": {"type": "string"},
                           "description": "Optional device types to filter. " + _DEVICE_TYPES_HELP},
          "entity_types": {"type": "array",
                           "items": {"type": "string",
                                     "enum": ["device", "variable", "action", "trigger",
                                              "schedule", "control_page"]},
                           "description": ("Optional entity types to search: device, variable, "
                                           "action ('action' means action groups), trigger, "
                                           "schedule, control_page. Omit to search devices, "
                                           "variables and action groups.")},
          "state_filter": {"type": "object",
                           "description": "Optional state conditions to filter results. " +
                                          _FILTER_HELP},
          "detail": enum(["slim", "full"],
                         "Result detail level. 'slim' (default) returns id/name/state/lastChanged "
                         "only — fast. 'full' returns complete device objects including all "
                         "plugin and Z-Wave properties."),
      },
      required=["query"])
def search_entities(ctx, query, device_types=None, entity_types=None,
                    state_filter=None, detail="slim"):
    # A bare string ("light") iterated letter by letter into "l", "i", "g"...
    if isinstance(device_types, str):
        device_types = [device_types]
    asked_light = next((t for t in device_types or ()
                        if str(t).strip().lower() in LIGHT_WORDS), None)
    if device_types:
        device_types, refusal = _resolve_types(device_types)
        if refusal:
            refusal["query"] = query
            return refusal
    bad_filter = _state_filter_refusal(state_filter)
    if bad_filter:
        bad_filter["query"] = query
        return bad_filter
    if entity_types:
        if isinstance(entity_types, str):
            entity_types = [entity_types]
        entity_types = [IndigoEntityType.normalise(et) for et in entity_types]
        invalid = [et for et in entity_types if not IndigoEntityType.is_valid_type(et)]
        if invalid:
            return refuse(f"Invalid entity types: {invalid} | "
                          f"Valid types: {IndigoEntityType.get_all_types()}", query=query)
    # What the caller sent, on one line and cut short.
    ctx.logger.info(f"[search_entities]: query: '{short_label(query)}', "
                    f"device_types: {short_label(device_types)}, "
                    f"entity_types: {short_label(entity_types)}, "
                    f"state_filter: {short_label(state_filter)}")
    found = ctx.search_handler.search(query, device_types, entity_types, state_filter,
                                      detail=detail)
    return _light_note(found, asked_light) if asked_light else found


@tool("list_devices", scope="read", cacheable=True, reads={"device"},
      description=("List devices, a page at a time, sorted by name. With no filter the "
                   "page is 50 full device rows - prefer a filter or `fields`. Filters "
                   "combine: ids, name_contains, device_type, plugin_id, folder, and "
                   "state_filter for devices whose states match, e.g. {\"onState\": true} or "
                   "{\"hvacHeaterIsOn\": true}. fields returns just id, name and what it "
                   "names. Every reply says total, offset, count and next_offset: call again "
                   "with offset=next_offset until it is null."),
      properties={
          "ids": {"type": "array", "items": {"type": "integer"},
                  "description": ("Only these device ids; any that do not exist come back in "
                                  "not_found")},
          "name_contains": string("Only names containing this plain text, case ignored"),
          "device_type": string("One type. " + _DEVICE_TYPES_HELP),
          "plugin_id": string("Only this plugin's devices (bundle id or name)"),
          "folder": id_or_name("Only this device folder (id or name; 0 is the top level)"),
          "fields": {"type": "array", "items": {"type": "string"},
                     "description": f"Each is {device_fields.FIELDS_HELP}. Case-sensitive"},
          "state_filter": {"type": "object",
                           "description": ("Conditions on device properties or states, e.g. "
                                           "{\"temperature\": {\"gt\": 21}}. " + _FILTER_HELP)},
          "limit": integer("Page size (default 50 with no filter, 200 with one; most 1000)"),
          "offset": integer("Where the page starts: the next_offset of the page before "
                            "(default 0)"),
          "detail": enum(["slim", "full"],
                         "device_type alone: 'slim' (default) short rows, 'full' every "
                         "property"),
      })
def list_devices(ctx, device_type=None, state_filter=None, limit=None, detail=None,
                 plugin_id=None, folder=None, fields=None, offset=None, ids=None,
                 name_contains=None):
    bad_filter = _state_filter_refusal(state_filter)
    if bad_filter:
        return bad_filter
    picked = any(arg is not None for arg in (plugin_id, folder, fields, ids, name_contains))
    unfiltered = not (device_type or state_filter or picked)
    off, lim, problem = paging_args(offset, limit, 50 if unfiltered else 200)
    if problem:
        return refuse(problem)
    if picked:
        result = _list_devices_filtered(ctx, device_type, state_filter, detail,
                                        plugin_id, folder, fields, ids, name_contains)
        return _light_note(_page_devices(result, off, lim), device_type)
    if detail is not None and not (device_type and not state_filter):
        return refuse("list_devices: detail applies only with device_type alone")
    if unfiltered:
        return paged_reply(ctx.list_handlers.list_all_devices(), "devices", off, lim)
    if device_type and not state_filter:
        if detail is not None and detail not in ("slim", "full"):
            return bad_choice("detail", detail, ("slim", "full"))
        kwargs = {"limit": _EVERY}
        if detail is not None:
            kwargs["detail"] = detail
        result = ctx.get_devices_by_type_handler.get_devices(device_type, **kwargs)
        return _light_note(_page_devices(result, off, lim), device_type)
    types = None
    if device_type:
        types, refusal = _resolve_types([device_type])
        if refusal:
            return refusal
    result = ctx.list_handlers.get_devices_by_state(state_filter, types)
    return _light_note(_page_devices(result, off, lim), device_type)


# The handlers underneath cap their own lists; they are asked for everything
# and the one page is cut here, so every branch pages the same way.
_EVERY = 1_000_000


def _page_devices(result, offset, limit):
    """Page a handler's {"devices": [...]} reply; pass a refusal through."""
    if not isinstance(result, dict) or not isinstance(result.get("devices"), list):
        return result
    if not succeeded(result):
        return result
    reply = paged_reply(result["devices"], "devices", offset, limit, base=result)
    reply["total_matched"] = reply["total"]
    return reply


_MOST_IDS = 1000


def _id_list(ids) -> Tuple[Optional[List[int]], Optional[Dict[str, Any]]]:
    """The `ids` argument as whole numbers, each once, or a refusal."""
    if isinstance(ids, (int, float, str)):
        ids = [ids]
    if not isinstance(ids, list) or not ids:
        return None, refuse("ids must be a list of device ids, with at least one in it")
    if len(ids) > _MOST_IDS:
        return None, refuse(f"ids can name at most {_MOST_IDS} devices, got {len(ids)}")
    wanted = []
    for value in ids:
        number_ = numeric_id(value, "each of ids", "name_contains")
        if isinstance(number_, dict):
            return None, number_
        wanted.append(number_)
    return list(dict.fromkeys(wanted)), None


def _list_devices_filtered(ctx, device_type, state_filter, detail,
                           plugin_id, folder, fields, ids, name_contains):
    if detail is not None:
        return refuse("list_devices: detail applies only with device_type alone. Use fields "
                      "to choose what each row carries")
    if isinstance(fields, str):
        fields = [fields]
    problem = device_fields.problem_with(fields) if fields is not None else None
    if problem:
        return refuse(problem)
    if ids is not None:
        ids, refusal = _id_list(ids)
        if refusal:
            return refusal
    if name_contains is not None:
        name_contains = str(name_contains).strip()
        problem = "name_contains is empty" if not name_contains else names.too_long(name_contains)
        if problem:
            return refuse(problem)
    if plugin_id is not None and not str(plugin_id).strip():
        return refuse("plugin_id is empty")
    types = None
    if device_type:
        types, refusal = _resolve_types([device_type])
        if refusal:
            return refusal
    folder_id = None
    if folder is not None:
        folder_id, problem = ctx.list_handlers.resolve_device_folder(folder)
        if problem:
            return refuse(problem)
    return ctx.list_handlers.list_devices_filtered(
        device_types=types, state_filter=state_filter,
        plugin_id=None if plugin_id is None else str(plugin_id).strip(),
        folder_id=folder_id, fields=[f.strip() for f in fields] if fields else None,
        limit=_EVERY, ids=ids, name_contains=name_contains,
        installed=lambda: ctx.plugin_control_handler.installed_plugins())


_ONE_DEVICE_DETAIL = enum(
    ["compact", "full"],
    "'compact' (default) gives the owning plugin's props once as pluginProps, other "
    "plugins' props as otherPluginProps, and leaves out null properties and repeated "
    "flags. 'full' is the raw device with every props block.")


def _check_one_device_detail(detail):
    if detail is not None and detail not in ("compact", "full"):
        return bad_choice("detail", detail, ("compact", "full"))
    return None


@tool("get_device_by_id", scope="read", cacheable=True, reads={"device"},
      description=("Get a specific device by ID: its properties, states, props and "
                   "capabilities, plus `group` (the devices Indigo groups it with, root "
                   "first) when it is part of one."),
      properties={"device_id": id_or_name("The device ID"),
                  "detail": _ONE_DEVICE_DETAIL,
                  "fields": {"type": "array", "items": {"type": "string"},
                             "description": "Only id, name and these, as in list_devices"}},
      required=["device_id"])
def get_device_by_id(ctx, device_id, detail=None, fields=None):
    refusal = _check_one_device_detail(detail)
    if isinstance(fields, str):
        fields = [fields]
    if fields is not None and not refusal:
        problem = ("get_device_by_id: give detail or fields, not both" if detail is not None
                   else device_fields.problem_with(fields))
        refusal = refuse(problem) if problem else None
    if refusal:
        return refusal
    device_id = numeric_id(device_id, "device_id", "get_device_by_name")
    if isinstance(device_id, dict):
        return device_id
    try:
        device = ctx.data_provider.get_device(device_id)
    except ReadFailed as exc:
        ctx.logger.error(f"[get_device_by_id]: device {device_id} could not be read: "
                         f"{exc.__cause__!r}")
        return refuse(str(exc))
    if device is None:
        return {"error": no_such("device", device_id)}
    if fields is None:
        return present_device(device, detail)
    wanted = [f.strip() for f in fields]
    rows, missing = device_fields.pick(
        [present_device(device, "full")], wanted,
        ctx.list_handlers.folder_names() if "folder" in wanted else None)
    row = rows[0]
    if missing:
        row["fields_not_found"] = missing
        row["fields_note"] = device_fields.not_found_note(missing, "This device does not have")
    return row


@tool("get_device_by_name", scope="read",
      description=("Find a device by name and return its full state in one round trip. Tries "
                   "the exact name, then without case, then whole words of one device's name. "
                   "Returns all device "
                   "states, properties, and current values, like get_device_by_id."),
      properties={"name": string("Device name, or whole words from it"),
                  "detail": _ONE_DEVICE_DETAIL},
      required=["name"])
def get_device_by_name(ctx, name, detail=None):
    refusal = _check_one_device_detail(detail)
    if refusal:
        return refusal
    result = ctx.data_provider.get_device_by_name(name)
    if result is None:
        return refuse(f"No device found matching '{name}'")
    if not succeeded(result):
        # An ambiguous name is a refusal with candidates, not a device.
        return {"success": False, **result}
    return {"success": True, "device": present_device(result, detail)}


@tool("device_history", scope="read",
      description=("One device's history from the SQL Logger (SQLite or PostgreSQL), newest "
                   "first, times local. A row is written only when a state changes, so a state "
                   "with no row has probably held its value. Name columns (stored lower case: batterysoc; "
                   "columns='?' lists them) to get a table and, in value_before, what each held "
                   "before the window. For a trend use bucket_minutes, for counts summary. The "
                   "window is the last `hours`, or after and before. When limit or the length of "
                   "the reply cuts it, truncated is true and the reply says what to ask next."),
      properties={
          "device_id": id_or_name("The device ID"),
          "hours": number("Window length (default 24, most 744): up to now, or up to before"),
          "after": string("Start of the window, local: 'HH:MM' for today, or 'YYYY-MM-DD "
                          "HH:MM'. hours is then not used"),
          "before": string("End of the window, same form (default now)"),
          "limit": integer("Most rows (default 500, most 5000)"),
          "columns": {"type": "array", "items": {"type": "string"},
                      "description": "Column names to return"},
          "summary": boolean("Instead of rows: rows per day, and per column how often it was "
                             "written with its min and max, busiest first"),
          "bucket_minutes": integer("Instead of rows, for up to 6 named columns: time buckets of "
                                    "5, 10, 15, 20, 30, 60, 120, 180, 240, 360, 480, 720 or 1440 "
                                    "minutes by the local clock, each with the mean over time (for "
                                    "on/off, the share of time on), min, max, last and writes. "
                                    "At most 500 buckets, and 1,500 buckets times columns"),
          "list_columns": boolean("Instead of rows: the logged columns and their kinds"),
      },
      required=["device_id"])
def device_history(ctx, device_id, hours=24, limit=500, columns=None, summary=False,
                   bucket_minutes=None, list_columns=False, after=None, before=None):
    if columns == "?" or columns == ["?"]:
        columns, list_columns = None, True
    return ctx.plugin_dev_tools_handler.device_history(
        device_id, hours=hours, limit=limit, columns=columns,
        summary=coerce_bool(summary), bucket_minutes=bucket_minutes,
        list_columns=coerce_bool(list_columns), after=after, before=before)


# ── Control ──────────────────────────────────────────────────────────────────

_DEVICE_ACTIONS = ("on", "off", "toggle", "brightness", "brighten", "dim", "color",
                   "status_request", "beep", "ping", "reset_energy")

_ACTION_ARGS = {
    "on": ("delay", "duration"), "off": ("delay", "duration"),
    "brightness": ("value",), "brighten": ("value",), "dim": ("value",),
    "color": ("color", "red", "green", "blue", "white", "white_temperature"),
}


# reset_energy needs admin: the kWh total it zeroes cannot be put back.
@tool("device_control", scope="write", invalidates={"device"}, actuates="device",
      action_scopes={"reset_energy": "admin"},
      description=(
          "Control one device, by id or by name. action: on / off (optional delay, and "
          "duration to turn it to the opposite after a time: 'fan on for 10 minutes' is "
          "duration=600; a later plain on or off does not cancel that timer, "
          "remove_delayed_actions does), "
          "toggle, brightness (value 0-100), brighten / dim (value = percentage points, "
          "more than 0), "
          "color (any of: 'color', a hex code or CSS name such as 'dodgerblue', or all three "
          "of red/green/blue 0-255; white 0-100; white_temperature in Kelvin), "
          "status_request (poll the device), beep (to find it physically), ping (reachability), reset_energy (zero "
          "the kWh total — the old total is returned but cannot be restored). A name must "
          "match exactly or match one device confidently, otherwise nothing is switched and "
          "the candidates come back. Switching a lock this way is locking or unlocking it, so "
          "it needs the admin scope, as lock_control does. A disabled device, one whose "
          "plugin is stopped, or on/off for a sensor is refused and nothing is sent. "
          "confirmed says whether the device was seen to change."),
      properties={
          "device": DEVICE,
          "action": enum(_DEVICE_ACTIONS, "What to do"),
          "value": number("brightness: level 0-100. brighten/dim: percentage points"),
          "color": string("color action: hex (#RRGGBB, #RGB) or a CSS colour name; takes "
                          "precedence over red/green/blue. British 'grey' spellings accepted"),
          "red": number("Red channel 0-255"),
          "green": number("Green channel 0-255"),
          "blue": number("Blue channel 0-255"),
          "white": number("White level 0-100, on a lamp with a white channel"),
          "white_temperature": number("Colour temperature in Kelvin, within the lamp's own "
                                      "range (e.g. 2700 warm, 6500 cool)"),
          "delay": DELAY,
          "duration": DURATION,
      },
      required=["device", "action"])
def device_control(ctx, device, action, value=None, color=None, red=None, green=None,
                   blue=None, white=None, white_temperature=None, delay=None, duration=None):
    t_start = time.perf_counter()
    if action not in _DEVICE_ACTIONS:
        return bad_choice("action", action, _DEVICE_ACTIONS)
    stray = unused_args("device_control", action,
                        {"value": value, "color": color, "red": red, "green": green,
                         "blue": blue, "white": white, "white_temperature": white_temperature,
                         "delay": delay, "duration": duration},
                        _ACTION_ARGS.get(action, ()))
    if stray:
        return stray
    if action in ("brightness", "brighten", "dim") and value is None:
        return refuse(f"device_control: action '{action}' needs value")
    if action in ("brighten", "dim"):
        try:
            points = float(value)
        except (TypeError, ValueError):
            points = None
        if isinstance(value, bool) or points is None or points <= 0:
            other = "dim" if action == "brighten" else "brighten"
            return refuse(f"device_control: {action} needs a positive value in percentage "
                          f"points, got {value!r} — use {other} to go the other way")

    try:
        delay, duration = whole_seconds(delay, "delay"), whole_seconds(duration, "duration")
    except ValueError as bad:
        return refuse(f"device_control: {bad}")

    device_id, match, refusal = resolve_device(ctx, device)
    if refusal:
        return refusal

    dc = ctx.device_control_handler
    ext = ctx.extended_tools_handler
    if action == "on":
        result = dc.turn_on(device_id, delay=delay, duration=duration)
    elif action == "off":
        result = dc.turn_off(device_id, delay=delay, duration=duration)
    elif action == "toggle":
        # Indigo decides the direction: deciding here, on a state read a moment
        # ago, could invert the command.
        result = ext.device_toggle(device_id)
    elif action == "brightness":
        result = dc.set_brightness(device_id, value)
    elif action == "brighten":
        result = ext.dimmer_brighten_by(device_id, value)
    elif action == "dim":
        result = ext.dimmer_dim_by(device_id, value)
    elif action == "color":
        if color is not None:
            try:
                red, green, blue = parse_color(color)
            except ValueError as ce:
                return refuse(str(ce))
        if all(v is None for v in (red, green, blue, white, white_temperature)):
            return refuse("device_control: color needs a 'color' (hex or CSS name), all three "
                          "of red/green/blue (0-255), white (0-100) or white_temperature "
                          "(Kelvin)")
        result = dc.set_color(device_id, red, green, blue,
                              white=white, white_temperature=white_temperature)
    elif action == "status_request":
        result = dc.request_status_update(device_id)
    elif action == "beep":
        result = ext.beep_device(device_id)
    elif action == "ping":
        result = ext.ping_device(device_id)
    else:
        result = ext.reset_energy_accumulator(device_id)
    result = _with_match(result, match)
    if match and isinstance(result, dict):
        result["elapsed_ms"] = round((time.perf_counter() - t_start) * 1000)
    return result


# Each mode a reply names must be taken back: "auto" reads as HeatCool.
_HVAC_MODES = ["heat", "cool", "auto", "heatCool", "off", "programHeat", "programCool",
               "programHeatCool", "programAuto"]


@tool("thermostat_control", scope="write", invalidates={"device"}, actuates="device",
      description=("Change a thermostat or TRV (e.g. RAMSES, Evohome). Give any combination "
                   "of heat_setpoint, cool_setpoint, heat_delta, cool_delta (step up with a "
                   "positive number, down with a negative one), hvac_mode and fan_mode. "
                   "Temperatures are in the device's own unit, as Indigo shows it, and a value "
                   "outside a sane band for that unit is refused, never clamped. They are "
                   "applied in that order and the reply lists what was done, with "
                   "confirmed=false where the device has not reported the new value yet. "
                   "The first failure stops the rest."),
      properties={
          "device": DEVICE,
          "heat_setpoint": number("Target heat temperature, in the device's own unit"),
          "cool_setpoint": number("Target cool temperature, in the device's own unit"),
          "heat_delta": number("Degrees to raise (+) or lower (-) the heat setpoint"),
          "cool_delta": number("Degrees to raise (+) or lower (-) the cool setpoint"),
          "hvac_mode": enum(_HVAC_MODES, "HVAC operating mode"),
          "fan_mode": enum(["auto", "alwaysOn", "always_on"], "Fan mode"),
      },
      required=["device"])
def thermostat_control(ctx, device, heat_setpoint=None, cool_setpoint=None, heat_delta=None,
                       cool_delta=None, hvac_mode=None, fan_mode=None):
    steps = [(k, v) for k, v in (("heat_setpoint", heat_setpoint),
                                  ("cool_setpoint", cool_setpoint),
                                  ("heat_delta", heat_delta), ("cool_delta", cool_delta),
                                  ("hvac_mode", hvac_mode), ("fan_mode", fan_mode))
             if v is not None]
    if not steps:
        return refuse("thermostat_control: give at least one of heat_setpoint, cool_setpoint, "
                      "heat_delta, cool_delta, hvac_mode, fan_mode")
    for key in ("heat_delta", "cool_delta"):
        val = dict(steps).get(key)
        if val is not None and (isinstance(val, bool) or not isinstance(val, (int, float))
                                or not val):
            return refuse(f"thermostat_control: {key} must be a number other than 0, got {val!r}")

    device_id, match, refusal = resolve_device(ctx, device, "thermostat_control")
    if refusal:
        return refusal

    dc = ctx.device_control_handler
    done: List[Dict[str, Any]] = []
    for i, (key, val) in enumerate(steps):
        if key == "heat_setpoint":
            result = dc.set_heat_setpoint(device_id, val)
        elif key == "cool_setpoint":
            result = dc.set_cool_setpoint(device_id, val)
        elif key == "heat_delta":
            result = (dc.increase_heat_setpoint(device_id, val) if val > 0
                      else dc.decrease_heat_setpoint(device_id, abs(val)))
        elif key == "cool_delta":
            result = (dc.increase_cool_setpoint(device_id, val) if val > 0
                      else dc.decrease_cool_setpoint(device_id, abs(val)))
        elif key == "hvac_mode":
            result = dc.set_hvac_mode(device_id, val)
        else:
            result = ctx.extended_tools_handler.set_fan_mode(device_id, val)
        ok = isinstance(result, dict) and succeeded(result)
        done.append({"step": key, "value": val, "result": result})
        if not ok:
            return _with_match({"success": False, "device_id": device_id,
                                "error": f"{key} failed: {_error_text(result)}",
                                "done": done[:-1], "failed": done[-1],
                                "not_attempted": [k for k, _ in steps[i + 1:]]}, match)
    reply = {"success": True, "device_id": device_id, "done": done}
    results = [step["result"] for step in done]
    if all(isinstance(r, dict) and "confirmed" in r for r in results):
        reply["confirmed"] = all(r["confirmed"] for r in results)
    return _with_match(reply, match)


@tool("speed_control", scope="write", invalidates={"device"}, actuates="device",
      description=("Set a fan or speed-control device. Give exactly one of level (0-100 "
                   "percent), index (0 off, 1 low, 2 medium, 3 high on a four-speed device, where the "
                   "top index is the device's speedIndexCount minus one) or step (+1 or -1 to "
                   "move one index up or down). The reply gives the speed the device reports "
                   "afterwards."),
      properties={
          "device": DEVICE,
          "level": number("Speed level 0-100"),
          "index": integer("Speed index, 0 up to the device's speedIndexCount minus one"),
          "step": integer("+1 for one index faster, -1 for one slower"),
      },
      required=["device"])
def speed_control(ctx, device, level=None, index=None, step=None):
    given = [k for k, v in (("level", level), ("index", index), ("step", step)) if v is not None]
    if len(given) != 1:
        return refuse("speed_control: give exactly one of level, index or step"
                      + (f" — got {', '.join(given)}" if given else ""))
    try:
        index = None if index is None else whole_number(index, "index")
        step = None if step is None else whole_number(step, "step")
    except ValueError as bad:
        return refuse(f"speed_control: {bad}")
    if step is not None and step not in (1, -1):
        return refuse(f"speed_control: step must be +1 or -1, got {step!r}")
    device_id, match, refusal = resolve_device(ctx, device, "speed_control")
    if refusal:
        return refusal
    ext = ctx.extended_tools_handler
    if level is not None:
        result = ctx.device_control_handler.set_fan_speed(device_id, level)
    elif index is not None:
        result = ext.speedcontrol_set_index(device_id, index)
    elif step == 1:
        result = ext.speedcontrol_increase(device_id)
    else:
        result = ext.speedcontrol_decrease(device_id)
    return _with_match(result, match)


_SPRINKLER_ACTIONS = ("run", "stop", "pause", "resume", "next_zone", "previous_zone", "set_zone")


@tool("sprinkler_control", scope="write", invalidates={"device"}, actuates="device",
      description=("Drive a sprinkler device: run (schedule gives the minutes for each zone; "
                   "without it Indigo repeats the last one it was given), stop, pause, resume, "
                   "next_zone, previous_zone, or set_zone with zone (1-based). confirmed says "
                   "whether the device was seen to do it, and the note says why not. pause with "
                   "no zone running, and resume with nothing paused, are refused."),
      properties={
          "device": DEVICE,
          "action": enum(_SPRINKLER_ACTIONS, "What to do"),
          "zone": integer("Zone number, 1 up to the device's zone count (set_zone only)"),
          "schedule": numbers("run only: MINUTES for each zone in order, one number per zone, "
                              "0 to leave a zone out, e.g. [10, 0, 5, 0]"),
      },
      required=["device", "action"])
def sprinkler_control(ctx, device, action, zone=None, schedule=None):
    if action not in _SPRINKLER_ACTIONS:
        return bad_choice("action", action, _SPRINKLER_ACTIONS)
    stray = unused_args("sprinkler_control", action, {"zone": zone, "schedule": schedule},
                        {"set_zone": ("zone",), "run": ("schedule",)}.get(action, ()))
    if stray:
        return stray
    if action == "set_zone" and zone is None:
        return refuse("sprinkler_control: set_zone needs zone")
    try:
        zone = None if zone is None else whole_number(zone, "zone")
    except ValueError as bad:
        return refuse(f"sprinkler_control: {bad}")
    device_id, match, refusal = resolve_device(ctx, device, "sprinkler_control")
    if refusal:
        return refusal
    ext = ctx.extended_tools_handler
    if action == "set_zone":
        result = ext.sprinkler_set_zone(device_id, zone)
    elif action == "run":
        result = ext.sprinkler_run(device_id, schedule)
    else:
        result = getattr(ext, f"sprinkler_{action}")(device_id)
    return _with_match(result, match)


_BROADCASTS = {"lights_on": "all_lights_on", "lights_off": "all_lights_off",
               "all_off": "all_devices_off"}


@tool("all_devices", scope="write", invalidates={"device"}, actuates="device",
      description=("Send one of Indigo's native broadcasts: lights_on, lights_off or all_off. "
                   "They reach native-protocol devices (Z-Wave/Insteon/X10) ONLY — devices owned "
                   "by plugins (zigbee2mqtt, Shelly, Tasmota) are NOT affected, so switch those "
                   "individually or through an action group."),
      properties={"action": enum(list(_BROADCASTS), "Which broadcast")},
      required=["action"])
def all_devices(ctx, action):
    if action not in _BROADCASTS:
        return bad_choice("action", action, _BROADCASTS)
    return getattr(ctx.extended_tools_handler, _BROADCASTS[action])()


@tool("lock_control", scope="admin", invalidates={"device"}, actuates="device",
      description=("Lock or unlock a Z-Wave or other lock device. Indigo's lock and unlock "
                   "commands take no PIN. In the reply to a command that was sent, "
                   "`confirmed` is true once the lock has reported the new state. ADMIN "
                   "scope: this is physical security."),
      properties={
          "device": DEVICE,
          "action": enum(["lock", "unlock"], "lock or unlock"),
      },
      required=["device", "action"])
def lock_control(ctx, device, action):
    # No `code`: indigo.device.unlock takes no PIN (only delay and duration),
    # and passing one raised a TypeError. With it gone from the schema the
    # dispatcher refuses a `code` argument as unknown, naming the valid ones.
    if action not in ("lock", "unlock"):
        return bad_choice("action", action, ("lock", "unlock"))
    device_id, match, refusal = resolve_device(ctx, device, "lock_control")
    if refusal:
        return refusal
    dc = ctx.device_control_handler
    result = dc.lock_device(device_id) if action == "lock" else dc.unlock_device(device_id)
    return _with_match(result, match)


# ── Device housekeeping ──────────────────────────────────────────────────────

@tool("enable_device", scope="write", invalidates={"device"},
      description=("Enable or disable a device's communication. NOT the same as on/off — this "
                   "controls whether Indigo polls/listens to the device at all."),
      properties={
          "device_id": id_or_name("The device's id or exact name"),
          "value": boolean("True to enable, False to disable (default True)"),
          "enable": boolean("Alias of value — the name callers naturally reach for"),
      },
      required=["device_id"])
def enable_device(ctx, device_id, value=None, enable=None):
    # `enable` is an accepted alias for `value` (v2.12.1) — an explicit value
    # wins if a caller supplies both; the default remains True (enable).
    resolved = value if value is not None else (enable if enable is not None else True)
    return ctx.extended_tools_handler.enable_device(device_id, value=resolved)


@tool("rename_device", scope="write", invalidates={"device"}, refresh_search=True,
      description="Rename a device.",
      properties={"device_id": id_or_name("The device's id or exact name"),
                  "new_name": string("New device name")},
      required=["device_id", "new_name"])
def rename_device(ctx, device_id, new_name):
    return ctx.extended_tools_handler.rename_device(device_id, new_name)


@tool("delete_device", scope="admin", refresh_search=True,
      invalidates={"device", "trigger", "schedule", "action_group"},
      destructive=True,
      description=("Permanently delete a device. Destructive — cannot be undone. Other devices "
                   "in its group stay. Triggers, schedules and action groups that use it go "
                   "too, or lose a step: the refusal that asks for confirm=true names them, "
                   "and the reply lists in also_deleted what went."),
      properties={"device_id": id_or_name("The device's id or exact name")},
      required=["device_id"])
def delete_device(ctx, device_id):
    return ctx.extended_tools_handler.delete_device(device_id)
