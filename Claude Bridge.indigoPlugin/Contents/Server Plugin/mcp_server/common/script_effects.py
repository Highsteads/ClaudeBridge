#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    script_effects.py
# Description: Reads one Python script without running it: which lines it can
#              write to the event log, and what it does to one device.
# Author:      CliveS & Claude Opus 5.6
# Date:        22-12-2026
# Version:     1.0

"""
Two questions about a script, answered from its syntax tree.

  can_log(line)    Could this script have written this line? The texts it hands
                   to log(), print(), indigo.server.log() or a logger are kept
                   with each {value} as a gap. A line fits when the fixed parts
                   are in it, in order.
  effect_on(id)    What does it do to this device: "acts", with the ways it can
                   go, "reads", or "unknown" when the id goes somewhere that
                   cannot be followed.

Both are likelihoods: a name may be built from pieces, and a value is followed
without regard to the order the lines run in. "reads" is said only when it is
proved: every use of the device was followed, every command that switches
something was followed to another device by its own id or name, and nothing
else in the script reaches out of it. Anything less is "unknown".
"""

import ast
import builtins
import re
import sys
import warnings
from functools import cached_property, lru_cache
from typing import Dict, FrozenSet, Iterable, List, NamedTuple, Optional, Set, Tuple

# The fixed letters and digits a text must have before one line that fits it
# says which script wrote it. " turned " (6) and " turned on at " (10) are in
# half the scripts of a house; "turned off: the room had been empty" is not.
TELLING_LETTERS = 12

ACTS, READS, UNKNOWN = "acts", "reads", "unknown"

_GAP = None                                     # a value put in as it runs
_LOG_CALLS = frozenset({"log", "print", "debug", "info", "warning", "warn", "error", "critical",
                        "exception", "debugLog", "errorLog"})
_STAMP = re.compile(r"^\s*\[[\d:.\s-]+\]\s*")
_LETTERS = re.compile(r"\w")

# What each command does: a direction, or None for one that can go either way.
_COMMANDS: Dict[str, Optional[str]] = {
    "turnOn": "on", "turnOff": "off", "lock": "locked", "unlock": "unlocked", "toggle": None,
    "setBrightness": None, "brighten": None, "dim": None, "setColorLevels": None,
    "setHeatSetpoint": None, "setCoolSetpoint": None, "increaseHeatSetpoint": None,
    "decreaseHeatSetpoint": None, "increaseCoolSetpoint": None, "decreaseCoolSetpoint": None,
    "setHvacMode": None, "setFanMode": None, "setSpeedLevel": None, "setSpeedIndex": None,
    "increaseSpeedIndex": None, "decreaseSpeedIndex": None, "setBinaryOutput": None,
    "run": None, "stop": "off", "pause": "off", "resume": "on", "nextZone": None,
    "previousZone": None, "setActiveZone": None}
_NAMESPACES = frozenset({"device", "relay", "dimmer", "thermostat", "speedcontrol", "sprinkler",
                         "iodevice", "sensor"})
# Of those commands, the ones no other Python object is likely to have.
_PLAINLY_SWITCHES = frozenset(_COMMANDS) - {"run", "stop", "pause", "resume", "lock", "unlock",
                                            "dim", "toggle"}
# Commands with no target, which reach every device that answers them.
_HOUSE_WIDE = {"allOff": "off", "allLightsOff": "off", "allLightsOn": "on"}
# Commands that leave the device as it was, and calls that only look at a value.
_HARMLESS_COMMANDS = frozenset({"statusRequest", "beep", "ping", "getDependencies", "enable",
                                "getGroupList", "moveToFolder", "displayInRemoteUI",
                                "removeDelayedActions",
                                "resetEnergyAccumTotal"})
_LOOKS = frozenset({
    "str", "int", "float", "bool", "len", "repr", "isinstance", "hasattr", "type", "format",
    "sorted", "list", "tuple", "set", "frozenset", "dict", "enumerate", "zip", "reversed",
    "filter", "iter", "next", "min", "max", "sum", "any", "all", "id", "hash",
    "get", "keys", "values", "items", "append", "add", "extend", "update", "insert", "join",
    "index", "count", "pop", "remove", "discard", "copy", "setdefault", "startswith", "endswith",
    "replace", "strip", "split", "lower", "upper", "title"})
# Methods that put what they are handed into the collection they are called on.
_GATHERS = frozenset({"append", "appendleft", "add", "extend", "update", "insert", "setdefault"})
# Of those, the ones whose result can still be, or hold, the device.
_PASS_ON = frozenset({"str", "int", "sorted", "list", "tuple", "set", "frozenset", "dict",
                      "enumerate", "zip", "reversed", "filter", "iter", "next", "get", "keys",
                      "values", "items", "pop", "copy", "setdefault", "split", "strip"})
# Calls that reach out of a script and say nothing of which device they reach,
# by the name each has where it comes from. The rest of Python's own modules
# only look.
_WAYS_OUT = re.compile(
    r"(?:^|\.)(?:publish|urlopen|import_module|__import__|exec|eval)$"
    r"|(?:^|\.)(?:actionGroup|trigger|schedule)\.execute$|^indigo\.(?:insteon|x10|zwave)\.send"
    r"|^(?:requests|httpx|aiohttp|urllib3|subprocess|runpy|http\.client|urllib\.request|xmlrpc"
    r"|ftplib)\.|^os\.(?:system|popen|exec\w+|spawn\w+|posix_spawn\w*)$"
    r"|^socket\.(?:socket|create_connection)$"
    r"|^asyncio\.(?:open_connection|create_subprocess_\w+)$")
# A thing outside the script whose name says that it switches: lamps.all_off().
_SWITCHES = re.compile(r"(?!(?:is|was|are|has|get)(?:_|[A-Z]))\w*(?:(?:(?:^|_|[Tt]urn)(?:on|off)"
                       r"|On|Off)$|[Tt]oggle|set_level|[Ss]et_?(?:[Ss]tate|[Ss]cene|[Pp]ower"
                       r"|[Bb]rightness|[Cc]olou?r))")
# Of Indigo's own, what only keeps, says or looks something up.
_KEEPS = re.compile(r"^indigo\.(?:server|variables?|devices|triggers|schedules|actionGroups"
                    r"|controlPages|utils|activePlugin|Dict|List)\b")
_RUNNERS = frozenset({"actionGroup", "trigger", "schedule"})
# Actions of a plugin that need no device and only tell somebody something.
_NOTICES = frozenset({"send", "sendEmail", "sendMessage", "sendNotification", "sendPushover",
                      "notify", "announce", "speak", "say"})
_MODULE = ""


class Effect(NamedTuple):
    """verdict is ACTS, READS or UNKNOWN. ways holds each direction it can go,
    with None for "either"; level is the one brightness it sets, in percent."""
    verdict: str
    ways: FrozenSet[Optional[str]] = frozenset()
    level: Optional[float] = None

    @property
    def direction(self) -> Optional[str]:
        """The one way it goes, or None when it can go more than one."""
        return next(iter(self.ways)) if len(self.ways) == 1 else None


def _called(node: ast.Call) -> str:
    """The last name of what is called: "turnOn" for indigo.device.turnOn."""
    func = node.func
    return func.attr if isinstance(func, ast.Attribute) else \
        func.id if isinstance(func, ast.Name) else ""


def _root(node: Optional[ast.AST]) -> str:
    """The name an expression starts from: "indigo" for indigo.device.turnOn."""
    while isinstance(node, (ast.Attribute, ast.Subscript, ast.Call)):
        node = node.func if isinstance(node, ast.Call) else node.value
    return node.id if isinstance(node, ast.Name) else ""


def _dotted(node: Optional[ast.AST]) -> str:
    """A name as it is written, without what is in its brackets."""
    parts: List[str] = []
    while isinstance(node, (ast.Attribute, ast.Subscript, ast.Call)):
        if isinstance(node, ast.Attribute):
            parts.append(node.attr)
        node = node.func if isinstance(node, ast.Call) else node.value
    return ".".join([node.id if isinstance(node, ast.Name) else "", *reversed(parts)])


def _fetches(call: ast.Call) -> bool:
    """Is this a getattr that can hand out one of Indigo's commands?"""
    if _called(call) != "getattr" or not call.args or _root(call.args[0]) != "indigo" \
            or isinstance(call.args[0], ast.Subscript):     # of indigo.devices[...], a value
        return False
    name = call.args[1] if len(call.args) > 1 else None
    return not isinstance(name, ast.Constant) or name.value in _RUNNERS | _NAMESPACES \
        or name.value in _COMMANDS or name.value in _HOUSE_WIDE or name.value == "execute"


def _params(func: ast.AST) -> List[str]:
    a = func.args
    return [p.arg for p in a.posonlyargs + a.args]


def _passed(call: ast.Call, func: ast.AST) -> Iterable[Tuple[str, ast.AST]]:
    """(parameter, value) for each argument handed to a function of the file.
    What is unpacked (*ids, **words) may land in any of the parameters left."""
    names, extra = _params(func), func.args.vararg
    if names[:1] in (["self"], ["cls"]) and isinstance(call.func, ast.Attribute):
        names = names[1:]
    every = names + [p.arg for p in func.args.kwonlyargs]
    for place, value in enumerate(call.args):
        if isinstance(value, ast.Starred):
            for name in names[place:]:
                yield name, value
        elif place < len(names):
            yield names[place], value
        if extra and (isinstance(value, ast.Starred) or place >= len(names)):
            yield extra.arg, value
    for word in call.keywords:
        if word.arg is None:
            for name in every:
                yield name, word.value
        elif word.arg in every:
            yield word.arg, word.value
        if func.args.kwarg and word.arg not in every:
            yield func.args.kwarg.arg, word.value


def _is_empty(node: ast.AST) -> bool:
    """None, or a collection with nothing in it yet: it says nothing of what
    will be put there."""
    if isinstance(node, ast.Constant):
        return node.value is None
    if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
        return not node.elts
    if isinstance(node, ast.Dict):
        return not node.values
    return (isinstance(node, ast.Call) and not node.args and not node.keywords
            and _called(node) in ("set", "list", "dict", "deque", "OrderedDict"))


def _is_zero(node: ast.AST) -> bool:
    """No device: Indigo's own way to say so is 0."""
    return isinstance(node, ast.Constant) and not node.value


def _is_collection(node: ast.AST) -> bool:
    return isinstance(node, (ast.List, ast.Tuple, ast.Set, ast.Dict, ast.ListComp, ast.SetComp,
                             ast.DictComp)) or (
        isinstance(node, ast.Call) and _called(node) in (
            "set", "list", "dict", "deque", "OrderedDict", "defaultdict", "sorted"))


def _asked(call: ast.Call, place: int, *words: str) -> Optional[ast.AST]:
    """The argument at this place, or given by one of these words."""
    if len(call.args) > place:
        return call.args[place]
    unpacked = next((a for a in call.args if isinstance(a, ast.Starred)), None)
    return next((w.value for w in call.keywords if w.arg in words or w.arg is None), unpacked)


class ScriptReading:
    """One script, parsed once."""

    def __init__(self, source: str):
        self.source = source
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            self.tree = ast.parse(source.lstrip("\ufeff"))
        self.functions: Dict[str, List[ast.AST]] = {}   # two classes may share a name
        self.calls: List[Tuple[str, ast.Call]] = []     # (the function it is in, the call)
        # What each name is set to, with the function that value is written in.
        self.given: Dict[Tuple[str, str], List[Tuple[str, ast.AST]]] = {}
        self.returns: Dict[str, List[ast.AST]] = {}
        self._outer: Dict[str, str] = {}                # the function a function is in
        self._shared: Dict[Tuple[str, str], str] = {}   # by "global" and "nonlocal"
        self._looped: Set[Tuple[str, str]] = set()      # names that take each item in turn
        self._fills: List[Tuple[str, ast.AST, ast.AST]] = []    # put into a collection
        self._imported: Set[str] = set()
        self._foreign: Set[str] = set()                 # imported, and not Python's own
        self._origin: Dict[str, str] = {}               # what an imported name stands for
        self._classes: Set[str] = set()
        self._star = False                              # from something import *
        self._handed_on = False                         # a command is given to something else
        self._direct: Set[int] = set()                  # what is called there and then
        self._again: Set[int] = set()                   # calls made in a loop
        self._walk(self.tree, _MODULE)
        # What each parameter of the file's own functions is handed, and where.
        self.handed: Dict[Tuple[str, str], List[Tuple[str, ast.AST]]] = {}
        for scope, call in self.calls:
            for func in self._own(call):
                for param, value in _passed(call, func):
                    self.handed.setdefault((func.name, param), []).append((scope, value))
        self._put_in()
        self._told: Optional[Set[Tuple[str, str]]] = None
        self._texts: Optional[List[Tuple[Optional[str], ...]]] = None
        self._effects: Dict[Tuple[int, str], Effect] = {}

    # ── Reading the tree ─────────────────────────────────────────────────────

    def _walk(self, node: ast.AST, scope: str, looping: bool = False) -> None:
        for child in ast.iter_child_nodes(node):
            inner, again = scope, looping or isinstance(child, (ast.For, ast.AsyncFor, ast.While))
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
                inner = getattr(child, "name", f"lambda {id(child)}")
                if inner != scope:
                    self._outer[inner] = scope
                if not isinstance(child, ast.Lambda):
                    self.functions.setdefault(inner, []).append(child)
                self._read_params(inner, child.args)
            elif isinstance(child, ast.ClassDef):
                self._classes.add(child.name)
                for line in child.body:         # Room.lamp, or self.lamp
                    if isinstance(line, (ast.Assign, ast.AnnAssign)) and line.value:
                        for target in getattr(line, "targets", None) or [line.target]:
                            if isinstance(target, ast.Name):
                                self._give(_MODULE, f".{target.id}", line.value, scope)
            elif isinstance(child, ast.Global):
                self._shared.update({(scope, name): _MODULE for name in child.names})
            elif isinstance(child, ast.Nonlocal):
                self._shared.update({(scope, name): self._home(
                    self._outer.get(scope, _MODULE), name)[0] for name in child.names})
            elif isinstance(child, (ast.Import, ast.ImportFrom)):
                self._read_import(child, scope)
            elif isinstance(child, ast.Assign):
                for target in child.targets:
                    self._set(scope, target, child.value)
            elif isinstance(child, (ast.AnnAssign, ast.AugAssign, ast.NamedExpr)) and child.value:
                self._set(scope, child.target, child.value)
            elif isinstance(child, (ast.For, ast.AsyncFor, ast.comprehension)):
                self._set(scope, child.target, child.iter, each=True)
            elif isinstance(child, ast.withitem) and child.optional_vars is not None:
                self._set(scope, child.optional_vars, child.context_expr)
            elif isinstance(child, (ast.Return, ast.Yield, ast.YieldFrom)) \
                    and child.value is not None:
                self.returns.setdefault(scope, []).append(child.value)
            elif isinstance(child, ast.Call):
                self.calls.append((scope, child))
                self._direct.add(id(child.func))
                if looping:
                    self._again.add(id(child))
                if _called(child) in _GATHERS and isinstance(child.func, ast.Attribute):
                    self._fills += [(scope, child.func.value, value) for value in
                                    [*child.args, *(w.value for w in child.keywords)]]
            elif isinstance(child, ast.Attribute) and id(child) not in self._direct \
                    and (child.attr in _PLAINLY_SWITCHES or _root(child) == "indigo" and (
                        child.attr in _COMMANDS or child.attr in _HOUSE_WIDE
                        or child.attr == "execute"
                        or child.attr in _RUNNERS and not isinstance(node, ast.Attribute))):
                self._handed_on = True
            self._walk(child, inner, again and inner == scope)

    def _read_params(self, inner: str, args: ast.arguments) -> None:
        every = args.posonlyargs + args.args
        for arg in [*every, *args.kwonlyargs, args.vararg, args.kwarg]:
            if arg is not None:
                self.given.setdefault((inner, arg.arg), [])
        for arg, default in [*zip(every[len(every) - len(args.defaults):], args.defaults),
                             *zip(args.kwonlyargs, args.kw_defaults)]:
            if default is not None:
                self._give(inner, arg.arg, default)

    def _read_import(self, node: ast.AST, scope: str) -> None:
        for alias in node.names:
            name = alias.asname or alias.name.split(".")[0]
            origin = f"{node.module or ''}.{alias.name}".lstrip(".") \
                if isinstance(node, ast.ImportFrom) else alias.name if alias.asname else name
            self._origin[name] = origin
            first = origin.split(".")[0]
            self._imported.add(name)
            self._give(scope, name, node)       # so what it holds is not known
            if getattr(node, "level", 0) or (
                    first not in sys.stdlib_module_names and first != "indigo"):
                self._foreign.add(name)
                self._star = self._star or name == "*"

    def _set(self, scope: str, target: ast.AST, value: ast.AST, each: bool = False) -> None:
        if isinstance(target, (ast.Tuple, ast.List)):
            values = value.elts if not each and isinstance(value, (ast.Tuple, ast.List)) \
                and len(value.elts) == len(target.elts) \
                and not isinstance(value.elts[0], (ast.Tuple, ast.List)) else None
            for place, item in enumerate(target.elts):
                self._set(scope, item, values[place] if values else value, each or not values)
        elif isinstance(target, ast.Name):
            self._give(scope, target.id, value)
            if each:
                self._looped.add(self._home(scope, target.id))
        elif isinstance(target, ast.Starred):
            self._set(scope, target.value, value, True)
        elif isinstance(target, ast.Subscript):         # ROOMS["hall"] = LAMP
            self._fills.append((scope, target.value, value))
        elif isinstance(target, ast.Attribute):         # self.lamp = LAMP
            self._give(_MODULE, f".{target.attr}", value, scope)

    def _give(self, scope: str, name: str, value: ast.AST, written: Optional[str] = None) -> None:
        home = self._shared.get((scope, name), scope)
        self.given.setdefault((home, name), []).append(
            (scope if written is None else written, value))

    def _put_in(self) -> None:
        """Give a collection what is put into it, and the collection that was
        handed to a function what that function puts into its parameter."""
        filled: Set[Tuple[str, str]] = set()

        def put(scope: str, into: ast.AST, value: ast.AST, written: str) -> bool:
            while isinstance(into, ast.Subscript) or (
                    isinstance(into, ast.Call) and isinstance(into.func, ast.Attribute)):
                into = into.value if isinstance(into, ast.Subscript) else into.func.value
            if isinstance(into, ast.Attribute):
                key = (_MODULE, f".{into.attr}")
            elif isinstance(into, ast.Name):
                key = self._home(scope, into.id)
            else:
                return False
            self.given.setdefault(key, []).append((written, value))
            new = key not in filled
            filled.add(key)
            return new
        for scope, into, value in self._fills:
            put(scope, into, value, scope)
        done: Set[Tuple[str, str]] = set()
        while filled - done:
            for key in filled - done:
                done.add(key)
                for scope, value in self.handed.get(key, []):
                    put(scope, value, ast.Name(key[1], ast.Load()), key[0])

    def _home(self, scope: str, name: str) -> Tuple[str, str]:
        """Where a name used in `scope` lives."""
        for _ in range(20):
            if (scope, name) in self.given or scope == _MODULE:
                break
            scope = self._outer.get(scope, _MODULE)
        return (scope, name) if (scope, name) in self.given else (_MODULE, name)

    def _own(self, call: ast.Call) -> List[ast.AST]:
        """The functions of this file that a call may run. One of Indigo's, or
        of a module, is not one of them, even where it has the same name."""
        if isinstance(call.func, ast.Attribute) and (
                _root(call.func) == "indigo" or _root(call.func) in self._imported):
            return []
        return self.functions.get(_called(call), [])

    @property
    def pause(self) -> float:
        """The most seconds it waits from its start to a line it logs, or
        infinity when that cannot be told."""
        total = 0.0
        for scope, call in self.calls:
            if _called(call) in ("sleep", "wait", "Timer"):
                seconds = call.args[0] if call.args else None
                if isinstance(seconds, ast.Name):
                    given = self.given.get(self._home(scope, seconds.id), [])
                    seconds = given[0][1] if len(given) == 1 else None
                value = seconds.value if isinstance(seconds, ast.Constant) else None
                if not isinstance(value, (int, float)) or not self._runs_once(scope, call):
                    return float("inf")
                total += value
        return total

    def _runs_once(self, scope: str, call: ast.Call) -> bool:
        for _ in range(20):
            if id(call) in self._again:
                return False
            if scope == _MODULE:
                return True
            callers = [(where, c) for where, c in self.calls
                       if any(f.name == scope for f in self._own(c))]
            if len(callers) != 1:
                return not callers
            scope, call = callers[0]
        return False

    # ── What it can log ──────────────────────────────────────────────────────

    def texts(self) -> List[Tuple[Optional[str], ...]]:
        """Each text it can log, as its fixed parts with None for a gap."""
        if self._texts is None:
            self._texts = self._read_texts()
        return self._texts

    def _read_texts(self) -> List[Tuple[Optional[str], ...]]:
        # A function that logs the message it is handed is a way to log as well.
        loggers: Dict[str, Set[str]] = {}
        for _ in range(4):
            before = sum(map(len, loggers.values()))
            for scope, call in self.calls:
                own = [p for func in self.functions.get(scope, []) for p in _params(func)]
                for value in self._logged(call, loggers):
                    for param in _whole_message(value):
                        if param in own:
                            loggers.setdefault(scope, set()).add(param)
            if sum(map(len, loggers.values())) == before:
                break
        found: Dict[Tuple[Optional[str], ...], None] = {}
        for scope, call in self.calls:
            for value in self._logged(call, loggers):
                for text in self._shapes(value, scope, 0):
                    if any(part and _LETTERS.search(part) for part in text):
                        found.setdefault(tuple(text))
        return list(found)

    def _logged(self, call: ast.Call, loggers: Dict[str, Set[str]]) -> List[ast.AST]:
        """The arguments of a call that end up in the log."""
        name = _called(call)
        if name in loggers and self._own(call):
            return [value for func in self._own(call) for param, value in _passed(call, func)
                    if param in loggers[name]]
        if name in _LOG_CALLS and (name != "print" or call.args):
            return [*call.args[:1], *(w.value for w in call.keywords
                                      if w.arg in ("message", "msg", "text"))]
        return []

    def _shapes(self, node: ast.AST, scope: str, depth: int) -> List[List[Optional[str]]]:
        """The texts an expression can be."""
        if depth > 6:
            return [[_GAP]]
        if isinstance(node, ast.Constant):
            return [[str(node.value)]]
        if isinstance(node, ast.JoinedStr):
            return self._joined([v.value if isinstance(v, ast.FormattedValue)
                                 and v.format_spec is None else v for v in node.values],
                                scope, depth)
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            return self._joined([node.left, node.right], scope, depth)
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Mod) \
                and isinstance(node.left, ast.Constant) and isinstance(node.left.value, str):
            return [_gapped(re.split(r"%[-+ #0]*[\d*]*(?:\.\d+)?[a-zA-Z]", node.left.value))]
        if isinstance(node, ast.Call) and _called(node) == "format" \
                and isinstance(node.func, ast.Attribute) \
                and isinstance(node.func.value, ast.Constant):
            return [_gapped(re.split(r"\{[^{}]*\}", str(node.func.value.value)))]
        if isinstance(node, ast.IfExp):
            return (self._shapes(node.body, scope, depth + 1)
                    + self._shapes(node.orelse, scope, depth + 1))[:16]
        if isinstance(node, ast.Name):
            home = self._home(scope, node.id)
            values = self.given.get(home, []) + self.handed.get(home, [])
            # Followed only where every value it can have is text or built from it.
            if 0 < len(values) <= 8 and all(
                    isinstance(v, (ast.JoinedStr, ast.BinOp, ast.IfExp))
                    or (isinstance(v, ast.Constant) and isinstance(v.value, str))
                    for _, v in values):
                return [shape for where, v in values
                        for shape in self._shapes(v, where, depth + 1)][:16]
        return [[_GAP]]

    def _joined(self, parts: List[ast.AST], scope: str, depth: int) -> List[List[Optional[str]]]:
        out: List[List[Optional[str]]] = [[]]
        for part in parts:
            shapes = self._shapes(part, scope, depth + 1)
            if len(out) * len(shapes) > 16:
                shapes = [[_GAP]]
            out = [a + b for a in out for b in shapes]
        return out

    def can_log(self, line: str) -> int:
        """How many fixed letters and digits of this line a text of the script
        has, at the most, or 0 when none fits."""
        line = _STAMP.sub("", line)
        return max((_fits(text, line) for text in self.texts()), default=0)

    # ── What it does to a device ─────────────────────────────────────────────

    def effect_on(self, device_id: int, name: str) -> Effect:
        key = (device_id, name)
        if key not in self._effects:
            self._effects[key] = self._read_effect(device_id, name)
        return self._effects[key]

    @cached_property
    def _strays(self) -> bool:
        """Does it hand a command to something else, or reach out of itself?
        Then a device it is seen to switch on may be switched off that way."""
        def python_or_indigo(call: ast.Call) -> bool:
            root = _root(call.func)
            return root == "indigo" or root in self._imported and root not in self._foreign
        return self._handed_on or any(
            _WAYS_OUT.search(self._full_name(call.func)) or _fetches(call)
            or (_SWITCHES.match(_called(call)) and not self._own(call)
                and not python_or_indigo(call))
            for _, call in self.calls)

    def _full_name(self, func: ast.AST) -> str:
        """What is called, by the name it has where it is imported from."""
        root, dot, rest = _dotted(func).partition(".")
        return self._origin.get(root, root) + dot + rest

    def _takes_it_out(self, scope: str, call: ast.Call) -> bool:
        """Is the device handed to something that could switch it: a function of
        a module that is not Python's own, or one nobody here has written? A
        file, a list or a variable that is given its name only keeps it."""
        if isinstance(call.func, ast.Name):
            name = call.func.id
            return name in self._foreign or not (
                name in self._classes or self._home(scope, name) in self.given
                or hasattr(builtins, name))
        if not isinstance(call.func, ast.Attribute):
            return True                         # ACTIONS[which](lamp)
        root = _root(call.func)
        return root in self._foreign or (root == "indigo"
                                         and not _KEEPS.match(_dotted(call.func)))

    def _read_effect(self, device_id: int, name: str) -> Effect:
        held = self._holders(device_id, name)
        ways: Set[Optional[str]] = set()
        astray: Set[Optional[str]] = set()  # of commands to a device not known
        levels: Set[Optional[float]] = set()
        strayed = self._strays              # it may be switched where nobody can follow
        lost = strayed or self._star        # something in it cannot be followed
        for scope, call in self.calls:
            did = _called(call)
            owner = call.func.value if isinstance(call.func, ast.Attribute) else None
            holding = [n for n, v in enumerate(call.args) if self._holds(v, scope, held)]
            words = {w.arg for w in call.keywords if self._holds(w.value, scope, held)}
            in_indigo = self._is_namespace(owner, scope)
            if not in_indigo and self._own(call):
                continue                    # its parameter was followed instead
            if in_indigo and did in _HOUSE_WIDE:
                astray.add(_HOUSE_WIDE[did])
            elif did == "executeAction":
                action, target = _asked(call, 0), _asked(call, 1, "deviceId")
                if holding or words:
                    ways.add(None)          # its device, or in its settings
                elif target is not None and not _is_zero(target):
                    if not self._is_told(target, scope):
                        astray.add(None)
                elif not (isinstance(action, ast.Constant) and action.value in _NOTICES):
                    lost = strayed = True   # a scene, say: what it reaches is not told
            elif did in _COMMANDS and (in_indigo or not isinstance(owner, ast.Attribute)):
                target = _asked(call, 0, "elem", "device", "id")
                way, level = _COMMANDS[did], None
                if did == "setBrightness":
                    level = _level_given(call)
                    way = None if level is None else "on" if level else "off"
                if any(w.arg == "duration" for w in call.keywords):
                    way = None              # and back again
                if self._holds(target, scope, held):
                    ways.add(way)
                    levels.add(level)
                elif (in_indigo or did in _PLAINLY_SWITCHES) and not self._is_told(target, scope):
                    astray.add(way)
            elif did in _LOG_CALLS or did == "subscribeToChanges" or (
                    in_indigo and did in _HARMLESS_COMMANDS):
                continue
            elif not holding and not words:
                lost = lost or _root(call.func) in self._foreign
            elif _root(call.func) not in self._foreign and (
                    did in _LOOKS or did == "getattr" or did in _GATHERS and owner is not None):
                lost = lost or did in _GATHERS and owner is not None \
                    and not self._gathers(owner, scope)
            else:
                lost, strayed = True, strayed or self._takes_it_out(scope, call)
        if ways:
            if strayed:
                ways.add(None)
            level = next(iter(levels)) if len(levels) == 1 and len(ways) == 1 and not astray \
                else None
            return Effect(ACTS, frozenset(ways | astray), level)
        return Effect(UNKNOWN if lost or astray else READS)

    def _is_namespace(self, owner: Optional[ast.AST], scope: str) -> bool:
        """Is this indigo.device or one of its kind, or a name set to one?"""
        if isinstance(owner, ast.Name):
            return owner.id in _NAMESPACES and owner.id not in self.functions or any(
                isinstance(v, ast.Attribute) and v.attr in _NAMESPACES and _root(v) == "indigo"
                for _, v in self.given.get(self._home(scope, owner.id), []))
        return isinstance(owner, ast.Attribute) and owner.attr in _NAMESPACES

    def _gathers(self, owner: ast.AST, scope: str, depth: int = 0) -> bool:
        """Is this a collection of the file's own, so that what is put into it
        was followed?"""
        while isinstance(owner, ast.Subscript) or (
                isinstance(owner, ast.Call) and isinstance(owner.func, ast.Attribute)):
            owner = owner.value if isinstance(owner, ast.Subscript) else owner.func.value
        key = (self._home(scope, owner.id) if isinstance(owner, ast.Name) else
               (_MODULE, f".{owner.attr}") if isinstance(owner, ast.Attribute) else ("", ""))
        found = self.given.get(key, []) + self.handed.get(key, [])
        return any(_is_collection(v) or (isinstance(v, ast.Name) and depth < 6
                                         and self._gathers(v, where, depth + 1))
                   for where, v in found)

    # ── Is a command surely for some other device? ───────────────────────────

    def _is_told(self, node: Optional[ast.AST], scope: str) -> bool:
        """Does this come to ids and names written in the file, and no more?
        Then what does not hold the device is not the device."""
        if self._told is None:
            values = {**{key: self.given.get(key, []) + self.handed.get(key, [])
                         for key in {*self.given, *self.handed}},
                      **{("returned by", name): [(name, v) for v in found]
                         for name, found in self.returns.items()}}
            told = {key for key, found in values.items()
                    if any(not _is_empty(v) for _, v in found)}
            while True:
                left = {key for key in told
                        if all(self._comes_to(v, where, told) for where, v in values[key])}
                if len(left) == len(told):
                    break
                told = left
            self._told = told
        return node is not None and not _is_empty(node) and self._comes_to(node, scope, self._told)

    def _comes_to(self, node: Optional[ast.AST], scope: str, told: Set[Tuple[str, str]]) -> bool:
        def known(*nodes: Optional[ast.AST]) -> bool:
            return all(self._comes_to(n, scope, told) for n in nodes if n is not None)
        if isinstance(node, ast.Constant):
            return True
        if isinstance(node, ast.Name):
            return self._home(scope, node.id) in told
        if isinstance(node, ast.Attribute):
            key = (_MODULE, f".{node.attr}")
            return key in told if key in self.given or node.attr not in ("id", "name") \
                else known(node.value)
        if isinstance(node, ast.Subscript):
            if isinstance(node.value, ast.Attribute) and node.value.attr == "devices":
                return known(node.slice)
            one = self._entry(node, scope)
            return self._comes_to(one[1], one[0], told) if one else known(node.value)
        if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
            return known(*node.elts)
        if isinstance(node, ast.Dict):
            return known(*node.keys, *node.values)
        if isinstance(node, (ast.ListComp, ast.SetComp, ast.GeneratorExp)):
            return known(node.elt)
        if isinstance(node, ast.DictComp):
            return known(node.key, node.value)
        if isinstance(node, ast.IfExp):
            return known(node.body, node.orelse)
        if isinstance(node, ast.BoolOp):
            return known(*node.values)
        if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Add, ast.BitOr)):
            # Not two texts, which make a third that is not in the file.
            return known(node.left, node.right) and not (
                self._may_be_text(node.left, scope) or self._may_be_text(node.right, scope))
        if isinstance(node, (ast.Starred, ast.Await, ast.NamedExpr)):
            return known(node.value)
        if isinstance(node, ast.Call):
            own, did = self._own(node), _called(node)
            if own:
                return ("returned by", did) in told
            if did not in _PASS_ON:
                return False
            owner = node.func.value if isinstance(node.func, ast.Attribute) else None
            if isinstance(owner, ast.Attribute) and owner.attr == "devices":
                return did == "get" and known(*node.args)
            return known(owner, *node.args, *(w.value for w in node.keywords if w.arg != "key"))
        return False

    def _may_be_text(self, node: ast.AST, scope: str) -> bool:
        if isinstance(node, ast.Name):
            key = self._home(scope, node.id)
            return any(isinstance(v, ast.JoinedStr) or (isinstance(v, ast.Constant)
                                                        and isinstance(v.value, str))
                       for _, v in self.given.get(key, []) + self.handed.get(key, []))
        return isinstance(node, ast.Constant) and isinstance(node.value, str)

    # ── Can this be the device? ──────────────────────────────────────────────

    def _holders(self, device_id: int, name: str) -> Set[Tuple[str, str]]:
        """Every name that can hold the device, its id or a collection it is
        in. A function's own name stands for what it returns."""
        held: Set[Tuple[str, str]] = {("id", str(device_id)), ("name", name)}
        while True:
            before = len(held)
            for found in (self.given, self.handed):
                held.update(key for key, values in found.items() if key not in held and any(
                    self._holds(v, scope, held) for scope, v in values))
            for scope, values in self.returns.items():
                if any(self._holds(v, scope, held) for v in values):
                    held.add(("returned by", scope))
            if len(held) == before:
                return held

    def _holds(self, node: Optional[ast.AST], scope: str, held: Set[Tuple[str, str]]) -> bool:
        """Can this expression be the device, its id, or something it is in?"""
        if isinstance(node, ast.Constant):
            value = node.value
            if isinstance(value, bool) or value is None:
                return False
            if isinstance(value, (int, float)):
                return ("id", str(value)) in held
            # A list kept as one text, "123,456" or "hall:123 porch:456", holds each.
            return isinstance(value, str) and (
                any(("id", number) in held for number in re.findall(r"\d+", value))
                or any(("name", part.strip()) in held
                       for part in (value, *re.split(r"[,;|\n]", value))))
        if isinstance(node, ast.Name):
            return self._home(scope, node.id) in held
        if isinstance(node, ast.Attribute):
            return (_MODULE, f".{node.attr}") in held or (
                node.attr in ("id", "name") and self._holds(node.value, scope, held))
        if isinstance(node, ast.Subscript):
            one = self._entry(node, scope)
            if one is not None:
                return self._holds(one[1], one[0], held)
            return self._holds(node.slice, scope, held) or self._holds(node.value, scope, held)
        if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
            return any(self._holds(item, scope, held) for item in node.elts)
        if isinstance(node, ast.Dict):
            return any(self._holds(item, scope, held) for item in [*node.keys, *node.values])
        if isinstance(node, (ast.ListComp, ast.SetComp, ast.GeneratorExp)):
            return self._holds(node.elt, scope, held)
        if isinstance(node, ast.DictComp):
            return self._holds(node.key, scope, held) or self._holds(node.value, scope, held)
        if isinstance(node, ast.IfExp):
            return self._holds(node.body, scope, held) or self._holds(node.orelse, scope, held)
        if isinstance(node, ast.BoolOp):
            return any(self._holds(v, scope, held) for v in node.values)
        if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Add, ast.BitOr)):
            return self._holds(node.left, scope, held) or self._holds(node.right, scope, held)
        if isinstance(node, (ast.Starred, ast.Await, ast.NamedExpr)):
            return self._holds(node.value, scope, held)
        if isinstance(node, ast.Call):
            did = _called(node)
            if self._own(node):
                return ("returned by", did) in held
            if did in _PASS_ON:
                return (any(self._holds(a, scope, held)
                            for a in [*node.args, *(w.value for w in node.keywords)])
                        or (isinstance(node.func, ast.Attribute)
                            and self._holds(node.func.value, scope, held)))
        return False

    def _entry(self, node: ast.Subscript, scope: str) -> Optional[Tuple[str, ast.AST]]:
        """ROOMS["hall"], where ROOMS is one plain dict or list of the file,
        with the function it is written in."""
        if not (isinstance(node.value, ast.Name) and isinstance(node.slice, ast.Constant)):
            return None
        home = self._home(scope, node.value.id)
        values = self.given.get(home) or []
        if len(values) != 1 or home in self._looped or self.handed.get(home):
            return None
        (where, held), wanted = values[0], node.slice.value
        if isinstance(held, ast.Dict):
            return next(((where, v) for k, v in zip(held.keys, held.values)
                         if isinstance(k, ast.Constant) and k.value == wanted), None)
        if isinstance(held, (ast.List, ast.Tuple)) and type(wanted) is int \
                and -len(held.elts) <= wanted < len(held.elts) \
                and not any(isinstance(item, ast.Starred) for item in held.elts):
            return where, held.elts[wanted]
        return None


def _level_given(call: ast.Call) -> Optional[float]:
    """The brightness a setBrightness call sets, when it is a plain number."""
    given = next((w.value for w in call.keywords if w.arg == "value"),
                 call.args[1] if len(call.args) > 1 else None)
    value = given.value if isinstance(given, ast.Constant) else None
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) \
        else None


def _whole_message(value: ast.AST) -> List[str]:
    """The names a logged text is made of when it has no words of its own, as
    f"[{now}] {message}" has none."""
    if isinstance(value, ast.Name):
        return [value.id]
    if isinstance(value, ast.JoinedStr) and not any(
            isinstance(v, ast.Constant) and _LETTERS.search(str(v.value)) for v in value.values):
        return [v.value.id for v in value.values if isinstance(v, ast.FormattedValue)
                and isinstance(v.value, ast.Name)]
    return []


def _gapped(parts: List[str]) -> List[Optional[str]]:
    out: List[Optional[str]] = []
    for place, part in enumerate(parts):
        out += [_GAP, part] if place else [part]
    return out


@lru_cache(maxsize=4096)
def _fixed_parts(text: Tuple[Optional[str], ...]) -> Tuple[Tuple[Tuple[str, int], ...], str]:
    """A text's fixed parts, each with its letters counted, and how it ends."""
    parts = [p.strip() for p in "".join("\0" if p is _GAP else p for p in text).split("\0")]
    return tuple((p, len(_LETTERS.findall(p))) for p in parts if p), parts[-1]


def _fits(text: Tuple[Optional[str], ...], line: str) -> int:
    """How many letters and digits of the line are the text's own fixed ones,
    or 0 when its fixed parts are not all there in order."""
    at, letters = 0, 0
    parts, end = _fixed_parts(text)
    for part, count in parts:
        found = line.find(part, at)
        if found < 0:
            return 0
        at = found + len(part)
        letters += count
    # A text with no gap at its end is the end of the line too: "turned on"
    # did not write "turned on at 60%".
    return letters if not end or line.rstrip().endswith(end) else 0


@lru_cache(maxsize=512)
def read_script(source: str) -> Optional[ScriptReading]:
    """The script, read, or None when Python cannot parse it. Kept, because the
    same files are asked about again and again."""
    try:
        return ScriptReading(source)
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return None
