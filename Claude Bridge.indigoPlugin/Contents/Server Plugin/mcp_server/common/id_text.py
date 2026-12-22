#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    id_text.py
# Description: Finds the Indigo ids held in a setting: plain numbers, lists kept
#              as text, JSON text, dictionary keys and %%d:..%% / %%v:..%%
#              substitutions.
# Author:      CliveS & Claude Opus 5.6
# Date:        22-12-2026
# Version:     1.0

"""
One reader for "which objects does this setting name?".

A plugin may keep a device as 123456789, "123456789", "123456789,987654321",
'["123456789"]', '{"device": 123456789}' or as a dictionary's key. The confirm
step, who_controls and find_automation_references all ask the same question of
those settings, so all three ask it here.

Two kinds of answer are kept apart:

  - a loose number of 6 to 12 digits. It says nothing about its kind, so the
    caller checks it against the objects that exist. Shorter numbers are ports,
    delays and percentages far more often than ids, and are left out.
  - an Indigo substitution, %%d:ID:state%% or %%v:ID%%. Indigo replaces it with
    a device's state or a variable's value, so it says which kind of object it
    names, at any size, and that the object is READ, never switched.
"""

import re
from dataclasses import dataclass
from typing import Any, Iterator, List, Optional

MIN_ID = 100000
MAX_ID = 999999999999

# Digits with no digit either side. What else touches the number does not
# matter: "id:123456789", "[123456789]" and "a|123456789" all name it.
# \d rather than [0-9], because a plugin's int() reads any script's digits.
_NUMBER_RE = re.compile(r"(?<!\d)\d{6,12}(?!\d)")

# Exactly the two forms Indigo substitutes. Anything else, such as a device
# with no state or a missing %%, is ordinary text and its number counts.
_SUBSTITUTION_RE = re.compile(r"%%(?:d:([0-9]{1,12}):[\w.\-]+|v:([0-9]{1,12}))%%")


@dataclass(frozen=True)
class IdHit:
    """One id found in a value. `kind` is "device" or "variable" for a
    substitution and None for a loose number. `text` is what matched, never
    the text around it, which may hold a password. `where` is the name of the
    setting that held it, "" when there is none."""
    id: int
    kind: Optional[str]
    text: str
    where: str = ""

    @property
    def substitution(self) -> bool:
        return self.kind is not None


def _in_text(text: str, where: str) -> Iterator[IdHit]:
    for m in _SUBSTITUTION_RE.finditer(text):
        kind = "device" if m.group(1) else "variable"
        yield IdHit(int(m.group(1) or m.group(2)), kind, m.group(0), where)
    # A space keeps the text either side of a substitution apart.
    for m in _NUMBER_RE.finditer(_SUBSTITUTION_RE.sub(" ", text)):
        if int(m.group(0)) >= MIN_ID:
            yield IdHit(int(m.group(0)), None, m.group(0), where)


def hits_in(value: Any, where: str = "") -> Iterator[IdHit]:
    """Every id in a value, at any depth. indigo.Dict and indigo.List are not
    dict and list subclasses, so containers are told by what they can do. An
    error while reading one is not caught: "could not read it" must not pass
    for "it holds no ids"."""
    if value is None or isinstance(value, bool):
        return
    if isinstance(value, float):
        if not value.is_integer():
            return
        value = int(value)
    if isinstance(value, int):
        if MIN_ID <= value <= MAX_ID:
            yield IdHit(int(value), None, str(int(value)), where)
    elif isinstance(value, str):
        yield from _in_text(value, where)
    elif isinstance(value, (bytes, bytearray)):
        yield from _in_text(value.decode("utf-8", errors="replace"), where)
    elif hasattr(value, "keys"):
        for key in value.keys():
            yield from hits_in(key, where)
            yield from hits_in(value[key], str(key))
    elif hasattr(value, "__iter__"):
        for item in value:
            yield from hits_in(item, where)


def ids_in(value: Any) -> List[int]:
    """The ids a setting names as something to act on or watch. One quoted
    only inside a substitution is a read, and is left out."""
    return [hit.id for hit in hits_in(value) if not hit.substitution]


def holds_id(value: Any, entity_id: int, kind: str = "device") -> bool:
    """Does this value hold the id of this device, variable or action group,
    in a substitution or as a number? An id too short to stand out in text
    counts only as the whole of a value or as one entry of a plain list."""
    if any(hit.id == entity_id and hit.kind in (None, kind) for hit in hits_in(value)):
        return True
    return entity_id < MIN_ID and _holds_short_id(value, entity_id)


def _holds_short_id(value: Any, entity_id: int) -> bool:
    if value is None or isinstance(value, bool):
        return False
    if isinstance(value, (int, float)):
        return value == entity_id
    if isinstance(value, str):
        return str(entity_id) in re.split(r"[\s,;]+", value.strip())
    if hasattr(value, "keys"):
        return any(_holds_short_id(value[key], entity_id) for key in value.keys())
    if hasattr(value, "__iter__") and not isinstance(value, (bytes, bytearray)):
        return any(_holds_short_id(item, entity_id) for item in value)
    return False


def typed_id(value: Any) -> Optional[int]:
    """The id in a field that only ever holds one id, at any size, or None
    when nothing is chosen (blank, 0, missing) or it is not a number."""
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    if isinstance(value, str) and value.strip().isascii() and value.strip().isdigit():
        value = int(value.strip())
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        return None
    return int(value)
