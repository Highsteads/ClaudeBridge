#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    walk.py
# Description: One way to read a whole Indigo collection. An object that cannot
#              be read is skipped and counted, and a walk that breaks off
#              raises, so a short list is never handed on as the whole house.
# Author:      CliveS & Claude Opus 5.6
# Date:        22-12-2026
# Version:     1.0

import logging
from typing import Any, Callable, Dict, Iterable, List, Optional

from .text_safety import fault_text

# Failures already logged, so one object that can never be read does not
# write a line at every rebuild of the search index.
_said = set()
_MOST_NAMED = 5         # ids in that line


class ReadFailed(RuntimeError):
    """Indigo lists the object, or may, and it could not be read. Not the same
    as an object that is not there, which reads as None."""


class Rows(list):
    """A list that also knows how many objects could not be read into it."""

    def __init__(self, rows: Iterable[Any] = (), unreadable: int = 0):
        super().__init__(rows)
        self.unreadable = unreadable


def unreadable_in(*lists: Any) -> int:
    """How many objects are missing from these lists; 0 for a plain list."""
    return sum(getattr(rows, "unreadable", 0) for rows in lists)


def walk(collection: Any, read: Optional[Callable[[Any], Any]] = None, what: str = "object",
         logger: Optional[logging.Logger] = None) -> Rows:
    """Every object of an Indigo collection, or read(object) for each.

    Iterating gives the objects themselves, so nothing is fetched twice and an
    object deleted meanwhile is simply not there. (A mapping of ids, as the
    tests use, is looked up.) If the iteration itself raises, so does this.
    """
    rows = Rows()
    ids, why = [], None
    for item in collection:
        try:
            obj = collection[item] if isinstance(item, int) else item
            rows.append(obj if read is None else read(obj))
        except Exception as exc:                                   # noqa: BLE001
            if _gone(collection, item):
                continue                    # deleted while it was being read
            rows.unreadable += 1
            ids.append(_id_of(item))
            why = why or f"{type(exc).__name__}: {fault_text(exc)}"
    which = ", ".join(map(str, ids[:_MOST_NAMED])) + (" ..." if len(ids) > _MOST_NAMED else "")
    if rows.unreadable and logger is not None and (what, which, why) not in _said:
        if len(_said) > 200:
            _said.clear()
        _said.add((what, which, why))
        logger.warning(f"{count_of(rows.unreadable, what)} could not be read and "
                       f"{'is' if rows.unreadable == 1 else 'are'} left out: {which} ({why})")
    return rows


def _id_of(item: Any) -> Any:
    """The id of what a walk met, for the log and for looking it up again."""
    if isinstance(item, int):
        return item
    try:
        return item.id
    except Exception:                                              # noqa: BLE001
        return "one without an id"


def _gone(collection: Any, item: Any) -> bool:
    """Whether what could not be read is no longer in the collection."""
    try:
        return _id_of(item) not in collection
    except Exception:                                              # noqa: BLE001
        return False


def having(*attributes: str) -> Callable[[Any], Any]:
    """A `read` for walk() that gives the object itself, once these can be read
    from it: one whose name or id raises is counted, and does not end the
    reply half-way through."""
    def read(obj: Any) -> Any:
        for attribute in attributes:
            getattr(obj, attribute)
        return obj
    return read


def count_of(number: int, noun: str) -> str:
    return f"{number} {noun}{'' if number == 1 else 's'}"


def note_unreadable(reply: Dict[str, Any], number: int, noun: str) -> Dict[str, Any]:
    """Say in a reply that `number` objects are missing from it. A reply that
    says so is never cached (mcp_handler._storable)."""
    if number:
        reply["unreadable"] = number
        reply["unreadable_note"] = (
            f"{count_of(number, noun)} could not be read, so this list is not complete: "
            f"one that is not here may still exist.")
    return reply


def read_counts(**collections: List[Any]) -> Dict[str, int]:
    """{kind: how many could not be read} for the kinds that have any."""
    return {kind: unreadable_in(rows) for kind, rows in collections.items()
            if unreadable_in(rows)}


def note_counts(reply: Dict[str, Any], **collections: List[Any]) -> Dict[str, Any]:
    """note_unreadable for a reply that counts several kinds of object."""
    counts = read_counts(**collections)
    if counts:
        reply["unreadable"] = counts
        reply["unreadable_note"] = (
            "Some objects could not be read and are in none of these counts and lists: "
            + ", ".join(f"{n} of the {kind.replace('_', ' ')}" for kind, n in counts.items())
            + ".")
    return reply
