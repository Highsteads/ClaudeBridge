#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_webhook_retries.py
# Description: What happens to a webhook message its receiver cannot take just
#              now: which faults are tried again and when, that nothing is lost
#              or sent twice, that a switch-off by passing faults ends by itself,
#              that one slow receiver does not hold up the others, and that the
#              list and the event log say so. All on a clock the test moves.
# Author:      CliveS & Claude Opus 5.6
# Date:        22-12-2026
# Version:     1.0

import socket
import ssl
import time
from email.utils import formatdate

import pytest

from mcp_server.security import egress_guard
from mcp_server.security.egress_guard import Allowlist, EgressDenied, EgressUnresolved, vet_url
from mcp_server.tools.webhooks.webhook_handler import WebhookHandler
from mcp_server.webhooks import webhook_dispatcher as wd
from mcp_server.webhooks.delivery_line import (HELD_AT_MOST, HELD_FIRST_WAIT, HELD_FOR,
                                               HELD_LONGEST_WAIT,
                                               SWITCHED_OFF_FIRST_WAIT,
                                               SWITCHED_OFF_LONGEST_WAIT, TRIALS_APART)
from mcp_server.webhooks.subscription_model import QUARANTINE_AFTER, Subscription
from webhook_rig import DOWN, SILENT, Rig

LEAK, OTHER = "leak.example", "other.example"
NO_NAME = EgressUnresolved("host 'leak.example' did not resolve")
PASSING = [NO_NAME, SILENT, DOWN, 408, 429, 500, 503]


@pytest.fixture
def rig(monkeypatch):
    return Rig(monkeypatch)


def _fault(rig, fault, host=LEAK):
    table = rig.lookups if isinstance(fault, EgressDenied) else rig.answers
    table[host] = fault


def _mend(rig, host=LEAK):
    rig.lookups.pop(host, None)
    rig.answers.pop(host, None)


def _state(sub):
    return sub.to_dict()["state"]


def _hhmm(rig, seconds):
    return time.strftime("%H:%M", time.localtime(rig.wall() + seconds))


# ── which faults are tried again ─────────────────────────────────────────────

@pytest.mark.parametrize("fault", PASSING, ids=lambda f: getattr(f, "strerror", None) or str(f))
def test_a_passing_fault_is_tried_again_and_the_message_arrives(rig, fault):
    sub = rig.webhook()
    _fault(rig, fault)
    rig.fire(sub)
    rig.run(2.0)                              # tried at 0 s and 1 s
    _mend(rig)
    rig.run(1.0)                              # and at 3 s
    assert rig.names()[-1] == "e1"
    assert rig.sent[-1][0] == 1003.0
    assert sub.stats["successful_fires"] == 1 and sub.stats["consecutive_failures"] == 0
    assert _state(sub) == "working"


@pytest.mark.parametrize("fault,where", [(400, "answers"), (401, "answers"), (404, "answers"),
                                         (302, "answers"),
                                         (EgressDenied("address is private"), "lookups")])
def test_a_refusal_is_never_tried_again(rig, fault, where):
    looked = []
    if where == "lookups":
        real = rig._vet
        rig_vet = lambda *a, **k: (looked.append(1), real(*a, **k))[1]
        wd.vet_url = rig_vet                 # monkeypatch restores the original
    sub = rig.webhook()
    getattr(rig, where)[LEAK] = fault
    rig.fire(sub)
    rig.run(24 * 3600)
    assert len(looked or rig.sent) == 1
    assert sub.stats["consecutive_failures"] == 1 and sub.held == 0


def test_a_short_retry_after_is_honoured_and_a_long_one_cut(rig):
    sub = rig.webhook()
    rig.answers[LEAK] = [wd.Answer(429, "20"), wd.Answer(503, "86400"), 200]
    rig.fire(sub)
    rig.run(300)
    assert rig.times() == [0.0, 20.0, 80.0]


@pytest.mark.parametrize("text,seconds", [
    (None, 0), ("", 0), ("7", 7), (" 7 ", 7), ("-5", 0), ("soon", 0), ("9" * 400, 60), ("²", 0),
    (formatdate(1_800_000_030, usegmt=True), 30), (formatdate(1_700_000_000, usegmt=True), 0),
    ("Fri, 99 Foo 2026", 0)])
def test_retry_after_in_all_its_forms(text, seconds):
    assert wd.retry_after_seconds(text, 1_800_000_000.0) == seconds


# ── a message whose quick tries are used up ──────────────────────────────────

def test_one_message_in_a_long_outage_is_held_and_sent_when_it_ends(rig):
    sub = rig.webhook()
    _fault(rig, NO_NAME)
    rig.fire(sub)
    rig.run(10 * 60)
    assert sub.stats["consecutive_failures"] == 1, "one message is one failure"
    assert sub.enabled and sub.held == 1
    assert _state(sub).startswith("waiting to try again at ")
    assert "1 message is held" in _state(sub)
    _mend(rig)
    rig.run(8 * 60)                           # tries at 1, 3, 7 and 15 minutes
    assert rig.names() == ["e1"]
    assert rig.sent[0][0] - 1000.0 < 16 * 60
    assert _state(sub) == "working" and sub.stats["fires"] == 1
    warned = rig.rec.at("WARNING", "ERROR")
    assert len(warned) == 1 and "held and will be tried again at" in warned[0], warned
    assert len([m for m in rig.rec.at("INFO") if "getting through again" in m]) == 1


def test_a_held_message_is_never_more_than_a_quarter_of_an_hour_late(rig):
    sub = rig.webhook()
    _fault(rig, 503)
    rig.fire(sub)
    rig.run(20 * 3600)
    late = rig.sent[-1][0]
    waits = [b[0] - a[0] for a, b in zip(rig.sent, rig.sent[1:])]
    assert waits[:7] == [1, 2, 4, 60, 120, 240, 480]
    assert set(waits[7:]) == {HELD_LONGEST_WAIT} and HELD_LONGEST_WAIT == 900
    _mend(rig)
    rig.run(900)
    assert rig.sent[-1][0] - late == 900 and _state(sub) == "working"


def test_new_messages_do_not_stretch_the_wait(rig):
    sub = rig.webhook()
    _fault(rig, 503)
    for i in range(4):
        rig.fire(sub, f"e{i}")
        rig.run(10)
    last = rig.sent[-1][0]
    tried = len(rig.sent)
    rig.run(300)
    assert rig.sent[tried][0] - last == HELD_FIRST_WAIT


def test_a_new_message_brings_the_held_one_forward_in_order(rig):
    sub = rig.webhook()
    _fault(rig, DOWN)
    rig.fire(sub, "first")
    rig.run(20)
    before = len(rig.sent)
    _mend(rig)
    rig.fire(sub, "second")
    rig.run(0)
    assert rig.names()[before:] == ["first", "second"]


def test_later_messages_wait_behind_one_being_tried(rig):
    sub = rig.webhook()
    rig.answers[LEAK] = [503, 200]
    rig.fire(sub, "open")
    rig.fire(sub, "closed")
    rig.run(5)
    assert rig.names() == ["open", "open", "closed"]


def test_a_message_the_receiver_cannot_take_does_not_block_the_rest(rig):
    sub = rig.webhook()
    real = rig._post
    rig.dispatcher._post_pinned = lambda url, ips, headers, body, v: (
        real(url, ips, headers, body, v) if headers["X-Event-Id"] != "bad" else wd.Answer(500))
    for name in ("bad", "good1", "good2"):
        rig.fire(sub, name)
    rig.run(70)                               # its quick tries, and one more a minute later
    assert rig.names() == ["good1", "good2"] and sub.enabled
    rig.run(3 * 24 * 3600)
    assert sub.held == 0 and rig.lines == {}
    assert any("gave up on 1 message" in m for m in rig.rec.at("WARNING"))


def test_a_message_is_signed_afresh_each_time(rig):
    sub = rig.webhook()
    rig.answers[LEAK] = [503, 200]
    rig.fire(sub)
    rig.run(5)
    first, second = (headers for *_, headers, _ in rig.sent)
    assert int(second["X-ClaudeBridge-Timestamp"]) - int(first["X-ClaudeBridge-Timestamp"]) == 1
    assert first["X-ClaudeBridge-Signature"] != second["X-ClaudeBridge-Signature"]
    assert first["X-Event-Id"] == second["X-Event-Id"]


def test_a_day_old_message_is_let_go(rig):
    sub = rig.webhook()
    _fault(rig, NO_NAME)
    rig.fire(sub)
    rig.run(HELD_FOR + HELD_LONGEST_WAIT + 60)
    assert sub.held == 0
    _mend(rig)
    rig.run(HELD_LONGEST_WAIT)
    assert rig.sent == []


# ── the switch-off ───────────────────────────────────────────────────────────

def _switch_off(rig, sub, fault, n=QUARANTINE_AFTER):
    """Five messages at once, and then as long as it takes: a fault that may be
    one message's own counts only for the messages that were tried."""
    _fault(rig, fault)
    for i in range(n):
        rig.fire(sub, f"e{i}")
    for _ in range(60):
        rig.run(60)
        if not sub.enabled:
            return


@pytest.mark.parametrize("fault", [NO_NAME, 429, 503], ids=["no name", "429", "503"])
def test_a_switch_off_by_passing_faults_ends_by_itself(rig, fault):
    sub = rig.webhook()
    _switch_off(rig, sub, fault)
    assert sub.enabled is False and sub.waiting
    errors = rig.rec.at("ERROR")
    assert len(errors) == 1 and "switched off for now" in errors[0]
    tried = len(rig.sent)
    _mend(rig)
    rig.run(8 * 60)
    assert len(rig.sent) == tried and sub.held == QUARANTINE_AFTER
    assert "waiting to try again at " in _state(sub) and "5 messages are held" in _state(sub)
    rig.run(3 * 60)
    assert rig.names()[tried:] == ["e0", "e1", "e2", "e3", "e4"]
    assert sub.enabled and _state(sub) == "working" and sub.stats["switched_off"] is None
    assert len(rig.rec.at("ERROR")) == 1
    assert len([m for m in rig.rec.at("INFO") if "back on" in m]) == 1


def test_the_trials_come_further_apart(rig):
    """Each is the oldest message and, in case the fault is that one's own, one
    more straight after it."""
    sub = rig.webhook()
    _switch_off(rig, sub, 503)
    start, tried = rig.sent[-1][0], len(rig.sent)
    rig.run(12 * 3600)
    waits, last = [], start
    times = [when for when, *_ in rig.sent[tried:]]
    assert max(times.count(t) for t in times) == 2
    for when in sorted(set(times)):
        waits.append(when - last)
        last = when
    assert waits[0] == SWITCHED_OFF_FIRST_WAIT == 600
    assert set(waits[1:]) == {SWITCHED_OFF_LONGEST_WAIT} == {900}
    assert len(rig.rec.at("ERROR")) == 1, "the switch-off is said once, not at every trial"


def test_a_new_message_asks_for_a_trial_and_the_rest_go_before_it(rig):
    """A leak alarm must not wait for the timetable when its receiver is back."""
    sub = rig.webhook()
    _switch_off(rig, sub, 503)
    rig.run(3 * 3600)                          # deep in the long waits
    rig.run(rig.lines[sub.subscription_id].due - rig.clock.now + 1)      # just after a trial
    rig.run(120)
    _mend(rig)
    tried = len(rig.sent)
    rig.fire(sub, "leak")
    rig.run(1)
    assert rig.names()[tried:] == ["e0", "e1", "e2", "e3", "e4", "leak"]
    assert sub.enabled and sub.held == 0 and _state(sub) == "working"


def test_new_messages_ask_for_a_trial_once_a_minute_at_most(rig):
    sub = rig.webhook()
    _switch_off(rig, sub, DOWN)
    tried, last = len(rig.sent), rig.sent[-1][0]
    for i in range(300):                       # one every two seconds for ten minutes
        rig.fire(sub, f"n{i}")
        rig.run(2)
    times = sorted({when for when, *_ in rig.sent[tried:]})
    assert 8 <= len(times) <= 10
    assert min(b - a for a, b in zip([last, *times], times)) >= TRIALS_APART == 60


def test_a_trial_the_receiver_may_have_acted_on_is_not_hurried_as_much(rig):
    """A message with few tries left must not lose them all in some minutes."""
    sub = rig.webhook()
    _switch_off(rig, sub, SILENT)
    tried = len(rig.sent)
    for i in range(20):
        rig.fire(sub, f"n{i}")
        rig.run(30)
    times = sorted({when for when, *_ in rig.sent[tried:]})
    assert 2 <= len(times) <= 5
    assert min(b - a for a, b in zip(times, times[1:])) >= 150      # a quarter of ten minutes


@pytest.mark.parametrize("fault", [404, EgressDenied("address is private")], ids=["404", "blocked"])
def test_a_switch_off_by_refusals_stays_until_a_person_clears_it(rig, fault):
    sub = rig.webhook(entity_id=1)
    _switch_off(rig, sub, fault)
    assert sub.enabled is False and not sub.waiting
    assert not rig.manager.watches("device", 1)
    _mend(rig)
    tried = len(rig.sent)
    rig.fire(sub, "later")
    rig.run(7 * 24 * 3600)
    assert len(rig.sent) == tried
    assert _state(sub).startswith("switched off after 5 failed messages in a row")
    assert "Re-enable Quarantined Event Webhooks" in _state(sub)
    assert len(rig.rec.at("ERROR")) == 1
    assert rig.manager.reenable_quarantined() == [sub.subscription_id]
    rig.fire(sub, "after")
    rig.run(0)
    assert rig.names()[tried:] == ["after"]


def test_a_refused_trial_makes_the_switch_off_stay(rig):
    sub = rig.webhook()
    _switch_off(rig, sub, 503)
    rig.answers[LEAK] = 403
    tried = len(rig.sent)
    rig.run(24 * 3600)
    assert len(rig.sent) == tried + 1 and not sub.waiting and sub.held == 0
    assert "4 message(s) waiting behind it" in rig.rec.at("ERROR")[-1]
    assert "switched off after" in _state(sub)


def test_a_message_the_receiver_cannot_take_does_not_keep_the_webhook_off(rig):
    sub = rig.webhook()
    _switch_off(rig, sub, 503)
    _mend(rig)
    real = rig._post
    rig.dispatcher._post_pinned = lambda url, ips, headers, body, v: (
        real(url, ips, headers, body, v) if headers["X-Event-Id"] != "e0" else wd.Answer(500))
    tried = len(rig.sent)
    rig.run(10 * 60)                          # e0 is the trial, and then e1
    assert rig.names()[tried:] == ["e1", "e2", "e3", "e4"] and sub.enabled


def test_the_menu_sends_what_is_held_at_once(rig):
    sub = rig.webhook()
    _switch_off(rig, sub, 503)
    _mend(rig)
    tried = len(rig.sent)
    assert rig.manager.reenable_quarantined() == [sub.subscription_id]
    rig.run(0)
    assert rig.names()[tried:] == ["e0", "e1", "e2", "e3", "e4"]


def test_a_waiting_webhook_still_watches_and_keeps_its_dwell(rig):
    sub = rig.webhook(entity_id=1, conditions={"onState": True}, duration_seconds=600)
    dry, wet = ({"id": 1, "name": "Hall", "onState": on, "states": {}} for on in (False, True))
    rig.manager.evaluate_device_change(dry, wet)
    _switch_off(rig, sub, NO_NAME)
    assert rig.manager.watches("device", 1)
    assert rig.manager._dwell.pending() == 1
    # It runs out while the webhook waits.
    assert rig.manager._dwell.run_due(time.monotonic() + 601) == 1
    rig.run(0)
    assert sub.held == QUARANTINE_AFTER + 1
    quick = rig.webhook(entity_id=1, conditions={"onState": True})
    quick.enabled, quick.stats["switched_off"] = False, "passing"
    assert [s for s, _ in rig.manager.evaluate_device_change(dry, wet)] == [quick]


def test_only_the_newest_are_held_and_the_log_counts_the_rest(rig):
    sub = rig.webhook()
    _fault(rig, NO_NAME)
    for i in range(HELD_AT_MOST + 15):
        rig.fire(sub, f"e{i}")
    rig.run(1800)
    assert sub.waiting and sub.held == HELD_AT_MOST
    assert any("15 dropped" in m and "newest" in m for m in rig.rec.at("WARNING"))
    _mend(rig)
    rig.run(3600)
    assert rig.names()[-1] == f"e{HELD_AT_MOST + 14}"
    assert len(set(rig.names())) == HELD_AT_MOST


def test_a_deleted_webhook_sends_nothing_more(rig):
    sub = rig.webhook(entity_id=1)
    _switch_off(rig, sub, 503)
    _mend(rig)
    tried = len(rig.sent)
    rig.manager.delete(sub.subscription_id)
    rig.run(24 * 3600)
    assert len(rig.sent) == tried and rig.lines == {}


def test_a_waiting_webhook_whose_device_is_deleted_goes_off_for_good(rig):
    sub = rig.webhook(entity_id=1)
    _switch_off(rig, sub, 503)
    assert rig.manager.entity_deleted("device", 1) == [sub.subscription_id]
    assert "no longer exists" in _state(sub) and not sub.listening
    assert rig.manager.reenable_quarantined() == []
    _mend(rig)
    tried = len(rig.sent)
    rig.run(24 * 3600)
    assert len(rig.sent) == tried


def test_a_restart_tries_the_next_message_straight_away(rig):
    sub = rig.webhook()
    _switch_off(rig, sub, 503)
    again = Subscription.from_dict(sub.to_dict(include_secrets=True))
    assert again.waiting and again.retry_at is None
    assert "waiting for the next message" in again.to_dict()["state"]
    rig.lines.clear()
    _mend(rig)
    tried = len(rig.sent)
    rig.fire(again, "new")
    rig.run(0)
    assert rig.names()[tried:] == ["new"] and again.enabled


def test_one_switched_off_by_an_older_version_stays_off():
    record = Subscription(webhook_url="https://x", entity_type="device").to_dict(include_secrets=True)
    record["enabled"] = False
    record["stats"] = {"consecutive_failures": 5, "last_error": "receiver 500"}
    old = Subscription.from_dict(record)
    assert old.quarantined and not old.waiting and not old.listening
    assert "Re-enable Quarantined" in old.state_line()


def test_a_body_that_cannot_be_checked_is_held_and_not_blamed_on_the_receiver(rig):
    ready = []

    def redact(payload):
        if not ready:
            raise RuntimeError("secret values not available")
        return payload
    rig.dispatcher._redact = redact
    sub = rig.webhook()
    rig.fire(sub)
    rig.run(30)
    assert rig.sent == [] and sub.stats["consecutive_failures"] == 0 and sub.held == 1
    ready.append(1)
    rig.run(60)
    assert rig.names() == ["e1"]


# ── one slow receiver and the others ─────────────────────────────────────────

def test_a_receiver_that_never_answers_costs_the_others_one_attempt(monkeypatch):
    rig = Rig(monkeypatch)
    slow, leak = rig.webhook(OTHER), rig.webhook(LEAK)
    real = rig._post

    def _post(url, *a):
        if OTHER in url:
            rig.sent.append((rig.clock.now, OTHER, "x", {}, b""))
            rig.clock.now += 10.0
            raise socket.timeout("timed out")
        return real(url, *a)
    rig.dispatcher._post_pinned = _post
    for i in range(30):
        rig.fire(slow, f"s{i}")
    rig.turn()                                # the slow one is being tried ...
    asked = rig.clock.now
    rig.fire(leak, "leak")                    # ... when the leak happens
    rig.run(0)
    at = [t for t, host, *_ in rig.sent if host == LEAK]
    assert at and at[0] - asked <= 10.0


def test_a_later_message_does_not_wait_for_another_webhooks_retries(rig):
    down, leak = rig.webhook(OTHER), rig.webhook(LEAK)
    _fault(rig, 503, OTHER)
    rig.fire(down, "d")
    rig.run(0)
    rig.fire(leak, "leak")
    rig.run(0)
    assert rig.names(LEAK) == ["leak"] and rig.clock.now == 1000.0


def test_the_worker_wakes_for_the_next_due_message(rig):
    sub = rig.webhook()
    assert rig.dispatcher._idle_seconds(rig.lines) == 1.0
    rig.dispatcher._retry_base = 0.25
    _fault(rig, 503)
    rig.fire(sub)
    rig.turn()
    assert rig.dispatcher._idle_seconds(rig.lines) == pytest.approx(0.25)


def test_messages_in_the_lines_count_towards_the_limit(monkeypatch):
    rig = Rig(monkeypatch, max_queue=5)
    sub = rig.webhook()
    rig.dispatcher._waiting = 4
    rig.fire(sub, "a")
    rig.fire(sub, "b")
    assert rig.dispatcher._queue.qsize() == 1 and rig.dispatcher._dropped == 1


def test_stopping_says_what_was_not_sent(rig):
    sub = rig.webhook()
    _switch_off(rig, sub, 503)
    rig.dispatcher._abandon(rig.lines)
    assert any("5 webhook message(s)" in m for m in rig.rec.at("WARNING"))
    assert sub.held == 0 and sub.retry_at is None


# ── the status is the answer ─────────────────────────────────────────────────

class _Socket:
    """A receiver as a list of (seconds before it comes, bytes or exception)."""

    def __init__(self, clock, *script):
        self.clock, self.script = clock, list(script)
        self.timeout = None
        self.closed = False

    def settimeout(self, seconds):
        self.timeout = seconds

    def sendall(self, data):
        pass

    def recv_into(self, buffer):
        if not self.script:
            return 0
        delay, what = self.script[0]
        if delay > self.timeout:
            self.clock.now += self.timeout
            self.script[0] = (delay - self.timeout, what)
            raise socket.timeout("timed out")
        self.clock.now += delay
        self.script.pop(0)
        if isinstance(what, BaseException):
            raise what
        buffer[:len(what)] = what
        return len(what)

    def close(self):
        self.closed = True


def _post_to(monkeypatch, *script):
    rig = Rig(monkeypatch)
    sock = _Socket(rig.clock, *script)
    monkeypatch.setattr(wd.socket, "create_connection", lambda *a, **k: sock)
    started = rig.clock.now
    try:
        return wd.WebhookDispatcher._post_pinned(
            rig.dispatcher, "http://leak.example/h", ["192.0.2.1"], {}, b"{}", True)
    finally:
        rig.took = rig.clock.now - started
        assert sock.closed
        _post_to.took = rig.took


HEAD = b"HTTP/1.1 200 OK\r\n"


@pytest.mark.parametrize("rest", [
    [(0, HEAD + b"\r\n"), (3600, b"late")],                                 # held open
    [(0, HEAD + b"\r\n"), (0, ConnectionResetError(54, "reset"))],          # reset
    [(0, HEAD + b"Content-Length: 50\r\n\r\nshort")],                       # cut short
    [(0, HEAD + b"Transfer-Encoding: chunked\r\n\r\nzz\r\n")],              # nonsense
    [(0, HEAD + b"\r\n")] + [(0.3, b"x")] * 500,                            # a dribble
], ids=["held open", "reset", "cut short", "bad chunk", "dribble"])
def test_a_slow_or_broken_body_does_not_change_the_answer(monkeypatch, rest):
    assert _post_to(monkeypatch, *rest).status == 200
    assert _post_to.took <= 1.3


def test_headers_that_dribble_in_are_cut_off_at_the_deadline(monkeypatch):
    drip = [(3.0, bytes([b])) for b in HEAD + b"X-Slow: " + b"y" * 500]
    with pytest.raises(socket.timeout):
        _post_to(monkeypatch, *drip)
    assert _post_to.took <= 10.0


def test_the_retry_after_header_is_read(monkeypatch):
    answer = _post_to(monkeypatch, (0, b"HTTP/1.1 429 Slow\r\nRetry-After: 12\r\n"
                                       b"Content-Length: 0\r\n\r\n"))
    assert answer == wd.Answer(429, "12")


# ── the lookup, and creating a webhook ───────────────────────────────────────

def _lookup(monkeypatch, result):
    def _get(*a, **k):
        if isinstance(result, BaseException):
            raise result
        return result
    monkeypatch.setattr(egress_guard.socket, "getaddrinfo", _get)


@pytest.mark.parametrize("result", [socket.gaierror(8, "nodename nor servname provided"),
                                    OSError(24, "Too many open files"), []])
def test_a_failed_lookup_is_told_apart_from_a_blocked_address(monkeypatch, result):
    allow = Allowlist.from_entries(["hooks.example"])
    _lookup(monkeypatch, result)
    with pytest.raises(EgressUnresolved):
        vet_url("https://hooks.example/h", allow)
    _lookup(monkeypatch, [(2, 1, 6, "", ("10.0.0.5", 443))])
    with pytest.raises(EgressDenied) as caught:
        vet_url("https://hooks.example/h", allow)
    assert not isinstance(caught.value, EgressUnresolved)


def test_a_lookup_that_does_not_come_back_is_a_passing_fault(monkeypatch):
    import threading
    let_go = threading.Event()
    monkeypatch.setattr(egress_guard.socket, "getaddrinfo", lambda *a, **k: let_go.wait(5) and [])
    try:
        with pytest.raises(EgressUnresolved):
            egress_guard._resolve_with_deadline("hooks.example", 443, timeout=0.01)
    finally:
        let_go.set()


def _create(rig, monkeypatch, **kw):
    handler = WebhookHandler(rig.manager, lambda: Allowlist.from_entries(["hooks.example"]),
                             enabled_provider=lambda: True)
    args = {"webhook_url": "https://hooks.example/h", "entity_type": "device",
            "conditions": {"onState": True}, **kw}
    return handler.create_subscription(**args)


def test_creating_a_webhook_still_refuses_a_name_it_cannot_look_up(rig, monkeypatch):
    _lookup(monkeypatch, socket.gaierror(8, "nodename nor servname provided"))
    reply = _create(rig, monkeypatch)
    assert reply["success"] is False and "did not resolve" in reply["error"]
    assert rig.manager.count() == 0


@pytest.mark.parametrize("block", ["pluginProps", "ownerProps", "globalProps", "sharedProps"])
def test_a_plugins_settings_cannot_be_a_condition(rig, monkeypatch, block):
    _lookup(monkeypatch, [(2, 1, 6, "", ("8.8.8.8", 443))])
    reply = _create(rig, monkeypatch, conditions={block: {"ne": ""}})
    assert reply["success"] is False and block in reply["error"]


# ── what a person reads ──────────────────────────────────────────────────────

def test_the_list_gives_the_time_of_the_next_try(rig):
    sub = rig.webhook()
    _switch_off(rig, sub, 503)
    wait = 600 - (rig.clock.now - rig.sent[-1][0])
    listed = WebhookHandler(rig.manager, lambda: None).list_subscriptions()["subscriptions"][0]
    assert listed["state"].startswith(f"waiting to try again at {_hhmm(rig, wait)}")
    assert _hhmm(rig, wait) in rig.rec.at("ERROR")[0]
    assert "retry_at" not in sub.to_dict(include_secrets=True)      # memory only


def test_the_menu_prints_each_state(rig, monkeypatch):
    import sys
    from types import SimpleNamespace
    from conftest import load_plugin_module
    mod = load_plugin_module()
    p = object.__new__(mod.Plugin)
    p.webhook_manager, p.webhooks_enabled = rig.manager, True
    logged = []
    monkeypatch.setattr(sys.modules["indigo"], "server",
                        SimpleNamespace(log=lambda text, **k: logged.append(text)))
    rig.webhook(conditions={"any_change": True})
    rig.webhook()                       # with nothing to match, it can never fire
    bad = rig.webhook(OTHER)
    _fault(rig, 404, OTHER)
    for i in range(5):
        rig.fire(bad, f"b{i}")
    rig.run(0)
    p.list_webhooks_menu()
    text = "\n".join(logged)
    assert "      working" in text and "switched off after 5 failed messages" in text
    assert text.count("      working") == 1 and "cannot fire" in text


def test_a_switched_off_webhook_with_unreadable_settings_says_so():
    corrupt = Subscription.from_dict({"webhook_url": "https://x", "entity_type": "device",
                                      "entity_id": "not-a-number"})
    assert "could not be read" in corrupt.state_line() and not corrupt.listening
    assert HELD_FIRST_WAIT < SWITCHED_OFF_FIRST_WAIT


# ── the finer points of whose turn it is ─────────────────────────────────────

def test_a_busy_slow_webhook_takes_turns_with_the_others(monkeypatch):
    rig = Rig(monkeypatch, attempt_takes=9.0)
    busy, leak = rig.webhook(OTHER), rig.webhook(LEAK)
    for i in range(10):
        rig.fire(busy, f"b{i}")
    rig.turn()
    for i in range(3):
        rig.fire(leak, f"leak{i}")
    rig.run(0)
    order = [host for _, host, *_ in rig.sent]
    assert order[:7] == [OTHER, LEAK, OTHER, LEAK, OTHER, LEAK, OTHER]


def test_a_trial_by_a_new_message_is_still_one_attempt(rig):
    sub = rig.webhook()
    _switch_off(rig, sub, 503)
    again = Subscription.from_dict(sub.to_dict(include_secrets=True))
    rig.lines.clear()                         # as after a plugin restart
    tried = len(rig.sent)
    rig.fire(again, "new")
    rig.run(300)
    assert len(rig.sent) == tried + 1 and again.held == 1


def test_trying_again_uses_one_place_in_the_rate_cap(monkeypatch):
    rig = Rig(monkeypatch, per_minute=2)
    sub = rig.webhook()
    rig.answers[LEAK] = [503, 503, 503, 200]
    rig.fire(sub, "first")
    rig.fire(sub, "second")
    rig.run(10)
    assert rig.names() == ["first"] * 4 + ["second"]
    assert sub.stats["successful_fires"] == 2


def test_one_bad_message_among_held_ones_does_not_hold_up_the_rest(rig):
    sub = rig.webhook()
    _fault(rig, 503)
    for name in ("good0", "bad", "good1"):
        rig.fire(sub, name)
    rig.run(30)
    _mend(rig)
    real = rig._post
    rig.dispatcher._post_pinned = lambda url, ips, headers, body, v: (
        real(url, ips, headers, body, v) if headers["X-Event-Id"] != "bad" else wd.Answer(500))
    tried = len(rig.sent)
    rig.run(130)
    assert rig.names()[tried:] == ["good0", "good1"]


def test_a_new_message_does_not_cut_short_what_the_receiver_asked_for(rig):
    sub = rig.webhook()
    rig.answers[LEAK] = [wd.Answer(429, "20"), 200]
    rig.fire(sub, "a")
    rig.run(5)
    rig.fire(sub, "b")
    rig.run(30)
    assert rig.times() == [0.0, 20.0, 20.0] and rig.names() == ["a", "a", "b"]


def test_a_message_that_always_fails_is_given_up_on_a_busy_webhook(rig):
    sub = rig.webhook()
    real = rig._post
    rig.dispatcher._post_pinned = lambda url, ips, headers, body, v: (
        real(url, ips, headers, body, v) if headers["X-Event-Id"] != "bad" else wd.Answer(500))
    rig.fire(sub, "bad")
    for i in range(130):
        rig.fire(sub, f"g{i}")
        rig.run(10)
    assert len(rig.names()) == 130 and sub.enabled and sub.held == 0
    assert any("gave up on 1 message" in m for m in rig.rec.at("WARNING"))


# ── whether the message can have arrived ─────────────────────────────────────

def _secure(monkeypatch, handshake):
    """A post over https with this handshake; returns (result, the sockets)."""
    rig = Rig(monkeypatch)
    raw = _Socket(rig.clock)
    raw.wrapped = _Socket(rig.clock, (0, b"HTTP/1.1 200 OK\r\nContent-Length: 0\r\n\r\n"))

    class Context:
        def wrap_socket(self, sock, server_hostname):
            handshake(rig, sock)
            return raw.wrapped
    monkeypatch.setattr(wd.ssl, "create_default_context", Context)
    monkeypatch.setattr(wd.socket, "create_connection", lambda *a, **k: raw)
    try:
        result = wd.WebhookDispatcher._post_pinned(
            rig.dispatcher, "https://leak.example/h", ["192.0.2.1"], {}, b"{}", True)
    except Exception as e:
        result = e
    return result, raw


def test_a_handshake_has_only_the_time_that_is_left(monkeypatch):
    seen = []
    result, raw = _secure(monkeypatch, lambda rig, sock: seen.append(sock.timeout))
    assert result.status == 200 and raw.wrapped.closed
    assert seen[0] is not None and 0 < seen[0] <= 10


@pytest.mark.parametrize("error", [ssl.SSLCertVerificationError(1, "certificate has expired"),
                                   ssl.SSLError(1, "wrong version number"),
                                   socket.timeout("timed out"), ConnectionResetError(54, "reset")],
                         ids=["certificate", "tls", "timeout", "reset"])
def test_a_failed_handshake_means_nothing_was_sent(monkeypatch, error):
    def _fails(rig, sock):
        raise error
    result, raw = _secure(monkeypatch, _fails)
    assert isinstance(result, wd.NotSent) and raw.closed


def test_a_message_cut_off_on_its_way_was_not_sent(monkeypatch):
    def _cut(self, data):
        raise BrokenPipeError(32, "broken pipe")
    monkeypatch.setattr(_Socket, "sendall", _cut)
    with pytest.raises(wd.NotSent):
        _post_to(monkeypatch)


@pytest.mark.parametrize("script", [
    [(3600, b"late")], [(0, ConnectionResetError(54, "reset"))], [], [(0, b"nonsense\r\n\r\n")]],
    ids=["silent", "reset", "hung up", "not http"])
def test_a_message_that_went_and_was_not_answered_may_have_been_acted_on(monkeypatch, script):
    with pytest.raises(Exception) as caught:
        _post_to(monkeypatch, *script)
    assert not isinstance(caught.value, wd.NotSent)


@pytest.mark.parametrize("head", [b"HTTP/1.1 200 OK\r\nConnection: close\r\n\r\n",
                                  b"HTTP/1.0 200 OK\r\n\r\n"], ids=["close", "1.0"])
def test_a_receiver_that_closes_afterwards_is_not_cut_off(monkeypatch, head):
    rests = [(0, head), (0.2, b"half"), (0.2, b"other half")]
    seen = []
    real = _Socket.recv_into

    def _recv(self, buffer):
        seen.append(self.closed)
        return real(self, buffer)
    monkeypatch.setattr(_Socket, "recv_into", _recv)
    assert _post_to(monkeypatch, *rests).status == 200
    assert _post_to.took == pytest.approx(0.4) and not any(seen)
