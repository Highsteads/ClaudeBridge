#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_script_text_and_menus.py
# Description: Scripts read as Python reads them, checked when written, with
#              backups that say when they were taken and from which folder; and
#              the two menu tools: how long they wait, what a click with no
#              answer says, and Z-Wave exclusion and Edit > Delete behind the
#              delete setting.
# Author:      CliveS & Claude Opus 5.6
# Date:        22-12-2026
# Version:     1.0

import json
import logging
import os
import subprocess
from types import SimpleNamespace

import pytest

import indigo  # the conftest stub
from conftest import dispatch_tool
from mcp_server import registry, runtime_config
from mcp_server.client_setup import PROXY_NAME
from mcp_server.common import exec_lock
from mcp_server.tools.script_tools.script_tools_handler import ScriptToolsHandler
from mcp_server.tools.scripting_shell import scripting_shell_handler as shell

LOG = logging.getLogger("test-script-text")


@pytest.fixture()
def pa(tmp_path, monkeypatch):
    root = tmp_path / "PA"
    for folder in ("Indigo 2025.2", "Python Scripts/_backups", "Python Scripts/sub", "Scripts",
                   "Elsewhere"):
        (root / folder).mkdir(parents=True)
    monkeypatch.setattr(indigo.server, "getInstallFolderPath",
                        lambda: str(root / "Indigo 2025.2"), raising=False)
    exec_lock.reset_for_tests()
    return root


@pytest.fixture()
def call(tmp_path, pa):
    return lambda tool, **args: dispatch_tool(
        tmp_path, tool, args, _secret_redactor=SimpleNamespace(load=lambda: {}),
        script_tools_handler=ScriptToolsHandler(None, LOG),
        scripting_shell_handler=shell.ScriptingShellHandler(None, LOG))


# ── read as Python reads it ──────────────────────────────────────────────────

CAFE = "print('caf\u00e9')\n"


@pytest.mark.parametrize("data", [
    b"\xef\xbb\xbf" + CAFE.encode("utf-8"),
    b"# -*- coding: latin-1 -*-\n" + CAFE.encode("latin-1"),
    CAFE.replace("\n", "\r\n").encode("utf-8")], ids=["byte order mark", "latin-1", "crlf"])
def test_a_script_is_run_and_read_as_python_reads_it(pa, call, data):
    (pa / "Python Scripts" / "Cafe.py").write_bytes(data)
    ran = call("run_script", name="Cafe", wait_seconds=5)
    assert ran["success"] is True and ran["stdout"] == "caf\u00e9\n", ran
    read = call("read_script", name="Cafe")
    assert read["content"].endswith(CAFE) and "\ufeff" not in read["content"]
    assert read.get("encoding") == ("iso-8859-1" if b"latin" in data else None)


def test_a_file_not_in_its_own_encoding_is_shown_with_a_warning_and_not_run(pa, call):
    (pa / "Python Scripts" / "Cafe.py").write_bytes(CAFE.encode("latin-1"))
    read = call("read_script", name="Cafe")
    assert "caf\ufffd" in read["content"] and "Do not write this text back" in read["warning"]
    ran = call("run_script", name="Cafe", wait_seconds=5)
    assert ran["success"] is False and ran["error"].startswith("SyntaxError: ")


@pytest.mark.parametrize("line", ["# coding: no-such-coding\n", "# coding: ascii\n# caf\u00e9\n"])
def test_a_file_whose_coding_line_is_wrong_is_not_said_to_be_damaged(pa, call, line):
    (pa / "Python Scripts" / "Cafe.py").write_text(line + "print(1)\n", encoding="utf-8")
    read = call("read_script", name="Cafe")
    assert read["content"] == line + "print(1)\n"
    assert "U+FFFD" not in read["warning"] and "Change that line to utf-8" in read["warning"]
    assert call("run_script", name="Cafe", wait_seconds=5)["success"] is False


def test_a_lone_carriage_return_is_a_line_end(pa, call):
    (pa / "Python Scripts" / "Old.py").write_bytes(b"x = 1\rprint(x)\r")
    read = call("read_script", name="Old")
    assert read["content"] == "x = 1\nprint(x)\n" and read["lines"] == 3


# ── checked when written ─────────────────────────────────────────────────────

BROKEN = "x = 1\ndef f(:\n    pass\n"


@pytest.mark.parametrize("create", [True, False])
def test_a_syntax_error_is_reported_with_its_line_and_the_text_is_saved(pa, call, create):
    path = pa / "Python Scripts" / "Lamp.py"
    if not create:
        path.write_text("x = 1\n")
    out = call("write_script", name="Lamp", content=BROKEN, create=create)
    assert out["success"] is True
    assert out["syntax_error"]["line"] == 2 and "line 2" in out["warning"]
    assert path.read_text() == BROKEN
    again = call("write_script", name="Lamp", content=BROKEN)
    assert again["unchanged"] is True and again["syntax_error"]["line"] == 2


def test_writing_a_script_does_not_run_it(pa, call, capfd):
    marker = pa / "ran"
    out = call("write_script", name="Lamp", content=f"open({str(marker)!r}, 'w')\n", create=True)
    assert out["success"] is True and "syntax_error" not in out and "warning" not in out
    assert not marker.exists()


def test_a_text_python_cannot_check_is_still_saved(pa, call):
    text = "x = " + "-" * 200_000 + "1\n"
    out = call("write_script", name="Deep", content=text, create=True)
    assert out["success"] is True and "warning" in out
    assert (pa / "Python Scripts" / "Deep.py").read_text() == text


def test_a_coding_line_that_is_not_what_was_saved_is_warned_of(pa, call):
    out = call("write_script", name="Cafe", content="# coding: latin-1\n" + CAFE, create=True)
    assert out["success"] is True and "Change that line to utf-8" in out["warning"]
    plain = call("write_script", name="Plain", content="# coding: latin-1\nx = 1\n", create=True)
    assert "warning" not in plain


def test_a_warning_in_the_script_is_not_a_fault(pa, call, recwarn):
    out = call("write_script", name="Lamp", content="x = '\\d'\n", create=True)
    assert out["success"] is True and "warning" not in out
    assert not [w for w in recwarn if issubclass(w.category, SyntaxWarning)]


# ── plain refusals reach the caller ──────────────────────────────────────────

def test_an_ordinary_refusal_says_what_is_wrong(pa, call):
    (pa / "Python Scripts" / "Lamp.py").write_text("x = 1\n")
    assert "does not exist" in call("write_script", name="Fan", content="x = 1\n")["error"]
    assert "already exists" in call("write_script", name="Lamp", content="x = 2\n",
                                    create=True)["error"]
    half = "x = '\ud800'\n"
    out = ScriptToolsHandler(None, LOG).write_script("Lamp", half)
    assert out["argument_refused"] is True and "not written" in out["error"]
    assert (pa / "Python Scripts" / "Lamp.py").read_text() == "x = 1\n"


# ── two scripts of one name ──────────────────────────────────────────────────

@pytest.fixture()
def both(pa):
    (pa / "Python Scripts" / "Lamp.py").write_text("print('first')\n")
    (pa / "Scripts" / "Lamp.py").write_text("print('second')\n")
    return pa


def test_a_bare_name_in_both_folders_says_where_the_other_is(both, call):
    other = str(both / "Scripts" / "Lamp.py")
    assert call("read_script", name="Lamp")["also_in"] == other
    assert call("run_script", name="Lamp", wait_seconds=5)["also_in"] == other
    assert call("write_script", name="Lamp", content="x = 3\n")["also_in"] == other
    assert "also_in" not in call("read_script", name="Scripts/Lamp.py")
    assert call("delete_script", name="Lamp")["also_in"] == other


def test_a_backup_says_which_folder_it_came_from_and_when(both, call):
    old = both / "Python Scripts" / "_backups" / "Lamp.20260102_030405_000006.py"
    old.write_text("old\n")
    odd = both / "Python Scripts" / "_backups" / "Lamp.00000000_000000.py"
    odd.write_text("odd\n")
    os.utime(both / "Scripts" / "Lamp.py", (1_000_000_000, 1_000_000_000))
    call("write_script", name="Scripts/Lamp.py", content="x = 2\n")
    call("write_script", name="Python Scripts/Lamp.py", content="x = 1\n")
    listed = call("list_python_scripts", backups_for="Lamp")["backups"]
    assert [b["from_folder"] for b in listed] == ["Python Scripts", "Scripts", None, None]
    assert [b["created"] for b in listed][2:] == ["2026-01-02 03:04", None]
    assert not listed[1]["created"].startswith("2001"), "the backup's time, not the script's"
    one = call("list_python_scripts", backups_for="Scripts/Lamp.py")["backups"]
    assert [b["from_folder"] for b in one] == ["Scripts", None, None]
    read = call("read_script", name="_backups/" + one[0]["filename"])
    assert read["content"] == "print('second')\n"


def test_a_backup_renamed_in_capitals_still_says_its_folder(both, call):
    backups = both / "Python Scripts" / "_backups"
    (backups / "LAMP.20260102_030405_000006.SCRIPTS.PY").write_text("old\n")
    (one,) = call("list_python_scripts", backups_for="Lamp")["backups"]
    assert one["from_folder"] == "Scripts"
    for day in range(1, 7):
        (backups / f"LAMP.202501{day:02}_000000_000000.SCRIPTS.PY").write_text("x\n")
    call("write_script", name="Scripts/Lamp.py", content="x = 2\n")
    assert len(list(backups.iterdir())) == 5, "pruned as that folder's own"


def test_pruning_one_folders_backups_leaves_the_others(both, call):
    backups = both / "Python Scripts" / "_backups"
    for day in range(1, 8):
        for tag in ("", ".scripts", ".python-scripts"):
            (backups / f"Lamp.202501{day:02}_000000_000000{tag}.py").write_text("x\n")
    call("write_script", name="Scripts/Lamp.py", content="x = 2\n")
    names = sorted(p.name for p in backups.iterdir())
    assert len([n for n in names if ".python-scripts." in n]) == 7
    assert len([n for n in names if n.count(".") == 2]) == 7, "the first folder's, or not known"
    assert len([n for n in names if ".scripts." in n]) == 5
    call("write_script", name="Lamp", content="x = 2\n")
    names = sorted(p.name for p in backups.iterdir())
    assert len([n for n in names if ".python-scripts." in n or n.count(".") == 2]) == 5
    assert len([n for n in names if ".scripts." in n]) == 5


# ── links, and names that are no names ───────────────────────────────────────

@pytest.mark.parametrize("name", ["Link", "Python Scripts/Link.py"])
def test_a_link_into_a_subfolder_works_however_it_is_named(pa, call, name):
    (pa / "Python Scripts" / "sub" / "Real.py").write_text("print('real')\n")
    (pa / "Python Scripts" / "Link.py").symlink_to(pa / "Python Scripts" / "sub" / "Real.py")
    assert call("run_script", name=name, wait_seconds=5)["stdout"] == "real\n"


@pytest.mark.parametrize("name", ["Link", "Python Scripts/Link.py"])
def test_a_link_out_of_the_folders_is_refused_however_it_is_named(pa, call, name):
    (pa / "Elsewhere" / "Real.py").write_text("print('real')\n")
    (pa / "Python Scripts" / "Link.py").symlink_to(pa / "Elsewhere" / "Real.py")
    assert "link" in call("read_script", name=name)["error"]


@pytest.mark.parametrize("name", ["Link", "Python Scripts/Link.py"])
def test_a_link_to_a_copy_of_the_go_between_is_refused(pa, call, name):
    copy = pa / "Python Scripts" / "_backups" / (PROXY_NAME[:-3] + ".20260101_000000.py")
    copy.write_text("KEY = 'stand-in'\n")
    (pa / "Python Scripts" / "Link.py").symlink_to(copy)
    assert "stand-in" not in str(call("read_script", name=name))


@pytest.mark.parametrize("name", ["La\0mp", "La\0/Lamp.py", "..", "/"])
def test_a_name_that_is_no_name_is_refused_by_every_script_tool(pa, call, name):
    for tool, args in (("list_python_scripts", {"backups_for": name}),
                       ("read_script", {"name": name}), ("delete_script", {"name": name}),
                       ("run_script", {"name": name})):
        out = call(tool, **args)
        assert out["success"] is False and "script's name" in out["error"], tool


# ── the menu tools ───────────────────────────────────────────────────────────

@pytest.fixture()
def osascript(monkeypatch):
    seen = []

    def run(cmd, **kw):
        seen.append(kw["timeout"])
        raise subprocess.TimeoutExpired(cmd, kw["timeout"])
    monkeypatch.setattr(shell.subprocess, "run", run)
    return seen


PLUGIN = ("execute_plugin_menu_item", {"plugin_name": "Lamp Plugin", "menu_item_name": "Rescan"})
CLIENT = ("execute_client_menu_item", {"path": ["Interfaces", "Z-Wave", "Disable"]})


@pytest.mark.parametrize("tool,args", [PLUGIN, CLIENT])
@pytest.mark.parametrize("asked,waited", [({}, 8), ({"timeout": 3}, 3), ({"timeout": 60}, 20)])
def test_a_menu_click_waits_eight_seconds_and_twenty_at_most(call, osascript, tool, args,
                                                             asked, waited):
    out = call(tool, **args, **asked)
    assert osascript[-1] == waited
    assert out["success"] is False and out["may_have_run"] is True
    assert "The click may have been carried out; look before trying again" in out["error"]


@pytest.mark.parametrize("asked,waited", [(0, 1), (-5, 1), (float("inf"), 8), ("soon", 8)])
def test_an_odd_wait_is_brought_within_the_limits(pa, osascript, asked, waited):
    shell.ScriptingShellHandler(None, LOG).execute_client_menu_item(["File", "Lamp"],
                                                                    timeout=asked)
    assert osascript == [waited]


@pytest.mark.parametrize("tool,args,said", [
    (*PLUGIN, "execute_plugin_menu_item failed - Lamp Plugin -> Rescan"),
    (*CLIENT, "execute_client_menu_item failed - Interfaces -> Z-Wave -> Disable")])
def test_a_click_with_no_answer_is_in_the_log(call, osascript, caplog, tool, args, said):
    with caplog.at_level(logging.WARNING, logger=LOG.name):
        call(tool, **args)
    (line,) = [r.getMessage() for r in caplog.records if r.name == LOG.name]
    assert said in line and "may have been carried out" in line


def test_reading_a_menu_clicks_nothing_so_it_says_nothing_of_a_click(call, osascript):
    out = call("execute_client_menu_item", path=["Interfaces"], list_only=True)
    assert out["success"] is False and "No answer" in out["error"]
    assert "click" not in out["error"] and "may_have_run" not in out


# ── Z-Wave exclusion through the menu ────────────────────────────────────────

START = ["Interfaces", "Z-Wave", "Start Controller Exclusion Mode"]


@pytest.fixture()
def delete_setting():
    before = runtime_config.get("allow_destructive_delete")
    yield lambda on: runtime_config.configure(allow_destructive_delete=on)
    runtime_config.configure(allow_destructive_delete=before)


DELETE = ["Edit", "Delete"]


@pytest.mark.parametrize("path", [
    START, [p.upper() + " " for p in START], json.dumps(START),
    json.dumps(START).replace("Exclusion", "Exclu\\u0073ion"),
    ["Interfaces", "Z-Wave", "Exclusion Mode (Esc to stop)"],
    DELETE, [" edit", "DELETE "], ["", "Edit", "Delete"], ["Edit", "Delete Device..."], json.dumps(DELETE),
    json.dumps(DELETE).replace("Delete", "\\u0044elete")])
def test_a_menu_item_that_cannot_be_undone_needs_the_delete_setting_and_confirm(call, osascript, delete_setting,
                                                                 path):
    delete_setting(False)
    assert "preferences" in call("execute_client_menu_item", path=path, confirm=True)["message"]
    delete_setting(True)
    assert "confirm" in call("execute_client_menu_item", path=path)["message"]
    assert osascript == [], "nothing was clicked"
    call("execute_client_menu_item", path=path, confirm=True)
    assert osascript == [8]


def test_a_path_that_is_not_a_list_clicks_nothing(call, osascript):
    for path in ({"Interfaces": 1, "Start Controller Exclusion Mode": 2}, 7, "Start Exclusion"):
        out = call("execute_client_menu_item", path=path)
        assert "at least a menu and an item" in out["error"] or "must be a list" in out["error"]
    deep = call("execute_client_menu_item", path='["Edit", "Delete", ' + "[" * 100_000)
    assert "error" in deep or "message" in deep
    assert osascript == []


@pytest.mark.parametrize("args", [
    {"path": ["Z-Wave", "Exclusion"], "list_only": True},
    {"path": ["Z-Wave", "Exclusion"], "list_only": "true"},
    {"path": ["Interfaces", "Z-Wave", "Stop Inclusion / Exclusion"]},
    {"path": json.dumps(["Interfaces", "Z-Wave", "Stop Inclusion / Exclusion"])},
    {"path": START[:2], "list_only": "yes"},
    {"path": json.dumps(["Z-Wave", "Exclusion"]), "list_only": 1},
    {"path": ["Exclusion Tools", "Rescan"]},
    {"path": ["Edit", "Duplicate"]},
    {"path": ["Plugins", "Lamp Plugin", "Delete old logs"]},
    {"path": ["Interfaces", "Z-Wave", "Start Controller Inclusion Mode"]}])
def test_other_menu_calls_are_not_held(call, osascript, delete_setting, args):
    delete_setting(False)
    assert "code" not in call("execute_client_menu_item", **args)
    assert osascript == [8]


def test_odd_arguments_do_not_get_past_the_hold():
    spec = registry.spec_for("execute_client_menu_item")
    assert spec.is_destructive_call({"path": START, "list_only": "maybe"})
    for path in (None, 7, [], [None], {"a": 1}, "[" * 100_000):
        assert not spec.is_destructive_call({"path": path})
    assert "Z-Wave exclusion or Edit > Delete cannot be undone" in spec.description


def test_a_confirm_that_is_not_true_is_refused_only_where_one_is_needed(call, osascript,
                                                                        delete_setting):
    delete_setting(True)
    said = call("execute_client_menu_item", path=json.dumps(START), confirm="true")["message"]
    assert "must be the JSON boolean true" in said and osascript == []
    call("execute_client_menu_item", path=["Interfaces", "Z-Wave", "Disable"], confirm="maybe")
    assert osascript == [8]
