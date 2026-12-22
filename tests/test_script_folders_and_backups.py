#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_script_folders_and_backups.py
# Description: A script name with a folder part means that folder or nothing:
#              it used to be dropped, so a script asked for in one place was
#              read, overwritten, run or archived in another. And a backup is
#              removed only when it is neither one of the newest five nor from
#              the last 30 days, with none taken when nothing would change.
# Author:      CliveS & Claude Opus 5.6
# Date:        22-12-2026
# Version:     1.0

import logging
import os
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

import indigo  # the conftest stub
from mcp_server.client_setup import PROXY_NAME
from mcp_server.common import exec_lock
from mcp_server.tools.script_tools import ScriptToolsHandler
from mcp_server.tools.script_tools import script_tools_handler as st

from conftest import dispatch_tool

LOG = logging.getLogger("test-script-folders")


@pytest.fixture()
def pa(tmp_path, monkeypatch):
    """A Perceptive Automation folder: Lamp.py in both script folders and in a
    third place, a backup, and the go-between script with a stand-in key."""
    root = tmp_path / "PA"
    for folder in ("Indigo 2025.2", "Python Scripts/_backups/_archived",
                   "Python Scripts/sub", "Scripts", "Elsewhere"):
        (root / folder).mkdir(parents=True)
    (root / "Python Scripts" / "Lamp.py").write_text("print('primary')\n")
    (root / "Scripts" / "Lamp.py").write_text("print('second')\n")
    (root / "Elsewhere" / "Lamp.py").write_text("print('elsewhere')\n")
    (root / "Python Scripts" / "sub" / "Lamp.py").write_text("print('sub')\n")
    (root / "Python Scripts" / "_backups" / "Lamp.20261201_080000_000000.py").write_text("old\n")
    (root / "Scripts" / PROXY_NAME).write_text("KEY = 'stand-in'\n")
    monkeypatch.setattr(indigo.server, "getInstallFolderPath",
                        lambda: str(root / "Indigo 2025.2"), raising=False)
    exec_lock.reset_for_tests()
    return root


def _call(tmp_path, tool, **args):
    return dispatch_tool(tmp_path, tool, args,
                         _secret_redactor=SimpleNamespace(load=lambda: {}),
                         script_tools_handler=ScriptToolsHandler(None, LOG))


def _snapshot(root):
    return {os.path.relpath(os.path.join(d, f), root): open(os.path.join(d, f)).read()
            for d, _s, files in os.walk(root) for f in files}


# ── the folder part ─────────────────────────────────────────────────────────

@pytest.mark.parametrize("name, text", [
    ("Lamp", "primary"),
    ("Python Scripts/Lamp.py", "primary"),
    ("Scripts/Lamp", "second"),
    ("python scripts/Lamp.py", "primary"),
    ("{root}/Scripts/Lamp.py", "second"),
    ("{root}/Elsewhere/../Scripts/Lamp.py", "second"),
])
def test_a_script_folder_in_the_name_is_followed(pa, tmp_path, name, text):
    if name.startswith("python") and not (pa / "python scripts").exists():
        pytest.skip("this disk tells upper case from lower")
    name = name.format(root=pa)
    assert text in _call(tmp_path, "read_script", name=name)["content"]
    ran = _call(tmp_path, "run_script", name=name)
    assert ran["stdout"] == text + "\n"


BAD = ["Elsewhere/Lamp.py", "{root}/Elsewhere/Lamp.py", "sub/Lamp.py",
       "Python Scripts/sub/Lamp.py", "../Lamp.py", "Python Scripts/../Elsewhere/Lamp",
       "/Lamp.py", "Python Scripts/_backups/_archived/Lamp.py", "nowhere/Lamp.py"]


@pytest.mark.parametrize("name", BAD)
@pytest.mark.parametrize("tool, extra", [
    ("read_script", {}), ("write_script", {"content": "x = 1\n"}),
    ("write_script", {"content": "x = 1\n", "create": True}),
    ("delete_script", {}), ("run_script", {}), ("list_python_scripts", None)])
def test_any_other_folder_is_refused_by_name_and_nothing_is_touched(pa, tmp_path, tool, extra,
                                                                    name):
    name = name.format(root=pa)
    before = _snapshot(pa)
    args = {"backups_for": name} if extra is None else {"name": name, **extra}
    out = _call(tmp_path, tool, **args)
    assert out["success"] is False
    assert os.path.dirname(name) in out["error"] and "Python Scripts" in out["error"]
    assert "stdout" not in out and "content" not in out
    assert _snapshot(pa) == before


@pytest.mark.parametrize("name", ["sub\0/Lamp.py", "Scripts/Lamp\0.py", "La\0mp.py"])
def test_a_name_with_a_zero_byte_is_refused_in_plain_words(pa, tmp_path, name):
    before = _snapshot(pa)
    for tool, args in (("read_script", {"name": name}), ("run_script", {"name": name}),
                       ("delete_script", {"name": name})):
        out = _call(tmp_path, tool, **args)
        assert out["success"] is False and "null" not in out["error"], (tool, out)
    assert _snapshot(pa) == before


@pytest.mark.parametrize("name", ["./Lamp.py", "././Lamp"])
def test_a_dot_is_no_folder_at_all(pa, tmp_path, name):
    assert "primary" in _call(tmp_path, "read_script", name=name)["content"]
    listed = _call(tmp_path, "list_python_scripts", backups_for=name)
    assert listed["success"] is True and listed["count"] == 1


def test_the_right_folder_is_written_archived_and_created_in(pa, tmp_path):
    assert _call(tmp_path, "write_script", name="Scripts/Lamp.py", content="new\n")["success"]
    assert (pa / "Scripts" / "Lamp.py").read_text() == "new\n"
    assert "primary" in (pa / "Python Scripts" / "Lamp.py").read_text()
    assert _call(tmp_path, "write_script", name="Scripts/Fresh.py", content="f\n",
                 create=True)["success"]
    assert (pa / "Scripts" / "Fresh.py").exists()
    assert not (pa / "Python Scripts" / "Fresh.py").exists()
    assert _call(tmp_path, "delete_script", name="Scripts/Lamp.py")["success"]
    assert not (pa / "Scripts" / "Lamp.py").exists()
    assert (pa / "Python Scripts" / "Lamp.py").exists()


@pytest.mark.parametrize("only_scripts, folder", [(False, "Python Scripts"), (True, "Scripts")])
def test_a_new_script_says_which_folder_it_went_in(pa, tmp_path, only_scripts, folder):
    if only_scripts:
        (pa / "Python Scripts").rename(tmp_path / "gone")
    out = _call(tmp_path, "write_script", name="Fresh", content="f\n", create=True)
    assert (pa / folder / "Fresh.py").exists()
    assert f"created in {folder}" in out["message"]


@pytest.mark.parametrize("folder", ["_backups", "Python Scripts/_backups",
                                    "{root}/Python Scripts/_backups"])
def test_a_backup_can_be_read_and_nothing_else(pa, tmp_path, folder):
    name = folder.format(root=pa) + "/Lamp.20261201_080000_000000.py"
    assert _call(tmp_path, "read_script", name=name)["content"] == "old\n"
    before = _snapshot(pa)
    for tool, extra in (("write_script", {"content": "x\n"}), ("delete_script", {}),
                        ("run_script", {})):
        assert _call(tmp_path, tool, name=name, **extra)["success"] is False
    assert _snapshot(pa) == before


def test_a_link_out_of_the_folder_is_not_followed(pa, tmp_path):
    os.symlink(pa / "Elsewhere" / "Lamp.py", pa / "Scripts" / "Linked.py")
    out = _call(tmp_path, "read_script", name="Scripts/Linked.py")
    assert out["success"] is False and "link" in out["error"]


@pytest.mark.parametrize("name", [
    "Scripts/" + PROXY_NAME, "Scripts/Alias.py", "Scripts/Twin.py",
    "_backups/" + PROXY_NAME[:-3] + ".20261201_080000.py"])
def test_the_go_between_script_is_protected_by_every_route(pa, tmp_path, name):
    os.symlink(pa / "Scripts" / PROXY_NAME, pa / "Scripts" / "Alias.py")
    os.link(pa / "Scripts" / PROXY_NAME, pa / "Scripts" / "Twin.py")
    (pa / "Python Scripts" / "_backups" / (PROXY_NAME[:-3] + ".20261201_080000.py")
     ).write_text("KEY = 'stand-in'\n")
    out = _call(tmp_path, "read_script", name=name)
    assert out["success"] is False and out["protected_script"] is True
    assert "stand-in" not in str(out)


# ── the backups ─────────────────────────────────────────────────────────────

def _backup(pa, days_ago, stem="Lamp"):
    when = datetime.now() - timedelta(days=days_ago)
    path = pa / "Python Scripts" / "_backups" / f"{stem}.{when:%Y%m%d_%H%M%S}_000000.py"
    path.write_text("old\n")
    return path


@pytest.fixture()
def no_backups(pa):
    for path in (pa / "Python Scripts" / "_backups").glob("*.py"):
        path.unlink()
    return pa


def test_every_backup_from_the_last_30_days_is_kept(no_backups):
    recent = [_backup(no_backups, d) for d in range(1, 30, 3)]
    old = [_backup(no_backups, d) for d in (31, 40, 400)]
    other = _backup(no_backups, 400, stem="Lamp.other")
    assert ScriptToolsHandler(None, LOG).write_script("Lamp", "x = 1\n")["success"]
    assert all(p.exists() for p in recent) and not any(p.exists() for p in old)
    assert other.exists(), "another script's backup"


def test_the_newest_five_are_kept_however_old(no_backups):
    old = [_backup(no_backups, d) for d in (100, 200, 300, 400, 500, 600)]
    assert ScriptToolsHandler(None, LOG).write_script("Lamp", "x = 1\n")["success"]
    assert [p.exists() for p in old] == [True, True, True, True, False, False]


def test_the_newest_are_picked_by_time_not_by_how_the_name_is_spelt(no_backups):
    """The disk ignores case, so one script's backups may be under two
    spellings, and by name every "lamp" sorts after every "Lamp"."""
    newer = [_backup(no_backups, d) for d in (100, 200, 300, 400)]
    older = [_backup(no_backups, d, stem="lamp") for d in (500, 600)]
    assert ScriptToolsHandler(None, LOG).write_script("Lamp", "x = 1\n")["success"]
    assert [p.exists() for p in newer + older] == [True] * 4 + [False] * 2


def test_a_backup_whose_name_holds_no_real_time_is_never_removed(no_backups):
    for d in range(1, 8):
        _backup(no_backups, d)
    odd = no_backups / "Python Scripts" / "_backups" / "Lamp.00000000_000000.py"
    odd.write_text("?\n")
    assert ScriptToolsHandler(None, LOG).write_script("Lamp", "x = 1\n")["success"]
    assert odd.exists()


def test_the_same_text_is_not_written_and_takes_no_backup(no_backups):
    path = no_backups / "Python Scripts" / "Lamp.py"
    text = "print('caf\u00e9')\n"
    path.write_text(text, encoding="utf-8")
    before = os.stat(path)
    out = ScriptToolsHandler(None, LOG).write_script("Lamp", text)
    assert out["success"] is True and out["unchanged"] is True
    assert "nothing was written" in out["message"]
    after = os.stat(path)
    assert (after.st_ino, after.st_mtime_ns) == (before.st_ino, before.st_mtime_ns)
    assert not list((no_backups / "Python Scripts" / "_backups").glob("*.py"))


def test_a_difference_in_line_ends_alone_is_a_change(no_backups):
    path = no_backups / "Python Scripts" / "Lamp.py"
    path.write_bytes(b"a = 1\r\n")
    out = ScriptToolsHandler(None, LOG).write_script("Lamp", "a = 1\n")
    assert "unchanged" not in out and out["backup"]
    assert path.read_bytes() == b"a = 1\n"


def test_the_names_of_the_limits_match_what_the_tools_say():
    from mcp_server import registry
    said = registry.spec_for("write_script").description
    assert st.MAX_BACKUPS_PER_SCRIPT == 5 and "newest five" in said
    assert st.KEEP_BACKUP_DAYS == 30 and "30 days" in said
