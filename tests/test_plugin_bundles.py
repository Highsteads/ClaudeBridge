#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_plugin_bundles.py
# Description: One rule for which plugin a name means, whichever tool asks; the
#              source clone found by bundle id; and the packages check, which
#              must notice a missing, emptied or part-gutted folder.
# Author:      CliveS & Claude Opus 5.6
# Date:        22-12-2026
# Version:     1.0

import logging
import plistlib
import shutil
from types import SimpleNamespace

import pytest

from conftest import call_tool
from mcp_server.tools.plugin_control.plugin_scanner import bundles_on_disk, find_plugin
from mcp_server.tools.plugin_dev_tools import packages_check
from mcp_server.tools.plugin_dev_tools import plugin_dev_tools_handler as pdt

MARKER = "3.13-pip-install-log-success.txt"


def _bundle(parent, folder, pid, name, version="1.0", requirements=None):
    contents = parent / f"{folder}.indigoPlugin" / "Contents"
    (contents / "Server Plugin").mkdir(parents=True)
    (contents / "Info.plist").write_bytes(plistlib.dumps(
        {"CFBundleIdentifier": pid, "CFBundleDisplayName": name, "PluginVersion": version}))
    if requirements is not None:
        (contents / "Server Plugin" / "requirements.txt").write_text(requirements,
                                                                     encoding="utf-8")
    return contents.parent


def _library(bundle, name, version, files=("__init__.py", "core.py"), record=True):
    packages = bundle / "Contents" / "Packages"
    module = name.replace("-", "_")
    info = packages / f"{module}-{version}.dist-info"
    info.mkdir(parents=True)
    (packages / module).mkdir()
    for f in files:
        (packages / module / f).write_text("x = 1\n", encoding="utf-8")
    (info / "METADATA").write_text(
        f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n\nName: not this\n",
        encoding="utf-8")
    if record:
        listed = [f"{module}/{f},sha256=x,6" for f in files]
        listed += [f"{module}/__pycache__/core.cpython-313.pyc,,", "../../bin/tool.py,sha256=x,1",
                   f"{info.name}/METADATA,sha256=x,1"]
        (info / "RECORD").write_text("\n".join(listed) + "\n", encoding="utf-8")
    return packages / module


@pytest.fixture
def estate(tmp_path, monkeypatch):
    live, off, clones = tmp_path / "Plugins", tmp_path / "Plugins (Disabled)", tmp_path / "GitHub"
    for d in (live, off, clones):
        d.mkdir()
    monkeypatch.setattr(pdt, "_plugins_dir", lambda: str(live))
    monkeypatch.setattr(pdt, "_github_root", lambda: str(clones))
    went, asked = {}, []
    handler = pdt.PluginDevToolsHandler(
        data_provider=None, logger=logging.getLogger("t-bundles"),
        restarter=lambda pid: asked.append(pid) or dict(went))
    ctx = SimpleNamespace(logger=logging.getLogger("t"), plugin_dev_tools_handler=handler)
    return SimpleNamespace(
        live=live, off=off, clones=clones, ctx=ctx, went=went, asked=asked,
        check=lambda name, what: call_tool(ctx, "plugin_check", plugin_name=name,
                                           checks=[what])["checks"][what])


# ── which plugin ─────────────────────────────────────────────────────────────

@pytest.mark.parametrize("said", ["GarageDoor", "Garage Door", "garage door", "garage-door",
                                  "com.example.garage", "COM.example.garage",
                                  "GarageDoor.indigoPlugin", " Garage Door ", "Garag"])
@pytest.mark.parametrize("check", ["xml", "lint", "packages"])
def test_plugin_check_finds_a_plugin_by_any_of_its_names(estate, said, check):
    path = _bundle(estate.live, "GarageDoor", "com.example.garage", "Garage Door")
    (path / "Contents" / "Server Plugin" / "plugin.py").write_text("x = 1\n", encoding="utf-8")
    _bundle(estate.live, "Other", "com.example.other", "Another One")
    out = estate.check(said, check)
    assert out["success"] is True, out
    assert out.get("installed_bundle", str(path)) == str(path)


def test_a_disabled_plugin_is_found_and_the_live_copy_comes_first(estate):
    off = _bundle(estate.off, "Shed", "com.example.shed", "Shed Light")
    assert estate.check("Shed Light", "packages")["installed_bundle"] == str(off)
    live = _bundle(estate.live, "Shed", "com.example.shed", "Shed Light")
    assert estate.check("Shed Light", "packages")["installed_bundle"] == str(live)


def test_two_plugins_that_fit_are_refused_with_their_ids(estate):
    _bundle(estate.live, "ABridge", "com.example.a", "Alpha Bridge")
    _bundle(estate.live, "BBridge", "com.example.b", "Beta Bridge")
    out = estate.check("bridge", "xml")
    assert out["success"] is False
    assert "com.example.a" in out["error"] and "com.example.b" in out["error"]
    # Two with the very same name are no clearer.
    _bundle(estate.live, "Copy", "com.example.c", "Alpha Bridge")
    out = estate.check("Alpha Bridge", "xml")
    assert out["success"] is False and "com.example.c" in out["error"]
    assert estate.check("com.example.c", "xml")["success"] is True


def test_an_exact_name_beats_a_partial_one_and_a_near_miss_is_suggested(estate):
    _bundle(estate.live, "Timers", "com.example.timers", "Timers")
    _bundle(estate.live, "TimersPlus", "com.example.plus", "Timers Plus")
    assert estate.check("timers", "packages")["installed_bundle"].endswith("/Timers.indigoPlugin")
    out = estate.check("Tymers Plus", "packages")
    assert out["success"] is False and "Timers Plus" in out["error"]


def test_a_name_in_another_case_beats_one_with_other_spacing(estate):
    _bundle(estate.live, "One", "com.example.one", "Garage Door")
    _bundle(estate.live, "Two", "com.example.two", "GarageDoor")
    assert estate.check("garage door", "packages")["installed_bundle"].endswith("/One.indigoPlugin")
    assert estate.check("garagedoor", "packages")["installed_bundle"].endswith("/Two.indigoPlugin")


def test_a_short_name_that_fits_a_great_many_names_only_some(estate):
    for i in range(14):
        _bundle(estate.live, f"Plug{i:02d}", f"com.example.p{i:02d}", f"Plug {i:02d}")
    error = estate.check("plug", "xml")["error"]
    assert error.count("com.example.") == 10 and "and 4 more" in error


def test_an_id_in_the_very_same_case_comes_first():
    rows = [{"id": i, "name": n, "path": f"/p/{n}.indigoPlugin"}
            for i, n in (("com.example.Shed", "One"), ("com.example.shed", "Two"))]
    assert find_plugin(rows, "com.example.shed")[0] is rows[1]
    assert find_plugin(rows, "COM.example.shed")[0] is None


def test_a_dot_folder_is_found_by_its_name_without_the_dot(estate):
    path = _bundle(estate.live, ".Mesh-Net", "com.example.mesh", "Radio")
    _bundle(estate.live, "MeshNet", "com.example.other", "Another")
    assert estate.check("Mesh-Net", "packages")["installed_bundle"] == str(path)


def test_a_folder_with_brackets_in_its_path_is_still_read(tmp_path):
    live = tmp_path / "Indigo [test]" / "Plugins"
    live.mkdir(parents=True)
    path = _bundle(live, "Shed", "com.example.shed", "Shed")
    assert [b["path"] for b in bundles_on_disk(str(live))] == [str(path)]


def test_a_bundle_with_a_broken_info_plist_is_still_found_by_its_folder(estate):
    path = _bundle(estate.live, "Broken", "com.example.broken", "Broken One")
    (path / "Contents" / "Info.plist").write_text("not a plist", encoding="utf-8")
    assert estate.check("Broken", "xml")["success"] is True


def test_a_link_out_of_the_plugins_folder_is_not_followed(estate, tmp_path):
    outside = _bundle(tmp_path, "Outside", "com.example.outside", "Outside")
    (estate.live / "Outside.indigoPlugin").symlink_to(outside)
    assert estate.check("Outside", "xml")["success"] is False


@pytest.mark.parametrize("said", ["", "  ", None, ".indigoPlugin"])
def test_no_name_is_no_plugin(said):
    entry, why = find_plugin([{"id": "a", "name": "A", "path": "/p/A.indigoPlugin"}], said)
    assert entry is None and why


def test_exact_only_leaves_a_partial_name_unmatched():
    rows = [{"id": "com.example.valves", "name": "Valves", "path": "/p/Valves.indigoPlugin"}]
    assert find_plugin(rows, "Valv")[0] is rows[0]
    assert find_plugin(rows, "Valv", partial=False)[0] is None
    assert find_plugin(rows, "valves", partial=False)[0] is rows[0]


# ── the source clone ─────────────────────────────────────────────────────────

def test_the_source_is_found_by_bundle_id_whatever_the_clone_is_called(estate):
    _bundle(estate.live, "Device_Monitor", "com.example.monitor", "Device Monitor")
    src = _bundle(estate.clones / "some-clone", "Renamed", "com.example.monitor", "Device Monitor")
    # A clone with the right name and another plugin in it is not the source.
    _bundle(estate.clones / "Device_Monitor", "Device_Monitor", "com.example.else", "Else")
    out = estate.check("Device Monitor", "diff")
    assert out["success"] is True and out["source_bundle"] == str(src) and out["in_sync"] is True


def test_of_two_clones_the_one_named_like_the_plugin_is_used(estate):
    _bundle(estate.live, "Device_Monitor", "com.example.monitor", "Device Monitor")
    _bundle(estate.clones / "DeviceMonitor-history", "Device_Monitor", "com.example.monitor", "DM")
    out = estate.check("Device Monitor", "diff")
    assert "DeviceMonitor-history" in out["source_bundle"]
    _bundle(estate.clones / "DeviceMonitor", "Device_Monitor", "com.example.monitor", "DM")
    out = estate.check("Device Monitor", "diff")
    assert out["source_bundle"].endswith("/DeviceMonitor/Device_Monitor.indigoPlugin")


def test_no_source_or_an_unclear_one_is_refused(estate):
    _bundle(estate.live, "Monitor", "com.example.monitor", "Monitor")
    out = estate.check("Monitor", "diff")
    assert out["success"] is False and "com.example.monitor" in out["error"]
    for clone in ("one", "two"):
        _bundle(estate.clones / clone, "Monitor", "com.example.monitor", "Monitor")
    out = estate.check("Monitor", "diff")
    assert out["success"] is False and "/one/" in out["error"] and "/two/" in out["error"]


def test_two_clones_that_both_have_the_plugins_name_are_not_guessed_between(estate):
    _bundle(estate.live, "Device_Monitor", "com.example.monitor", "Device Monitor")
    for clone in ("DeviceMonitor", "device-monitor"):
        _bundle(estate.clones / clone, "Device_Monitor", "com.example.monitor", "DM")
    out = estate.check("Device Monitor", "diff")
    assert out["success"] is False and "/device-monitor/" in out["error"]


# ── packages ─────────────────────────────────────────────────────────────────

REQS = "# what it needs\nFoo_Bar==2.1  # pinned\nbaz[extra]>=1.0,<2 \\\n   --hash=sha256:00\n"


@pytest.fixture
def widget(estate):
    path = _bundle(estate.live, "Widget", "com.example.widget", "Widget", requirements=REQS)
    return SimpleNamespace(path=path, packages=path / "Contents" / "Packages",
                           went=estate.went, asked=estate.asked,
                           check=lambda: estate.check("Widget", "packages"),
                           refresh=lambda **k: call_tool(estate.ctx, "plugin_refresh_deps",
                                                         plugin_name="Widget", **k))


def _fill(widget):
    foo = _library(widget.path, "foo-bar", "2.1.0")
    baz = _library(widget.path, "baz", "1.4")
    (widget.packages / MARKER).write_text("ok", encoding="utf-8")
    return foo, baz


def test_a_whole_folder_is_said_to_be_whole(widget):
    _fill(widget)
    out = widget.check()
    assert out["success"] is True and out["message"] == "Every library is there and whole."
    assert [(p["name"], p["version"]) for p in out["packages"]] == [("baz", "1.4"),
                                                                   ("foo-bar", "2.1.0")]
    assert not {"missing", "incomplete", "wrong_version", "not_checked"} & set(out)


def test_a_folder_that_has_gone_is_not_called_stdlib_only(widget):
    out = widget.check()
    assert out["packages_dir_exists"] is False and out["missing"] == ["Foo_Bar", "baz"]
    assert "stdlib" not in out["message"]
    assert "Foo_Bar and baz" in out["message"] and "next starts" in out["message"]


def test_an_emptied_folder_is_reported_and_the_marker_matters(widget):
    widget.packages.mkdir()
    assert "when the plugin next starts" in widget.check()["message"]
    (widget.packages / MARKER).write_text("ok", encoding="utf-8")
    out = widget.check()
    assert out["missing"] == ["Foo_Bar", "baz"] and "plugin_refresh_deps" in out["message"]


def test_one_missing_library_is_named(widget):
    foo, _ = _fill(widget)
    shutil.rmtree(foo)
    shutil.rmtree(widget.packages / "foo_bar-2.1.0.dist-info")
    out = widget.check()
    assert out["missing"] == ["Foo_Bar"] and "Foo_Bar" in out["message"]


def test_a_library_whose_files_have_gone_is_incomplete(widget):
    foo, baz = _fill(widget)
    shutil.rmtree(foo)
    (baz / "core.py").unlink()
    (baz / "core.pyc").write_text("", encoding="utf-8")
    out = widget.check()
    found = {i["name"]: (i["files_missing"], i["files_listed"]) for i in out["incomplete"]}
    assert found == {"foo-bar": (2, 2), "baz": (1, 2)}
    assert "baz and foo-bar" in out["message"] and "delete the Packages folder" in out["message"]


def test_no_install_record_means_not_checked_not_fine(widget):
    _library(widget.path, "foo-bar", "2.1")
    _library(widget.path, "baz", "1.4", record=False)
    out = widget.check()
    assert [n["name"] for n in out["not_checked"]] == ["baz"]
    assert "Not checked: baz." in out["message"] and "could be checked" in out["message"]


def test_the_wrong_pinned_version_is_reported(widget):
    _library(widget.path, "foo-bar", "1.6.1")
    _library(widget.path, "baz", "1.4")
    out = widget.check()
    assert out["wrong_version"] == [{"name": "Foo_Bar", "wanted": "2.1", "found": "1.6.1"}]


@pytest.mark.parametrize("pin, there", [
    ("2024.07.04", "2024.7.4"), ("2024.01", "2024.1"), ("1.0.0-beta1", "1.0.0b1"),
    ("1.0-1", "1.0.post1"), ("2.0", "2.0+cpu"), ("2.0+CPU", "2.0+cpu"), ("v1.0.0", "1"),
    ("1.0.c2", "1.0rc2"), ("1.0-preview", "1.0rc0"), ("1.0.rev3", "1.0.post3"),
    ("1.0_dev", "1.0.dev0"), ("0!1.0", "1.0"), ("1.0a", "1.0alpha0"), ("2.0+a-1", "2.0+a.1"),
])
def test_one_version_in_two_spellings_is_one_version(pin, there):
    assert packages_check._same_version(pin, there) is True


@pytest.mark.parametrize("pin, there", [
    ("1.0", "1.0.post1"), ("1.0", "1.0rc1"), ("1.0a1", "1.0b1"), ("1.0", "1.0.dev0"),
    ("1.10", "1.1"), ("10", "1"), ("2.0+cpu", "2.0"), ("2.0+cpu", "2.0+cu1"), ("1!1.0", "1.0"),
    ("1.0b1", "1.0b2"), ("1.0.post1", "1.0.post2"), ("0", "0.1"),
])
def test_two_versions_are_still_two(pin, there):
    assert packages_check._same_version(pin, there) is False


def test_a_healthy_library_pinned_in_another_spelling_is_not_called_wrong(estate):
    path = _bundle(estate.live, "Cert", "com.example.cert", "Cert",
                   requirements="certifi==2024.07.04\n")
    _library(path, "certifi", "2024.7.4")
    assert estate.check("Cert", "packages")["message"] == "Every library is there and whole."


def test_a_version_that_cannot_be_compared_is_not_checked_rather_than_wrong(estate):
    path = _bundle(estate.live, "Local", "com.example.local", "Local",
                   requirements="thing===our-build\n")
    _library(path, "thing", "1.0")
    out = estate.check("Local", "packages")
    assert "wrong_version" not in out and out["not_checked"][0]["name"] == "thing"
    assert "could not be compared" in out["not_checked"][0]["why"]


def test_an_old_copy_beside_the_right_one_is_reported(widget):
    _library(widget.path, "foo-bar", "2.1")
    (widget.packages / "foo_bar-1.6.1.dist-info").mkdir()
    _library(widget.path, "baz", "1.4")
    out = widget.check()
    assert out["wrong_version"] == [{"name": "Foo_Bar", "wanted": "2.1", "found": "1.6.1, 2.1"}]


def test_a_pin_with_a_condition_is_not_held_against_the_library(estate):
    path = _bundle(estate.live, "Cond", "com.example.cond", "Cond",
                   requirements="foo==1.0 ; python_version < '3.9'\nfoo==2.0 ; "
                                "python_version >= '3.9'\n")
    _library(path, "foo", "2.0")
    assert "wrong_version" not in estate.check("Cond", "packages")


@pytest.mark.parametrize("lost", ["_fast.so", "libfast.dylib"])
def test_a_lost_compiled_module_is_noticed(widget, lost):
    foo = _library(widget.path, "foo-bar", "2.1", files=("__init__.py", lost))
    _library(widget.path, "baz", "1.4")
    assert "incomplete" not in widget.check()
    (foo / lost).unlink()
    assert widget.check()["incomplete"][0]["examples"] == [f"foo_bar/{lost}"]


def test_a_plugin_that_came_with_its_libraries_is_not_told_to_delete_them(estate):
    path = _bundle(estate.live, "Own", "com.example.own", "Own")
    (_library(path, "foo", "1.0") / "core.py").unlink()
    out = estate.check("Own", "packages")
    assert "install the plugin again" in out["message"]
    assert "elete the Packages folder" not in out["message"]


def test_a_folder_of_the_right_name_with_no_record_is_not_called_missing(widget):
    _library(widget.path, "baz", "1.4")
    (widget.packages / "foo_bar").mkdir()
    out = widget.check()
    assert "missing" not in out and out["not_checked"][0]["name"] == "Foo_Bar"
    assert "what version" in out["not_checked"][0]["why"]


def test_requirements_in_another_encoding_are_still_read(widget):
    (widget.path / "Contents" / "Server Plugin" / "requirements.txt").write_bytes(
        "foo-bar==2.1  # caf\u00e9\nbaz\n".encode("latin-1"))
    assert widget.check()["missing"] == ["foo-bar", "baz"]


def test_a_plugin_that_needs_nothing_says_so(estate):
    _bundle(estate.live, "Plain", "com.example.plain", "Plain", requirements="# nothing\n\n")
    out = estate.check("Plain", "packages")
    assert out["packages"] == [] and "needs none" in out["message"] and "missing" not in out


def test_loose_libraries_with_no_record_are_not_called_none(estate):
    path = _bundle(estate.live, "Old", "com.example.old", "Old")
    (path / "Contents" / "Packages" / "handmade").mkdir(parents=True)
    out = estate.check("Old", "packages")
    assert "needs none" not in out["message"] and "handmade" in out["message"]


def test_requirement_lines_of_every_shape(tmp_path):
    f = tmp_path / "requirements.txt"
    f.write_text("\ufeffplain\nname @ https://example.com/x.whl\ngit+https://example.com/y\n"
                 "-r more.txt\n--index-url https://example.com\nold ; python_version < '3.9'\n"
                 "a==1.*\nb===1.0\nc ~= 2.0\nd<3\n./local.whl\n", encoding="utf-8")
    wanted, unread = packages_check.read_requirements(str(f))
    assert [w["name"] for w in wanted] == ["plain", "name", "old", "a", "b", "c", "d"]
    assert {w["name"]: w["pin"] for w in wanted if w["pin"]} == {"b": "1.0"}
    assert wanted[2]["condition"] == "python_version < '3.9'"
    assert unread == ["git+https://example.com/y", "-r more.txt", "./local.whl"]


def test_a_conditional_requirement_that_is_not_there_is_not_called_missing(estate):
    _bundle(estate.live, "Cond", "com.example.cond", "Cond",
            requirements="old; python_version < '3.9'\n")
    out = estate.check("Cond", "packages")
    assert "missing" not in out and out["not_checked"][0]["name"] == "old"
    assert "only needed when python_version < '3.9'" in out["message"]
    assert "understood" not in out["message"]


# ── refreshing ───────────────────────────────────────────────────────────────

UP = {"success": True, "started": True, "running": True, "plugin_id": "com.example.widget",
      "message": "Widget restarted as 1.0 in 2 s.", "errors": 0}


def _server(monkeypatch, enabled=True):
    # No restart(): plugin_refresh_deps must go through restart_plugin's own way.
    plugin = SimpleNamespace(pluginFolderPath="/x", isEnabled=lambda: enabled)
    monkeypatch.setattr(pdt.indigo.server, "getPlugin", lambda pid: plugin)


def test_refresh_with_the_folder_gone_restarts_rather_than_refusing(widget, monkeypatch):
    _server(monkeypatch)
    widget.went.update(UP)
    out = widget.refresh(restart=True)
    assert out["success"] is True and out["restarted"] is True
    assert widget.asked == ["com.example.widget"]
    assert out["markers_removed"] == [] and "no Packages folder" in out["message"]
    assert "restarted as 1.0" in out["message"] and out["restart"]["errors"] == 0
    assert "next starts" in widget.refresh()["message"]


def test_refresh_does_not_call_a_restart_that_failed_or_has_not_ended_restarted(widget,
                                                                                monkeypatch):
    _server(monkeypatch)
    widget.went.update(success=False, started=False, error="Widget did not stay up.")
    out = widget.refresh(restart=True)
    assert out["success"] is False and out["restarted"] is False
    assert "did not stay up" in out["error"]
    widget.went.clear()
    widget.went.update(success=True, started=False, stage="starting",
                       message="Widget is still starting after 10 s.")
    out = widget.refresh(restart=True)
    assert out["success"] is True and out["restarted"] is None
    assert "still starting" in out["message"] and out["restart"]["stage"] == "starting"


def test_refresh_warns_that_a_part_gutted_library_is_not_replaced(widget):
    foo, _ = _fill(widget)
    (foo / "core.py").unlink()
    out = widget.refresh()
    assert out["markers_removed"] == [MARKER] and "foo-bar" in out["warning"]
    assert not (widget.packages / MARKER).exists()


@pytest.mark.parametrize("wrong", ["gutted", "version"])
def test_refresh_does_not_restart_into_an_install_that_mends_nothing(widget, monkeypatch, wrong):
    _server(monkeypatch)
    widget.went.update(UP)
    if wrong == "gutted":
        foo, _ = _fill(widget)
        (foo / "core.py").unlink()
    else:
        _library(widget.path, "foo-bar", "1.6.1")
        _library(widget.path, "baz", "1.4")
    out = widget.refresh(restart=True)
    assert out["restarted"] is False and widget.asked == []
    assert "Did not restart" in out["message"] and str(widget.packages) in out["message"]
    assert "restart_plugin" in out["message"]


def test_refresh_says_when_there_is_nothing_for_indigo_to_install(estate):
    path = _bundle(estate.live, "Own", "com.example.own", "Own")
    _library(path, "foo", "1.0")
    out = call_tool(estate.ctx, "plugin_refresh_deps", plugin_name="Own")
    assert "nothing to install" in out["warning"]


def test_refresh_removes_the_marker_older_indigo_versions_write(widget):
    _fill(widget)
    (widget.packages / MARKER).rename(widget.packages / "pip-install-log-success.txt")
    assert widget.refresh()["markers_removed"] == ["pip-install-log-success.txt"]


def test_refresh_of_a_plugin_that_needs_nothing_is_refused(estate):
    _bundle(estate.live, "Plain", "com.example.plain", "Plain")
    out = call_tool(estate.ctx, "plugin_refresh_deps", plugin_name="Plain")
    assert out["success"] is False and "nothing to refresh" in out["error"]


def test_refresh_reaches_a_plugin_in_the_disabled_folder(estate, monkeypatch):
    path = _bundle(estate.off, "Off", "com.example.off", "Off One", requirements="foo\n")
    _library(path, "foo", "1.0")
    _server(monkeypatch, enabled=False)
    out = call_tool(estate.ctx, "plugin_refresh_deps", plugin_name="Off One", restart=True)
    assert out["restarted"] is False and "not enabled" in out["message"]
    assert estate.asked == []
