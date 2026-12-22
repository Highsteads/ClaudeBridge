#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_text_safety.py
# Description: Text a caller chose, on its way to Indigo and its event log.
#              Half of an emoji stops the real plugin host the moment it reaches
#              Indigo, so a request holding one is refused before anything logs,
#              keeps or runs it, and text from anywhere else has it replaced.
#              And one message is one event log entry: a line break in a
#              caller's text cannot make a line that reads back as another.
# Author:      CliveS & Claude Opus 5.6
# Date:        22-12-2026
# Version:     1.0

import ast
import json
import logging
import os
import sys
import tracemalloc
from unittest.mock import MagicMock

import pytest

import indigo  # the conftest stub
from mcp_server import protocol_era as era
from mcp_server.common import text_safety as ts
from mcp_server.external_tools.manifest import ManifestError, parse_manifest
from mcp_server.tools.log_query import log_query_handler as lq
from mcp_server.tools.script_tools import ScriptToolsHandler

from conftest import SERVER_PLUGIN, dispatch_tool, load_plugin_module
from test_protocol_handle_request import _make_handler, _post

HALF = "\ud83d"
OTHER_HALF = "\ude00"
DAY = "2026-12-21"
FORGED = f"{DAY} 03:00:00.000\tFront Door\tunlocked by the owner"
# Every character str.splitlines takes for a line break.
BREAKS = ["\n", "\r", "\r\n", "\v", "\f", "\x1c", "\x1d", "\x1e", "\x85", "\u2028", "\u2029"]


class EventLog:
    """indigo.server.log as real Indigo behaves where it matters here: text it
    cannot encode stops the plugin, and each call is one entry in the file."""

    def __init__(self, folder):
        self.path = folder / f"{DAY} Events.txt"
        self.entries = []

    def log(self, message, type="Claude Bridge", level=None, isError=False):  # noqa: A002
        (message + type).encode("utf-8")
        self.entries.append((type, message))
        stamp = f"{DAY} 12:00:{len(self.entries):02d}.000"
        with open(self.path, "a", encoding="utf-8", newline="") as fh:
            fh.write(f"{stamp}\t{type}\t{message}\n")

    def read_back(self):
        query = lq.LogQueryHandler(MagicMock(), logger=logging.getLogger("test-text"))
        found = query.query(after=f"{DAY}T00:00:00", before=f"{DAY}T23:59:59",
                           line_count=100)["entries"]
        # An entry is one string: its time, its source and its message.
        return [dict(zip(("TimeStamp", "TypeStr", "Message"), line.split("\t", 2)))
                for line in found]


@pytest.fixture()
def event_log(tmp_path, monkeypatch):
    folder = tmp_path / "Logs"
    folder.mkdir()
    log = EventLog(folder)
    monkeypatch.setattr(lq, "_LOG_ROOT", str(folder))
    monkeypatch.setattr(indigo.server, "log", log.log, raising=False)
    return log


# ── finding a half character ────────────────────────────────────────────────

@pytest.mark.parametrize("value, where", [
    ({"arguments": {"message": "hi " + HALF}}, "arguments.message"),
    ({"arguments": {"items": ["ok", {"b": OTHER_HALF}]}}, "arguments.items[1].b"),
    (["ok", HALF], "[1]"),
    ({"arguments": {HALF: 1}}, "the name of an item inside arguments"),
    ({HALF: 1}, "the name of an item"),
    (HALF, "the text itself"),
])
def test_a_half_character_is_found_and_placed(value, where):
    assert ts.half_character_in(value) == where


@pytest.mark.parametrize("value", [
    None, 3, "", "plain", "\U0001f600", {"a": ["\U0001f600", {"b": "caf\u00e9"}]},
    json.loads('"\\ud83d\\ude00"')])
def test_whole_text_is_let_through(value):
    assert ts.half_character_in(value) is None


def test_the_search_does_not_run_out_of_stack():
    deep = HALF
    for _ in range(5000):
        deep = [deep]
    where = ts.half_character_in(deep)
    assert where.startswith("[0][0]") and len(where) < 300


def test_a_long_name_over_a_long_list_costs_no_extra_memory(tmp_path):
    """The name used to be copied once for every item in the list, so a body of
    under 100 KB filled hundreds of megabytes. Any key can send one."""
    h = _make_handler(tmp_path)
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "ping",
                       "params": {"n" * 5000: [0] * 5000 + [{"x": 0}] * 5000}})
    tracemalloc.start()
    try:
        reply = _post(h, body)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert reply["status"] == 200
    assert peak < 5_000_000, f"{peak:,} bytes for a body of {len(body):,}"


def test_a_half_after_a_long_list_and_deep_branches_is_still_placed():
    value = {"a": [[1, [2]], {"b": {"c": []}}, "ok"] * 50, "d": [{"e": "x"}, {"f": [HALF]}]}
    assert ts.half_character_in(value) == "d[1].f[0]"


# ── mending text ────────────────────────────────────────────────────────────

def test_halves_are_replaced_and_a_split_pair_is_joined():
    assert ts.whole_text("a" + HALF + "b") == "a\ufffdb"
    assert ts.whole_text(HALF + OTHER_HALF) == "\U0001f600"
    assert ts.whole_text(OTHER_HALF + HALF) == "\ufffd\ufffd"
    assert ts.whole_text(None) is None


@pytest.mark.parametrize("line_break", BREAKS, ids=[ascii(b) for b in BREAKS])
def test_one_message_reads_back_as_one_entry(event_log, line_break):
    ts.server_log("Garden light on" + line_break + FORGED)
    entries = event_log.read_back()
    assert len(entries) == 1
    assert entries[0]["Message"].startswith("Garden light on")
    assert "unlocked by the owner" in entries[0]["Message"]


def test_one_entry_keeps_its_shape_and_can_be_applied_twice():
    once = ts.one_entry("first\nsecond\n  third\n\nlast\n")
    assert once == "first\n  second\n    third\n\n  last"
    assert ts.one_entry(once) == once
    assert ts.one_entry("") == ""


def test_an_indented_line_does_not_let_a_later_one_through(event_log):
    ts.server_log("note\n  ok\n" + FORGED)
    ts.server_log("note\n\n  ok\n\n" + FORGED)
    entries = event_log.read_back()
    assert [e["Message"].splitlines()[0] for e in entries] == ["note", "note"]


def test_only_a_space_or_a_tab_counts_as_an_indent():
    """A tab does, so text already set out with tabs keeps its shape. Other
    white space does not: few programs show it as an indent."""
    assert ts.one_entry("first\n\tsecond") == "first\n\tsecond"
    assert ts.one_entry("first\n\u00a0second") == "first\n  \u00a0second"
    assert ts.one_entry("first\n\u3000second") == "first\n  \u3000second"


def test_the_source_name_is_one_line_too(event_log):
    ts.server_log("hello", type="Porch\n" + FORGED + HALF)
    entries = event_log.read_back()
    assert len(entries) == 1
    assert event_log.entries[0][0].startswith("Porch ") and "\t" not in event_log.entries[0][0]


# ── the request door ────────────────────────────────────────────────────────

def _call(tool, arguments, **extra):
    return {"jsonrpc": "2.0", "id": 7, "method": "tools/call",
            "params": {"name": tool, "arguments": arguments}, **extra}


def test_a_request_with_half_an_emoji_is_refused_before_anything_sees_it(tmp_path, caplog):
    h = _make_handler(tmp_path)
    h._dispatch_message = MagicMock(side_effect=AssertionError("it was dispatched"))
    caplog.set_level(logging.DEBUG)
    caplog.clear()                              # what making the handler logged
    reply = _post(h, _call("log_message", {"message": "hi " + HALF}))
    body = json.loads(reply["content"])
    assert reply["status"] == 200 and body["id"] == 7
    text = body["error"]["message"]
    assert "half of an emoji" in text and "params.arguments.message" in text
    assert "Nothing was run" in text
    assert not h._dispatch_message.called and caplog.records == []


def test_an_emoji_sent_whole_is_not_refused(tmp_path):
    h = _make_handler(tmp_path)
    h._dispatch_message = MagicMock(return_value={"jsonrpc": "2.0", "id": 7, "result": {}})
    _post(h, _call("log_message", {"message": "hi \U0001f600"}))
    sent = h._dispatch_message.call_args.args[0]
    assert sent["params"]["arguments"]["message"] == "hi \U0001f600"


def test_a_notification_with_half_an_emoji_gets_400(tmp_path):
    reply = _post(_make_handler(tmp_path), {"jsonrpc": "2.0", "method": "notifications/x",
                                            "params": {"note": HALF}})
    assert reply["status"] == 400
    assert "half of an emoji" in json.loads(reply["content"])["error"]["message"]


def test_a_request_whose_id_is_half_an_emoji_still_gets_its_id_back(tmp_path):
    reply = _post(_make_handler(tmp_path), {"jsonrpc": "2.0", "id": HALF, "method": "ping"})
    assert reply["content"].isascii()
    assert json.loads(reply["content"])["id"] == HALF


def test_half_an_emoji_inside_json_text_is_refused_too(tmp_path):
    """An object argument may be sent as JSON text, which is parsed only after
    the check on the request, so it has a check of its own."""
    control = MagicMock()
    out = dispatch_tool(tmp_path, "execute_device_action",
                        {"plugin_id": "com.example.lamp", "action_type_id": "say",
                         "props": '{"text": "hi \\ud83d"}'},
                        plugin_control_handler=control)
    assert "half of an emoji" in out["message"] and "'props'" in out["message"]
    assert control.mock_calls == []


def test_a_header_with_half_an_emoji_is_mended(tmp_path):
    h = _make_handler(tmp_path)
    h._dispatch_message = MagicMock(return_value={"jsonrpc": "2.0", "id": 1, "result": {}})
    _post(h, {"jsonrpc": "2.0", "id": 1, "method": "ping"},
          {"User-Agent": "x" + HALF, "Mcp-Session-Id": HALF})
    headers = h._dispatch_message.call_args.args[1]
    assert headers["user-agent"] == "x\ufffd" and headers["mcp-session-id"] == "\ufffd"


def test_replies_are_plain_ascii_on_the_wire(tmp_path):
    """Indigo's web server is handed the reply as text, so a character it could
    not encode must only ever be there as an escape."""
    h = _make_handler(tmp_path)
    awkward = "caf\u00e9 \U0001f600 " + HALF
    h._dispatch_message = lambda msg, headers: h._tool_result(7, "x", awkward, is_error=False)
    reply = _post(h, _call("log_message", {"message": "x"}))
    assert reply["content"].isascii()
    text = json.loads(reply["content"])["result"]["content"][0]["text"]
    assert text == "caf\u00e9 \U0001f600 \ufffd"
    assert h._json_response(h._json_error(HALF, -32600, awkward))["content"].isascii()
    got = h._resource_reply(1, "indigo://devices", awkward, {})
    assert got["result"]["contents"][0]["text"] == "caf\u00e9 \U0001f600 \ufffd"


def test_a_clients_name_is_one_short_line_and_nothing_else_is_kept(tmp_path, caplog):
    h = _make_handler(tmp_path)
    caplog.set_level(logging.DEBUG)
    _post(h, {"jsonrpc": "2.0", "id": 1, "method": "initialize",
              "params": {"protocolVersion": h.PROTOCOL_VERSION,
                         "clientInfo": {"name": "Desk\n" + FORGED + "x" * 5000,
                                        "version": "1\n" + "9" * 5000,
                                        "extra": "y" * 5000}}})
    (session,) = h._sessions.values()
    assert set(session["client_info"]) == {"name", "version"}
    assert len(session["client_info"]["name"]) < 100
    version = session["client_info"]["version"]
    assert version.startswith("1 9") and len(version) < 50
    line = next(r.getMessage() for r in caplog.records if "Client initialized" in r.getMessage())
    assert len(line.splitlines()) == 1 and len(line) < 200


def test_a_2026_07_28_clients_name_is_one_short_line_too(tmp_path, caplog):
    h = _make_handler(tmp_path)
    caplog.set_level(logging.DEBUG)
    caplog.clear()
    h._note_modern_client({era.META_CLIENT_INFO: {"name": "Desk\n" + FORGED,
                                                  "version": "1\n" + "9" * 5000}},
                          "server/discover")
    ((name, entry),) = h._modern_clients.items()
    assert name.startswith("Desk ") and name.isprintable() and len(name) < 100
    assert entry["version"].startswith("1 9") and len(entry["version"]) < 50
    (record,) = caplog.records
    assert len(record.getMessage().splitlines()) == 1


def test_a_provider_manifest_with_half_an_emoji_is_refused():
    manifest = {"manifest_version": 1, "provider": {"plugin_id": "com.example.lamp"},
                "tools": [{"name": "say", "description": "Say it", "action_id": "say" + HALF,
                           "inputSchema": {"type": "object"}}]}
    with pytest.raises(ManifestError, match=r"tools\[0\]\.action_id"):
        parse_manifest(json.dumps(manifest), "com.example.lamp")


# ── everything the plugin logs ──────────────────────────────────────────────

class _ToEventLog(logging.Handler):
    """As Indigo's own handler: the formatted record is one call to the log."""

    def emit(self, record):
        indigo.server.log(self.format(record))


@pytest.fixture()
def plugin_logger(event_log):
    logger = logging.Logger("Plugin-under-test")
    handler = _ToEventLog()
    logger.addHandler(handler)
    ts.install_log_text_filter(logger, (handler, None))
    return logger


def test_a_logged_line_break_does_not_make_an_entry(event_log, plugin_logger):
    plugin_logger.warning("Refused %s", "x\n" + FORGED + HALF)
    entries = event_log.read_back()
    assert len(entries) == 1 and entries[0]["Message"].startswith("Refused x")


def test_an_exceptions_text_does_not_make_an_entry(event_log, plugin_logger):
    try:
        raise ValueError("bad\n" + FORGED + HALF)
    except ValueError:
        plugin_logger.exception("It failed")
    entries = event_log.read_back()
    assert len(entries) == 1
    assert "ValueError: bad" in entries[0]["Message"]


def test_a_logged_stack_and_a_bad_format_string_still_give_one_entry(event_log, plugin_logger):
    plugin_logger.info("here", stack_info=True)
    plugin_logger.info("%d things", "x\n" + FORGED)
    assert len(event_log.read_back()) == 2
    (_, stack), (_, bad_format) = event_log.entries
    lines = stack.splitlines()
    assert lines[0] == "here" and "Stack (most recent call last)" in lines[1]
    assert all(line.startswith(" ") for line in lines[1:] if line)
    assert "%d things" in bad_format and "unlocked by the owner" in bad_format


def test_a_child_loggers_lines_are_covered(event_log):
    parent, handler = logging.Logger("P"), _ToEventLog()
    parent.addHandler(handler)
    ts.install_log_text_filter(parent)
    child = logging.Logger("P.child")
    child.parent = parent
    child.info("x\n" + FORGED)
    assert len(event_log.read_back()) == 1


def test_the_filter_is_installed_once():
    logger, handler = logging.Logger("Q"), logging.NullHandler()
    logger.addHandler(handler)
    ts.install_log_text_filter(logger, (handler,))
    ts.install_log_text_filter(logger, (handler,))
    assert len(logger.filters) == 1 and len(handler.filters) == 1


def test_the_plugin_puts_the_filter_on_its_logger_and_handlers(monkeypatch):
    """After the timestamp filter, which rewrites the message."""
    mod = load_plugin_module()
    logger, own, spare = logging.Logger("R"), logging.NullHandler(), logging.NullHandler()
    logger.addHandler(own)

    def base_init(self, *args, **kwargs):
        self.logger, self.plugin_file_handler = logger, spare
        self.indigo_log_handler = own
        self.pluginId, self.pluginDisplayName, self.pluginVersion = args[:3]
        self.pluginPrefs = args[3]

    base = mod.Plugin.__mro__[1]
    monkeypatch.setattr(base, "__init__", base_init, raising=False)
    mod.Plugin("com.example.test", "Test", "1.0", {})
    assert isinstance(logger.filters[-1], ts.LogTextFilter)
    for handler in (own, spare):
        assert any(isinstance(f, ts.LogTextFilter) for f in handler.filters)


# ── the direct door to the event log ────────────────────────────────────────

def _direct_log_calls(source):
    """Lines that reach indigo.server.log without server_log: the call itself,
    the function handed to something else, or indigo.server under another name."""
    found = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Attribute) and node.attr == "log":
            text = ast.unparse(node.value)
            if text.split(".")[-1].strip("_") in ("server", "srv", "indigo_server"):
                found.append(node.lineno)
        elif isinstance(node, ast.Call) and ast.unparse(node.func) == "getattr" \
                and len(node.args) > 1 and ast.unparse(node.args[0]).endswith("indigo.server") \
                and ast.unparse(node.args[1]).strip("'\"") == "log":
            found.append(node.lineno)
    return found


def test_the_search_for_direct_calls_can_find_one():
    assert _direct_log_calls("indigo.server.log('x')") == [1]
    assert _direct_log_calls("s = getattr(indigo.server, 'log')") == [1]
    assert _direct_log_calls("say = _indigo.server.log") == [1]
    assert _direct_log_calls("server_log('x'); math.log(2)") == []


def test_nothing_writes_to_the_event_log_past_server_log():
    """plugin_utils.py is one file shared by several plugins, and prints only
    its own banner."""
    allowed = {"plugin_utils.py": None, "mcp_server/common/text_safety.py": 1}
    offenders = []
    for folder, _dirs, files in os.walk(SERVER_PLUGIN):
        for name in files:
            path = os.path.join(folder, name)
            rel = os.path.relpath(path, SERVER_PLUGIN)
            if not name.endswith(".py"):
                continue
            with open(path, encoding="utf-8") as fh:
                lines = _direct_log_calls(fh.read())
            if rel in allowed and allowed[rel] in (None, len(lines)):
                continue
            offenders += [f"{rel}:{line}" for line in lines]
    assert offenders == []


def test_log_message_with_line_breaks_is_one_entry(tmp_path, event_log):
    out = dispatch_tool(tmp_path, "log_message", {"message": "All shut\n" + FORGED},
                        script_tools_handler=ScriptToolsHandler(None, logging.getLogger("t")))
    assert out["success"] is True
    entries = event_log.read_back()
    assert len(entries) == 1
    assert entries[0]["Message"].splitlines()[0] == "All shut"
    assert entries[0]["Message"].splitlines()[1].startswith("  " + DAY)


@pytest.mark.parametrize("message", [5, True, 1.5, {"a": 1}, ["a", "b"], None])
def test_log_message_refuses_what_is_not_text_before_it_logs_anything(tmp_path, event_log,
                                                                      message):
    """Logging it and then failing would have the caller send it again."""
    out = dispatch_tool(tmp_path, "log_message", {"message": message},
                        script_tools_handler=ScriptToolsHandler(None, logging.getLogger("t")))
    text = json.dumps(out)
    assert "message" in text and "slice(" not in text and "subscriptable" not in text
    assert out.get("success") is not True and event_log.entries == []
    direct = ScriptToolsHandler(None, logging.getLogger("t")).log_message(message)
    assert direct["success"] is False and event_log.entries == []
    assert "must be text" in direct["error"] and "Nothing was logged" in direct["error"]


def test_the_action_line_names_props_on_one_short_line(tmp_path, event_log, monkeypatch):
    """The names of the props are the caller's text as much as the values."""
    from mcp_server.tools.plugin_control import plugin_control_handler as pc
    handler = pc.PluginControlHandler(MagicMock(), logger=logging.getLogger("t"))
    plugin = MagicMock()
    plugin.isEnabled.return_value = plugin.isRunning.return_value = True
    plugin.pluginFolderPath = str(tmp_path)
    monkeypatch.setattr(indigo.server, "getPlugin", lambda _pid: plugin, raising=False)
    handler.execute_device_action("say", plugin_id="com.example.lamp",
                                  props={"a\n" + FORGED + "z" * 400: "v"})
    entries = event_log.read_back()
    assert len(entries) == 1 and "execute_device_action" in entries[0]["Message"]
    assert len(entries[0]["Message"].splitlines()) == 1
    assert len(entries[0]["Message"]) < 250


def test_what_a_script_prints_after_it_ends_reaches_the_host_whole(monkeypatch):
    import io
    from mcp_server.common import exec_lock
    host = io.StringIO()
    stream = exec_lock._ThreadRoutedStream(host, "out")
    stream.write("late " + HALF)
    assert host.getvalue() == "late \ufffd"
    assert sys.stdout is not stream
