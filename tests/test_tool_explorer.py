#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_tool_explorer.py
# Description: The tool explorer page: every tool once, under a heading, marked
#              with what it may do; readable on a phone; nothing fetched.
# Author:      CliveS & Claude Opus 5.6
# Date:        22-12-2026
# Version:     1.0

import html
import re

import pytest

from mcp_server import registry, tool_explorer
from mcp_server.security import scope_manager


def _page(extra=None):
    tools = {n: {"description": s.description, "inputSchema": s.input_schema}
             for n, s in registry.load().items()}
    tools.update(extra or {})
    return tool_explorer.page(tools, 3, ("2025-06-18",), "/message/x/mcp/")


def _entry(page, name):
    start = page.index(f"<code>{name}</code> <span class='mark")
    return page[page.rindex("<details", 0, start):page.index("</details>", start)]


def test_every_tool_is_there_once_with_its_mark_and_its_arguments():
    page = _page()
    assert page.count("<details class='tool'") == len(registry.load())
    for name, spec in registry.load().items():
        entry = _entry(page, name)
        assert f"data-kind='{spec.scope}'" in entry
        for arg in spec.properties:
            assert f"<li><code>{html.escape(arg)}</code>" in entry, (name, arg)


def test_every_built_in_tool_has_a_heading_of_its_own_kind():
    page = _page()
    assert tool_explorer._OTHER not in page and tool_explorer._FROM_PLUGINS not in page
    modules = {s.func.__module__.rsplit(".", 1)[-1] for s in registry.load().values()}
    assert modules <= set(tool_explorer._GROUPS)


def test_what_a_tool_needs_comes_first_with_the_values_it_accepts():
    spec = registry.load()["device_control"]
    entry = _entry(_page(), "device_control")
    order = re.findall(r"<li><code>([^<]+)</code>", entry)
    assert set(order[:len(spec.required)]) == set(spec.required)
    assert "One of: <code>on</code>, <code>off</code>" in entry


def test_the_notes_say_what_the_mark_does_not():
    page = _page()
    assert "Can delete, and only if you have allowed deleting" in _entry(page, "delete_device")
    assert "Can delete" not in _entry(page, "device_history")
    assert "Carries out an action that was held" in _entry(page, "confirm")
    assert "Some of its actions need the admin permission" in _entry(page, "device_control")


@pytest.mark.parametrize("scope", ["read", "write", "admin"])
def test_another_plugins_tool_is_marked_as_the_gate_has_it(scope):
    scope_manager.register_dynamic_scope("acme_tool", scope)
    try:
        page = _page({"acme_tool": {"description": "Short", "external_provider": "acme",
                                    "destructive": scope == "admin"}})
    finally:
        scope_manager.unregister_dynamic_scopes(["acme_tool"])
    assert f"data-kind='{scope}'" in _entry(page, "acme_tool")
    assert ("Can delete" in _entry(page, "acme_tool")) is (scope == "admin")
    assert tool_explorer._FROM_PLUGINS in page


def test_it_fits_a_phone_and_fetches_nothing():
    page = _page()
    assert "name='viewport' content='width=device-width, initial-scale=1'" in page
    assert not re.search(r"https?://|\bsrc=|@import|url\(", page.split("<main>")[0] + page.split("</main>")[1])
    assert page.count("<script") == 1


def test_without_scripting_the_whole_list_still_shows():
    page = _page()
    assert "id='controls' hidden" in page                 # shown by the script, or not at all
    assert "<section hidden" not in page and "data-kind='read' hidden" not in page


def test_marked_words_are_shown_as_code_and_everything_is_escaped():
    page = _page({"acme_x": {"description": "Uses `<b>x</b>` here. And more.",
                             "inputSchema": {"properties": {"a": {"enum": ["<i>"], "type": ["string", "null"]}}}}})
    entry = _entry(page, "acme_x")
    assert "<code>&lt;b&gt;x&lt;/b&gt;</code>" in entry and "<code>&lt;i&gt;</code>" in entry
    assert "<b>" not in entry and "string or null" in entry
