#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    _schema.py
# Description: Schema fragments and small argument helpers shared by the
#              toolset modules, so "a device, by id or name" is written once.
# Author:      CliveS & Claude Opus 5.5
# Date:        23-09-2026
# Version:     1.0

from typing import Any, Dict, Iterable, Optional

from ..common.arg_coercion import SECONDS_RULE
from ..common.names import whole_id

ID_OR_NAME = {"anyOf": [{"type": "number"}, {"type": "string"}]}
# The most characters a script or a piece of code may have, where other text
# stops at arg_coercion.MAX_TEXT_CHARS.
MAX_CODE_CHARS = 1_000_000


def id_or_name(description: str) -> Dict[str, Any]:
    return {**ID_OR_NAME, "description": description}


def enum(values: Iterable[str], description: str) -> Dict[str, Any]:
    return {"type": "string", "enum": list(values), "description": description}


def number(description: str) -> Dict[str, Any]:
    return {"type": "number", "description": description}


def integer(description: str) -> Dict[str, Any]:
    return {"type": "integer", "description": description}


def boolean(description: str) -> Dict[str, Any]:
    return {"type": "boolean", "description": description}


def numbers(description: str) -> Dict[str, Any]:
    return {"type": "array", "items": {"type": "number"}, "description": description}


def string(description: str) -> Dict[str, Any]:
    return {"type": "string", "description": description}


DEVICE = id_or_name(
    "Device id, or its name. A name must match exactly, or match one device "
    "confidently; an ambiguous name is refused with the candidates."
)
DELAY = integer(f"Seconds to wait before acting (default 0 = now). {SECONDS_RULE}")
DURATION = integer(f"Seconds until Indigo turns it to the opposite by itself (default 0 = this "
                   f"command sets no timer; one set earlier still runs). {SECONDS_RULE}")
FOLDER_ID = id_or_name("Target folder, by id or exact name (0 = top level)")



def anything(description: str) -> Dict[str, Any]:
    """Any JSON value, handed to the tool exactly as it was sent."""
    return {"anyOf": [{"type": t} for t in ("string", "number", "boolean", "object", "array")],
            "description": description}


def code(description: str) -> Dict[str, Any]:
    return {"type": "string", "maxLength": MAX_CODE_CHARS, "description": description}


AUTOMATION_KINDS = ("trigger", "schedule", "action_group")
AUTOMATION_KIND = enum(AUTOMATION_KINDS, "Which kind of automation")
AUTOMATION_ID = id_or_name("Numeric id (preferred) or exact name")


def refuse(message: str, **extra) -> Dict[str, Any]:
    """The standard failure reply."""
    return {"success": False, "error": message, **extra}


def numeric_id(value: Any, field: str, by_name: str) -> Any:
    """An object id as an int, or a refusal dict. A name, a fraction or a
    boolean is refused plainly rather than raising from int() or being
    truncated to a different id (finding 179); `by_name` names the tool to
    use for a name."""
    if isinstance(value, bool):
        return refuse(f"{field} must be a numeric id, got {value!r}.")
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, str) and whole_id(value) is not None:
        return whole_id(value)
    return refuse(f"{field} must be a numeric id, got {value!r}. For a name use {by_name} "
                  f"or search_entities.")


def bad_choice(field: str, value: Any, choices: Iterable[str]) -> Dict[str, Any]:
    return refuse(f"{field} must be one of {', '.join(choices)} — got {value!r}")


def unused_args(tool: str, choice: str, given: Dict[str, Any],
                allowed: Iterable[str]) -> Optional[Dict[str, Any]]:
    """Refuse arguments the chosen action does not use.

    A consolidated tool carries every action's arguments in one schema, so the
    dispatch layer's unknown-argument check cannot see that `threshold` means
    nothing to audit(check="home"). Silently ignoring it is the fault that check
    exists to stop: the caller thinks the value applied. None-valued arguments
    count as not given, since some clients send every property.
    """
    allowed = set(allowed)
    stray = sorted(k for k, v in given.items() if v is not None and k not in allowed)
    if not stray:
        return None
    return refuse(
        f"{tool}: argument(s) {', '.join(stray)} do not apply to {choice!r}"
        + (f" — it takes {', '.join(sorted(allowed))}" if allowed else " — it takes none")
    )


def coerce_bool(value: Any, default: bool = False) -> bool:
    """A JSON true is True; the STRING "false" is False (bool("false") is True).

    None means "not given" and returns `default`. Some clients send every
    property with a null for the ones left out, so set_enabled(enabled=null)
    must not read as "disable", and a null include_server_check must not turn
    a check off that defaults on. Every caller passes its documented default.

    The single copy: extended_tools_handler used to carry its own.
    """
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    from ..common.arg_coercion import TRUE_WORDS
    return str(value).strip().lower() in TRUE_WORDS
