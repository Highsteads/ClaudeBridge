#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    history_masking.py
# Description: Hides credentials in what device_history and variable_history
#              answer, whichever database the values were read from.
# Author:      CliveS & Claude Opus 5.6
# Date:        22-12-2026
# Version:     1.0

"""
The SQL Logger keeps every state of a device, a HomeKit bridge's setup code and
a weather station's pass key among them, so a state hidden in a device reply
could be read back from its history. Here a finished reply is masked by the
rule device states follow (device_props.is_secret_state_name): a column with a
credential's name loses its values and is named in masked_columns, a column
that counts tokens is kept, and a login inside any other text is masked.

The reply is masked as a whole, not in each query, so that the SQLite and the
PostgreSQL readers cannot come to differ.
"""

from typing import Any, Dict, Iterable, List

from ...common.device_props import (MASK, is_secret_state_name, is_token_count, mask_tree)

_CELL_VALUES = ("last", "min", "max", "mean")


def _is_hidden(name: Any, values: Iterable[Any]) -> bool:
    """Whether a column's values are to be hidden: its name is a credential's
    and what it holds is not all counts of tokens."""
    held = [v for v in values if v is not None and v != ""]
    return is_secret_state_name(name) and bool(held) \
        and not all(is_token_count(name, v) for v in held)


def _shown(value: Any, hidden: bool) -> Any:
    if value is None or value == "":
        return value
    return MASK if hidden else mask_tree(value, is_secret=is_secret_state_name)


def _mask_cells(cells: List[Dict[str, Any]], hidden: bool) -> None:
    for cell in cells:
        for key in _CELL_VALUES:
            if key in cell:
                cell[key] = _shown(cell[key], hidden)


def _note_masked(reply: Dict[str, Any], names: List[str]) -> None:
    if names:
        reply["masked_columns"] = names
        reply["masked_note"] = (f"The values of {', '.join(names)} are hidden, because the name "
                                f"reads as a credential.")


def mask_device_history(reply: Any) -> Any:
    """A device_history reply (rows, summary or buckets) with credentials
    masked, in place. A refusal comes back as it is."""
    if not isinstance(reply, dict) or not reply.get("success"):
        return reply
    masked: List[str] = []
    if "rows" in reply:
        rows = reply["rows"]
        for name in [c for c in reply.get("columns") or [] if c not in ("id", "ts")]:
            hidden = _is_hidden(name, (row.get(name) for row in rows))
            if hidden:
                masked.append(name)
            for row in rows:
                if name in row:
                    row[name] = _shown(row[name], hidden)
    elif isinstance(reply.get("columns"), dict):
        for name, about in reply["columns"].items():
            cells = [b["values"].get(name) for b in reply["buckets"]] \
                if "buckets" in reply else [about]
            cells = [c for c in cells if c]
            hidden = _is_hidden(name, (c.get(k) for c in cells for k in ("last", "min", "max")))
            if hidden:
                masked.append(name)
            _mask_cells(cells, hidden)
    _note_masked(reply, masked)
    return reply


def mask_variable_history(reply: Any, name: Any) -> Any:
    """A variable_history reply with credentials masked, in place, judged by
    the variable's name (None when it has been deleted: then only a login
    inside a value can be seen)."""
    if not isinstance(reply, dict) or not reply.get("success"):
        return reply
    before = reply.get("value_before") or {}
    entries = [e for e in [before, *(reply.get("rows") or []), *(reply.get("values") or [])] if e]
    hidden = _is_hidden(name, (e.get("value") for e in entries))
    was = before.get("value")
    for entry in entries:
        entry["value"] = _shown(entry.get("value"), hidden)
    if before and isinstance(reply.get("note"), str):
        # "the value has been '...' since": the sentence repeats it.
        reply["note"] = reply["note"].replace(repr(was), repr(before["value"]))
    if hidden:
        reply.pop("numeric", None)
        reply["masked"] = True
        reply["masked_note"] = (f"The values of {name} are hidden, because the name reads as a "
                                f"credential.")
    return reply
