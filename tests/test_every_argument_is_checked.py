#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_every_argument_is_checked.py
# Description: Every argument of every tool is checked against its declared
#              schema in one place, before anything runs. The sweep sends odd
#              values for each argument of each tool, through the whole handler
#              over a small made-up house.
# Author:      CliveS & Claude Opus 5.6
# Date:        22-12-2026
# Version:     1.0

import json
import re
from datetime import datetime, timedelta

import pytest

import small_house as house
from conftest import refusal_of
from mcp_server import registry
from mcp_server.common import arg_coercion
from mcp_server.common.arg_coercion import ArgumentRefused, coerce_to_schema

TOOLS = sorted(registry.load())

ODD = [
    None, True, False, 0, 1, -1, 2.5, -0.5, 1e14, 1e300, 10 ** 16, 10 ** 400,
    float("nan"), float("inf"), "", "   ", "5", "-3", "2.5", "+5", "007", "1_000", "1e999",
    "NaN", "true", "no", "null", "[]", "{}", '["a", 1]', "\u0661\u0662", "\u00b2",
    "caf\u00e9 \U0001f600", "two\nlines", "../../etc/hosts", "x" * 100_001,
    [], [[]], [None], ["a", 1, True], ["errors"], {}, {"a": 1}, {"a": {"b": [None]}},
]

# What Python says when code meets a value it was not written for.
PYTHON_TEXT = re.compile(
    r"Traceback|[A-Z][a-z]+Error\b|object has no attribute|NoneType|unsupported operand"
    r"|invalid literal|not subscriptable|unhashable|positional argument|unexpected keyword"
    r"|<class '|not supported between|codec can't|could not convert|must be str, not"
    r"|expected str|is not iterable|cannot unpack|Internal error|out of range for|math range")

# A plain number that is nobody's id is a fair question, not an odd argument,
# and how that is answered is tested elsewhere.
NO_SUCH_ID = re.compile(r"Error in extended_tools \(\w+\): -?\d+$")

# One good call of each tool that needs arguments.
GOOD = {
    "action_execute_group": {"action_group_id": house.ACTION},
    "all_devices": {"action": "lights_off"},
    "audit": {"check": "low_battery"},
    "confirm": {"token": "not-a-token"},
    "create_folder": {"kind": "device", "name": "Another Room"},
    "delete_automation": {"kind": "trigger", "id": house.TRIGGER, "confirm": True},
    "delete_device": {"device_id": house.RELAY, "confirm": True},
    "delete_folder": {"kind": "device", "folder": house.DEVICE_FOLDER, "confirm": True},
    "delete_script": {"name": "example.py"},
    "device_control": {"device": house.DIMMER, "action": "brightness", "value": 30},
    "device_history": {"device_id": house.RELAY},
    "duplicate": {"kind": "device", "id": house.RELAY},
    "enable_device": {"device_id": house.RELAY, "value": True},
    "execute_client_menu_item": {"path": ["Interfaces"], "list_only": True},
    "execute_device_action": {"action_type_id": "example", "plugin_id": house.PLUGIN},
    "execute_indigo_python": {"code": "1 + 1", "mode": "eval"},
    "execute_plugin_menu_item": {"plugin_name": "Example", "menu_item_name": "Example"},
    "execute_schedule_now": {"schedule_id": house.SCHEDULE},
    "explain_device_changes": {"device": house.RELAY},
    "find_automation_references": {"entity_type": "device", "entity_id": house.RELAY},
    "fire_indigo_event": {"name": "example"},
    "fire_trigger": {"trigger_id": house.TRIGGER},
    "get_automation": {"kind": "trigger", "id": house.TRIGGER},
    "get_dependencies": {"kind": "device", "id": house.RELAY},
    "get_device_by_id": {"device_id": house.RELAY},
    "get_device_by_name": {"name": "Example Relay"},
    "get_plugin_status": {"plugin_id": house.PLUGIN},
    "get_variable_by_id": {"variable_id": house.VARIABLE},
    "list_plugin_actions": {"plugin_id": house.PLUGIN},
    "lock_control": {"device": house.LOCK, "action": "lock"},
    "log_message": {"message": "hello"},
    "move_to_folder": {"kind": "device", "id": house.RELAY, "folder_id": house.DEVICE_FOLDER},
    "plugin_check": {"plugin_name": "Example"},
    "plugin_refresh_deps": {"plugin_name": "Example"},
    "raw_server_request": {"name": "GetSomething"},
    "read_script": {"name": "example.py"},
    "remove_delayed_actions": {"kind": "device", "id": house.RELAY},
    "rename_device": {"device_id": house.RELAY, "new_name": "Example Renamed"},
    "restart_plugin": {"plugin_id": house.PLUGIN, "wait_seconds": 0},
    "run_script": {"name": "example.py"},
    "search_entities": {"query": "example"},
    "send_email": {"recipient": "someone@example.com", "subject": "s", "body": "b"},
    "send_notification": {"title": "t", "message": "m"},
    "set_enabled": {"kind": "trigger", "id": house.TRIGGER, "enabled": True},
    "speed_control": {"device": house.FAN, "level": 50},
    "sprinkler_control": {"device": house.SPRINKLER, "action": "set_zone", "zone": 1},
    "thermostat_control": {"device": house.THERMOSTAT, "heat_setpoint": 20},
    "update_automation": {"kind": "schedule", "id": house.SCHEDULE, "fields": {"name": "S"}},
    "variable_create": {"name": "example_new"},
    "variable_delete": {"variable_id": house.VARIABLE, "confirm": True},
    "variable_history": {"variable": house.VARIABLE},
    "variable_update": {"variable_id": house.VARIABLE, "value": "2"},
    "webhook_create": {"webhook_url": "https://example.com/hook", "entity_type": "device",
                       "conditions": {"state": "onState", "operator": "changes"}},
    "webhook_delete": {"subscription_id": "none"},
    "who_controls": {"device": house.RELAY},
    "write_script": {"name": "example.py", "content": "print('hello')\n"},
    "zwave": {"action": "set_config_parameter", "device_id": house.RELAY, "param_index": 1,
              "param_size": 1, "param_value": 1},
}


@pytest.fixture
def desk(monkeypatch, tmp_path):
    from mcp_server.security import delete_gate
    monkeypatch.setattr(delete_gate, "is_enabled", lambda: True)
    yield from house.whole(monkeypatch, tmp_path, cache_ttl_seconds=0)


def _text(reply):
    if "error" in reply:
        return reply["error"]["message"]
    return reply["result"]["content"][0]["text"]


def test_every_tool_that_needs_arguments_has_a_good_call_here():
    needing = {n for n in TOOLS if registry.spec_for(n).required}
    assert needing <= set(GOOD), sorted(needing - set(GOOD))


@pytest.mark.parametrize("tool", TOOLS)
def test_no_odd_value_reaches_the_code_behind_a_tool(desk, tool):
    call, refused, refuse = desk.call, [], desk.h._refuse_arguments
    desk.h._refuse_arguments = lambda *a: refused.append(a[-1]) or refuse(*a)
    good = GOOD.get(tool, {})
    first = call(tool, good)
    assert "error" not in first and refused == [], first
    problems = []
    for name in registry.spec_for(tool).properties:
        for odd in ODD:
            if (tool, name) == ("execute_indigo_python", "code") and isinstance(odd, str):
                continue        # it is run as code, and Python's answer is the reply
            desk.lines.clear()
            text = _text(call(tool, {**good, name: odd}))
            shown = f"{name}={str(odd)[:30] if not isinstance(odd, int) else type(odd)}"
            found = PYTHON_TEXT.search(text)
            if found:
                problems.append(f"{shown}: {text[max(0, found.start() - 80):found.end() + 80]}")
            errors = [text for level, text in desk.lines if level in ("ERROR", "CRITICAL")]
            if errors and not NO_SUCH_ID.search(errors[0]):
                problems.append(f"{shown}: logged as an Error: {errors[0][:200]}")
    assert not problems, f"{len(problems)} of them:\n" + "\n".join(problems[:25])


# ── what is refused, and in which words ─────────────────────────────────────

@pytest.mark.parametrize("tool, name, value, says", [
    ("get_device_by_id", "device_id", True, "must be a number or text, got true"),
    ("get_device_by_id", "device_id", [1], "must be a number or text, got a list"),
    ("get_device_by_id", "device_id", "", "must not be empty"),
    ("list_devices", "limit", "abc", "must be a whole number, got 'abc'"),
    ("list_devices", "limit", True, "must be a whole number, got true"),
    ("list_devices", "limit", 2.5, "must be a whole number, got 2.5"),
    ("list_devices", "limit", "", "leave it out"),
    ("list_devices", "limit", 10 ** 15, "at most 15 digits, got a number of more than 15"),
    ("list_devices", "limit", "1" * 16, "at most 15 digits"),
    ("device_control", "value", float("nan"), "must be a finite number"),
    ("device_control", "value", 1e15, "at most 15 digits"),
    ("device_control", "value", {"a": "private"}, "must be a number, got an object"),
    ("device_control", "action", "ON", "must be one of on, off, toggle"),
    ("home_status", "section", "attic", "must be one of summary, energy"),
    ("home_status", "report_sections", ["energy", "attic"], "(item 2) must be one of energy"),
    ("home_status", "report_sections", {"a": 1}, "must be a list, got an object"),
    ("log_message", "message", 5, "must be text, got 5"),
    ("log_message", "message", "  ", "must not be empty"),
    ("log_message", "message", "x" * 100_001, "at most 100,000 characters, got 100,001"),
    ("write_script", "content", "x" * 1_000_001, "at most 1,000,000 characters"),
    ("set_enabled", "enabled", "", "must be true or false"),
    ("set_enabled", "enabled", "perhaps", "must be true or false"),
    ("execute_device_action", "props", "not json", "must be an object, got 'not json'"),
    ("confirm", "token", 5, "must be text"),
])
def test_a_value_the_schema_cannot_hold_is_refused_by_name(desk, tool, name, value, says):
    call, calls = desk.call, desk.calls
    calls.clear()
    reply = call(tool, {**GOOD.get(tool, {}), name: value})
    message = refusal_of(reply)
    assert f"'{name}'" in message and says in message, message
    assert "private" not in message and len(message) < 600
    assert calls == []


@pytest.mark.parametrize("tool, name, value, arrives", [
    ("list_devices", "limit", "5", 5),
    ("list_devices", "limit", " 5 ", 5),
    ("list_devices", "limit", "+5", 5),
    ("list_devices", "limit", "05", 5),
    ("list_devices", "limit", 5.0, 5),
    ("device_control", "value", "21.5", 21.5),
    ("set_enabled", "enabled", "true", True),
    ("set_enabled", "enabled", 0, False),
    ("list_devices", "fields", "name", ["name"]),
    ("plugin_check", "checks", "xml", ["xml"]),
    ("search_entities", "entity_types", "devices", ["device"]),
    ("search_entities", "entity_types", ["Page", "action_groups"], ["control_page", "action"]),
    ("query_event_log", "level", "ERROR", "errors"),
    ("log_message", "level", "warn", "WARNING"),
    ("thermostat_control", "hvac_mode", "Program Heat", "programHeat"),
    ("send_notification", "priority", -1, "-1"),
    ("get_device_by_id", "device_id", "100000101.0", 100000101.0),
    ("get_device_by_id", "device_id", "1234567890123456", "1234567890123456"),
    ("execute_client_menu_item", "path", [], []),
    ("variable_update", "value", "", ""),
    ("variable_update", "value", "21.50", "21.50"),
    ("variable_update", "value", {"a": 1}, {"a": 1}),
    ("execute_device_action", "props", {"a": float("inf"), "b": [None]},
     {"a": float("inf"), "b": [None]}),
])
def test_what_was_taken_before_is_still_taken(tool, name, value, arrives):
    spec = registry.spec_for(tool)
    out = coerce_to_schema({name: value}, spec.properties, spec.required)[name]
    assert out == arrives and type(out) is type(arrives)


COUNTED = {"limit", "offset", "occurrence", "line_count", "max_results", "bucket_minutes",
           "lookback_seconds", "lookahead_seconds", "compare_offset_days", "timeout"}


def test_what_is_counted_takes_no_fraction():
    """Half a row or half a bucket means nothing, and int() would cut it down
    without a word."""
    seen = set()
    for tool in TOOLS:
        for name, prop in registry.spec_for(tool).properties.items():
            if name in COUNTED:
                seen.add(name)
                with pytest.raises(ArgumentRefused, match=f"'{name}' must be a whole number"):
                    coerce_to_schema({name: 2.5}, {name: prop})
    assert seen == COUNTED


def test_a_word_that_decides_which_key_may_call_is_never_respelt():
    # The scope and the delete gate have judged `action` as it was sent.
    for tool in TOOLS:
        prop = registry.spec_for(tool).properties.get("action")
        for word in (prop or {}).get("enum", ()):
            with pytest.raises(ArgumentRefused):
                coerce_to_schema({"action": word.upper()}, {"action": prop})


def test_no_enum_holds_two_words_that_read_alike():
    for tool in TOOLS:
        for name, prop in registry.spec_for(tool).properties.items():
            words = (prop.get("items") or prop).get("enum") or []
            alike = {}
            for word in words:
                alike.setdefault(arg_coercion._word(word), []).append(word)
            twice = [w for w in alike.values() if len(w) > 1]
            assert twice in ([], [["alwaysOn", "always_on"]]), (tool, name, twice)


def _one(value, schema):
    return coerce_to_schema({"x": value}, {"x": schema})["x"]


@pytest.mark.parametrize("sent, choices, taken", [
    ("volume-", ["volume+", "volume-"], "volume-"), ("Volume-", ["volume+", "volume-"], "volume-"),
    ("VOLUME +", ["volume+", "volume-"], None), ("volume", ["volume+", "volume-"], None),
    ("c++", ["C", "C++"], "C++"), ("c#", ["C", "C++"], None),
    ("Pass", ["pas", "pass"], "pass"), ("PAS s", ["pas", "pass"], None),
    ("On", ["on", "ON"], None), ("Night Mode", ["night_mode", "day_mode"], "night_mode"),
    ("night-mode", ["night_mode", "day_mode"], "night_mode"),
    ("1.5x", ["15x", "2x"], None), ("level-1", ["level1", "level2"], None),
])
def test_a_choice_is_respelt_only_when_it_can_mean_one_thing(sent, choices, taken):
    schema = {"type": "string", "enum": choices}
    if taken is None:
        with pytest.raises(ArgumentRefused, match="must be one of"):
            _one(sent, schema)
    else:
        assert _one(sent, schema) == taken


@pytest.mark.parametrize("sent, schema, taken", [
    (2, {"type": "integer", "enum": [1, 2, 3]}, 2), (2.0, {"type": "integer", "enum": [1, 2]}, 2),
    ("2", {"type": "integer", "enum": [1, 2, 3]}, 2), ("2", {"enum": [1, 2, 3]}, 2),
    (0.5, {"type": "number", "enum": [0.5, 1]}, 0.5), (-1, {"enum": ["-1", "0"]}, "-1"),
    ("a", {"anyOf": [{"enum": ["a", "b"]}, {"type": "null"}]}, "a"),
    ("A", {"oneOf": [{"type": "string", "enum": ["a", "b"]}, {"type": "null"}]}, "a"),
    (7, {"anyOf": [{"enum": ["auto"]}, {"type": "integer"}]}, 7),
    ("Auto", {"anyOf": [{"type": "integer"}, {"enum": ["auto"]}]}, "auto"),
    (2, {"anyOf": [{"anyOf": [{"enum": [1, 2]}]}, {"type": "null"}]}, 2),
    (["b"], {"anyOf": [{"enum": ["a"]}, {"description": "Any."}]}, ["b"]),
    (True, {"anyOf": [{"enum": [1]}, {"type": "boolean"}]}, True), (None, {"enum": ["a", None]}, None),
])
def test_a_choice_of_numbers_or_one_of_several_forms_is_taken(sent, schema, taken):
    out = _one(sent, schema)
    assert out == taken and type(out) is type(taken)


@pytest.mark.parametrize("sent, schema, says", [
    (True, {"type": "integer", "enum": [1, 2, 3]}, "must be one of 1, 2, 3, got true"),
    (4, {"type": "integer", "enum": [1, 2, 3]}, "must be one of 1, 2, 3, got 4"),
    (4, {"enum": [1, 2, 3]}, "must be one of 1, 2, 3, got 4"),
    ("zzz", {"anyOf": [{"enum": ["a"]}, {"type": "null"}]}, "must be one of a, got 'zzz'"),
    ("zzz", {"oneOf": [{"enum": ["a"]}, {"enum": ["b", "c"]}]}, "must be one of a, b, c, got"),
    ("zzz", {"anyOf": [{"enum": ["auto"]}, {"type": "integer"}]},
     "must be one of auto, or a whole number, got 'zzz'"),
    (2.5, {"anyOf": [{"enum": ["auto"]}, {"type": "integer"}]},
     "must be one of auto, or a whole number, got 2.5"),
])
def test_a_value_outside_a_choice_of_any_form_is_refused(sent, schema, says):
    with pytest.raises(ArgumentRefused) as why:
        _one(sent, schema)
    assert says in str(why.value)


# ── a credential of the wrong type is never repeated ─────────────────────────

PIN = 987654321012


@pytest.mark.parametrize("name, value, schema, says", [
    ("auth_token", PIN, {"type": "string"}, "must be text, got a number"),
    ("pin", 4821, {"type": "string"}, "must be text, got a number"),
    ("pin", 4821.5, {"type": "string"}, "must be text, got a number"),
    ("pin", "48x21", {"type": "integer"}, "must be a whole number, got some text"),
    ("pin", 4821.5, {"type": "integer"}, "must be a whole number, got a number"),
    ("password", "48x21", {"type": "boolean"}, "got some text"),
    ("password", "48x21", {"enum": ["a", "b"]}, "must be one of a, b, got some text"),
    ("password", "48x21", {"anyOf": [{"enum": ["a"]}, {"type": "null"}]}, "got some text"),
    ("api_keys", ["ok", 4821], {"type": "array", "items": {"type": "string"}},
     "(item 2) must be text, got a number"),
])
def test_a_credential_that_is_refused_is_not_repeated(name, value, schema, says):
    with pytest.raises(ArgumentRefused) as why:
        coerce_to_schema({name: value}, {name: {**schema, "description": "About it."}}, [name])
    text = str(why.value)
    assert text.startswith(f"'{name}' ") and says in text
    assert "4821" not in text and "48x21" not in text and str(PIN) not in text


def test_a_credential_sent_as_a_number_is_not_in_the_change_log(monkeypatch, tmp_path):
    folder = tmp_path / "changes"
    for desk in house.whole(monkeypatch, tmp_path, change_log_dir=str(folder)):
        reply = desk.call("webhook_create", {**GOOD["webhook_create"], "auth_token": PIN})
        assert "'auth_token' must be text, got a number" in _text(reply)
        assert desk.h.change_log.flush()
        kept = "".join(f.read_text(encoding="utf-8") for f in folder.glob("*.jsonl"))
        assert "webhook_create" in kept and "auth_token" in kept
        assert str(PIN) not in kept and str(PIN) not in json.dumps(reply)
        assert not [text for _, text in desk.lines if str(PIN) in text]


def test_a_list_is_not_changed_in_place():
    sent = ["devices"]
    coerce_to_schema({"entity_types": sent}, registry.spec_for("search_entities").properties)
    assert sent == ["devices"]


def test_a_schema_can_allow_blank_text_and_longer_text():
    text = {"type": "string", "minLength": 0, "maxLength": 200_000}
    assert coerce_to_schema({"t": ""}, {"t": text}, ["t"]) == {"t": ""}
    assert coerce_to_schema({"t": "x" * 150_000}, {"t": text}, ["t"])["t"]


def test_an_undeclared_type_is_left_to_the_tool():
    # A tool another plugin provides may describe an argument without a type.
    assert coerce_to_schema({"t": [True]}, {"t": {"description": "d"}}, ["t"]) == {"t": [True]}


def test_part_of_a_day_is_looked_at_as_part_of_a_day(desk):
    call = desk.call
    body = json.loads(_text(call("explain_device_changes", {"device": house.RELAY, "days": 0.5})))
    assert body["window"]["days"] == 0.5
    body = json.loads(_text(call("explain_device_changes",
                                 {"search_text": "nothing says this", "days": 1.5})))
    start, end = (datetime.strptime(body[key], "%Y-%m-%d %H:%M")
                  for key in ("searched_from", "searched_to"))
    assert end - start == timedelta(days=1.5)
