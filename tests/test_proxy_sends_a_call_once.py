#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_proxy_sends_a_call_once.py
# Description: indigo_mcp_proxy 1.12 against a real local HTTP server on
#              127.0.0.1 that drops connections on purpose, counting what it
#              receives. A tools/call that is not known to be read-only is sent
#              exactly once, on a fresh connection, and a drop after it went
#              out is answered "may or may not have run" (audit E6). A tool the
#              last tools/list marked readOnlyHint, and any other method, may
#              still be sent a second time after a reused connection drops.
#              The key re-read after a 401 parses escapes as Python does
#              (audit E11).
# Author:      CliveS & Claude Opus 5.5
# Date:        07-12-2026
# Version:     1.0

import importlib.util
import json
import os
import socketserver
import threading

import pytest

from conftest import SERVER_PLUGIN

TOOLS = {"tools": [
    {"name": "home_status", "annotations": {"readOnlyHint": True}},
    {"name": "device_control", "annotations": {"readOnlyHint": False, "destructiveHint": True}},
    {"name": "variable_update"},
]}


class _Server(socketserver.ThreadingTCPServer):
    daemon_threads = True
    allow_reuse_address = True


def _make_server(policy):
    """policy(method, tool, nth_on_connection) -> "reply" or "drop" (read the
    request, then close without a reply)."""
    seen = []

    class Handler(socketserver.StreamRequestHandler):
        def handle(self):
            nth = 0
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
                body = self.rfile.read(int(headers.get("content-length", 0)))
                nth += 1
                msg = json.loads(body)
                tool = (msg.get("params") or {}).get("name")
                seen.append((msg.get("method"), tool, nth))
                if policy(msg.get("method"), tool, nth) == "drop":
                    return                      # close: nothing comes back
                result = TOOLS if msg.get("method") == "tools/list" else {"ok": True}
                payload = json.dumps({"jsonrpc": "2.0", "id": msg.get("id"),
                                      "result": result}).encode("utf-8")
                self.wfile.write(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
                                 b"Connection: keep-alive\r\nContent-Length: %d\r\n\r\n"
                                 % len(payload) + payload)
                self.wfile.flush()

    server = _Server(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02},
                     daemon=True).start()
    return server, seen


@pytest.fixture
def run(monkeypatch, capsys):
    servers = []

    def _run(policy, messages):
        server, seen = _make_server(policy)
        servers.append(server)
        spec = importlib.util.spec_from_file_location(
            f"cb_proxy_once_{len(servers)}", os.path.join(SERVER_PLUGIN, "indigo_mcp_proxy.py"))
        proxy = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(proxy)
        proxy.INDIGO_SCHEME, proxy.INDIGO_HOST = "http", "127.0.0.1"
        proxy.INDIGO_PORT = server.server_address[1]
        proxy.BEARER_TOKEN = "test-key-not-real"
        for message in messages:
            proxy.post_message(json.loads(json.dumps(message)))
        proxy._drop_connection()
        out = capsys.readouterr().out.strip()
        replies = [json.loads(line) for line in out.splitlines()] if out else []
        return proxy, seen, replies

    yield _run
    for server in servers:
        server.shutdown()
        server.server_close()


LIST = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}


def _call(name, id_=2):
    return {"jsonrpc": "2.0", "id": id_, "method": "tools/call",
            "params": {"name": name, "arguments": {}}}


def _drop_reused(method, tool, nth):
    return "drop" if nth > 1 else "reply"


def test_a_call_is_never_sent_on_a_reused_connection(run):
    _, seen, replies = run(_drop_reused, [LIST, _call("device_control")])
    calls = [s for s in seen if s[0] == "tools/call"]
    assert calls == [("tools/call", "device_control", 1)]      # once, on a fresh connection
    assert replies[-1]["result"]["ok"] is True


def test_a_call_whose_connection_drops_after_sending_is_not_sent_again(run):
    def _drop_calls(method, tool, nth):
        return "drop" if method == "tools/call" else "reply"
    _, seen, replies = run(_drop_calls, [LIST, _call("device_control"),
                                         _call("variable_update", 3)])
    assert [s[1] for s in seen if s[0] == "tools/call"] == ["device_control", "variable_update"]
    for reply in replies[1:]:
        assert "may or may not have run" in reply["error"]["message"]


def test_an_unlisted_tool_is_treated_as_one_that_changes_something(run):
    def _drop_calls(method, tool, nth):
        return "drop" if method == "tools/call" else "reply"
    _, seen, replies = run(_drop_calls, [_call("home_status")])     # no tools/list yet
    assert len([s for s in seen if s[0] == "tools/call"]) == 1
    assert "may or may not have run" in replies[0]["error"]["message"]


def test_a_read_only_tool_may_be_sent_again_after_a_reused_connection_drops(run):
    proxy, seen, replies = run(_drop_reused, [LIST, _call("home_status")])
    assert "home_status" in proxy._read_only_tools
    assert "device_control" not in proxy._read_only_tools
    assert [s[2] for s in seen if s[0] == "tools/call"] == [2, 1]   # reused, dropped, resent
    assert replies[-1]["result"]["ok"] is True


def test_another_method_is_still_resent_once_after_a_reused_connection_drops(run):
    complete = {"jsonrpc": "2.0", "id": 4, "method": "completion/complete", "params": {}}
    _, seen, replies = run(_drop_reused, [LIST, complete])
    assert [s[2] for s in seen if s[0] == "completion/complete"] == [2, 1]
    assert replies[-1]["result"]["ok"] is True


@pytest.mark.parametrize("key", ['new\\\\key', 'new\\"quoted\\"key', "new\\u00e9key"])
def test_a_401_re_read_parses_the_key_line_as_python_does(monkeypatch, tmp_path, key):
    # The key line as Claude Bridge writes it (json.dumps of the key).
    real = json.loads(f'"{key}"')
    copy = tmp_path / "indigo_mcp_proxy.py"
    copy.write_text(f"BEARER_TOKEN           = {json.dumps(real)}\n", encoding="utf-8")
    namespace = {}
    exec(copy.read_text(encoding="utf-8"), namespace)
    assert namespace["BEARER_TOKEN"] == real

    spec = importlib.util.spec_from_file_location(
        "cb_proxy_once_token", os.path.join(SERVER_PLUGIN, "indigo_mcp_proxy.py"))
    proxy = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(proxy)
    monkeypatch.setattr(proxy, "__file__", str(copy))
    assert proxy._token_on_disk() == real
