#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    run_host.py
# Description: One way for execute_indigo_python and run_script to run a
#              caller's code inside the plugin host: what it printed and how
#              it ended are always kept, and what it left changed in the
#              shared host is put back and said in the reply.
# Author:      CliveS & Claude Opus 5.6
# Date:        22-12-2026
# Version:     1.0

"""
What is put back
----------------
The code runs inside Claude Bridge's own process, so anything it changes there
would go on affecting the plugin and every later run. put_back() undoes:
sys.path, sys.stdout and sys.stderr, the root logger's handlers and level,
logging.disable(), loggers switched off, the working folder, the default
socket timeout and the environment.

A run can go on for minutes in the background, and another part of the plugin
may change one of these meanwhile. So for the search path, the two streams and
the root handlers the run's own changes are noted as they are made, and only
those are undone.

What lasts: modules the run imported, and whatever it changed inside them or
in another logger.
"""

import contextlib
import logging
import os
import socket
import sys
import traceback
import types
from collections import Counter
from typing import Any, Callable, Dict, Iterator, List, Optional

from . import exec_lock
from .output_clip import clip_into, without_secrets
from .text_safety import exception_text

MAX_ERROR_CHARS = 2000
NOTHING_PRINTED = "It ran to its end and printed nothing."


# ── noting what the run itself changes ───────────────────────────────────────

class _WatchedList(list):
    """A list the whole host shares (sys.path, the root logger's handlers),
    while one run goes on. It notes what the run's own threads add and remove,
    so that afterwards only those changes are undone."""

    def __init__(self, items, is_run_thread: Callable[[], bool]):
        super().__init__(items)
        self._is_run_thread = is_run_thread
        self.added: Counter = Counter()
        self.removed: Counter = Counter()

    def _note(self, before: list) -> None:
        after = Counter(self)
        was = Counter(before)
        self.added.update(after - was)
        self.removed.update(was - after)


def _tracked(name: str):
    plain = getattr(list, name)

    def method(self, *args, **kwargs):
        if not self._is_run_thread():
            return plain(self, *args, **kwargs)
        before = list(self)
        out = plain(self, *args, **kwargs)
        self._note(before)
        return out

    method.__name__ = name
    return method


for _name in ("append", "insert", "extend", "remove", "pop", "clear", "sort", "reverse",
              "__setitem__", "__delitem__", "__iadd__"):
    setattr(_WatchedList, _name, _tracked(_name))


def _restore_list(owner: Any, attr: str, original: list, watch: _WatchedList,
                  saved: list) -> bool:
    """Undo only what the run added to or removed from the list, keeping
    anything else changed meanwhile, and put the original list object back.
    True if there was anything of the run's to undo."""
    current = getattr(owner, attr, None)
    # First, so that the host has its own list again whatever follows.
    setattr(owner, attr, original)
    replaced = current is not watch and isinstance(current, list)
    if replaced:
        # The run replaced the list outright: everything it holds now that the
        # run started without is the run's.
        watch.added.update(Counter(current) - Counter(saved))
        watch.removed.update(Counter(saved) - Counter(current))
    else:
        replaced = current is not watch
        current = watch
    net_added = watch.added - watch.removed
    net_removed = watch.removed - watch.added
    # The run's changes went to the watch, never to the original list, so the
    # original needs none of them undone. What it does need is any change
    # another part of the host made meanwhile through the watch. Changes made
    # straight to the original object, by code that kept a reference to it,
    # are already there and are kept. Applied in place, so the original list
    # object is the one put back.
    others_added = (Counter(current) - Counter(saved)) - net_added
    others_removed = (Counter(saved) - Counter(current)) - net_removed
    for entry, count in others_removed.items():
        for _ in range(count):
            if entry in original:
                original.remove(entry)
    for entry, count in others_added.items():
        for _ in range(count):
            where = current.index(entry) if entry in current else len(original)
            original.insert(min(where, len(original)), entry)
    return bool(net_added or net_removed or replaced)


class _WatchedSys(types.ModuleType):
    """The class of the sys module while a run goes on: a stream set by one of
    the run's threads, or deleted, is noted with the one that was there. A
    stream another part of the host sets is not the run's to undo."""

    _cb_is_run_thread: Optional[Callable[[], bool]] = None
    _cb_replaced: Dict[str, Any] = {}

    def _cb_note(self, name: str) -> None:
        if name in ("stdout", "stderr") and _WatchedSys._cb_is_run_thread is not None:
            if _WatchedSys._cb_is_run_thread():
                _WatchedSys._cb_replaced.setdefault(name, getattr(self, name, None))
            else:
                _WatchedSys._cb_replaced.pop(name, None)

    def __setattr__(self, name: str, value: Any) -> None:
        self._cb_note(name)
        super().__setattr__(name, value)

    def __delattr__(self, name: str) -> None:
        self._cb_note(name)
        super().__delattr__(name)


# ── putting it back ──────────────────────────────────────────────────────────

@contextlib.contextmanager
def put_back(is_run_thread: Callable[[], bool]) -> Iterator[List[str]]:
    """Run the block, then put back what it changed in the shared host. The
    list it gives holds, once the block has ended, the name of each thing put
    back. Each is tried on its own, so one that fails does not stop the rest."""
    said: List[str] = []
    root = logging.root
    undo: List[Callable[[], None]] = []

    def later(name: str, step: Callable[[], Any]) -> None:
        def _undo() -> None:
            try:
                changed = step()
            except Exception as exc:            # noqa: BLE001 - go on with the others
                why = without_secrets(exception_text(exc)) or "reason withheld: it could not be checked"
                said.append(f"{name} (could not be put back: {why[:200]})")
                return
            if changed:
                said.append(changed if isinstance(changed, str) else name)
        undo.append(_undo)

    def watch_list(name: str, owner: Any, attr: str) -> None:
        original = getattr(owner, attr)
        saved = list(original)
        watch = _WatchedList(original, is_run_thread)
        setattr(owner, attr, watch)
        later(name, lambda: _restore_list(owner, attr, original, watch, saved))

    try:
        watch_list("sys.path", sys, "path")

        _WatchedSys._cb_is_run_thread, _WatchedSys._cb_replaced = is_run_thread, {}
        sys_class = type(sys)
        sys.__class__ = _WatchedSys

        def _streams() -> str:
            replaced = dict(_WatchedSys._cb_replaced)
            _WatchedSys._cb_is_run_thread, _WatchedSys._cb_replaced = None, {}
            sys.__class__ = sys_class
            names = [n for n, before in replaced.items() if getattr(sys, n, None) is not before]
            for n in names:
                setattr(sys, n, replaced[n])
            return ", ".join(f"sys.{n}" for n in names)
        later("sys.stdout and sys.stderr", _streams)

        watch_list("root log handlers", root, "handlers")
        level, disabled = root.level, root.manager.disable
        on = [lg for lg in list(root.manager.loggerDict.values())
              if isinstance(lg, logging.Logger) and not lg.disabled]

        def _log_level() -> bool:
            if root.level == level:
                return False
            root.setLevel(level)
            return True
        later("root log level", _log_level)

        def _log_disable() -> bool:
            if root.manager.disable == disabled:
                return False
            logging.disable(disabled)
            return True
        later("logging.disable", _log_disable)

        def _loggers() -> bool:
            off = [lg for lg in on if lg.disabled]
            for lg in off:
                lg.disabled = False
            return bool(off)
        later("loggers switched off", _loggers)

        try:
            folder: Optional[str] = os.getcwd()
        except OSError:                         # the folder has been deleted
            folder = None

        def _folder() -> bool:
            try:
                now: Optional[str] = os.getcwd()
            except OSError:
                now = None
            if folder is None or now == folder:
                return False
            os.chdir(folder)
            return True
        later("working folder", _folder)

        timeout = socket.getdefaulttimeout()

        def _timeout() -> bool:
            if socket.getdefaulttimeout() == timeout:
                return False
            socket.setdefaulttimeout(timeout)
            return True
        later("default socket timeout", _timeout)

        environ, saved_env = os.environ, dict(os.environ)

        def _environment() -> str:
            replaced = os.environ is not environ
            os.environ = environ
            names = sorted(n for n in set(environ) | set(saved_env)
                           if environ.get(n) != saved_env.get(n))
            for n in names:
                if n in saved_env:
                    environ[n] = saved_env[n]
                else:
                    del environ[n]
            if not names:
                return "environment" if replaced else ""
            shown = ", ".join(names[:5]) + (f" and {len(names) - 5} more" if len(names) > 5 else "")
            return f"environment ({shown})"
        later("environment", _environment)

        yield said
    finally:
        for step in undo:
            step()


@contextlib.contextmanager
def loaded_as(name: str, module: types.ModuleType) -> Iterator[None]:
    """Have `module` in sys.modules under `name` for the block. Dataclasses
    with quoted annotations, and pickle, look a class's module up there."""
    before = sys.modules.get(name)
    sys.modules[name] = module
    try:
        yield
    finally:
        if before is not None:
            sys.modules[name] = before
        else:
            sys.modules.pop(name, None)


# ── one run ──────────────────────────────────────────────────────────────────

class Outcome:
    """How a run ended, and everything it printed."""

    def __init__(self) -> None:
        self.out: Any = None
        self.err: Any = None
        self.value: Any = None
        self.error: Optional[str] = None
        self.traceback: Optional[str] = None
        self.put_back: List[str] = []

    def add_to(self, result: Dict[str, Any], out_limit: int, err_limit: int) -> None:
        """Put success, the output and, for a failure, the error into the
        reply, each cut to its limit."""
        failed = self.error is not None
        result["success"] = not failed
        for key, text, limit in (("stdout", self.out, out_limit), ("stderr", self.err, err_limit)):
            clip_into(result, key, text.getvalue(), limit, failed=failed, total=text.total)
        if failed:
            clip_into(result, "error", self.error, MAX_ERROR_CHARS, failed=True)
            # Keep the TAIL: the exception itself is the last line, and a deep
            # traceback cut from the front used to lose exactly that line.
            clip_into(result, "traceback", self.traceback or "", 4000, keep="tail", failed=True)
        if self.put_back:
            result["put_back"] = self.put_back

    @property
    def printed_nothing(self) -> bool:
        return not (self.out.total or self.err.total)


def exit_failure(exc: SystemExit) -> Optional[str]:
    """None when sys.exit() meant success (no code, None or 0), else the
    failure text. sys.exit(1) and sys.exit("message") are failures."""
    try:
        if exc.code is None or exc.code == 0:
            return None
    except Exception:                           # noqa: BLE001 - an odd exit code
        pass
    return exception_text(exc)


def run(name: str, body: Callable[[Dict[str, Any]], Any], **names: Any) -> Outcome:
    """Run body(namespace) on this thread as the module `name`, with `names`
    set in it. Only what this run's threads print is captured. Whatever the
    code raises is kept as text: the worker thread has nobody to pass it on
    to, and what was printed before it must not be lost with it."""
    outcome = Outcome()
    module = types.ModuleType(name)
    vars(module).update(names)
    with exec_lock.captured_output() as (outcome.out, outcome.err):
        route = exec_lock.current_route()
        with put_back(lambda: exec_lock.current_route() is route) as said, \
                loaded_as(name, module):
            try:
                outcome.value = body(vars(module))
            except SystemExit as exc:
                outcome.error = exit_failure(exc)
            except BaseException as exc:        # noqa: BLE001 - see above
                outcome.error = exception_text(exc)
                outcome.traceback = _traceback_text(exc)
    outcome.put_back = said
    return outcome


def _traceback_text(exc: BaseException) -> str:
    try:
        return "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
    except BaseException:                       # noqa: BLE001 - never lose the run over it
        return "(the traceback could not be written)"
