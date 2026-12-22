#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    bundle_checks.py
# Description: The rules behind plugin_check's xml, html and lint checks. Each
#              function reads one plugin's own files and returns findings; it
#              changes nothing and needs no Indigo. The Python rules work on the
#              parsed code, never on its text, so a comment or a string that
#              only mentions something is not a finding.
# Author:      CliveS & Claude Opus 5.6
# Date:        22-12-2026
# Version:     1.0

import ast
import os
import re
import warnings
import xml.etree.ElementTree as ET
from collections import Counter
from typing import Any, Dict, Iterator, List, NamedTuple, Optional, Set, Tuple

XML_FILES = ("Devices.xml", "Actions.xml", "Events.xml", "MenuItems.xml", "PluginConfig.xml")

# The element that carries an id in each file, and what to call it.
_ITEMS = {"Devices.xml":   ("Device",   "device type"),
          "Actions.xml":   ("Action",   "action"),
          "Events.xml":    ("Event",    "event"),
          "MenuItems.xml": ("MenuItem", "menu item")}

# What Indigo takes as a state id. Underscores were measured working on real
# Indigo, in Devices.xml and in states a plugin adds itself. Its documents
# allow what XML allows in a name, less the full stop, and Indigo wants an
# ASCII letter first.
_STATE_ID = re.compile(r"[A-Za-z][A-Za-z0-9_-]*")

# The methods Indigo itself calls on a plugin, lower case without underscores,
# because Indigo takes either spelling (deviceStartComm, device_start_comm).
_INDIGO_CALLS = frozenset("""
    startup shutdown runconcurrentthread stopconcurrentthread preparetosleep wakeup
    devicecreated devicedeleted deviceupdated devicestartcomm devicestopcomm
    diddevicecommpropertychange getdevicestatelist getdevicedisplaystateid
    triggercreated triggerdeleted triggerupdated triggerstartprocessing triggerstopprocessing
    didtriggerprocessingpropertychange
    schedulecreated scheduledeleted scheduleupdated
    variablecreated variabledeleted variableupdated
    actiongroupcreated actiongroupdeleted actiongroupupdated
    controlpagecreated controlpagedeleted controlpageupdated
    getprefsconfiguivalues validateprefsconfigui closedprefsconfigui
    getdeviceconfiguivalues validatedeviceconfigui closeddeviceconfigui
    geteventconfiguivalues validateeventconfigui closedeventconfigui
    getactionconfiguivalues validateactionconfigui closedactionconfigui
    getmenuactionconfiguivalues
    getdevicefactoryuivalues validatedevicefactoryui closeddevicefactoryui
    actioncontroldevice actioncontroldimmerrelay actioncontrolgeneral actioncontrolio
    actioncontrolsensor actioncontrolspeedcontrol actioncontrolsprinkler
    actioncontrolthermostat actioncontroluniversal
""".split())

_DEVICE_WRITES = frozenset({"replaceOnServer", "updateStateOnServer", "updateStatesOnServer",
                            "updateStateImageOnServer", "replacePluginPropsOnServer",
                            "setErrorStateOnServer"})

_FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)
_SCOPES = _FUNCTIONS + (ast.Lambda, ast.ClassDef)
_LOOPS = (ast.While, ast.For, ast.AsyncFor)
_SOURCE_CHARS = 200


# ── Reading a plugin's Python ───────────────────────────────────────────────

class Source(NamedTuple):
    """One Python file: its parsed tree, or why there is none and on which line."""
    tree: Optional[ast.Module]
    lines: List[str]
    problem: str = ""
    line: int = 0


def read_python(path: str) -> Source:
    """Parse one file. The bytes go to the parser as they are, so a file that
    names its own encoding is read the way Python itself would read it."""
    try:
        with open(path, "rb") as f:
            raw = f.read()
    except OSError as exc:
        return Source(None, [], f"it could not be read: {exc.strerror or exc}")
    lines = raw.decode("utf-8", errors="replace").splitlines()
    try:
        with warnings.catch_warnings():
            # Python's advice about somebody else's file is not ours to log.
            warnings.simplefilter("ignore")
            return Source(ast.parse(raw), lines)
    except SyntaxError as exc:
        return Source(None, lines, exc.msg or "syntax error", exc.lineno or 0)
    except (ValueError, RecursionError, MemoryError) as exc:
        return Source(None, lines, str(exc) or type(exc).__name__)


def _parse_finding(fname: str, src: Source, consequence: str) -> Dict[str, Any]:
    where = f" at line {src.line}" if src.line else ""
    return {"file": fname, "line": src.line or None, "severity": "error",
            "rule": "python_parse_error",
            "message": f"{fname} could not be read as Python{where}: {src.problem}. {consequence}"}


def _last_name(node: ast.AST) -> str:
    """Foo for Foo, and for mixins.Foo."""
    if isinstance(node, ast.Attribute):
        return node.attr
    return node.id if isinstance(node, ast.Name) else ""


def _inside(node: ast.AST, closed: tuple = _SCOPES) -> Iterator[ast.AST]:
    """Everything under a node, without what is inside the functions (or other
    `closed` kinds) defined there."""
    todo = list(ast.iter_child_nodes(node))
    while todo:
        child = todo.pop(0)
        yield child
        if not isinstance(child, closed):
            todo.extend(ast.iter_child_nodes(child))


def _bindings(nodes) -> Iterator[Tuple[List[ast.expr], ast.expr]]:
    """(targets, value) for everything among these nodes that sets a name."""
    for node in nodes:
        if isinstance(node, ast.Assign):
            yield node.targets, node.value
        elif isinstance(node, (ast.AnnAssign, ast.NamedExpr)) and node.value is not None:
            yield [node.target], node.value
        elif isinstance(node, (ast.For, ast.AsyncFor, ast.comprehension)):
            yield [node.target], node.iter


def _class_names(cls: ast.ClassDef) -> Set[str]:
    """Every name one class gives its objects: methods, names assigned in the
    class body, and names set on self or on the class."""
    names: Set[str] = set()
    todo: List[ast.AST] = list(cls.body)
    while todo:
        node = todo.pop()
        if isinstance(node, _FUNCTIONS + (ast.ClassDef,)):
            names.add(node.name)                    # what is inside is not the class body
            continue
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
            names.add(node.id)
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            names.update((a.asname or a.name).split(".")[0] for a in node.names)
        todo.extend(ast.iter_child_nodes(node))
    for node in ast.walk(cls):
        if (isinstance(node, ast.Attribute) and isinstance(node.ctx, ast.Store)
                and _last_name(node.value) in ("self", "cls", cls.name)):
            names.add(node.attr)
    return names


class _Names:
    """What each name in one file stands for: worked out once, asked for often."""

    def __init__(self, tree: ast.Module):
        self.classes: Dict[str, List[ast.ClassDef]] = {}
        self.imported: Dict[str, List[Tuple[str, str]]] = {}    # name: [(module, name there)]
        self.modules: Dict[str, str] = {}                       # name: module
        self.assigned: Dict[str, List[ast.expr]] = {}
        for node in ast.walk(tree):
            if isinstance(node, ast.ClassDef):
                self.classes.setdefault(node.name, []).append(node)
            elif isinstance(node, ast.ImportFrom):
                module = "." * node.level + (node.module or "")
                for a in node.names:
                    self.imported.setdefault(a.asname or a.name, []).append((module, a.name))
            elif isinstance(node, ast.Import):
                self.modules.update({a.asname: a.name for a in node.names if a.asname})
        for targets, value in _bindings(_inside(tree)):
            for target in targets:
                if isinstance(target, ast.Name):
                    self.assigned.setdefault(target.id, []).append(value)


_CLASS_LINE = re.compile(rb"\bclass\s+([\w\x80-\xff]+)")


class _BundleClasses:
    """Finds the classes a name can mean in one plugin's own .py files. A file
    is parsed only when it holds a class of the name looked for, so a bundle
    that carries a large library is not parsed whole."""

    def __init__(self, sp: str, main: str, tree: ast.Module):
        self.sp = sp
        self.names: Dict[str, Optional[_Names]] = {main: _Names(tree)}
        self.holders: Dict[str, List[str]] = {}         # class name: files that may define it
        self.findings: List[Dict[str, Any]] = []        # files that could not be read
        self.lost: List[Tuple[str, int]] = []           # (file, line) of a base not followed
        for dp, dirs, files in os.walk(sp):
            dirs[:] = [d for d in dirs if d != "__pycache__"]
            for f in files:
                path = os.path.join(dp, f)
                if f.endswith(".py"):
                    try:
                        with open(path, "rb") as fh:
                            found = set(_CLASS_LINE.findall(fh.read()))
                    except OSError:
                        continue
                    for name in found:
                        self.holders.setdefault(name.decode("utf-8", "replace"), []).append(path)

    def meant_by(self, path: str, expr: ast.expr, asking: Optional[ast.ClassDef] = None,
                 seen: Tuple[str, ...] = ()) -> List[Tuple[str, ast.ClassDef]]:
        """[(file, class)] for a base class written as `expr` in one file.
        `asking` is the class that has the base: it never means itself."""
        while isinstance(expr, ast.Subscript):
            expr = expr.value                           # Mixin[int]
        names = self.names[path]
        if isinstance(expr, ast.Attribute):
            root = expr.value
            while isinstance(root, ast.Attribute):
                root = root.value
            module = names.modules.get(root.id, root.id) if isinstance(root, ast.Name) else ""
            return self._elsewhere(path, expr, module, expr.attr) or [
                (path, c) for c in names.classes.get(expr.attr, []) if c is not asking]
        if isinstance(expr, ast.Constant):
            return []                                   # Mixin = None, for want of the file
        if not isinstance(expr, ast.Name):
            # What make(Mixin) gives back is not known, but it has most likely
            # what Mixin has, so those names are never reported as missing.
            self.lost.append((path, expr.lineno))
            return [hit for arg in getattr(expr, "args", [])
                    if isinstance(arg, (ast.Name, ast.Attribute))
                    for hit in self.meant_by(path, arg, asking, seen)]
        name = expr.id
        if name in seen or name == "object":
            return []
        found = [(path, c) for c in names.classes.get(name, []) if c is not asking]
        for value in names.assigned.get(name, []):
            found += self.meant_by(path, value, asking, seen + (name,))
        for module, real in names.imported.get(name, []):
            found += self._elsewhere(path, expr, module, real)
        if not (found or name in names.assigned or name in names.imported):
            found = self._elsewhere(path, expr, "", name)
        return found

    def _elsewhere(self, path: str, expr: ast.expr, module: str,
                   name: str) -> List[Tuple[str, ast.ClassDef]]:
        """The classes of this name in every other file of the plugin."""
        first = module.lstrip(".").split(".")[0]
        if module == first == "indigo":
            return []
        found: List[Tuple[str, ast.ClassDef]] = []
        unread = False
        for other in self.holders.get(name, []):
            if other == path:
                continue
            if other not in self.names:
                src = read_python(other)
                self.names[other] = _Names(src.tree) if src.tree else None
                if src.tree is None:
                    self.findings.append(_parse_finding(
                        os.path.relpath(other, self.sp), src,
                        "A method it defines may be reported below as not found."))
            names = self.names[other]
            unread = unread or names is None
            found += [(other, c) for c in names.classes.get(name, [])] if names else []
        ours = module.startswith(".") or (first and any(
            os.path.exists(os.path.join(self.sp, first + end)) for end in (".py", "/__init__.py")))
        if ours and not found and not unread:
            # The plugin's own file has the name, but not as a class of that name.
            self.lost.append((path, getattr(expr, "lineno", 0)))
        return found


class PluginMethods(NamedTuple):
    """What the plugin's own files show its Plugin class to have."""
    names: Set[str]
    findings: List[Dict[str, Any]]      # files that could not be read
    known: bool                         # False: nothing can be said about a missing name
    lost: Tuple[str, int] = ("", 0)     # (file, line) of a base class that was not followed


def plugin_methods(sp: str) -> PluginMethods:
    """The names on the Plugin class and on every class it is made of that the
    plugin's own .py files define."""
    main = os.path.join(sp, "plugin.py")
    skipped = "So the method names in the XML files were not checked."
    if not os.path.isfile(main):
        return PluginMethods(set(), [{
            "file": "plugin.py", "line": None, "severity": "warning", "rule": "no_plugin_py",
            "message": f"There is no plugin.py. {skipped}"}], False)
    src = read_python(main)
    if src.tree is None:
        return PluginMethods(set(), [_parse_finding("plugin.py", src, skipped)], False)

    bundle = _BundleClasses(sp, main, src.tree)
    names: Set[str] = set()
    seen: Set[int] = set()
    todo = bundle.meant_by(main, ast.Name("Plugin", lineno=0))
    known = bool(todo)
    while todo:
        path, cls = todo.pop()
        if id(cls) in seen:
            continue
        seen.add(id(cls))
        names |= _class_names(cls)
        for base in cls.bases:
            todo += bundle.meant_by(path, base, cls)
    findings = bundle.findings
    if not known:
        findings.append({
            "file": "plugin.py", "line": None, "severity": "warning", "rule": "no_plugin_class",
            "message": f"No class named Plugin was found in the plugin's own files. {skipped}"})
    # A class that answers for any name cannot be missing one.
    known = known and "__getattr__" not in names
    path, line = bundle.lost[0] if bundle.lost else ("", 0)
    return PluginMethods(names, findings, known, (path and os.path.relpath(path, sp), line))


# ── The XML files ───────────────────────────────────────────────────────────

def _read_xml(path: str) -> Tuple[Optional[ET.Element], str, Optional[int]]:
    """(root, "", None), or (None, why, line)."""
    try:
        return ET.parse(path).getroot(), "", None
    except ET.ParseError as exc:
        return None, str(exc), (getattr(exc, "position", None) or (None,))[0]
    except (OSError, ValueError, LookupError) as exc:
        return None, str(exc) or type(exc).__name__, None


def _named_methods(root: ET.Element) -> Iterator[Tuple[str, str]]:
    """(method name, id of the nearest thing that names it) for each callback,
    validation method and list method in one XML file."""
    todo = [(root, "")]
    while todo:
        element, owner = todo.pop()
        owner = element.get("id") or owner
        name = ""
        if element.tag in ("CallbackMethod", "ValidationMethod"):
            name = (element.text or "").strip()
        elif element.tag == "List" and "self" in (element.get("class") or ""):
            name = (element.get("method") or "").strip()
        if name:
            yield name, owner
        todo.extend((child, owner) for child in reversed(element))


def _repeated(elements) -> List[str]:
    counts = Counter(e.get("id") for e in elements if e.get("id"))
    return [i for i, n in counts.items() if n > 1]


def _templates(sp: str, element: ET.Element) -> Tuple[List[Tuple[str, ET.Element]], List[str]]:
    """What <Template file="..."/> brings into this element, as [(file, root)],
    and the template files that could not be read."""
    roots: List[Tuple[str, ET.Element]] = []
    unread: List[str] = []
    home = os.path.realpath(sp) + os.sep
    for part in element.iter():
        fname = part.get("file") if str(part.tag).startswith("Template") else None
        if not fname:
            continue
        path = os.path.realpath(os.path.join(sp, fname))
        root = _read_xml(path)[0] if path.startswith(home) else None
        if root is None:
            unread.append(fname)
        else:
            roots.append((fname, root))
    return roots, unread


def _dialogs(fname: str, root: ET.Element) -> Iterator[Tuple[str, ET.Element]]:
    """Each dialog in one file with words that say which it is. A field id has
    to be unique within its own dialog only."""
    if fname == "PluginConfig.xml":
        yield "the Configure dialog", root
        return
    kind = _ITEMS[fname][1]
    for item in root:
        for dialog in item.iter("ConfigUI"):
            yield (f"the dialog of {kind} '{item.get('id')}'" if item.get("id")
                   else f"the {item.tag} dialog"), dialog


def check_xml(sp: str) -> Tuple[List[Dict[str, Any]], List[str]]:
    """(findings, files checked) for one Server Plugin folder."""
    findings: List[Dict[str, Any]] = []
    checked: List[str] = []
    called: Dict[Tuple[str, str], List[str]] = {}

    def _add(fname, severity, rule, message, **extra):
        findings.append({"file": fname, "severity": severity, "rule": rule,
                         "message": message, **extra})

    for fname in XML_FILES:
        path = os.path.join(sp, fname)
        if not os.path.isfile(path):
            continue
        checked.append(fname)
        root, why, line = _read_xml(path)
        if root is None:
            _add(fname, "error", "xml_parse_error",
                 f"{fname} could not be read as XML, so nothing in it was checked: {why}",
                 **({"line": line} if line else {}))
            continue

        for source, part in [(fname, root)] + _templates(sp, root)[0]:
            for name, owner in _named_methods(part):
                owners = called.setdefault((source, name), [])
                if owner and owner not in owners:
                    owners.append(owner)

        if fname in _ITEMS:
            tag, kind = _ITEMS[fname]
            for item_id in _repeated(root.iter(tag)):
                _add(fname, "error", "duplicate_id",
                     f"More than one {kind} has the id '{item_id}'. Indigo needs each id once "
                     f"and may drop one of them without saying so. Give each its own id.")

        for where, dialog in _dialogs(fname, root):
            borrowed, unread = _templates(sp, dialog)
            fields = [f for part in [dialog] + [r for _, r in borrowed] for f in part.iter("Field")]
            for field_id in _repeated(fields):
                _add(fname, "error", "duplicate_field_id",
                     f"The field id '{field_id}' is used more than once in {where}. Indigo "
                     f"will not open a dialog that repeats an id. Give each field its own id.")
            for template in unread:
                _add(fname, "warning", "template_not_read",
                     f"{where[0].upper()}{where[1:]} takes fields from '{template}', which could "
                     f"not be read, so its fields were not checked.")
            ids = {f.get("id") for f in fields}
            # A serialport field is several fields once Indigo has drawn it.
            ports = tuple(f"{f.get('id')}_" for f in fields if f.get("type") == "serialport")
            for field in fields:
                target = field.get("visibleBindingId")
                if target and target not in ids and not unread and not target.startswith(ports):
                    _add(fname, "error", "binding_to_no_field",
                         f"Field '{field.get('id')}' in {where} is shown or hidden by the field "
                         f"'{target}', which that dialog does not have, so it may never be "
                         f"shown. Correct its visibleBindingId.")

        if fname == "Devices.xml":
            _check_states(root, _add)
        if fname == "Actions.xml":
            for action in root.iter("Action"):
                ui_path = action.get("uiPath", "")
                if " " in ui_path:
                    _add(fname, "error", "uipath_has_spaces",
                         f"Action '{action.get('id', '?')}' has the uiPath '{ui_path}'. A space "
                         f"there crashes the Indigo client. Write it without spaces, as in "
                         f"DeviceActions.")

    if called:
        methods = plugin_methods(sp)
        findings.extend(methods.findings)
        missing = {key: owners for key, owners in called.items()
                   if methods.known and key[1] not in methods.names}
        lost_file, lost_line = methods.lost
        if missing and lost_file:
            _add(lost_file, "info", "methods_not_checked",
                 "The Plugin class is built here from something this check cannot follow, so it "
                 "cannot tell whether the plugin has these methods, which the XML files name: "
                 + ", ".join(dict.fromkeys(name for _, name in missing)) + ".", line=lost_line)
        else:
            for (fname, name), owners in missing.items():
                shown = ", ".join(owners[:5]) + (f" and {len(owners) - 5} more"
                                                 if len(owners) > 5 else "")
                _add(fname, "warning", "method_not_found",
                     f"The method '{name}'" + (f", named by {shown}," if shown else "")
                     + " was not found in the plugin's own files. Unless a base class supplies "
                       "it, Indigo has nothing to call. Add the method or correct the name.")
    return findings, checked


def _check_states(root: ET.Element, _add) -> None:
    for device in root.iter("Device"):
        kind = device.get("id", "?")
        states = list(device.iter("State"))
        for state_id in _repeated(states):
            _add("Devices.xml", "error", "duplicate_state_id",
                 f"Device type '{kind}' has more than one state with the id '{state_id}'. Only "
                 f"one of them can be kept. Give each state its own id.")
        for state_id in dict.fromkeys(s.get("id", "") for s in states):
            if not state_id:
                _add("Devices.xml", "error", "state_id_empty",
                     f"Device type '{kind}' has a state with no id. Give it one.")
            elif not _STATE_ID.fullmatch(state_id):
                _add("Devices.xml", "error", "state_id_invalid",
                     f"Device type '{kind}' has the state id '{state_id}', which Indigo cannot "
                     f"use. Start with a plain letter, then use only plain letters, digits, "
                     f"underscores and hyphens.")
            elif state_id == "batteryLevel":
                _add("Devices.xml", "error", "reserved_state_id",
                     f"Device type '{kind}' has the state id 'batteryLevel', a name Indigo keeps "
                     f"for itself, so the state would not appear. Use 'battery'.")


# ── node's report on a script block ─────────────────────────────────────────

_NODE_ERROR = re.compile(r"\w*Error\b.*:")


def _cut(text: str, around: int = 0) -> str:
    """At most _SOURCE_CHARS of a line, taken from round one column of it."""
    if len(text) <= _SOURCE_CHARS:
        return text
    start = max(0, min(around - _SOURCE_CHARS // 2, len(text) - _SOURCE_CHARS))
    end = start + _SOURCE_CHARS
    return ("..." if start else "") + text[start:end] + ("..." if end < len(text) else "")


def read_node_error(stderr: str, script_path: str, body_line: int) -> Dict[str, Any]:
    """What `node --check` said, as {error, line, source}. `body_line` is the
    page line the script text starts on. node writes the file and line number,
    the source line, a caret under the fault, then the error itself."""
    lines = (stderr or "").splitlines()
    out: Dict[str, Any] = {}
    name = os.path.basename(script_path)
    at = next((i for i, text in enumerate(lines)
               if re.search(re.escape(name) + r":\d+$", text)), None)
    rest = lines
    if at is not None:
        out["line"] = body_line + int(lines[at].rsplit(":", 1)[1]) - 1
        source = lines[at + 1] if at + 1 < len(lines) else ""
        caret = lines[at + 2] if at + 2 < len(lines) else ""
        marked = "^" in caret and set(caret) <= set(" \t^~")
        if marked or len(source) <= _SOURCE_CHARS:
            if source.strip():
                out["source"] = _cut(source, caret.find("^")).strip()
        else:
            # node stops marking at about 1,020 characters. The start of the
            # line would pass for the faulty part, so it is not given.
            out["note"] = (
                "The fault is more than 1,000 characters along this line, further than node "
                "marks the place, so the source is left out." if len(caret) >= 1000 else
                "node did not mark where on this long line the fault is, so the source is left "
                "out.")
        rest = lines[at + 2:]
    said = next((text for text in rest if _NODE_ERROR.match(text)), None)
    if said is None:
        # node words it another way: give the start of what it did say.
        said = " ".join(_cut(text.strip()) for text in rest
                        if text.strip() and name not in text)[:3 * _SOURCE_CHARS]
    out["error"] = _cut(said) if said else "node refused the script and gave no reason"
    return out


# ── The rules for plugin.py ─────────────────────────────────────────────────

_VERSION = r"Indigo \d{4}\.\d+"
_VERSION_PATH = re.compile(
    rf"/{_VERSION}(?:/(?!\d{{4}}\.)|[\"']|\.app\b|$)"           # .../Indigo 2025.2/Logs
    rf"|^{_VERSION}/(?!\d{{4}}\.)")                              # Indigo 2025.2/Logs
_VERSION_FOLDER = re.compile(_VERSION)
_VERSION_THEN_SPACE = re.compile(rf"/{_VERSION}(?=\s)")
_PATH_START = re.compile(r"(?:^|[\s=])~?/")


def _joined_parts(nodes: List[ast.AST]) -> Set[int]:
    """ids of the values that are joined into a path, where a folder's name on
    its own is part of a path and not just words."""
    parts: List[ast.expr] = []
    for node in nodes:
        if isinstance(node, ast.Call) and _last_name(node.func) in ("join", "joinpath", "Path"):
            parts += node.args
        elif isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
            parts += [node.left, node.right]
    return {id(part) for part in parts}


def _names_a_version(node: ast.Constant, joined: Set[int]) -> bool:
    text = node.value.decode("latin-1") if isinstance(node.value, bytes) else node.value
    if not isinstance(text, str) or "Indigo " not in text:
        return False
    if _VERSION_PATH.search(text) or (id(node) in joined and _VERSION_FOLDER.fullmatch(text)):
        return True
    # "open /x/Indigo 2025.2 now" is a path, "macOS/Indigo 2025.2 is needed" is
    # not: before a space, the path has to be seen to start with a slash.
    return any(_PATH_START.search(re.split(r"[\"'\n]", text[:m.end()])[-1])
               for m in _VERSION_THEN_SPACE.finditer(text))


def _plain_name(name: str) -> str:
    return name if name.startswith("_") else name.replace("_", "").lower()


def _is_self_sleep(node: ast.AST) -> bool:
    return (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
            and node.func.attr == "sleep" and _last_name(node.func.value) == "self")


def _caught(handler: ast.ExceptHandler) -> Set[str]:
    """The names of what this handler catches, "" standing for a bare except."""
    if handler.type is None:
        return {""}
    kinds = handler.type.elts if isinstance(handler.type, ast.Tuple) else [handler.type]
    return {_last_name(kind) for kind in kinds}


def _leaves(handler: ast.ExceptHandler) -> bool:
    return (any(isinstance(n, (ast.Raise, ast.Return)) for n in _inside(handler))
            or any(isinstance(n, ast.Break) for n in _inside(handler, _SCOPES + _LOOPS)))


class _Swallow(NamedTuple):
    """A handler that catches StopThread and carries on, and what may yet end
    the loop: self.sleep() raises again at once when the plugin is stopping."""
    handler: ast.ExceptHandler
    start: int                  # the line of its try
    missed: Set[int]            # ids of the sleeps that are not reached after it
    skips: bool                 # it goes straight to the next pass


def _loop_ends(loop: ast.AST, swallow: _Swallow, sleeps: List[ast.Call]) -> bool:
    """True when something in this loop can still end it after the swallow."""
    if any(isinstance(n, ast.Attribute) and n.attr in ("stopThread", "stop_thread")
           for n in ast.walk(loop)):
        return True
    if isinstance(loop, ast.While):
        set_here = {_last_name(n) for n in _inside(swallow.handler)
                    if isinstance(getattr(n, "ctx", None), ast.Store)}
        if set_here & {_last_name(n) for n in ast.walk(loop.test)} - {""}:
            return True
    return any(id(s) not in swallow.missed and (not swallow.skips or s.lineno < swallow.start)
               for s in sleeps)


def _follow_stops(body: List[ast.stmt], found: List[ast.ExceptHandler]
                  ) -> Tuple[List[ast.Call], List[_Swallow]]:
    """(each self.sleep() that can raise StopThread out of these statements,
    each swallow whose loop is further out). Adds to `found` the handlers that
    leave a while loop with nothing to end it. A for loop ends by itself, so a
    swallow in one is judged by the loop round it."""
    sleeps: List[ast.Call] = []
    held: List[_Swallow] = []

    def _go(statements):
        inner, swallows = _follow_stops(statements, found)
        held.extend(swallows)
        return inner

    for node in body:
        if isinstance(node, _FUNCTIONS + (ast.ClassDef,)):
            continue
        if isinstance(node, ast.Try):
            tried = _go(node.body)
            in_handlers = [_go(h.body) for h in node.handlers]
            other = [s for part in in_handlers for s in part] + _go(node.orelse)
            last = _go(node.finalbody)
            catcher = next((i for i, h in enumerate(node.handlers) if _caught(h) & {
                "", "StopThread", "BaseException", "Exception"}), None)
            if tried and catcher is not None:
                handler = node.handlers[catcher]
                if not ("StopThread" in _caught(handler) or _leaves(handler)
                        or in_handlers[catcher] or last):
                    held.append(_Swallow(
                        handler, node.lineno, {id(s) for s in tried + other},
                        any(isinstance(n, ast.Continue)
                            for n in _inside(handler, _SCOPES + _LOOPS))))
                if not any(isinstance(n, ast.Raise) for n in _inside(handler)):
                    tried = []
            sleeps += tried + other + last
            continue
        before = len(held)
        here: List[ast.Call] = []
        for _, value in ast.iter_fields(node):
            if isinstance(value, list) and value and isinstance(value[0], ast.stmt):
                here += _go(value)
            else:
                for part in value if isinstance(value, list) else [value]:
                    if isinstance(part, ast.match_case):
                        here += _go(part.body)
                    elif isinstance(part, ast.AST):
                        here += [n for n in ast.walk(part) if _is_self_sleep(n)]
        if isinstance(node, _LOOPS):
            on = [s for s in held[before:] if not _loop_ends(node, s, here)]
            del held[before:]
            if isinstance(node, ast.While):
                found.extend(s.handler for s in on)
            else:
                held.extend(s._replace(skips=False) for s in on)
        sleeps += here
    return sleeps, held


def _time_sleep_names(tree: ast.Module) -> Tuple[Set[str], Set[str]]:
    """(names the time module goes by, names time.sleep itself goes by)"""
    modules, functions = set(), set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.update(a.asname or a.name for a in node.names if a.name == "time")
        elif isinstance(node, ast.ImportFrom) and node.module == "time":
            functions.update(a.asname or a.name for a in node.names if a.name == "sleep")
    return modules, functions


def _own_names(tree: ast.Module) -> Set[str]:
    """Names the file defines or imports, so no longer Python's built-in."""
    names = {a.asname or a.name for node in ast.walk(tree)
             if isinstance(node, ast.ImportFrom) and node.module != "io" for a in node.names}
    names.update(n.name for n in _inside(tree) if isinstance(n, _FUNCTIONS))
    names.update(_last_name(t) for targets, _ in _bindings(_inside(tree)) for t in targets)
    return names


def _is_path(node: ast.AST, paths: Set[str]) -> bool:
    """True for what can be seen to be a pathlib Path: Path(...), something
    taken from one, or a name in `paths`."""
    while True:
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
            node = node.left
        elif isinstance(node, ast.Call):
            if _last_name(node.func) == "Path":
                return True
            node = node.func
        elif _last_name(node) in paths:
            return True
        elif isinstance(node, ast.Attribute):
            node = node.value
        else:
            return False


def _path_names(nodes: List[ast.AST]) -> Set[str]:
    """Names the file gives to a Path, by setting them or by an annotation."""
    paths = {node.arg for node in nodes if isinstance(node, ast.arg)
             and node.annotation is not None and _last_name(node.annotation) == "Path"}
    for targets, value in _bindings(nodes):
        if _is_path(value, set()):
            paths.update(_last_name(t) for t in targets)
    return paths - {""}


# Where each call takes its mode and its encoding: open(file, mode, buffering,
# encoding), path.open(mode, buffering, encoding), path.write_text(data, encoding).
_OPENS = {"open()": (1, 3), "path.open()": (0, 2), "read_text()": (None, 0),
          "write_text()": (None, 1)}


def _text_file_without_encoding(call: ast.Call, own: Set[str], paths: Set[str]) -> str:
    """What to call this call in a message when it opens a text file and does
    not say the encoding, else ""."""
    func = call.func
    kind = ""
    if isinstance(func, ast.Name):
        kind = "open()" if func.id == "open" and "open" not in own else ""
    elif isinstance(func, ast.Attribute) and func.attr in ("open", "read_text", "write_text"):
        if func.attr == "open" and _last_name(func.value) == "io":
            kind = "open()"
        elif _is_path(func.value, paths):
            kind = "path.open()" if func.attr == "open" else f"{func.attr}()"
    if not kind:
        return ""
    given = {k.arg: k.value for k in call.keywords}
    if None in given or any(isinstance(a, ast.Starred) for a in call.args):
        return ""                                   # passed on from elsewhere: cannot tell
    mode_at, encoding_at = _OPENS[kind]
    encoding = call.args[encoding_at] if len(call.args) > encoding_at else given.get("encoding")
    if encoding is not None and not (isinstance(encoding, ast.Constant)
                                     and encoding.value is None):
        return ""
    if mode_at is not None:
        mode = call.args[mode_at] if len(call.args) > mode_at else given.get("mode")
        if mode is not None and not (isinstance(mode, ast.Constant)
                                     and isinstance(mode.value, str) and "b" not in mode.value):
            return ""
    return kind.replace("path.", "")


def _is_main_guard(node: ast.AST) -> bool:
    return (isinstance(node, ast.If) and isinstance(node.test, ast.Compare)
            and _last_name(node.test.left) == "__name__")


def _checks_whose_device(method) -> bool:
    """True when a deviceUpdated tests the pluginId or id of a device it was
    given, or something it worked out from one."""
    args = method.args
    given = (args.posonlyargs + args.args)[1:] + args.kwonlyargs + [args.vararg, args.kwarg]
    devices = {a.arg for a in given if a}
    whose: Set[str] = set()

    def _uses(node, names):
        return any(isinstance(n, ast.Name) and n.id in names for n in ast.walk(node))

    def _asks(node):
        return _uses(node, whose) or any(
            isinstance(n, ast.Attribute) and n.attr in ("pluginId", "plugin_id", "id")
            and _uses(n.value, devices) for n in ast.walk(node))

    nodes = list(ast.walk(method))
    size = -1
    while size != len(devices) + len(whose):        # until no more names turn up
        size = len(devices) + len(whose)
        for targets, value in _bindings(nodes):
            into = whose if _asks(value) else devices if _uses(value, devices) else None
            if into is not None:
                into.update(n.id for t in targets for n in ast.walk(t) if isinstance(n, ast.Name))
    tests = [n if isinstance(n, ast.Compare) else n.test for n in nodes
             if isinstance(n, (ast.Compare, ast.If, ast.IfExp, ast.While))]
    return any(_asks(test) for test in tests)


def _opening_comment(lines: List[str]) -> str:
    """The comment lines before the first line of code, however many there are."""
    head = []
    for text in lines:
        if text.strip() and not text.lstrip().startswith("#"):
            break
        head.append(text)
    return "\n".join(head)


def lint_plugin(sp: str) -> Tuple[List[Dict[str, Any]], int]:
    """(findings, number of lines) for plugin.py in one Server Plugin folder."""
    src = read_python(os.path.join(sp, "plugin.py"))
    findings: List[Dict[str, Any]] = []

    def _add(line, severity, rule, message):
        findings.append({"file": "plugin.py", "line": line, "severity": severity,
                         "rule": rule, "message": message})

    head = _opening_comment(src.lines)
    absent = [tag for tag in ("Filename", "Description", "Author", "Version")
              if f"{tag}:" not in head]
    if absent:
        _add(1, "info", "header_missing",
             f"The comment at the top of the file does not give: {', '.join(absent)}. The "
             f"plugin runs without that; add it so a reader can tell which version this is.")
    if src.tree is None:
        findings.insert(0, _parse_finding(
            "plugin.py", src, "Indigo cannot start the plugin like this, and none of the rules "
                              "about its code were checked."))
        return findings, len(src.lines)

    tree = src.tree
    nodes = list(ast.walk(tree))
    own = _own_names(tree)
    paths = _path_names(nodes)
    joined = _joined_parts(nodes)
    time_modules, sleep_names = _time_sleep_names(tree)
    named_in_xml: Set[str] = set()
    for fname in XML_FILES:
        root = _read_xml(os.path.join(sp, fname))[0]
        if root is not None:
            for part in [root] + [r for _, r in _templates(sp, root)[0]]:
                named_in_xml.update(name for name, _ in _named_methods(part))
    main_only = {id(n) for top in tree.body if _is_main_guard(top) for n in ast.walk(top)}
    bare_text = {id(n.value) for n in nodes if isinstance(n, ast.Expr)}

    for node in nodes:
        if isinstance(node, ast.Call):
            if (isinstance(node.func, ast.Name) and node.func.id == "print"
                    and "print" not in own and id(node) not in main_only
                    and not any(k.arg in ("file", None) for k in node.keywords)):
                _add(node.lineno, "warning", "bare_print",
                     "print() carries no level and none of the plugin's log settings apply to "
                     "it. Use self.logger.info() instead.")
                continue
            opener = _text_file_without_encoding(node, own, paths)
            if opener:
                _add(node.lineno, "warning", "open_no_encoding",
                     f"{opener} is not told the encoding, and inside Indigo the default is plain "
                     "ASCII, so an accent or a degree sign in the file raises an error. Add "
                     "encoding=\"utf-8\".")
        elif (isinstance(node, ast.Constant) and id(node) not in bare_text
                and _names_a_version(node, joined)):
            _add(node.lineno, "error", "hardcoded_indigo_version",
                 "This path names one version of Indigo, so it points at the wrong folder after "
                 "an upgrade. Use indigo.server.getInstallFolderPath() instead.")

    subscribes = any(isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
                     and n.func.attr == "subscribeToChanges" for n in nodes)
    for cls in [n for n in nodes if isinstance(n, ast.ClassDef)]:
        for method in [n for n in cls.body if isinstance(n, _FUNCTIONS)]:
            name = _plain_name(method.name)
            if name in _INDIGO_CALLS or method.name in named_in_xml:
                for node in ast.walk(method):
                    if isinstance(node, ast.Global):
                        _add(node.lineno, "info", "global_in_callback",
                             f"{method.name}() is called by Indigo and uses the global "
                             f"{', '.join(node.names)}. Every thread of the plugin shares a "
                             f"global, so another can change it unseen. Keep the value on self "
                             f"instead.")
            if name == "runconcurrentthread":
                _check_thread(method, time_modules, sleep_names, _add)
            if name == "deviceupdated" and subscribes:
                writes = any(isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
                             and n.func.attr in _DEVICE_WRITES for n in ast.walk(method))
                if writes and not _checks_whose_device(method):
                    _add(method.lineno, "error", "missing_loop_guard",
                         f"{method.name}() writes to a device without checking whose device "
                         f"changed, so its own write can call it again without end. Return at "
                         f"the top when the new device's pluginId is self.pluginId.")
    findings.sort(key=lambda f: f["line"] or 0)
    return findings, len(src.lines)


def _check_thread(method, time_modules: Set[str], sleep_names: Set[str], _add) -> None:
    for node in _inside(method):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if ((isinstance(func, ast.Name) and func.id in sleep_names)
                or (isinstance(func, ast.Attribute) and func.attr == "sleep"
                    and isinstance(func.value, ast.Name) and func.value.id in time_modules)):
            _add(node.lineno, "warning", "time_sleep_in_thread",
                 f"{method.name}() waits with time.sleep(), which does not end when Indigo asks "
                 f"the plugin to stop. Use self.sleep() instead.")
    swallowed: List[ast.ExceptHandler] = []
    try:
        _follow_stops(method.body, swallowed)
    except RecursionError:
        _add(method.lineno, "warning", "thread_not_checked",
             f"{method.name}() is nested too deeply for this check to follow, so it was not "
             f"checked for an except that hides self.StopThread.")
        return
    for handler in swallowed:
        _add(handler.lineno, "warning", "stop_swallowed",
             f"This except in {method.name}() also catches self.StopThread, which self.sleep() "
             f"raises to stop the plugin. This check sees nothing else that ends the loop, so it "
             f"may go on when Indigo asks the plugin to stop. Put 'except self.StopThread: "
             f"raise' above it.")
