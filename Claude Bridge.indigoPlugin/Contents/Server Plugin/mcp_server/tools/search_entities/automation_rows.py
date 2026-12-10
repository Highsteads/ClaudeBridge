#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    automation_rows.py
# Description: Triggers, schedules and control pages as short rows for
#              search_entities, read from Indigo at the moment of the search.
#              They are not kept in the entity index: the plugin is not told
#              when one of them is renamed, so a stored copy could be stale.
#              Only names, descriptions, folders and on/off are read; no
#              plugin props, so nothing here can carry a credential.
# Author:      CliveS & Claude Opus 5.5
# Date:        10-12-2026
# Version:     1.0

from typing import Any, Callable, Dict, List, Tuple

try:
    import indigo
except ImportError:          # the test suite installs a stub
    indigo = None

# Entity-index keys of the kinds read here.
LIVE_KINDS = ("triggers", "schedules", "control_pages")


def _text(value: Any) -> str:
    return "" if value is None else str(value)


def _trigger_row(t: Any) -> Dict[str, Any]:
    return {"id": t.id, "name": _text(t.name),
            "description": _text(getattr(t, "description", "")),
            "folderId": getattr(t, "folderId", 0),
            "enabled": getattr(t, "enabled", None),
            "trigger_type": type(t).__name__,
            "pluginId": _text(getattr(t, "pluginId", "")) or None,
            "pluginTypeId": _text(getattr(t, "pluginTypeId", "")) or None}


def _schedule_row(s: Any) -> Dict[str, Any]:
    try:
        nxt = s.nextExecution
        nxt = str(nxt) if nxt else None
    except AttributeError:
        nxt = None
    return {"id": s.id, "name": _text(s.name),
            "description": _text(getattr(s, "description", "")),
            "folderId": getattr(s, "folderId", 0),
            "enabled": getattr(s, "enabled", None),
            "next_execution": nxt}


def _page_row(p: Any) -> Dict[str, Any]:
    return {"id": p.id, "name": _text(p.name),
            "description": _text(getattr(p, "description", "")),
            "folderId": getattr(p, "folderId", 0)}


_READERS: Dict[str, Tuple[str, Callable[[Any], Dict[str, Any]]]] = {
    "triggers":      ("triggers", _trigger_row),
    "schedules":     ("schedules", _schedule_row),
    "control_pages": ("controlPages", _page_row),
}


def read_live(kinds: List[str]) -> Tuple[Dict[str, List[Dict[str, Any]]], List[str]]:
    """({kind: rows}, [kinds that could not be read]) for those of `kinds`
    that are read here. A collection that cannot be read is named, never
    answered as empty: 'nothing matched' would then be untrue."""
    rows: Dict[str, List[Dict[str, Any]]] = {}
    unreadable: List[str] = []
    for kind in kinds:
        if kind not in _READERS:
            continue
        attr, build = _READERS[kind]
        try:
            collection = getattr(indigo, attr)
            # Indigo's collections yield objects; a plain mapping yields ids.
            rows[kind] = [build(collection[obj] if isinstance(obj, int) else obj)
                          for obj in collection]
        except Exception:
            unreadable.append(kind)
            rows[kind] = []
    return rows, unreadable
