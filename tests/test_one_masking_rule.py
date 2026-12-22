#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_one_masking_rule.py
# Description: Every place that hides a credential gives the answers in
#              masking_table.py: device props, states, display values and
#              addresses, plugin settings, automation details, the event log
#              line and echo of a plugin action, the change log, history from
#              both databases, home status, the audit, a field or a filter of
#              list_devices and the redactor.
# Author:      CliveS & Claude Opus 5.6
# Date:        22-12-2026
# Version:     1.0

import json
import time

import pytest

import masking_table as table
from list_house import House, RelayDevice, names_in
from masking_table import ACTION, LONG, SETTING, STATE
from mcp_server.common import device_props as dp
from mcp_server.common import plugin_prefs
from mcp_server.common.device_props import MASK
from mcp_server.security import change_log
from mcp_server.security.secret_redactor import (SecretRedactor, credential_values_from_source,
                                                 is_credential_name)
from mcp_server.tools.automation_detail import detail_renderer
from test_device_action_reply import rig  # noqa: F401 (a fixture)
from test_history_postgres import fake_pg

PNG = "iVBORw0KGgo" + "A" * 900


# ── Settings, states and display values ─────────────────────────────────────

@pytest.mark.parametrize("name,value,hidden", table.names(SETTING))
def test_a_setting(name, value, hidden):
    expected = MASK if hidden else value
    assert dp.redact_props({name: value}) == {name: expected}
    assert plugin_prefs.mask({name: value}, frozenset())[0] == {name: expected}
    device = dp.redact_device_data({"globalProps": {"com.example": {name: value}},
                                    "ownerProps": {"inner": [{name: value}]}})
    assert device["globalProps"]["com.example"][name] == expected
    assert device["ownerProps"]["inner"][0][name] == expected


@pytest.mark.parametrize("name,value,hidden", table.names(STATE))
def test_a_state_its_twin_and_its_display_value(name, value, hidden):
    data = dp.redact_device_data({
        "states": {name: value, f"{name}.ui": str(value), "onOffState": True},
        "displayStateId": name, "displayStateVal": value, "displayStateValRaw": value,
        "displayStateValUi": f"{value} "})
    expected = MASK if hidden else value
    assert data["states"] == {name: expected, f"{name}.ui": MASK if hidden else str(value),
                              "onOffState": True}
    assert data["displayStateVal"] == expected and data["displayStateValRaw"] == expected
    assert data["displayStateValUi"] == (MASK if hidden else f"{value} ")


def _ask_one(monkeypatch, tmp_path, tool, **args):
    house = House(monkeypatch, tmp_path, devices=args.pop("devices"))
    reply = house.ask(tool, **args)
    return reply, (reply["devices"] if tool == "list_devices" else [reply])


@pytest.mark.parametrize("tool,which", [("list_devices", {"ids": [1]}),
                                        ("get_device_by_id", {"device_id": 1})])
@pytest.mark.parametrize("name,value,hidden", table.names(SETTING))
def test_a_setting_picked_by_name(monkeypatch, tmp_path, tool, which, name, value, hidden):
    device = RelayDevice(1, "Plug", pluginId="com.example.a", globalProps={
        "com.example.a": {name: value}, "com.example.b": {name: value}})
    fields = [f"props.{name}", f"props[com.example.b].{name}"]
    _, rows = _ask_one(monkeypatch, tmp_path, tool, devices=[device], fields=fields, **which)
    assert [rows[0][f] for f in fields] == [MASK if hidden else value] * 2


@pytest.mark.parametrize("name,value,hidden", table.names(STATE))
def test_a_state_picked_by_name_and_put_to_a_filter(monkeypatch, tmp_path, name, value, hidden):
    """A filter on a hidden state must not say whether a guess was right."""
    device = RelayDevice(1, "Plug", states={name: value})
    for tool, which in (("list_devices", {"ids": [1]}), ("get_device_by_id", {"device_id": 1})):
        _, rows = _ask_one(monkeypatch, tmp_path, tool, devices=[device], fields=[name], **which)
        assert rows[0][name] == (MASK if hidden else value), tool
    reply, _ = _ask_one(monkeypatch, tmp_path, "list_devices", devices=[device],
                        state_filter={name: value})
    assert names_in(reply) == ([] if hidden else ["Plug"])
    assert hidden is False or str(value) not in json.dumps(reply["state_filter_note"])


@pytest.mark.parametrize("text,left", table.texts())
def test_a_text_wherever_it_is_shown(text, left):
    assert dp.mask_text(text) == left
    data = dp.redact_device_data({
        "pluginProps": {"note": text}, "states": {"note": text, "note.ui": text},
        "displayStateId": "note", "displayStateValUi": text, "address": text,
        "resolvedAddress": text})
    assert data["pluginProps"]["note"] == left
    assert data["states"] == {"note": left, "note.ui": left}
    assert data["displayStateValUi"] == left
    assert data["address"] == left and data["resolvedAddress"] == left
    assert dp.mask_text(left) == left, "masking twice changes nothing more"


def test_a_display_value_with_no_state_named_is_hidden_when_it_repeats_one():
    data = dp.redact_device_data({"states": {"pincode": "123-45-678", "mode": "on"},
                                  "displayStateValUi": "123-45-678", "displayStateValRaw": "on"})
    assert data["displayStateValUi"] == MASK and data["displayStateValRaw"] == "on"


def test_a_count_shown_with_its_unit_is_still_a_count():
    data = dp.redact_device_data({"states": {"happyHourTokens": 4}, "displayStateValUi": "4 left",
                                  "displayStateId": "happyHourTokens"})
    assert data["displayStateValUi"] == "4 left"


@pytest.mark.parametrize("name,count,twin", [
    ("tokensUsed", 123456, "123456"), ("happyHourTokens", 4, "4 tokens"),
    ("tokensUsed", "12", "12 used so far")])
def test_a_counts_twin_is_shown_with_it_however_it_is_written(name, count, twin):
    states = {name: count, f"{name}.ui": twin}
    assert dp.redact_states(states) == states
    assert dp.redact_states(dict(reversed(states.items()))) == states


def test_a_tokens_twin_is_hidden_with_it_even_when_it_looks_like_a_count():
    states = {"happyHourTokens": LONG, "happyHourTokens.ui": "4"}
    assert set(dp.redact_states(states).values()) == {MASK}
    assert dp.redact_states({"tokensUsed.ui": LONG}) == {"tokensUsed.ui": MASK}
    assert dp.redact_states({"tokensUsed.ui": "12"}) == {"tokensUsed.ui": "12"}


def test_an_empty_state_or_a_flag_under_a_credentials_name_says_what_it_is():
    states = {"pincode": "", "wifiPass": None, "accessToken": True}
    assert dp.redact_states(states) == states


def test_a_flag_is_not_a_count():
    assert not dp.is_token_count("maxTokens", True)


def test_a_picture_under_a_credential_name_says_that_it_is_one():
    svg, webp = "PHN2Zy" + "A" * 900, "UklGR" + "A" * 900
    for picture in (PNG, "data:image/png;base64," + PNG, svg, webp):
        said = f"[image, {len(picture)} characters]"
        assert dp.redact_props({"qrCode": picture}) == {"qrCode": said}
        assert dp.redact_states({"qrCode": picture}) == {"qrCode": said}
    assert dp.redact_props({"apiToken": "A" * 900}) == {"apiToken": MASK}
    assert dp.redact_props({"icon": PNG}) == {"icon": PNG}


def test_a_devices_address_is_raw_to_compare_and_masked_to_show():
    class Camera(dict):
        pluginId = "com.example.cameras"
        globalProps = {"com.example.cameras": {"address": "rtsp://me:pw-1@192.0.2.9/1"}}
        address = ""

    dev = Camera(id=1, name="Camera", address="")
    assert dp.device_address(dev) == "rtsp://me:pw-1@192.0.2.9/1"
    data = dp.device_dict(dev)
    assert data["resolvedAddress"] == f"rtsp://{MASK}@192.0.2.9/1"
    assert "pw-1" not in json.dumps(data)


def test_the_time_taken_grows_with_the_text_and_no_faster():
    size = 200_000
    for piece in ("a.", "a://b:", "@", "a:@", "?a=", "a-", "-u ", "curl -u ", "a://b:c?", "a-token", "x-a-", "x-hm:/", "//",
                  "Authorization:", "Authorization: 'a\n", "'Authorization'=b,", "; password=",
                  " --token=", ";    ",
                  ';password="', ";pwd={", ';password="a""', ';password="\\\\"', ' --password "a\\" b',
                  " --password 'a'\\'", ";password=\"\\\";a", "\\", "Authorization=\"a ",
                  ';password="a', " --password ", ' --token "a',
                  "server=", ";pwd=a", ";server=a;pwd=b", "--", "bearer ", "://@", "ab", " ", "[", '{"a":', "https://a@"):
        text = "curl :// = @ " + piece * (size // len(piece))
        start = time.thread_time()
        dp.mask_text(text)
        assert time.thread_time() - start < 2.0, piece


# What each text shape has hidden since before quotes and blanks were read. A
# shape added later must not take away the words an older one looks for.
_PARTS = ["Authorization=", "Authorization: ", '"', '\\"', "'", "Digest ", "Bearer ", "Basic ",
          "SEEN1x", "SEEN2y", ";", " ", " --", "password=", "token=", "Password ", "&", "?key=",
          "response=", "{", "}", "http://a:b@c/", "Pwd=", "Server=x;", ", ", "x", "+ ", "$("]


def test_no_shape_uncovers_what_another_hides(monkeypatch):
    import random
    import re
    pick = random.Random(22)
    texts = ["".join(pick.choices(_PARTS, k=pick.randint(3, 14))) for _ in range(20_000)]
    now = [dp.mask_text(t) for t in texts]
    never = re.compile(r"(?!)")
    monkeypatch.setattr(dp, "_HELD", never)
    monkeypatch.setattr(dp, "_FLAG", never)
    monkeypatch.setattr(dp, "_CONNECTION", never)
    hid = 0
    for text, shown in zip(texts, now):
        without = dp.mask_text(text)
        for mark in ("SEEN1x", "SEEN2y"):
            assert shown.count(mark) <= without.count(mark), text
            hid += without.count(mark) < text.count(mark)
    assert hid > 1000, "the made-up texts hold something to hide"


def test_json_nested_too_deep_to_search_is_hidden_whole():
    deep = "[" * 100_000 + "]" * 100_000
    assert dp.mask_text(deep) == MASK
    nested = '{"a":' * 600 + '{"password": "pw-1"}' + "}" * 600
    assert "pw-1" not in dp.redact_props({"spec": nested})["spec"]


# ── Automations ─────────────────────────────────────────────────────────────

def _lookup(kind, entity_id):
    return "Somewhere"


@pytest.mark.parametrize("name,value,hidden", table.names(ACTION))
def test_an_automations_plugin_step_and_event(name, value, hidden):
    expected = MASK if hidden else value
    meta = {"com.example.lock": {name: value, "cfg": {name: value}}}
    step = {"Class": 999, "PluginID": "com.example.lock", "MetaProps": meta}
    trigger = {"Class": 598, "PluginID": "com.example.lock", "MetaProps": meta, "ID": 1,
               "ActionGroup": {"ActionSteps": [step]}}
    shown = detail_renderer.render_trigger_details(trigger, _lookup)
    assert shown["event"]["config"] == {name: expected, "cfg": {name: expected}}
    assert shown["action_steps"][0]["config"] == {name: expected, "cfg": {name: expected}}
    assert meta["com.example.lock"][name] == value, "the record itself is untouched"


def test_get_automation_as_a_client_calls_it(tmp_path):
    from types import SimpleNamespace

    from conftest import dispatch_tool
    from mcp_server.tools.automation_detail.automation_detail_handler import (
        AutomationDetailHandler)

    record = {"ID": 700000001, "Name": "Unlock", "ActionSteps": [
        {"Class": 999, "PluginID": "com.example.lock", "MetaProps": {"com.example.lock": {
            "userCode": "4821", "stream": "rtsp://me:pw-1@192.0.2.9/1", "slot": 3}}}]}
    store = SimpleNamespace(get_structure=lambda kind, i: record, freshness=lambda: "now",
                            get_name=lambda kind, i: None)
    handler = AutomationDetailHandler(data_provider=None, structure_store=store,
                                      log_query_handler=None)
    handler._resolve_structure = lambda kind, i: (record["ID"], record, None)
    reply = dispatch_tool(tmp_path, "get_automation", {"kind": "action_group", "id": 700000001},
                          automation_detail_handler=handler)
    assert reply["action_steps"][0]["config"] == {
        "userCode": MASK, "stream": f"rtsp://{MASK}@192.0.2.9/1", "slot": 3}
    assert "4821" not in json.dumps(reply) and "pw-1" not in json.dumps(reply)
    assert record["ActionSteps"][0]["MetaProps"]["com.example.lock"]["userCode"] == "4821"


def test_a_step_whose_plugin_is_not_among_its_settings_is_masked_too():
    step = {"Class": 999, "PluginID": "com.example.lock",
            "MetaProps": {"com.example.other": {"userCode": "4821", "zone": 2}}}
    shown = detail_renderer.render_action_steps([step], _lookup)
    assert shown[0]["config"] == {"com.example.other": {"userCode": MASK, "zone": 2}}


def test_what_a_variable_with_a_credentials_name_is_given_or_compared_with_is_hidden():
    def shown(name, value):
        record = {"Class": 502, "VarID": 7, "VarValue": value, "ID": 1,
                  "Condition": {"Type": 100, "ConditionList": {"Conditions": [
                      {"Type": 3, "VarID": 7, "VarValue": value}]}},
                  "ActionGroup": {"ActionSteps": [
                      {"Class": detail_renderer.schema.ACTION_CLASS_VARIABLE, "VarID": 7,
                       "VarValue": value}]}}
        out = detail_renderer.render_trigger_details(record, lambda kind, i: name)
        return [out["event"]["value"], out["condition"]["conditions"][0]["value"],
                out["action_steps"][0]["value"]]

    for name, value, hidden in table.in_a_variable():
        assert shown(name, str(value)) == [MASK if hidden else str(value)] * 3, name
    assert shown("stream", "rtsp://me:pw-1@cam/1") == [f"rtsp://{MASK}@cam/1"] * 3
    assert shown(None, "4821") == ["4821"] * 3


def test_what_a_hidden_state_is_compared_with_is_hidden():
    trigger = {"Class": 501, "DeviceID": 5, "DeviceStateSelector": "pincode",
               "DeviceStateValue": "123-45-678", "ID": 1,
               "Condition": {"Type": 7, "DevID": 5, "DevState": "pincode",
                             "DevValue": "123-45-678"}}
    text = json.dumps(detail_renderer.render_trigger_details(trigger, _lookup))
    assert "123-45-678" not in text and MASK in text
    trigger.update(DeviceStateSelector="mode", DeviceStateValue="boost", Condition=None)
    assert detail_renderer.render_trigger_details(trigger, _lookup)["event"]["value"] == "boost"
    trigger.update(DeviceStateSelector="happyHourTokens", DeviceStateValue="4")
    assert detail_renderer.render_trigger_details(trigger, _lookup)["event"]["value"] == "4"


# ── A call: the event log line, the echo and the change log ─────────────────

@pytest.mark.parametrize("name,value,hidden", table.names(ACTION))
def test_the_event_log_line_and_the_echo(rig, name, value, hidden):  # noqa: F811
    plugin = rig.install(None)
    out = rig.handler.execute_device_action("go", plugin_id="com.acme.rules", props={name: value})
    line = [m for m in rig.logged if m.startswith("execute_device_action:")][-1]
    assert line.endswith(f"[settings: {name}]"), "the line names a setting, never its value"
    assert out["props_sent"] == {name: MASK if hidden else value}
    assert plugin.calls[0][1]["props"] == {name: value}, "the plugin gets the real value"


def test_a_plugins_answer_loses_its_credentials_and_keeps_its_readings(rig):  # noqa: F811
    rig.install({"code": 200, "key": "zone-1", "items": [{"apiToken": LONG, "tokensUsed": 5}],
                 "stream": "rtsp://me:pw-1@192.0.2.9/1", "wifiPass": LONG})
    out = rig.handler.execute_device_action("ask", plugin_id="com.acme.rules")
    assert out["plugin_returned"] == {
        "code": 200, "key": "zone-1", "items": [{"apiToken": MASK, "tokensUsed": 5}],
        "stream": f"rtsp://{MASK}@192.0.2.9/1", "wifiPass": MASK}


def test_props_that_cannot_be_checked_are_not_shown(rig, monkeypatch):  # noqa: F811
    def fail(*args, **kwargs):
        raise RuntimeError("no")
    monkeypatch.setattr(dp, "mask_tree", fail)
    rig.install({"note": "opensesame"})
    out = rig.handler.execute_device_action("go", plugin_id="com.acme.rules",
                                            props={"phrase": "opensesame"})
    assert "opensesame" not in json.dumps(out) and "opensesame" not in "".join(rig.logged)
    assert out["success"] is True, "the action itself was run"


@pytest.mark.parametrize("name,value,hidden", table.names(ACTION))
def test_the_change_log(name, value, hidden):
    expected = change_log.REDACTED_ARG if hidden else value
    kept = change_log.redact_args({"props": {name: value}, name: value}, {},
                                  tool="execute_device_action")
    assert kept == {"props": {name: expected}, name: expected}


@pytest.mark.parametrize("text,left", table.texts())
def test_a_text_in_the_change_log_and_the_event_log(rig, text, left):  # noqa: F811
    assert change_log.redact_args({"props": {"note": text}}, {}) == {"props": {"note": left}}
    rig.install(None)
    out = rig.handler.execute_device_action("go", plugin_id="com.acme.rules",
                                            props={"note": text})
    line = [m for m in rig.logged if m.startswith("execute_device_action:")][-1]
    assert line.endswith("[settings: note]") and out["props_sent"]["note"] == left


def test_a_known_number_is_not_kept_in_the_change_log():
    known = {"73519024": "PIN_CODE"}
    assert change_log.redact_args(
        {"value": 73519024, "props": {"slot": 73519024.0, "list": [73519024, 7], "on": True}},
        known) == {"value": "[redacted PIN_CODE]", "props": {
            "slot": "[redacted PIN_CODE]", "list": ["[redacted PIN_CODE]", 7], "on": True}}
    assert change_log.redact_args({"props": {"73519024": 1}}, known) \
        == {"props": {"[redacted PIN_CODE]": 1}}


def test_the_change_log_keeps_the_code_that_was_run_and_nothing_else_named_code():
    args = {"code": "print(1)", "mode": "exec"}
    assert change_log.redact_args(args, {}, tool="execute_indigo_python") == args
    assert change_log.redact_args({"code": "4821"}, {}, tool="lock_unlock")["code"] \
        == change_log.REDACTED_ARG
    inner = {"code": "x", "more": {"code": "4821"}}
    kept = change_log.redact_args(inner, {}, tool="execute_indigo_python")
    assert kept == {"code": "x", "more": {"code": change_log.REDACTED_ARG}}


@pytest.mark.parametrize("name", ["authentication", "private", "hubpass", "NVRPASS2",
                                  "authorizationHeader", "signature"])
def test_the_change_log_is_kept_for_good_so_it_hides_the_doubtful_names_too(name):
    assert change_log.redact_args({name: "abc"}, {}) == {name: change_log.REDACTED_ARG}
    kept = change_log.redact_args({"spec": json.dumps({name: "abc"})}, {})
    assert json.loads(kept["spec"]) == {name: MASK}


def test_a_lock_code_inside_json_text_is_not_kept_in_the_change_log():
    kept = change_log.redact_args({"spec": '{"userCode": "4821", "slot": 3}'}, {})
    assert json.loads(kept["spec"]) == {"userCode": MASK, "slot": 3}


def test_the_change_logs_error_text_loses_a_login(tmp_path):
    log = change_log.ChangeLog(str(tmp_path), lambda: {})
    entry = {"ts": 0.0, "tool": "restart_plugin", "error": "no reply from rtsp://me:pw-1@cam/1"}
    kept = log._finish(entry)[0]
    log.stop()
    assert kept["error"] == f"no reply from rtsp://{MASK}@cam/1"


def test_the_change_log_passes_the_tools_name_on(tmp_path):
    log = change_log.ChangeLog(str(tmp_path), lambda: {})
    kept = [log._finish({"ts": 0.0, "tool": tool, "args": {"code": "abc"}})[0]["args"]
            for tool in ("execute_indigo_python", "execute_device_action")]
    log.stop()
    assert kept == [{"code": "abc"}, {"code": change_log.REDACTED_ARG}]


def test_no_tools_own_argument_is_taken_for_a_credential_by_mistake():
    from mcp_server import registry
    hidden = {(name, arg) for name, spec in registry.load().items()
              for arg in (spec.properties or {})
              if is_credential_name(arg)}
    # The confirm token and the hook's token are credentials, change_log's key
    # is only a filter on a read, and the code that was run is kept by name.
    assert hidden == {("execute_indigo_python", "code"), ("webhook_create", "auth_token"),
                      ("confirm", "token"), ("change_log", "key")}


# ── History, from both databases ────────────────────────────────────────────

@pytest.fixture()
def history(tmp_path, monkeypatch):
    """history(columns, rows) -> the handler, over a table holding them; the
    same table is read through SQLite and through the PostgreSQL path."""
    import sqlite3
    from datetime import datetime, timedelta, timezone

    from mcp_server.tools.plugin_dev_tools import plugin_dev_tools_handler as mod

    path = str(tmp_path / "indigo_history.sqlite")

    def build(columns, rows, database):
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        conn = sqlite3.connect(path)
        conn.execute("DROP TABLE IF EXISTS device_history_9")
        conn.execute("DROP TABLE IF EXISTS variable_history_5")
        conn.execute("CREATE TABLE device_history_9 (id INTEGER PRIMARY KEY, ts TIMESTAMP, "
                     + ", ".join(f'"{c}" {t}' for c, t in columns) + ")")
        conn.execute("CREATE TABLE variable_history_5 (id INTEGER PRIMARY KEY, ts TIMESTAMP, "
                     "value TEXT)")
        for i, row in enumerate(rows):
            at = (now - timedelta(hours=30 if i == 0 else 3, minutes=-i)).isoformat(sep=" ")
            conn.execute(f"INSERT INTO device_history_9 VALUES ({','.join('?' * (len(row) + 2))})",
                         (i + 1, at, *row))
            conn.execute("INSERT INTO variable_history_5 VALUES (?,?,?)", (i + 1, at, str(row[0])))
        conn.commit()
        conn.close()
        monkeypatch.setattr(mod, "_sql_logger_db", lambda: path)
        monkeypatch.setattr(mod, "_indigo_base", lambda: str(tmp_path))
        monkeypatch.setattr(mod, "_sql_logger_type", lambda: database)
        monkeypatch.setattr(mod, "_pg_connect", lambda: fake_pg(mod, path))
        return mod.PluginDevToolsHandler(data_provider=None)

    return build


_VIEWS = {
    "rows": {}, "summary": {"summary": True},
    "buckets": {"bucket_minutes": 60},
}


@pytest.mark.parametrize("database", ["sqlite", "postgresql"])
@pytest.mark.parametrize("view", list(_VIEWS))
def test_history_columns(history, database, view):
    for name, value, _, hidden, _ in table.NAMES:
        column = name.lower()
        rows = [(value, "x"), (value, "y"), (value, "z")]
        handler = history([(column, "TEXT"), ("plainstate", "TEXT")], rows, database)
        reply = handler.device_history(9, hours=6, columns=[column, "plainstate"], **_VIEWS[view])
        assert reply["success"], reply
        text = json.dumps(reply)
        if hidden:
            assert f'"{value}"' not in text, (name, value)
            assert reply["masked_columns"] == [column]
            assert MASK in text
        else:
            assert "masked_columns" not in reply, (name, value)
            assert f'"{value}"' in text and MASK not in text


@pytest.mark.parametrize("database", ["sqlite", "postgresql"])
def test_numbers_under_a_hidden_column(history, database):
    handler = history([("userpin", "INTEGER"), ("happyhourtokens", "INTEGER")],
                      [(4821, 3), (4821, 4), (4821, 5)], database)
    for view in _VIEWS.values():
        reply = handler.device_history(9, hours=6, columns=["userpin", "happyhourtokens"], **view)
        assert "4821" not in json.dumps(reply)
        assert reply["masked_columns"] == ["userpin"]


@pytest.mark.parametrize("database", ["sqlite", "postgresql"])
def test_the_list_of_columns_says_which_will_come_back_hidden(history, database):
    handler = history([("pincode", "TEXT"), ("plainstate", "TEXT"), ("happyhourtokens", "INTEGER"),
                       ("tokensleft", "TEXT")], [("482199", "x", 4, "5")] * 2, database)
    listed = handler.device_history(9, list_columns=True)
    assert listed["masked_columns"] == ["pincode"] and "pincode" in listed["masked_note"]
    assert "tokensleft" in listed["masked_note"], "text that counts tokens is hidden for a token"
    assert "happyhourtokens" not in listed["masked_note"], "a column of numbers holds no token"
    assert "482199" not in json.dumps(listed)
    rows = handler.device_history(9, hours=6)
    assert rows["masked_columns"] == ["pincode"]
    handler = history([("plainstate", "TEXT")], [("x",)] * 2, database)
    listed = handler.device_history(9, list_columns=True)
    assert "masked_columns" not in listed and "masked_note" not in listed


@pytest.mark.parametrize("database", ["sqlite", "postgresql"])
def test_an_old_copy_of_a_hidden_column_is_named_too(history, database):
    """The column the SQL Logger set aside when the state changed its type still
    holds what it held, and comes back hidden when it is asked for."""
    old = "pincode_1764547200123"
    handler = history([("pincode", "TEXT"), (old, "INTEGER"), ("plainstate", "TEXT")],
                      [("482199", 482199, "x")] * 2, database)
    listed = handler.device_history(9, list_columns=True)
    assert listed["old_copies"] == [old] and listed["masked_columns"] == ["pincode", old]
    reply = handler.device_history(9, hours=6, columns=[old])
    assert reply["masked_columns"] == [old] and "482199" not in json.dumps(reply)


@pytest.mark.parametrize("name,hidden", [("alarm_code", True), ("wifi_password", True),
                                         ("house_mode", False)])
def test_a_variable_with_nothing_on_record_is_judged_by_its_value_now(history, monkeypatch, name,
                                                                      hidden):
    """With no row to show, the reply gives what the variable holds now."""
    from types import SimpleNamespace

    from mcp_server.tools.plugin_dev_tools import plugin_dev_tools_handler as mod
    handler = history([("a", "TEXT")], [], "sqlite")
    monkeypatch.setattr(mod.indigo, "variables", {5: SimpleNamespace(value="4821-x")},
                        raising=False)
    reply = handler.variable_history(5, hours=6, name=name)
    assert reply["current_value"] == (MASK if hidden else "4821-x")
    assert (reply.get("masked") is True) is hidden and ("4821" in json.dumps(reply)) is not hidden


def test_the_history_of_a_hidden_variable_says_who_can_read_its_value(history):
    handler = history([("a", "TEXT")], [(LONG,), (LONG,)], "sqlite")
    reply = handler.variable_history(5, hours=6, name="wifi_password")
    assert "get_variable_by_id" in reply["masked_note"] and "admin" in reply["masked_note"]


def _device_9(monkeypatch, *states):
    """Indigo still has device 9, with these states."""
    from types import SimpleNamespace

    from mcp_server.tools.plugin_dev_tools import plugin_dev_tools_handler as mod
    monkeypatch.setattr(mod, "indigo", SimpleNamespace(
        devices={9: SimpleNamespace(states=dict.fromkeys(states, ""))}), raising=False)


@pytest.mark.parametrize("database", ["sqlite", "postgresql"])
@pytest.mark.parametrize("view", list(_VIEWS))
@pytest.mark.parametrize("state", ["lastUserPinUsed", "frontWifiPassNow", "lastPinCount",
                                   "userPinnedMode"])
def test_a_column_is_judged_by_the_states_own_name_too(history, database, view, state,
                                                       monkeypatch):
    """In the lower case of the database a name has lost its words."""
    column = state.lower()
    handler = history([(column, "TEXT")], [("4821",), ("4821",), ("9999",)], database)
    _device_9(monkeypatch, state, "onOffState")
    reply = handler.device_history(9, hours=6, columns=[column], **_VIEWS[view])
    shown = state in ("lastPinCount", "userPinnedMode")
    assert ("4821" in json.dumps(reply)) is ("9999" in json.dumps(reply)) is shown, reply
    assert (reply.get("masked_columns") == [column]) is not shown


@pytest.mark.parametrize("column, shown", [("lastuserpinused", False), ("keypaduserpin", False),
                                           ("userpincount", True), ("lastkeypressed", True)])
def test_a_pin_of_a_device_that_is_gone_is_hidden_by_its_column(history, column, shown,
                                                                monkeypatch):
    handler = history([(column, "TEXT")], [("4821",), ("4821",), ("9999",)], "sqlite")
    _device_9(monkeypatch, "onOffState")            # the state is no longer there
    assert ("9999" in json.dumps(handler.device_history(9, hours=6))) is shown
    from mcp_server.tools.plugin_dev_tools import plugin_dev_tools_handler as mod
    monkeypatch.setattr(mod.indigo, "devices", {})      # nor is the device
    assert ("9999" in json.dumps(handler.device_history(9, hours=6))) is shown


@pytest.mark.parametrize("asked", ["doorState.open", "doorstate_open", "DOORSTATE_OPEN"])
def test_a_column_can_be_named_as_the_state_is(history, asked, monkeypatch):
    handler = history([("doorstate_open", "TEXT"), ("note", "TEXT")],
                      [("no", "x"), ("yes", "y")], "sqlite")
    reply = handler.device_history(9, hours=6, columns=[asked, "note"])
    assert reply["columns"] == ["ts", "doorstate_open", "note"], reply
    reply = handler.device_history(9, hours=6, columns=["doorState.shut"])
    assert "doorState.shut" in reply["error"]


def test_a_column_that_held_one_real_token_is_hidden_whole(history):
    handler = history([("tokensleft", "TEXT")], [("4",), (LONG,), ("5",)], "sqlite")
    for view in ("rows", "summary"):
        reply = handler.device_history(9, hours=60, columns=["tokensleft"], **_VIEWS[view])
        assert LONG not in json.dumps(reply) and reply["masked_columns"] == ["tokensleft"]


@pytest.mark.parametrize("database", ["sqlite", "postgresql"])
@pytest.mark.parametrize("view", list(_VIEWS))
def test_a_login_in_a_history_value(history, database, view):
    url = "rtsp://me:pw-1@192.0.2.9/1"
    handler = history([("stream", "TEXT")], [(url,), (url,)], database)
    reply = handler.device_history(9, hours=6, columns=["stream"], **_VIEWS[view])
    text = json.dumps(reply)
    assert "pw-1" not in text and f"rtsp://{MASK}@192.0.2.9/1" in text
    assert "masked_columns" not in reply


# A made-up keypad: its code is written long before the window, and again a
# few hours ago, so a one-hour window has nothing in it but what held before.
KEYPAD = ([("userpin", "TEXT"), ("plainstate", "TEXT")], [("4821", "idle"), ("4821", "ready")])


@pytest.mark.parametrize("database", ["sqlite", "postgresql"])
@pytest.mark.parametrize("asked, where", [
    ({"columns": ["userpin", "plainstate"]}, ("note", "value_before")),
    ({}, ("last_row_before",)),
    ({"columns": ["userpin", "plainstate"], "summary": True}, ("held_note", "value_before")),
    ({"columns": ["userpin", "plainstate"], "bucket_minutes": 60}, ("columns",)),
])
def test_a_code_from_before_the_window_is_hidden_in_the_notes_too(history, database, asked, where):
    reply = history(*KEYPAD, database).device_history(9, hours=1, **asked)
    assert reply["success"], reply
    assert "4821" not in json.dumps(reply), reply
    assert reply["masked_columns"] == ["userpin"] and "userpin are hidden" in reply["masked_note"]
    for key in where:
        # Said in the same place as the state beside it, which can be shown.
        assert MASK in json.dumps(reply[key]) and "ready" in json.dumps(reply[key]), reply[key]


@pytest.mark.parametrize("database", ["sqlite", "postgresql"])
@pytest.mark.parametrize("hours", [1, 6])
def test_rows_read_for_the_plugins_own_use_are_hidden_too(history, database, hours):
    reply = history(*KEYPAD, database).history_rows(9, hours, ["userpin", "plainstate"])
    assert reply["success"] and "4821" not in json.dumps(reply)
    assert reply["value_before"] == {"userpin": MASK, "plainstate": "ready" if hours == 1 else "idle"}
    assert [r["userpin"] for r in reply["rows"]] == [MASK] * (hours == 6)


@pytest.mark.parametrize("database", ["sqlite", "postgresql"])
@pytest.mark.parametrize("view", list(_VIEWS))
def test_a_token_from_before_the_window_hides_the_counts_after_it(history, database, view):
    handler = history([("tokensleft", "TEXT")], [(LONG,), ("41",), ("42",)], database)
    reply = handler.device_history(9, hours=6, columns=["tokensleft"], **_VIEWS[view])
    text = json.dumps(reply)
    assert LONG not in text and '"41"' not in text and '"42"' not in text
    assert reply["masked_columns"] == ["tokensleft"]


@pytest.mark.parametrize("database", ["sqlite", "postgresql"])
def test_no_figure_is_made_from_a_hidden_number(history, database):
    handler = history([("userpin", "INTEGER")], [(4821,), (4822,), (4823,)], database)
    entry = handler.device_history(9, hours=6, columns=["userpin"], bucket_minutes=60)[
        "columns"]["userpin"]
    assert entry["kind"] == "text" and "not_counted" not in entry and "mean" not in str(entry)
    assert MASK in str(entry["rows"]) and entry["value_at_start"] == MASK


@pytest.mark.parametrize("database", ["sqlite", "postgresql"])
def test_a_long_value_is_masked_before_it_is_cut_short(history, database):
    # Cut first, "https://me:pw-1" would be left without the @ that gives it away.
    value = "x" * 985 + " https://me:pw-1@example.com/x" + "y" * 500
    handler = history([("stream", "TEXT")], [(value,)] * 90, database)
    for reply in (handler.device_history(9, hours=6, columns=["stream"]),
                  handler.variable_history(5, hours=6)):
        assert "cut short" in reply["cut"], list(reply)
        assert "me:p" not in json.dumps(reply)


def test_what_a_variable_holds_now_is_hidden_when_nothing_is_on_record(history, monkeypatch):
    from mcp_server.tools.plugin_dev_tools import plugin_dev_tools_handler as mod
    handler = history([("a", "TEXT")], [], "sqlite")
    for name, value, shown in (("alarm_pin", "4821", MASK), ("plain", "4821", "4821"),
                               ("camera", "rtsp://me:pw-1@192.0.2.9/1",
                                f"rtsp://{MASK}@192.0.2.9/1")):
        monkeypatch.setattr(mod, "_current_variable_value", lambda _vid, _v=value: _v)
        reply = handler.variable_history(5, hours=6, name=name)
        assert reply["current_value"] == shown and reply["note"].count("current_value") == 1
        assert (reply.get("masked") is True) is (name == "alarm_pin")


@pytest.mark.parametrize("database", ["sqlite", "postgresql"])
@pytest.mark.parametrize("summary", [False, True])
def test_variable_history(history, database, summary):
    for name, value, hidden in table.in_a_variable():
        for rows in ([(value,), (value,)], [(value,)]):      # changes; and none in the window
            handler = history([("a", "TEXT")], rows, database)
            reply = handler.variable_history(5, hours=6, summary=summary, name=name)
            assert reply["success"], reply
            text = json.dumps({k: v for k, v in reply.items() if k != "name"})
            assert (f'"{value}"' in text) is not hidden, (name, value, text)
            assert not (hidden and repr(str(value)) in text), "the note repeats the value"
            assert (reply.get("masked") is True) is hidden


def test_the_history_of_a_yes_or_no_is_shown_unless_it_held_more(history):
    def shown(*values):
        handler = history([("a", "TEXT")], [(v,) for v in values], "sqlite")
        return json.dumps(handler.variable_history(5, hours=60, name="wifi_password_set"))
    assert MASK not in shown("true", "false", "true")
    held = shown("true", LONG, "true")
    assert LONG not in held and "true" not in held.replace('"masked": true', "").replace(
        '"success": true', "")


def test_a_variable_with_no_name_still_loses_the_login_in_its_value(history):
    url = "https://me:pw-1@example.com/x"
    handler = history([("a", "TEXT")], [(url,)], "sqlite")
    for summary in (False, True):
        assert "pw-1" not in json.dumps(handler.variable_history(5, hours=6, summary=summary))


# ── The redactor's own list of names ────────────────────────────────────────

@pytest.mark.parametrize("name,value,hidden", table.names(ACTION))
def test_the_redactor_asks_the_same_rule(name, value, hidden):
    if isinstance(value, str) and value == LONG:
        assert is_credential_name(name) is True
    elif "oken" not in name:                 # counts are judged with their value
        assert is_credential_name(name) is hidden


@pytest.mark.parametrize("name", ["SIGN_WITH", "SIGNING_CERT", "AUTH_USER", "PRIVATE_PEM",
                                  "WIFIPASS", "DBPWD", "HUBPASS", "BRIDGEKEY", "ALARM_CODE"])
def test_words_that_belong_only_to_the_secrets_file(name):
    assert is_credential_name(name)
    assert credential_values_from_source(f'{name} = "{LONG}"\n') == {LONG: name}


# Run together in either case, ending in a number, misspelt or cut short: a
# miss here gives a secret away in every script and log line.
@pytest.mark.parametrize("name", [
    "HUBPASS2", "NVRPASS1", "PUSHOVERKEY1", "HUEKEY1", "ALARMPIN1", "hubpass", "nvrpass",
    "openaikey", "pushoverkey", "hubpass2", "HubPASS", "NVRpass", "HUBKEYS", "NVRPW", "MYOTP",
    "PASSWORT", "PASSWRD", "passw0rd", "MYAUTH", "HMACSIGN", "KEYSTR", "HUBKEYHEX", "PASSVAL",
    "AUTHENTICATION", "HUBPRIVATE", "privatepem", "HUB_PASS_2", "HUBPASS_OLD"])
def test_a_run_together_name_in_the_secrets_file_is_a_credential(name):
    assert is_credential_name(name)
    assert credential_values_from_source(f'{name} = "{LONG}"\n') == {LONG: name}


@pytest.mark.parametrize("name", [
    "bypass", "BYPASS2", "ENCOMPASS", "DONKEYS", "turkey", "MONKEY1", "SPIN", "hairpin",
    "ASSIGN", "redesign", "GPIOPIN", "ledpin", "HOTKEY", "hotkeys", "AUTHOR", "KEYWORD",
    "KEYPAD_DEVICE_ID", "SLEEPING_ROOM", "SIGNAL_SOURCE", "PASSENGERS", "PINNED"])
def test_ordinary_run_together_settings_are_left_alone(name):
    assert not is_credential_name(name)


@pytest.mark.parametrize("name", ["WIFI_SIGNAL", "BYPASS", "COMPASS", "DESIGN", "MONKEY",
                                  "SHIPPING_COST", "KEYBOARD", "POSTCODE", "COUNTRY_CODE"])
def test_ordinary_settings_in_the_secrets_file(name):
    assert not is_credential_name(name)


def test_ordinary_plugin_settings_are_not_blanked_everywhere():
    r = SecretRedactor(extra_values=lambda: {"wifiSignal": "excellent", "bypassMode": "disabled",
                                             "authMode": "password", "maxTokens": 4096000,
                                             "apiToken": LONG})
    assert r.load() == {LONG: "apiToken"}


# ── The audit and home status ───────────────────────────────────────────────

def test_the_audit_compares_whole_addresses_and_shows_none_of_the_login(monkeypatch):
    import logging
    from types import SimpleNamespace

    from mcp_server.tools.audit import audit_handler as ah
    from test_device_props import _Devices

    def camera(number, login):
        return SimpleNamespace(id=number, name=f"Camera {number}", enabled=True, pluginProps={},
                               pluginId="com.example.cameras", globalProps={}, ownerProps={},
                               address=f"rtsp://{login}@192.0.2.9/1")

    devices = [camera(1, "me:pw-1"), camera(2, "me:pw-1"), camera(3, "you:pw-2")]
    monkeypatch.setattr(ah, "indigo", SimpleNamespace(devices=_Devices(devices), variables={},
                                                      triggers={}))
    monkeypatch.setattr(ah, "_scripts_dirs", lambda: [])
    monkeypatch.setattr(ah, "_iter_script_files", lambda *_a: iter(()))
    result = ah.AuditHandler(data_provider=None, logger=logging.getLogger("t")).find_conflicts()
    shared = result["device_conflicts"]["shared_addresses"]
    assert [[d["id"] for d in s["devices"]] for s in shared] == [[1, 2]]
    assert shared[0]["address"] == f"rtsp://{MASK}@192.0.2.9/1"
    assert "pw-1" not in json.dumps(result) and "pw-2" not in json.dumps(result)


def test_home_statuss_battery_states_are_masked(monkeypatch):
    from types import SimpleNamespace

    from mcp_server.tools.home_status import home_status_handler as hs
    from test_device_props import _Devices

    dev = SimpleNamespace(id=1, name="Battery Manager", enabled=True,
                          deviceTypeId=hs.SIGEN_MANAGER_TYPE, pluginId=hs.SIGEN_PLUGIN_ID,
                          states={"happyHourTokens": 4, "accessToken": LONG, "batterySoc": 71})
    monkeypatch.setattr(hs, "indigo", SimpleNamespace(devices=_Devices([dev]), variables={}),
                        raising=False)
    snap = hs.HomeStatusHandler(None)._sigen_snapshot()
    states = [s["states"] for s in snap.values() if isinstance(s, dict) and "states" in s]
    assert states == [{"happyHourTokens": 4, "accessToken": MASK, "batterySoc": 71}]


@pytest.mark.parametrize("state, hidden", [("lastUserPinUsed", True), ("frontWifiPassNow", True),
                                           ("lastPinCount", False), ("userPinnedMode", False)])
def test_the_list_of_columns_goes_by_the_states_own_name_as_the_rows_do(history, state, hidden,
                                                                        monkeypatch):
    column = state.lower()
    handler = history([(column, "TEXT"), ("note", "TEXT")], [("4821", "x")] * 2, "sqlite")
    _device_9(monkeypatch, state)
    listed = handler.device_history(9, list_columns=True)
    rows = handler.device_history(9, hours=6)
    assert listed.get("masked_columns") == rows.get("masked_columns") \
        == ([column] if hidden else None)
