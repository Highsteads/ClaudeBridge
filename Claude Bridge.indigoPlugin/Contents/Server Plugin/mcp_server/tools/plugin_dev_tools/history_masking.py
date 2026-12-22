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
could be read back from its history. Here what was read is masked by the rule
device states follow (device_props.is_secret_state_name): a column with a
credential's name loses its values and is named in masked_columns, a column
that counts tokens is kept, and a login inside any other text is masked. A
variable's history follows the rule for variables (device_props.hides_variable).

A value can leave in a row, in a figure, as the value from before the window,
or inside a note that says what a state has held. So a device's values are
masked in the functions that put each reply together, before any of those is
made from them. Both databases share those functions, so the two cannot come
to differ.

The SQL Logger writes a state's name in lower case, which loses where one word
ends and the next begins: lastUserPinUsed says it is a PIN, lastuserpinused
does not. So a column is judged by the name the device gives the state as well
(state_names), and by a stricter reading of its own where there is none.
"""

import re
from itertools import chain
from typing import Any, Dict, Iterable, List, Optional, Tuple

from ...common.device_props import (MASK, hides_variable, holds_a_code, is_secret_state_name,
                                    is_token_count, names_a_code,
                                    mask_text, mask_tree)

Row = Dict[str, Any]
Held = Dict[str, Tuple[Any, Any]]
# A PIN inside a name in lower case, for a state the device no longer has.
_PIN_INSIDE = re.compile(r"(?:user|door|lock|keypad|alarm|gate|garage|access|entry|security|disarm)"
                         r"pins?(?!count)")


# And a code inside one ("lastusercode"), hidden when it holds one.
_CODE_INSIDE = re.compile(r"(?:user|lock|keypad|door|gate|garage|alarm|access|entry|arm|bypass"
                          r"|duress|security|master|guest)codes?(?!count)")


def state_names(device: Any) -> Dict[str, str]:
    """{history column: the state's own name} for a device, or {} for one that
    is gone. "doorState.open" is stored as doorstate_open."""
    try:
        return {str(name).lower().replace(".", "_"): str(name) for name in device.states.keys()}
    except Exception:
        return {}


def is_secret_column(column: Any, own_names: Optional[Dict[str, str]] = None) -> bool:
    """Whether a history column holds a credential, by its name and by the
    name its device gives that state."""
    own = (own_names or {}).get(str(column or "").lower())
    if is_secret_state_name(column) or (own is not None and is_secret_state_name(own)):
        return True
    return own is None and bool(_PIN_INSIDE.search(str(column or "")))


def may_hold_a_code(column: Any, own_names: Optional[Dict[str, str]] = None) -> bool:
    """Whether a column that is not a credential's by its name alone is about
    the code of a door, a lock or an alarm: hidden when it holds one."""
    own = (own_names or {}).get(str(column or "").lower())
    return names_a_code(column) or (names_a_code(own) if own is not None
                                    else bool(_CODE_INSIDE.search(str(column or ""))))


def _is_hidden(name: Any, values: Iterable[Any],
               own_names: Optional[Dict[str, str]] = None) -> bool:
    """Whether a column's values are to be hidden: its name is a credential's
    and what it holds is not all counts of tokens, or it holds the code of a
    door, a lock or an alarm. The name is asked first, since there can be a
    great many values."""
    if not is_secret_column(name, own_names):
        return may_hold_a_code(name, own_names) and any(holds_a_code(v) for v in values)
    held = [v for v in values if v is not None and v != ""]
    return bool(held) and not all(is_token_count(name, v) for v in held)


def _shown(value: Any, hidden: bool) -> Any:
    if value is None or value == "":
        return value
    if hidden:
        return MASK
    if isinstance(value, str):       # what mask_tree does with one, in half the time
        return mask_text(value, is_secret_state_name)
    return mask_tree(value, is_secret=is_secret_state_name)


def mask_read(names: Iterable[str], rows: List[Row], carried: Optional[Held] = None,
              last_row: Optional[Row] = None, own_names: Optional[Dict[str, str]] = None
              ) -> Tuple[List[Row], Optional[Held], Optional[Row], List[str]]:
    """What was read for these columns, with its credentials masked: (rows,
    carried, last_row, the names of the columns hidden). rows and last_row are
    {column: value}; carried is {column: (time, value)}, what each column held
    before the window; own_names is state_names() of the device."""
    every = [*rows, last_row] if last_row else rows
    before = {name: held[1] for name, held in (carried or {}).items()}
    hidden = [name for name in names if name not in ("id", "ts")
              and _is_hidden(name, chain((row.get(name) for row in every),
                                         [before.get(name)]), own_names)]

    def masked(row: Row) -> Row:
        return {name: _shown(value, name in hidden) for name, value in row.items()}
    return ([masked(row) for row in rows],
            carried and {name: (when, _shown(value, name in hidden))
                         for name, (when, value) in carried.items()},
            last_row and masked(last_row), hidden)


def note_hidden(reply: Dict[str, Any], names: List[str]) -> Dict[str, Any]:
    """The reply, saying which columns had their values hidden."""
    if names:
        reply["masked_columns"] = names
        reply["masked_note"] = (f"The values of {', '.join(names)} are hidden, because the name "
                                f"reads as a credential.")
    return reply


def note_columns_to_be_hidden(reply: Dict[str, Any], columns: Iterable[Any],
                              own_names: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
    """Say in a list of (name, kind) columns which will come back hidden, by
    the names mask_read hides them for. A column that counts tokens is hidden
    only when it turns out to hold something else, which text can."""
    columns = list(columns)
    named = [(name, kind) for name, kind in columns if is_secret_column(name, own_names)]
    codes = [name for name, kind in columns if (name, kind) not in named
             and may_hold_a_code(name, own_names)]
    sure = [name for name, _ in named if not is_token_count(name, 1)]
    doubtful = [name for name, kind in named if name not in sure and kind == "text"]
    said = []
    if sure:
        reply["masked_columns"] = sure
        said.append(f"The values of {', '.join(sure)} will be hidden, because the name reads as "
                    f"a credential.")
    if doubtful:
        said.append(f"Those of {', '.join(doubtful)} will be shown only while they are counts.")
    if codes:
        said.append(f"Those of {', '.join(codes)} will be hidden if one of them is a code of "
                    f"four digits or more.")
    if said:
        reply["masked_note"] = " ".join(said)
    return reply


def mask_variable_history(reply: Any, name: Any) -> Any:
    """A variable_history reply with credentials masked, in place, judged by
    the variable's name (None when it has been deleted: then only a login
    inside a value can be seen)."""
    if not isinstance(reply, dict) or not reply.get("success"):
        return reply
    before = reply.get("value_before") or {}
    entries = [e for e in [before, *(reply.get("rows") or []), *(reply.get("values") or [])] if e]
    # A variable with nothing on record is given with the value it has now.
    now = reply.get("current_value")
    hidden = any(hides_variable(name, value) for value in
                 [now, *(e.get("value") for e in entries)])
    was = before.get("value")
    for entry in entries:
        entry["value"] = _shown(entry.get("value"), hidden)
    if now is not None:
        reply["current_value"] = _shown(now, hidden)
    if before and isinstance(reply.get("note"), str):
        # "the value has been '...' since": the sentence repeats it.
        reply["note"] = reply["note"].replace(repr(was), repr(before["value"]))
    if hidden:
        reply.pop("numeric", None)
        reply["masked"] = True
        reply["masked_note"] = (f"The values of {name} are hidden, because the name reads as a "
                                f"credential. A key with admin can read its value now with "
                                f"get_variable_by_id.")
    return reply
