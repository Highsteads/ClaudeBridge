#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_failed_reads.py
# Description: A read that failed is an error, never "not found", never an
#              empty object and never a short list, for every resource and for
#              the get tools. A command still works when only a name could not
#              be read.
# Author:      CliveS & Claude Opus 5.6
# Date:        22-12-2026
# Version:     1.0

import json

import pytest

import small_house as house

BAD = 100000999
COLLECTIONS = {"device": "devices", "variable": "variables", "action": "actionGroups",
               "trigger": "triggers", "schedule": "schedules"}


class Gone(house.Collection):
    """A collection whose walk and whose look-up both fail."""

    def _fail(self, *_):
        raise RuntimeError("private detail of the fault")
    __iter__ = __len__ = __contains__ = __getitem__ = iter = __call__ = _fail


@pytest.fixture()
def desk(monkeypatch, tmp_path):
    for desk in house.whole(monkeypatch, tmp_path, cache_ttl_seconds=0):
        desk.lines.clear()
        yield desk


def read(desk, uri):
    return desk.h._handle_resources_read(1, {"uri": uri}, headers=house.AUTH)


def _uris(desk):
    return sorted(desk.h._resources)


def test_every_resource_is_read_when_nothing_is_wrong(desk):
    for uri in ("indigo://devices", "indigo://variables", "indigo://actions",
                "indigo://triggers", "indigo://schedules", "indigo://logs/recent",
                f"indigo://devices/{house.RELAY}", f"indigo://variables/{house.VARIABLE}",
                f"indigo://actions/{house.ACTION}"):
        assert json.loads(read(desk, uri)["result"]["contents"][0]["text"]), uri


def test_every_resource_whose_source_fails_is_an_error(desk, monkeypatch):
    for name in COLLECTIONS.values():
        monkeypatch.setattr(desk.indigo, name, Gone())
    monkeypatch.setattr(desk.indigo.server, "getEventLogList", Gone()._fail, raising=False)
    monkeypatch.setattr(desk.h.automation_detail_handler, "get_details",
                        lambda *a, **k: {"success": False, "error": "private detail"})
    uris = _uris(desk)
    assert len(uris) >= 11
    for uri in uris:
        reply = read(desk, uri.split("{")[0] + (str(house.RELAY) if "{" in uri else ""))
        assert "result" not in reply, uri
        assert reply["error"]["code"] == -32603, uri
        assert "private detail" not in json.dumps(reply), uri


@pytest.mark.parametrize("kind", ["device", "variable", "action"])
def test_an_object_that_cannot_be_read_is_not_called_missing(desk, kind):
    getattr(desk.indigo, COLLECTIONS[kind]).items[BAD] = house.Unreadable(BAD)
    uri = f"indigo://{kind}s/{BAD}"
    reply = read(desk, uri)
    assert "result" not in reply and reply["error"]["code"] == -32603
    assert any(level == "ERROR" and str(BAD) in text for level, text in desk.lines)


@pytest.mark.parametrize("kind", ["device", "variable", "action"])
def test_an_object_that_is_not_there_is_not_found(desk, kind):
    reply = read(desk, f"indigo://{kind}s/{BAD}")
    assert reply["error"]["code"] == -32002
    assert not [text for level, text in desk.lines if level == "ERROR"]


@pytest.mark.parametrize("kind", ["device", "variable", "action"])
def test_one_deleted_during_the_read_is_not_found(desk, kind):
    items = getattr(desk.indigo, COLLECTIONS[kind]).items

    class Leaving(house.Unreadable):
        def keys(self):
            items.pop(BAD, None)
            raise RuntimeError("not in database")
    items[BAD] = Leaving(BAD)
    assert read(desk, f"indigo://{kind}s/{BAD}")["error"]["code"] == -32002


@pytest.mark.parametrize("tool, argument, kind", [
    ("get_device_by_id", "device_id", "device"),
    ("get_variable_by_id", "variable_id", "variable")])
def test_a_get_tool_says_the_read_failed(desk, tool, argument, kind):
    getattr(desk.indigo, COLLECTIONS[kind]).items[BAD] = house.Unreadable(BAD)
    result = desk.call(tool, {argument: BAD})["result"]
    text = result["content"][0]["text"]
    assert result["isError"] is True
    assert f"{BAD} could not be read" in text and "not found" not in text


@pytest.mark.parametrize("tool, kind", [
    ("list_devices", "device"), ("list_variables", "variable"), ("list_action_groups", "action"),
    ("list_triggers", "trigger"), ("list_schedules", "schedule")])
def test_a_list_tool_whose_walk_fails_is_a_failure(desk, monkeypatch, tool, kind):
    monkeypatch.setattr(desk.indigo, COLLECTIONS[kind], Gone())
    assert desk.call(tool, {})["result"]["isError"] is True


@pytest.mark.parametrize("tool, args, kind", [
    ("device_control", {"device": BAD, "action": "on"}, "device"),
    ("device_control", {"device": BAD, "action": "brightness", "value": 5}, "device"),
    ("variable_update", {"variable_id": BAD, "value": "3"}, "variable"),
    ("action_execute_group", {"action_group_id": BAD}, "action")])
def test_a_command_does_not_need_the_read_that_only_names_the_object(desk, monkeypatch, tool,
                                                                     args, kind):
    provider = desk.h.data_provider
    source = getattr(desk.indigo, COLLECTIONS[kind])
    good = {"device": house.DIMMER, "variable": house.VARIABLE, "action": house.ACTION}[kind]
    item = source.items[good]
    source.items[BAD] = type(item)(**{**item.__dict__, "id": BAD})

    def fails(_):
        raise RuntimeError("private detail of the fault")
    for name in ("get_device", "get_variable", "get_action_group"):
        monkeypatch.setattr(provider, name, fails)
    desk.calls.clear()
    said = json.loads(desk.call(tool, args)["result"]["content"][0]["text"])
    if said.get("confirmationRequired"):
        desk.call("confirm", {"token": said["token"]})
    assert desk.calls, "the command was never sent"


@pytest.mark.parametrize("tool, kind", [
    ("list_devices", "device"), ("list_variables", "variable"), ("list_action_groups", "action")])
def test_one_unreadable_object_is_named_in_the_log_and_the_rest_are_listed(desk, tool, kind):
    items = getattr(desk.indigo, COLLECTIONS[kind]).items
    before = len(items)
    getattr(desk.indigo, COLLECTIONS[kind]).items = {BAD: house.Unreadable(BAD), **items}
    result = desk.call(tool, {})["result"]
    assert result["isError"] is False
    assert result["content"][0]["text"].count('"id"') == before
    assert [text for level, text in desk.lines if level == "WARNING" and str(BAD) in text]


def test_a_search_keeps_a_hit_whose_live_value_could_not_be_read(desk):
    item = desk.indigo.variables.items[house.VARIABLE]
    desk.indigo.variables.items[house.VARIABLE] = house.Unreadable(house.VARIABLE)
    hit = {"id": house.VARIABLE, "name": item.name, "value": "1", "_entity_type": "variable"}
    # ...marked, so that the reply can say it was not read now.
    assert desk.h.search_handler._with_live_values([hit]) == [{**hit, "_not_read_now": True}]


# ── a list that is short of something ────────────────────────────────────────

LISTS = [("device", "devices"), ("variable", "variables"), ("action", "actions")]


@pytest.mark.parametrize("kind, uri", LISTS)
def test_a_list_resource_says_what_it_is_short_of(desk, kind, uri):
    whole = json.loads(read(desk, f"indigo://{uri}")["result"]["contents"][0]["text"])
    assert isinstance(whole, list)
    getattr(desk.indigo, COLLECTIONS[kind]).items[BAD] = house.Unreadable(BAD)
    short = json.loads(read(desk, f"indigo://{uri}")["result"]["contents"][0]["text"])
    assert short["unreadable"] == 1 and short[uri] == whole
    assert "not complete" in short["note"] and "1 " in short["note"]


@pytest.mark.parametrize("kind, uri", LISTS)
def test_one_deleted_during_a_list_walk_is_not_called_unreadable(desk, kind, uri):
    items = getattr(desk.indigo, COLLECTIONS[kind]).items

    class Leaving(house.Unreadable):
        def __getattr__(self, name):
            items.pop(BAD, None)
            raise RuntimeError("not in database")

        def keys(self):
            return self.gone
    items[BAD] = Leaving(BAD)
    assert isinstance(json.loads(read(desk, f"indigo://{uri}")["result"]["contents"][0]["text"]),
                      list)
    assert BAD not in items
    assert not [text for level, text in desk.lines if level == "ERROR"]
