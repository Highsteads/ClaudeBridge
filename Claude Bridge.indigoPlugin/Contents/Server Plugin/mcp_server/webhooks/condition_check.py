#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    condition_check.py
# Description: Whether a webhook's conditions can ever be met. One that cannot
#              is refused when the webhook is made: a leak alarm that is
#              silent for ever looks exactly like one that has had nothing to say.
# Author:      CliveS & Claude Opus 5.6
# Date:        22-12-2026
# Version:     1.0

import math
from typing import Any, Dict, Iterable, List, Optional

from ..common.state_filter import filter_problem, held, likely_names
from .blanking import SETTINGS_BLOCKS
from .event_model import PLUGIN_ID

_NAMES_SHOWN = 10


def bare_names(conditions: Dict[str, Any]) -> Dict[str, Any]:
    """The conditions with "states.battery" as "battery". A message lists a
    state in the first form, so it gets copied into a condition."""
    out: Dict[str, Any] = {}
    for key, wanted in conditions.items():
        key = str(key)
        bare = key[len("states."):] if key.startswith("states.") else key
        if bare in out:
            raise ValueError(f"'{bare}' is named twice in conditions; name it once")
        out[bare] = wanted
    return out


def never_met(entity_type: str, conditions: Any, stored: bool = False) -> Optional[str]:
    """Why these conditions can never be met, whatever they are asked of, or
    None. `stored`: for a webhook read from disk, where a variable's value may
    stand beside another test, which is refused in a new one."""
    if not isinstance(conditions, dict):
        return "conditions must be an object"
    if not conditions:
        return "conditions is empty, so there is nothing to wait for"
    if "any_change" in conditions and conditions["any_change"] is not True:
        return "any_change only accepts true; leave it out to match on other conditions"
    for key, wanted in conditions.items():
        if key in SETTINGS_BLOCKS:
            return (f"{key} cannot be a condition: it holds a plugin's settings, passwords "
                    f"included. Name a state instead")
        if key == "states" or str(key).startswith("states."):
            return "name the state itself in conditions, without 'states'"
        if entity_type == "variable" and key not in ("value", "any_change") \
                and not (stored and "value" in conditions):
            return (f"a variable's condition can only be on its value, such as "
                    f"{{\"value\": \"open\"}}, not on '{key}'")
        if wanted == {}:
            return f"condition '{key}' is empty; say what it must be, such as {{\"lt\": 20}}"
        operands = wanted.items() if isinstance(wanted, dict) else [("eq", wanted)]
        for operator, limit in operands:
            if isinstance(limit, (list, tuple, dict)):
                return (f"condition '{key}' is compared with a list or an object, and can only "
                        f"be compared with one value")
            if operator in ("gt", "gte", "lt", "lte") and not _finite(limit):
                return f"condition '{key}': {operator} needs a finite number"
        if isinstance(wanted, dict) and _shuts_itself_out(wanted):
            return f"condition '{key}' asks for a number above one limit and below a lower one"
    return filter_problem(conditions, "condition")


def _number(value: Any) -> Optional[float]:
    try:
        return float(value)
    except (TypeError, ValueError, OverflowError):
        return None


def _finite(limit: Any) -> bool:
    """False for infinity and "not a number". What is no number at all is for
    filter_problem, which also takes times."""
    number = _number(limit)
    return number is None or math.isfinite(number)


def _shuts_itself_out(wanted: Dict[str, Any]) -> bool:
    above = [(_number(wanted[op]), op == "gt") for op in ("gt", "gte") if op in wanted]
    below = [(_number(wanted[op]), op == "lt") for op in ("lt", "lte") if op in wanted]
    return any(low is not None and high is not None
               and (low > high or (low == high and (over or under)))
               for low, over in above for high, under in below)


def _tests(conditions: Dict[str, Any]) -> List[str]:
    return [key for key in conditions if key != "any_change"]


def _so(stored: bool) -> str:
    return "so this webhook cannot fire" if stored else "so this would never fire"


def missing_on(entity: Dict[str, Any], conditions: Dict[str, Any],
               stored: bool = False) -> Optional[str]:
    """Why this device could never meet them, such as a state it does not have,
    or None. `stored`: said of a webhook that was made already."""
    if entity.get("pluginId") == PLUGIN_ID:
        return f"Claude Bridge does not send webhooks about its own device, {_so(stored)}"
    for key in _tests(conditions):
        if held(entity, key)[0]:
            continue
        near = likely_names(key, [entity])
        if near:
            hint = f"Names like it there: {', '.join(near)}"
        else:
            names = [str(n) for n in (entity.get("states") or {}) if "." not in str(n)]
            more = ", ..." if len(names) > _NAMES_SHOWN else ""
            hint = (f"Its states: {', '.join(names[:_NAMES_SHOWN])}{more}" if names
                    else "It has no states of its own")
        then = ("Delete it and create it again with the right name, unless the device's plugin "
                "is about to add that state" if stored else
                "If its plugin adds that state later, create the webhook then")
        return (f"'{entity.get('name', 'the device')}' has no state called '{key}'"
                f"{' now' if stored else ''}, {_so(stored)}. {hint}. {then}")
    return None


def missing_everywhere(devices: Iterable[Optional[Dict[str, Any]]],
                       conditions: Dict[str, Any], stored: bool = False) -> Optional[str]:
    """For a webhook on every device: why none could meet it, or None. A device
    given as None is one that could not be read: that refuses a new webhook,
    and says nothing against a stored one."""
    keys = _tests(conditions)
    if not keys:
        return None
    seen: set = set()
    kept: List[Dict[str, Any]] = []
    unread = 0
    for device in devices:
        if device is None:
            unread += 1
            continue
        here = {key for key in keys if held(device, key)[0]}
        if len(here) == len(keys):
            return None
        seen |= here
        kept.append(device)
    if unread and stored:
        return None
    if unread:
        return (f"could not tell whether any device has {' and '.join(repr(k) for k in keys)}: "
                f"{unread} device(s) could not be read. Try again in a moment")
    for key in keys:
        if key not in seen:
            near = likely_names(key, kept)
            return (f"no device has a state called '{key}'{' now' if stored else ''}, {_so(stored)}"
                    + (f". Names like it: {', '.join(near)}" if near else ""))
    return f"no one device has all of {', '.join(repr(k) for k in keys)}, {_so(stored)}"
