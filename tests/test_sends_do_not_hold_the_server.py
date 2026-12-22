#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_sends_do_not_hold_the_server.py
# Description: A notification is handed over without waiting for Pushover's
#              answer. An email and the look-up of this Mac's own names each
#              run off the request thread, and an email whose plugin is slow is
#              reported as handed over, not yet answered.
# Author:      CliveS & Claude Opus 5.6
# Date:        22-12-2026
# Version:     1.0

import json
import threading
from pathlib import Path

import pytest

import small_house as house
from conftest import SERVER_PLUGIN
from mcp_server.adapters.indigo_data_provider import IndigoDataProvider
from mcp_server.security.origin_guard import OriginGuard

SENDS = {"send_notification": {"title": "Test", "message": "Hello"},
         "send_email": {"recipient": "someone@example.com", "subject": "Test", "body": "Hello"}}


@pytest.fixture()
def desk(monkeypatch, tmp_path):
    yield from house.whole(monkeypatch, tmp_path, change_log_dir=str(tmp_path / "changes"))


@pytest.fixture()
def slow(desk, monkeypatch):
    """Email+ takes the message and answers when `go` is set."""
    state = {"go": threading.Event(), "threads": [], "fault": None}

    def send(*args, **kwargs):
        state["threads"].append(threading.current_thread())
        assert state["go"].wait(20)
        if state["fault"]:
            raise state["fault"]
    monkeypatch.setattr(desk.indigo.server, "sendEmailTo", send, raising=False)
    monkeypatch.setattr(IndigoDataProvider, "SEND_WAIT_SECONDS", 0.05)
    yield state
    state["go"].set()
    for thread in state["threads"]:
        thread.join(5)


def _body(reply):
    return json.loads(reply["result"]["content"][0]["text"])


def _log_of(desk, tool):
    return [e for e in _body(desk.call("change_log", {}))["entries"] if e.get("tool") == tool]


@pytest.fixture()
def pushover(desk, monkeypatch):
    """The Pushover plugin as Indigo hands it over. A call that waits for the
    answer stops every thread of the calling plugin until it comes (measured
    on Indigo 2026.1), so a thread of our own is no help: such a call is what
    must never be made, and it fails the test here."""
    state = {"calls": [], "fault": None}

    def execute(self, action, deviceId=0, props=None, waitUntilDone=True):
        assert waitUntilDone is False, "this call would hold Indigo's web server"
        state["calls"].append((action, props))
        if state["fault"]:
            raise state["fault"]
    monkeypatch.setattr(type(desk.indigo.server.getPlugin("x")), "executeAction", execute)
    return state


def test_a_notification_never_waits_for_pushovers_answer(desk, pushover):
    for _ in range(IndigoDataProvider.MAX_UNANSWERED + 3):
        reply = desk.call("send_notification", SENDS["send_notification"])
        assert reply["result"]["isError"] is False
        body = _body(reply)
        assert body["status"] == "handed to Pushover" and "call_id" not in body
    (action, props), *_ = pushover["calls"]
    assert action == "send" and props["msgTitle"] == "Test" and props["msgBody"] == "Hello"
    assert len(pushover["calls"]) == IndigoDataProvider.MAX_UNANSWERED + 3


def test_a_notification_reply_says_that_a_refusal_is_not_seen(desk, pushover):
    said = _body(desk.call("send_notification", SENDS["send_notification"]))["message"]
    assert "does not wait" in said and "event log" in said and "cannot see whether" in said


def test_a_notification_indigo_will_not_take_is_a_failure(desk, pushover):
    pushover["fault"] = RuntimeError("no such plugin")
    reply = desk.call("send_notification", SENDS["send_notification"])
    assert reply["result"]["isError"] is True
    assert any("no such plugin" in text for level, text in desk.lines if level == "ERROR")


def test_a_slow_email_is_reported_as_handed_over_and_not_answered(desk, slow):
    reply = desk.call("send_email", SENDS["send_email"])
    body = _body(reply)
    assert reply["result"]["isError"] is False and body["success"] is True
    assert body["status"] == "running" and body["call_id"]
    assert "has not answered" in body["message"] and "do not send it again" in body["message"]
    assert slow["threads"][0] is not threading.current_thread()


@pytest.mark.parametrize("fault", [None, RuntimeError("no such server")])
def test_how_a_slow_email_ended_is_recorded_later(desk, slow, fault):
    tool = "send_email"
    slow["fault"] = fault
    call_id = _body(desk.call(tool, SENDS[tool]))["call_id"]
    slow["go"].set()
    slow["threads"][0].join(5)
    desk.h.change_log.flush()
    ended = [e for e in _log_of(desk, tool) if e.get("job_id") == call_id
             and e.get("outcome") != "running"]
    assert len(ended) == 1
    assert ended[0]["outcome"] == ("failed" if fault else "ok")
    errors = [text for level, text in desk.lines if level == "ERROR"]
    assert bool(errors) is bool(fault)
    if fault:
        assert "no such server" in errors[0]


def test_the_late_reason_names_nobody_in_the_event_log(desk, slow):
    sent = SENDS["send_email"]
    slow["fault"] = RuntimeError(f"{sent['recipient']} and b.c@example.org refused "
                                 f"'{sent['subject']}': 550 {sent['body']}")
    desk.call("send_email", sent)
    slow["go"].set()
    slow["threads"][0].join(5)
    line, = [text for level, text in desk.lines if level == "ERROR"]
    assert "refused" in line and "550" in line
    assert not [word for word in (*sent.values(), "example.org") if word in line]


def test_an_email_that_fails_at_once_is_a_failure(desk, slow, monkeypatch):
    monkeypatch.setattr(IndigoDataProvider, "SEND_WAIT_SECONDS", 10)
    slow["fault"] = RuntimeError("no such server")
    slow["go"].set()
    reply = desk.call("send_email", SENDS["send_email"])
    assert reply["result"]["isError"] is True
    assert any("no such server" in text for level, text in desk.lines if level == "ERROR")


@pytest.mark.parametrize("tool", SENDS)
def test_the_caller_is_told_why_nothing_was_sent(desk, monkeypatch, tool):
    plugin = type(desk.indigo.server.getPlugin("x"))
    monkeypatch.setattr(plugin, "isRunning", lambda self: False, raising=False)
    reply = desk.call(tool, SENDS[tool])
    assert reply["result"]["isError"] is True
    assert "enabled but not running" in _body(reply)["error"]


def test_a_plugin_that_never_answers_does_not_collect_threads(desk, slow):
    replies = [_body(desk.call("send_email", SENDS["send_email"]))
               for _ in range(8)]
    most = IndigoDataProvider.MAX_UNANSWERED
    assert [r["success"] for r in replies] == [True] * most + [False] * (8 - most)
    assert "Not sent" in replies[-1]["error"] and len(slow["threads"]) == most
    slow["go"].set()
    for thread in slow["threads"]:
        thread.join(5)
    assert _body(desk.call("send_email", SENDS["send_email"]))["success"] is True


def test_the_wait_is_three_seconds():
    assert IndigoDataProvider.SEND_WAIT_SECONDS == 3.0


def test_a_long_title_is_not_written_out_in_the_log(desk):
    desk.call("send_notification", {"title": "T" * 500 + "\nnext", "message": "Hello"})
    line = next(text for _, text in desk.lines if "Pushover" in text and "TTT" in text)
    assert len(line) < 200 and "\n" not in line


# ── the names a page's address is compared with ─────────────────────────────

class _Names:
    def __init__(self, hosts):
        self.hosts, self.threads, self.go = hosts, [], threading.Event()
        self.go.set()

    def __call__(self):
        self.threads.append(threading.current_thread())
        assert self.go.wait(20)
        if isinstance(self.hosts, Exception):
            raise self.hosts
        return self.hosts


OWN = "http://example-mac.local:8176"


def test_the_names_are_never_looked_up_on_the_request_thread():
    names = _Names({"example-mac.local"})
    guard = OriginGuard(discover=names)
    assert guard.allowed(OWN)
    assert not guard.allowed("http://evil.example")
    assert len(names.threads) == 1
    assert names.threads[0] is not threading.current_thread()


def test_a_request_with_no_origin_starts_no_look_up():
    names = _Names(set())
    guard = OriginGuard(discover=names)
    assert guard.allowed(None) and guard.allowed("http://127.0.0.1:8176")
    assert names.threads == []


def test_a_look_up_that_hangs_costs_one_request_a_moment_and_the_rest_nothing(monkeypatch):
    names = _Names({"example-mac.local"})
    names.go.clear()
    guard = OriginGuard(discover=names)
    waits = []
    monkeypatch.setattr(OriginGuard, "_wait", staticmethod(lambda done: waits.append(1)))
    for _ in range(5):
        assert guard.allowed(OWN) is False
    assert len(waits) == 1 and len(names.threads) == 1
    names.go.set()
    names.threads[0].join(5)
    assert guard.allowed(OWN) is True


def test_the_remembered_names_serve_while_new_ones_are_looked_up(monkeypatch):
    names = _Names({"example-mac.local"})
    guard = OriginGuard(discover=names)
    assert guard.allowed(OWN)
    clock = {"now": 10_000_000.0}
    monkeypatch.setattr(OriginGuard, "_clock", staticmethod(lambda: clock["now"]))
    names.go.clear()
    assert guard.allowed(OWN) is True               # answered from what is remembered
    assert len(names.threads) == 2
    names.hosts = {"192.168.1.30"}
    names.go.set()
    names.threads[1].join(5)
    assert guard.allowed("http://192.168.1.30:8176") and not guard.allowed(OWN)
    assert len(names.threads) == 2


def test_a_request_waits_a_second_at_most_for_the_first_look_up(monkeypatch):
    waited = []

    class Done(threading.Event):
        def wait(self, timeout=None):
            waited.append(timeout)
            return False
    OriginGuard._wait(Done())
    assert waited == [1.0]


def test_the_first_page_does_not_wait_when_the_names_were_looked_up_at_start(desk, monkeypatch):
    names = _Names({"example-mac.local"})
    monkeypatch.setattr(OriginGuard.__init__, "__defaults__", (names,))
    desk.h.find_own_names()
    names.threads[0].join(5)
    monkeypatch.setattr(OriginGuard, "_wait", staticmethod(lambda done: pytest.fail("waited")))
    assert desk.h._origin_allowed(OWN) is True and len(names.threads) == 1


def test_the_plugin_looks_its_names_up_when_it_starts():
    text = Path(SERVER_PLUGIN, "plugin.py").read_text(encoding="utf-8")
    assert text.index("self.mcp_handler = MCPHandler(") < text.index(
        "self.mcp_handler.find_own_names()") < text.index("self._get_mcp_client_urls():")


def _no_more_threads(self):
    raise RuntimeError("can't start new thread")


def test_a_look_up_that_could_not_start_is_tried_again(monkeypatch):
    names = _Names({"example-mac.local"})
    guard = OriginGuard(discover=names)
    with monkeypatch.context() as m:
        m.setattr(threading.Thread, "start", _no_more_threads)
        assert guard.allowed(OWN) is False
    assert guard.allowed(OWN) is True


def test_an_email_that_could_not_start_is_not_counted_as_unanswered(desk, slow, monkeypatch):
    slow["go"].set()
    with monkeypatch.context() as m:
        m.setattr(threading.Thread, "start", _no_more_threads)
        for _ in range(IndigoDataProvider.MAX_UNANSWERED):
            assert desk.call("send_email", SENDS["send_email"])["result"]["isError"] is True
    assert desk.call("send_email", SENDS["send_email"])["result"]["isError"] is False


def test_a_look_up_that_fails_keeps_what_was_known(monkeypatch):
    names = _Names({"example-mac.local"})
    guard = OriginGuard(discover=names)
    assert guard.allowed(OWN)
    clock = {"now": 10_000_000.0}
    monkeypatch.setattr(OriginGuard, "_clock", staticmethod(lambda: clock["now"]))
    names.hosts = OSError("no network")
    assert guard.allowed(OWN)
    names.threads[1].join(5)
    assert guard.allowed(OWN)
