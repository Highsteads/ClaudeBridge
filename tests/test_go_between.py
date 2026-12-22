#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_go_between.py
# Description: The go-between script run as Claude Code runs it, a program with
#              lines in and lines out, against a small web server started here:
#              odd bytes, a reply that never comes, a server that has moved, a
#              cancelled request, a ping, and the access key kept out of errors.
# Author:      CliveS & Claude Opus 5.6
# Date:        22-12-2026
# Version:     1.0

import importlib.util
import json
import os
import re
import socketserver
import subprocess
import sys
import threading
import time

import pytest

from conftest import SERVER_PLUGIN

TEMPLATE = os.path.join(SERVER_PLUGIN, "indigo_mcp_proxy.py")
KEY = "test key/with'odd\"characters+not-real"


class _Web(socketserver.ThreadingTCPServer):
    daemon_threads = True
    allow_reuse_address = True


def _web(reply):
    """reply(message, headers) -> (status, content type, bytes), or None to
    read the request and never answer it."""
    seen = []
    release = threading.Event()

    class Handler(socketserver.StreamRequestHandler):
        def handle(self):
            while self.rfile.readline():
                headers = {}
                while (h := self.rfile.readline()) not in (b"\r\n", b"\n", b""):
                    k, _, v = h.decode("latin-1").partition(":")
                    headers[k.strip().lower()] = v.strip()
                message = json.loads(self.rfile.read(int(headers.get("content-length", 0))))
                seen.append((message, headers))
                answer = reply(message, headers)
                if answer is None:
                    release.wait(20)
                    return
                status, kind, raw = answer
                self.wfile.write(b"HTTP/1.1 %d X\r\nContent-Type: %s\r\nContent-Length: %d\r\n\r\n"
                                 % (status, kind.encode(), len(raw)) + raw)
                self.wfile.flush()

    server = _Web(("127.0.0.1", 0), Handler)
    server.seen, server.release = seen, release
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02},
                     daemon=True).start()
    return server


def _ok(message, headers=None):
    return 200, "application/json", json.dumps(
        {"jsonrpc": "2.0", "id": message.get("id"),
         "result": {"echo": (message.get("params") or {}).get("name")}}).encode("utf-8")


@pytest.fixture
def web():
    servers = []

    def _start(reply=_ok):
        servers.append(_web(reply))
        return servers[-1]

    yield _start
    for server in servers:
        server.release.set()
        server.shutdown()
        server.server_close()


def _script(folder, port, **lines):
    """A copy of the script set up as the plugin sets it up."""
    with open(TEMPLATE, encoding="utf-8") as f:
        text = f.read()
    for name, value in {"INDIGO_SCHEME": "http", "INDIGO_HOST": "127.0.0.1", "INDIGO_PORT": port,
                        "BEARER_TOKEN": KEY, **lines}.items():
        text, n = re.subn(rf"^{name}\s*=.*$", lambda _m: f"{name} = {json.dumps(value)}", text, count=1,
                          flags=re.MULTILINE)
        assert n == 1, name
    path = folder / "indigo_mcp_proxy.py"
    path.write_text(text, encoding="utf-8")
    return path


def _start(path, **env):
    clean = {k: v for k, v in os.environ.items()
             if not k.startswith(("LC_", "LANG", "PYTHONIOENCODING", "PYTHONUTF8"))}
    return subprocess.Popen([sys.executable, str(path)], stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, env={**clean, **env})


def _talk(path, *lines, **env):
    raw = b"".join((l if isinstance(l, bytes) else json.dumps(l).encode()) + b"\n" for l in lines)
    process = _start(path, **env)
    out, err = process.communicate(raw, timeout=30)
    return [json.loads(line) for line in out.decode("utf-8").splitlines()], err, process.returncode


def _call(id_, name="device_control"):
    return {"jsonrpc": "2.0", "id": id_, "method": "tools/call",
            "params": {"name": name, "arguments": {}}}


# ── Odd bytes ────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("env", [{}, {"LC_ALL": "en_GB.UTF-8"}, {"PYTHONIOENCODING": "ascii"}],
                         ids=["no language set", "UTF-8", "plain ASCII"])
def test_a_byte_that_is_not_utf8_does_not_end_the_script(web, tmp_path, env):
    server = web(lambda m, h: (200, "application/json", json.dumps(
        {"jsonrpc": "2.0", "id": m["id"], "result": {"n": "Café ✓"}},
        ensure_ascii=False).encode("utf-8")))
    replies, err, code = _talk(
        _script(tmp_path, server.server_address[1]),
        b'{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"caf\xe9"}}',
        b"\xff\xfe not json", _call(3), **env)
    assert [r["id"] for r in replies] == [1, None, 3] and code == 0, err
    assert replies[2]["result"]["n"] == "Café ✓"
    assert replies[1]["error"]["code"] == -32700


# ── A reply that never comes ─────────────────────────────────────────────────

@pytest.mark.parametrize("message", [_call(1), {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}],
                         ids=["a call", "a list"])
def test_a_request_that_times_out_is_sent_once(web, tmp_path, message):
    server = web(lambda m, h: None)
    replies, _, _ = _talk(_script(tmp_path, server.server_address[1], REPLY_TIMEOUT=0.4), message)
    assert len(server.seen) == 1
    assert len(replies) == 1 and replies[0]["id"] == 1
    assert "did not answer" in replies[0]["error"]["message"]


# ── The web server moves ─────────────────────────────────────────────────────

def test_a_web_server_that_moved_is_followed(web, tmp_path):
    old, new = web(), web()
    script = _script(tmp_path, old.server_address[1])
    process = _start(script)
    try:
        process.stdin.write(json.dumps(_call(1, "first")).encode() + b"\n")
        process.stdin.flush()
        assert json.loads(process.stdout.readline())["id"] == 1
        # The plugin starts again, finds the new port and writes the script anew.
        old.shutdown()
        old.server_close()
        _script(tmp_path, new.server_address[1])
        # A new connection for a call, so the old port refuses it.
        process.stdin.write(json.dumps(_call(2, "second")).encode() + b"\n")
        process.stdin.flush()
        reply = json.loads(process.stdout.readline())
        assert reply["id"] == 2 and reply.get("result", {}).get("echo") == "second", reply
        assert [m["id"] for m, _ in new.seen] == [2]
    finally:
        process.stdin.close()
        process.wait(timeout=20)


def _module(folder, **lines):
    path = _script(folder, 8176, **lines)
    spec = importlib.util.spec_from_file_location("go_between_under_test", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize("scheme,taken", [("https", True), ("ftp", False), ("", False)])
def test_only_a_web_address_is_taken_from_the_file(tmp_path, scheme, taken):
    proxy = _module(tmp_path)
    _script(tmp_path, 9000, INDIGO_SCHEME=scheme)
    assert proxy._refresh_address() is taken
    assert (proxy.INDIGO_SCHEME, proxy.INDIGO_PORT) == ((scheme, 9000) if taken else ("http", 8176))


def test_a_setting_is_read_from_the_line_the_plugin_writes(tmp_path):
    """The first of that name. A later line that looks like one is not it."""
    proxy = _module(tmp_path)
    path = _script(tmp_path, 8176, BEARER_TOKEN="new-key")
    path.write_text(path.read_text(encoding="utf-8") + '\nBEARER_TOKEN = "something else"\n',
                    encoding="utf-8")
    assert proxy._token_on_disk() == "new-key"


# ── Cancelled, and pinged, while a slow call is under way ────────────────────

def test_the_first_message_of_all_cannot_be_cancelled(tmp_path):
    """MCP rules it out, and without it nothing after it can work."""
    inbox = _module(tmp_path)._Inbox()
    first = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}
    inbox.read_from([json.dumps(first), json.dumps(_call(2)),
                     *(json.dumps({"jsonrpc": "2.0", "method": "notifications/cancelled",
                                   "params": {"requestId": n}}) for n in (1, 2))])
    assert [m["method"] for m in inbox] == ["initialize", "notifications/cancelled"]


def test_two_threads_never_mix_their_lines(tmp_path, monkeypatch):
    proxy, written = _module(tmp_path), []
    both = threading.Barrier(2)

    class _Slow:
        def write(self, text):
            written.append(text)
            time.sleep(0.02)        # hand over to the other thread in mid-message

        def flush(self):
            pass

    def _write(name):
        both.wait(10)
        proxy._write_lines([f"{name}{n}\n" for n in range(3)])

    monkeypatch.setattr(sys, "stdout", _Slow())
    threads = [threading.Thread(target=_write, args=(name,)) for name in "ab"]
    for t in threads:
        t.start()
    for t in threads:
        t.join(20)
    monkeypatch.undo()
    assert [line[0] for line in written] in (list("aaabbb"), list("bbbaaa"))


def test_a_request_cancelled_in_the_queue_is_never_sent_and_a_ping_is_answered(web, tmp_path):
    started, go_on = threading.Event(), threading.Event()

    def _slow(message, headers):
        if message.get("id") == 1:
            started.set()
            go_on.wait(20)
        return _ok(message)

    server = web(_slow)
    process = _start(_script(tmp_path, server.server_address[1]))
    try:
        def _send(message):
            process.stdin.write(json.dumps(message).encode() + b"\n")
            process.stdin.flush()

        _send(_call(1))
        assert started.wait(20)
        _send(_call(2, "dropped"))
        _send(_call("2", "kept"))          # another id, though it looks the same
        _send({"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": 2}})
        _send({"jsonrpc": "2.0", "id": 9, "method": "ping"})
        # The ping comes back first, while call 1 is still being worked on, and
        # by then the cancel before it has been read.
        assert json.loads(process.stdout.readline()) == {"jsonrpc": "2.0", "id": 9, "result": {}}
        go_on.set()
        out, _ = process.communicate(timeout=20)
        assert [json.loads(line)["id"] for line in out.splitlines()] == [1, "2"]
        assert [m.get("id") for m, _ in server.seen] == [1, "2"]
    finally:
        go_on.set()
        if process.poll() is None:
            process.kill()


# ── One message, one answer, its own id ──────────────────────────────────────

def _json(body, status=200, kind="application/json"):
    return lambda m, h: (status, kind, body)


@pytest.mark.parametrize("reply", [
    _json(b""), _json(b" "), _json(b"[]"), _json(b"{}"), _json(b"<html>", kind="text/html"),
    _json(b"data: nonsense\n\n", kind="text/event-stream"),
    _json(b'{"jsonrpc":"2.0","id":77,"result":{}}'),
    _json(b'{"jsonrpc":"2.0","id":"1","result":{}}'),
    _json(b'{"jsonrpc":"2.0","id":true,"result":{}}'),
    _json(b'{"jsonrpc":"2.0","id":null,"error":{"code":-32600,"message":"no"}}'),
    _json(b"", status=302), _json(b"gone", status=404, kind="text/plain"),
    _json(b"broken", status=500, kind="text/plain")])
def test_every_reply_ends_as_one_error_with_the_requests_own_id(web, tmp_path, reply):
    server = web(reply)
    replies, _, code = _talk(_script(tmp_path, server.server_address[1]), _call(1))
    assert code == 0
    assert len(replies) == 1 and replies[0]["id"] == 1 and "error" in replies[0], replies
    assert type(replies[0]["id"]) is int


def _events(*messages):
    return _json("".join(f"data: {json.dumps(m)}\n\n" for m in messages).encode(),
                 kind="text/event-stream")


def test_two_answers_to_one_request_are_passed_on_as_one(web, tmp_path):
    server = web(_events({"jsonrpc": "2.0", "method": "notifications/progress", "params": {}},
                         {"jsonrpc": "2.0", "id": 1, "result": {"n": "first"}},
                         {"jsonrpc": "2.0", "id": 1, "result": {"n": "second"}}))
    replies, _, _ = _talk(_script(tmp_path, server.server_address[1]), _call(1))
    assert [r.get("result") or r.get("method") for r in replies] == [
        "notifications/progress", {"n": "first"}]


def test_an_error_that_names_no_request_is_the_answer_to_this_one(web, tmp_path):
    server = web(_json(b'{"jsonrpc":"2.0","id":null,"error":{"code":-32600,"message":"why"}}'))
    replies, _, _ = _talk(_script(tmp_path, server.server_address[1]), _call(1))
    assert replies == [{"jsonrpc": "2.0", "id": 1, "error": {"code": -32600, "message": "why"}}]


def test_a_modern_clients_ping_goes_to_indigo(web, tmp_path):
    """That protocol has no ping of its own, so the plugin says what to do."""
    server = web()
    _talk(_script(tmp_path, server.server_address[1]),
          {"jsonrpc": "2.0", "id": 1, "method": "ping", "params": {"_meta": {
              "io.modelcontextprotocol/protocolVersion": "2026-07-28"}}},
          {"jsonrpc": "2.0", "id": 2, "method": "ping"})
    assert [m["id"] for m, _ in server.seen] == [1]


@pytest.mark.parametrize("message,warned", [
    (_call(1), True), ({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, False)])
def test_a_reply_that_cannot_be_read_says_the_call_may_have_run(web, tmp_path, message, warned):
    server = web(_json(b"<html>", kind="text/html"))
    replies, _, _ = _talk(_script(tmp_path, server.server_address[1]), message)
    assert ("may still have run" in replies[0]["error"]["message"]) is warned


# ── The key stays out of what the client is told ─────────────────────────────

def test_an_error_page_that_quotes_the_key_is_blanked_however_it_is_spelled(web, tmp_path):
    from urllib.parse import quote, quote_plus
    spellings = [KEY, repr(KEY)[1:-1], json.dumps(KEY)[1:-1], quote(KEY, safe=""), quote_plus(KEY),
                 quote(KEY, safe="").lower()]
    for spelling in spellings:
        server = web(_json(f"refused {spelling} here".encode(), status=500, kind="text/plain"))
        replies, _, _ = _talk(_script(tmp_path, server.server_address[1]), _call(1))
        text = replies[0]["error"]["message"]
        assert "refused *** here" in text, spelling


def test_a_key_that_cannot_be_sent_is_not_quoted(web, tmp_path):
    server = web()
    replies, err, _ = _talk(_script(tmp_path, server.server_address[1],
                                    BEARER_TOKEN="secret-part\nother-part"), _call(1))
    said = json.dumps(replies) + err.decode()
    assert replies[0]["id"] == 1 and "error" in replies[0]
    assert "secret-part" not in said and "other-part" not in said


@pytest.mark.parametrize("kind", ["text/plain", "application/json"])
@pytest.mark.parametrize("before", range(150, 205, 9))
def test_no_part_of_the_key_is_left_where_a_long_error_is_cut(web, tmp_path, kind, before):
    page = "x" * before + KEY + "y" * 300
    if kind == "application/json":
        page = json.dumps(["x" * (before - 150)] + [KEY] * 20)     # blanked, far shorter
    server = web(_json(page.encode(), status=500, kind=kind))
    replies, _, _ = _talk(_script(tmp_path, server.server_address[1]), _call(1))
    assert "test" not in replies[0]["error"]["message"]


# ── Which version it is ──────────────────────────────────────────────────────

def test_it_says_its_version_with_every_request_and_when_asked(web, tmp_path):
    server = web()
    script = _script(tmp_path, server.server_address[1], PROXY_VERSION="9.8.7")
    _talk(script, {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, _call(2),
          {"jsonrpc": "2.0", "method": "notifications/initialized"})
    assert len(server.seen) == 3
    assert {h.get("x-claude-bridge-proxy") for _, h in server.seen} == {"9.8.7"}
    done = subprocess.run([sys.executable, str(script), "--version"], capture_output=True,
                          text=True, timeout=20)
    assert (done.stdout, done.returncode) == ("9.8.7\n", 0)


def test_it_is_one_file_that_an_older_python_can_read():
    import ast
    with open(TEMPLATE, encoding="utf-8") as f:
        tree = ast.parse(f.read(), feature_version=(3, 9))
    names = {n.name.split(".")[0] for node in ast.walk(tree) if isinstance(node, ast.Import)
             for n in node.names}
    names |= {(node.module or "").split(".")[0] for node in ast.walk(tree)
              if isinstance(node, ast.ImportFrom)}
    assert names <= set(sys.stdlib_module_names)
