#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_example_relay.py
# Description: examples/webhook_pushover_relay.py says what became of each
#              message, so one that Pushover could not take is held by Claude
#              Bridge and sent again: never lost, and never pushed twice.
# Author:      CliveS & Claude Opus 5.6
# Date:        22-12-2026
# Version:     1.0

import hashlib
import hmac
import http.client
import importlib.util
import json
import os
import re
import subprocess
import sys
import threading
import time
import types
import urllib.parse
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from webhook_rig import Rig, wd

EXAMPLE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                       "examples", "webhook_pushover_relay.py")
KEY = b"signing-key-of-the-test"


def serve(handler):
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02},
                     daemon=True).start()
    return server


class Pushover:
    """Stands in for api.pushover.net. `answers` are used in turn and the last
    one repeats: a status, (status, body), "hang up", or an Event to wait for."""

    def __init__(self):
        self.answers, self.got = [200], []
        pushover = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                body = self.rfile.read(int(self.headers["Content-Length"]))
                sent = dict(urllib.parse.parse_qsl(body.decode("ascii")))
                todo = pushover.answers.pop(0) if len(pushover.answers) > 1 else pushover.answers[0]
                if isinstance(todo, threading.Event):
                    pushover.got.append(sent)
                    todo.wait(5)
                    todo = 200
                elif todo == "hang up":
                    self.close_connection = True
                    return
                code, text = todo if isinstance(todo, tuple) else (todo, "{}")
                if code == 200 and sent not in pushover.got:
                    pushover.got.append(sent)
                self.send_response(code)
                self.send_header("Content-Length", str(len(text)))
                self.end_headers()
                self.wfile.write(text.encode())

        self.server = serve(Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}/1/messages.json"

    def close(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def pushover():
    stand_in = Pushover()
    yield stand_in
    stand_in.close()


@pytest.fixture
def relay(monkeypatch, pushover):
    """The example, loaded with made-up credentials: the real file of them is
    never looked for, because the name is already taken."""
    secrets = types.ModuleType("IndigoSecrets")
    secrets.PUSHOVER_USER_TOKEN, secrets.PUSHOVER_APP_TOKEN = "a-user", "an-app"
    monkeypatch.setitem(sys.modules, "IndigoSecrets", secrets)
    monkeypatch.setattr(sys, "path", list(sys.path))
    spec = importlib.util.spec_from_file_location("relay_under_test", EXAMPLE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, "_PUSHOVER_API", pushover.url)
    module.server = serve(module.make_handler([b"another key", KEY]))
    yield module
    module.server.shutdown()
    module.server.server_close()


def an_event(name="E1", title="Kitchen leak", summary="Water under the sink", **more):
    return {"event_id": name, "human": {"title": title, "summary": summary},
            "timestamp": datetime.now(timezone.utc).isoformat(), **more}


def post(port, event, key=KEY, when=None, body=None):
    """Sent as Claude Bridge sends it. Returns (status, text)."""
    body = json.dumps(event).encode() if body is None else body
    stamp = str(int(time.time() if when is None else when))
    signed = hmac.new(key, stamp.encode() + b"." + body, hashlib.sha256).hexdigest()
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        conn.request("POST", "/hook", body, {"X-ClaudeBridge-Timestamp": stamp,
                                             "X-ClaudeBridge-Signature": "sha256=" + signed})
        reply = conn.getresponse()
        return reply.status, reply.read().decode()
    finally:
        conn.close()


def test_a_message_pushover_takes_is_answered_200_and_pushed_once(relay, pushover):
    for _ in range(3):
        assert post(relay.server.server_port, an_event())[0] == 200
    assert [(m["title"], m["message"], m["priority"]) for m in pushover.got] == \
        [("Indigo: Kitchen leak", "Water under the sink", "1")]


@pytest.mark.parametrize("answer, status", [
    (429, 503), (500, 503), (502, 503), (503, 503), ("hang up", 500)])
def test_a_message_pushover_did_not_take_is_taken_when_it_comes_again(relay, pushover, answer, status):
    pushover.answers = [answer, 200]
    assert post(relay.server.server_port, an_event())[0] == status
    assert pushover.got == []
    assert post(relay.server.server_port, an_event())[0] == 200
    assert len(pushover.got) == 1


def test_a_pushover_that_cannot_be_reached_is_answered_503(relay, pushover):
    pushover.close()
    status, text = post(relay.server.server_port, an_event())
    assert (status, "could not be reached" in text) == (503, True)


def test_a_pushover_that_takes_too_long_may_have_the_message(relay, pushover, monkeypatch):
    monkeypatch.setattr(relay, "_PUSHOVER_WAIT", 0.1)
    never = threading.Event()
    pushover.answers = [never]
    assert post(relay.server.server_port, an_event())[0] == 500
    never.set()


def test_the_wait_for_pushover_ends_before_claude_bridge_gives_up(relay):
    """It waits ten seconds for its answer, and connecting and answering are
    timed apart."""
    assert relay._PUSHOVER_WAIT * 2 < 10


def test_a_refusal_for_good_is_passed_on_with_pushovers_own_words(relay, pushover):
    """Answered with 200 it would show in webhook_list as working, while every
    alert was thrown away."""
    pushover.answers = [(400, '{"errors": ["application token is invalid"], "status": 0}')]
    status, text = post(relay.server.server_port, an_event())
    assert status == 424 and "application token is invalid" in text
    pushover.answers = [(404, "<html>not JSON</html>")]
    assert post(relay.server.server_port, an_event("E2")) == (424, "Pushover answered 404")


def test_without_a_token_it_only_logs(relay, pushover, monkeypatch, capsys):
    monkeypatch.setattr(relay, "PUSHOVER_APP_TOKEN", "")
    assert post(relay.server.server_port, an_event())[0] == 200
    assert pushover.got == [] and "PUSHOVER_APP_TOKEN" in capsys.readouterr().out


def test_a_repeat_that_comes_while_the_first_is_being_sent_is_not_a_second_push(relay, pushover):
    slow = threading.Event()
    pushover.answers = [slow, 200]
    first = []
    sender = threading.Thread(target=lambda: first.append(post(relay.server.server_port, an_event())))
    sender.start()
    until = time.monotonic() + 5
    while not pushover.got and time.monotonic() < until:
        time.sleep(0.005)
    assert post(relay.server.server_port, an_event())[0] == 503
    slow.set()
    sender.join(5)
    assert first[0][0] == 200 and post(relay.server.server_port, an_event())[0] == 200
    assert len(pushover.got) == 1


def test_only_so_many_events_are_remembered_and_the_oldest_go_first(relay, monkeypatch):
    monkeypatch.setattr(relay, "REMEMBERED", 2)
    handled = relay.Handled()
    for name in ("a", "b", "c"):
        assert handled.begin(name) == "new"
        handled.end(name, finished=True)
    assert [handled.begin(n) for n in ("b", "c", "a")] == ["done", "done", "new"]


def test_an_event_without_an_id_is_sent_each_time(relay, pushover):
    for text in ("one", "two"):
        assert post(relay.server.server_port, an_event("", summary=text))[0] == 200
    assert [m["message"] for m in pushover.got] == ["one", "two"]


def test_a_message_that_was_held_says_when_it_happened(relay, pushover):
    happened = datetime.now(timezone.utc) - timedelta(hours=30)
    post(relay.server.server_port, an_event(summary="W" * 3000, timestamp=happened.isoformat()))
    here = happened.astimezone()
    clock = here.strftime("%I:%M%p").lstrip("0").lower()
    text = pushover.got[0]["message"]
    assert text.endswith(f"\nThis happened at {clock}{here.strftime(' on %A')} and could not be sent until now.")
    assert len(text) == 1024


@pytest.mark.parametrize("stamp", [None, "", "yesterday", 17, "2026-13-45T00:00:00"])
def test_a_time_that_cannot_be_read_is_left_out(relay, pushover, stamp):
    assert post(relay.server.server_port, an_event(timestamp=stamp))[0] == 200
    assert pushover.got[0]["message"] == "Water under the sink"


def test_a_message_that_comes_at_once_does_not_say_when(relay, pushover):
    a_minute = datetime.now(timezone.utc) - timedelta(seconds=60)
    post(relay.server.server_port, an_event(timestamp=a_minute.isoformat()))
    assert pushover.got[0]["message"] == "Water under the sink"


def test_what_did_not_come_from_claude_bridge_is_refused(relay, pushover):
    port = relay.server.server_port
    assert post(port, an_event(), key=b"wrong")[0] == 401
    assert post(port, an_event(), when=time.time() - 301)[0] == 401
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    conn.request("POST", "/hook", b"{}", {"X-ClaudeBridge-Timestamp": str(int(time.time())),
                                          "X-ClaudeBridge-Signature": "sha256=\xe9"})
    assert conn.getresponse().status == 401
    conn.close()
    for length in ("-1", "many", str(relay.MAX_BODY_BYTES + 1)):
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        conn.putrequest("POST", "/hook")
        conn.putheader("Content-Length", length)
        conn.endheaders()
        assert conn.getresponse().status == 400
        conn.close()
    assert pushover.got == []


@pytest.mark.parametrize("body, title, says", [
    (b"[1, 2]", "Indigo event", "{}"), (b"not JSON", "Indigo event", "{}"),
    (b'"text"', "Indigo event", "{}"),
    (b'{"event_id": "x", "human": null, "state": "on"}', "Indigo event", '"on"'),
    (b'{"event_id": "x", "event_type": null, "human": "Water leak"}', "Indigo event", "Water leak"),
    (b'{"event_id": "x", "human": ["a", 1]}', "Indigo event", "['a', 1]"),
    (b'{"event_id": "x", "human": {"title": 5, "summary": {"now": 1}}}', "5", "{'now': 1}")])
def test_an_odd_body_that_is_signed_still_gets_through(relay, pushover, body, title, says):
    assert post(relay.server.server_port, None, body=body)[0] == 200
    assert (pushover.got[0]["title"], pushover.got[0]["message"]) == (f"Indigo: {title}", says)


def test_a_name_that_is_not_proper_text_still_gets_through(relay, pushover):
    assert post(relay.server.server_port, an_event(title="Leak \ud83d"))[0] == 200
    assert pushover.got[0]["title"] == "Indigo: Leak ?"


def test_its_log_is_written_at_once(tmp_path):
    """Run as a LaunchAgent runs it: its own process, with the output in a file.
    It has no credentials, so nothing can be sent."""
    log = tmp_path / "relay.log"
    keys = tmp_path / "keys.txt"
    keys.write_text(KEY.decode() + "\n")
    start = ("import runpy, sys, types; sys.modules['IndigoSecrets'] = types.ModuleType('IndigoSecrets'); "
             f"sys.argv = ['relay', '--port', '0', '--keys-file', {str(keys)!r}]; "
             f"runpy.run_path({EXAMPLE!r}, run_name='__main__')")

    def wait_for(pattern):
        until = time.monotonic() + 20
        while time.monotonic() < until:
            found = re.search(pattern, log.read_text(encoding="utf-8"))
            if found:
                return found
            time.sleep(0.02)
        raise AssertionError(f"not in the log: {pattern}\n{log.read_text(encoding='utf-8')}")

    with open(log, "w", encoding="utf-8") as out:
        run = subprocess.Popen([sys.executable, "-c", start], stdout=out, stderr=out,
                               env={"PATH": os.environ.get("PATH", ""), "LC_ALL": "C"})
    try:
        port = int(wait_for(r"http://127\.0\.0\.1:(\d+)/  \| Pushover: log-only")[1])
        assert post(port, an_event(title="Leak \ud83d\u00e9"))[0] == 200
        wait_for(r"Leak .*Water under the sink \| pushover=off")
    finally:
        run.kill()
        run.wait(10)


class HouseWithRelay(Rig):
    """Claude Bridge's own dispatcher, on the test's clock, posting to the relay."""

    def __init__(self, monkeypatch, relay):
        super().__init__(monkeypatch)
        self.port = relay.server.server_port
        monkeypatch.setattr(relay, "time", types.SimpleNamespace(time=self.wall, strftime=time.strftime))

    def _post(self, url, ips, headers, body, verify_ssl):
        self.sent.append((self.clock.now, "relay", headers["X-Event-Id"], headers, body))
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            conn.request("POST", "/hook", body, headers)
            return wd.Answer(conn.getresponse().status)
        finally:
            conn.close()


def test_a_leak_alert_outlives_two_hours_without_pushover(relay, pushover, monkeypatch):
    house = HouseWithRelay(monkeypatch, relay)
    leak = house.webhook(host="relay.example", description="kitchen leak", signing_key=KEY.decode())
    pushover.answers = [503]
    house.fire(leak, "wet")
    house.run(2 * 3600)
    assert pushover.got == [] and len(house.sent) > 5
    assert leak.stats["consecutive_failures"] == 1 and leak.enabled   # one message, however many tries
    pushover.answers = [200]
    house.run(16 * 60)
    assert len(pushover.got) == 1 and leak.enabled
    house.run(3600)
    assert len(pushover.got) == 1


def test_a_wrong_token_shows_as_a_failing_webhook(relay, pushover, monkeypatch):
    house = HouseWithRelay(monkeypatch, relay)
    leak = house.webhook(host="relay.example", description="kitchen leak", signing_key=KEY.decode())
    pushover.answers = [(400, '{"errors": ["application token is invalid"]}')]
    house.fire(leak, "wet")
    house.run(60)
    assert len(house.sent) == 1                       # a refusal is not sent again
    assert "424" in leak.stats["last_error"] and leak.stats["successful_fires"] == 0
