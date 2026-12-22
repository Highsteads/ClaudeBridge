#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    history_fit.py
# Description: Keep a history reply to a size a client will show. A reply that
#              is too long loses its oldest rows or buckets, says so in "cut"
#              at the very top, and says what to ask for instead. The one place
#              for device_history and variable_history, in every mode.
# Author:      CliveS & Claude Opus 5.6
# Date:        22-12-2026
# Version:     1.0

import json
from typing import Any, Dict, List, Tuple

from ...common.json_encoder import IndigoJSONEncoder
from .history_window import older_rows_advice

MAX_CHARS = 40_000           # of compact JSON
_ROOM_FOR_NOTE = 700         # kept back for the "cut" text itself
_LONG_TEXT = 1_000           # one value's text, cut before any row is dropped


def size(value: Any) -> int:
    """Characters of compact JSON, as the reply is sent."""
    return len(json.dumps(value, cls=IndigoJSONEncoder, separators=(",", ":")))


def fit(reply: Dict[str, Any], max_chars: int = MAX_CHARS) -> Dict[str, Any]:
    """The reply itself when it is short enough, else a shorter one."""
    if not isinstance(reply, dict) or not reply.get("success") or size(reply) <= max_chars:
        return reply
    reply = dict(reply)
    said: List[str] = []
    room = max_chars - _ROOM_FOR_NOTE
    # Long values first (a state that holds a whole page of text), so that a
    # few of them do not cost the reply its other rows.
    reply, shortened = _shorten(reply, _LONG_TEXT)
    if shortened:
        said.append(f"Values longer than {_LONG_TEXT:,} characters are cut short.")
    if size(reply) <= room:
        pass
    elif reply.get("rows"):
        said.append(_cut_rows(reply, room))
    elif reply.get("bucket_minutes") and isinstance(reply.get("columns"), dict):
        said.append(_cut_buckets(reply, room))
    if size(reply) > room:       # very many columns
        said.append(_cut_columns(reply, room))
    reply["truncated"] = True
    return {"cut": " ".join(["This reply was too long to send whole."]
                            + [text for text in said if text]), **reply}


def _row_time(row: Any) -> Any:
    return row.get("ts") if isinstance(row, dict) else (row[0] if row else None)


def _cut_rows(reply: Dict[str, Any], room: int) -> str:
    """Drop the oldest rows (they come newest first), never the newest one."""
    rows = reply["rows"]
    left = room - size({**reply, "rows": []})
    kept = 0
    for row in rows:
        left -= size(row) + 1
        if left < 0:
            break
        kept += 1
    kept = max(1, kept)
    if kept == len(rows):
        return ""
    reply["rows"] = rows[:kept]
    reply["row_count"] = kept
    reply["ts_oldest"] = _row_time(rows[kept - 1])
    reply.pop("note", None)      # it described the rows before the cut
    others = "name fewer columns, or use summary or bucket_minutes" if "device_id" in reply \
        else "use summary"
    return (f"It gives the newest {kept} of {len(rows)} rows read, back to "
            f"{reply['ts_oldest']}. "
            + older_rows_advice(_row_time(rows[0]), reply["ts_oldest"], _row_time(rows[kept]),
                                others))


def _cut_buckets(reply: Dict[str, Any], room: int) -> str:
    """Drop the oldest buckets, the same ones from every column."""
    columns = {name: dict(entry) for name, entry in reply["columns"].items()}
    weight: Dict[str, int] = {}
    for entry in columns.values():
        for row in entry.get("rows") or []:
            weight[row[0]] = weight.get(row[0], 0) + size(row) + 1
    bare = {name: {k: v for k, v in entry.items() if k != "rows"}
            for name, entry in columns.items()}
    left = room - size({**reply, "columns": bare}) - 10 * len(columns)
    starts = sorted(weight)
    first = len(starts)
    while first > 0 and left - weight[starts[first - 1]] >= 0:
        first -= 1
        left -= weight[starts[first]]
    first = min(first, max(0, len(starts) - 1))
    if first == 0:
        return ""
    since = starts[first]
    for entry in columns.values():
        if "rows" in entry:
            entry["rows"] = [row for row in entry["rows"] if row[0] >= since]
    reply["columns"] = columns
    return (f"It leaves out the {first} oldest of {len(starts)} buckets and starts at {since}. "
            f"For those ask again with before='{since}', name fewer columns, or use a larger "
            f"bucket_minutes.")


def _shorten(value: Any, most: int) -> Tuple[Any, bool]:
    if isinstance(value, str):
        if len(value) <= most:
            return value, False
        return f"{value[:most]}... ({len(value):,} characters in all)", True
    if isinstance(value, dict):
        pairs = [(k, _shorten(v, most)) for k, v in value.items()]
        return {k: v for k, (v, _) in pairs}, any(hit for _, (_, hit) in pairs)
    if isinstance(value, (list, tuple)):
        items = [_shorten(v, most) for v in value]
        return [v for v, _ in items], any(hit for _, hit in items)
    return value, False


def _only(names: List[str], value: Any) -> Any:
    """A row, or the values before the window, for these columns only."""
    if isinstance(value, dict):
        return {k: v for k, v in value.items() if k in names}
    return value[:len(names)] if isinstance(value, list) else value


def _cut_columns(reply: Dict[str, Any], room: int) -> str:
    """Drop columns from the end: a summary lists its busiest first."""
    said = []
    if reply.get("rows") and isinstance(reply.get("columns"), list):
        whole = dict(reply)
        names = list(reply["columns"])
        while len(names) > 1 and size(reply) > room:
            names = names[:max(1, len(names) * 3 // 4)]
            reply["columns"] = names
            reply["rows"] = [_only(names, row) for row in whole["rows"]]
            for key in ("value_before", "last_row_before"):
                if key in whole:
                    reply[key] = _only(names, whole[key])
        said.append(f"It gives the first {len(names)} of {len(whole['columns'])} columns.")
    for key in ("columns", "last_row_before", "value_before", "old_copies", "never_written",
                "values"):
        listed = reply.get(key)
        if not isinstance(listed, (dict, list)) or size(reply) <= room:
            continue
        items = list(listed.items()) if isinstance(listed, dict) else list(listed)
        total = len(items)
        while len(items) > 1 and size(reply) > room:
            items = items[:max(1, len(items) * 3 // 4)]
            reply[key] = dict(items) if isinstance(listed, dict) else items
        if len(items) < total:
            said.append(f"{key} gives {len(items)} of {total}.")
    return " ".join(said) + (" Name the columns you want." if said and "device_id" in reply
                             else "")
