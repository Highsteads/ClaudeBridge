#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    folders.py
# Description: Which folder an id or a name means, for every tool that puts
#              something in one or takes one away. Each kind of object has
#              folders of its own, so a folder is looked for only among those,
#              and a refusal lists them with their ids.
# Author:      CliveS & Claude Opus 5.6
# Date:        22-12-2026
# Version:     1.0

from typing import Any, Iterable, Optional, Tuple

from . import names
from .text_safety import short_label

_MOST_LISTED = 60


def listing(folders: Iterable[Any], noun: str) -> str:
    """"Device folders: Hall (12), Kitchen (34)." """
    rows = sorted(folders, key=lambda f: names.name_of(f).casefold())
    said = ", ".join(f"{names.name_of(f)} ({names.id_of(f)})" for f in rows[:_MOST_LISTED])
    if len(rows) > _MOST_LISTED:
        said += f" and {len(rows) - _MOST_LISTED} more"
    return f"{noun[:1].upper()}{noun[1:]} folders: {said or 'none'}."


def resolve(collection: Any, value: Any, noun: str, undone: str) -> Tuple[Optional[int], str]:
    """(folder id, "") or (None, why). 0 is the top level. `collection` is
    indigo.devices and the like, `noun` "device", and `undone` what did not
    happen, such as "nothing was moved".

    When the folders cannot be read nothing is done, an id included: Indigo
    creates a variable in a folder that does not exist without a word.
    """
    a = "an" if noun[:1] in "aeiou" else "a"
    wanted = names.whole_id(value)
    if value is None or not str(value).strip():
        return None, (f"folder_id must be {a} {noun} folder's id or name, or 0 for the top "
                      f"level, got {short_label(repr(value))}, so {undone}.")
    if wanted == 0:
        return 0, ""
    try:
        folders = list(collection.folders)
    except Exception as exc:                                       # noqa: BLE001
        return None, (f"The {noun} folders could not be read from Indigo "
                      f"({type(exc).__name__}), so '{short_label(value)}' was not looked up "
                      f"and {undone}.")
    found = names.find_folder(folders, value, f"{noun} folder")
    if found.obj is not None:
        return int(names.id_of(found.obj)), ""
    if found.several:
        return None, f"{found.why}; {undone}."
    return None, (f"Folder {short_label(value)} is not {a} {noun} folder, so {undone}. Use 0 for "
                  f"the top level, or one of these. {listing(folders, noun)}")
