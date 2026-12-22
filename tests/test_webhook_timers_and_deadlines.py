#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_webhook_timers_and_deadlines.py
# Description: One thread for every dwell; a rate cap the clock on the wall
#              cannot jam; a send that looks at the time left as it goes; and
#              a webhook that says when none of its messages can be sent.
# Author:      CliveS & Claude Opus 5.6
# Date:        22-12-2026
# Version:     1.0

import threading

import pytest

from mcp_server.webhooks import webhook_dispatcher as wd
from mcp_server.webhooks.dwell_timer import DwellTimerQueue
from mcp_server.webhooks.subscription_model import Subscription
from webhook_rig import Clock, Rig


def _sub():
    return Subscription(webhook_url="https://8.8.8.8/h", entity_type="device")


def _dwell_threads():
    return [t for t in threading.enumerate() if t.name == "webhook-dwell"]


def test_five_hundred_dwells_need_one_thread_and_leave_none():
    others = set(_dwell_threads())
    before = threading.active_count()
    dwell, sub = DwellTimerQueue(lambda s, e: None), _sub()
    for eid in range(500):
        dwell.start(sub, "e", 600, eid)
    assert dwell.pending() == 500 and threading.active_count() <= before + 1
    dwell.cancel_all()
    ours = set(_dwell_threads()) - others
    for t in ours:
        t.join(5)
    assert dwell.pending() == 0 and not any(t.is_alive() for t in ours)


def test_the_thread_calls_back_and_starts_again_for_the_next():
    got, arrived = [], threading.Event()

    def back(sub, event):
        got.append(event)
        arrived.set()
        if event == "bad":
            raise RuntimeError("contained")
    dwell, sub = DwellTimerQueue(back), _sub()
    dwell.start(sub, "late", 600, 1)
    waiting = threading.Event()
    while not dwell._changed._waiters:        # until the thread is asleep over that one
        waiting.wait(0.005)
    dwell.start(sub, "bad", 0.01, 2)          # due before the one it is waiting for
    assert arrived.wait(5)
    dwell.cancel(sub.subscription_id, 1)
    if dwell._thread:
        dwell._thread.join(5)
    arrived.clear()
    dwell.start(sub, "again", 0.01, 3)
    assert arrived.wait(5) and got == ["bad", "again"]


def test_dwells_run_out_in_order_and_a_reverted_one_does_not(monkeypatch):
    clock, got = Clock(), []
    dwell, sub, other = DwellTimerQueue(lambda s, e: got.append(e), clock=clock), _sub(), _sub()
    dwell._thread = threading.current_thread()                  # no thread: the test is it
    dwell.start(sub, "b", 20, 2)
    dwell.start(sub, "a", 10, 1)
    dwell.start(sub, "a again", 10, 1)                          # already counting
    dwell.start(other, "c", 5, 1)
    dwell.start(sub, "d", 5, 4)
    dwell.cancel(sub.subscription_id, 4)
    dwell.cancel_subscription(other.subscription_id)
    clock.now += 9
    assert dwell.run_due() == 0
    dwell.start(sub, "d2", 5, 4)
    clock.now += 100
    assert dwell.run_due() == 3 and got == ["a", "d2", "b"] and dwell.pending() == 0


def test_a_dwell_that_starts_again_counts_from_then():
    clock, got = Clock(), []
    dwell, sub = DwellTimerQueue(lambda s, e: got.append(e), clock=clock), _sub()
    dwell._thread = threading.current_thread()
    dwell.start(sub, "kept", 600, 9)
    dwell.start(sub, "first", 10, 1)
    clock.now += 8
    dwell.cancel(sub.subscription_id, 1)
    dwell.start(sub, "second", 10, 1)
    clock.now += 5
    assert dwell.run_due() == 0
    clock.now += 5
    assert dwell.run_due() == 1 and got == ["second"]


def test_a_thread_that_will_not_start_loses_no_dwell(monkeypatch, caplog):
    real, tries = threading.Thread.start, []

    def start(thread):
        if thread.name == "webhook-dwell":
            tries.append(thread)
            if len(tries) == 1:
                raise RuntimeError("can't start new thread")
        real(thread)
    monkeypatch.setattr(threading.Thread, "start", start)
    got, all_in = [], threading.Event()

    def back(sub, event):
        got.append(event)
        if len(got) == 3:
            all_in.set()
    dwell, sub = DwellTimerQueue(back), _sub()
    dwell.start(sub, "a", 0.01, 1)                 # must not stop the other webhooks
    assert "could not be started" in caplog.text and dwell.pending() == 1
    dwell.start(sub, "b", 0.02, 2)
    dwell.start(sub, "c", 0.03, 3)
    assert all_in.wait(5) and sorted(got) == ["a", "b", "c"]


def test_a_door_that_opens_and_shuts_all_day_leaves_little_behind():
    dwell, sub = DwellTimerQueue(lambda s, e: None, clock=Clock()), _sub()
    dwell._thread = threading.current_thread()
    dwell.start(sub, "kept", 600, 0)
    for _ in range(5000):
        dwell.start(sub, "e", 600, 1)
        dwell.cancel(sub.subscription_id, 1)
    assert dwell.pending() == 1 and len(dwell._heap) < 100


# ── the rate cap ─────────────────────────────────────────────────────────────

def test_putting_the_clock_back_does_not_jam_the_rate_cap(monkeypatch):
    rig = Rig(monkeypatch, per_minute=2)
    sub = rig.webhook()
    for name in ("a", "b"):
        rig.fire(sub, name)
    rig.run(0)
    rig.WALL -= 7200                                            # two hours back
    rig.run(61)
    rig.fire(sub, "c")
    rig.run(0)
    assert rig.names() == ["a", "b", "c"]


def test_the_wait_for_room_goes_by_the_same_clock_as_the_cap(monkeypatch):
    rig = Rig(monkeypatch, per_minute=2)
    sub = rig.webhook()
    for name in ("a", "b"):
        rig.fire(sub, name)
    rig.run(0)
    rig.clock.now += 10
    assert rig.dispatcher._rate_room_in() == 50


# ── the deadline ─────────────────────────────────────────────────────────────

def test_the_time_left_is_looked_at_all_through_a_long_send():
    class Slow:
        timeouts, got = [], b""

        def settimeout(self, value):
            self.timeouts.append(value)

        def sendall(self, piece):
            self.got += bytes(piece)
            clock.now += 3

    clock, sock = Clock(0.0), Slow()

    def left():
        if clock.now >= 10:
            raise TimeoutError("late")
        return 10 - clock.now
    body = bytes(range(256)) * 256                              # four records
    wd._TimedSocket(sock, left).sendall(body)
    assert sock.got == body and sock.timeouts == [10, 7, 4, 1]
    clock.now = 0
    with pytest.raises(TimeoutError):
        wd._TimedSocket(Slow(), left).sendall(body * 2)


# ── none of them can be sent ─────────────────────────────────────────────────

def test_a_webhook_whose_messages_are_all_too_large_says_so(monkeypatch):
    rig = Rig(monkeypatch)
    sub = rig.webhook(max_body_bytes=10)
    rig.fire(sub, "a")
    rig.run(0)
    assert sub.to_dict()["state"].startswith("working, but the last message was not sent")
    rig.fire(sub, "b")
    rig.run(0)
    state = sub.to_dict()["state"]
    assert "none of the last 2 messages could be sent" in state and "max_body_bytes" in state
    assert sub.enabled
    sub.max_body_bytes = 65536
    rig.fire(sub, "c")
    rig.run(0)
    assert sub.to_dict()["state"] == "working"


def _too_large_twice(monkeypatch):
    rig = Rig(monkeypatch)
    sub = rig.webhook(max_body_bytes=10)
    for name in ("a", "b"):
        rig.fire(sub, name)
    rig.run(0)
    assert "not sending" in sub.to_dict()["state"]
    return rig, sub


def test_a_refusal_after_large_ones_is_given_as_the_refusal(monkeypatch):
    rig, sub = _too_large_twice(monkeypatch)
    sub.max_body_bytes = 65536
    rig.answers["leak.example"] = 404
    rig.fire(sub, "c")
    rig.run(0)
    assert sub.to_dict()["state"].startswith("working, but the last message did not get through")
    assert "404" in sub.to_dict()["state"]
    sub.max_body_bytes = 10
    rig.fire(sub, "d")
    rig.run(0)
    assert sub.stats["unsendable_in_a_row"] == 1            # counted from the start again


@pytest.mark.parametrize("note", [
    lambda sub: sub.record_dropped("the rate cap is reached"),
    lambda sub: sub.record_retry_failed("the rate cap is reached")])
def test_no_other_fault_is_given_as_the_reason_for_large_ones(monkeypatch, note):
    _, sub = _too_large_twice(monkeypatch)
    note(sub)
    state = sub.to_dict()["state"]
    assert "none of the last" not in state and "the rate cap is reached" in state
