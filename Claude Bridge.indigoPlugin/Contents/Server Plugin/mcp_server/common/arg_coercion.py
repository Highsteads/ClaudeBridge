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

After that conversion every argument is checked against its schema, here and
nowhere else, before anything runs: the JSON type, the enum, blank text where
the text is needed, and the size of a number or a text. A handler that got a
list for a name, or true for an id, used to fail deep inside with Python's own
error text, or to act on something nobody asked for (true is 1).
"""

import json
import math
import re
from typing import Any, Dict, Iterable, List, Optional, Set

from .device_props import is_secret_action_name, is_token_count
from .text_safety import half_character_in, short_label

# The one rule for a boolean given as a word, the same as toolsets/_schema.
# coerce_bool: any other word for a boolean-only property is refused, where it
# used to reach the handler as a non-empty, so truthy, string
# (plugin_refresh_deps(restart="no") restarted the plugin).
TRUE_WORDS = ("true", "1", "yes", "on")
FALSE_WORDS = ("false", "0", "no", "off")


# The most text one argument may hold, unless its schema gives a maxLength.
MAX_TEXT_CHARS = 100_000
# The most digits in the whole part of a number. An id has ten at most, and a
# number longer than this no longer reads back as what was sent.
MAX_DIGITS = 15
# A property that takes every one of these is given exactly what was sent.
ANY_JSON = frozenset({"string", "number", "boolean", "object", "array"})
# Enum words people use for another one, both without spaces, "_" or a last "s".
_SAME_WORD = {"warn": "warning", "var": "variable", "actiongroup": "action",
              "page": "controlpage"}


# What joins two parts of an enum word: a space or "_", or "-" between letters.
# Any other sign may be all that tells two choices apart ("volume+", "volume-").
_JOINS = re.compile(r"(?<=[^\W_])[\s_]+(?=[^\W_])|(?<=[^\W\d_])-(?=[^\W\d_])")


class ArgumentRefused(ValueError):
    """An argument the schema's type cannot hold; the dispatcher refuses the
    call with this text, which names the argument. `sent` is the value the
    text ends with, kept apart so that it can be left out."""

    def __init__(self, must: str, *sent: Any):
        self.must, self.sent = must, sent
        super().__init__(self.words())

    def words(self, private: bool = False) -> str:
        got = f", got {_sent(self.sent[0], private)}" if self.sent else ""
        return self.must + got


class NeedsExplaining(ArgumentRefused):
    """A fraction for a whole-number argument, or blank text for a needed one.
    The reply adds the argument's own description, which says what it takes."""


_TYPE_NAMES = {str: "string", bool: "boolean", int: "integer", float: "number",
               list: "array", type(None): "null"}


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
        found.update(_TYPE_NAMES.get(type(v), "object") for v in prop_schema["enum"])
    return found


def _as_int(text: str):
    digits = text.lstrip("-")
    # ASCII digits only. str.isdigit() is True for "²" (which int() then
    # refuses, raising out of the dispatcher) and for Arabic-Indic "١٢"
    # (which int() silently reads as 12). Neither is a number anyone typed.
    if (digits.isascii() and digits.isdigit() and text[:1] != "+"
            and len(digits) <= MAX_DIGITS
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


def whole_number(value: Any, name: str, minimum: Optional[int] = None,
                 maximum: Optional[int] = None) -> int:
    """A whole number from an int, a whole float or a numeric string, for the
    handlers' own checks. A fraction, a boolean, anything that is not a finite
    number, or a value outside the bounds raises ValueError naming the
    argument: int() silently cut 2.7 to 2, and sent the cut value as if it had
    been asked for."""
    number = None
    if isinstance(value, int) and not isinstance(value, bool):
        number = value
    elif not isinstance(value, bool) and not (isinstance(value, str) and "_" in value):
        try:
            parsed = float(value.strip() if isinstance(value, str) else value)
            if math.isfinite(parsed) and parsed == int(parsed):
                number = int(parsed)
        except (TypeError, ValueError, OverflowError):
            pass
    if number is None:
        raise ValueError(f"{name} must be a whole number, got {value!r}")
    if minimum is not None and number < minimum or maximum is not None and number > maximum:
        bounds = (f"{minimum} to {maximum}" if minimum is not None and maximum is not None
                  else f"{minimum} or more" if minimum is not None else f"{maximum} or less")
        raise ValueError(f"{name} must be {bounds}, got {value!r}")
    return number


def window_length(value: Any, most: float) -> float:
    """How many hours or days to look back: a fraction is kept (1.5 hours is
    90 minutes, and used to be read as 1), 0 or less is read as 1, and `most`
    is the longest."""
    number = min(float(value), most)
    if number <= 0:
        return 1
    return int(number) if number == int(number) else number


SECONDS_RULE = "Indigo takes whole seconds, 1 or more, or 0 for none"
MAX_SECONDS = 2_147_483_647          # the largest number Indigo's own call holds


def whole_seconds(value: Any, name: str) -> int:
    """A delay or a duration as whole seconds; not given (None or "") is 0.
    Half a second used to be cut to 0, which Indigo reads as "no timer": a
    relay asked on for 0.5 s stayed on, and the reply said it had worked."""
    if value is None or (isinstance(value, str) and not value.strip()):
        return 0
    try:
        seconds = whole_number(value, name, minimum=0)
    except ValueError:
        raise ValueError(f"{name} must be a number of seconds, got {value!r}. "
                         f"{SECONDS_RULE}.") from None
    if seconds > MAX_SECONDS:
        raise ValueError(f"{name} is too long: Indigo takes whole seconds up to {MAX_SECONDS}, "
                         f"about 68 years.")
    return seconds


def _is_credential(name: str, value: Any) -> bool:
    """The rule the change log goes by for an argument it does not keep."""
    return is_secret_action_name(name) and not is_token_count(name, value)


def _sent(value: Any, private: bool = False) -> str:
    """What was sent, in a few words. The contents of a list or an object, and
    a long text, are left out: they may be private, or very large. `private`
    leaves out any text or number: the reply and the change log both keep these
    words, and a credential must be in neither."""
    if private and isinstance(value, str) and value.strip():
        return "some text"
    if private and isinstance(value, (int, float)) and not isinstance(value, bool):
        return "a number"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, str):
        return f"'{short_label(value, 60)}'" if value.strip() else "an empty text"
    if isinstance(value, int) and abs(value) >= 10 ** MAX_DIGITS:
        return f"a number of more than {MAX_DIGITS} digits"
    if isinstance(value, (list, tuple)):
        return "a list"
    if isinstance(value, dict):
        return "an object"
    return "null" if value is None else repr(value)


def _wanted(types: Set[str]) -> str:
    """What a property takes, in words: "a number or text"."""
    words = [word for name, word in (
        ("integer", "a whole number"), ("number", "a number"), ("string", "text"),
        ("boolean", "true or false"), ("array", "a list"), ("object", "an object"),
    ) if name in types and not (name == "integer" and "number" in types)]
    return ", ".join(words[:-1]) + " or " + words[-1] if len(words) > 1 else "".join(words)


def _boolean(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    # 1.0 and 0.0 count as 1 and 0.
    if isinstance(value, (int, float)) and value in (0, 1):
        return bool(value)
    if isinstance(value, str):
        word = value.strip().lower()
        if word in TRUE_WORDS:
            return True
        if word in FALSE_WORDS:
            return False
    raise ArgumentRefused(f"must be true or false (or one of "
                          f"{', '.join(TRUE_WORDS + FALSE_WORDS)})", value)


def _number(value: Any, types: Set[str]) -> Any:
    """An int or a float the schema can hold."""
    kind = _wanted(types & {"integer", "number"})
    number = value
    if isinstance(value, str):
        # Text coerce_value left alone, such as "+5" or "05".
        text = value.strip()
        if not text:
            raise ArgumentRefused(f"must be {kind}, got an empty text; leave it out if it is "
                                  f"not needed")
        try:
            number = float(text) if text.isascii() and "_" not in text else None
        except ValueError:
            number = None
        if number is None or not text.strip("+-")[:1] in tuple("0123456789."):
            raise ArgumentRefused(f"must be {kind}", value)
    if abs(number) >= 10 ** MAX_DIGITS:
        raise ArgumentRefused(f"must be {kind} of at most {MAX_DIGITS} digits", value)
    if isinstance(number, float) and "number" not in types:
        if number != int(number):
            raise NeedsExplaining("must be a whole number", value)
        return int(number)
    return number


def _text(value: str, schema: Dict[str, Any], needed: bool) -> str:
    limit = schema.get("maxLength")
    if not isinstance(limit, int):
        limit = MAX_TEXT_CHARS
    if len(value) > limit:
        raise ArgumentRefused(f"must be at most {limit:,} characters, got {len(value):,}")
    if needed and not value.strip() and schema.get("minLength") != 0:
        raise NeedsExplaining("must not be empty")
    return value


def _word(value: str) -> str:
    """An enum word without its case, what joins its parts (see _JOINS) or a
    plural "s". A number written as text ("-1") is only itself."""
    if not any(c.isalpha() for c in value):
        return value.strip()
    word = _JOINS.sub("", value.strip().casefold())
    return _SAME_WORD.get(word.rstrip("s"), word.rstrip("s"))


def _choice(value: Any, choices: Iterable[Any], exact: bool) -> Any:
    """The enum's own spelling of `value`. Another spelling is taken only when
    it can mean one choice and no other. `exact` is for a word that decides
    which key may make the call: that was judged on the word as it was sent."""
    choices = list(choices)
    for choice in choices:
        # Python counts true as 1, and a choice of 1 is not a yes.
        if choice == value and isinstance(choice, bool) == isinstance(value, bool):
            return choice
    if not isinstance(value, bool) and isinstance(value, (int, float)) and str(value) in choices:
        return str(value)
    if isinstance(value, str) and not exact and _word(value):
        for alike in (str.casefold, _word):
            meant = [c for c in choices if isinstance(c, str) and alike(c) == alike(value)]
            if len(meant) == 1:
                return meant[0]
    raise ArgumentRefused(f"must be one of {', '.join(map(str, choices))}", value)


def _forms(schema: Any) -> List[Any]:
    """Every schema a value may fit: itself, or those of its anyOf or oneOf."""
    if not isinstance(schema, dict):
        return []
    subs = [sub for key in ("anyOf", "oneOf") for sub in schema.get(key) or []]
    if "enum" in schema or not subs:
        return [schema]
    return [form for sub in subs for form in _forms(sub)]


def _any_form(value: Any, forms: List[Any], needed: bool, exact: bool) -> Any:
    """The value as the first form that can hold it takes it. For a property
    that is one of some choices, or else something of another kind."""
    choices, others = [], set()
    for form in forms:
        types = allowed_types(form)
        try:
            return _check(value, form, types, needed, exact)
        except ArgumentRefused:
            choices += [str(c) for c in form.get("enum", ())]
            others |= types if "enum" not in form else set()
    also = _wanted(others)
    raise ArgumentRefused(f"must be one of {', '.join(choices)}" + (f", or {also}" if also else ""),
                          value)


def _check(value: Any, schema: Any, types: Set[str], needed: bool = False,
           exact: bool = False) -> Any:
    """Refuse what the schema cannot hold; return the value to use. The inside
    of an object is not looked at: a property that takes one takes any."""
    if isinstance(value, float) and not math.isfinite(value):
        raise ArgumentRefused("must be a finite number")
    if not types or types >= ANY_JSON:
        return value
    if types == {"boolean"}:
        return _boolean(value)
    if "enum" in schema:
        if isinstance(value, (list, dict)):
            raise ArgumentRefused(f"must be one of {', '.join(map(str, schema['enum']))}", value)
        return _choice(value, schema["enum"], exact)
    forms = _forms(schema)
    if any("enum" in form for form in forms):
        return _any_form(value, forms, needed, exact)
    if isinstance(value, str):
        if "string" in types:
            return _text(value, schema, needed)
        if types & {"integer", "number"}:
            return _number(value, types)
        if "array" in types and value.strip():
            value = [value]                 # one value for a list of one
    elif isinstance(value, bool):
        if "boolean" in types:
            return value
    elif isinstance(value, (int, float)):
        if types & {"integer", "number"}:
            return _number(value, types)
    elif isinstance(value, dict):
        if "object" in types:
            return value
    elif value is None and "null" in types:
        return value
    if isinstance(value, list) and "array" in types:
        items = schema.get("items")
        item_types = allowed_types(items)
        out = []
        for item in value:
            try:
                out.append(_check(item, items, item_types))
            except ArgumentRefused as why:
                raise ArgumentRefused(f"(item {len(out) + 1}) {why.must}", *why.sent) from None
        return out
    raise ArgumentRefused(f"must be {_wanted(types)}", value)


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
        except (ValueError, TypeError):
            parsed = None
        if (undeclared and parsed is not None) \
                or ("array" in types and isinstance(parsed, list)) \
                or ("object" in types and isinstance(parsed, dict)):
            # JSON inside a string is parsed here for the first time, so the
            # check made on the request itself has not seen what it holds.
            half = half_character_in(parsed)
            if half:
                raise ArgumentRefused(f"holds half of an emoji or other character "
                                      f"(at {half}); nothing was run")
            return parsed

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


def coerce_to_schema(args: Dict[str, Any], properties: Dict[str, Any],
                     required: Iterable[str] = ()) -> Dict[str, Any]:
    """Convert and check every top-level argument against its property schema.
    Raises ArgumentRefused naming the argument, what was sent and what is
    accepted. Nothing has run by then."""
    out: Dict[str, Any] = {}
    required = set(required)
    for k, v in (args or {}).items():
        schema = (properties or {}).get(k)
        types = allowed_types(schema)
        private = _is_credential(k, v)
        try:
            taken = v if types >= ANY_JSON else coerce_value(v, types)
            out[k] = _check(taken, schema, types, needed=k in required, exact=k == "action")
        except NeedsExplaining as why:
            about = schema.get("description") if isinstance(schema, dict) else None
            raise ArgumentRefused(f"'{k}' {why.words(private)}"
                                  + (f". {k}: {about}" if about else "")) from None
        except ArgumentRefused as why:
            raise ArgumentRefused(f"'{k}' {why.words(private)}") from None
    return out
