#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    script_map.py
# Description: Which automation runs which script file, and what each script
#              can log and do to a device. The one map behind who_controls,
#              find_automation_references and explain_device_changes.
# Author:      CliveS & Claude Opus 5.6
# Date:        22-12-2026
# Version:     1.0

"""
A script file is tied to an automation in two ways: the automation has a script
step linked to the file, or its own embedded script opens the file and runs it.
Indigo's link can hold the path in lower case, may or may not name a folder
that was searched, and a house may have one script folder or two. All of that is
settled here, once. Only files that are in the script folders count.
"""

import os
from typing import Any, Dict, List, NamedTuple, Optional, Tuple

from ...adapters.indidb import schema
from ...common.script_effects import ScriptReading, read_script
from ...common.script_refs import iter_script_files
from . import detail_renderer

KINDS = ("trigger", "schedule", "action_group")
NOT_RUN_BY = ("no trigger, schedule or action group was found that runs this file; "
              "a plugin (such as a script runner) or another script may")


class Run(NamedTuple):
    """One automation whose step runs a file. path is as the step has it, in
    lower case; opened when its embedded script opens the file; elsewhere when
    the path names a folder that was not searched, and by_name_only when the
    folder could not settle which file it is."""
    kind: str
    id: int
    path: str
    opened: bool
    by_name_only: bool
    elsewhere: bool

    @property
    def doubt(self) -> str:
        """Why it may be another file of the same name, or ""."""
        if not self.by_name_only:
            return ""
        where = "outside the folders searched" if self.elsewhere else "with no folder given"
        return f"the automation runs {self.path}, {where}, so it is matched by file name only"


def steps_of(record: Any) -> List[Any]:
    """The action steps a trigger, schedule or action group record holds."""
    if not isinstance(record, dict):
        return []
    if isinstance(record.get("ActionSteps"), list):
        return record["ActionSteps"]
    inline = record.get("ActionGroup")
    if isinstance(inline, dict) and isinstance(inline.get("ActionSteps"), list):
        return inline["ActionSteps"]
    return []


class ScriptMap:
    """Read once for one answer: the files on disk may change before the next."""

    def __init__(self, store: Any, dirs: List[str]):
        self.store = store
        self.dirs = dirs
        self.unread: List[str] = []
        self.files: Dict[str, str] = dict(iter_script_files(dirs, self.unread))
        self.folders = {os.path.basename(os.path.normpath(d)).lower() for d in dirs}
        self._runs: Optional[Dict[str, List[Run]]] = None
        self._own: List[Tuple[str, int, str]] = []
        # Automations with a script step whose link holds no path that can be read.
        self.unknown_links: List[Tuple[str, int]] = []

    @property
    def runs(self) -> Dict[str, List[Run]]:
        """Script file, as it is listed -> the automations that run it."""
        if self._runs is None:
            self._read_automations()
        return self._runs

    @property
    def embedded(self) -> List[Tuple[str, int, str]]:
        """(kind, id, source) of every script kept in an automation."""
        if self._runs is None:
            self._read_automations()
        return self._own

    def _read_automations(self) -> None:
        self._runs, by_name = {}, {}
        for listed in self.files:
            by_name.setdefault(listed.rsplit("/", 1)[-1].lower(), []).append(listed)
        for kind in KINDS:
            for ident, record in (self.store.get_all_structures(kind) or {}).items():
                for step in steps_of(record):
                    if not (isinstance(step, dict)
                            and step.get("Class") == schema.ACTION_CLASS_SCRIPT):
                        continue
                    linked = bool(step.get("ScriptUseLink"))
                    paths = detail_renderer.files_run_by(step)
                    if linked and not paths:
                        self.unknown_links.append((kind, ident))
                    elif not linked and isinstance(step.get("ScriptSource"), str):
                        self._own.append((kind, ident, step["ScriptSource"]))
                    for path in paths:
                        # Compared without regard to case: Indigo's bookmark can
                        # hold ".../python scripts/hall_on.py" for Hall_On.py.
                        path = os.path.normpath(path).lower()
                        folder = os.path.basename(os.path.dirname(path))
                        for listed in by_name.get(os.path.basename(path), []):
                            run = self._tie(kind, ident, path, folder, listed, not linked)
                            if run and run not in self._runs.setdefault(listed, []):
                                self._runs[listed].append(run)

    def _tie(self, kind: str, ident: int, path: str, folder: str, listed: str,
             opened: bool) -> Optional[Run]:
        """The folder settles which file it is: a runner of Scripts/X.py is not
        a runner of Python Scripts/X.py."""
        own = listed.split("/")[0].lower() if "/" in listed else next(iter(self.folders), "")
        if folder == own:
            return Run(kind, ident, path, opened, False, False)
        if folder in self.folders:
            return None
        return Run(kind, ident, path, opened, True, bool(folder))

    def starts(self, kind: str, ident: int) -> List[Tuple[str, int, List[int]]]:
        """(kind, id, the action groups on the way) of everything that sets
        this automation off: itself, and for an action group what runs it."""
        found: List[Tuple[str, int, List[int]]] = [(kind, ident, [])]
        if kind != "action_group":
            return found
        for parent in self.store.find_references("action_group", ident):
            if parent.get("role") == "executes":
                chain = [c["id"] if isinstance(c, dict) else c
                         for c in parent.get("via_action_groups") or []]
                if not chain or chain[-1] != ident:
                    chain = chain + [ident]
                found.append((parent["entity_type"], parent["id"], chain))
        return found

    def reading(self, listed: str) -> Optional[ScriptReading]:
        """The file, read as Python, or None when it cannot be."""
        text = self.files.get(listed)
        return read_script(text) if text is not None else None
