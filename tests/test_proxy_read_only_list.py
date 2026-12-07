#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_proxy_read_only_list.py
# Description: indigo_mcp_proxy against a real local HTTP server on 127.0.0.1.
#              The list of read-only tools the proxy keeps from tools/list is
#              started afresh by a first page, takes only a real true, and
#              drops a tool a later page no longer marks read-only; a replay
#              after a re-handshake still uses it. A reply cut off inside its
#              headers is answered as an empty reply, with "may or may not
#              have run" for a call that is not safe to repeat (audit F5, F6),
#              after a re-handshake as well as on the first send (audit G5).
# Author:      CliveS & Claude Opus 5.5
# Date:        07-12-2026
# Version:     1.1

import importlib.util
import json
import os
import socketserver
import threading

import pytest

from conftest import SERVER_PLUGIN


class _Server(socketserver.ThreadingTCPServer):
    daemon_threads = True
    allow_reuse_address = True


def _make_server(policy, tool_lists):
    """policy(method, tool, count) -> "reply", "drop", "404" or "cut_headers";
    count is how many times this method and tool have arrived. tool_lists is
    a list of tools/list results, served in turn."""
    seen, counts = [], {}

    class Handler(socketserver.StreamRequestHandler):
        def handle(self):
            while True:
                line = self.rfile.readline()
                if not line:
                    return
                headers = {}
                while True:
                    h = self.rfile.readline()
                    if h in (b"\r\n", b"\n", b""):
                        break
                    k, _, v = h.decode("latin-1").partition(":")
                    headers[k.strip().lower()] = v.strip()
                msg = json.loads(self.rfile.read(int(headers.get("content-length", 0))))
                method = msg.get("method")
                tool = (msg.get("params") or {}).get("name")
                counts[(method, tool)] = counts.get((method, tool), 0) + 1
                seen.append((method, tool))
                what = policy(method, tool, counts[(method, tool)])
                if what == "drop":
                    return
                if what == "cut_headers":
                    self.wfile.write(b"HTTP/1.1 200 OK\r\nContent-Ty")
                    self.wfile.flush()
                    return
                if what == "404":
                    self.wfile.write(b"HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\n"
                                     b"Connection: keep-alive\r\n\r\n")
                    self.wfile.flush()
                    continue
                if "id" not in msg:
                    self.wfile.write(b"HTTP/1.1 202 Accepted\r\nContent-Length: 0\r\n\r\n")
                    self.wfile.flush()
                    continue
                if method == "tools/list":
                    result = tool_lists[min(counts[(method, tool)], len(tool_lists)) - 1]
                elif method == "initialize":
                    result = {"protocolVersion": "2025-06-18", "capabilities": {}}
                else:
                    result = {"ok": True}
                payload = json.dumps({"jsonrpc": "2.0", "id": msg.get("id"),
                                      "result": result}).encode("utf-8")
                extra = b"Mcp-Session-Id: s-%d\r\n" % len(seen) if method == "initialize" else b""
                self.wfile.write(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
                                 b"Connection: keep-alive\r\n" + extra +
                                 b"Content-Length: %d\r\n\r\n" % len(payload) + payload)
                self.wfile.flush()

    server = _Server(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02},
                     daemon=True).start()
    return server, seen


@pytest.fixture
def run(capsys):
    servers = []

    def _run(policy, messages, tool_lists=({"tools": []},)):
        server, seen = _make_server(policy, list(tool_lists))
        servers.append(server)
        spec = importlib.util.spec_from_file_location(
            f"cb_proxy_list_{len(servers)}", os.path.join(SERVER_PLUGIN, "indigo_mcp_proxy.py"))
        proxy = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(proxy)
        proxy.INDIGO_SCHEME, proxy.INDIGO_HOST = "http", "127.0.0.1"
        proxy.INDIGO_PORT = server.server_address[1]
        proxy.BEARER_TOKEN = "test-key-not-real"
        for message in messages:
            proxy.post_message(json.loads(json.dumps(message)))
        proxy._drop_connection()
        out = capsys.readouterr().out.strip()
        return proxy, seen, [json.loads(x) for x in out.splitlines()] if out else []

    yield _run
    for server in servers:
        server.shutdown()
        server.server_close()


INIT = {"jsonrpc": "2.0", "id": 0, "method": "initialize",
        "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                   "clientInfo": {"name": "t", "version": "1"}}}


def _list(id_=1, cursor=None):
    msg = {"jsonrpc": "2.0", "id": id_, "method": "tools/list"}
    if cursor:
        msg["params"] = {"cursor": cursor}
    return msg


def _call(name, id_=5):
    return {"jsonrpc": "2.0", "id": id_, "method": "tools/call",
            "params": {"name": name, "arguments": {}}}


def _tools(**hints):
    return {"tools": [{"name": n, "annotations": {"readOnlyHint": h}} for n, h in hints.items()]}


def _reply(*_):
    return "reply"


def test_a_first_page_starts_the_list_afresh(run):
    proxy, _, _ = run(_reply, [_list(1), _list(2)],
                      [_tools(home_status=True), _tools(list_devices=True)])
    assert proxy._read_only_tools == {"list_devices"}


def test_only_a_real_true_marks_a_tool_read_only(run):
    proxy, _, _ = run(_reply, [_list(1)],
                      [_tools(home_status="true", list_devices=1, server_info=True)])
    assert proxy._read_only_tools == {"server_info"}


def test_a_later_page_that_no_longer_marks_a_tool_read_only_drops_it(run):
    proxy, _, _ = run(_reply, [_list(1), _list(2, cursor="page2")],
                      [_tools(home_status=True), _tools(home_status=False)])
    assert "home_status" not in proxy._read_only_tools


def test_a_replay_after_a_re_handshake_still_resends_a_read_only_call(run):
    def policy(method, tool, count):
        if method == "tools/call":
            return {1: "404", 2: "drop"}.get(count, "reply")
        return "reply"
    _, seen, replies = run(policy, [INIT, _list(1), _call("home_status")],
                           [_tools(home_status=True)])
    assert [s for s in seen if s[0] == "tools/call"] == [("tools/call", "home_status")] * 3
    assert replies[-1].get("result") == {"ok": True}, replies[-1]


def test_a_replay_after_a_re_handshake_sends_a_changing_call_once(run):
    def policy(method, tool, count):
        if method == "tools/call":
            return {1: "404", 2: "drop"}.get(count, "reply")
        return "reply"
    _, seen, replies = run(policy, [INIT, _list(1), _call("device_control")],
                           [_tools(home_status=True)])
    assert len([s for s in seen if s[0] == "tools/call"]) == 2   # the 404, then the replay
    assert "may or may not have run" in replies[-1]["error"]["message"]


def test_a_reply_cut_inside_its_headers_says_a_changing_call_may_have_run(run):
    def policy(method, tool, count):
        return "cut_headers" if method == "tools/call" else "reply"
    _, seen, replies = run(policy, [_list(1), _call("device_control")],
                           [_tools(home_status=True)])
    assert len([s for s in seen if s[0] == "tools/call"]) == 1
    message = replies[-1]["error"]["message"]
    assert "empty reply" in message and "may or may not have run" in message


def test_a_reply_cut_inside_its_headers_for_a_read_only_call_has_no_caveat(run):
    def policy(method, tool, count):
        return "cut_headers" if method == "tools/call" and count == 1 else "reply"
    _, _, replies = run(policy, [_list(1), _call("home_status")], [_tools(home_status=True)])
    message = replies[-1].get("error", {}).get("message", "")
    assert "may or may not" not in message


def test_a_reply_cut_inside_its_headers_after_a_re_handshake_says_it_may_have_run(run):
    def policy(method, tool, count):
        if method == "tools/call":
            return {1: "404", 2: "cut_headers"}.get(count, "reply")
        return "reply"
    _, seen, replies = run(policy, [INIT, _list(1), _call("device_control")],
                           [_tools(home_status=True)])
    assert len([s for s in seen if s[0] == "tools/call"]) == 2   # the 404, then the replay
    message = replies[-1]["error"]["message"]
    assert "empty reply" in message and "may or may not have run" in message
