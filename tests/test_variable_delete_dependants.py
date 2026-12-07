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

import sys
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from conftest import dispatch_tool
from mcp_server import runtime_config

from test_delete_dependants import _Coll, _ctx

AWAY, SPARE = 61230981, 61230982
WATCH, OTHER, GROUP = 48213381, 48213382, 81234577


@pytest.fixture
def house(monkeypatch):
    before = runtime_config.get("allow_destructive_delete")
    mod = sys.modules["indigo"]
    variables = _Coll({AWAY: SimpleNamespace(id=AWAY, name="house_away", folderId=0),
                       SPARE: SimpleNamespace(id=SPARE, name="spare_flag", folderId=0)})
    triggers = _Coll({WATCH: SimpleNamespace(id=WATCH, name="Away Changed", variableId=AWAY),
                      OTHER: SimpleNamespace(id=OTHER, name="Hall Motion", deviceId=91234560)})
    schedules = _Coll({})
    groups = _Coll({GROUP: SimpleNamespace(id=GROUP, name="Set Away")})
    variable_ns = MagicMock()

    def _delete(vid):
        variables.pop(vid, None)
        if vid == AWAY:
            triggers.pop(WATCH, None)
            groups.pop(GROUP, None)
    variable_ns.delete.side_effect = _delete
    for name, value in (("variables", variables), ("triggers", triggers),
                        ("schedules", schedules), ("actionGroups", groups),
                        ("variable", variable_ns)):
        monkeypatch.setattr(mod, name, value, raising=False)
    yield SimpleNamespace(variables=variables, variable=variable_ns)
    runtime_config.configure(allow_destructive_delete=before)


@pytest.mark.parametrize("ident", [AWAY, "house_away", "HOUSE_AWAY"])
def test_the_refusal_names_the_triggers_that_watch_the_variable(house, tmp_path, ident):
    runtime_config.configure(allow_destructive_delete=True)
    err = dispatch_tool(tmp_path, "variable_delete", {"variable_id": ident}, **_ctx())
    assert err["code"] == -32099
    assert "Away Changed" in err["message"] and str(WATCH) in err["message"]
    assert "Hall Motion" not in err["message"]
    house.variable.delete.assert_not_called()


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
    assert "will also delete" not in err["message"]
    reply = dispatch_tool(tmp_path, "variable_delete", {"variable_id": SPARE, "confirm": True},
                          **_ctx())
    assert reply["success"] is True and reply["also_deleted"] == []
