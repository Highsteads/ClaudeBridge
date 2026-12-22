#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    delivery_line.py
# Description: The messages waiting for one webhook, and when to try next. No
#              threads and no clock of its own: the dispatcher passes the time in.
# Author:      CliveS & Claude Opus 5.6
# Date:        22-12-2026
# Version:     1.0
#
# HOW A MESSAGE IS RETRIED
# ------------------------
# 1. A new message gets its quick tries: the first at once and, after a passing
#    fault, a few more seconds apart.
# 2. If they all fail it is HELD, not lost, and the line rests: HELD_FIRST_WAIT,
#    then twice as long each time up to HELD_LONGEST_WAIT. A new message brings
#    the next try forward, and so does any message getting through.
# 3. Once the webhook is switched off by passing faults, new messages are held
#    as well and the oldest is sent as a trial after SWITCHED_OFF_FIRST_WAIT,
#    then every SWITCHED_OFF_LONGEST_WAIT. A new message asks for a trial too,
#    but not within TRIALS_APART of the last: a leak alarm must not wait for the
#    timetable when its receiver is back. When one gets through the rest follow.
#
# THE ORDER
# ---------
# Messages go in the order they happened, whether held or new, because a
# receiver may act on the last word it hears. So the line starts with its oldest
# message every time, and a new one waits its turn behind it.
#
# The exception is a message the receiver cannot take, which must not block the
# others. When the oldest fails again after its quick tries, in a way that may be
# its own fault, one other message is tried straight after it. If that one is
# taken, the oldest gets one more chance and is then PASSED: it is tried on a
# timetable of its own and nothing waits for it. A receiver that nobody can
# reach, or that asks for fewer messages, is never the message's fault, so then
# nothing is tried out of turn.
#
# HOW OFTEN
# ---------
# A message that never reached the receiver, or that it said it could not take
# yet, can be repeated without harm and is kept for HELD_FOR. One it may have
# acted on is sent UNSURE_TRIES times at most, spread over about an hour (a
# quarter of that if new messages keep coming), so that one alarm does not
# become a hundred.

from collections import deque
from typing import Any, Deque, List, Optional

HELD_FIRST_WAIT           = 60            # seconds
HELD_LONGEST_WAIT         = 15 * 60
UNSURE_LONGEST_WAIT       = 40 * 60       # after a message the receiver may have acted on
SWITCHED_OFF_FIRST_WAIT   = 10 * 60
SWITCHED_OFF_LONGEST_WAIT = 15 * 60
TRIALS_APART              = 60            # at least, however many new messages come
HELD_AT_MOST              = 20            # messages, once switched off; the newest are kept
HELD_FOR                  = 24 * 60 * 60  # a message older than this is let go
UNSURE_TRIES              = 8             # and so is one the receiver may have acted on this often


class Message:
    """One event on its way to one webhook."""

    __slots__ = ("event", "arrived", "tries", "unsure", "failed", "held", "kept",
                 "again", "counted", "charged")

    def __init__(self, event: Any, arrived: float):
        self.event   = event
        self.arrived = arrived
        self.tries   = 0
        self.unsure  = 0          # of those, the ones the receiver may have acted on
        self.failed  = 0          # how many times it has gone back to waiting
        self.held    = False      # its quick tries are used up
        self.kept    = False      # it has waited for the receiver, so the rate cap may not drop it
        self.again: Optional[float] = None    # passed over: when to try it next
        self.counted = False      # recorded as one failed message
        self.charged = False      # it has been counted against the rate cap


class DeliveryLine:
    """The messages waiting for one webhook, oldest first."""

    def __init__(self, sub: Any):
        self.sub = sub
        self.messages: Deque[Message] = deque()
        self.due = 0.0                 # when to try the oldest next
        self.served = 0.0              # when it last had a turn, so turns are shared
        self.tripped = False           # an unforeseen error here has been logged
        self._resting = False          # on a long wait, which a new message may cut short
        self._soonest = 0.0            # but not to before this
        self._wait = 0.0               # the last long wait; 0 once something gets through
        self._early = False            # a new message cut the long wait short
        self._probe: Optional[Message] = None    # tried next, straight after the oldest failed
        self._taking = False           # the last try got through
        self._was_on = True

    # ── what to do next ──────────────────────────────────────────────────────

    def notice_switch(self, now: float) -> None:
        """Somebody has switched the webhook back on: do not wait any longer."""
        if self.sub.enabled and not self._was_on:
            self._wait, self._probe, self.due = 0.0, None, now
        self._was_on = self.sub.enabled

    def add(self, message: Message, now: float) -> int:
        """Join the line. Returns how many older messages were let go."""
        front = self.front()
        self.messages.append(message)
        message.kept = not self.sub.enabled or (front is not None and front.kept)
        if self.sub.enabled and front is None:
            self.due = now
        elif self._resting:
            sooner = max(now, self._soonest)
            if sooner < self.due:
                self._early, self.due = True, sooner
        return self._trim()

    def front(self) -> Optional[Message]:
        """The oldest message that has not been passed over."""
        return next((m for m in self.messages if m.again is None), None)

    def when(self) -> float:
        """When the next try is due. Only asked while there are messages."""
        if not self.sub.enabled:
            return self.due
        times = [m.again for m in self.messages if m.again is not None]
        if len(times) < len(self.messages):
            times.append(self.due)
        return min(times)

    def is_due(self, now: float) -> bool:
        return bool(self.messages) and self.when() <= now

    def next_message(self, now: float) -> Message:
        """Whose turn it is (see THE ORDER above)."""
        front = self.front()
        if self.sub.enabled and (front is None or self.due > now):
            return min((m for m in self.messages if m.again is not None), key=lambda m: m.again)
        if self._probe in self.messages:
            return self._probe
        return front or self.messages[0]

    def may_try_again_soon(self, message: Message) -> bool:
        """Whether it is having its quick tries, rather than one try by itself."""
        return self.sub.enabled and not message.held and message is self.front()

    def let_go_of_old(self, now: float) -> List[Message]:
        old = [m for m in self.messages
               if now - m.arrived > HELD_FOR or m.unsure >= UNSURE_TRIES]
        front_went = self.front() in old
        for message in old:
            self.messages.remove(message)
        if front_went and self.sub.enabled:      # the next one starts a timetable of its own
            self._wait, self.due = 0.0, min(self.due, now + HELD_FIRST_WAIT)
        return old

    # ── what happened ────────────────────────────────────────────────────────

    def got_through(self, message: Message, now: float) -> None:
        self.messages.remove(message)
        self._wait, self._early, self._probe = 0.0, False, None
        self._taking, self._resting, self.due = True, False, now
        self._was_on = self.sub.enabled

    def finished_with(self, message: Message, now: float) -> None:
        """It was refused, or cannot be sent, and says nothing about the others."""
        self.messages.remove(message)
        self._was_on = self.sub.enabled
        if message is self._probe:
            self._look_past(self.front(), now)

    def try_again_soon(self, now: float, seconds: float) -> None:
        self._taking = self._resting = False
        self.due = now + seconds

    def put_off(self, message: Message, now: float, seconds: float) -> None:
        """Not now, for a reason that is neither the message's nor the
        receiver's. The oldest goes first again when the time comes."""
        self._probe = None
        if self.sub.enabled and message.again is not None:
            message.again = now + seconds
        else:
            self._resting, self.due = False, now + seconds

    def hold(self, message: Message, now: float, own_fault: bool) -> int:
        """A passing fault with no quick tries left. own_fault: the message
        itself may be why. Returns how many older messages were let go."""
        taking, self._taking = self._taking, False
        again_failed = message.held
        message.held, message.failed = True, message.failed + 1
        for waiting in self.messages:
            waiting.kept = True
        if self._was_on and not self.sub.enabled:
            self._wait = 0.0                     # switched off just now: a timetable of its own
        self._was_on = self.sub.enabled
        if self.sub.enabled and message.again is not None:
            message.again = now + self._own_wait(message)
        elif own_fault and taking:
            # The receiver took another a moment ago, and still not this one.
            message.again, message.failed = now + HELD_FIRST_WAIT, 1
            self._probe, self.due = None, now
        elif own_fault and again_failed and message is not self._probe:
            self._look_past(message, now)
        else:
            self.rest(now, bool(message.unsure))
        return self._trim()

    def _look_past(self, front: Optional[Message], now: float) -> None:
        """Try one other message now: the one that has failed least often, and
        the oldest of those, so that two bad ones do not hide the rest."""
        others = [m for m in self.messages if m.again is None and m is not front]
        self._probe = min(others, key=lambda m: m.failed) if others else None
        if self._probe is not None:
            self.due = now
        else:
            self.rest(now, bool(front and front.unsure))

    @staticmethod
    def _own_wait(message: Message) -> float:
        longest = UNSURE_LONGEST_WAIT if message.unsure else HELD_LONGEST_WAIT
        return min(HELD_FIRST_WAIT * 2 ** min(message.failed - 1, 10), longest)

    def rest(self, now: float, unsure: bool = False) -> None:
        """Nothing more for a while, and longer each time."""
        times = 2
        if not self.sub.enabled:
            first, longest = SWITCHED_OFF_FIRST_WAIT, SWITCHED_OFF_LONGEST_WAIT
        elif unsure:                             # few tries, so spread them out
            first, longest, times = HELD_FIRST_WAIT, UNSURE_LONGEST_WAIT, 4
        else:
            first, longest = HELD_FIRST_WAIT, HELD_LONGEST_WAIT
        longer = self._wait if self._early and not unsure else self._wait * times
        self._wait = min(max(longer, first), longest)
        # A message the receiver may have acted on has few tries, and a busy
        # webhook must not use them all up within a few minutes.
        self._soonest = now + (max(HELD_FIRST_WAIT, self._wait / 4) if unsure
                               else 0 if self.sub.enabled else TRIALS_APART)
        self._early, self._probe, self._resting = False, None, True
        self.due = now + self._wait

    def stumble(self, now: float) -> None:
        """An unforeseen error: no part of this line is tried again at once."""
        self.rest(now)
        for message in self.messages:
            if message.again is not None:
                message.again = max(message.again, self.due)

    def _trim(self) -> int:
        """Keep the newest when the webhook is off and nothing is moving."""
        extra = 0 if self.sub.enabled else max(0, len(self.messages) - HELD_AT_MOST)
        for _ in range(extra):
            self.messages.popleft()
        return extra

    # ── what to show ─────────────────────────────────────────────────────────

    def waiting_until(self) -> Optional[float]:
        """When the next try is, if something has had to wait; else None."""
        if not self.sub.enabled:
            return self.due
        front = self.front()
        if not self.messages or (front is not None and not front.kept):
            return None
        return self.when()
