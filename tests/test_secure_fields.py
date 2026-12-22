#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_secure_fields.py
# Description: The fields a plugin marks secure="true" are found wherever they
#              are declared: in a disabled or renamed bundle, in a template
#              file, in the JSON form of a settings file; and a list that
#              could not be read is told apart from an empty one.
# Author:      CliveS & Claude Opus 5.6
# Date:        22-12-2026
# Version:     1.0

import importlib.util
import json
import os
import plistlib
import shutil
from types import SimpleNamespace

import pytest

from mcp_server.common import device_props as dp
from mcp_server.common import plugin_prefs
from mcp_server.common.device_props import MASK

PLUGIN = "com.example.gate"


@pytest.fixture()
def house(tmp_path, monkeypatch):
    """A Plugins folder, a Plugins (Disabled) folder beside it, and one plugin."""
    enabled, disabled = tmp_path / "Plugins", tmp_path / "Plugins (Disabled)"
    enabled.mkdir()
    disabled.mkdir()
    monkeypatch.setattr(dp, "PLUGINS_DIR_OVERRIDE", str(enabled))
    monkeypatch.setattr(dp, "_PLUGIN_SCAN_AT", None)
    dp._CONTENTS_BY_PLUGIN.clear()
    dp._SECURE_BY_PATH.clear()

    def bundle(files, folder=enabled, name="Gate", plugin_id=PLUGIN):
        contents = folder / f"{name}.indigoPlugin" / "Contents"
        (contents / "Server Plugin").mkdir(parents=True, exist_ok=True)
        with open(contents / "Info.plist", "wb") as fh:
            plistlib.dump({"CFBundleIdentifier": plugin_id}, fh)
        for file, text in files.items():
            path = contents / "Server Plugin" / file
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        return contents.parent

    yield SimpleNamespace(enabled=enabled, disabled=disabled, bundle=bundle, root=tmp_path)
    dp._CONTENTS_BY_PLUGIN.clear()
    dp._SECURE_BY_PATH.clear()


def _xml(field, extra=""):
    return (f'<Devices><Device id="d"><ConfigUI><Field id="{field}" secure="true"/>'
            f'<Field id="zone"/>{extra}</ConfigUI></Device></Devices>')


def test_a_disabled_plugins_fields_are_found(house):
    house.bundle({"Devices.xml": _xml("word")}, folder=house.disabled)
    assert dp.redact_props({"word": "opensesame", "zone": "1"}, PLUGIN) \
        == {"word": MASK, "zone": "1"}


def test_an_enabled_copy_wins_over_a_disabled_one(house):
    house.bundle({"Devices.xml": _xml("old")}, folder=house.disabled)
    house.bundle({"Devices.xml": _xml("new")})
    assert dp._secure_fields(PLUGIN) == {"new"}


def test_a_bundle_renamed_or_switched_off_is_found_again_at_once(house):
    bundle = house.bundle({"Devices.xml": _xml("word")})
    assert dp._secure_fields(PLUGIN) == {"word"}
    renamed = bundle.with_name("Gate 2.indigoPlugin")
    bundle.rename(renamed)
    assert dp._secure_fields(PLUGIN) == {"word"}
    shutil.move(str(renamed), str(house.disabled))
    assert dp._secure_fields(PLUGIN) == {"word"}


def test_an_unknown_plugin_is_looked_for_once_in_a_while(house, monkeypatch):
    scans = []
    monkeypatch.setattr(dp, "_scan_bundles", lambda folder: scans.append(folder) or {})
    for _ in range(5):
        assert dp.secure_fields_read("com.example.none") == (frozenset(), False)
    assert len(scans) == 2, "each folder once"


@pytest.mark.parametrize("tag", ["Template", "Template1", "Template4"])
@pytest.mark.parametrize("file", ["parts/login.xml", "parts/login"])
def test_a_template_file(house, tag, file):
    house.bundle({"Devices.xml": _xml("word", f'<{tag} file="{file}" id="cam"/>'),
                  "parts/login.xml": '<Template><Field id="_FIELDIDWord" secure="true"/>'
                                     '<Field id="plain"/></Template>'})
    assert dp.secure_fields_read(PLUGIN) == ({"word", "camWord"}, True)


def test_a_template_that_is_missing_or_outside_the_plugin_is_not_read(house):
    (house.root / "outside.xml").write_text('<Template><Field id="x" secure="true"/></Template>')
    outside = "../../../../outside.xml"
    server = house.bundle({"Devices.xml": _xml("word", f'<Template file="{outside}"/>')}) \
        / "Contents" / "Server Plugin"
    assert os.path.isfile(server / outside), "the test names a file that is there"
    assert dp.secure_fields_read(PLUGIN) == ({"word"}, False)
    house.bundle({"Devices.xml": _xml("word", '<Template file="gone.xml"/>')})
    assert dp.secure_fields_read(PLUGIN) == ({"word"}, False)


def test_a_changed_template_is_read_again(house):
    template = '<Template><Field id="{}" secure="true"/></Template>'
    house.bundle({"Devices.xml": _xml("word", '<Template file="t.xml"/>'),
                  "t.xml": template.format("first")})
    assert dp._secure_fields(PLUGIN) == {"word", "first"}
    house.bundle({"t.xml": template.format("another")})
    assert dp._secure_fields(PLUGIN) == {"word", "another"}


JSON_FORM = """{
  // the login "page"
  "Devices": {"Device": [{"@id": "d", /* one */ "ConfigUI": {
      "Field": [{"@id": "word", "@secure": "true", "Label": {"$": "see http://x//y"}},
                {"@id": "flag", "@secure": true}, {"@id": "zone"}],
      "Template": {"@file": "t"}}}]}
}"""


def test_the_json_form_comes_before_the_xml(house):
    bundle = house.bundle({"Devices.xml": _xml("fromxml")})
    assert dp._secure_fields(PLUGIN) == {"fromxml"}
    house.bundle({"Devices.json": JSON_FORM,
                  "t.json": '{"Template": {"Field": {"@id": "inner", "@secure": "TRUE"}}}'})
    assert dp.secure_fields_read(PLUGIN) == ({"word", "flag", "inner"}, True)
    os.remove(bundle / "Contents" / "Server Plugin" / "Devices.json")
    assert dp._secure_fields(PLUGIN) == {"fromxml"}


def test_a_broken_json_form_still_gives_the_xmls_fields(house):
    house.bundle({"Devices.xml": _xml("word"), "Devices.json": "{not json"})
    assert dp.secure_fields_read(PLUGIN) == ({"word"}, False)


def test_none_declared_is_not_could_not_be_read(house):
    house.bundle({"Devices.xml": "<Devices/>", "Actions.xml": "<Actions><broken"})
    assert dp.secure_fields_read(PLUGIN, "Devices.xml") == (frozenset(), True)
    assert dp.secure_fields_read(PLUGIN, "Events.xml") == (frozenset(), True)     # no such file
    assert dp.secure_fields_read(PLUGIN, "Actions.xml") == (frozenset(), False)
    assert dp.secure_fields_read("com.example.none", "Devices.xml") == (frozenset(), False)


def test_an_actions_and_an_events_own_secure_fields(house):
    from mcp_server.tools.automation_detail import detail_renderer
    house.bundle({"Actions.xml": '<Actions><Field id="phrase" secure="true"/></Actions>',
                  "Events.xml": '<Events><Field id="sender" secure="true"/></Events>'})
    meta = {PLUGIN: {"phrase": "opensesame", "sender": "s-1"}}
    trigger = {"Class": 598, "PluginID": PLUGIN, "MetaProps": meta,
               "ActionGroup": {"ActionSteps": [
                   {"Class": 999, "PluginID": PLUGIN, "MetaProps": meta}]}}
    shown = detail_renderer.render_trigger_details(trigger, lambda kind, i: None)
    assert shown["event"]["config"] == {"phrase": "opensesame", "sender": MASK}
    assert shown["action_steps"][0]["config"] == {"phrase": MASK, "sender": "s-1"}


def test_a_step_kept_under_another_plugins_id_is_masked_by_that_plugins_fields(house):
    from mcp_server.tools.automation_detail import detail_renderer
    house.bundle({"Actions.xml": '<Actions><Field id="phrase" secure="true"/></Actions>'})
    step = {"Class": 999, "PluginID": "com.example.other",
            "MetaProps": {PLUGIN: {"phrase": "opensesame", "zone": 2}}}
    shown = detail_renderer.render_action_steps([step], lambda kind, i: None)
    assert shown[0]["config"] == {PLUGIN: {"phrase": MASK, "zone": 2}}


def test_a_file_that_cannot_be_looked_at_is_not_none_declared(house, monkeypatch):
    house.bundle({"Devices.xml": _xml("word")})
    real = os.stat

    def stat(path, *args, **kwargs):
        if str(path).endswith("Devices.xml"):
            raise PermissionError(path)
        return real(path, *args, **kwargs)
    monkeypatch.setattr(dp.os, "stat", stat)
    monkeypatch.setattr(dp, "_elements", lambda path: (_ for _ in ()).throw(OSError(path)))
    assert dp.secure_fields_read(PLUGIN) == (frozenset(), False)


def test_a_plugins_answer_loses_the_fields_it_marks_secure(house):
    from mcp_server.tools.plugin_control import plugin_control_handler as pch
    house.bundle({"Actions.xml": '<Actions><Field id="phrase" secure="true"/></Actions>'})
    assert pch._shown_reply({"phrase": "opensesame", "zone": 2}, PLUGIN) \
        == {"phrase": MASK, "zone": 2}


def test_the_reply_hides_an_actions_secure_field(house):
    from mcp_server.tools.plugin_control import plugin_control_handler as pch
    house.bundle({"Actions.xml": '<Actions><Field id="phrase" secure="true"/></Actions>'})
    props = {"phrase": "opensesame", "cfg": {"phrase": "again"}}
    assert pch._setting_names(props) == "settings: cfg, phrase"
    assert pch._props_echo(props, PLUGIN) == {"phrase": MASK, "cfg": {"phrase": MASK}}


def _status(house, monkeypatch, config):
    from mcp_server.tools.plugin_control import plugin_control_handler as pch
    house.bundle({"PluginConfig.xml": config})
    prefs = house.root / "prefs"
    prefs.mkdir(exist_ok=True)
    (prefs / f"{PLUGIN}.indiPref").write_text(
        '<Prefs type="dict"><phrase type="string">opensesame</phrase></Prefs>')
    monkeypatch.setattr(plugin_prefs, "PREFS_DIR_OVERRIDE", str(prefs))
    plugin = SimpleNamespace(isEnabled=lambda: True, isRunning=lambda: True,
                             pluginDisplayName="Gate")
    monkeypatch.setattr(pch, "indigo", SimpleNamespace(
        server=SimpleNamespace(getPlugin=lambda plugin_id: plugin)), raising=False)
    handler = pch.PluginControlHandler(data_provider=None)
    monkeypatch.setattr(handler, "_scan_plugins",
                        lambda include_disabled: [{"id": PLUGIN, "name": "Gate"}])
    return handler.get_plugin_status(PLUGIN, include_prefs=True)


def test_plugin_status_says_when_the_secure_fields_could_not_be_read(house, monkeypatch):
    good = _status(house, monkeypatch, '<PluginConfig><Field id="phrase" secure="true"/>'
                                       '</PluginConfig>')
    assert good["prefs"] == {"phrase": MASK}
    assert "marked secure in PluginConfig.xml, are hidden" in good["prefs_note"]
    none = _status(house, monkeypatch, "<PluginConfig/>")
    assert none["prefs"] == {"phrase": "opensesame"}
    assert "could not be read" not in none["prefs_note"]
    bad = _status(house, monkeypatch, "<PluginConfig><broken")
    assert "could not be read" in bad["prefs_note"]
    assert "are hidden" in bad["prefs_note"] and "another secret may be showing" in bad["prefs_note"]
    assert json.dumps(bad)


# ── When the plugins are looked for and read again ───────────────────────────

def test_the_first_look_is_made_however_lately_the_mac_started(house, monkeypatch):
    # A clock that counts from the boot reads a few seconds on a Mac just started.
    spec = importlib.util.spec_from_file_location("device_props_just_loaded", dp.__file__)
    fresh = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(fresh)
    monkeypatch.setattr(fresh, "PLUGINS_DIR_OVERRIDE", str(house.enabled))
    monkeypatch.setattr(fresh, "time", SimpleNamespace(monotonic=lambda: 5.0))
    house.bundle({"Devices.xml": _xml("word")})
    assert fresh.secure_fields_read(PLUGIN) == (frozenset({"word"}), True)


def test_a_plugin_installed_later_is_found_after_a_while(house, monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(dp, "time", SimpleNamespace(monotonic=lambda: now[0]))
    assert dp.secure_fields_read(PLUGIN) == (frozenset(), False)
    house.bundle({"Devices.xml": _xml("word")})
    assert dp.secure_fields_read(PLUGIN) == (frozenset(), False), "not looked for again yet"
    now[0] += 301
    assert dp.secure_fields_read(PLUGIN) == (frozenset({"word"}), True)


def test_each_plugins_block_of_a_device_is_masked_by_that_plugins_fields(house):
    house.bundle({"Devices.xml": _xml("phrase")})
    data = {"globalProps": {PLUGIN: {"phrase": "opensesame", "zone": 2}}}
    shown = dp.redact_device_data(data, "com.example.owner")
    assert shown["globalProps"] == {PLUGIN: {"phrase": MASK, "zone": 2}}


def test_other_plugins_settings_that_cannot_be_read_are_left_out(house):
    class Unreadable:
        def keys(self):
            raise OSError("gone")
    data = {"globalProps": Unreadable()}
    assert dp.redact_device_data(data)["globalProps"] == {}
