#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_webhook_order.py
# Description: The order webhook messages arrive in after an outage, how often
#              one message may be repeated, that a deleted webhook stays deleted
#              whatever is on the wire, and that a fault of one message or of
#              the plugin costs no other message. All on a clock the test moves.
# Author:      CliveS & Claude Opus 5.6
# Date:        22-12-2026
# Version:     1.0

import http.client
import queue

import pytest

from mcp_server.security.egress_guard import EgressUnresolved
from mcp_server.webhooks import webhook_dispatcher as wd
from mcp_server.webhooks.subscription_model import QUARANTINE_AFTER, Subscription
from webhook_rig import DOWN, SILENT, Rig

LEAK, OTHER = "leak.example", "other.example"
NO_NAME = EgressUnresolved("host 'leak.example' did not resolve")
OUTAGES = [DOWN, SILENT, 429, 500, 502, 503]
IDS = ["unreachable", "silent", "429", "500", "502", "503"]


@pytest.fixture
def rig(monkeypatch):
    return Rig(monkeypatch)


def _taken(rig, host=LEAK):
    return [name for h, name in rig.taken if h == host]


def _fire_all(rig, sub, names, apart=0.0):
    for name in names:
        rig.fire(sub, name)
        rig.run(apart)


def _cannot_take(rig, *bad, answer=500):
    """A receiver that takes every message but these."""
    real = rig._post

    def _post(url, ips, headers, body, verify):
        if headers["X-Event-Id"] not in bad:
            return real(url, ips, headers, body, verify)
        rig.sent.append((rig.clock.now, LEAK, headers["X-Event-Id"], headers, body))
        if isinstance(answer, BaseException):
            raise answer
        return wd.Answer(answer)
    rig.dispatcher._post_pinned = _post


# ── the order after an outage ────────────────────────────────────────────────

@pytest.mark.parametrize("fault", OUTAGES, ids=IDS)
@pytest.mark.parametrize("apart", [0, 5, 120, 300])
@pytest.mark.parametrize("count", [2, 4, 9])
def test_messages_of_one_outage_arrive_in_the_order_they_happened(rig, fault, apart, count):
    """The last word a receiver hears must be the last thing that happened,
    whether the webhook was still on or already switched off for now. Only an
    outage of a quarter of an hour or more, of the kind where each message may
    have been acted on, may cost the oldest ones."""
    sub = rig.webhook()
    rig.answers[LEAK] = fault
    names = [f"m{i}" for i in range(count)]
    _fire_all(rig, sub, names, apart)
    rig.answers.clear()
    rig.run(4 * 3600)
    taken = _taken(rig)
    assert taken == names[len(names) - len(taken):] and taken[-1] == names[-1]
    if fault not in (500, SILENT) or count * apart < 900:
        assert taken == names
    assert sub.enabled and sub.held == 0 and sub.to_dict()["state"] == "working"


@pytest.mark.parametrize("back_after", [1, 8, 30, 70, 200, 900, 3000, 9000])
@pytest.mark.parametrize("fault", [DOWN, NO_NAME, 503], ids=["unreachable", "no name", "503"])
def test_the_order_holds_whenever_the_receiver_comes_back(rig, fault, back_after):
    sub = rig.webhook()
    table = rig.lookups if fault is NO_NAME else rig.answers
    table[LEAK] = fault
    _fire_all(rig, sub, ["open", "closed"], 0.5)
    rig.run(back_after)
    table.clear()
    _fire_all(rig, sub, ["open again", "closed again"], 0.5)
    rig.run(4 * 3600)
    assert _taken(rig) == ["open", "closed", "open again", "closed again"]


def test_a_new_message_does_not_overtake_one_that_has_had_its_quick_tries(rig):
    sub = rig.webhook()
    rig.answers[LEAK] = [503, 503, 503, 503, 200]
    rig.fire(sub, "dry")
    rig.run(5)
    rig.fire(sub, "WET")
    rig.run(120)
    assert _taken(rig) == ["dry", "WET"]


def test_a_new_message_does_not_wait_when_the_receiver_is_back(rig):
    sub = rig.webhook()
    rig.answers[LEAK] = DOWN
    rig.fire(sub, "dry")
    rig.run(20)
    rig.answers.clear()
    rig.fire(sub, "WET")
    rig.run(0)
    assert _taken(rig) == ["dry", "WET"]


# ── a message the receiver cannot take ───────────────────────────────────────

@pytest.mark.parametrize("answer", [500, 503, SILENT], ids=["500", "503", "silent"])
def test_it_is_stepped_past_after_one_more_failure_and_only_then(rig, answer):
    sub = rig.webhook()
    _cannot_take(rig, "bad", answer=answer)
    _fire_all(rig, sub, ["bad", "good1", "good2"])
    rig.run(50)
    assert _taken(rig) == [], "it has had only its quick tries"
    rig.run(30)
    assert _taken(rig) == ["good1", "good2"]
    started = rig.clock.now
    rig.fire(sub, "good3")                    # and from now on it holds up nobody
    rig.run(0)
    assert _taken(rig)[-1] == "good3" and rig.clock.now == started and sub.enabled


def test_two_of_them_do_not_block_the_rest_either(rig):
    sub = rig.webhook()
    _cannot_take(rig, "bad1", "bad2")
    _fire_all(rig, sub, ["bad1", "bad2", "good1", "good2"])
    rig.run(20 * 60)
    assert _taken(rig) == ["good1", "good2"] and sub.enabled
    rig.run(24 * 3600)
    assert sub.held == 0 and rig.lines == {}


def test_a_message_tried_only_behind_another_gets_its_own_quick_tries(rig):
    sub = rig.webhook()
    rig.answers[LEAK] = DOWN
    _fire_all(rig, sub, ["m0", "m1", "m2"])
    rig.run(30)
    rig.answers[LEAK] = [200, 500, 200]       # a receiver still finding its feet
    rig.run(60)
    assert _taken(rig) == ["m0", "m1", "m2"]


# ── how often one message may be repeated ────────────────────────────────────

@pytest.mark.parametrize("fault", [SILENT, 500, 504, http.client.RemoteDisconnected("gone")],
                         ids=["silent", "500", "504", "hung up"])
def test_a_receiver_that_may_have_acted_gets_it_eight_times_at_most(rig, fault):
    sub = rig.webhook()
    rig.answers[LEAK] = fault
    rig.fire(sub)
    rig.run(26 * 3600)
    assert rig.times() == [0, 1, 3, 7, 67, 307, 1267, 3667]
    assert sub.held == 0 and sub.enabled
    given_up = [m for m in rig.rec.at("WARNING") if "gave up on" in m]
    assert len(given_up) == 1 and "may have acted on it" in given_up[0]
    assert "did not get through" in sub.to_dict()["state"]


def test_a_busy_webhook_does_not_use_those_tries_up_at_once(rig):
    sub = rig.webhook()
    rig.answers[LEAK] = 500
    rig.fire(sub, "leak")
    rig.run(8)
    for i in range(3):
        rig.fire(sub, f"later{i}")
        rig.run(5)
    assert rig.names().count("leak") == 4
    for i in range(3, 13):                    # one a minute for ten minutes
        rig.fire(sub, f"later{i}")
        rig.run(60)
    assert rig.names().count("leak") < 8, "it still has a try left"
    rig.run(3 * 3600)
    assert max(rig.names().count(n) for n in set(rig.names())) <= 8


def test_no_message_is_repeated_more_often_while_switched_off(rig):
    sub = rig.webhook()
    rig.answers[LEAK] = 500
    _fire_all(rig, sub, [f"m{i}" for i in range(12)], 5)
    rig.run(3700)
    assert sub.waiting
    rig.run(26 * 3600)
    assert max(rig.names().count(n) for n in set(rig.names())) <= 8


@pytest.mark.parametrize("fault", [DOWN, NO_NAME, 408, 429, 502, 503],
                         ids=["unreachable", "no name", "408", "429", "502", "503"])
def test_a_message_that_was_not_taken_is_held_for_a_day(rig, fault):
    sub = rig.webhook()
    table = rig.lookups if fault is NO_NAME else rig.answers
    table[LEAK] = fault
    rig.fire(sub)
    rig.run(23.5 * 3600)
    assert sub.held == 1
    table.clear()
    rig.run(900)
    assert _taken(rig) == ["e1"]


# ── a deleted webhook stays deleted ──────────────────────────────────────────

@pytest.mark.parametrize("how", ["delete", "entity_deleted"])
@pytest.mark.parametrize("answer", [200, 404, 503, SILENT, DOWN],
                         ids=["200", "404", "503", "silent", "unreachable"])
@pytest.mark.parametrize("already", [0, QUARANTINE_AFTER - 1])
def test_a_webhook_deleted_while_a_message_is_on_the_wire(rig, how, answer, already):
    sub = rig.webhook(entity_id=1)
    rig.answers[LEAK] = 503
    _fire_all(rig, sub, [f"m{i}" for i in range(already)], 10)
    rig.fire(sub, "last")
    real = rig._post

    def _post(*a):
        if sub.enabled:
            if how == "delete":
                rig.manager.delete(sub.subscription_id)
            else:
                rig.manager.entity_deleted("device", 1)
        rig.answers[LEAK] = answer
        return real(*a)
    rig.dispatcher._post_pinned = _post
    before = len(rig.sent)
    rig.run(0)
    rig.answers.clear()
    rig.run(24 * 3600)
    assert len(rig.sent) == before + 1
    assert not (sub.enabled or sub.waiting or sub.listening) and rig.lines == {}
    assert sub.stats["switched_off"] == "deleted"
    if how == "entity_deleted":
        assert "no longer exists" in sub.to_dict()["state"]


@pytest.mark.parametrize("outcome", ["failure", "success"])
def test_no_outcome_brings_a_deleted_webhook_back(outcome):
    """The delete can land between the answer and the note made of it."""
    sub = Subscription(webhook_url="https://x", entity_type="device")
    sub.stats["consecutive_failures"] = 9
    sub.switch_off_for_good("entity deleted")
    if outcome == "failure":
        sub.record_failure("receiver 503", passing=True)
    else:
        sub.record_success(200)
    assert not sub.enabled and not sub.waiting and sub.stats["switched_off"] == "deleted"


@pytest.mark.parametrize("why", ["refused", None])
def test_a_late_success_does_not_switch_on_what_a_person_must(why):
    sub = Subscription(webhook_url="https://x", entity_type="device", enabled=False)
    sub.stats["switched_off"] = why
    sub.record_success(200)
    assert not sub.enabled and sub.stats["switched_off"] == why


def test_nothing_is_queued_for_a_deleted_webhook(rig):
    sub = rig.webhook()
    rig.manager.delete(sub.subscription_id)
    lines = {}
    rig.dispatcher._accept(lines, sub, object())
    assert lines == {}


# ── a fault of the plugin's own, or of one message ───────────────────────────

def test_a_stored_token_that_is_a_number_is_read_as_text():
    record = Subscription(webhook_url="https://x", entity_type="device").to_dict(include_secrets=True)
    record["auth_token"], record["signing_key"] = 123456, 98765
    sub = Subscription.from_dict(record)
    assert sub.auth_token == "123456" and sub.signing_key == "98765"


@pytest.mark.parametrize("where", ["_send", "_post_pinned", "_record", "_show"])
def test_an_unforeseen_error_stops_no_other_webhook_and_is_logged_once(rig, monkeypatch, where):
    broken, leak = rig.webhook(OTHER), rig.webhook(LEAK)
    rig.answers[OTHER] = 503
    real = getattr(rig.dispatcher, where)
    tried = []

    def _raise(*a, **k):
        target = a[0]
        if OTHER in str(getattr(getattr(target, "sub", target), "webhook_url", target)):
            tried.append(rig.clock.now)
            raise TypeError("can only concatenate str")
        return real(*a, **k)
    for i in range(3):
        rig.fire(broken, f"b{i}")
    rig.fire(leak, "leak")
    rig.turn() if where == "_show" else None
    monkeypatch.setattr(rig.dispatcher, where, _raise)
    for _ in range(200):                      # the worker's loop, an hour of it at most
        if not rig.turn():
            due = [ln.when() for ln in rig.lines.values() if ln.messages]
            if not due or min(due) > 1000.0 + 3600:
                break
            rig.clock.now = max(rig.clock.now, min(due))
    else:
        pytest.fail("the worker spins")
    assert _taken(rig) == ["leak"]
    assert len(tried) < 40
    assert len(rig.rec.at("ERROR", "WARNING")) <= 4, rig.rec.at("ERROR", "WARNING")


def test_the_workers_own_loop_does_not_spin_on_an_error(rig, monkeypatch):
    """Whatever goes wrong outside one attempt, it pauses before going on."""
    waits, turns = [], []

    class Stop:
        def is_set(self):
            turns.append(1)
            return len(turns) > 12

        def wait(self, seconds):
            waits.append(seconds)

    def _broken(lines):
        raise RuntimeError("no")
    monkeypatch.setattr(rig.dispatcher, "_step", _broken)
    monkeypatch.setattr(rig.dispatcher, "_idle_seconds", lambda lines: 0.001)
    rig.dispatcher._worker_loop(Stop())
    assert waits and all(w >= 1 for w in waits)
    assert len(rig.rec.at("ERROR")) == len(waits)


@pytest.mark.parametrize("fault", ["too large", "unsendable"])
@pytest.mark.parametrize("off", [True, False])
def test_one_message_that_cannot_be_sent_costs_only_itself(rig, fault, off):
    sub = rig.webhook(max_body_bytes=700)
    rig.answers[LEAK] = DOWN
    names = [f"leak{i}" for i in range(5 if off else 2)]
    _fire_all(rig, sub, names, 5)
    rig.run(1800 if off else 0)
    assert sub.waiting is off
    if fault == "too large":
        rig.fire(sub, "x" * 900)
        names.append("after")
    else:
        real = rig._post

        def _post(url, ips, headers, *a):
            if headers["X-Event-Id"] == "leak0":
                raise UnicodeEncodeError("latin-1", "x", 0, 1, "ordinal not in range")
            return real(url, ips, headers, *a)
        rig.dispatcher._post_pinned = _post
        names = [*names[1:], "after"]
    rig.answers.clear()
    rig.fire(sub, "after")
    rig.run(3600)
    assert _taken(rig) == names and sub.enabled and sub.held == 0
    assert any("not sent" in m for m in rig.rec.at("WARNING"))


def test_the_list_says_when_messages_are_not_being_sent(rig):
    sub = rig.webhook(max_body_bytes=10)
    for i in range(30):
        rig.fire(sub, f"e{i}")
    rig.run(1)
    assert sub.enabled and rig.sent == []
    assert "not sending: none of the last" in sub.to_dict()["state"] and "limit is" in sub.to_dict()["state"]
    assert len(rig.rec.at("WARNING")) == 1, "a storm of them is one line a minute"
    sub.max_body_bytes = 65536
    rig.fire(sub, "small")
    rig.run(1)
    assert sub.to_dict()["state"] == "working"


# ── the shared rate cap ──────────────────────────────────────────────────────

@pytest.mark.parametrize("off", [True, False])
def test_a_full_rate_cap_does_not_empty_what_is_held(rig, off):
    leak, busy = rig.webhook(LEAK), rig.webhook(OTHER)
    rig.lookups[LEAK] = NO_NAME
    names = [f"leak{i}" for i in range(15 if off else 4)]
    _fire_all(rig, leak, names)
    rig.run(1800 if off else 9)
    assert leak.waiting is off
    due = rig.lines[leak.subscription_id].due
    rig.run(due - rig.clock.now - 1)
    for i in range(60):
        rig.fire(busy, f"b{i}")
    rig.lookups.clear()
    rig.run(2)
    assert _taken(rig) == [] and leak.held == len(names)
    assert "waiting to try again at" in leak.to_dict()["state"]
    rig.run(62)
    assert _taken(rig) == names and leak.enabled


def test_a_held_message_gets_the_next_free_place(rig):
    """A webhook that never stops asking must not keep it out for ever."""
    leak, busy = rig.webhook(LEAK), rig.webhook(OTHER)
    rig.answers[LEAK] = DOWN
    rig.dispatcher._per_minute = 6
    rig.dispatcher._max_retries = 0
    rig.lookups[LEAK] = NO_NAME
    rig.fire(leak, "leak")
    rig.run(1)
    rig.answers.clear()
    rig.lookups.clear()
    for i in range(300):
        rig.fire(busy, f"b{i}")
        rig.run(1)
        if _taken(rig):
            break
    assert _taken(rig) == ["leak"] and rig.clock.now < 1000 + 60 + 62


def test_a_brand_new_message_is_still_dropped_at_the_cap(monkeypatch):
    rig = Rig(monkeypatch, per_minute=2)
    sub = rig.webhook()
    _fire_all(rig, sub, ["a", "b", "c", "d"])
    rig.run(600)
    assert _taken(rig) == ["a", "b"] and sub.enabled and sub.held == 0
    assert any("rate cap" in m for m in rig.rec.at("WARNING"))


def test_the_worker_counts_what_it_holds(rig):
    """The limit on waiting messages reads this count."""
    seen = []
    rig.lookups[LEAK] = NO_NAME
    sub = rig.webhook()
    for i in range(3):
        rig.fire(sub, f"e{i}")

    class Stop:
        calls = 0

        def is_set(self):
            self.calls += 1
            if self.calls <= 2:               # before taking an event, and after
                return False
            seen.append(rig.dispatcher._waiting)
            return True

        def wait(self, seconds):
            pass
    rig.dispatcher._worker_loop(Stop())
    assert seen[0] == 3
    with pytest.raises(queue.Empty):
        rig.dispatcher._queue.get_nowait()


# ── when a run of failures switches the webhook off ──────────────────────────

@pytest.mark.parametrize("fault", [DOWN, NO_NAME, 429, 503, 500, SILENT],
                         ids=["unreachable", "no name", "429", "503", "500", "silent"])
def test_a_burst_in_a_short_outage_does_not_switch_it_off(rig, fault):
    """Ten messages at once and a receiver away for half a minute: switched
    off, they would wait ten minutes for a trial."""
    sub = rig.webhook()
    table = rig.lookups if fault is NO_NAME else rig.answers
    table[LEAK] = fault
    names = [f"m{i}" for i in range(10)]
    _fire_all(rig, sub, names)
    rig.run(30)
    table.clear()
    assert sub.enabled
    rig.run(40)
    assert _taken(rig) == names


@pytest.mark.parametrize("fault", [DOWN, 429, 503], ids=["unreachable", "429", "503"])
def test_five_messages_in_a_long_outage_do(rig, fault):
    sub = rig.webhook()
    rig.answers[LEAK] = fault
    _fire_all(rig, sub, [f"m{i}" for i in range(5)])
    rig.run(1800)
    assert sub.waiting and sub.stats["fires"] == 5 and sub.held == 5
    assert len(rig.rec.at("ERROR")) == 1 and len(rig.rec.at("WARNING")) == 5


def test_the_next_message_does_not_wait_as_long_as_the_one_given_up(rig):
    sub = rig.webhook()
    rig.answers[LEAK] = 500
    _fire_all(rig, sub, ["m0", "m1"])
    while rig.names().count("m0") < 8:
        rig.run(10)
    rig.answers.clear()
    rig.run(70)
    assert _taken(rig) == ["m1"]


# ── the finer points ─────────────────────────────────────────────────────────

def test_a_receiver_that_asks_for_fewer_messages_gets_one_at_a_time(rig):
    sub = rig.webhook()
    rig.answers[LEAK] = 429
    _fire_all(rig, sub, ["m0", "m1", "m2"])
    rig.run(600)
    assert set(rig.names()) == {"m0"}
    assert len(set(rig.times())) == len(rig.times())


def test_a_message_that_waited_behind_a_held_one_is_not_dropped_at_the_cap(monkeypatch):
    rig = Rig(monkeypatch, per_minute=2)
    sub = rig.webhook()
    rig.lookups[LEAK] = NO_NAME
    _fire_all(rig, sub, ["before0", "before1", "before2"])
    rig.run(20)
    _fire_all(rig, sub, ["after0", "after1", "after2"])
    rig.lookups.clear()
    rig.run(300)
    assert _taken(rig) == ["before0", "before1", "before2", "after0", "after1", "after2"]


def test_the_oldest_goes_first_after_a_wait_for_the_cap(monkeypatch):
    """The oldest failed, another was to be tried, and the cap was full."""
    rig = Rig(monkeypatch, per_minute=1)
    sub = rig.webhook()
    rig.answers[LEAK] = 503
    _fire_all(rig, sub, ["m0"])
    rig.run(20)
    _fire_all(rig, sub, ["m1"])               # m0 fails again; there is no room for m1
    assert "m1" not in rig.names()
    rig.answers.clear()
    rig.run(200)
    assert _taken(rig) == ["m0", "m1"]


def test_a_passed_message_is_tried_on_a_timetable_of_its_own(rig):
    sub = rig.webhook()
    _cannot_take(rig, "bad")
    _fire_all(rig, sub, ["bad", "good"])
    rig.run(3 * 3600)
    times = [t for t, _, name, *_ in rig.sent if name == "bad"]
    waits = [b - a for a, b in zip(times, times[1:])]
    assert len(times) <= 8 and waits[-1] >= 60 and _taken(rig) == ["good"]


def test_a_message_too_large_behind_a_failing_one_does_not_use_up_its_tries(rig):
    sub = rig.webhook(max_body_bytes=700)
    rig.answers[LEAK] = 500
    _fire_all(rig, sub, ["leak", "x" * 900, "y" * 900])
    rig.run(100)
    assert rig.names().count("leak") == 5
    assert sub.held == 1


def test_an_error_on_a_passed_message_does_not_spin(rig, monkeypatch):
    sub = rig.webhook()
    _cannot_take(rig, "bad")
    _fire_all(rig, sub, ["bad", "good"])
    rig.run(70)
    assert _taken(rig) == ["good"] and sub.held == 1
    tried = []

    def _raise(*a):
        tried.append(rig.clock.now)
        raise TypeError("no")
    monkeypatch.setattr(rig.dispatcher, "_show", _raise)
    monkeypatch.setattr(rig.dispatcher, "_send", lambda *a: wd.Outcome(wd.DROPPED))
    monkeypatch.setattr(rig.lines[sub.subscription_id], "finished_with", _raise)
    rig.clock.now += 3600
    for _ in range(5):
        rig.turn()
    assert len(tried) == 1


def test_messages_that_came_while_it_was_off_are_not_dropped_at_the_cap(monkeypatch):
    rig = Rig(monkeypatch, per_minute=2)
    sub = rig.webhook()
    rig.lookups[LEAK] = NO_NAME
    names = [f"m{i}" for i in range(5)]
    _fire_all(rig, sub, names)
    while not sub.waiting:
        rig.run(10)
    _fire_all(rig, sub, ["during0", "during1", "during2"])
    rig.lookups.clear()
    rig.run(3600)
    assert _taken(rig) == [*names, "during0", "during1", "during2"]
