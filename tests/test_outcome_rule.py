#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_outcome_rule.py
# Description: One rule for "did it work", used by the dispatcher, by a
#              background job's record and by the toolsets: a reply that carries
#              an error and no success key is a failure everywhere.
# Author:      CliveS & Claude Opus 5.6
# Date:        22-12-2026
# Version:     1.0

import json
import logging
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from conftest import call_tool

LOG = logging.getLogger("test-outcome-rule")

REPLIES = [
    ({"success": True}, True),
    ({"success": True, "error": None}, True),
    ({"success": True, "error": "a part failed"}, True),
    ({"success": False}, False),
    ({"success": False, "error": "no"}, False),
    ({"error": "no"}, False),
    ({"error": None}, False),
    ({"success": None, "error": "no"}, False),
    ({"success": 0, "error": "no"}, False),
    ({"success": None}, True),              # only false says it failed
    ({"success": 0}, True),
    ({"count": 3}, True),
    ({}, True),
]


@pytest.mark.parametrize("reply, worked", REPLIES)
def test_the_rule_reads_a_dict_and_its_text_alike(reply, worked):
    from mcp_server.common.outcome import succeeded
    from mcp_server.mcp_handler import MCPHandler
    assert succeeded(reply) is worked
    assert succeeded(json.dumps(reply)) is worked
    assert MCPHandler._result_ok(json.dumps(reply)) is worked


@pytest.mark.parametrize("other", ["some text", "{not json", "[1, 2]", None, [1], 7])
def test_what_is_not_a_reply_object_is_not_a_failure(other):
    from mcp_server.common.outcome import succeeded
    assert succeeded(other) is True


@pytest.mark.parametrize("reply, worked", REPLIES)
def test_a_background_job_is_judged_by_the_same_rule(reply, worked):
    from mcp_server.mcp_handler import MCPHandler
    h = object.__new__(MCPHandler)
    h.logger, h.tool_cache, h.change_log = LOG, MagicMock(), MagicMock()
    h.tool_cache.clear.return_value = 0
    h._on_exec_job_finished(SimpleNamespace(job_id="j", tool="run_script", result=reply,
                                            elapsed=lambda: 1.0))
    assert h.change_log.record_job_finished.call_args.kwargs["ok"] is worked


# ── the toolsets ─────────────────────────────────────────────────────────────

FAULT = {"error": "it could not be read"}


def _ctx(**parts):
    return SimpleNamespace(logger=LOG, plugin=None, **parts)


@pytest.mark.parametrize("tool, method, key", [("list_triggers", "list_triggers", "triggers"),
                                               ("list_schedules", "list_schedules", "schedules")])
def test_a_listing_with_an_error_is_not_paged(tool, method, key):
    handler = MagicMock()
    getattr(handler, method).return_value = {**FAULT, key: []}
    reply = call_tool(_ctx(schedule_control_handler=handler), tool)
    assert reply == {**FAULT, key: []}


def test_a_failed_device_search_is_not_read_as_no_such_device():
    search = MagicMock()
    search.search.return_value = dict(FAULT)
    reply = call_tool(_ctx(search_handler=search), "who_controls", device="Hall Lamp")
    assert reply["success"] is False and "could not be read" in reply["error"]


def test_a_check_that_answers_with_an_error_is_a_failed_check():
    from mcp_server.toolsets.plugins import _CHECKS
    handler, first = MagicMock(), next(iter(_CHECKS))
    getattr(handler, _CHECKS[first]).return_value = dict(FAULT)
    reply = call_tool(_ctx(plugin_dev_tools_handler=handler), "plugin_check",
                      plugin_name="Any", checks=[first])
    assert reply["success"] is False and reply["failed_checks"] == [first]


def test_server_info_reports_the_part_that_answered_with_an_error():
    st, ext = MagicMock(), MagicMock()
    st.get_indigo_paths.return_value = {"success": True, "paths": {}}
    for name in ("get_web_server_url", "get_reflector_url", "get_latitude_longitude",
                 "calculate_sunrise_sunset"):
        getattr(ext, name).return_value = {"success": True}
    ext.get_web_server_url.return_value = {**FAULT, "url": "http://x"}
    reply = call_tool(_ctx(system_tools_handler=st, extended_tools_handler=ext), "server_info")
    assert reply["web_server_url"] is None
    assert reply["errors"]["web_server_url"] == FAULT["error"]


def test_dependencies_that_failed_carry_no_advice():
    ext = MagicMock()
    ext.get_dependencies.return_value = dict(FAULT)
    reply = call_tool(_ctx(extended_tools_handler=ext), "get_dependencies", kind="device", id=1)
    assert "see_also" not in reply


def test_an_automation_read_as_a_resource_fails_on_an_error_alone():
    from mcp_server.mcp_handler import MCPHandler
    h = object.__new__(MCPHandler)
    h.automation_detail_handler = MagicMock()
    h.automation_detail_handler.get_details.return_value = dict(FAULT)
    with pytest.raises(RuntimeError, match="could not be read"):
        h._automation_resource("trigger", "12")
