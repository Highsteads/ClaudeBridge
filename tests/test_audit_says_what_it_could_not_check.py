#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_audit_says_what_it_could_not_check.py
# Description: The audits and system checks name what they could not look at,
#              and never report "none", "clean" or 0 in its place.
# Author:      CliveS & Claude Opus 5.6
# Date:        22-12-2026
# Version:     1.0

import ast
import logging
import os
import plistlib
from collections import namedtuple
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

import mcp_server
from conftest import dispatch_tool
from mcp_server.common import battery, script_refs
from mcp_server.tools.audit import audit_handler as ah
from mcp_server.tools.home_status import home_status_handler as hs
from mcp_server.tools.system_tools import system_tools_handler as sth

LOG = logging.getLogger("test-audit")


class Coll:
    """An Indigo collection: iterating gives objects, indexing takes an id or
    an object, and a device never saved answers `in` but is not iterated."""

    def __init__(self, items=(), hidden=(), broken=False):
        self._by_id = {i.id: i for i in items}
        self._hidden, self._broken = set(hidden), broken

    def _check(self):
        if self._broken:
            raise RuntimeError("no answer from the server")

    def __iter__(self):
        self._check()
        return iter(self._by_id.values())

    def __len__(self):
        self._check()
        return len(self._by_id) + len(self._hidden)

    def __contains__(self, key):
        self._check()
        return getattr(key, "id", key) in self._by_id or key in self._hidden

    def __getitem__(self, key):
        self._check()
        return self._by_id[getattr(key, "id", key)]


def _obj(i, name="", **kw):
    return SimpleNamespace(**{"id": i, "name": name or f"thing {i}", "enabled": True, **kw})


def _dev(i, name="", **kw):
    return _obj(i, name, **{"pluginId": "com.example.p", "states": {}, "errorState": "",
                            "address": "", "lastChanged": datetime.now(), **kw})


def _var(i, name, value="on"):
    return SimpleNamespace(id=i, name=name, value=value, readOnly=False)


def _indigo(tmp_path, get_dependencies=lambda vid: {}, **colls):
    install = tmp_path / "Indigo 2025.2"
    install.mkdir(exist_ok=True)
    fake = SimpleNamespace(
        server=SimpleNamespace(getInstallFolderPath=lambda: str(install)),
        variable=SimpleNamespace(getDependencies=get_dependencies),
        device=SimpleNamespace(getGroupList=lambda i: [i]))
    for name in ("devices", "variables", "triggers", "schedules", "actionGroups",
                 "controlPages"):
        setattr(fake, name, colls.get(name, Coll()))
    return fake


@pytest.fixture()
def house(tmp_path, monkeypatch):
    """Put a fake indigo in every module; returns a function taking collections."""
    scripts = tmp_path / "Python Scripts"
    scripts.mkdir()

    def _install(**kw):
        fake = _indigo(tmp_path, **kw)
        for mod in (ah, sth, hs, script_refs):
            monkeypatch.setattr(mod, "indigo", fake)
        return fake
    _install.scripts = scripts
    _install.audit = lambda check, **args: dispatch_tool(
        tmp_path, "audit", {"check": check, **args},
        audit_handler=ah.AuditHandler(None, logger=LOG),
        system_tools_handler=sth.SystemToolsHandler(None, logger=LOG))
    return _install


# ── every method the handlers call is there ─────────────────────────────────

def _missing_self_calls(tree):
    """self.x() calls in a class with no base outside this file's own bases,
    where nothing in the class or its known bases defines x."""
    from mcp_server.tools.base_handler import BaseToolHandler
    out = []
    for cls in (n for n in ast.walk(tree) if isinstance(n, ast.ClassDef)):
        if [getattr(b, "id", None) for b in cls.bases] != ["BaseToolHandler"]:
            continue
        have = set(dir(BaseToolHandler))
        for node in ast.walk(cls):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                have.add(node.name)
            elif isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
                have.add(node.id)
            elif (isinstance(node, ast.Attribute) and isinstance(node.ctx, ast.Store)
                  and getattr(node.value, "id", None) == "self"):
                have.add(node.attr)
        out += [f"{cls.name}.{n.func.attr} (line {n.lineno})" for n in ast.walk(cls)
                if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
                and getattr(n.func.value, "id", None) == "self" and n.func.attr not in have]
    return out


_HANDLERS = sorted(p for p in (Path(mcp_server.__file__).parent / "tools").rglob("*.py")
                   if "(BaseToolHandler)" in p.read_text(encoding="utf-8"))


@pytest.mark.parametrize("path", _HANDLERS, ids=lambda p: p.name)
def test_every_self_method_a_handler_calls_exists(path):
    assert _missing_self_calls(ast.parse(path.read_text(encoding="utf-8"))) == []


def test_the_method_check_can_fail():
    names = {p.name for p in _HANDLERS}
    assert {"audit_handler.py", "system_tools_handler.py"} <= names
    bad = ast.parse("class H(BaseToolHandler):\n    def a(self):\n        self.gone()\n")
    assert _missing_self_calls(bad) == ["H.gone (line 3)"]


# ── unused variables ────────────────────────────────────────────────────────

def test_an_unused_variable_is_listed(house):
    house(variables=Coll([_var(731000001, "nobody_uses_me"), _var(731000002, "by_name"),
                          _var(7310003, "short_id"), _var(731000004, "in_a_trigger")]),
          get_dependencies=lambda vid: {"triggers": [{"ID": 9, "Name": "T"}]
                                        if vid == 731000004 else [], "devices": []})
    (house.scripts / "a.py").write_text('x = indigo.variables["by_name"]\ny = 7310003\n')
    out = house.audit("variables")
    assert [v["name"] for v in out["unreferenced"]] == ["nobody_uses_me"]
    assert out["unreferenced_count"] == 1 and out["dependency_check_failed"] == 0


@pytest.mark.parametrize("raises", [True, False])
def test_a_failed_dependency_check_is_counted_and_never_zero(house, raises):
    def broken(vid):
        if raises:
            raise RuntimeError("no")
    house(variables=Coll([_var(731000001, "a1"), _var(731000002, "b1")]),
          get_dependencies=broken)
    out = house.audit("variables")
    assert out["unreferenced_count"] is None and out["unreferenced"] == []
    assert out["dependency_check_failed"] == 2
    assert "could not" in out["not_checked"]


def test_a_script_that_cannot_be_read_is_named_in_the_variable_audit(house):
    house(variables=Coll([_var(731000001, "a1")]))
    os.symlink(house.scripts / "nowhere.py", house.scripts / "Gone.py")
    (house.scripts / "Locked.py").write_text("x = 1\n")
    (house.scripts / "Locked.py").chmod(0)
    if os.access(house.scripts / "Locked.py", os.R_OK):
        pytest.skip("this user can read every file")
    out = house.audit("variables")
    assert out["scripts_not_read"] == ["Locked.py"]
    assert "not read" in out["not_checked"] or "could not" in out["not_checked"]


# ── batteries ───────────────────────────────────────────────────────────────

@pytest.mark.parametrize("states,native,want", [
    ({"batteryPct": 5.0}, None, 5),
    ({"batteryPct": 0}, None, None),
    ({}, 0, None),
    ({"battery": 0}, 12, 12),           # a real figure beats a bare 0
    ({"battery": "unknown"}, 40, 40),
    ({"battery": 0.4}, None, 1),
    ({"battery": float("nan")}, None, None),
    ({"battery": float("inf")}, None, None),
    ({"battery": 1, "batteryLow": False}, None, None),      # a flag: not low
    ({"batteryLow": False}, 1, 1),      # Indigo's own figure is always a percentage
])
def test_battery_readings(states, native, want):
    dev = SimpleNamespace(states=states)
    if native is not None:
        dev.batteryLevel = native
    assert battery.battery_pct(dev) == want


def test_a_device_at_nought_is_listed_apart(house):
    house(devices=Coll([_dev(1, "Low", states={"batteryPct": 5}),
                        _dev(2, "Nought", states={"batteryLevel": 0}),
                        _dev(3, "Native nought", batteryLevel=0),
                        _dev(4, "Odd", states={"battery": 255}),
                        _dev(5, "Fine", states={"battery": 80}),
                        _dev(6, "Flag says fine", states={"battery": 0, "batteryLow": False}),
                        _dev(7, "No battery")]))
    out = house.audit("low_battery")
    assert [d["name"] for d in out["devices"]] == ["Low"] and out["count"] == 1
    assert {d["name"] for d in out["reported_zero"]} == {"Nought", "Native nought"}
    assert "flat" in out["reported_zero_note"] and "mains" in out["reported_zero_note"]
    assert [d["name"] for d in out["unusable_reading"]] == ["Odd"]
    assert "0%" in out["rule"]
    home = house.audit("home")
    assert home["summary"]["low_battery_devices"] == 1
    assert home["summary"]["battery_reported_zero"] == 2


def test_a_device_whose_states_cannot_be_read_does_not_look_fine(house):
    class Broken:
        id, name, pluginId, enabled = 9, "Broken", "p", True

        @property
        def states(self):
            raise RuntimeError("no")
    house(devices=Coll([Broken()]))
    assert [d["name"] for d in house.audit("low_battery")["unusable_reading"]] == ["Broken"]


def test_home_status_names_the_devices_at_nought(house, tmp_path):
    house(devices=Coll([_dev(2, "Nought", states={"batteryLevel": 0}),
                        _dev(3, "Off", states={"battery": 0}, enabled=False)]))
    handler = hs.HomeStatusHandler(data_provider=None, logger=LOG)
    alerts = dispatch_tool(tmp_path, "home_status", {}, home_status_handler=handler)["alerts"]
    assert [d["name"] for d in alerts["battery_reported_zero"]] == ["Nought"]
    text = dispatch_tool(tmp_path, "home_status",
                         {"section": "report", "report_sections": ["alerts"]},
                         home_status_handler=handler)["report"]
    assert "No alerts." not in text
    assert "Nought" in text and "Off" not in text


class _NoErrorState:
    """A device that will not say whether it is in error, with a battery figure
    that means nothing."""
    id, name, pluginId, enabled = 9, "Mute", "p", True
    states, lastChanged = {"battery": 255}, datetime.now()

    def __init__(self, exc=AttributeError):
        self._exc = exc

    @property
    def errorState(self):
        raise self._exc("no")


@pytest.mark.parametrize("exc", [AttributeError, RuntimeError])
def test_home_status_does_not_call_a_device_it_could_not_read_healthy(house, tmp_path, exc):
    fake = house(devices=Coll([_NoErrorState(exc), _dev(1, "Bad", errorState="offline")]))
    handler = hs.HomeStatusHandler(data_provider=None, logger=LOG)

    def ask(**args):
        return dispatch_tool(tmp_path, "home_status", args, home_status_handler=handler)
    report = {"section": "report", "report_sections": ["alerts"]}
    whole = ask(include_devices=True)
    assert [d["name"] for d in whole["alerts"]["devices_in_error"]] == ["Bad"]
    unread = whole["alerts"]["could_not_read"]
    assert {k: [d["name"] for d in v["devices"]] for k, v in unread.items()} == {
        "error_state": ["Mute"], "battery": ["Mute"]}
    mute = [d for d in whole["devices"]["other"] if d["name"] == "Mute"][0]
    assert mute["error_state_not_read"] is True
    fake.devices = Coll([_NoErrorState(exc)])
    text = ask(**report)["report"]
    assert "No alerts." not in text
    assert "could not be checked** for errors: Mute" in text
    assert "could not be checked** for a low battery: Mute" in text
    fake.devices = Coll([_dev(1, "Fine", states={"battery": 80})])
    assert "No alerts." in ask(**report)["report"]
    assert "could_not_read" not in ask()["alerts"]


@pytest.mark.parametrize("which", ["errorState", "battery"])
def test_one_kind_of_unread_device_is_enough_to_withhold_all_well(house, tmp_path, which):
    dev = _NoErrorState()
    if which == "errorState":
        dev.states = {}
    else:
        dev = _dev(9, "Odd", states={"battery": 255})
    house(devices=Coll([dev]))
    text = dispatch_tool(tmp_path, "home_status",
                         {"section": "report", "report_sections": ["alerts"]},
                         home_status_handler=hs.HomeStatusHandler(None, logger=LOG))["report"]
    assert "No alerts." not in text and "could not be checked" in text


# ── devices that never changed ──────────────────────────────────────────────

def test_a_device_that_never_changed_has_no_age(house):
    now = datetime.now()
    house(devices=Coll([_dev(1, "Never", lastChanged=datetime(2000, 1, 1)),
                        _dev(2, "Old", lastChanged=now - timedelta(days=40)),
                        _dev(3, "Older", lastChanged=now - timedelta(days=90)),
                        _dev(4, "Epoch never", lastChanged=0),
                        _dev(5, "Unknown", lastChanged=None)]))
    out = house.audit("stale", days=30)
    assert [d["name"] for d in out["devices"]][:2] == ["Older", "Old"]
    never = [d for d in out["devices"] if d.get("never_changed")]
    assert {d["name"] for d in never} == {"Never", "Epoch never"}
    assert all(d["last_changed"] is None and d["days_since_change"] is None for d in never)
    assert out["never_changed_count"] == 2
    assert [d["name"] for d in out["could_not_read"]] == ["Unknown"]


def test_a_device_whose_error_state_cannot_be_read_is_counted(house):
    class Broken:
        id, name, pluginId, enabled = 9, "Broken", "p", True
        states, lastChanged = {}, datetime.now()

        @property
        def errorState(self):
            raise RuntimeError("no")
    house(devices=Coll([Broken(), _dev(1, "Bad", errorState="offline")]))
    out = house.audit("errors")
    assert out["count"] == 1 and [d["name"] for d in out["could_not_read"]] == ["Broken"]


# ── scripts ─────────────────────────────────────────────────────────────────

SCRIPT = '''
import indigo
LAMP_DEVICE = 731500001
DEVICE_IDS = [731500002, 731500003]
ROOM_DEVICES = {"kitchen": 731500004, 731500005: "hall"}
PHONE = 447700900123
TIMEOUT_MS = 86400000
PAGE_SIZE = 1048576
indigo.device.turnOn(731500006, duration=600000)
indigo.variable.updateValue(7315007, "on")
indigo.actionGroup.execute(731500008)
indigo.triggers[731500009]
if dev.id == 731500010:
    print(1 << 20, 12345678)
plugin.executeAction("go", deviceId=731500011)
text = "%%v:731500012%%"
moved = indigo.device.moveToFolder(731500013, value=731500099)
FOLDER_ID = 731500098
HALL = 731500014
indigo.device.turnOff(HALL)
'''


def test_the_scanner_tells_an_id_from_another_number():
    ids, possible = script_refs.ids_in_script(SCRIPT)
    assert ids == {731500000 + n for n in range(1, 15) if n != 7} | {7315007}
    assert {447700900123, 86400000, 1048576, 12345678, 731500099, 731500098} <= set(possible)
    assert not ids & set(possible)
    assert possible[447700900123] == 6


# Numbers a script may well hold that are no ids of Indigo's.
NOT_IDS = '''
COLOURS = {"warm": 0xFFB46B, "cool": 0xC9E2FF}
WARM_WHITE = 0xFFB46B
DEVICE_COLOURS = {"hall": 0xC9E2FE}
CHAT_ID = 123456789
DEVICE_ACCOUNT_ID = 123456788
PEOPLE = {"ann": 447700900123}
MPAN = 123456789012
START = 1766390401
SCHEDULE_START = 1766390402
DEVICE_SERIAL = 123456787
ACTION_CODE_ID = 123456786
DEVICE_WAIT = 612345
DEVICE_REST = 12000000
VARIABLE_BIG = 447700900124
SOMETHING_ID = 123456785
send(chat_id=123456784)
if user.id == 123456783: pass
'''


def test_a_number_nothing_says_is_an_id_is_only_possible(house):
    ids, possible = script_refs.ids_in_script(NOT_IDS)
    assert ids == set()
    assert len(possible) == 17 and possible[0xFFB46B] == 2
    house(devices=Coll([_dev(731500001)]))
    (house.scripts / "Numbers.py").write_text(NOT_IDS)
    out = house.audit("orphaned_scripts")
    assert out["orphaned"] == [] and out["orphaned_count"] == 0
    assert out["possible"][0]["lines"] == [2, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16,
                                           17, 18]
    clash = house.audit("conflicts")
    assert clash["summary"]["orphaned_script_refs"] == 0
    assert clash["summary"]["total_conflicts"] == 0
    refs = clash["automation_conflicts"]
    assert refs["orphaned_script_refs"] == []
    assert refs["possible_script_refs"][0]["script"] == "Numbers.py"
    assert "447700900123" not in str(clash) + str(out)


@pytest.mark.parametrize("word", (
    "serial hex mac phone meter chat account user site folder code pin password token key "
    "epoch start expires colours colour bytes size seconds minutes hours days").split())
def test_a_word_for_something_else_outweighs_the_word_device(word):
    ids, possible = script_refs.ids_in_script(f"DEVICE_{word.upper()} = 731500001")
    assert ids == set() and set(possible) == {731500001}


@pytest.mark.parametrize("line", [
    "indigo.devices[{n}]", "indigo.devices.get({n})", "indigo.devices['{n}']",
    "indigo.actionGroup.execute({n})", "act('go', deviceId={n})", "t = '%%v:{n}%%'",
    "DEVICE_IDS = ['{n}']", "VAR_ENERGY_COST_ID = {n}", "hallTrigger: int = {n}",
    "ROOM_DEVICES = {{'hall': {n}}}", "X = {{'device_id': {n}}}", "if new_dev.id == {n}: pass",
    "if {n} in indigo.schedules: pass", "def f(dev_id={n}): pass",
    "\ufeffindigo.device.turnOn({n})", "LAMP = {n}\nindigo.device.turnOn(LAMP)",
    "LAMP: int = {n}\nif dev.id == LAMP: pass"])
def test_a_number_used_or_named_as_an_id_is_one(line):
    assert script_refs.ids_in_script(line.format(n=731500001)) == ({731500001}, {})


@pytest.mark.parametrize("number", [250000, 731000, 10 ** 11 + 1])
def test_a_number_the_code_uses_as_an_id_needs_no_look_of_one(number):
    for line in (f"indigo.devices[{number}]", f"act('go', deviceId={number})"):
        assert script_refs.ids_in_script(line)[0] == {number}


@pytest.mark.parametrize("again", ["n = 5", "def f(n): pass", "for n in x: pass"])
def test_a_name_used_for_two_things_says_nothing(again):
    ids, possible = script_refs.ids_in_script(
        f"n = 447700900\n{again}\nindigo.device.turnOn(n)")
    assert ids == set() and set(possible) == {447700900}


@pytest.mark.parametrize("source", ["x = " + "(" * 5000 + ")" * 5000, "x = 1\0", "def (:", "x = '\ud800'",
    "x" + ".a" * 20000], ids=["nested", "null", "syntax", "surrogate", "deep"])
def test_a_script_python_cannot_parse_is_a_value_error(source):
    with pytest.raises(ValueError):
        script_refs.ids_in_script(source)


def test_the_id_of_a_control_page_is_not_dead_and_live_numbers_are_not_possible(house):
    house(devices=Coll([_dev(731500001)]), controlPages=Coll([_obj(731500030)]))
    (house.scripts / "P.py").write_text(
        "PAGE = {'device': 731500030}\nLAMP = 731500001\nOTHER = 731500044\n")
    out = house.audit("orphaned_scripts")
    assert out["orphaned"] == [] and out["possible"][0]["lines"] == [3]


class _Narrow(Coll):
    """Answers for ids that fit 32 bits and raises for a longer number."""

    def __contains__(self, key):
        if isinstance(key, int) and key > 2 ** 32:
            raise OverflowError("too big")
        return super().__contains__(key)


def test_a_number_indigo_could_not_be_asked_about_is_named(house):
    house(devices=_Narrow([_dev(731500001)]))
    (house.scripts / "Big.py").write_text(
        "indigo.devices[447700900123]\nindigo.devices[731500077]\nPHONE = 447700900125\n")
    out = house.audit("orphaned_scripts")
    assert out["orphaned_count"] is None and out["ids_not_judged"] == [447700900123]
    assert out["orphaned"][0]["dead_ids"] == [731500077]
    assert out["possible"][0]["lines"] == [3]
    assert "collections_not_read" not in out
    clash = house.audit("conflicts")
    assert clash["ids_not_judged"] == [447700900123]
    assert clash["summary"]["orphaned_script_refs"] is None


def test_orphaned_scripts_reports_what_is_gone(house):
    house(devices=Coll([_dev(731500001)], hidden={731500002}),
          triggers=Coll([_obj(731500009)]), schedules=Coll([_obj(731500020)]),
          actionGroups=Coll([_obj(731500008)]))
    (house.scripts / "Live.py").write_text(
        "LAMP_DEVICE = 731500001\nOTHER_DEV = 731500002\nindigo.trigger.execute(731500009)\n"
        "indigo.schedule.enable(731500020)\nindigo.actionGroup.execute(731500008)\n")
    (house.scripts / "Dead.py").write_text(
        "indigo.device.turnOn(731500077)\nPHONE = 447700900123\n")
    (house.scripts / "Broken.py").write_text("print 'python 2', 731500078\n")
    (house.scripts / "Plain.py").write_text("print('hello')\n")
    out = house.audit("orphaned_scripts")
    assert out["success"] is True and out["orphaned_count"] == 1
    assert out["orphaned"][0]["script"] == "Dead.py"
    assert out["orphaned"][0]["dead_ids"] == [731500077]
    assert out["possible"] == [{"script": "Dead.py", "folder": str(house.scripts),
                                "lines": [2]}]
    assert "447700900123" not in str(out)      # it may be private
    assert out["clean_count"] == 1
    assert out["ids_checked"] == 6 and out["scripts_checked"] == 3
    assert [s["script"] for s in out["scripts_not_judged"]] == ["Broken.py"]


def test_no_id_is_called_dead_when_a_collection_cannot_be_read(house):
    house(devices=Coll([_dev(731500001)]), triggers=Coll(broken=True))
    (house.scripts / "S.py").write_text("LAMP_ID = 731500001\nindigo.trigger.execute(731500009)\n")
    out = house.audit("orphaned_scripts")
    assert out["collections_not_read"] == ["triggers"]
    assert out["orphaned"] == [] and out["orphaned_count"] is None
    assert out["ids_not_judged"] == [731500009]
    house(devices=Coll([_dev(731500001)]), actionGroups=Coll(broken=True))
    clash = house.audit("conflicts")
    assert clash["summary"]["orphaned_script_refs"] is None
    assert clash["automation_conflicts"]["orphaned_script_refs"] == []
    assert clash["collections_not_read"] == ["actionGroups"]


def test_write_conflicts_are_not_none_when_the_variables_cannot_be_read(house):
    house(devices=Coll([_dev(731500001)]), variables=Coll(broken=True))
    (house.scripts / "a.py").write_text("x = 1\n")
    clash = house.audit("conflicts")
    assert clash["summary"]["variable_write_conflicts"] is None
    assert clash["collections_not_read"] == ["variables"]


def test_no_script_folder_is_not_no_orphans(house):
    house()
    house.scripts.rmdir()
    out = house.audit("orphaned_scripts")
    assert out["success"] is False and "nothing was checked" in out["error"]


def test_conflicts_use_the_same_scanner(house):
    house(devices=Coll([_dev(731500001)]), actionGroups=Coll([_obj(731500008)]),
          variables=Coll([_var(7315007, "v")]))
    for name in ("A.py", "B.py"):
        (house.scripts / name).write_text(
            "LAMP_ID = 731500001\nindigo.actionGroup.execute(731500008)\n"
            'indigo.variable.updateValue(7315007, "x")\nSPARE_DEVICE = 731500066\n')
    (house.scripts / "C.py").write_text("def (:\n")
    out = house.audit("conflicts")
    refs = out["automation_conflicts"]["orphaned_script_refs"]
    assert [(r["id"], r["scripts"]) for r in refs] == [(731500066, ["A.py", "B.py"])]
    assert out["automation_conflicts"]["variable_write_conflicts"][0]["variable_id"] == 7315007
    assert out["scripts_not_judged"] == ["C.py"]


# ── leftovers of removed plugins ────────────────────────────────────────────

@pytest.fixture()
def install(tmp_path, monkeypatch, house):
    house()
    base = tmp_path / "Indigo 2025.2"
    prefs = base / "Preferences" / "Plugins"
    prefs.mkdir(parents=True)
    (base / "Plugins").mkdir()
    agents = tmp_path / "LaunchAgents"
    agents.mkdir()
    monkeypatch.setattr(sth, "_launch_agents_dir", lambda: str(agents))

    def bundle(name, bid):
        contents = base / "Plugins" / f"{name}.indigoPlugin" / "Contents"
        contents.mkdir(parents=True)
        if bid is None:
            (contents / "Info.plist").write_text("not a plist")
        else:
            with open(contents / "Info.plist", "wb") as fh:
                plistlib.dump({"CFBundleIdentifier": bid}, fh)
    for bid in ("com.example.LIVE", "com.example.gone", "com.indigodomo.anything",
                "com.perceptiveautomation.indigoplugin.new-thing"):
        (prefs / f"{bid}.indiPref").write_text("<Prefs/>")
    bundle("Live", "com.Example.Live")
    (prefs / "COM.IndigoDomo.Odd-Case.indiPref").write_text("<Prefs/>")
    return SimpleNamespace(base=base, prefs=prefs, agents=agents, bundle=bundle,
                           audit=lambda: house.audit("orphaned_plugin_data"))


def test_the_advice_says_what_deleting_loses(install):
    out = install.audit()
    assert [o["bundle_id"] for o in out["orphaned"]] == ["com.example.gone"]
    assert out["active_count"] == 1 and "active" not in out      # nobody needs those listed
    assert set(out["builtin"]) == {
        "com.indigodomo.anything", "com.perceptiveautomation.indigoplugin.new-thing",
        "COM.IndigoDomo.Odd-Case"}
    assert "safe to delete" not in out["note"]
    assert "for good" in out["note"] and "move" in out["note"]


def test_a_plugin_that_cannot_be_read_is_not_gone(install):
    install.bundle("Mystery", None)
    out = install.audit()
    assert [os.path.basename(p) for p in out["unreadable_plugins"]] == ["Mystery.indigoPlugin"]
    assert "may belong to" in out["note"] and "Do not delete" in out["note"]


@pytest.mark.parametrize("folder", ["Plugins", "Preferences/Plugins"])
def test_a_folder_that_is_not_there_is_not_no_leftovers(install, folder):
    import shutil
    shutil.rmtree(install.base / folder)
    out = install.audit()
    assert out["success"] is False and "orphaned_count" not in out


def test_the_size_of_a_settings_folder(install):
    """A link is counted for itself, whether or not it leads anywhere, and a
    folder that could not be entered has no size, not 0."""
    folder = install.prefs / "com.example.gone2"
    (folder / "shut").mkdir(parents=True)
    (folder / "a.txt").write_text("x" * 2048)
    os.symlink(folder / "nowhere", folder / "dead link")
    big = install.base / "big.bin"
    big.write_bytes(b"x" * 1048576)
    os.symlink(big, folder / "live link")

    def size():
        return next(o for o in install.audit()["orphaned"]
                    if o["bundle_id"] == "com.example.gone2")["size_kb"]
    assert 2.0 <= size() < 10
    (folder / "shut").chmod(0)
    try:
        if os.access(folder / "shut", os.R_OK):
            pytest.skip("this user can read every folder")
        assert size() is None
    finally:
        (folder / "shut").chmod(0o755)


def test_a_launch_agent_that_cannot_be_read_is_named(install):
    (install.agents / "odd.plist").write_text("not a plist")
    with open(install.agents / "bare.plist", "wb") as fh:       # launchd finds "node" itself
        plistlib.dump({"Label": "bare", "ProgramArguments": ["node"]}, fh)
    out = install.audit()
    assert out["launch_agents_not_read"] == ["odd.plist"]
    assert out["stale_launch_agents"] == []


# ── the Mac ─────────────────────────────────────────────────────────────────

VM = ("Mach Virtual Memory Statistics: (page size of 16384 bytes)\n"
      "Pages free: 5282.\nPages wired down: 93892.\nPages purgeable: 2.\n"
      "Anonymous pages: 144154.\nPages occupied by compressor: 180755.\n")


@pytest.mark.parametrize("vm,mem,total,used_known", [
    (VM, str(8 * 1024 ** 3), 8.0, True), ("", str(8 * 1024 ** 3), 8.0, False),
    ("rubbish", "", None, False),
    ("Pages wired down: 93892.\n", str(8 * 1024 ** 3), 8.0, False)])
def test_memory_that_could_not_be_read_is_null(monkeypatch, vm, mem, total, used_known):
    monkeypatch.setattr(sth, "_run", lambda cmd, timeout=5:
                        vm if cmd[0].endswith("vm_stat") else mem)
    ram = sth._parse_ram()
    assert ram["total_gb"] == total
    assert (ram["used_gb"] is not None) is used_known
    assert (ram["used_pct"] is not None) is used_known
    assert ("could not be read" in ram.get("note", "")) is not used_known


def test_a_total_worked_out_from_the_memory_in_use_says_so(monkeypatch):
    monkeypatch.setattr(sth, "_run", lambda cmd, timeout=5:
                        VM if cmd[0].endswith("vm_stat") else "")
    ram = sth._parse_ram()
    assert ram["total_gb"] and ram["used_gb"] and "worked out" in ram["note"]


def test_disk_that_could_not_be_read_is_null_and_the_rest_is_kept(monkeypatch):
    def broken(path):
        raise OSError("no")
    monkeypatch.setattr(sth.shutil, "disk_usage", broken)
    monkeypatch.setattr(sth, "_run", lambda cmd, timeout=5: "")
    out = sth.SystemToolsHandler(None, logger=LOG).system_health()
    assert out["success"] is True and out["python"]
    assert out["disk"]["used_pct"] is None and "could not be read" in out["disk"]["note"]
    assert out["uptime"] is None and out["uptime_note"]


def test_the_history_database_is_told_from_indigos_own(house, tmp_path, monkeypatch):
    from mcp_server.tools.plugin_dev_tools import plugin_dev_tools_handler as pdt
    fake = house()
    logs = tmp_path / "Logs"
    logs.mkdir()
    fake.server.getLogsFolderPath = lambda: str(logs)
    fake.server.getDbFilePath = lambda: "/x/Example.indiDb"

    def no_name():
        raise RuntimeError("not answered")
    fake.server.getDbName = no_name
    monkeypatch.setattr(pdt, "indigo", fake)
    st = sth.SystemToolsHandler(None, logger=LOG)

    monkeypatch.setattr(pdt, "_sql_logger_type", lambda: "sqlite")
    out = st.get_indigo_paths()
    assert out["paths"]["db_file"] == "/x/Example.indiDb"
    assert out["paths"]["db_name"] is None and "not answered" in out["errors"]["db_name"]
    assert out["paths"]["history_db"] is None and "history_db" in out["errors"]

    (logs / "indigo_history.sqlite").write_text("")
    out = st.get_indigo_paths()
    assert out["paths"]["history_db"] == str(logs / "indigo_history.sqlite")
    assert "history_db" not in out["errors"]

    monkeypatch.setattr(pdt, "_sql_logger_type", lambda: None)
    out = st.get_indigo_paths()
    assert out["paths"]["history_db"] == str(logs / "indigo_history.sqlite")
    assert "settings could not be read" in out["errors"]["history_db"]

    monkeypatch.setattr(pdt, "_sql_logger_type", lambda: "postgresql")
    assert st.get_indigo_paths()["paths"]["history_db"].startswith("PostgreSQL")


def test_large_files_counts_the_folders_it_could_not_enter(house, tmp_path):
    house()
    shut = tmp_path / "Indigo 2025.2" / "Shut"
    shut.mkdir()
    shut.chmod(0)
    try:
        if os.access(shut, os.R_OK):
            pytest.skip("this user can read every folder")
        out = house.audit("large_files")
        assert out["not_read_count"] == 1 and "could not be read" in out["note"]
    finally:
        shut.chmod(0o755)


def test_a_link_to_nothing_is_not_a_file_that_could_not_be_read(house, tmp_path):
    house()
    os.symlink(tmp_path / "nowhere", tmp_path / "Indigo 2025.2" / "dead link")
    out = house.audit("large_files")
    assert out["success"] is True and "not_read_count" not in out


Usage = namedtuple("Usage", "total used free")


def test_a_working_mac_reads_as_before(monkeypatch):
    monkeypatch.setattr(sth.shutil, "disk_usage", lambda p: Usage(100 << 30, 40 << 30, 60 << 30))
    monkeypatch.setattr(sth, "_run", lambda cmd, timeout=5: "up 3 days")
    out = sth.SystemToolsHandler(None, logger=LOG).system_health()
    assert out["disk"] == {"total_gb": 100.0, "used_gb": 40.0, "free_gb": 60.0, "used_pct": 40.0}
    assert out["uptime"] == "up 3 days" and "uptime_note" not in out
