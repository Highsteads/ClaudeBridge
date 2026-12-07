#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    arg_coercion.py
# Description: Turn string tool arguments into the types a tool's schema asks
#              for — and leave them alone where the schema asks for a string.
# Author:      CliveS & Claude Opus 5.5
# Date:        23-09-2026
# Version:     1.1 (07-12-2026: booleans, non-finite numbers and fractions for
#              integers are refused by name instead of passed on)

"""
Schema-aware argument coercion, done on the server.

Until v2.27.3 the stdio proxy did this blind. It could not see the tool
schemas, so it converted any string that LOOKED numeric or like JSON, and a
string argument was changed without anyone knowing:

    variable_update(value='{"mode":"away"}')  stored a Python dict repr
    variable_update(value="21.50")             stored "21.5"
    execute_indigo_python(code="42", mode="eval")  arrived as an int and failed

Every one of those reported success. The server knows each property's type,
so it converts only where the schema does not accept a string, and a string
property always receives exactly what was sent.

The token rules are the proxy's conservative ones: "true"/"null" and other
words stay words, a leading-zero or leading-"+" code is never a number, and a
float needs a "." or an exponent (so an IP address is never numeric).
"""

import json
import math
from typing import Any, Dict, Set

# The one rule for a boolean given as a word, the same as toolsets/_schema.
# coerce_bool: any other word for a boolean-only property is refused, where it
# used to reach the handler as a non-empty, so truthy, string
# (plugin_refresh_deps(restart="no") restarted the plugin).
TRUE_WORDS = ("true", "1", "yes", "on")
FALSE_WORDS = ("false", "0", "no", "off")


class ArgumentRefused(ValueError):
    """An argument the schema's type cannot hold; the dispatcher refuses the
    call with -32602 and this text, which names the argument."""


def allowed_types(prop_schema: Any) -> Set[str]:
    """Every JSON type a property schema accepts. Empty set = undeclared."""
    if not isinstance(prop_schema, dict):
        return set()
    found: Set[str] = set()
    declared = prop_schema.get("type")
    if isinstance(declared, str):
        found.add(declared)
    elif isinstance(declared, list):
        found.update(t for t in declared if isinstance(t, str))
    for key in ("anyOf", "oneOf"):
        for sub in prop_schema.get(key) or []:
            found |= allowed_types(sub)
    if "enum" in prop_schema and not found:
        if all(isinstance(v, str) for v in prop_schema["enum"]):
            found.add("string")
    return found


def _as_int(text: str):
    digits = text.lstrip("-")
    # ASCII digits only. str.isdigit() is True for "²" (which int() then
    # refuses, raising out of the dispatcher) and for Arabic-Indic "١٢"
    # (which int() silently reads as 12). Neither is a number anyone typed.
    if (digits.isascii() and digits.isdigit() and text[:1] != "+"
            and not (len(digits) > 1 and digits[0] == "0")
            and text.count("-") <= 1):
        return int(text)
    return None


def _as_float(text: str):
    # float() also reads non-ASCII digits, so the same ASCII-only rule applies.
    # It also reads "1_000.5" (digit grouping) and "1e999" (infinity); neither
    # is a number anyone means here.
    if text.isascii() and "_" not in text and any(c in text for c in (".", "e", "E")):
        try:
            value = float(text)
        except ValueError:
            return None
        return value if math.isfinite(value) else None
    return None


def _numeric_only(types: Set[str]) -> bool:
    return bool(types) and types <= {"integer", "number"}


def _check(value: Any, types: Set[str]) -> Any:
    """Refuse what the schema's type cannot hold; return the value to use."""
    if types == {"boolean"}:
        if isinstance(value, bool):
            return value
        # 1.0 and 0.0 count as 1 and 0, and an empty string as false, as
        # they did before 3.12.4.
        if isinstance(value, (int, float)) and value in (0, 1):
            return bool(value)
        if isinstance(value, str):
            word = value.strip().lower()
            if word == "":
                return False
            if word in TRUE_WORDS:
                return True
            if word in FALSE_WORDS:
                return False
        raise ArgumentRefused(
            f"must be true or false (or one of {', '.join(TRUE_WORDS + FALSE_WORDS)}), "
            f"got {value!r}")
    if _numeric_only(types) and not isinstance(value, bool):
        if isinstance(value, float) and not math.isfinite(value):
            raise ArgumentRefused(f"must be a finite number, got {value!r}")
        if isinstance(value, str):
            text = value.strip()
            low = text.lower().lstrip("+-")
            if "_" in text or low in ("inf", "infinity", "nan"):
                raise ArgumentRefused(f"must be a plain number, got {value!r}")
            try:
                parsed = float(text) if text.isascii() else None
            except ValueError:
                parsed = None
            if parsed is not None and not math.isfinite(parsed):
                raise ArgumentRefused(f"must be a finite number, got {value!r}")
            if types == {"integer"} and parsed is not None and parsed != int(parsed):
                raise ArgumentRefused(f"must be a whole number, got {value!r}")
        if types == {"integer"} and isinstance(value, float):
            if value != int(value):
                raise ArgumentRefused(f"must be a whole number, got {value!r}")
            return int(value)
    return value


def coerce_value(value: Any, types: Set[str]) -> Any:
    """Convert one string towards the schema's types; anything that does not
    convert cleanly is returned unchanged for the handler to judge."""
    if not isinstance(value, str):
        return value
    # Every branch below needs the schema to accept a non-string type (or to
    # declare none), so a string-only property falls through all of them and
    # gets back exactly what was sent. An id-or-name property (number|string)
    # still turns plain digits into an id, as the proxy always did.
    undeclared = not types
    text = value.strip()

    if (undeclared or types & {"array", "object"}) and text[:1] in ("[", "{"):
        try:
            parsed = json.loads(text)
            if undeclared or ("array" in types and isinstance(parsed, list)) \
                    or ("object" in types and isinstance(parsed, dict)):
                return parsed
        except (ValueError, TypeError):
            pass

    if undeclared or types & {"integer", "number"}:
        as_int = _as_int(text)
        if as_int is not None:
            return as_int
    if undeclared or "number" in types:
        as_float = _as_float(text)
        if as_float is not None:
            return as_float

    if "boolean" in types and text.lower() in TRUE_WORDS + FALSE_WORDS:
        return text.lower() in TRUE_WORDS
    return value


def coerce_to_schema(args: Dict[str, Any], properties: Dict[str, Any]) -> Dict[str, Any]:
    """Coerce every top-level argument against its property schema. Raises
    ArgumentRefused, naming the argument, for a value its type cannot hold:
    an unknown word for a boolean, a number that is not finite or is written
    with '_', or a fraction for a whole-number argument."""
    out: Dict[str, Any] = {}
    for k, v in (args or {}).items():
        types = allowed_types((properties or {}).get(k))
        try:
            out[k] = _check(coerce_value(v, types), types)
        except ArgumentRefused as why:
            raise ArgumentRefused(f"'{k}' {why}") from None
    return out
