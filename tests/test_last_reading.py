"""What two independent readers of 3.15.0 found, each with its test."""
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import small_house as house

from mcp_server import registry
from mcp_server.common import device_props
from mcp_server.security import scope_manager
from mcp_server.tools.search_entities.result_formatter import ResultFormatter


@pytest.fixture
def desk(monkeypatch, tmp_path):
    yield from house.whole(monkeypatch, tmp_path, cache_ttl_seconds=0)


def _said(desk, tool, args):
    reply = desk.call(tool, args)
    return json.loads(reply["result"]["content"][0]["text"])


@pytest.mark.parametrize("scope", ["read", "write", "admin"])
def test_every_key_is_shown_the_tool_that_carries_out_a_held_call(scope):
    assert scope in scope_manager.scopes_offering("confirm")
    assert scope_manager.scopes_offering("write_script") == {"admin"}


def test_a_mode_a_reply_names_is_taken_back():
    modes = registry.spec_for("thermostat_control").properties["hvac_mode"]["enum"]
    from mcp_server.adapters.indigo_data_provider import IndigoDataProvider
    words = IndigoDataProvider.HVAC_WORDS
    named = {str(word).lower() for word in words.values()}
    assert named <= {m.lower() for m in modes}


@pytest.mark.parametrize("name", [None, "", "   ", 7, ["x"]])
@pytest.mark.parametrize("kind", ["trigger", "schedule", "action_group"])
def test_an_automation_is_never_given_a_blank_name(desk, kind, name):
    number = {"trigger": house.TRIGGER, "schedule": house.SCHEDULE,
              "action_group": house.ACTION}[kind]
    out = _said(desk, "update_automation", {"kind": kind, "id": number, "fields": {"name": name}})
    assert out["success"] is False and "name must be text and not blank" in out["error"], out


@pytest.mark.parametrize("args, says", [
    ({"occurrence": 0}, "counts back from the most recent"),
    ({"occurrence": -1}, "counts back from the most recent"),
    ({"occurrence": 2, "around_time": "14:05"}, "not both")])
def test_an_occurrence_that_means_nothing_is_refused(desk, args, says):
    out = _said(desk, "explain_device_changes", {"device": house.RELAY, **args})
    assert out["success"] is False and says in out["error"], out


def test_the_most_recent_beside_a_time_is_no_contradiction(desk):
    out = _said(desk, "explain_device_changes",
                {"device": house.RELAY, "occurrence": 1, "around_time": "14:05"})
    assert "not both" not in str(out.get("error"))


def test_a_file_that_cannot_be_read_is_not_an_answer(desk):
    desk.h.indidb_store = desk.h.automation_detail_handler.structure_store = SimpleNamespace(
        get_all_structures=lambda kind: {}, lookup_name=lambda *a: None,
        current_file_failing=lambda: True)
    out = desk.h.automation_detail_handler.get_details("trigger", house.TRIGGER)
    assert out["not_found"] is False
    assert "could not read Indigo's database file" in out["error"], out


def test_a_reading_that_is_no_number_says_nothing(desk):
    provider = desk.h.data_provider
    assert provider._reads(SimpleNamespace(level=float("nan")), "level") is None
    assert provider._reads(SimpleNamespace(level=7.5), "level") == 7.5


@pytest.mark.parametrize("name, value, hidden", [
    ("key_light_level", "42", False), ("pass_count", "42", False), ("key_light_level", "4.5", False),
    ("key_light_level", "4821", True), ("pin", "482", False), ("pin", "4821", True),
    ("wifi_key", "42", True), ("alarm_code", "42", True), ("mqtt_password", "42", True),
    ("my_key", "hunter2", True)])
def test_a_small_number_is_not_a_code(name, value, hidden):
    assert device_props.hides_variable(name, value) is hidden


def test_a_search_says_how_a_hidden_variable_can_be_read():
    rows = [{"id": 1, "name": "alarm_code", "value": device_props.MASK, "_similarity_score": 1.0},
            {"id": 2, "name": "house_mode", "value": "home", "_similarity_score": 1.0}]
    out = ResultFormatter().format_search_results({"variables": rows}, "x")
    hidden, plain = out["results"]["variables"]
    assert "get_variable_by_id" in hidden["masked_note"] and "masked_note" not in plain
