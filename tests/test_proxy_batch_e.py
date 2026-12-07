#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_proxy_batch_e.py
# Description: indigo_mcp_proxy 1.11, deep review batch E (findings 113 to
#              116, 174, 175, 177 and U3), driven through post_message and
#              main() with a scripted connection. A retry that fails after it
#              was sent says the call may have run; the first message waits
#              out the boot race, a 404 or 502 included; a line that is not a
#              JSON-RPC object is answered and the proxy carries on; a 401
#              picks up a key changed on disk; a client's reply is never
#              answered; a body that is not UTF-8 is read; a 5xx on a call
#              that is not safe to repeat says it may have run; and the 503
#              hint is given only for Claude Bridge's own 503.
# Author:      CliveS & Claude Opus 5.5
# Date:        07-12-2026
# Version:     1.0

import importlib.util
import io
import json
import os
import sys

import pytest

from conftest import SERVER_PLUGIN

_spec = importlib.util.spec_from_file_location(
    "cb_proxy_batch_e", os.path.join(SERVER_PLUGIN, "indigo_mcp_proxy.py"))
proxy = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(proxy)

OK = {"jsonrpc": "2.0", "id": 1, "result": {"ok": True}}


class _Resp:
    def __init__(self, status=200, body=None, raw=None, content_type="application/json"):
        self.status = status
        if raw is None:
            raw = json.dumps(OK if body is None else body).encode("utf-8")
        self._raw = raw
        self._ct = content_type

    def getheader(self, name, default=None):
        return self._ct if name.lower() == "content-type" else default

    def read(self):
        raw, self._raw = self._raw, b""
        return raw

    def __iter__(self):
        return iter(self._raw.splitlines(keepends=True))


class _Conn:
    """One scripted connection: fails at a phase, or answers with a reply."""

    def __init__(self, fail_on=None, exc=None, reply=None):
        self.fail_on, self.exc, self.reply = fail_on, exc, reply
        self.sent = []
        self.closed = False

    def request(self, method, path, body=None, headers=None):
        if self.fail_on == "request":
            raise self.exc or OSError(32, "Broken pipe")
        self.sent.append(dict(headers or {}))

    def getresponse(self):
        if self.fail_on == "getresponse":
            raise self.exc or TimeoutError("timed out")
        if isinstance(self.reply, list):
            return self.reply.pop(0) if self.reply else _Resp()
        return self.reply or _Resp()

    def close(self):
        self.closed = True


@pytest.fixture()
def conns(monkeypatch):
    queue = []
    used = []

    def _next():
        if proxy._connection is None:
            proxy._connection = queue.pop(0) if queue else _Conn()
            used.append(proxy._connection)
        return proxy._connection
    monkeypatch.setattr(proxy, "_get_connection", _next)
    monkeypatch.setattr(proxy, "BOOT_RETRY_INTERVAL", 0.0)
    proxy._connection = None
    proxy._last_exchange = None
    proxy.session_id = None
    proxy._last_init = None
    return queue, used


def _out(capsys):
    text = capsys.readouterr().out.strip()
    return [json.loads(line) for line in text.splitlines()] if text else []


CALL = {"jsonrpc": "2.0", "id": 9, "method": "tools/call",
        "params": {"name": "device_control", "arguments": {}}}
INIT = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
        "params": {"protocolVersion": "2099-01-01", "capabilities": {}}}


# ── 113 / 177: a retry that fails after it was sent ─────────────────────────

def test_a_tools_call_whose_retry_fails_after_sending_says_it_may_have_run(conns, capsys):
    queue, _ = conns
    queue += [_Conn("request"), _Conn("getresponse")]
    proxy.post_message(dict(CALL))
    reply = _out(capsys)[0]
    assert reply["id"] == 9 and "may have already executed" in reply["error"]["message"]


def test_a_tools_list_whose_retry_fails_is_a_plain_connection_error(conns, capsys):
    queue, _ = conns
    queue += [_Conn("request"), _Conn("getresponse")]
    proxy.post_message({"jsonrpc": "2.0", "id": 4, "method": "tools/list"})
    reply = _out(capsys)[0]
    assert "Connection error" in reply["error"]["message"]
    assert "may have already executed" not in reply["error"]["message"]


# ── 175: odd bytes, and an unexpected error after sending ───────────────────

def test_a_reply_that_is_not_utf8_is_read_not_raised(conns, capsys):
    queue, _ = conns
    raw = b'{"jsonrpc":"2.0","id":9,"result":{"name":"Caf\xe9"}}'
    queue.append(_Conn(reply=_Resp(raw=raw)))
    proxy.post_message(dict(CALL))
    reply = _out(capsys)[0]
    assert reply["id"] == 9 and "result" in reply


def test_an_sse_reply_that_is_not_utf8_is_read_not_raised(conns, capsys):
    queue, _ = conns
    raw = b'data: {"jsonrpc":"2.0","id":9,"result":{"n":"\xff"}}\n\n'
    queue.append(_Conn(reply=_Resp(raw=raw, content_type="text/event-stream")))
    proxy.post_message(dict(CALL))
    assert _out(capsys)[0]["id"] == 9


def test_an_unexpected_error_after_sending_drops_the_connection_and_warns(conns, capsys):
    queue, used = conns
    queue.append(_Conn("getresponse", exc=ValueError("odd")))
    proxy.post_message(dict(CALL))
    reply = _out(capsys)[0]
    assert "may have already executed" in reply["error"]["message"]
    assert used[0].closed is True


# ── 114 / 177: the boot race ────────────────────────────────────────────────

def test_initialize_waits_out_a_refused_connection_then_attaches(conns, capsys, monkeypatch):
    queue, used = conns
    queue += [_Conn("request", exc=ConnectionRefusedError(61, "refused")),
              _Conn("request", exc=ConnectionRefusedError(61, "refused")), _Conn()]
    err = io.StringIO()
    monkeypatch.setattr(sys, "stderr", err)
    proxy.post_message(dict(INIT))
    out = _out(capsys)
    assert len(out) == 1 and out[0]["result"] == {"ok": True}
    assert "waiting up to" in err.getvalue() and "attaching" in err.getvalue()
    assert sum(1 for c in used if c.sent) == 1, "exactly one initialize reached the server"


@pytest.mark.parametrize("status", [404, 502])
def test_initialize_waits_out_a_web_server_that_has_not_loaded_the_plugin(conns, capsys,
                                                                          monkeypatch, status):
    queue, _ = conns
    queue += [_Conn(reply=_Resp(status, raw=b"<h1>Not here yet</h1>", content_type="text/html")),
              _Conn()]
    monkeypatch.setattr(sys, "stderr", io.StringIO())
    proxy.post_message(dict(INIT))
    assert _out(capsys)[0]["result"] == {"ok": True}


def test_the_boot_wait_ends_at_its_deadline(conns, capsys, monkeypatch):
    queue, _ = conns
    monkeypatch.setattr(proxy, "BOOT_RETRY_SECONDS", 0.0)
    queue.append(_Conn(reply=_Resp(404, raw=b"gone", content_type="text/html")))
    monkeypatch.setattr(sys, "stderr", io.StringIO())
    proxy.post_message(dict(INIT))
    assert "HTTP 404" in _out(capsys)[0]["error"]["message"]


def test_a_tools_call_never_waits_on_a_404(conns, capsys):
    queue, used = conns
    queue += [_Conn(reply=_Resp(404, raw=b"gone", content_type="text/html")), _Conn()]
    proxy.post_message(dict(CALL))
    assert "HTTP 404" in _out(capsys)[0]["error"]["message"]
    assert len(used) == 1


# ── 115: a line that is not a JSON-RPC object ───────────────────────────────

def test_main_answers_bad_lines_and_carries_on(conns, capsys, monkeypatch):
    lines = ["5", json.dumps([dict(CALL)]), "{not json",
             json.dumps({"jsonrpc": "2.0", "id": 2, "method": "initialize", "params": None}),
             json.dumps({"jsonrpc": "2.0", "id": 3, "method": "tools/list"})]
    monkeypatch.setattr(sys, "stdin", io.StringIO("\n".join(lines) + "\n"))
    monkeypatch.setattr(sys, "argv", ["indigo_mcp_proxy.py"])
    monkeypatch.setattr(sys, "stderr", io.StringIO())
    proxy.main()
    out = _out(capsys)
    codes = [m.get("error", {}).get("code") for m in out]
    assert codes[:3] == [-32600, -32600, -32700]
    assert len(out) == 5, "the initialize with null params and the last request are answered"


# ── 116: a key changed on disk while the client runs ────────────────────────

def test_a_401_picks_up_a_key_changed_on_disk(conns, capsys, monkeypatch, tmp_path):
    queue, used = conns
    copy = tmp_path / "indigo_mcp_proxy.py"
    copy.write_text('BEARER_TOKEN           = "new-key-for-tests"\n', encoding="utf-8")
    monkeypatch.setattr(proxy, "__file__", str(copy))
    monkeypatch.setattr(proxy, "BEARER_TOKEN", "old-key-for-tests")
    queue.append(_Conn(reply=[_Resp(401, raw=b"Unauthorized", content_type="text/plain")]))
    proxy.post_message({"jsonrpc": "2.0", "id": 5, "method": "tools/list"})
    assert _out(capsys)[0]["result"] == {"ok": True}
    assert used[-1].sent[-1]["Authorization"] == "Bearer new-key-for-tests"


def test_a_401_with_the_same_key_on_disk_says_restart_the_client(conns, capsys, monkeypatch,
                                                                 tmp_path):
    queue, _ = conns
    copy = tmp_path / "indigo_mcp_proxy.py"
    copy.write_text('BEARER_TOKEN = "same-key-for-tests"\n', encoding="utf-8")
    monkeypatch.setattr(proxy, "__file__", str(copy))
    monkeypatch.setattr(proxy, "BEARER_TOKEN", "same-key-for-tests")
    queue.append(_Conn(reply=_Resp(401, raw=b"Unauthorized", content_type="text/plain")))
    proxy.post_message({"jsonrpc": "2.0", "id": 5, "method": "tools/list"})
    assert "restart the client" in _out(capsys)[0]["error"]["message"]


# ── 174: a client's reply to a server request is not answered ───────────────

def test_a_clients_reply_is_passed_on_and_never_answered(conns, capsys):
    queue, used = conns
    queue.append(_Conn(reply=_Resp(202, raw=b" ")))
    proxy.post_message({"jsonrpc": "2.0", "id": 7, "result": {}})
    assert _out(capsys) == []
    assert used[0].sent, "the reply still reaches the server"


# ── U3: 5xx wording ─────────────────────────────────────────────────────────

def test_a_5xx_on_a_tools_call_says_it_may_have_run(conns, capsys):
    queue, _ = conns
    queue.append(_Conn(reply=_Resp(500, raw=b"Internal error", content_type="text/plain")))
    proxy.post_message(dict(CALL))
    assert "may still have run" in _out(capsys)[0]["error"]["message"]


def test_a_5xx_on_tools_list_has_no_caveat(conns, capsys):
    queue, _ = conns
    queue.append(_Conn(reply=_Resp(500, raw=b"Internal error", content_type="text/plain")))
    proxy.post_message({"jsonrpc": "2.0", "id": 4, "method": "tools/list"})
    assert "may still have run" not in _out(capsys)[0]["error"]["message"]


def test_the_503_hint_is_only_for_claude_bridges_own_503(conns, capsys):
    queue, _ = conns
    own = {"jsonrpc": "2.0", "id": 4, "error": {
        "code": -32603, "message": "MCP server unavailable - plugin initialization failed"}}
    queue += [_Conn(reply=_Resp(503, body=own)),
              _Conn(reply=_Resp(503, raw=b"Service Unavailable", content_type="text/plain"))]
    proxy.post_message({"jsonrpc": "2.0", "id": 4, "method": "tools/list"})
    proxy.post_message({"jsonrpc": "2.0", "id": 4, "method": "tools/list"})
    first, second = _out(capsys)
    assert "did not start" in first["error"]["message"]
    assert "did not start" not in second["error"]["message"]
