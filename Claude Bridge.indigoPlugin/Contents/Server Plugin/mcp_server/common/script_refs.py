#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    script_refs.py
# Description: Single owner of the Indigo script-folder scan used by every
#              reverse-dependency tool (dependency_map, audit_variables,
#              find_automation_references).
# Author:      CliveS & Claude Opus 5
# Date:        26-08-2026
# Version:     1.0

"""
Scan the Indigo script folders for references to an entity.

getDependencies() is the authoritative reverse-dependency API, but it covers
only triggers, schedules, action groups, control pages, devices and variables.
A Python script that drives a device is invisible to it, and so is a plugin
that hard-codes the ID in its own source.

This module owns the script half of that answer. It lives in common/ rather
than in one tool package because three separate tools need the same scan, and
the last time a folder list was duplicated per-tool one copy silently returned
a single folder — which made audit_variables report the whole estate as
unreferenced.
"""

import ast
import os
import re
import warnings
from collections import Counter
from typing import Any, Dict, Iterable, Iterator, List, Optional, Sequence, Set, Tuple, Union

try:
    import indigo
except ImportError:  # pragma: no cover - exercised only outside Indigo
    indigo = None


# An Indigo entity ID is 6-12 digits: most have eight or more, a few have
# seven. Anchored on word boundaries so a longer number containing this one
# does not match.
_ID_DIGITS = re.compile(r"\b(\d{6,12})\b")
_ID_MIN, _ID_MAX = 10 ** 5, 10 ** 12 - 1


def scripts_dirs() -> List[str]:
    """
    Return EVERY existing Indigo script folder.

    Both sibling folders can hold automation that references entity IDs:
      - <PA base>/Scripts        — scripts called directly by schedules/triggers
      - <PA base>/Python Scripts — the main automation-logic folder (the bulk)

    They sit at the Perceptive Automation ROOT, one level above the versioned
    install folder, so they survive an Indigo upgrade.
    """
    if indigo is None:
        return []
    pa_base = os.path.dirname(indigo.server.getInstallFolderPath())
    candidates = [
        os.path.join(pa_base, "Scripts"),
        os.path.join(pa_base, "Python Scripts"),
    ]
    return [d for d in candidates if os.path.isdir(d)]


def iter_script_files(script_dirs, unreadable: Optional[List[str]] = None
                      ) -> Iterator[Tuple[str, str]]:
    """
    Yield (display_name, content) for every .py file across the given folders.

    The display name carries the folder prefix when more than one folder is in
    play, so a caller can tell two same-named scripts apart. open() forces
    UTF-8 (Indigo's embedded Python defaults to ASCII) and tolerates the odd
    bad byte rather than aborting the whole scan on one file. The deployed
    MCP proxy is never opened. A file that cannot be read is added to
    `unreadable`, so a caller can say its answer leaves that script out.
    """
    # The deployed MCP proxy holds a live access key. Every reader of the
    # script folders skips it by the one rule the script tools use, so no
    # later caller that shows a line of context can hand the key out (162).
    from ..tools.script_tools.script_tools_handler import is_protected_script
    if isinstance(script_dirs, str):
        script_dirs = [script_dirs]
    present = [d for d in script_dirs if os.path.isdir(d)]
    multi = len(present) > 1
    for d in present:
        folder = os.path.basename(d)
        for entry in sorted(os.scandir(d), key=lambda e: e.name.lower()):
            if not entry.name.endswith(".py") or not entry.is_file():
                continue
            if is_protected_script(entry.path):
                continue
            name = f"{folder}/{entry.name}" if multi else entry.name
            try:
                with open(entry.path, "r", encoding="utf-8", errors="replace") as fh:
                    yield name, fh.read()
            except OSError:
                if unreadable is not None:
                    unreadable.append(name)


def scan_scripts_for_ids(script_dirs) -> Dict[int, List[str]]:
    """
    Bulk scan: {numeric_id: [script_name, ...]} for every 6-12 digit number,
    whatever it is for. Right for asking whether an id is used anywhere; to
    ask which ids a script names, use ids_in_script.
    For a single entity, find_script_references is cheaper to read and carries
    line numbers.
    """
    id_map: Dict[int, List[str]] = {}
    for name, content in iter_script_files(script_dirs):
        for match in _ID_DIGITS.findall(content):
            iid = int(match)
            id_map.setdefault(iid, [])
            if name not in id_map[iid]:
                id_map[iid].append(name)
    return id_map


def quoted_name_re(entity_name: str) -> re.Pattern:
    """Match the name only inside a quoted string.

    An unquoted match would fire on any prose mentioning the device in a
    comment. Requiring quotes does not make a name match certain — a quoted
    "TV" can still appear in unrelated text — which is why every name match is
    reported with matched_by='name' for the caller to judge.
    """
    # A quote or a backslash in the name may have a backslash before it.
    escaped = "".join((r"\\?" if ch in "\"'\\" else "") + re.escape(ch)
                      for ch in entity_name)
    return re.compile(rf"""["']{escaped}["']""")


def find_script_references(
    entity_id: int,
    entity_name: Optional[str] = None,
    script_dirs: Optional[Sequence[str]] = None,
    unreadable: Optional[List[str]] = None,
    files: Optional[Iterable[Tuple[str, str]]] = None,
) -> List[Dict[str, object]]:
    """
    Find every script referencing one entity, by numeric ID and by quoted name.

    Returns one entry per script:
        {"script": "Python Scripts/Kitchen_Lights_Off.py",
         "lines": [64],
         "matched_by": ["id"]}

    Line numbers are 1-indexed. A script matching both ways reports both in
    matched_by with the line numbers merged. A script that could not be read is
    added to `unreadable`: unread_note says what that means for the answer.
    `files` are (name, content) pairs already read, in place of the folders.
    """
    if files is None:
        files = iter_script_files(scripts_dirs() if script_dirs is None else script_dirs,
                                  unreadable)

    id_pattern = re.compile(rf"\b{entity_id}\b")
    name_pattern = quoted_name_re(entity_name) if entity_name else None

    found: List[Dict[str, object]] = []
    for name, content in files:
        lines: Dict[int, None] = {}
        matched_by: List[str] = []
        for lineno, line in enumerate(content.splitlines(), start=1):
            if id_pattern.search(line):
                lines[lineno] = None
                if "id" not in matched_by:
                    matched_by.append("id")
            elif name_pattern is not None and name_pattern.search(line):
                lines[lineno] = None
                if "name" not in matched_by:
                    matched_by.append("name")
        if matched_by:
            found.append({
                "script":     name,
                "lines":      sorted(lines),
                "matched_by": matched_by,
            })
    return found


def unread_note(unreadable: Sequence[str]) -> str:
    """What a search for references must say about scripts it could not read."""
    names = ", ".join(unreadable[:10]) + (" and others" if len(unreadable) > 10 else "")
    count = "1 script" if len(unreadable) == 1 else f"{len(unreadable)} scripts"
    return f"{count} could not be read, so whether it is used there is not known: {names}."


# ── Which numbers in a script are ids ────────────────────────────────────────

# Indigo's collections and command namespaces: a number that indexes the first
# or is the first argument of a call on the second is an id.
_COLLECTIONS = frozenset({"devices", "variables", "triggers", "schedules", "actionGroups",
                          "controlPages"})
_COMMANDS = frozenset({"device", "variable", "trigger", "schedule", "actionGroup",
                       "controlPage", "dimmer", "relay", "sensor", "thermostat", "sprinkler",
                       "speedcontrol", "iodevice"})

# Words in the name a number is given that say it is the id of something in
# Indigo, and words that say it is something else. The second wins, unless the
# name also ends in "id" (VAR_ENERGY_COST_ID). A plural counts as its singular.
_THING_WORDS = frozenset({"dev", "device", "var", "variable", "trigger", "schedule", "action"})
_OTHER_WORDS = frozenset({
    "time", "timeout", "timestamp", "stamp", "epoch", "date", "sec", "second", "ms",
    "millis", "us", "ns", "min", "minute", "max", "hour", "day", "age",
    "start", "end", "since", "until", "expires", "expiry",
    "interval", "delay", "period", "ttl", "size", "byte", "kb", "mb", "gb", "length", "limit",
    "count", "total", "budget", "cap", "threshold", "number", "port", "version", "colour",
    "color", "rgb", "hex", "mask", "offset", "rate", "baud", "freq", "frequency", "hz", "seed",
    "watt", "wh", "price", "cost"})
# These win even over an ending in "id": a folder's id is not a device's or a
# variable's, a chat's or an account's is not Indigo's, and a code is a secret.
_NEVER_WORDS = frozenset({
    "folder", "chat", "account", "user", "site", "customer", "phone", "tel",
    "telephone", "mobile", "meter", "serial", "mac", "code", "pin", "password", "passwd",
    "passcode", "pass", "pwd", "psk", "secret", "token", "key", "auth", "credential", "bearer"})
_WORDS = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+")
_SUBSTITUTION = re.compile(r"%%[vd]:(\d{6,12})\b")


# What the place a number stands in says of it, beside False (something else)
# and None (nothing): its name holds a word for a thing in Indigo, or the code
# uses it as an id.
_NAMED, _USED = "named", "used"

# Indigo's ids are below this. A longer number is taken for one only when the
# code uses it as one.
_ID_NAMED_MAX = 2 ** 32


def _name_says(name: Optional[str]) -> Union[str, bool, None]:
    """_NAMED when a name says its number is the id of something in Indigo,
    False when it says it is something else, None when it says neither.
    LAMP and CHAT_ID say neither: a colour or a phone number may be called
    anything, so only a word such as device or trigger settles it."""
    words = [w.lower() for w in _WORDS.findall(name or "")]
    every = set(words) | {w[:-1] for w in words if w.endswith("s")}
    if _NEVER_WORDS & every:
        return False
    thing = bool(_THING_WORDS & every)
    if thing and words[-1] in ("id", "ids"):
        return _NAMED
    if _OTHER_WORDS & every:
        return False
    return _NAMED if thing else None


def _last_name(node: ast.AST) -> Optional[str]:
    """The name an expression goes by: x for x, b for a.b, "k" for a["k"].
    An id goes by its owner's name too: dev_id for dev.id."""
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return f"{_last_name(node.value) or ''}_id" if node.attr == "id" else node.attr
    if isinstance(node, ast.Subscript) and isinstance(node.slice, ast.Constant):
        return node.slice.value if isinstance(node.slice.value, str) else None
    return None


def _number(value: Any) -> Optional[int]:
    """A constant as a number of an id's length, or None."""
    if isinstance(value, str) and value.isdecimal() and len(value) <= 12:
        value = int(value)
    if isinstance(value, bool) or not isinstance(value, int) \
            or not _ID_MIN <= value <= _ID_MAX:
        return None
    return value


class _IdFinder(ast.NodeVisitor):
    """Sorts a script's numbers into ids and possible ids. `said` is what the
    place a number stands in says of it: _USED, _NAMED, None or False."""

    def __init__(self) -> None:
        self.ids: Set[int] = set()
        self.possible: Dict[int, int] = {}      # number: the first line it is on
        self.held: Dict[str, int] = {}          # a name given one plain number
        self.names_used: Set[str] = set()       # names that stand where an id does

    def look(self, node: Optional[ast.AST], said: Union[str, bool, None] = False) -> None:
        if node is None:
            return
        if isinstance(node, ast.Constant):
            self._constant(node.value, said, node.lineno)
        elif isinstance(node, ast.Name):
            if said:
                self.names_used.add(node.id)
        elif isinstance(node, (ast.List, ast.Tuple, ast.Set)):
            for item in node.elts:
                self.look(item, said)
        elif isinstance(node, ast.Dict):
            for key, value in zip(node.keys, node.values):
                self.look(key, said)
                named = _name_says(key.value) if isinstance(key, ast.Constant) \
                    and isinstance(key.value, str) else said
                # {"kitchen": N} in ROOM_DEVICES takes the outer name's word.
                self.look(value, said if named is None else named)
        elif isinstance(node, (ast.IfExp, ast.BoolOp)):
            for child in ast.iter_child_nodes(node):
                self.look(child, said)
        else:
            self.visit(node)

    def _constant(self, value: Any, said: Union[str, bool, None], line: int) -> None:
        if isinstance(value, str):
            self.ids.update(int(n) for n in _SUBSTITUTION.findall(value))
            if not said:
                return                  # text, unless it stands where an id does
        number = _number(value)
        if number is None:
            return
        # On its name alone a number must also look like an id: seven digits or
        # more, not above any id, and not a round figure.
        if said == _USED or (said == _NAMED and 10 ** 6 <= number <= _ID_NAMED_MAX
                             and number % 1000):
            self.ids.add(number)
        else:
            self.possible.setdefault(number, line)

    def _hold(self, target: ast.AST, value: Optional[ast.AST]) -> None:
        number = _number(value.value) if isinstance(value, ast.Constant) else None
        if isinstance(target, ast.Name) and number is not None:
            self.held[target.id] = number

    def generic_visit(self, node: ast.AST) -> None:
        for child in ast.iter_child_nodes(node):
            self.look(child)

    def visit_Assign(self, node: ast.Assign) -> None:
        names = [n for n in map(_last_name, node.targets) if n]
        self.look(node.value, _name_says(names[0]) if names else False)
        for target in node.targets:
            self._hold(target, node.value)
            self.look(target)

    def visit_AnnAssign(self, node: ast.AnnAssign) -> None:
        self.look(node.value, _name_says(_last_name(node.target)))
        self._hold(node.target, node.value)
        self.look(node.target)

    def visit_arguments(self, node: ast.arguments) -> None:
        plain = node.posonlyargs + node.args
        pairs = list(zip(plain[len(plain) - len(node.defaults):], node.defaults))
        pairs += list(zip(node.kwonlyargs, node.kw_defaults))
        for arg, default in pairs:
            self.look(default, _name_says(arg.arg))

    def visit_Subscript(self, node: ast.Subscript) -> None:
        self.look(node.value)
        self.look(node.slice, _last_name(node.value) in _COLLECTIONS and _USED)

    def visit_Compare(self, node: ast.Compare) -> None:
        sides = [node.left, *node.comparators]
        names = [_last_name(s) for s in sides]
        said = (_USED if _COLLECTIONS.intersection(n for n in names if n)
                else _NAMED if any(_name_says(n) for n in names) else False)
        for side in sides:
            self.look(side, said)

    def visit_Call(self, node: ast.Call) -> None:
        self.look(node.func)
        first_is_id = False
        if isinstance(node.func, ast.Attribute):
            owner = node.func.value
            first_is_id = (_last_name(owner) in _COLLECTIONS and node.func.attr == "get") or (
                isinstance(owner, ast.Attribute) and owner.attr in _COMMANDS
                and _last_name(owner.value) == "indigo")
        for place, arg in enumerate(node.args):
            self.look(arg, first_is_id and place == 0 and _USED)
        for word in node.keywords:
            self.look(word.value, _USED if word.arg == "deviceId" else _name_says(word.arg))

    def settle(self, tree: ast.AST) -> None:
        """LAMP = N is an id when LAMP itself stands where an id does, as in
        indigo.device.turnOn(LAMP). Only for a name set once in the whole
        script: one used for two things says nothing about either."""
        times_set = Counter(
            n.arg if isinstance(n, ast.arg) else n.id for n in ast.walk(tree)
            if isinstance(n, ast.arg) or (isinstance(n, ast.Name)
                                          and not isinstance(n.ctx, ast.Load)))
        self.ids.update(self.held[name] for name in self.names_used
                        if name in self.held and times_set[name] == 1)


def ids_in_script(content: str) -> Tuple[Set[int], Dict[int, int]]:
    """(ids, {possible id: line}) in one script's source.

    An id is a number the code uses as one (it indexes an Indigo collection,
    is handed to an Indigo command or as deviceId, stands in %%v:N%%, or has a
    name that does), or one whose name holds a word for a thing in Indigo
    (HALL_DEVICE = N). Every other number of an id's length is only possible:
    a colour, a phone number, a time and a chat id look the same. Raises
    ValueError when Python cannot parse the script.
    """
    finder = _IdFinder()
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            tree = ast.parse(content.lstrip("\ufeff"))
            finder.look(tree)
            finder.settle(tree)
    except (SyntaxError, ValueError, RecursionError, MemoryError) as exc:
        raise ValueError(f"{type(exc).__name__}: {exc}") from exc
    return finder.ids, {n: line for n, line in finder.possible.items()
                        if n not in finder.ids}


# ── Which ids Indigo has ─────────────────────────────────────────────────────

_LIVE = ("devices", "variables", "actionGroups", "triggers", "schedules")


class LiveIds:
    """Every id Indigo has, taken from its collections themselves.

    `not_read` names the collections that could not be read. While it is not
    empty an id that was not found may simply be in one of those, so is_gone()
    answers None for it: not known.
    """

    def __init__(self, server: Any) -> None:
        self._server = server
        self.by_collection: Dict[str, Set[int]] = {}
        self.not_read: List[str] = []
        for name in _LIVE:
            try:
                self.by_collection[name] = {int(getattr(x, "id", x))
                                            for x in getattr(server, name)}
            except Exception:
                self.not_read.append(name)
        self.all: Set[int] = set().union(*self.by_collection.values()) \
            if self.by_collection else set()

    def is_gone(self, iid: int) -> Optional[bool]:
        """True when no collection has this id, False when one has, None when
        that cannot be told."""
        if iid in self.all:
            return False
        unknown = bool(self.not_read)
        # Asked directly as well: iterating indigo.devices skips a device whose
        # settings were never saved. Control pages are asked only here, as an
        # older Indigo has no such collection.
        for name in _LIVE + ("controlPages",):
            try:
                if iid in getattr(self._server, name):
                    return False
            except Exception:
                unknown = unknown or name in _LIVE
        return None if unknown else True


def judge(numbers: Iterable[int], live: LiveIds) -> Tuple[Set[int], Set[int]]:
    """(numbers nothing in Indigo has, numbers that could not be judged)."""
    verdicts = {n: live.is_gone(n) for n in numbers}
    return ({n for n, gone in verdicts.items() if gone},
            {n for n, gone in verdicts.items() if gone is None})


def possible_lines(possible: Dict[int, int], live: LiveIds) -> List[int]:
    """The lines of the possible ids Indigo is not known to have. Lines, not
    the numbers: one may be a code or an account number."""
    gone, unknown = judge(possible, live)
    return sorted({possible[n] for n in gone | unknown})[:20]


def sort_ids(files: Iterable[Tuple[str, str]]) -> Dict[str, Any]:
    """ids_in_script over many (name, content) pairs: {"ids": {id: [script...]},
    "possible": {script: {number: line}}, "not_judged": [{"script", "why"}]}."""
    out: Dict[str, Any] = {"ids": {}, "possible": {}, "not_judged": []}
    for name, content in files:
        try:
            ids, possible = ids_in_script(content)
        except ValueError as exc:
            out["not_judged"].append({"script": name,
                                      "why": f"Python cannot parse it ({exc})"})
            continue
        for iid in ids:
            out["ids"].setdefault(iid, []).append(name)
        if possible:
            out["possible"][name] = possible
    return out
