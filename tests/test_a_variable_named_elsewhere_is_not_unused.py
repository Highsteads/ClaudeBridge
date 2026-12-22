#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_a_variable_named_elsewhere_is_not_unused.py
# Description: audit(check="variables") looks where find_automation_references
#              looks before it calls a variable unused.
# Author:      CliveS & Claude Opus 5.6
# Date:        22-12-2026
# Version:     1.0

import logging
from types import SimpleNamespace

import pytest

import small_house
from mcp_server.common import plugin_prefs
from mcp_server.tools.audit import audit_handler as ah

ASKED, OTHER, LAMP = 712345678, 798765432, 733333333


class Store:
    """The automations as saved: which variables their steps' text names."""

    def __init__(self, named=(), available=True):
        self.named, self.available = set(named), available

    def freshness(self):
        return {"available": self.available}

    def find_references(self, kind, oid):
        return [{"id": 9}] if kind == "variable" and oid in self.named else []


class Rows(list):
    """A collection as Indigo gives one: walked for its objects."""
    folders = ()


class Unreadable:
    id, name, enabled, pluginId = LAMP, "Lamp", True, "a.b"

    @property
    def globalProps(self):
        raise RuntimeError("gone")


def lamp(props=None):
    return SimpleNamespace(id=LAMP, name="Lamp", enabled=True, pluginId="a.b",
                           globalProps={"a.b": props or {}})


@pytest.fixture
def audit(monkeypatch, tmp_path):
    def run(other="0", devices=(), prefs="", store=Store(), folder=True):
        held = SimpleNamespace(id=OTHER, name="Holder", value=other, readOnly=False)
        asked = SimpleNamespace(id=ASKED, name="Asked", value="7", readOnly=False)
        monkeypatch.setattr(ah, "indigo", SimpleNamespace(
            devices=Rows(devices), variables=Rows([asked, held]),
            variable=SimpleNamespace(getDependencies=lambda _vid: {})), raising=False)
        monkeypatch.setattr(ah, "_scripts_dirs", lambda: ["here"])
        monkeypatch.setattr(ah, "_scan_scripts_for_ids", lambda _dirs: {})
        monkeypatch.setattr(ah, "_iter_script_files", lambda *_a: iter(()))
        (tmp_path / "made.up.plugin.indiPref").write_text(
            f'<Prefs type="dict"><said type="string">{prefs}</said></Prefs>', encoding="utf-8")
        monkeypatch.setattr(plugin_prefs, "PREFS_DIR_OVERRIDE",
                            str(tmp_path if folder else tmp_path / "gone"))
        handler = ah.AuditHandler(data_provider=None, logger=logging.getLogger("t"))
        handler.structure_store = store
        out = handler.audit_variables()
        assert out["success"] is True and out["unreferenced_count"] == len(out["unreferenced"])
        return {row["id"] for row in out["unreferenced"]}, out.get("not_checked", "")
    return run


def test_one_that_nothing_names_is_listed(audit):
    assert audit(devices=[lamp()]) == ({ASKED, OTHER}, "")


@pytest.mark.parametrize("where", [
    dict(store=Store(named=[ASKED])),
    dict(other=f"The figure is %%v:{ASKED}%%."),
    dict(other=str(ASKED)),
    dict(devices=[lamp({"text": f"%%v:{ASKED}%%"})]),
    dict(devices=[lamp({"list": ["1", {"variable": ASKED}]})]),
    dict(prefs=f"%%v:{ASKED}%%"),
    dict(prefs=str(ASKED)),
])
def test_one_named_somewhere_else_is_not(audit, where):
    assert audit(**where) == ({OTHER}, "")


def test_its_own_value_and_a_device_of_that_number_do_not_count(audit):
    # %%d:ID:state%% names a device, whatever variable shares the number.
    assert audit(other=f"{OTHER} and %%d:{ASKED}:onOffState%%") == ({ASKED, OTHER}, "")


@pytest.mark.parametrize("fault, said", [
    (dict(store=None), "messages and scripts could not be searched"),
    (dict(store=Store(available=False)), "messages and scripts could not be searched"),
    (dict(devices=[lamp(), Unreadable()]), "the settings of 1 device(s) could not be read"),
    (dict(folder=False), "plugins' settings files could not all be searched"),
])
def test_a_place_that_could_not_be_searched_is_named(audit, fault, said):
    listed, not_checked = audit(**fault)
    assert listed == {ASKED, OTHER} and said.lower() in not_checked.lower()


def test_the_plugin_gives_the_audit_its_store(tmp_path, monkeypatch):
    for house in small_house.whole(monkeypatch, tmp_path):
        assert house.h.audit_handler.structure_store is house.h.indidb_store is not None
