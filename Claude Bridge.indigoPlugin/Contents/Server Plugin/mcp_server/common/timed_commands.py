#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    timed_commands.py
# Description: The delayed and timed commands Claude Bridge itself has sent and
#              that have still to act, so a later reply can say so.
# Author:      CliveS & Claude Opus 5.6
# Date:        22-12-2026
# Version:     1.0

"""
"On for ten minutes" leaves a timer in Indigo. A plain "on" sent later does not
cancel it (measured on Indigo 2026.1), so the device still goes off, and Indigo
has no call that lists its waiting timers. This record is therefore what Claude
Bridge knows, and never the whole story: triggers, other plugins and anything
sent before the plugin last started set timers it cannot see. Nothing here may
be read as "there are none".

What Indigo does, as measured: a new timed command replaces the timer of the
one before it; a plain command cancels neither a timer nor a delayed command;
removeDelayedActions cancels both.
"""

import threading
import time
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional, Tuple

MAX_OBJECTS = 500            # a last bound on memory; the oldest goes first


class TimedCommands:
    """Thread-safe. An entry is one command: a list of (when, what) steps, and
    whether its first step was still to come when it was sent."""

    def __init__(self, clock: Callable[[], float] = time.time):
        self._clock = clock
        self._lock = threading.Lock()
        self._sent: Dict[Tuple[str, int], List[Dict[str, Any]]] = {}

    def _live(self, key: Tuple[str, int], now: float) -> List[Dict[str, Any]]:
        return [e for e in self._sent.get(key, []) if e["steps"][-1][0] > now]

    def add(self, kind: str, object_id: int, what: str, undo: str,
            delay: int = 0, duration: int = 0) -> List[Tuple[float, str]]:
        """Note a command just sent, and return its steps still to come.
        `what` is what it does ("turn it on"), `undo` what the timer does at
        the end ("turn it off"). A command with neither time leaves no trace."""
        now = self._clock()
        steps = []
        if delay > 0:
            steps.append((now + delay, what))
        if duration > 0:
            steps.append((now + delay + duration, undo))
        if not steps:
            return []
        key = (kind, int(object_id))
        with self._lock:
            kept = self._live(key, now)
            if delay <= 0:
                # It takes the place of a timer already running, and leaves a
                # command that has still to start.
                kept = [e for e in kept if e["starts"] > now]
            self._sent.pop(key, None)            # re-added last, as the newest
            self._sent[key] = kept + [{"starts": now + delay, "steps": steps}]
            for old in [k for k in self._sent if not self._live(k, now)]:
                del self._sent[old]
            while len(self._sent) > MAX_OBJECTS:
                del self._sent[next(iter(self._sent))]
        return steps

    def pending(self, kind: str, object_id: int) -> List[Tuple[float, str]]:
        """This object's steps still to come, soonest first."""
        now = self._clock()
        with self._lock:
            entries = self._live((kind, int(object_id)), now)
        return sorted(s for e in entries for s in e["steps"] if s[0] > now)

    def clear(self, kind: Optional[str] = None, object_id: Optional[int] = None) -> int:
        """Forget one object's timers, or everyone's when no kind is given.
        Called only after Indigo has been told to remove them. Returns how many
        steps were still to come."""
        now = self._clock()
        with self._lock:
            keys = (list(self._sent) if kind is None else [(kind, int(object_id))])
            gone = sum(1 for k in keys for e in self._live(k, now)
                       for s in e["steps"] if s[0] > now)
            for key in keys:
                self._sent.pop(key, None)
        return gone

    def at(self, seconds: float) -> str:
        """The clock time that many seconds from now."""
        return clock_text(self._clock() + seconds, self._clock())


def clock_text(when: float, now: Optional[float] = None) -> str:
    """14:32:10, with the date when that is not today."""
    moment = datetime.fromtimestamp(when)
    today = datetime.fromtimestamp(time.time() if now is None else now).date()
    text = moment.strftime("%H:%M:%S")
    return text if moment.date() == today else f"{text} on {moment.strftime('%d-%m-%Y')}"


# The one record for this run of the plugin.
RECORD = TimedCommands()


def steps_text(steps: List[Tuple[float, str]]) -> str:
    """"turn it on at 14:32:10, then turn it off at 14:42:10"."""
    return ", then ".join(f"{what} at {clock_text(when)}" for when, what in steps)


def how_to_cancel(kind: str, object_id: int) -> str:
    """The call that takes a timer away. It needs more than the key that set
    the timer may have, so every reply that names it says so."""
    return (f"remove_delayed_actions (needs the admin scope) with kind '{kind}' and id "
            f"{int(object_id)}")


def pending_note(kind: str, object_id: int,
                 besides: Optional[List[Tuple[float, str]]] = None) -> Optional[str]:
    """What a plain command's reply must say when a timer Claude Bridge set
    earlier is still running, or None when it knows of none. `besides` are the
    steps of the command being answered."""
    steps = [s for s in RECORD.pending(kind, object_id) if s not in (besides or [])]
    if not steps:
        return None
    return (f"An earlier timer set by Claude Bridge will still {steps_text(steps)}: this "
            f"command does not cancel it. To cancel it use {how_to_cancel(kind, object_id)}, "
            f"which removes every timer waiting on that {kind}, whoever set it.")


def add_note(reply: Any, note: Optional[str]) -> Any:
    """Put a sentence after whatever note the reply already carries."""
    if note and isinstance(reply, dict):
        reply["note"] = f"{reply['note']} {note}" if reply.get("note") else note
    return reply
