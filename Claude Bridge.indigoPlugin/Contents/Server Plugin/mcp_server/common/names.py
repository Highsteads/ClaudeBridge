#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    names.py
# Description: One answer to "which object is this id or name?" for devices,
#              variables, triggers, schedules, action groups and folders. The
#              id first, then the exact name, then one name that matches
#              without case and without spaces at either end. Indigo allows
#              names that differ only in case, so several matches are refused
#              with their ids and never picked from. The confirm step and the
#              tool it guards must both come through here.
# Author:      CliveS & Claude Opus 5.6
# Date:        22-12-2026
# Version:     1.0

import re
from typing import Any, Callable, Iterable, List, NamedTuple, Optional, Tuple

from .refusals import CallerError, FIND_IT
from .text_safety import short_label

_IDS_SHOWN = 5

# No name in a real house comes near this. Comparing a long text with every
# name holds Indigo's web server thread for seconds.
MAX_QUERY = 200


def whole_id(value: Any, *, signed: bool = False) -> Optional[int]:
    """The object id `value` is, or None: an integer, a whole-number float
    (which JSON clients send) or a string of plain digits, with `signed` a
    minus sign in front too. int() and str.isdigit() are too generous: int()
    cuts 12.7 down to 12 and reads true as 1, "+12", "1_2" and digits of other
    alphabets would pass, and a superscript 2 raises. So does a text of some
    thousands of digits; an id has ten at most, so a long one is no id."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value) if value.is_integer() else None
    text = str(value).strip()
    return int(text) if re.fullmatch(r"-?[0-9]{1,15}" if signed else r"[0-9]{1,15}", text) else None


def must_be_id(value: Any, arg: str = "id") -> int:
    """whole_id, or a CallerError that names the argument. true and false are
    refused: they would act as the ids 1 and 0, and 0 is a real folder (the
    top level)."""
    found = whole_id(value) if isinstance(value, (int, float, str)) else None
    if found is None:
        raise CallerError(f"{arg} must be a numeric id, got {short_label(repr(value))}. {FIND_IT}")
    return found


def too_long(text: Any) -> str:
    """Why a text is too long to look up as a name, or ""."""
    if len(str(text)) <= MAX_QUERY:
        return ""
    return (f"That is {len(str(text))} characters long; a name or a search can be at most "
            f"{MAX_QUERY}. Give a name or a few words from it.")


def name_of(item: Any) -> str:
    """The name of an Indigo object, or of a row (a dict) read from one."""
    value = item.get("name") if isinstance(item, dict) else item.name
    return "" if value is None else str(value)


def id_of(item: Any) -> Any:
    return item.get("id") if isinstance(item, dict) else item.id


def objects_of(collection: Any) -> List[Any]:
    """Every object of an Indigo collection, whether iterating it gives
    objects or ids. A plain list of objects or rows is returned as it is."""
    return [collection[item] if isinstance(item, int) else item for item in collection]


def called(items: Iterable[Any], name: Any,
           key: Callable[[Any], str] = name_of) -> List[Any]:
    """The items called `name`: the exact ones if there are any, else those
    that match without case and without spaces at either end."""
    named = [(key(item), item) for item in items]
    wanted = str(name)
    exact = [item for text, item in named if text == wanted]
    if exact:
        return exact
    loose = wanted.strip().casefold()
    return [item for text, item in named if loose and text.strip().casefold() == loose]


def shared_name(items: List[Any], name: Any, noun: str) -> str:
    """Why a name several objects share is refused."""
    ids = ", ".join(str(id_of(item)) for item in items[:_IDS_SHOWN])
    more = f" and {len(items) - _IDS_SHOWN} more" if len(items) > _IDS_SHOWN else ""
    return (f"{len(items)} {noun}s are called '{str(name).strip()}' ({ids}{more}); give the "
            f"id of the one you mean")


class Found(NamedTuple):
    """`obj` is the object, or None with `why` it was not found. `several` is
    True when the name was refused because more than one object has it."""
    obj: Any
    why: str = ""
    several: bool = False


def _find(value: Any, noun: str, by_id: Callable[[int], Any],
          items: Callable[[], List[Any]], hint: str = "") -> Found:
    article = "an" if noun[:1] in "aeiou" else "a"
    if value is None or isinstance(value, bool) or not str(value).strip():
        return Found(None, f"{article} {noun} id or its exact name is required")
    wanted = whole_id(value)
    if isinstance(value, float):
        if wanted is None:
            return Found(None, f"{article} {noun} id must be a whole number, got {value!r}")
        value = wanted
    text = str(value).strip()
    if wanted is not None:
        item = by_id(wanted)
        if item is not None:
            return Found(item)
    hits = called(items(), value)
    if len(hits) == 1:
        return Found(hits[0])
    if hits:
        return Found(None, shared_name(hits, value, noun), True)
    if wanted is not None:
        return Found(None, f"No {noun} has id {text}, and none is called that{hint}")
    return Found(None, f"No {noun} is called '{text}'. Give its id or its exact name.")


def find(collection: Any, value: Any, noun: str) -> Found:
    """The one object of an Indigo collection (indigo.devices and so on) that
    `value` means. The only forms taken: an integer (or a whole-number float,
    which JSON clients send), a string of ASCII digits, and a name. A number
    that is no object's id is tried as a name, since a name made of digits
    ("2025") arrives as a number. "+12", "1_2" and the like are names, and
    match nothing unless something is called that. A read that fails raises:
    it is never answered as "there is none"."""
    return _find(value, noun,
                 lambda oid: collection[oid] if oid in collection else None,
                 lambda: objects_of(collection), hint=f". {FIND_IT}")


def find_folder(folders: Iterable[Any], value: Any, noun: str) -> Found:
    """The same for a folder. `folders` is indigo.devices.folders and the
    like, or a list of {id, name} rows read from one."""
    items = list(folders)
    return _find(value, noun,
                 lambda fid: next((f for f in items if id_of(f) == fid), None),
                 lambda: items)


def resolve(collection: Any, value: Any, noun: str) -> Tuple[Any, str]:
    """find() as (object, "") or (None, why)."""
    found = find(collection, value, noun)
    return found.obj, found.why
