#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_example_receiver.py
# Description: examples/webhook_receiver.py answers as docs/security.md tells a
#              receiver to: 200 only once the event is dealt with, 500 when that
#              failed, and nothing done twice.
# Author:      CliveS & Claude Opus 5.6
# Date:        22-12-2026
# Version:     1.0

import hashlib
import hmac
import http.client
import importlib.util
import json
import os
import threading
import time

import pytest

from conftest import REPO_ROOT

KEY = b"made-up-key"


@pytest.fixture
def receiver():
    path = os.path.join(REPO_ROOT, "examples", "webhook_receiver.py")
    spec = importlib.util.spec_from_file_location("example_receiver", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    handler = module.make_handler(KEY)
    server = module.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()

    def post(body, signature=None):
        ts = str(int(time.time()))
        good = "sha256=" + hmac.new(KEY, ts.encode() + b"." + body, hashlib.sha256).hexdigest()
        conn = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)
        conn.request("POST", "/hook", body, {"X-ClaudeBridge-Timestamp": ts,
                                             "X-ClaudeBridge-Signature": signature or good})
        code = conn.getresponse().status
        conn.close()
        return code
    yield handler, post
    server.shutdown()
    server.server_close()


def test_an_event_is_remembered_only_once_it_is_dealt_with(receiver, monkeypatch):
    handler, post = receiver
    seen, broken = [], [True]

    def act(self, event):
        if broken[0]:
            raise OSError("disk full")
        seen.append(event["event_id"])
    monkeypatch.setattr(handler, "_act", act)
    body = json.dumps({"event_id": "e1"}).encode()
    assert post(body) == 500
    broken[0] = False
    assert post(body) == 200 and seen == ["e1"]
    assert post(body) == 200 and seen == ["e1"]


def test_a_wrong_signature_and_odd_bodies_are_answered(receiver):
    _, post = receiver
    assert post(b"{}", signature="sha256=\u00e9") == 401
    assert post(b"[1]") == 200 and post(b"not json") == 200
