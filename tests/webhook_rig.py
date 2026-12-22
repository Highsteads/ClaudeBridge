#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    webhook_rig.py
# Description: Runs the webhook dispatcher's own steps without its thread and
#              without waiting: a clock the test moves, and a receiver the test
#              answers for. Shared by the webhook tests.
# Author:      CliveS & Claude Opus 5.6
# Date:        22-12-2026
# Version:     1.0

import logging
import socket

from mcp_server.webhooks import webhook_dispatcher as wd
from mcp_server.webhooks.event_model import Event
from mcp_server.webhooks.subscription_manager import SubscriptionManager
from mcp_server.webhooks.subscription_model import Subscription

# Two outages. DOWN: no connection, so nothing was sent. SILENT: the receiver
# took the message and never answered, so it may have acted on it.
DOWN = wd.NotSent("[Errno 61] Connection refused")
SILENT = socket.timeout("timed out")


def deliver_now(dispatcher, sub, event):
    """One event through the worker's own steps, its quick tries included,
    with no waiting between them."""
    lines = {}
    dispatcher._accept(lines, sub, event)
    while any(not m.held for line in lines.values() for m in line.messages):
        for line in lines.values():
            line.due = min(line.due, dispatcher._clock())
        if not dispatcher._step(lines):
            break


class Clock:
    def __init__(self, now=1000.0):
        self.now = now

    def __call__(self):
        return self.now


class Records(logging.Handler):
    def __init__(self):
        super().__init__(level=logging.DEBUG)
        self.records = []

    def emit(self, record):
        self.records.append((record.levelname, record.getMessage()))

    def at(self, *levels):
        return [m for lv, m in self.records if lv in levels]


class Rig:
    """A manager and a dispatcher wired as the plugin wires them. `answers` maps
    a host to what it does next: a status, an Answer, or an exception to raise,
    or a list of those (the last one repeats). `sent` is every attempt made and
    `taken` every message answered with a 2xx, as (host, name)."""

    WALL = 1_800_000_000.0

    def __init__(self, monkeypatch, attempt_takes=0.0, **kw):
        self.clock = Clock()
        self.answers = {}
        self.lookups = {}
        self.sent = []
        self.taken = []
        self.attempt_takes = attempt_takes
        self.log = logging.getLogger(f"test-webhook-rig-{id(self)}")
        self.log.setLevel(logging.DEBUG)
        self.rec = Records()
        self.log.addHandler(self.rec)
        self.saves = 0
        self.manager = SubscriptionManager(logger=self.log)
        self.dispatcher = wd.WebhookDispatcher(
            allowlist_provider=lambda: None, logger=self.log,
            on_expired=lambda s: self.manager.delete(s.subscription_id),
            persist=self._saved, on_quarantined=self.manager.note_quarantined,
            clock=self.clock, wall=self.wall, **kw)
        self.manager.set_dispatch_callback(self.dispatcher.dispatch)
        self.lines = {}
        monkeypatch.setattr(wd, "vet_url", self._vet)
        monkeypatch.setattr(self.dispatcher, "_post_pinned", self._post)

    def wall(self):
        return self.WALL + self.clock.now

    def _saved(self):
        self.saves += 1

    @staticmethod
    def _next(table, host, default):
        todo = table.get(host, default)
        if isinstance(todo, list):
            todo = todo.pop(0) if len(todo) > 1 else todo[0]
        if isinstance(todo, BaseException):
            raise todo
        return todo

    def _vet(self, url, allowlist, resolve=True, made_before=False):
        self._next(self.lookups, wd.urlsplit(url).hostname, None)
        return ["192.0.2.1"]

    def _post(self, url, ips, headers, body, verify_ssl):
        host = wd.urlsplit(url).hostname
        self.sent.append((self.clock.now, host, headers["X-Event-Id"], headers, body))
        self.clock.now += self.attempt_takes
        todo = self._next(self.answers, host, 200)
        answer = todo if isinstance(todo, wd.Answer) else wd.Answer(todo)
        if 200 <= answer.status < 300:
            self.taken.append((host, headers["X-Event-Id"]))
        return answer

    def webhook(self, host="leak.example", **kw):
        kw.setdefault("entity_type", "device")
        return self.manager.add(Subscription(webhook_url=f"https://{host}/hook", **kw))

    def fire(self, sub, name="e1"):
        self.dispatcher.dispatch(sub, Event(event_type="device.state_changed", event_id=name,
                                            entity={"kind": "device", "id": 1, "name": "Hall"}))

    def turn(self):
        """What the worker does each time round, without its thread. True if an
        attempt was made."""
        item = self.dispatcher._next_queued()
        while item is not None:
            self.dispatcher._accept(self.lines, *item)
            item = self.dispatcher._next_queued()
        return self.dispatcher._step(self.lines)

    def run(self, seconds=0.0):
        """Let this much time pass, making every attempt as it falls due."""
        until = self.clock.now + seconds
        while True:
            while self.turn():
                pass
            due = [ln.when() for ln in self.lines.values() if ln.messages]
            if not due or min(due) > until:
                break
            self.clock.now = max(self.clock.now, min(due))
        self.clock.now = max(self.clock.now, until)
        self.turn()

    def names(self, host=None):
        return [name for _, h, name, *_ in self.sent if host in (None, h)]

    def times(self, start=1000.0):
        return [round(t - start, 3) for t, *_ in self.sent]
