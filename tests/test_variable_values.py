#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_variable_values.py
# Description: One rule for a variable's value, whichever road it leaves by. A
#              value whose variable's name marks it as a credential, and a
#              login inside any value, is hidden everywhere, and only a key
#              with admin can read it, by asking for that variable by its id.
# Author:      CliveS & Claude Opus 5.6
# Date:        22-12-2026
# Version:     1.0

import json
import logging
import threading
from collections import deque
from types import SimpleNamespace

import pytest

import masking_table as table
from masking_table import LONG
from mcp_server import registry
from mcp_server.adapters import indigo_data_provider as provider_mod
from mcp_server.common import device_props as dp
from mcp_server.common.device_props import MASK
from mcp_server.common.tool_cache import ToolCache
from mcp_server.handlers.list_handlers import ListHandlers
from mcp_server.mcp_handler import MCPHandler
from mcp_server.security import RateLimiter, ScopeManager
from mcp_server.tools.variable_control.variable_control_handler import VariableControlHandler

SECRET_ID, PLAIN_ID, STREAM_ID = 900000001, 900000002, 900000003
URL = "rtsp://me:pw-1@192.0.2.9/1"
KEYS = {"tokens": {"desk": {"name": "desk", "scopes": ["read", "write", "admin"]},
                   "phone": {"name": "phone", "scopes": ["read"]},
                   "tablet": {"name": "tablet", "scopes": ["read", "write"]}}}


class Var(dict):
    """An Indigo variable: attributes, and dict() of it for the whole record."""

    readOnly = False

    def __init__(self, vid, name, value):
        super().__init__(id=vid, name=name, value=value, folderId=0, readOnly=False)

    def __getattr__(self, name):
        try:
            return self[name]
        except KeyError:
            raise AttributeError(name) from None


class Vars(dict):
    folders = ()

    def __iter__(self):
        return iter(list(self.keys()))


@pytest.fixture()
def house(tmp_path, monkeypatch):
    variables = Vars({v.id: v for v in (Var(SECRET_ID, "wifi_password", LONG),
                                        Var(PLAIN_ID, "house_mode", "away"),
                                        Var(STREAM_ID, "porch_stream", URL))})

    def update(vid, value):
        variables[vid] = Var(vid, variables[vid].name, value)

    def create(name, value="", folder=0):
        variables[900000009] = Var(900000009, name, value)
        return variables[900000009]

    monkeypatch.setattr(provider_mod, "indigo", SimpleNamespace(
        variables=variables, variable=SimpleNamespace(updateValue=update, create=create)))
    log = logging.getLogger("variable-values")
    (tmp_path / "scopes.json").write_text(json.dumps(KEYS), encoding="utf-8")
    h = object.__new__(MCPHandler)
    h.logger = log
    h.scope_manager = ScopeManager(scopes_file=str(tmp_path / "scopes.json"), logger=log)
    h.rate_limiter = RateLimiter(logger=log)
    h.tool_cache = ToolCache(default_ttl=60, logger=log)
    h._telemetry_lock, h._tool_call_log, h._tool_error_count = threading.Lock(), deque(), 0
    h.entity_index_manager = h.change_log = None
    h.data_provider = provider_mod.IndigoDataProvider(logger=log)
    h.list_handlers = ListHandlers(data_provider=h.data_provider, logger=log)
    h.variable_control_handler = VariableControlHandler(h.data_provider, logger=log)
    h.variables = variables
    h.plugin = None
    h._tools = h._build_tools()
    return h


def _call(h, tool, args, key):
    reply = h._handle_tools_call(1, {"name": tool, "arguments": args},
                                 headers={"authorization": f"Bearer {key}"})
    return json.loads(reply["result"]["content"][0]["text"])


@pytest.mark.parametrize("first,second", [("desk", "phone"), ("phone", "desk")])
def test_only_an_admin_key_reads_a_credential_by_id_whoever_asked_first(house, first, second):
    # The reply is held for the next caller, so each order is tried.
    for key in (first, second, first):
        got = _call(house, "get_variable_by_id", {"variable_id": SECRET_ID}, key)
        if key == "desk":
            assert got["value"] == LONG and "masked" not in got
        else:
            assert got["value"] == MASK and got["masked"] is True
            assert LONG not in json.dumps(got) and "admin" in got["masked_note"]


def test_a_write_key_cannot_read_it_either(house):
    assert _call(house, "get_variable_by_id", {"variable_id": SECRET_ID}, "tablet")["value"] == MASK


def test_a_login_inside_a_value_is_hidden_the_same_way(house):
    got = _call(house, "get_variable_by_id", {"variable_id": STREAM_ID}, "phone")
    assert got["value"] == f"rtsp://{MASK}@192.0.2.9/1" and got["masked"] is True
    assert _call(house, "get_variable_by_id", {"variable_id": STREAM_ID}, "desk")["value"] == URL


def test_an_ordinary_value_is_shown_to_every_key_and_says_nothing_of_masking(house):
    for key in ("phone", "desk"):
        got = _call(house, "get_variable_by_id", {"variable_id": PLAIN_ID}, key)
        assert got["value"] == "away" and "masked" not in got and "masked_note" not in got


def test_an_admin_key_that_cannot_be_given_the_value_sees_it_hidden(house, monkeypatch):
    def fail(vid):
        raise RuntimeError("no answer")
    monkeypatch.setattr(house.data_provider, "variable_value", fail)
    got = _call(house, "get_variable_by_id", {"variable_id": SECRET_ID}, "desk")
    assert got["value"] == MASK and got["masked"] is True


@pytest.mark.parametrize("name,value,hidden", table.in_a_variable())
def test_the_name_is_judged_as_a_settings_is(name, value, hidden):
    assert dp.shown_variable_value(name, str(value)) == (MASK if hidden else str(value))


@pytest.mark.parametrize("name", ["alarm_code", "PIN", "door_code", "Front_Gate_Code", "userCode",
                                  "keypad_pin", "wifi_password"])
def test_a_door_code_or_a_pin_is_not_given_to_a_key_without_admin(house, name):
    from mcp_server.webhooks import blanking
    house.variables[SECRET_ID] = Var(SECRET_ID, name, "482137")
    for key in ("phone", "tablet"):
        assert "482137" not in json.dumps(
            _call(house, "get_variable_by_id", {"variable_id": SECRET_ID}, key))
    assert _call(house, "get_variable_by_id", {"variable_id": SECRET_ID}, "desk")["value"] \
        == "482137"
    assert "482137" not in json.dumps(
        _call(house, "variable_update", {"variable_id": SECRET_ID, "value": "482138"}, "tablet"))
    assert blanking.is_hidden(name, "482137"), "a webhook hides the same ones"


@pytest.mark.parametrize("value,shown", [("true", True), ("False", True), ("yes", True),
                                         ("No", True), ("on", True), (" off ", True),
                                         ("", True), ("2026-12-01", False), ("1", False)])
def test_a_yes_or_a_no_says_nothing_of_a_credential(value, shown):
    assert dp.shown_variable_value("wifi_password_set", value) == (value if shown else MASK)


def test_the_same_rule_through_a_resource(house):
    house._resources = {}
    house._register_resources()

    def read(uri, key):
        reply = house._handle_resources_read(1, {"uri": uri}, {"authorization": f"Bearer {key}"})
        return reply["result"]["contents"][0]["text"]
    uri = f"indigo://variables/{SECRET_ID}"
    assert json.loads(read(uri, "phone"))["value"] == MASK
    assert json.loads(read(uri, "tablet"))["value"] == MASK, "nor one that can write"
    assert json.loads(read(uri, "desk"))["value"] == LONG
    for key in ("phone", "desk"):
        assert LONG not in read("indigo://variables", key)


def test_a_change_does_not_show_the_old_value_or_the_new_one(house, caplog):
    with caplog.at_level(logging.DEBUG):
        got = _call(house, "variable_update", {"variable_id": SECRET_ID, "value": "new-one-77"},
                    "tablet")
        made = _call(house, "variable_create", {"name": "door_pin", "value": "482199"}, "tablet")
    assert got == {"previous": MASK, "current": MASK, "masked": True}
    assert made["value"] == MASK
    assert house.variables[SECRET_ID].value == "new-one-77", "the variable gets the real value"
    assert house.variables[900000009].value == "482199"
    for hidden in (LONG, "new-one-77", "482199"):
        assert hidden not in caplog.text and hidden not in json.dumps([got, made])
    assert _call(house, "variable_update", {"variable_id": PLAIN_ID, "value": "home"},
                 "tablet") == {"previous": "away", "current": "home"}


@pytest.mark.parametrize("value", [{"user": "me", "password": "pw-1-long"},
                                   ["a", {"api_key": "pw-1-long"}]])
def test_a_login_inside_a_list_or_an_object_is_hidden_as_well(house, caplog, value):
    # Such a value is stored as JSON text, and the rule is asked about that.
    with caplog.at_level(logging.DEBUG):
        made = _call(house, "variable_create", {"name": "camera", "value": value}, "tablet")
        got = _call(house, "variable_update", {"variable_id": PLAIN_ID, "value": value}, "tablet")
    assert json.loads(house.variables[900000009].value) == value
    assert json.loads(house.variables[PLAIN_ID].value) == value
    assert "pw-1-long" not in caplog.text + json.dumps([made, got])
    assert MASK in made["value"] and MASK in got["current"] and got["masked"] is True
    assert "JSON" in made["note"] and made["note"] == got["note"]


def test_the_log_line_hides_the_new_value_when_the_reply_does_not_repeat_it(house, caplog,
                                                                           monkeypatch):
    monkeypatch.setattr(house.data_provider, "update_variable", lambda vid, value: {})
    with caplog.at_level(logging.DEBUG):
        _call(house, "variable_update", {"variable_id": SECRET_ID, "value": "new-one-77"}, "tablet")
    assert "wifi_password: " in caplog.text and "new-one-77" not in caplog.text


def test_the_search_index_holds_no_credential(house):
    held = house.data_provider.get_all_variables_unfiltered()
    assert [v["value"] for v in held] == [MASK, "away", f"rtsp://{MASK}@192.0.2.9/1"]
    assert not any("masked_note" in v for v in held), "the note would be searched as well"


def test_the_home_status_and_the_audit_hide_it(monkeypatch):
    from mcp_server.tools.audit import audit_handler as ah
    from mcp_server.tools.home_status import home_status_handler as hs
    from test_device_props import _Devices

    dev = SimpleNamespace(id=1, name="Battery Manager", enabled=True, states={},
                          deviceTypeId=hs.SIGEN_MANAGER_TYPE, pluginId=hs.SIGEN_PLUGIN_ID)
    word = sorted(hs._ENERGY_VARIABLE_WORDS)[0]
    fake = SimpleNamespace(
        devices=_Devices([dev]), triggers={}, variables=_Devices([
            Var(1, f"{word}_api_key", LONG), Var(2, f"{word}_level", "71")]),
        variable=SimpleNamespace(getDependencies=lambda vid: {}))
    monkeypatch.setattr(hs, "indigo", fake, raising=False)
    snap = hs.HomeStatusHandler(None, logging.getLogger("t"))._sigen_snapshot()
    assert snap["variables"] == {f"{word}_api_key": MASK, f"{word}_level": "71"}

    monkeypatch.setattr(ah, "indigo", fake)
    monkeypatch.setattr(ah, "_scripts_dirs", lambda: [])
    monkeypatch.setattr(ah, "_iter_script_files", lambda *_a: iter(()))
    out = ah.AuditHandler(data_provider=None,
                          logger=logging.getLogger("t")).audit_variables()
    assert out["unreferenced_count"] == 2 and LONG not in json.dumps(out)


def test_the_tools_description_says_who_can_read_one():
    assert "admin" in registry.spec_for("get_variable_by_id").description


def test_a_read_only_variable_is_not_written(house):
    house.variables[PLAIN_ID].readOnly = True
    got = _call(house, "variable_update", {"variable_id": PLAIN_ID, "value": "home"}, "desk")
    assert "read-only" in got["error"] and got.get("success") is not True
    assert house.variables[PLAIN_ID]["value"] == "away"
