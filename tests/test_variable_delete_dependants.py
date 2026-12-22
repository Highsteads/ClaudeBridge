#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_variable_delete_dependants.py
# Description: Deep review batch E, item X2. Indigo deletes the triggers that
#              watch a variable when the variable is deleted (measured on
#              Indigo 09-10-2026). variable_delete now does what delete_device
#              does: the refusal for want of confirm names the watching
#              triggers, and the reply lists in also_deleted every automation
#              that really went.
# Author:      CliveS & Claude Opus 5.5
# Date:        07-12-2026
# Version:     1.0

import pytest

from conftest import dispatch_tool
from mcp_server import runtime_config

from measured_indigo import MeasuredHouse
from test_delete_dependants import _ctx

AWAY, SPARE = 61230981, 61230982
WATCH, OTHER, GROUP = 48213381, 48213382, 81234577


@pytest.fixture
def house(monkeypatch):
    before = runtime_config.get("allow_destructive_delete")
    h = MeasuredHouse()
    h.add("variable", AWAY, "house_away")
    h.add("variable", SPARE, "spare_flag")
    h.add("trigger", WATCH, "Away Changed", variableId=AWAY)
    h.add("trigger", OTHER, "Hall Motion", deviceId=91234560)
    h.add("action_group", GROUP, "Set Away")
    h.uses.append((("action_group", GROUP), ("variable", AWAY)))
    yield h.install(monkeypatch)
    runtime_config.configure(allow_destructive_delete=before)


@pytest.mark.parametrize("ident", [AWAY, "house_away", "HOUSE_AWAY"])
def test_the_refusal_names_the_triggers_that_watch_the_variable(house, tmp_path, ident):
    runtime_config.configure(allow_destructive_delete=True)
    err = dispatch_tool(tmp_path, "variable_delete", {"variable_id": ident}, **_ctx())
    assert err["code"] == -32099
    assert "Away Changed" in err["message"] and str(WATCH) in err["message"]
    assert "Hall Motion" not in err["message"]
    assert house.calls == []


def test_the_reply_lists_what_went_with_the_variable(house, tmp_path):
    runtime_config.configure(allow_destructive_delete=True)
    reply = dispatch_tool(tmp_path, "variable_delete", {"variable_id": AWAY, "confirm": True},
                          **_ctx())
    assert reply["success"] is True
    gone = {(g["kind"], g["id"]) for g in reply["also_deleted"]}
    assert gone == {("trigger", WATCH), ("action_group", GROUP)}
    assert reply["also_deleted_count"] == 2


def test_a_variable_nothing_watches_reports_an_empty_list(house, tmp_path):
    runtime_config.configure(allow_destructive_delete=True)
    err = dispatch_tool(tmp_path, "variable_delete", {"variable_id": SPARE}, **_ctx())
    assert "will go" not in err["message"]
    reply = dispatch_tool(tmp_path, "variable_delete", {"variable_id": SPARE, "confirm": True},
                          **_ctx())
    assert reply["success"] is True and reply["also_deleted"] == []
