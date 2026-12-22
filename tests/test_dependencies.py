#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_dependencies.py
# Description: get_dependencies converts Indigo's nested lists into real JSON arrays.
# Author:      CliveS & Claude Opus 5.5
# Date:        24-09-2026
# Version:     1.0
#
# Moved unchanged from the release-named files in the 3.0 spring clean:
#   test_v210_fixes.py (v2.10.0)


import json
import logging
import sys
from types import SimpleNamespace

import pytest

from conftest import call_tool


# ── H10: get_dependencies deep-converts nested lists ─────────────────────────

def test_deps_to_plain_deep_converts_nested_lists():
    from mcp_server.common.indigo_plain import deps_to_plain
    # Emulate getDependencies() shape: a mapping of bucket -> list of {ID,Name}.
    deps = {
        "devices":     [{"ID": 1, "Name": "Kitchen Light"}],
        "triggers":    [],
        "schedules":   [{"ID": 5, "Name": "Nightly"}],
    }
    out = deps_to_plain(deps)
    assert out["devices"] == [{"ID": 1, "Name": "Kitchen Light"}]
    assert out["schedules"][0]["Name"] == "Nightly"
    assert out["triggers"] == []
    # Crucially, the nested lists survive a JSON round-trip as real arrays,
    # not the {} the encoder produced for a raw indigo.List.
    assert json.loads(json.dumps(out))["devices"][0]["ID"] == 1


# ── which object is meant: the finder the other automation tools use ─────────

LAMP, NUMBERED = 401000001, 401000002


@pytest.fixture
def asked(monkeypatch):
    """The ids Indigo was asked about."""
    ind, ids = sys.modules["indigo"], []
    for namespace, collection in (("device", "devices"), ("variable", "variables"),
                                  ("trigger", "triggers"), ("schedule", "schedules"),
                                  ("actionGroup", "actionGroups")):
        monkeypatch.setattr(ind, collection, {
            LAMP: SimpleNamespace(id=LAMP, name="Hall Lamp"),
            NUMBERED: SimpleNamespace(id=NUMBERED, name="2025")}, raising=False)
        monkeypatch.setattr(ind, namespace, SimpleNamespace(
            getDependencies=lambda oid: ids.append(oid) or {"triggers": []}), raising=False)
    return ids


def _dependencies(kind, oid):
    from mcp_server.tools.extended_tools import ExtendedToolsHandler
    handler = ExtendedToolsHandler(None, logging.getLogger("test-dependencies"))
    return call_tool(SimpleNamespace(extended_tools_handler=handler), "get_dependencies",
                     kind=kind, id=oid)


KINDS = pytest.mark.parametrize("kind", ["device", "variable", "trigger", "schedule",
                                         "action_group"])


@KINDS
@pytest.mark.parametrize("form, oid", [(LAMP, LAMP), (float(LAMP), LAMP), (str(LAMP), LAMP),
                                       ("Hall Lamp", LAMP), ("hall lamp ", LAMP),
                                       ("2025", NUMBERED)])
def test_the_object_meant_is_the_one_asked_about(asked, kind, form, oid):
    reply = _dependencies(kind, form)
    assert reply["success"] is True and reply["id"] == oid
    assert asked == [oid]


@KINDS
@pytest.mark.parametrize("bent", [LAMP + 0.9, True, f"{LAMP:_}", f"+{LAMP}", 999, None])
def test_an_id_that_is_nothings_is_refused_and_indigo_is_not_asked(asked, kind, bent):
    reply = _dependencies(kind, bent)
    noun = kind.replace("_", " ")
    assert reply["success"] is False and noun in reply["error"]
    assert asked == []


def test_what_indigo_says_depends_on_it_comes_back(asked, monkeypatch):
    found = {"triggers": [{"ID": 401000001, "Name": "Hall Motion"}], "schedules": []}
    monkeypatch.setattr(sys.modules["indigo"].device, "getDependencies", lambda oid: found)
    reply = _dependencies("device", LAMP)
    assert reply["dependencies"] == found
